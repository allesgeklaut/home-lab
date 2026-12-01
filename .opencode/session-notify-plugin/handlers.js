// Event handling for session-notify: which events push and what they say.
//
// A finished run notifies only when it lasted at least `minDurationMs`, so
// quick interactive turns stay quiet while you are at the machine; errors,
// permission asks and agent questions always notify because they need you
// now. A permission push waits `permissionDelayMs`, so answering at the
// keyboard first cancels it. Subagent runs stay silent: the parent session
// reports the whole turn. Events are applied in arrival order.

import { sanitizeError } from "./ntfy.js"

const SESSION_LOOKUP_TIMEOUT_MS = 2_000
const MAX_CONCURRENT_PUBLISHES = 16
const MAX_SESSIONS_TRACKED = 4_096
/** Long enough to dedup one tool invocation seen by every loaded copy. */
const CLAIM_TTL_MS = 5_000

/** State shared by every copy of this plugin loaded in the server process. */
const MACHINE = Symbol.for("session-notify.machine")

/** `70s`, `2m 41s`, `1h 04m`. */
export const humanDuration = (ms) => {
  const seconds = Math.max(1, Math.round(ms / 1000))
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ${String(seconds % 60).padStart(2, "0")}s`
  return `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, "0")}m`
}

const clock = (ms) => new Date(ms).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })

export function createHandlers({ options, publisher, deps }) {
  const log = deps.log ?? (() => {})
  const now = deps.now ?? (() => Date.now())
  const setTimeoutFn = deps.setTimeout ?? ((fn, ms) => setTimeout(fn, ms))
  const clearTimeoutFn = deps.clearTimeout ?? ((timer) => clearTimeout(timer))

  const parents = new Map() // sessionID -> parentID | null
  const titles = new Map() // sessionID -> latest title
  const locations = new Map() // sessionID -> location directory
  const busySince = new Map() // sessionID -> run started at (ms)
  const lastPush = new Map() // sessionID -> last push of any kind (ms)
  const failedAt = new Map() // sessionID -> last error push (ms)
  const pendingPermissions = new Map() // requestID -> timer
  let disposed = false
  let inFlight = 0
  let overflowWarned = false
  let tail = Promise.resolve()

  const project = () => {
    const parts = String(deps.directory).split("/").filter(Boolean)
    return parts.length > 0 ? parts[parts.length - 1] : "opencode"
  }

  /** True only for the first caller per key, for CLAIM_TTL_MS.
   * The claim map is resolved on every call: a test (or a reload) that
   * resets the shared slot still leaves every copy looking at one map. */
  const claim = (key) => {
    const claims = ((globalThis[MACHINE] ??= { claims: new Map() })).claims
    const at = now()
    for (const [old, time] of claims) if (at - time > CLAIM_TTL_MS) claims.delete(old)
    if (claims.has(key)) return false
    claims.set(key, at)
    return true
  }

  const withTimeout = async (promise, ms) => {
    let timer
    const timeout = new Promise((resolve) => {
      timer = setTimeoutFn(() => resolve(undefined), ms)
    })
    try {
      return await Promise.race([promise, timeout])
    } finally {
      clearTimeoutFn(timer)
    }
  }

  const push = async (payload) => {
    if (disposed) return
    if (inFlight >= MAX_CONCURRENT_PUBLISHES) {
      if (!overflowWarned) {
        overflowWarned = true
        log("too many concurrent notifications; some were skipped")
      }
      return
    }
    inFlight += 1
    try {
      await publisher.publish(payload)
    } catch (error) {
      log(`notification was not sent: ${error instanceof Error ? error.name : "unknown error"}`)
    } finally {
      inFlight -= 1
      if (inFlight < MAX_CONCURRENT_PUBLISHES) overflowWarned = false
    }
  }

  /** The session's parentID: the registry first, then one bounded lookup. */
  const isSubagent = async (sessionID) => {
    if (parents.has(sessionID)) return parents.get(sessionID) != null
    if (typeof deps.getSession !== "function") return false
    try {
      const session = await withTimeout(deps.getSession(sessionID), SESSION_LOOKUP_TIMEOUT_MS)
      const parentID = session?.parentID ?? null
      parents.set(sessionID, parentID)
      return parentID != null
    } catch {
      // Unknown is treated as a root session: one wrong notification is
      // better than silence about a turn that finished.
      return false
    }
  }

  const titleOf = (sessionID) => {
    const title = titles.get(sessionID)
    return title && title.trim() !== "" ? title : "session"
  }

  const onFinished = async (sessionID) => {
    const startedAt = busySince.get(sessionID)
    busySince.delete(sessionID)
    if (await isSubagent(sessionID)) return
    const at = now()
    // The idle transition also fires when a background shell ends, and a
    // failure push already told this run's story.
    if (at - (lastPush.get(sessionID) ?? 0) < options.quietMs) return
    if (at - (failedAt.get(sessionID) ?? -Infinity) < options.failureQuietMs) return
    if (startedAt !== undefined && at - startedAt < options.minDurationMs) return
    lastPush.set(sessionID, at)
    const duration = startedAt === undefined ? "" : ` after ${humanDuration(at - startedAt)}`
    await push({
      kind: "idle",
      title: `${project()} · ${titleOf(sessionID)}`,
      message: `Finished${duration} · ${clock(at)}`,
      priority: 3,
      tags: ["✅"],
    })
  }

  const onFailed = async (sessionID, error) => {
    busySince.delete(sessionID)
    if (await isSubagent(sessionID)) return
    const at = now()
    // Only a short window: a retry loop must not spam, but a real failure is
    // never swallowed by an earlier push of another kind.
    if (at - (failedAt.get(sessionID) ?? -Infinity) < options.failureQuietMs) return
    failedAt.set(sessionID, at)
    lastPush.set(sessionID, at)
    await push({
      kind: "error",
      title: `${project()} · ${titleOf(sessionID)}`,
      message: `Failed: ${sanitizeError(error)} · ${clock(at)}`,
      priority: 4,
      tags: ["❌"],
    })
  }

  const onInterrupted = async (sessionID, reason) => {
    busySince.delete(sessionID)
    if (await isSubagent(sessionID)) return
    const at = now()
    if (at - (lastPush.get(sessionID) ?? 0) < options.quietMs) return
    lastPush.set(sessionID, at)
    await push({
      kind: "interrupted",
      title: `${project()} · ${titleOf(sessionID)}`,
      message: `Stopped (${reason}) · ${clock(at)}`,
      priority: 3,
      tags: ["⏹️"],
    })
  }

  const schedulePermission = (data) => {
    const requestID = typeof data.id === "string" && data.id !== "" ? data.id : null
    if (requestID !== null && pendingPermissions.has(requestID)) return
    const fire = () => {
      if (requestID !== null) pendingPermissions.delete(requestID)
      const action = typeof data.action === "string" && data.action !== "" ? data.action : "permission"
      const patterns = Array.isArray(data.resources)
        ? data.resources.filter((resource) => typeof resource === "string" && resource !== "")
        : []
      const what = patterns.length > 0 ? ` · ${patterns.join(", ")}` : ""
      void push({
        kind: "permission",
        title: `${project()} · approval needed`,
        message: `${action}${what}`,
        priority: 4,
        tags: ["🔐"],
      })
    }
    // Without a request id there is nothing to cancel, so do not wait.
    if (options.permissionDelayMs <= 0 || requestID === null) {
      fire()
      return
    }
    const timer = setTimeoutFn(fire, options.permissionDelayMs)
    if (typeof timer?.unref === "function") timer.unref()
    pendingPermissions.set(requestID, timer)
  }

  const cancelPermission = (requestID) => {
    const timer = pendingPermissions.get(requestID)
    if (timer === undefined) return
    pendingPermissions.delete(requestID)
    clearTimeoutFn(timer)
  }

  const onQuestion = (event) => {
    if (disposed || !options.events.question) return
    if (event?.tool !== "question") return
    const sessionID = typeof event.sessionID === "string" ? event.sessionID : ""
    const questions = Array.isArray(event.input?.questions) ? event.input.questions : []
    const first = questions.find((question) => question !== null && typeof question === "object") ?? {}
    const header = typeof first.header === "string" && first.header !== "" ? `${first.header}: ` : ""
    const text =
      typeof first.question === "string" && first.question !== ""
        ? first.question
        : "Open the conversation to answer"
    const more = questions.length > 1 ? ` (+${questions.length - 1} more)` : ""
    // One push per question: a short-lived claim dedups the copies of this
    // plugin that each see the hook; the quiet window rate-limits the rest.
    const claimKey = sessionID !== "" ? `question:${sessionID}` : `question:${header}${text}`
    if (sessionID !== "" && now() - (lastPush.get(sessionID) ?? 0) < options.quietMs) return
    if (!claim(claimKey)) return
    if (sessionID !== "") lastPush.set(sessionID, now())
    void push({
      kind: "question",
      title: `${project()} · question`,
      message: `${header}${text}${more}`,
      priority: 4,
      tags: ["❓"],
    })
  }

  const handle = async (event) => {
    if (disposed || event === null || typeof event !== "object") return
    const data = event.data ?? {}
    // Execution and deletion events carry no location of their own: learn
    // each session's location from any located event, so those still find
    // their one handling instance.
    const directory = typeof event.location?.directory === "string" ? event.location.directory : undefined
    if (directory !== undefined && typeof data.sessionID === "string") {
      locations.delete(data.sessionID)
      locations.set(data.sessionID, directory)
      if (locations.size > MAX_SESSIONS_TRACKED) locations.delete(locations.keys().next().value)
    }
    if (directory !== undefined) {
      // Every location loads its own copy: only the event's own location may
      // push, or one run would notify once per loaded location.
      if (directory !== deps.directory) return
    } else if (
      typeof data.sessionID !== "string" ||
      locations.get(data.sessionID) !== deps.directory
    ) {
      return
    }
    switch (event.type) {
      case "session.created": {
        if (typeof data.sessionID === "string") {
          parents.set(data.sessionID, typeof data.parentID === "string" ? data.parentID : null)
          if (typeof data.title === "string") titles.set(data.sessionID, data.title)
        }
        break
      }
      case "session.renamed": {
        if (typeof data.sessionID === "string" && typeof data.title === "string") {
          titles.set(data.sessionID, data.title)
        }
        break
      }
      case "session.deleted": {
        if (typeof data.sessionID === "string") {
          parents.delete(data.sessionID)
          titles.delete(data.sessionID)
          locations.delete(data.sessionID)
          busySince.delete(data.sessionID)
          lastPush.delete(data.sessionID)
          failedAt.delete(data.sessionID)
        }
        break
      }
      case "session.execution.started": {
        if (typeof data.sessionID === "string") busySince.set(data.sessionID, now())
        break
      }
      case "session.execution.succeeded": {
        if (options.events.idle && typeof data.sessionID === "string") await onFinished(data.sessionID)
        break
      }
      case "session.execution.failed": {
        if (options.events.error && typeof data.sessionID === "string") {
          await onFailed(data.sessionID, data.error)
        }
        break
      }
      case "session.execution.interrupted": {
        if (typeof data.sessionID !== "string") break
        if (data.reason === "shutdown") {
          busySince.delete(data.sessionID)
          break
        }
        if (options.events.error) {
          await onInterrupted(
            data.sessionID,
            typeof data.reason === "string" && data.reason !== "" ? data.reason : "stopped",
          )
        }
        break
      }
      case "permission.asked": {
        if (options.events.permission) schedulePermission(data)
        break
      }
      case "permission.replied": {
        cancelPermission(data.requestID)
        break
      }
    }
  }

  /** Serialized: a slow session lookup must not reorder a run's events. */
  const onEvent = (event) => {
    tail = tail
      .then(() => handle(event))
      .catch((error) => log(`event handling failed: ${error instanceof Error ? error.message : String(error)}`))
    return tail
  }

  const dispose = () => {
    disposed = true
    for (const timer of pendingPermissions.values()) clearTimeoutFn(timer)
    pendingPermissions.clear()
  }

  return { onEvent, onQuestion, dispose }
}
