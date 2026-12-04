# Security Watch Agent

Daily news-driven security triage for the homelab, with standing findings. The
successor replaces the legacy daily watcher and owns the 07:00 cron;
`scripts/security-watch.py` survives only as the imported collection library.

```bash
cd /opt/stacks/security-watch-agent
uv sync --locked
.venv/bin/python -m security_watch.orchestrate            # manual, no alert delivery
.venv/bin/python -m security_watch.orchestrate --notify   # delivery run
```

The orchestrator collects the sanitized inventory, maps it to the bounded
`Inventory` schema, builds a small daily scope, runs the local OpenCode
research runner, validates the report, updates standing/alert state, and
optionally delivers alerts. It does not use the Mistral API.

## Why daily triage

A full 50-component research session in one local-model run failed four live
attempts (compaction, non-convergence, truncated writes, citation drift). The
approved pivot is news-driven triage: a mandated news scan selects the day's
small scope, and standing findings are re-verified every day. A weekly full
sweep is a later phase; chunking is not built here.

## Live verification (manual, 2026-11-30)

One daily-mode run without `--notify` completed cleanly (exit 0): 22 successful
searches, 10-component final scope (9 base + `linux-kernel` added by news
triage), `actionable_findings` with 10 findings, and the dashboard validator
accepted the produced `latest.json`. The run wrote report artifacts only;
`standing.json` and the inventory snapshot were not created, and
`notified.json`, `dependabot.json`, and `coverage_notified.json` were unchanged.
Two earlier live attempts failed closed on model contract misses (overlong
summary/notes, then missing `uncertainty` and citation-budget drift); the
prompt was tightened and later runs passed, including full `--notify` runs
with alerts, standing findings, and dashboard-compatible publication. The
07:00 cron now runs the successor.

A rejected report is mechanical, not a judgment failure: the orchestrator
sends the exact validation errors back over the runner's turn protocol (up
to five repair rounds within the shared deadline), and the agent rewrites
the report from its existing in-process research context. The gate stays
binary — only a fully revalidated report publishes, and an exhausted repair
chain fails closed exactly like a single rejection.

## Flow

1. **Collect** — importlib-loads `scripts/security-watch.py` and calls its
   `collect_inventory`, `advisory_checks`, and `collect_dependabot` with an
   adapter carrying the collection config keys. Collection code is not
   duplicated. OSV/CISA source errors and SSH collection errors become
   partial-run signals and limitations.
2. **Map** — builds the bounded full `Inventory` from the legacy result.
   Running containers need a real version; their `notes` carry the legacy
   exposure text. Python/npm packages, the running host kernel, and host OS
   packages follow. IDs are sanitized and deduplicated; remote host aliases
   are stripped from the prompt-facing components. The component cap is
   `max_components` (50); overflow, skipped unknown versions, collection
   errors, and coverage gaps are recorded as limitations.
3. **Scope** — the day's base scope is the union of:
   - components with open standing findings;
   - components flagged by this run's deterministic OSV/CISA checks;
   - new or changed mapped components, diffed against the last committed
     snapshot at `<state>/inventory.json`.

   The scope is written as a normal `Inventory` to
   `runner/.state/runs/<stamp>/scope.json`, inside the runner's edit-allow
   tree. If no baseline exists, change detection is unavailable and the scope
   is standing plus advisory flags. If the union is empty, one deterministic
   anchor component keeps the contract inventory valid. The snapshot advances
   only after a successful `--notify` run.
4. **Run** — launches `bun run run.ts` in `runner/` with the scope file
   (`--inventory`), a per-run `--run-dir`, `--events-log`, `--standing`, and
   `--triage`, under the configured deadline. `EXA_API_KEY` and
   `OPENCODE_ENABLE_EXA` are removed from the child environment, so websearch
   stays keyless. The user message also carries the full sanitized component
   list (triage reference, not research scope) and the mandated news queries.
   The agent may append evidence-backed news matches to the scope file; it may
   not remove or rewrite existing components.
5. **Containment** — after the runner exits, the final scope must still contain
   every base component and must be a subset of the full mapped inventory,
   with unchanged component objects. A violation is an operational failure.
6. **Validate** — calls `security_watch.runner_validate` programmatically. It
   rebuilds the evidence ledger from the runner events, rebinds evidence IDs
   by cited URL, enforces the `SecurityReport` contract over the final scope,
   and requires every configured news-query substring in a successful search.
   A contract or mandate failure is an operational failure; degraded
   provenance checks are recorded, not hidden.
7. **Report** — writes `reports/<stamp>.json` and `.md`, plus `latest.json`
   and `latest.md`. `latest.json` is dashboard-compatible (see below).
8. **State** — with `--notify`, reconciles standing findings, sends new/changed
   and resolved alerts, then commits state. Without `--notify`, report
   artifacts are written but `standing.json`, `notified.json`,
   `dependabot.json`, `coverage_notified.json`, and the inventory snapshot are
   not mutated.

Exit codes: **0** clean completed run; **2** partial run with a validated
report but source/collection errors; **3** operational failure (runner,
scope containment, validation, mandate, state, or notification).

## Standing findings

`<state>/standing.json` is an open-item map keyed by the finding's canonical
identity: `component_id:GHSA-set` when the finding cites GHSAs, otherwise
`component_id:CVE-set`, otherwise `component_id:title` (see
`security_watch/identity.py`). GHSA wins over CVE so a re-worded finding keeps
its key when a report cites both one day and only the GHSA the next. Each item
stores the finding snapshot (severity, status, advisory, sources,
installed/affected/fixed versions, exploited, confidence, impact,
recommendation), `first_seen`, `last_checked`, and the alert fingerprint
(severity, status).

After a validated run, every reported finding either updates its open item
(refresh snapshot and `last_checked`) or becomes a new item. A finding matches
an open item when their identities are equal or their cited advisory IDs
overlap on the same component, so a re-cited advisory with a drifted ID set
(a CVE one day, its GHSA the next) updates the item under the new key instead
of resolving the old one and re-alerting. A new item or a changed fingerprint
alerts through `notified.json`. An open item is cleared
only when its component is in the final scope, had a successful search in the
run, and no matching finding was reported; it is appended to
`resolved_findings` in `latest.json` with a resolution text and `resolved_at`,
and the notification body lists it. Items without that evidence remain open.

## News queries

`news_queries` in `security_watch/orchestrate.json` is a list of required
substrings for successful websearch queries. The runner prompt requires each
substring verbatim (case-insensitive; the agent may extend the wording), and
the validator rejects the report if any mandate is absent from the events log.
The draft defaults cover recent advisories, ecosystem malware/supply-chain
news, CISA KEV additions, and exploitation in the wild.

## Config

`security_watch/orchestrate.json` is tracked and contains no secrets. The
collection values are ported verbatim from `scripts/security-watch.json`:
`host_alias`, `remote_hosts_file`, `exposure`, `host_packages`,
`host_package_prefixes`, `python_containers`, `state_dir`, `retention_days`,
`ntfy_url`, and `ntfy_token_file`. Runner settings are `deadline_seconds`
(3600, passed to the runner), `max_components` (50; at most 50), and
`news_queries`. The whole run also has an alarm-style bound of
`deadline_seconds + 300`.

The default state directory is `~/.local/state/security-watch`. The config is
read at startup; no option overrides the tracked values.

## Dashboard compatibility

The dashboard at `/opt/stacks/dashboard` reads
`~/.local/state/security-watch/latest.json` through
`app/security_report.py`, which validates the legacy report shape. The
orchestrator conforms without dashboard changes:

- required fields: `checked_at` (tz-aware ISO), `summary`, `checked_components`,
  `limitations`, `findings`, `searches`, `usage`;
- each finding carries nonempty `component`, `advisory`, `title`,
  `installed_version`, `affected_versions`, `fixed_version`, `reason`, `action`,
  `sources`, plus the dashboard enums for `priority`, `status`, `exploited`,
  and `confidence`;
- `inventory` is the raw collected legacy inventory; `advisory_checks` carries
  `osv_matches`, `kev_candidates`, and `errors`; `dependabot` carries `open`
  and `new`; `resolved_findings` appears when items were cleared.

Contract findings map as: `component` ← component ID; `reason` ← impact;
`action` ← recommendation; installed version ← authoritative mapped inventory
version; advisory/affected/fixed/exploited/confidence ← the optional contract
fields with legacy-compatible fallbacks. Status maps `unverified` → `unknown`.
Priority is `act_now` for critical/high confirmed, `update_soon` for high
possible or medium confirmed, otherwise `monitor`. Additive archive keys are
retained by the dashboard. The orchestrator test suite imports the dashboard
validator by absolute path and fails closed if it is missing.

## Mapping policy

Only running containers with a version other than `unknown` are mapped. A
container's display name is its image's application leaf, or the container
name when the image is local/private or the leaf is generic. Packages use the
package name as the component ID, so the same package observed in several
containers collapses to the first version; the deterministic OSV check still
covers every collected package version. Host OS packages follow the curated
`host_packages` order, with `host_package_prefixes` families after it. The
running host kernel is one `OS` component.

The cap cannot hold every collected item. Priority is containers, then
packages, then the kernel, then OS packages. Packages outrank OS packages
because only packages feed the deterministic OSV checks; OS-package research
is advisory-only. Everything dropped is listed in the report's limitations.

The prompt-facing Inventory contains no hostnames, paths, users, SSH targets,
or registry credentials. Remote aliases are removed from IDs, package owners,
and limitations. `latest.json` intentionally carries the raw legacy inventory
for the dashboard, matching the legacy watcher's behavior.

## Runner

`runner/README.md` documents the runner. It is an in-process OpenCode host
with the `security-watch` agent: websearch-only, deny-all permissions with
workspace-relative allows, model `llama-cpp/qwen3.8-flash-next`, 60 steps. It
writes `report.json` and the JSONL event log, counts successful websearch
calls fail-closed, and exits 0/2/3/4 for ok/input/contract/deadline.

The agent's edit allow is workspace-relative (`runner/.state/**`), so the
report and scope file are written under `runner/.state/runs/<stamp>` and
copied to the state run directory. The full mapped inventory, base scope, and
events log are kept in `<state_dir>/runs/<stamp>/`.

## State and alerts

```text
~/.local/state/security-watch/
  latest.json / latest.md
  reports/<stamp>.json / .md
  runs/<stamp>/{inventory.json,base_scope.json,scope.json,report.json,events.jsonl,runner.log}
  standing.json
  inventory.json          # committed full-inventory snapshot
  notified.json
  dependabot.json
  coverage_notified.json
  run.lock
```

`latest.json` is the dashboard archive, a superset of `SecurityReport`; the
strict contract report for a run is `runs/<stamp>/report.json`. `latest.md` is
the human-readable rendering. A failed run keeps the collected inventory and
diagnostics for diagnosis; `report.json` and the latest files are written only
after a successful runner exit, scope containment, and validation.

Recurrence uses `notified.json`, keyed by the canonical finding identity. The
fingerprint is severity and status; sources are recorded in the snapshot but
do not trigger alerts, since the model re-picks URLs between runs. A finding
alerts only when its key is new (no identity match, no advisory-ID overlap
with an open item on the same component) or its fingerprint changed. Legacy
title-keyed state is re-keyed on load and its notified keys are remapped with
it; when several old keys collapse into one, the surviving (most recently
checked) snapshot's delivered fingerprint carries over, so a consistent state
migrates without spurious alerts. Delivered fingerprints written by the
retired source-list format are rewritten in the current severity/status form
when they mirror their standing item's snapshot, so the format change itself
does not re-alert open items. Delivery is recorded only after ntfy
succeeds: manual runs and failed deliveries consume nothing. `dependabot.json`
records branches listed in a successful delivery; `coverage_notified.json`
deduplicates coverage issues the same way. Alerts are urgent when any finding
is critical, or high and confirmed.

Report retention uses `retention_days`, matching the legacy cleanup of
timestamped report files.

## Cron

The successor owns the 07:00 slot; the overseer installed the line in the
user crontab (this repository does not install or manage it):

```
0 7 * * * cd /opt/stacks/security-watch-agent && env -u EXA_API_KEY -u OPENCODE_ENABLE_EXA .venv/bin/python -m security_watch.orchestrate --config security_watch/orchestrate.json --notify > /home/johannes/.local/state/security-watch/last-run.log 2>&1
```

The legacy line was removed in the same edit; `scripts/security-watch.py` is
reachable only as the imported collection library.

## Validation

```bash
cd /opt/stacks/security-watch-agent
.venv/bin/python -m security_watch.runner_validate \
  --report ~/.local/state/security-watch/runs/<stamp>/report.json \
  --inventory ~/.local/state/security-watch/runs/<stamp>/scope.json \
  --events ~/.local/state/security-watch/runs/<stamp>/events.jsonl \
  --mandate "recent CVE advisories"
```

The validator reconstructs the ledger from the event log, rebinds evidence IDs
by cited URL, and enforces the report contract. `--mandate` is repeatable and
requires each substring in a successful search query. `degraded` lists checks
that could not run (for example, no extractable result URLs). Model proximity
to a component is never proof of applicability; findings remain advisory.

## Tests

```bash
uv run --locked pytest -o addopts='' --tb=short
```

The suite is offline: socket guards, no live model, no runner subprocess, no
ntfy delivery, and no reads from `/opt/secrets`. Orchestrator tests inject a
fake legacy collector, runner, validator, and notifier; they cover mapping
policy, sanitization, cap/overflow, scope construction and containment,
standing lifecycle and delivery-on-success, dashboard compatibility,
recurrence, dependabot/coverage state, validation, and exit codes.

## Legacy appendix (superseded)

The earlier `mistral-large-4` prototype (Mistral Agents SDK loop:
`cli.py`, `runner.py`, `search.py`, `usage.py`, `runtime.py`, `wire.py`)
was removed after the OpenCode runner superseded it; git history keeps it.
Its live mode used the paid Mistral API with `MISTRAL_API_KEY` from
`/opt/secrets/mistral.env`, pinned at `mistralai-agents==1.1.3`.

The legacy watcher `scripts/security-watch.py` remains in place only as the
library imported by the orchestrator: its collection/OSV/CISA/Dependabot
functions and its `notify` ntfy transport. Its Mistral research and report
merge/reconciliation code is decommissioned; nothing schedules or calls it
since the cron switch.
