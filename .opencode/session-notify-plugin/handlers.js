// Event handling for session-notify: which events push and what they say.
//
// A finished run notifies only when it lasted at least `minDurationMs`, so
// quick interactive turns stay quiet while you are at the machine; errors,
// permission asks and agent questions always notify because they need you
// now. A permission push waits `permissionDelayMs`, so answering at the
// keyboard first cancels it. Subagent runs stay silent: the parent session
// reports the whole turn. Events are applied in arrival order.

import { clip, sanitizeError } from "./ntfy.js"

const SESSION_LOOKUP_TIMEOUT_MS = 2_000
const MAX_CONCURRENT_PUBLISHES = 16
/** One live record per session; the oldest is evicted beyond this. */
const MAX_SESSIONS_TRACKED = 4_096
/** Long enough to dedup one tool invocation seen by every loaded copy. */
const CLAIM_TTL_MS = 5_000
/** Lock-screen budget for the session title inside a push title. */
const TITLE_LIMIT = 25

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
  const lastPush = new Map() // sessionID -> last idle/error/interrupt push (ms)
  const lastQuestion = new Map() // sessionID -> last question push (ms)
  const failedAt = new Map() // sessionID -> last error push (ms)
  const pendingPermissions = new Map() // requestID -> { timer, sessionID }
  const questionTimers = new Set() // deferred fail-open timers
  let disposed = false
  let inFlight = 0
  let overflowWarned = false
  let tail = Promise.resolve()

  const project = () => {
    const parts = String(deps.directory).split("/").filter(Boolean)
    return parts.length > 0 ? parts[parts.length - 1] : "opencode"
  }

  /** Insert or refresh a per-session record, evicting the oldest past the cap. */
  const touch = (map, key, value) => {
    map.delete(key)
    map.set(key, value)
    if (map.size > MAX_SESSIONS_TRACKED) map.delete(map.keys().next().value)
    return value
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
      touch(parents, sessionID, parentID)
      if (typeof session?.title === "string" && session.title.trim() !== "") {
        touch(titles, sessionID, session.title)
      }
      return parentID != null
    } catch {
      // Unknown is treated as a root session: one wrong notification is
      // better than silence about a turn that finished.
      return false
    }
  }

  /** The session's title for a push, clipped, with a kind-specific fallback. */
  const titleOf = (sessionID, fallback = "session") => {
    const title = titles.get(sessionID)
    return title && title.trim() !== "" ? clip(title, TITLE_LIMIT) : fallback
  }

  const onFinished = async (sessionID) => {
    const startedAt = busySince.get(sessionID)
    busySince.delete(sessionID)
    if (await isSubagent(sessionID)) return
    const at = now()
    // The idle transition also fires when a background shell ends, and a
    // failure push already told this run's story. Only idle and interrupt
    // pushes open this window: a question must never swallow the one push
    // that says a long run finished.
    if (at - (lastPush.get(sessionID) ?? 0) < options.quietMs) return
    if (at - (failedAt.get(sessionID) ?? -Infinity) < options.failureQuietMs) return
    if (startedAt !== undefined && at - startedAt < options.minDurationMs) return
    touch(lastPush, sessionID, at)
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
    touch(failedAt, sessionID, at)
    touch(lastPush, sessionID, at)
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
    touch(lastPush, sessionID, at)
    await push({
      kind: "interrupted",
      title: `${project()} · ${titleOf(sessionID)}`,
      message: `Stopped (${reason}) · ${clock(at)}`,
      priority: 3,
      tags: ["⏹️"],
    })
  }

  const schedulePermission = (data) => {
    const sessionID = typeof data.sessionID === "string" ? data.sessionID : ""
    const requestID = typeof data.id === "string" && data.id !== "" ? data.id : null
    if (requestID !== null && pendingPermissions.has(requestID)) return
    // The title lookup runs during the delay, not after it: a session this
    // copy never saw named (it predates the load) is fetched for free, and a
    // reply or deletion that lands during the lookup still cancels the push.
    const titleLookup =
      sessionID !== "" && typeof deps.getSession === "function" && !titles.has(sessionID)
        ? withTimeout(deps.getSession(sessionID), SESSION_LOOKUP_TIMEOUT_MS).catch(() => undefined)
        : undefined
    const entry = { timer: undefined, sessionID }
    const fire = async () => {
      const session = titleLookup === undefined ? undefined : await titleLookup
      // The request may have been answered or its session deleted while the
      // lookup was in flight: only a still-pending request pushes.
      if (requestID !== null && pendingPermissions.get(requestID) !== entry) return
      if (requestID !== null) pendingPermissions.delete(requestID)
      if (session !== undefined && typeof session.title === "string" && session.title.trim() !== "") {
        touch(titles, sessionID, session.title)
      }
      const action = typeof data.action === "string" && data.action !== "" ? data.action : "permission"
      const patterns = Array.isArray(data.resources)
        ? data.resources.filter((resource) => typeof resource === "string" && resource !== "")
        : []
      const what = patterns.length > 0 ? ` · ${patterns.join(", ")}` : ""
      void push({
        kind: "permission",
        title: `${project()} · ${titleOf(sessionID, "approval needed")}`,
        message: `Approval needed: ${action}${what}`,
        priority: 4,
        tags: ["🔐"],
      })
    }
    // Without a request id there is nothing to cancel, so do not wait.
    if (options.permissionDelayMs <= 0 || requestID === null) {
      void fire()
      return
    }
    entry.timer = setTimeoutFn(fire, options.permissionDelayMs)
    if (typeof entry.timer?.unref === "function") entry.timer.unref()
    pendingPermissions.set(requestID, entry)
  }

  const cancelPermission = (requestID) => {
    const pending = pendingPermissions.get(requestID)
    if (pending === undefined) return
    pendingPermissions.delete(requestID)
    clearTimeoutFn(pending.timer)
  }

  /** Cancel every pending permission push of a session (session.deleted). */
  const cancelPermissionsFor = (sessionID) => {
    for (const [requestID, pending] of [...pendingPermissions]) {
      if (pending.sessionID !== sessionID) continue
      pendingPermissions.delete(requestID)
      clearTimeoutFn(pending.timer)
    }
  }

  const onQuestion = async (event) => {
    if (disposed || !options.events.question) return
    if (event?.tool !== "question") return
    const sessionID = typeof event.sessionID === "string" ? event.sessionID : ""
    const canResolve = sessionID !== "" && typeof deps.getSession === "function"
    // Ownership first: the question hook reaches every loaded copy, but only
    // the copy of the session's own location may push — otherwise the push
    // would carry the wrong project name (or, under per-location options,
    // even the wrong topic). The hook event carries no location (per the
    // @opencode/plugin execute.before declarations): the registry decides,
    // with one bounded lookup for sessions the registry never saw.
    let owner = sessionID !== "" ? locations.get(sessionID) : undefined
    if (owner === undefined && canResolve) {
      try {
        const session = await withTimeout(deps.getSession(sessionID), SESSION_LOOKUP_TIMEOUT_MS)
        if (typeof session?.location?.directory === "string") {
          owner = touch(locations, sessionID, session.location.directory)
        }
        if (typeof session?.title === "string" && session.title.trim() !== "") {
          touch(titles, sessionID, session.title)
        }
      } catch {
        // Undetermined: the deferred fail-open below pushes only if no
        // other copy resolves the session in the meantime.
      }
    }
    if (owner !== undefined && owner !== deps.directory) return
    const questions = Array.isArray(event.input?.questions) ? event.input.questions : []
    const first = questions.find((question) => question !== null && typeof question === "object") ?? {}
    const header = typeof first.header === "string" && first.header !== "" ? `${first.header}: ` : ""
    const text =
      typeof first.question === "string" && first.question !== ""
        ? first.question
        : "Open the conversation to answer"
    const more = questions.length > 1 ? ` (+${questions.length - 1} more)` : ""
    // The claim dedups the one tool invocation every loaded copy sees: the
    // tool call id names the invocation exactly; an event without one falls
    // back to the question text.
    const callID = typeof event.id === "string" && event.id !== "" ? event.id : null
    const claimKey = callID !== null ? `question:${callID}` : `question:${sessionID}:${header}${text}`
    // Questions rate-limit among themselves only; they never open the
    // quiet window that gates idle and interrupt pushes.
    const deliver = () => {
      if (disposed) return
      if (sessionID !== "" && now() - (lastQuestion.get(sessionID) ?? 0) < options.quietMs) return
      if (!claim(claimKey)) return
      if (sessionID !== "") touch(lastQuestion, sessionID, now())
      void push({
        kind: "question",
        title: `${project()} · ${titleOf(sessionID, "question")}`,
        message: `${header}${text}${more}`,
        priority: 4,
        tags: ["❓"],
      })
    }
    if (owner === undefined && canResolve) {
      // A copy that could not resolve the session's location must not beat
      // the copies that can: give them the lookup window to claim first,
      // then push only if nobody did.
      const timer = setTimeoutFn(() => {
        questionTimers.delete(timer)
        deliver()
      }, SESSION_LOOKUP_TIMEOUT_MS + 500)
      if (typeof timer?.unref === "function") timer.unref()
      questionTimers.add(timer)
      return
    }
    deliver()
  }

  const handle = async (event) => {
    if (disposed || event === null || typeof event !== "object") return
    const data = event.data ?? {}
    // Execution and deletion events carry no location of their own: learn
    // each session's location from any located event, so those still find
    // their one handling instance.
    const directory = typeof event.location?.directory === "string" ? event.location.directory : undefined
    if (directory !== undefined && typeof data.sessionID === "string") {
      touch(locations, data.sessionID, directory)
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
          touch(parents, data.sessionID, typeof data.parentID === "string" ? data.parentID : null)
          if (typeof data.title === "string") touch(titles, data.sessionID, data.title)
        }
        break
      }
      case "session.renamed": {
        if (typeof data.sessionID === "string" && typeof data.title === "string") {
          touch(titles, data.sessionID, data.title)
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
          lastQuestion.delete(data.sessionID)
          failedAt.delete(data.sessionID)
          cancelPermissionsFor(data.sessionID)
        }
        break
      }
      case "session.execution.started": {
        if (typeof data.sessionID === "string") {
          touch(busySince, data.sessionID, now())
          // A long run must not lose its location to newer sessions: refresh
          // the registry's recency for sessions it already knows.
          if (locations.has(data.sessionID)) {
            touch(locations, data.sessionID, locations.get(data.sessionID))
          }
        }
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
    for (const pending of pendingPermissions.values()) clearTimeoutFn(pending.timer)
    pendingPermissions.clear()
    for (const timer of questionTimers) clearTimeoutFn(timer)
    questionTimers.clear()
  }

  return { onEvent, onQuestion, dispose }
}
