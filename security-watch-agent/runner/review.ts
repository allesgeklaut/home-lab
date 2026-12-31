import type { Plugin } from "@opencode/plugin";
import { createInterface } from "node:readline/promises";

const WRAP_UP_SECONDS = 900;
const WRAP_UP = "Time is nearly up: stop researching. Submit findings for what you "
  + "have checked, record your decisions and call finish_review now. What you do "
  + "not reach stays open.";
const secondsLeft = (deadline: number) =>
  Math.max(0, Math.floor((deadline - Date.now()) / 1000));

// One reader for both tool replies and between-turn repair messages. Parallel
// SDK calls queue here so a reply can never be consumed by another tool.
export class Channel {
  private lines = createInterface({ input: process.stdin });
  private iterator = this.lines[Symbol.asyncIterator]();
  private tail = Promise.resolve();
  close() { this.lines.close(); }
  async receive() {
    const next = await this.iterator.next();
    return next.done ? undefined : JSON.parse(next.value);
  }
  call(method: string, input: unknown) {
    const result = this.tail.then(async () => {
      process.stdout.write(JSON.stringify({ method, input }) + "\n");
      const reply = await this.receive();
      if (!reply || !("result" in reply)) throw Error("missing Python tool reply");
      return reply.result;
    });
    this.tail = result.then(() => undefined, () => undefined);
    return result;
  }
}

// Web searches each agent may make in one run; further calls fail.
export const SEARCH_BUDGET: Record<string, number> = { "security-news": 16, "security-watch": 42 };

export function reviewPlugin(
  channel: Pick<Channel, "call">, deadline: number, used = new Map<string, number>(),
): Plugin.Plugin {
  return {
    id: "security-watch-review",
    async setup(ctx) {
      const tools = await channel.call("schemas", {});
      const own = new Set<string>(tools.map((tool: { name: string }) => tool.name));
      await ctx.tool.transform(editor => {
        for (const { name, description, input } of tools) {
          editor.add({
            name, description, input,
            async execute(args) {
              // These replies are JSON that diagnostics parse, so the time
              // left goes inside them.
              const reply = await channel.call(name, args);
              const seconds = secondsLeft(deadline);
              return { content: JSON.stringify({
                ...reply, seconds_left: seconds,
                ...(seconds <= WRAP_UP_SECONDS ? { time_warning: WRAP_UP } : {}),
              }) };
            },
          });
        }
      });
      // Normalize case and alternate IP spellings before SDK permission matching.
      await ctx.tool.hook("execute.before", event => {
        if (event.tool === "webfetch") {
          const input = event.input as { url: string };
          input.url = new URL(input.url).href;
        }
      });
      await ctx.tool.hook("execute.before", event => {
        if (event.tool === "websearch" && event.agent in SEARCH_BUDGET) {
          const n = (used.get(event.sessionID) ?? 0) + 1;
          used.set(event.sessionID, n);
          if (n > SEARCH_BUDGET[event.agent]) {
            throw Error(`Search budget used up (${SEARCH_BUDGET[event.agent]}). Save what you have; disclose what is left.`);
          }
        }
      });
      // Every tool reply carries the time left: a long stretch of reading or
      // saving must not run into the limit unannounced.
      await ctx.tool.hook("execute.after", async event => {
        if (event.status !== "completed" || own.has(event.tool)) return;
        const { content } = event.result;
        let text = "";
        if (event.tool === "websearch" || event.tool === "webfetch") {
          const index = event.tool === "webfetch"
            ? await channel.call("fetch_index", event.input)
            : await channel.call("search_index", { content });
          text = "\nEligible primary results (reference to title): " + JSON.stringify(index);
        }
        const seconds = secondsLeft(deadline);
        text += "\nReview time remaining in seconds: " + seconds
          + (seconds <= WRAP_UP_SECONDS ? ". " + WRAP_UP : "");
        event.result = {
          ...event.result,
          content: typeof content === "string"
            ? content + text : [...(content ?? []), { type: "text", text }],
        };
      });
    }
  };
}
