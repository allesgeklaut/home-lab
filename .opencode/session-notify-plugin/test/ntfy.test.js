import test from "node:test"
import assert from "node:assert/strict"

import { createPublisher, clip, sanitizeError } from "../ntfy.js"

const baseOptions = {
  server: "http://127.0.0.1:10000",
  topic: "opencode",
  tokenFile: "/opt/secrets/ntfy.token",
  timeoutMs: 5_000,
}

const makePublisher = ({ token = "tk_test", fetchImpl, readFile } = {}) => {
  const calls = []
  const logs = []
  const publisher = createPublisher({
    options: baseOptions,
    deps: {
      fetch: fetchImpl ?? (async (url, init) => { calls.push({ url, init }); return { ok: true, status: 200 } }),
      readFile: readFile ?? (async () => `${token}\n`),
      log: (message) => logs.push(message),
    },
  })
  return { publisher, calls, logs }
}

test("publishes one JSON POST to the server root with the topic in the body", async () => {
  const { publisher, calls } = makePublisher()
  const result = await publisher.publish({
    kind: "idle",
    title: "stacks · Build",
    message: "Finished after 2m · 17:42",
    priority: 3,
    tags: ["✅"],
  })
  assert.equal(result.sent, true)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, "http://127.0.0.1:10000")
  assert.equal(calls[0].init.method, "POST")
  assert.equal(calls[0].init.headers.authorization, "Bearer tk_test")
  assert.deepEqual(JSON.parse(calls[0].init.body), {
    topic: "opencode",
    title: "stacks · Build",
    message: "Finished after 2m · 17:42",
    priority: 3,
    tags: ["✅"],
  })
})

test("the token is re-read and trimmed on every publish", async () => {
  let current = "tk_one"
  const { publisher, calls } = makePublisher({ readFile: async () => `${current}\n` })
  await publisher.publish({ kind: "idle", title: "t", message: "m" })
  current = "tk_two"
  await publisher.publish({ kind: "idle", title: "t", message: "m" })
  assert.equal(calls[0].init.headers.authorization, "Bearer tk_one")
  assert.equal(calls[1].init.headers.authorization, "Bearer tk_two")
})

test("token file problems pause notifications with one warning until recovery", async () => {
  let fail = true
  const { publisher, calls, logs } = makePublisher({
    readFile: async () => {
      if (fail) throw new Error("ENOENT")
      return "tk_ok\n"
    },
  })
  assert.equal((await publisher.publish({ kind: "idle", title: "t", message: "m" })).sent, false)
  assert.equal((await publisher.publish({ kind: "idle", title: "t", message: "m" })).sent, false)
  assert.equal(logs.length, 1)
  assert.match(logs[0], /token file/)
  fail = false
  assert.equal((await publisher.publish({ kind: "idle", title: "t", message: "m" })).sent, true)
  assert.equal(calls.length, 1)
  fail = true
  assert.equal((await publisher.publish({ kind: "idle", title: "t", message: "m" })).sent, false)
  assert.equal(logs.length, 2)
})

test("an empty token file pauses notifications", async () => {
  const { publisher, logs } = makePublisher({ token: "  " })
  assert.equal((await publisher.publish({ kind: "idle", title: "t", message: "m" })).sent, false)
  assert.equal(logs.length, 1)
  assert.match(logs[0], /empty/)
})

test("HTTP failures never throw, and the token never reaches the logs", async () => {
  const { publisher, logs } = makePublisher({ fetchImpl: async () => ({ ok: false, status: 403 }) })
  assert.equal((await publisher.publish({ kind: "error", title: "t", message: "m" })).sent, false)
  assert.equal(logs.length, 1)
  assert.match(logs[0], /403/)
  assert.ok(!logs[0].includes("tk_test"))
})

test("a stalled publish times out and is contained", async () => {
  const logs = []
  const publisher = createPublisher({
    options: { ...baseOptions, timeoutMs: 50 },
    deps: {
      fetch: () => new Promise(() => {}),
      readFile: async () => "tk_test\n",
      log: (message) => logs.push(message),
    },
  })
  const at = Date.now()
  assert.equal((await publisher.publish({ kind: "idle", title: "t", message: "m" })).sent, false)
  assert.ok(Date.now() - at < 2_000)
  assert.ok(logs.length >= 1)
})

test("fetch rejections are contained", async () => {
  const { publisher, logs } = makePublisher({
    fetchImpl: async () => { throw new TypeError("network down") },
  })
  assert.equal((await publisher.publish({ kind: "idle", title: "t", message: "m" })).sent, false)
  assert.equal(logs.length, 1)
  assert.match(logs[0], /TypeError/)
})

test("clip collapses whitespace and prefers word boundaries", () => {
  assert.equal(clip("a b   c\n\nd", 10), "a b c d")
  assert.equal(clip("word word word word", 10), "word word…")
  assert.equal(clip("xxxxxxxx xx", 9), "xxxxxxxx…")
  assert.ok(clip("x".repeat(100), 10).endsWith("…"))
  assert.equal(clip("short", 10), "short")
})

test("sanitizeError keeps type and message on one line", () => {
  assert.equal(sanitizeError({ type: "api_error", message: "line one\nline two" }), "api_error: line one line two")
  assert.equal(sanitizeError(undefined), "error: no additional details")
  assert.equal(sanitizeError({}), "error: no additional details")
})
