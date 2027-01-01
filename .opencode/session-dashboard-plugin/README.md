# opencode-session-dashboard

A telemetry panel for OpenCode sessions, in two forms:

- **Terminal**: the model in use, the configured context budget, token usage,
  throughput, cache hit rate, cost, compaction history, and the subagent tree.
  Its look is a retro-futuristic instrument panel: phosphor green, monospace
  figures, segmented bars, a context sparkline, and thin rules.
- **Desktop app**: a smaller side panel with the model, context, tokens and
  cost, and subagents, in the app's own theme.

It only reads session data. The one exception is the terminal panel's explicit
**Compact** action, which asks OpenCode to compact the current session.

## What the terminal panel shows

- **Model** — provider/model plus the active variant, e.g.
  `opencode-go/glm-5.3#max`.
- **Context** — used tokens against the *configured* model budget, not the raw
  model window, plus the auto-compaction ceiling, remaining headroom, and a
  sparkline of the session's assistant steps. The line starts at zero and
  resets to zero at each completed compaction, so the fill before and after
  every compaction is visible. Compaction points are marked, and the panel
  shows how many compactions have run and how long ago the last one ran.
- **Tokens** — input, output, cache read, cache write, cumulative total, cache
  hit rate, average generation throughput, and — when the host reports
  first-token timing — average prefill throughput.
- **Cost** — this session, its subagents, and the combined total.
- **Subagents** — running/idle state, agent name and title, model, elapsed
  time, tokens, cost, and per-subagent context usage. Nested subagents are
  indented under their parent with tree connectors. Running agents come
  first; the list is capped at the most recent eight by default, with a
  `+N more` count. Click a row, or select it with `j`/`k` and press `enter`,
  to open that subagent's session.

The plugin only reads session data and keeps no state of its own. The one
write action is the explicit **Compact** control, which calls OpenCode's
`session.compact` for the current session; nothing compacts automatically
unless you press it.

## Install

Add the package to the `plugins` array in `opencode.json`:

```json
{
  "plugins": [
    {
      "package": "/opt/stacks/.opencode/session-dashboard-plugin",
      "options": {
        "tui": { "panel": true, "footer": true },
        "gui": { "panel": true, "composerPill": true }
      }
    }
  ]
}
```

Then check that the host sees it:

```sh
opencode plugin list
```

The package exposes three entrypoints:

| Export | Purpose |
| --- | --- |
| `.` | No-op server part; keeps the plugin id stable (`session-dashboard`). |
| `./tui` | Terminal UI panel, sidebar section and footer, and `/dashboard` command. |
| `./gui-experimental` | Desktop side panel, command, and composer pill: `gui/plugin.toml` and the built `gui/init.js`. |

The TUI and GUI are independent. If the experimental GUI API changes, the TUI
keeps working.

## TUI

- `/dashboard` (alias `/dash`) opens the panel.
- `ctrl+shift+d` opens it from anywhere.
- The command palette entry is **Open session dashboard**.
- The regular sidebar gets a compact telemetry section: model and status,
  context bar and sparkline, tokens, cache hit rate, generation/prefill
  throughput, cost, and the first few subagents. Click the section header
  (`TELEMETRY ↗`) to open the full panel; click a subagent row to open that
  session. With `tui.panel: false`, the header has no arrow or panel action.
- The regular sidebar's vertical scrollbar is hidden; wheel/trackpad scrolling
  still works. The transcript scrollbar is untouched.
- The sidebar footer keeps a one-line summary: context %, used/limit, total
  cost, running subagent count, and a `LIVE` marker.

Panel keys while focused:

| Key | Action |
| --- | --- |
| `r` | Refresh session data |
| `c` | Request session compaction (or click `[C] COMPACT` in the context section) |
| `f` | Toggle fullscreen |
| `j` / `k` | Move the subagent selection |
| `enter` | Open the selected subagent session |

The panel scrolls when the terminal is short; the footer stays fixed.

## Desktop GUI

The app asks you to enable the plugin before it first runs, and asks again
whenever the files in `gui/` change.

- The **Session dashboard** side panel shows the model, context used against
  the configured budget, tokens, cost, and subagents. Click a subagent to open
  its session.
- The command palette has **Open session dashboard**
  (`mod+shift+d`, `/dashboard`).
- A composer pill shows context % and used tokens; clicking it opens the
  panel. It changes tone at 75% and 90%.

The panel updates on server events. `gui/init.js` is built from `src/gui/` and
`src/shared/`; rebuild it after changing either:

```sh
npm run build
```

## Options

All options are optional and live under the plugin's `options` object.

| Option | Type | Default | Meaning |
| --- | --- | --- | --- |
| `refreshMs` | number | `1000` | TUI live-refresh interval while the session or a subagent is running. |
| `maxSubagentDepth` | number | `2` | How many subagent levels to include: `1` includes direct children, `2` includes grandchildren; `0` excludes subagents. |
| `maxSubagents` | number | `8` | How many subagent rows to show. Running agents are kept first; `0` shows all. |
| `contextLimit` | `"input-window"` \| `"context"` \| number | `"input-window"` | Which model limit is the context denominator, or a fixed token override. |
| `compactionBuffer` | number \| string | auto | Tokens reserved below the window before compaction. A string like `"15%"` is a percentage. |
| `showSubagentContext` | boolean | `true` | Show per-subagent context bars in the TUI. |
| `tui.panel` | boolean | `true` | Register the TUI session panel. |
| `tui.sidebar` | boolean | `true` | Register the compact dashboard section in the regular session sidebar. |
| `tui.footer` | boolean | `true` | Register the TUI sidebar footer. |
| `tui.compact` | boolean | `true` | Enable the `c` compact action and the context-section button in the TUI. |
| `gui.panel` | boolean | `true` | Register the GUI side panel and command. |
| `gui.composerPill` | boolean | `true` | Register the GUI composer pill. |

The terminal styling is fixed; there is no theme option.

## Context math

The denominator is the configured model budget, not the model's maximum
context window. This mirrors OpenCode's compaction logic:

1. `inputWindow = min(limit.input, limit.context)` when both are present,
   otherwise `limit.input || limit.context`.
2. The auto-compaction ceiling subtracts a reserve from that window. The
   default reserve is 15% of the window, with a minimum of 16k tokens; a
   `compactionBuffer` option overrides it.
3. Context used is the last assistant step after the last completed
   compaction and before the revert boundary:
   `input + cache.read + cache.write`.
4. The sparkline starts at zero at the session start and resets to zero at
   each completed compaction, so it shows the fill before and after every
   compaction. It is trimmed to the panel width.
5. Generation throughput is
   `(output + reasoning) / (streamed - (firstToken ?? created))`, summed over
   the session. Prefill throughput is
   `(input + cache.write) / (firstToken - created)` and is only shown when the
   host reports `firstToken`; cache reads are excluded because they are served
   from the KV cache rather than prefilled again. It is a session-wide average
   that includes time-to-first-token overhead, including cache-only requests
   that process zero new tokens, so it can sit below a model's raw
   prompt-processing rate measured on one large prompt.
6. Cache hit rate is
   `cache.read / (input + cache.read + cache.write)`.

A session on the default model names no model itself, so the model of its
latest reply is used. If a model reports no usable limit, the panel shows `—` rather than inventing
a number. `contextLimit` can force a fixed budget when a provider's metadata
is wrong.

## Compatibility

- `@opencode/plugin` is pinned to `2.7.0`.
- The TUI setup checks key UI APIs before registering. These checks do not
  validate the complete data API, so an incompatible future host may still fail
  when rendering.
- The GUI part is experimental by OpenCode's own naming
  (`./gui-experimental`) and targets plugin contract 1.23. A GUI API break
  cannot disable the TUI.
- The app provides `@opencode/plugin` and `@opencode/ui`, so they are not
  bundled into `gui/init.js`. `effect`, `solid-js`, and `@opentui/*` are peer
  dependencies for the TUI.
- Hiding the regular sidebar scrollbar is a best-effort compatibility shim, not
  a supported host API. It finds the nearest enclosing `ScrollBoxRenderable`,
  verifies that it sits inside the host's fixed 42-column sidebar, hides only
  its vertical bar, and restores the host's auto-visibility policy on cleanup.
  If a future host changes the sidebar structure or width, the guard makes the
  shim do nothing rather than hide the transcript scrollbar. Wheel scrolling is
  handled by the scrollbox itself and is unaffected.
- Subagent rows navigate with `ui.router.navigate()` directly. Do not route
  them through `ui.tabs.focus()`: the host resolves that through
  `session.root()`, so a subagent click would navigate back to the parent
  session and the row would appear unclickable.

## Development

```sh
npm install
npm run typecheck   # GUI and TUI TypeScript projects
npm test            # unit tests for usage, context, speed, formatting, sessions
npm run build       # gui/init.js
npm run dev         # rebuild the GUI bundle on change
```

The shared core lives in `src/shared/`; the TUI in `src/tui/`; the GUI in
`src/gui/`. The static design mockup is in `mockup/`.

## License

Private / local use.
