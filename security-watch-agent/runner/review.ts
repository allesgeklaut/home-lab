import type { Plugin } from "@opencode/plugin";
import { createInterface } from "node:readline/promises";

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

export function reviewPlugin(channel: Pick<Channel, "call">, deadline: number): Plugin.Plugin {
  return {
    id: "security-watch-review",
    async setup(ctx) {
      const tools = await channel.call("schemas", {});
      await ctx.tool.transform(editor => {
        for (const { name, description, input } of tools) {
          editor.add({
            name, description, input,
            async execute(args) {
              return { content: JSON.stringify(await channel.call(name, args)) };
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
      await ctx.tool.hook("execute.after", async event => {
        if (event.status !== "completed") return;
        if (event.tool !== "websearch" && event.tool !== "webfetch") return;
        const { content } = event.result;
        const index = event.tool === "webfetch"
          ? await channel.call("fetch_index", event.input)
          : await channel.call("search_index", { content });
        const seconds = Math.max(0, Math.floor((deadline - Date.now()) / 1000));
        const text = "\nEligible primary results (reference to title): " + JSON.stringify(index)
          + "\nReview time remaining in seconds: " + seconds
          + (seconds <= 300 ? ". Finalize saved work and disclose unresolved items." : "");
        event.result = {
          ...event.result,
          content: typeof content === "string"
            ? content + text : [...(content ?? []), { type: "text", text }],
        };
      });
    }
  };
}
