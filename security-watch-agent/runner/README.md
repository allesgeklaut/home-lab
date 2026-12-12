# Runner (OpenCode SDK)

Headless security-watch daily review runner: an in-process OpenCode host with
a locked-down agent that uses only the keyless built-in websearch
(`provider: "random"`) and the local model route named in `opencode.json`.
The agent submits findings, checked component IDs, and a run overview as
separate JSON lines in `research.jsonl`. Python assembles the final
`report.json`, filling installed versions from the inventory, merging
citations, and deriving evidence IDs. It validates the assembled report
against the evidence ledger and receipts before publishing.

The host Node is EOL v18; the runner uses bun, installed user-level at
`~/.bun/bin/bun` (`curl -fsSL https://bun.sh/install | bash`). The
orchestrator resolves that path absolutely, so cron's minimal PATH suffices.

## Run

```bash
cd /opt/stacks/security-watch-agent/runner
bun install                   # once

bun run run.ts --dry-run --inventory ../fixtures/inventory.json
bun run run.ts --inventory <inventory.json> [--run-dir <path>] \
  [--facts <facts.json>] [--standing <path>] \
  [--deadline <seconds>] [--events-log <path>]
```

`--inventory` is the full sanitized mapped instance inventory. `--facts`
carries the collector's per-instance advisory receipts and the `attention`
list; without it the facts are empty (probe/dry-run compatibility).
`--standing` is a JSON list of items to re-verify. `--dry-run` also proves
the agent resolves: it starts the embedded host with the production config
and binds a session to the configured agent without sending any prompt, so
a broken `opencode.json` fails in seconds instead of in a live run.
For a real manual invocation, put the input files and output directory
under `runner/.state/`. Each session can read its own inputs and can write
only its own `research.jsonl`. A direct runner invocation produces that
submission; the Python orchestrator writes the assembled report.

Real runs are launched without `EXA_API_KEY`/`OPENCODE_ENABLE_EXA` in the
environment so the built-in websearch stays keyless. `--events-log` records
every SDK event as JSONL; it is also the input for offline re-validation.

The runner speaks a turn protocol: after each agent turn it prints one
JSON summary line (`ok`, `searches`, `research`, `session`, `elapsed_ms`)
and then reads stdin. Each stdin line is a JSON `{"text": "..."}` repair
message re-prompted to the same in-process session; EOF ends the run
cleanly, and a manual run (TTY stdin) exits after the first turn. Sessions
are process-bound in the embedded host, so repair rounds must happen this
way: the orchestrator validates between turns and sends errors with the
affected line numbers when available (up to five rounds within the shared
deadline). A readable submission with malformed JSON still reaches Python.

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
| 3 | turn failure: agent execution failed, or `research.jsonl` couldn’t be read |
| 4 | deadline exceeded |

## Validate a run offline

```bash
cd /opt/stacks/security-watch-agent
.venv/bin/python -m security_watch.runner_validate \
  --report <path to research.jsonl or report.json> \
  --inventory <the run's full inventory file> \
  --facts <the run's facts.json> \
  --events <path to events.jsonl>
```

Reconstructs the evidence ledger from the event log and judges the report:
findings must name real instances, citations must resolve to recorded
search results or receipt URLs, receipt-affected instances must be covered,
and an all-clear needs at least one successful search. Evidence IDs are
derived from the report's cited URLs against the ledger; citations the
ledger never saw fail the contract. `degraded` lists any check that could
not run.

## Layout

- `run.ts` — runner CLI and turn-protocol session holder; counts websearch
  executions for the turn summaries.
- `opencode.json` — the `security-watch` agent: deny-all permissions with
  websearch allowed. `run.ts` adds each session's file permissions.
  The model route and step bound live in this file.
- `.state/runs/<stamp>/` — per-run staging artifacts (gitignored):
  `standing.json`, `research.jsonl`, `runner.log`; the full events log lives at
  `<state>/runs/<stamp>/events.jsonl` (written by the orchestrator via
  `--events-log`), and the run archive at `<state>/runs/<stamp>/` holds
  `facts.json`, `inventory.json`, the raw `research.jsonl`, and the validated
  `report.json` if the run succeeded.
