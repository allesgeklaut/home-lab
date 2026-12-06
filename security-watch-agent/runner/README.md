# Runner (OpenCode SDK)

Headless security-watch daily triage runner: an in-process OpenCode host with
a locked-down agent that uses only the keyless built-in websearch
(`provider: "random"`) and the local model route named in `opencode.json`. It scans mandated
news, triages it against the full component list, appends evidence-backed
matches to the day's scope file, re-verifies standing items, researches the
final scope, and writes `report.json`. The report contract (`SecurityReport` +
evidence ledger + news mandates) is enforced Python-side after the runner
exits, not here.

The host Node is EOL v18; the runner uses bun, installed user-level at
`~/.bun/bin/bun` (`curl -fsSL https://bun.sh/install | bash`). The
orchestrator resolves that path absolutely, so cron's minimal PATH suffices.

## Run

```bash
cd /opt/stacks/security-watch-agent/runner
bun install                   # once

bun run run.ts --dry-run --inventory ../fixtures/inventory.json
bun run run.ts --inventory <scope.json> [--run-dir <path>] \
  [--standing <path>] [--triage <path>] \
  [--deadline <seconds>] [--events-log <path>]
```

`--inventory` is the final scope file and the contract inventory. The agent may
append news-matched components to it in place. `--standing` is a JSON list of
items to re-verify; `--triage` carries the full sanitized component list and
mandated news queries. Without `--triage`, the scope doubles as the triage
reference and no mandates apply (probe/dry-run compatibility).

Real runs are launched without `EXA_API_KEY`/`OPENCODE_ENABLE_EXA` in the
environment so the built-in websearch stays keyless. `--events-log` records
every SDK event as JSONL; it is also the input for offline re-validation.

The runner speaks a turn protocol: after each agent turn it prints one
JSON summary line (`ok`, `searches`, `report`, `session`, `elapsed_ms`)
and then reads stdin. Each stdin line is a JSON `{"text": "..."}` repair
message re-prompted to the same in-process session; EOF ends the run
cleanly, and a manual run (TTY stdin) exits after the first turn. Sessions
are process-bound in the embedded host, so repair rounds must happen this
way: the orchestrator validates between turns and sends the exact errors
back (up to five rounds within the shared deadline). This process holds the
session and owns no repair policy.

The orchestrator launches the runner with `XDG_CONFIG_HOME`,
`XDG_DATA_HOME`, `XDG_STATE_HOME`, and `XDG_CACHE_HOME` under
`runner/.state/xdg/` (global config and all data paths private), and the
runner creates its embedded host with project-config discovery disabled,
loading only `runner/opencode.json` explicitly. The host repo's
`/opt/stacks/opencode.json` — MCP servers, plugins, providers — never
loads into the runner process, and the agent receives no host AGENTS.md
instructions.

| Exit code | Meaning |
| --- | --- |
| 0 | ok |
| 2 | usage or input error |
| 3 | turn failure: agent execution failed, or `report.json` missing/invalid |
| 4 | deadline exceeded |

## Validate a run offline

```bash
cd /opt/stacks/security-watch-agent
.venv/bin/python -m security_watch.runner_validate \
  --report runner/.state/runs/<run>/report.json \
  --inventory <the same final scope file> \
  --events runner/.state/runs/<run>/events.jsonl \
  --mandate "<required news query substring>"
```

Reconstructs the evidence ledger from the event log and enforces the full
report contract, including each mandated news query in a successful search.
Evidence IDs are derived from the report's cited URLs against the ledger;
citations the ledger never saw fail the contract. `degraded` lists any check
that could not run.

## Layout

- `run.ts` — runner CLI and turn-protocol session holder; counts websearch
  executions for the turn summaries.
- `opencode.json` — the `security-watch` agent: websearch-only, deny-all
  permissions with workspace-relative allows (`read **`, `edit .state/**`);
  the model route and step bound live in this file.
- `.state/runs/<stamp>/` — per-run artifacts (gitignored): `scope.json`,
  `standing.json`, `triage.json`, `report.json`, `events.jsonl`, `runner.log`.
