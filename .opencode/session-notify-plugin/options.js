// Option parsing and validation for session-notify.
//
// Invalid configuration throws at setup, so a typo in opencode.json is
// reported when the plugin loads instead of silently dropping notifications.
// Unknown keys only warn: the platform may pass keys we do not know about.

export const DEFAULTS = Object.freeze({
  server: "https://ntfy.johannesnetwork.org",
  topic: "opencode",
  tokenFile: "/opt/secrets/ntfy-backup.token",
  minDurationMs: 60_000,
  quietMs: 30_000,
  permissionDelayMs: 2_000,
  failureQuietMs: 10_000,
  timeoutMs: 5_000,
  events: Object.freeze({ idle: true, error: true, permission: true, question: true }),
})

const EVENT_NAMES = ["idle", "error", "permission", "question"]
const KNOWN = new Set([
  "server",
  "topic",
  "tokenFile",
  "minDurationMs",
  "quietMs",
  "permissionDelayMs",
  "failureQuietMs",
  "timeoutMs",
  "events",
])
const TOPIC_PATTERN = /^[-_A-Za-z0-9]{1,64}$/

const int = (name, value, fallback, min, max) => {
  if (value === undefined) return fallback
  if (typeof value !== "number" || !Number.isInteger(value) || value < min || value > max) {
    throw new Error(`[session-notify] option "${name}" must be an integer between ${min} and ${max}`)
  }
  return value
}

const parseServer = (value) => {
  if (typeof value !== "string" || value.trim() === "") {
    throw new Error(`[session-notify] option "server" must be the ntfy base URL, e.g. "${DEFAULTS.server}"`)
  }
  if (/\s/.test(value)) throw new Error(`[session-notify] option "server" must not contain whitespace`)
  let url
  try {
    url = new URL(value)
  } catch {
    throw new Error(`[session-notify] option "server" is not a valid URL`)
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error(`[session-notify] option "server" must be an http(s) URL`)
  }
  if (url.username !== "" || url.password !== "") {
    throw new Error(`[session-notify] option "server" must not contain credentials`)
  }
  if (url.search !== "" || url.hash !== "") {
    throw new Error(`[session-notify] option "server" must not contain a query or fragment`)
  }
  // Keep a reverse-proxy path prefix, drop trailing slashes.
  return `${url.protocol}//${url.host}${url.pathname.replace(/\/+$/, "")}`
}

export function parseOptions(raw) {
  if (raw !== undefined && (raw === null || typeof raw !== "object" || Array.isArray(raw))) {
    throw new Error(`[session-notify] options must be an object`)
  }
  const options = raw ?? {}
  for (const key of Object.keys(options)) {
    if (!KNOWN.has(key)) console.warn(`[session-notify] ignoring unknown option "${key}"`)
  }

  const topic = options.topic ?? DEFAULTS.topic
  if (typeof topic !== "string" || !TOPIC_PATTERN.test(topic)) {
    throw new Error(`[session-notify] option "topic" must be 1-64 letters, digits, "-" or "_"`)
  }
  const tokenFile = options.tokenFile ?? DEFAULTS.tokenFile
  if (typeof tokenFile !== "string" || tokenFile.trim() === "") {
    throw new Error(`[session-notify] option "tokenFile" must be the path of the ntfy access token file`)
  }

  const rawEvents = options.events ?? {}
  if (typeof rawEvents !== "object" || rawEvents === null || Array.isArray(rawEvents)) {
    throw new Error(`[session-notify] option "events" must be an object`)
  }
  const events = {}
  for (const name of EVENT_NAMES) {
    const value = rawEvents[name]
    if (value !== undefined && typeof value !== "boolean") {
      throw new Error(`[session-notify] option "events.${name}" must be a boolean`)
    }
    events[name] = value !== undefined ? value : DEFAULTS.events[name]
  }

  return {
    server: options.server === undefined ? DEFAULTS.server : parseServer(options.server),
    topic,
    tokenFile,
    minDurationMs: int("minDurationMs", options.minDurationMs, DEFAULTS.minDurationMs, 0, 86_400_000),
    quietMs: int("quietMs", options.quietMs, DEFAULTS.quietMs, 0, 3_600_000),
    permissionDelayMs: int("permissionDelayMs", options.permissionDelayMs, DEFAULTS.permissionDelayMs, 0, 60_000),
    failureQuietMs: int("failureQuietMs", options.failureQuietMs, DEFAULTS.failureQuietMs, 0, 3_600_000),
    timeoutMs: int("timeoutMs", options.timeoutMs, DEFAULTS.timeoutMs, 100, 60_000),
    events,
  }
}
