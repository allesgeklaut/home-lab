# Runner (OpenCode SDK)

Headless security-watch daily triage runner: an in-process OpenCode host with
a locked-down agent that uses only the keyless built-in websearch
(`provider: "random"`) and the local `qwen3.8-flash-next`. It scans mandated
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

A repair round continues the same agent session: `--resume <session id>
--message <text>` re-prompts it with the exact validation errors and no
research inputs. The session keeps its context, events append to the same
log, and a round that adds no new searches is allowed (the validator owns
the evidence check over the full events log).

| Exit code | Meaning |
| --- | --- |
| 0 | ok |
| 2 | usage or input error |
| 3 | contract failure: no successful websearch, or `report.json` missing/invalid |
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

- `run.ts` — runner CLI; counts successful websearch executions fail-closed.
- `opencode.json` — the `security-watch` agent: websearch-only, deny-all
  permissions with workspace-relative allows (`read **`, `edit .state/**`),
  model `llama-cpp/qwen3.8-flash-next`, `steps: 60`.
- `.state/runs/<stamp>/` — per-run artifacts (gitignored): `scope.json`,
  `standing.json`, `triage.json`, `report.json`, `events.jsonl`, `runner.log`.
