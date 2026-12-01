// Minimal ntfy publish client for session-notify.
//
// Publishing is one JSON POST to the configured base URL, with the topic in
// the body so a reverse-proxy path prefix keeps working. The access token
// is re-read from its file on every publish (rotating the file needs no
// restart) and never appears in logs or error messages. Publish never
// throws: a missed buzz must not become a broken session.

import { readFile as defaultReadFile } from "node:fs/promises"

/** Collapse whitespace and clip to `max` characters, preferring a word boundary. */
export const clip = (text, max) => {
  const flat = String(text ?? "").replace(/\s+/g, " ").trim()
  const chars = Array.from(flat)
  if (chars.length <= max) return flat
  const cut = chars.slice(0, max - 1).join("")
  const space = cut.lastIndexOf(" ")
  return `${(space > max * 0.6 ? cut.slice(0, space) : cut).replace(/[\s.,;:!?-]+$/, "")}…`
}

/** One line of control-free text for a title or body. */
export const clean = (text) => String(text ?? "").replace(/[\u0000-\u001f\u007f-\u009f]/g, " ")

/**
 * `type: message` from a structured error, one line, capped. Only the type
 * and the message are used — never a stack trace, HTTP response body or
 * other fields that can be large or sensitive.
 */
export const sanitizeError = (error) => {
  const type = typeof error?.type === "string" && error.type !== "" ? error.type : "error"
  const message =
    typeof error?.message === "string" && error.message.trim() !== "" ? error.message : "no additional details"
  return clip(clean(`${type}: ${message}`), 300)
}

export function createPublisher({ options, deps = {} }) {
  const fetchImpl = deps.fetch ?? ((...args) => globalThis.fetch(...args))
  const readFile = deps.readFile ?? defaultReadFile
  const log = deps.log ?? ((message) => console.warn(`[session-notify] ${message}`))
  let tokenWarned = false

  const publish = async ({ title, message, priority, tags }) => {
    let token
    try {
      token = (await readFile(options.tokenFile, "utf8")).trim()
    } catch {
      if (!tokenWarned) {
        tokenWarned = true
        log(`could not read the ntfy token file (${options.tokenFile}); notifications are paused`)
      }
      return { sent: false }
    }
    if (token === "") {
      if (!tokenWarned) {
        tokenWarned = true
        log(`the ntfy token file is empty; notifications are paused`)
      }
      return { sent: false }
    }
    const headers = {
      "content-type": "application/json",
      authorization: `Bearer ${token}`,
    }
    const body = JSON.stringify({
      topic: options.topic,
      title: clip(clean(title), 80),
      message: clip(clean(message), 300),
      priority,
      tags,
    })
    try {
      // The deadline race covers a transport that never settles and ignores
      // the abort signal; the signal still stops a well-behaved fetch.
      let timer
      const response = await Promise.race([
        fetchImpl(options.server, { method: "POST", headers, body, signal: AbortSignal.timeout(options.timeoutMs) }),
        new Promise((_, reject) => {
          timer = setTimeout(() => reject(new Error("ntfy publish timed out")), options.timeoutMs)
        }),
      ]).finally(() => clearTimeout(timer))
      if (!response.ok) {
        log(`ntfy publish failed with HTTP ${response.status}`)
        return { sent: false }
      }
      tokenWarned = false
      return { sent: true }
    } catch (error) {
      // Only the error name: fetch messages can embed the request URL or payload.
      log(`ntfy publish failed: ${error instanceof Error ? error.name : "unknown error"}`)
      return { sent: false }
    }
  }

  return { publish }
}
