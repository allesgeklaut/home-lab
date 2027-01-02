import plugin = require("@opencode/plugin")
import ui = require("@opencode/ui")
import { formatCost, formatModel, formatPercent, formatTokens } from "../shared/format.js"
import { buildModelFromData } from "../shared/model.js"
import { visibleSubagents } from "../shared/sessions.js"
import type { DashboardModel, DashboardOptions, SubagentNode } from "../shared/types.js"
import { createData } from "./data.js"

// Server events after which the numbers can differ; streaming deltas are not among them.
const CHANGES =
  /^session\.(created|updated|deleted|renamed|forked|step\.(started|ended|failed)|execution\.|usage\.|compaction\.(ended|failed)|revert\.|model\.|moved)/

const tone = (ratio = 0) => (ratio >= 0.9 ? "danger" : ratio >= 0.75 ? "warning" : "success")

function render(model: DashboardModel, max: number, open: (sessionID: string) => UiHandler): UiNode {
  const { context, usage } = model
  const agents = visibleSubagents(model.subagents, max)
  const weak = (text: string) => ui.text(text, { color: "text-weak", size: 11, wrap: true })
  const title = (text: string) => ui.text(text, { color: "text-strong", weight: "semibold" })

  const agent = (node: SubagentNode) =>
    ui.col(
      {
        key: node.session.id,
        pad: 8,
        gap: 2,
        ml: (node.depth - 1) * 12,
        radius: 6,
        fill: "surface-2",
        hover: "surface-hover",
        cursor: "pointer",
        focusable: true,
        role: "button",
        label: "Open subagent session",
        onPress: open(node.session.id),
      },
      [
        ui.text(node.session.title || node.session.agent || "subagent", { truncate: true }),
        weak(
          `${node.status === "running" ? "Running · " : ""}${formatModel(node.session.model, node.model)}` +
            ` · ${formatTokens(node.usage.total)} · ${formatCost(node.session.cost)}`,
        ),
      ],
    )

  return ui.col({ pad: 12, gap: 16, h: "100%", scrollY: true }, [
    ui.col({ gap: 4 }, [
      title("Model"),
      ui.text(formatModel(model.session.model, model.model), { mono: true, wrap: true }),
    ]),
    ui.col({ gap: 6 }, [
      title("Context"),
      ui.text(
        `${formatPercent(context.percent, 0)} · ${formatTokens(context.used)} / ` +
          (context.limit > 0 ? formatTokens(context.limit) : "—"),
        { mono: true },
      ),
      ui.progressBar({ value: context.percent ?? 0, max: 1, tone: tone(context.percent), height: 6 }),
    ]),
    ui.col({ gap: 4 }, [
      title("Tokens and cost"),
      ui.text(`${formatTokens(usage.input)} in · ${formatTokens(usage.output)} out`, { mono: true }),
      weak(`cache ${formatTokens(usage.cacheRead)} read, ${formatTokens(usage.cacheWrite)} written`),
      ui.text(formatCost(model.totalCost), { mono: true }),
      model.subagentCost > 0 && weak(`of which subagents ${formatCost(model.subagentCost)}`),
    ]),
    agents.total > 0 &&
      ui.col({ gap: 6 }, [
        title(`Subagents · ${agents.running} running, ${agents.total} total`),
        ...agents.visible.map(agent),
        agents.hidden > 0 && weak(`+${agents.hidden} more`),
      ]),
  ])
}

module.exports = plugin.defineWindow<DashboardOptions>((ctx) => {
  const options = ctx.options
  const server = ctx.GetService("Server")
  const changed = ctx.CreateSignal()
  let revision = 0
  const data = createData(server, () => String(revision))
  const build = (sessionID: string) => buildModelFromData(data, sessionID, options)
  const open = () => ctx.GetService("Layout").OpenPanel("dashboard")

  server.OnEvent("session.").Connect((event) => {
    if (!CHANGES.test(event.type)) return
    revision++
    changed.Fire()
  })

  if (options.gui?.panel === false) return

  ctx.AddPanel({
    id: "dashboard",
    title: "Session dashboard",
    description: "Model, context, tokens, cost, and subagents",
    icon: "monitor",
    width: 360,
    render(view, props) {
      const model = build(props.sessionId)
      if (!model) return ui.col({ pad: 12 }, [ui.text("Waiting for session data…", { color: "text-weak" })])
      return render(model, options.maxSubagents ?? 8, (sessionID) =>
        view.Handler(() => {
          ctx.GetService("Tabs").Open({ sessionId: sessionID })
        }),
      )
    },
  })

  ctx.AddCommand({
    id: "open",
    title: "Open session dashboard",
    group: "Session",
    section: "session",
    bind: "mod+shift+d",
    slash: { name: "dashboard" },
    requiresSession: true,
    run: open,
  })

  if (options.gui?.composerPill !== false) {
    ctx.AddComposerPill({
      id: "context",
      order: 20,
      show(props) {
        const model = build(props.sessionId)
        if (!model) return undefined
        const percent = model.context.percent
        return {
          label: `${formatPercent(percent, 0)} · ${formatTokens(model.context.used)}`,
          icon: "monitor",
          tone: tone(percent),
          title: `Session dashboard · ${formatCost(model.totalCost)}`,
        }
      },
      run: open,
    })
  }
})
