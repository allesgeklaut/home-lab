import test from "node:test"
import assert from "node:assert/strict"

import { parseOptions, DEFAULTS } from "../options.js"

test("defaults describe this server's ntfy", () => {
  const options = parseOptions({})
  assert.equal(options.server, "https://ntfy.johannesnetwork.org")
  assert.equal(options.topic, "opencode")
  assert.equal(options.tokenFile, "/opt/secrets/ntfy-backup.token")
  assert.equal(options.minDurationMs, 60_000)
  assert.equal(options.quietMs, 30_000)
  assert.equal(options.permissionDelayMs, 2_000)
  assert.equal(options.failureQuietMs, 10_000)
  assert.deepEqual(options.events, { idle: true, error: true, permission: true, question: true })
})

test("server keeps a reverse-proxy prefix and drops trailing slashes", () => {
  assert.equal(parseOptions({ server: "https://ntfy.example.com/ntfy/" }).server, "https://ntfy.example.com/ntfy")
})

test("server rejects non-http schemes, credentials, queries and fragments", () => {
  assert.throws(() => parseOptions({ server: "ftp://x" }), /http\(s\)/)
  assert.throws(() => parseOptions({ server: "https://user:pass@x" }), /credentials/)
  assert.throws(() => parseOptions({ server: "https://x/?a=b" }), /query/)
  assert.throws(() => parseOptions({ server: "https://x/#f" }), /fragment/)
})

test("topic must be a valid ntfy topic", () => {
  assert.throws(() => parseOptions({ topic: "with space" }), /topic/)
  assert.throws(() => parseOptions({ topic: "" }), /topic/)
  assert.equal(parseOptions({ topic: "backup-popos" }).topic, "backup-popos")
})

test("numbers must be integers in range", () => {
  assert.throws(() => parseOptions({ minDurationMs: -1 }), /minDurationMs/)
  assert.throws(() => parseOptions({ minDurationMs: 1.5 }), /minDurationMs/)
  assert.throws(() => parseOptions({ timeoutMs: 99 }), /timeoutMs/)
  assert.equal(parseOptions({ minDurationMs: 0 }).minDurationMs, 0)
})

test("events toggle individually, defaulting to on", () => {
  const options = parseOptions({ events: { idle: false } })
  assert.equal(options.events.idle, false)
  assert.equal(options.events.error, true)
  assert.throws(() => parseOptions({ events: { idle: "no" } }), /events\.idle/)
})

test("options must be an object", () => {
  assert.throws(() => parseOptions([]), /object/)
  assert.throws(() => parseOptions(null), /object/)
})
