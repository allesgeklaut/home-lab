import test from "node:test"
import assert from "node:assert/strict"

import { createHandlers, humanDuration } from "../handlers.js"

const baseOptions = {
  server: "http://127.0.0.1:10000",
  topic: "opencode",
  tokenFile: "/opt/secrets/ntfy.token",
  minDurationMs: 60_000,
  quietMs: 30_000,
  permissionDelayMs: 2_000,
  failureQuietMs: 10_000,
  timeoutMs: 100,
  events: { idle: true, error: true, permission: true, question: true },
}

// Question claims are shared through globalThis; tests reset them so a
// session id claimed in one test cannot silence the next.
const resetClaims = () => {
  globalThis[Symbol.for("session-notify.machine")] = undefined
}

const makeHandlers = ({ options = {}, publisher, directory = "/opt/stacks", getSession } = {}) => {
  let now = 1_000_000
  const timers = new Map()
  let nextId = 1
  const pushes = []
  const logs = []
  const deps = {
    log: (message) => logs.push(message),
    directory,
    now: () => now,
    setTimeout: (fn, ms) => {
      const id = nextId++
      timers.set(id, { fn, at: now + ms })
      return { unref() {}, id }
    },
    clearTimeout: (timer) => timers.delete(timer?.id),
    getSession,
  }
  const handlers = createHandlers({
    options: { ...baseOptions, ...options },
    publisher: publisher ?? {
      publish: async (payload) => {
        pushes.push(payload)
        return { sent: true }
      },
    },
    deps,
  })
  return {
    handlers,
    pushes,
    logs,
    advance: (ms) => {
      now += ms
      for (const [id, timer] of [...timers]) {
        if (timer.at <= now) {
          timers.delete(id)
          timer.fn()
        }
      }
    },
  }
}

const event = (type, data, directory = "/opt/stacks") => ({
  type,
  data,
  ...(directory === null ? {} : { location: { directory } }),
})

test("events with no location follow the session's recorded location", async () => {
  const h = makeHandlers()
  // The real stream: inbox.enqueued is located, execution events are not.
  await h.handlers.onEvent(event("session.inbox.enqueued", { sessionID: "sesA" }))
  await h.handlers.onEvent(event("session.created", { sessionID: "sesA", title: "Build" }))
  await h.handlers.onEvent(event("session.execution.started", { sessionID: "sesA" }, null))
  h.advance(90_000)
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesA" }, null))
  assert.equal(h.pushes.length, 1)
  assert.match(h.pushes[0].title, /stacks · Build/)
})

test("events with no location for an unknown session are ignored", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesUnknown" }, null))
  assert.equal(h.pushes.length, 0)
})

test("a session of another location stays that location's business", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.inbox.enqueued", { sessionID: "sesB" }, "/srv/other"))
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesB" }, null))
  assert.equal(h.pushes.length, 0)
})

const finishRun = async (h, sessionID, ms) => {
  await h.handlers.onEvent(event("session.created", { sessionID, title: "Build the thing" }))
  await h.handlers.onEvent(event("session.execution.started", { sessionID }))
  if (ms) h.advance(ms)
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID }))
}

test("humanDuration formats compact durations", () => {
  assert.equal(humanDuration(500), "1s")
  assert.equal(humanDuration(70_000), "1m 10s")
  assert.equal(humanDuration(3_600_000), "1h 00m")
})

test("a long finished run pushes with project, title and duration", async () => {
  const h = makeHandlers()
  await finishRun(h, "sesA", 90_000)
  assert.equal(h.pushes.length, 1)
  assert.equal(h.pushes[0].kind, "idle")
  assert.equal(h.pushes[0].title, "stacks · Build the thing")
  assert.match(h.pushes[0].message, /Finished after 1m 30s · \d{2}:\d{2}$/)
  assert.equal(h.pushes[0].priority, 3)
  assert.deepEqual(h.pushes[0].tags, ["✅"])
})

test("a run shorter than minDurationMs stays quiet", async () => {
  const h = makeHandlers()
  await finishRun(h, "sesA", 5_000)
  assert.equal(h.pushes.length, 0)
})

test("a run whose start was never seen still notifies", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesA" }))
  assert.equal(h.pushes.length, 1)
  assert.match(h.pushes[0].message, /^Finished · \d{2}:\d{2}$/)
})

test("events from other locations are ignored", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.created", { sessionID: "sesA" }, "/srv/other"))
  await h.handlers.onEvent(event("session.execution.started", { sessionID: "sesA" }, "/srv/other"))
  h.advance(90_000)
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesA" }, "/srv/other"))
  assert.equal(h.pushes.length, 0)
})

test("subagent runs never notify", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.created", { sessionID: "sesParent" }))
  await h.handlers.onEvent(event("session.created", { sessionID: "sesChild", parentID: "sesParent" }))
  await h.handlers.onEvent(event("session.execution.started", { sessionID: "sesChild" }))
  h.advance(90_000)
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesChild" }))
  await h.handlers.onEvent(event("session.execution.failed", { sessionID: "sesChild", error: { type: "x", message: "y" } }))
  assert.equal(h.pushes.length, 0)
})

test("sessions created before the plugin loaded are classified by lookup", async () => {
  const lookups = []
  const h = makeHandlers({
    getSession: async (sessionID) => {
      lookups.push(sessionID)
      return { parentID: sessionID === "sesChild" ? "sesParent" : undefined }
    },
  })
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesChild" }))
  assert.equal(h.pushes.length, 0)
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesRoot" }))
  assert.equal(h.pushes.length, 1)
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesChild" }))
  assert.equal(lookups.length, 2) // the second lookup used the registry
})

test("failures notify with the error, and the following finish stays quiet", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.execution.started", { sessionID: "sesA" }))
  h.advance(5_000)
  await h.handlers.onEvent(
    event("session.execution.failed", { sessionID: "sesA", error: { type: "api_error", message: "boom\nat home" } }),
  )
  assert.equal(h.pushes.length, 1)
  assert.equal(h.pushes[0].kind, "error")
  assert.match(h.pushes[0].message, /Failed: api_error: boom at home · \d{2}:\d{2}$/)
  assert.equal(h.pushes[0].priority, 4)
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesA" }))
  assert.equal(h.pushes.length, 1)
})

test("a failure right after a finished push still notifies", async () => {
  const h = makeHandlers()
  await finishRun(h, "sesA", 90_000) // idle push at t
  assert.equal(h.pushes.length, 1)
  await h.handlers.onEvent(event("session.execution.started", { sessionID: "sesA" }))
  h.advance(5_000)
  await h.handlers.onEvent(
    event("session.execution.failed", { sessionID: "sesA", error: { type: "x", message: "y" } }),
  )
  assert.equal(h.pushes.length, 2) // the quiet window never swallows a failure
})

test("interrupted runs notify except on shutdown", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.execution.interrupted", { sessionID: "sesA", reason: "inactivity" }))
  assert.equal(h.pushes.length, 1)
  assert.match(h.pushes[0].message, /Stopped \(inactivity\)/)
  h.advance(60_000)
  await h.handlers.onEvent(event("session.execution.interrupted", { sessionID: "sesA", reason: "shutdown" }))
  assert.equal(h.pushes.length, 1)
})

test("a permission push waits for the delay and is cancelled by a reply", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(
    event("permission.asked", { id: "p1", sessionID: "sesA", action: "shell", resources: ["rm *"] }),
  )
  h.advance(1_000)
  assert.equal(h.pushes.length, 0) // still inside the delay
  await h.handlers.onEvent(event("permission.replied", { sessionID: "sesA", requestID: "p1", reply: "once" }))
  h.advance(10_000)
  assert.equal(h.pushes.length, 0) // answered at the keyboard: no push
})

test("an unanswered permission push fires with action and resources", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(
    event("permission.asked", { id: "p1", sessionID: "sesA", action: "shell", resources: ["rm *"] }),
  )
  h.advance(3_000)
  assert.equal(h.pushes.length, 1)
  assert.equal(h.pushes[0].kind, "permission")
  assert.equal(h.pushes[0].title, "stacks · approval needed")
  assert.equal(h.pushes[0].message, "Approval needed: shell · rm *")
})

test("permission pushes carry the session's title", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.created", { sessionID: "sesA", title: "Deploy nightly" }))
  await h.handlers.onEvent(
    event("permission.asked", { id: "p1", sessionID: "sesA", action: "shell", resources: ["rm *"] }),
  )
  h.advance(3_000)
  assert.equal(h.pushes.length, 1)
  assert.equal(h.pushes[0].title, "stacks · Deploy nightly")
  assert.equal(h.pushes[0].message, "Approval needed: shell · rm *")
})

test("permission pushes name sessions the copy never saw created", async () => {
  const h = makeHandlers({
    getSession: async () => ({ parentID: undefined, title: "Fetched title" }),
  })
  await h.handlers.onEvent(
    event("permission.asked", { id: "p1", sessionID: "sesA", action: "shell", resources: [] }),
  )
  h.advance(3_000)
  await new Promise((resolve) => setImmediate(resolve)) // fire() awaits the title lookup
  assert.equal(h.pushes.length, 1)
  assert.equal(h.pushes[0].title, "stacks · Fetched title")
})

test("push titles clip long session names", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(
    event("session.created", { sessionID: "sesA", title: "Investigate why the nightly reconciliation job fails" }),
  )
  await h.handlers.onEvent(event("session.execution.started", { sessionID: "sesA" }))
  h.advance(90_000)
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesA" }))
  assert.equal(h.pushes.length, 1)
  assert.ok(h.pushes[0].title.length <= "stacks · ".length + 25)
  assert.ok(h.pushes[0].title.endsWith("…"))
})

test("question pushes carry the session's title when it is known", async () => {
  resetClaims()
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.created", { sessionID: "sesA", title: "Deploy nightly" }))
  h.handlers.onQuestion({
    tool: "question",
    sessionID: "sesA",
    input: { questions: [{ header: "Deploy", question: "Ship it?", options: [] }] },
  })
  assert.equal(h.pushes.length, 1)
  assert.equal(h.pushes[0].title, "stacks · Deploy nightly")
  assert.equal(h.pushes[0].message, "Deploy: Ship it?")
})

test("a question of a session owned by another location does not push", async () => {
  resetClaims()
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.inbox.enqueued", { sessionID: "sesB" }, "/srv/other"))
  h.handlers.onQuestion({
    tool: "question",
    sessionID: "sesB",
    id: "call-own-1",
    input: { questions: [{ question: "Q?" }] },
  })
  assert.equal(h.pushes.length, 0)
})

test("only the owning copy pushes a question", async () => {
  resetClaims()
  const h1 = makeHandlers()
  const h2 = makeHandlers({ directory: "/srv/other" })
  // In production every copy sees every located event, so both registries
  // learn where the session lives.
  const seed = event("session.inbox.enqueued", { sessionID: "sesB" }, "/srv/other")
  await h1.handlers.onEvent(seed)
  await h2.handlers.onEvent(seed)
  const question = {
    tool: "question",
    sessionID: "sesB",
    id: "call-own-2",
    input: { questions: [{ question: "Q?" }] },
  }
  h1.handlers.onQuestion(question)
  h2.handlers.onQuestion(question)
  assert.equal(h1.pushes.length, 0)
  assert.equal(h2.pushes.length, 1)
  assert.equal(h2.pushes[0].title, "other · question")
})

test("an unknown question resolves its owner by lookup; only the owner pushes", async () => {
  resetClaims()
  const lookup = async () => ({ location: { directory: "/opt/stacks" }, title: "Owned" })
  const h1 = makeHandlers({ getSession: lookup })
  const h2 = makeHandlers({ directory: "/srv/other", getSession: lookup })
  const question = {
    tool: "question",
    sessionID: "sesA",
    id: "call-own-3",
    input: { questions: [{ question: "Q?" }] },
  }
  await h1.handlers.onQuestion(question)
  await h2.handlers.onQuestion(question)
  assert.equal(h1.pushes.length, 1)
  assert.equal(h2.pushes.length, 0)
  assert.equal(h1.pushes[0].title, "stacks · Owned")
})

test("a question no copy can attribute pushes exactly once (fail-open)", async () => {
  resetClaims()
  const h1 = makeHandlers()
  const h2 = makeHandlers()
  const question = {
    tool: "question",
    sessionID: "sesA",
    id: "call-own-4",
    input: { questions: [{ question: "Q?" }] },
  }
  await h1.handlers.onQuestion(question)
  await h2.handlers.onQuestion(question)
  assert.equal(h1.pushes.length + h2.pushes.length, 1)
})

test("a copy that cannot resolve a question defers to the copy that can", async () => {
  resetClaims()
  const failing = makeHandlers({
    getSession: async () => { throw new Error("lookup down") },
  })
  const owning = makeHandlers({
    getSession: async () => ({ location: { directory: "/opt/stacks" }, title: "Owned" }),
  })
  const question = {
    tool: "question",
    sessionID: "sesA",
    id: "call-race-1",
    input: { questions: [{ question: "Q?" }] },
  }
  await failing.handlers.onQuestion(question)
  await owning.handlers.onQuestion(question)
  assert.equal(owning.pushes.length, 1) // the resolved owner claimed first
  assert.equal(failing.pushes.length, 0) // deferred behind the lookup window
  failing.advance(3_000)
  assert.equal(failing.pushes.length, 0) // the claim was taken: no wrong-titled push
})

test("an unresolvable question pushes once, after the lookup window", async () => {
  resetClaims()
  const down = async () => { throw new Error("lookup down") }
  const h1 = makeHandlers({ getSession: down })
  const h2 = makeHandlers({ getSession: down })
  const question = {
    tool: "question",
    sessionID: "sesA",
    id: "call-race-2",
    input: { questions: [{ question: "Q?" }] },
  }
  await h1.handlers.onQuestion(question)
  await h2.handlers.onQuestion(question)
  assert.equal(h1.pushes.length + h2.pushes.length, 0) // every copy deferred
  h1.advance(3_000)
  h2.advance(3_000)
  assert.equal(h1.pushes.length + h2.pushes.length, 1) // fail-open, exactly once
})

test("a reply during the title lookup cancels the permission push", async () => {
  const h = makeHandlers({
    options: { permissionDelayMs: 1_000 },
    getSession: () => new Promise(() => {}),
  })
  await h.handlers.onEvent(
    event("permission.asked", { id: "p1", sessionID: "sesA", action: "shell", resources: [] }),
  )
  h.advance(1_000) // fire runs and suspends on the lookup
  await h.handlers.onEvent(
    event("permission.replied", { sessionID: "sesA", requestID: "p1", reply: "once" }),
  )
  h.advance(2_000) // the lookup deadline passes
  await new Promise((resolve) => setImmediate(resolve))
  assert.equal(h.pushes.length, 0)
})

test("session deletion during the title lookup cancels the permission push", async () => {
  const h = makeHandlers({
    options: { permissionDelayMs: 1_000 },
    getSession: () => new Promise(() => {}),
  })
  await h.handlers.onEvent(event("session.inbox.enqueued", { sessionID: "sesA" }))
  await h.handlers.onEvent(
    event("permission.asked", { id: "p1", sessionID: "sesA", action: "shell", resources: [] }),
  )
  h.advance(1_000)
  await h.handlers.onEvent(event("session.deleted", { sessionID: "sesA" }, null))
  h.advance(2_000)
  await new Promise((resolve) => setImmediate(resolve))
  assert.equal(h.pushes.length, 0)
})

test("a question push never swallows the finish push", async () => {
  resetClaims()
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.inbox.enqueued", { sessionID: "sesA" }))
  h.handlers.onQuestion({
    tool: "question",
    sessionID: "sesA",
    id: "call-quiet-1",
    input: { questions: [{ question: "Proceed with delete?" }] },
  })
  assert.equal(h.pushes.length, 1)
  await h.handlers.onEvent(event("session.execution.started", { sessionID: "sesA" }, null))
  h.advance(90_000)
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesA" }, null))
  assert.equal(h.pushes.length, 2)
  assert.match(h.pushes[1].message, /Finished after 1m 30s/)
})

test("distinct questions in the same session both push", async () => {
  resetClaims()
  const h = makeHandlers({ options: { quietMs: 0 } })
  await h.handlers.onEvent(event("session.inbox.enqueued", { sessionID: "sesA" }))
  h.handlers.onQuestion({
    tool: "question",
    sessionID: "sesA",
    id: "call-distinct-1",
    input: { questions: [{ question: "First question?" }] },
  })
  h.advance(1_000)
  h.handlers.onQuestion({
    tool: "question",
    sessionID: "sesA",
    id: "call-distinct-2",
    input: { questions: [{ question: "Second, different question?" }] },
  })
  assert.equal(h.pushes.length, 2)
})

test("the same tool invocation seen by two copies pushes once", async () => {
  resetClaims()
  const h1 = makeHandlers()
  const h2 = makeHandlers()
  const question = {
    tool: "question",
    sessionID: "sesA",
    id: "call-dedup-1",
    input: { questions: [{ question: "Same invocation?" }] },
  }
  h1.handlers.onQuestion(question)
  h2.handlers.onQuestion(question)
  assert.equal(h1.pushes.length + h2.pushes.length, 1)
})

test("session.deleted cancels pending permission pushes", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.inbox.enqueued", { sessionID: "sesA" }))
  await h.handlers.onEvent(
    event("permission.asked", { id: "p1", sessionID: "sesA", action: "shell", resources: [] }),
  )
  await h.handlers.onEvent(event("session.deleted", { sessionID: "sesA" }, null))
  h.advance(10_000)
  assert.equal(h.pushes.length, 0)
})

test("per-session location records are bounded", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.inbox.enqueued", { sessionID: "sesA" }))
  for (let i = 0; i < 5_000; i += 1) {
    await h.handlers.onEvent(event("session.inbox.enqueued", { sessionID: `flood-${i}` }))
  }
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesA" }, null))
  assert.equal(h.pushes.length, 0) // evicted from the registry: unattributed, quiet
})

test("a long run keeps its location past the bound", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(event("session.inbox.enqueued", { sessionID: "sesA" }))
  await h.handlers.onEvent(event("session.execution.started", { sessionID: "sesA" }, null))
  for (let i = 0; i < 4_095; i += 1) {
    await h.handlers.onEvent(event("session.inbox.enqueued", { sessionID: `busy-flood-${i}` }))
  }
  h.advance(90_000)
  await h.handlers.onEvent(event("session.execution.succeeded", { sessionID: "sesA" }, null))
  assert.equal(h.pushes.length, 1) // the run start refreshed its recency
})

test("dispose cancels pending permission pushes", async () => {
  const h = makeHandlers()
  await h.handlers.onEvent(
    event("permission.asked", { id: "p1", sessionID: "sesA", action: "shell", resources: [] }),
  )
  h.handlers.dispose()
  h.advance(10_000)
  assert.equal(h.pushes.length, 0)
})

test("the question tool pushes its text; other tools do not", async () => {
  resetClaims()
  const h = makeHandlers()
  h.handlers.onQuestion({ tool: "read", input: {} })
  assert.equal(h.pushes.length, 0)
  h.handlers.onQuestion({
    tool: "question",
    sessionID: "sesA",
    input: { questions: [{ header: "Deploy", question: "Ship it?", options: [] }, { header: "B", question: "C", options: [] }] },
  })
  assert.equal(h.pushes.length, 1)
  assert.equal(h.pushes[0].kind, "question")
  assert.equal(h.pushes[0].title, "stacks · question")
  assert.equal(h.pushes[0].message, "Deploy: Ship it? (+1 more)")
})

test("two loaded copies push a question only once", async () => {
  resetClaims() // clear the claim the previous question test left behind
  const h1 = makeHandlers()
  const h2 = makeHandlers() // shares the claim map through globalThis
  h1.handlers.onQuestion({ tool: "question", sessionID: "sesA", input: { questions: [{ question: "Q?" }] } })
  h2.handlers.onQuestion({ tool: "question", sessionID: "sesA", input: { questions: [{ question: "Q?" }] } })
  assert.equal(h1.pushes.length + h2.pushes.length, 1)
})

test("publisher failures are logged, never thrown", async () => {
  const h = makeHandlers({
    publisher: {
      publish: async () => {
        throw new Error("boom")
      },
    },
  })
  await finishRun(h, "sesA", 90_000)
  assert.equal(h.logs.length, 1)
  assert.match(h.logs[0], /was not sent/)
})

test("event kinds can be toggled off", async () => {
  const h = makeHandlers({ options: { events: { idle: false, error: false, permission: false, question: false } } })
  await finishRun(h, "sesA", 90_000)
  await h.handlers.onEvent(event("session.execution.failed", { sessionID: "sesB", error: { type: "x", message: "y" } }))
  await h.handlers.onEvent(event("permission.asked", { id: "p1", sessionID: "sesC", action: "shell", resources: [] }))
  h.advance(10_000)
  h.handlers.onQuestion({ tool: "question", sessionID: "sesD", input: { questions: [{ question: "Q?" }] } })
  assert.equal(h.pushes.length, 0)
})
