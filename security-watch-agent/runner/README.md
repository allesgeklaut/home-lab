# Runner (OpenCode SDK)

Headless security-watch research runner: an in-process OpenCode host with a
locked-down agent that uses only the keyless built-in websearch
(`provider: "random"`) and the local `qwen3.8-flash-next`, writing an
evidence-backed `report.json`. The report contract (`SecurityReport` +
evidence ledger) is enforced Python-side after the runner exits, not here.

The host Node is EOL v18; the SDK runs on bun through the npx cache — nothing
is installed system-wide.

## Run

```bash
cd /opt/stacks/security-watch-agent/runner
npx -y bun@1 install          # once

npx -y bun@1 run run.ts --dry-run --inventory ../fixtures/inventory.json
npx -y bun@1 run run.ts --inventory <path> [--run-dir <path>] \
  [--deadline <seconds>] [--events-log <path>]
```

Real runs are launched without `EXA_API_KEY`/`OPENCODE_ENABLE_EXA` in the
environment so the built-in websearch stays keyless. `--events-log` records
every SDK event as JSONL; it is also the input for offline re-validation.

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
  --inventory <the same inventory file> \
  --events runner/.state/runs/<run>/events.jsonl
```

Reconstructs the evidence ledger from the event log and enforces the full
report contract. Model-assigned evidence IDs are rebound to ledger evidence
by URL; citations that cannot be rebound fail the contract. `degraded`
lists any check that could not run.

## Layout

- `run.ts` — runner CLI; counts successful websearch executions fail-closed.
- `opencode.json` — the `security-watch` agent: websearch-only, deny-all
  permissions with workspace-relative allows (`read **`, `edit .state/**`),
  model `llama-cpp/qwen3.8-flash-next`, `steps: 60`.
- `.state/runs/<stamp>/` — per-run artifacts (gitignored): `report.json`,
  `events.jsonl`, `runner.log`.
