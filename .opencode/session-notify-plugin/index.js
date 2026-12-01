// session-notify — push OpenCode session events to ntfy.
//
// Finished runs, errors, permission asks and agent questions become phone
// notifications on the configured topic. See README.md for behavior and
// the full option list.

import { parseOptions } from "./options.js"
import { createPublisher } from "./ntfy.js"
import { createHandlers } from "./handlers.js"

const warn = (message) => console.warn(`[session-notify] ${message}`)

// Subscribing with `types` keeps the stream to the events this plugin uses.
const TYPES = [
  "session.created",
  "session.renamed",
  "session.deleted",
  // inbox.enqueued is always located: it seeds the session->location registry
  // that attributes the unlocated execution events.
  "session.inbox.enqueued",
  "session.execution.started",
  "session.execution.succeeded",
  "session.execution.failed",
  "session.execution.interrupted",
  "permission.asked",
  "permission.replied",
]

// One live instance per location directory, shared by every copy of this
// plugin in the server process: a same-location reload replaces its own
// predecessor, but two locations must never disable each other's streams.
const INSTANCES = Symbol.for("session-notify.instances")

export default {
  id: "session-notify",
  async setup(ctx) {
    const options = parseOptions(ctx.options)
    const instances = (globalThis[INSTANCES] ??= new Map())
    const previous = instances.get(ctx.location.directory)
    if (typeof previous?.stop === "function") previous.stop()

    const controller = new AbortController()
    const publisher = createPublisher({ options })
    const handlers = createHandlers({
      options,
      publisher,
      deps: {
        log: warn,
        directory: ctx.location.directory,
        now: () => Date.now(),
        getSession: (sessionID) => ctx.session.get({ sessionID }),
      },
    })

    if (typeof ctx.event?.subscribe === "function") {
      const stream = ctx.event.subscribe({ types: TYPES, signal: controller.signal })
      void (async () => {
        for await (const event of stream) handlers.onEvent(event)
      })().catch(() => {
        if (!controller.signal.aborted) warn("event stream ended; notifications are disabled until reload")
      })
    } else {
      warn("event subscription is unavailable; notifications are disabled")
    }

    let toolHook
    if (options.events.question && typeof ctx.tool?.hook === "function") {
      try {
        toolHook = await ctx.tool.hook("execute.before", (event) => {
          void handlers.onQuestion(event).catch(() => warn("question notification failed"))
        })
      } catch {
        warn("could not register the question hook; question notifications are disabled")
      }
    }

    const entry = { stop: undefined }
    const stop = () => {
      if (instances.get(ctx.location.directory) === entry) instances.delete(ctx.location.directory)
      controller.abort()
      handlers.dispose()
    }
    entry.stop = stop
    instances.set(ctx.location.directory, entry)

    return async () => {
      stop()
      await toolHook?.dispose?.()
    }
  },
}
