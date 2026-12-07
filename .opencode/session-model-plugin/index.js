import { createSwitchModelTool } from "./switch-model.js"
import { createGetSessionModelTool } from "./get-session-model.js"
import { createFirstPromptRouter } from "./first-prompt-router.js"
import { createRoutingInstruction, isAuto } from "./routing-handoff.js"

export default {
  id: "session-model",
  async setup(ctx) {
    await ctx.tool.transform((editor) => {
      editor.add(createSwitchModelTool(ctx))
      editor.add(createGetSessionModelTool(ctx))
    })
    if (ctx.options?.routing && ctx.options.routing.enabled !== false) {
      await ctx.model.transform((editor) => {
        const models = editor.list("openai")
        const auto = models.find(isAuto)
        const fallback = auto && models.find((model) => model.id === auto.modelID && !isAuto(model))
        if (!fallback) return
        // The subscription catalog lists upstream IDs, not this local alias.
        editor.update(auto.providerID, auto.id, (draft) => {
          draft.enabled = fallback.enabled
          draft.cost = fallback.cost
        })
      })
      await ctx.session.hook("prompt", createFirstPromptRouter(ctx))
      await ctx.session.hook("context", createRoutingInstruction(ctx))
    }
  },
}
