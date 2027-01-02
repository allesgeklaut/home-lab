# Security Watch Agent

Daily news-driven security triage for the homelab, with standing findings. The
agent owns the 07:00 cron; `scripts/security-watch-collect.py` is the
collection script it imports.

```bash
cd /opt/stacks/security-watch-agent
uv sync --locked
.venv/bin/python -m security_watch.orchestrate            # manual, no alert delivery
.venv/bin/python -m security_watch.orchestrate --notify   # delivery run
```

The orchestrator collects the sanitized instance inventory, maps it to the
bounded `Inventory` schema, runs the local OpenCode research runner with a
simple goal (the report) and all information, validates the report's
honesty, updates standing/alert state, and optionally delivers alerts. It
does not use the Mistral API.

## Daily review

Two sessions share one deadline. The first uses only web search and produces
a public news digest, archived with its source URLs in `news.json`. The
second receives the digest and access to inventory, receipts and standing
findings. It uses native tools to submit findings and coverage decisions
throughout the session. Python validates each finding separately and saves
accepted records in the private run archive. See [the runner guide](runner/README.md)
for isolated evaluation and offline diagnosis.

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

The current runner checks the completed submission independently against
the recorded search events and collector receipts. It can request up to five
correction turns within the shared deadline. Interrupted runs keep their
journal for diagnosis. Only a validated report can be published.

## Time limit

Every tool reply tells the model the time left, and from 15 minutes on tells it
to stop researching and save. If the deadline still passes, code finishes the
report from the journal: saved findings and decisions count, everything else
stays open and is named as not reviewed. The report passes the same validation,
says it is incomplete, is announced by notification, and exits 2. The inventory
baseline is not advanced, so that day's changes count as changes again, the
instances with findings are reviewed again next run, and no weekly check counts
as done. A
partial report needs at least one recorded search (a successful one if it holds
findings); otherwise the run fails as before. Other runner failures are never
salvaged.

## Flow

1. **Collect** — importlib-loads `scripts/security-watch-collect.py` and calls its
   `collect_inventory`, `advisory_checks`, and `collect_dependabot` with an
   adapter carrying the collection config keys. Collection code is not
   duplicated. `advisory_checks` answers the affected-version question
   deterministically: one OSV querybatch for every runtime package and every
   host package (distro ecosystems like `Ubuntu:24.04`/`Debian:13` per host),
   plus the CISA KEV feed, producing per-package **receipts** (advisory ids,
   affected/fixed versions from bounded advisory detail fetches). OSV/CISA
   source errors and SSH collection errors become partial-run signals and
   limitations; a failed receipt query marks its components for agent
   research instead of reading as a clean check. Distro queries go by the
   dpkg **source package** name (Ubuntu/Debian OSV data is source-indexed),
   and only for versions that carry the distro's revision marker
   (`0ubuntu3`, `+deb13u1`); an upstream build (nodesource, docker, vendor
   kernels) is marked `upstream` and never reads as a clean check — it
   falls to the recency ledger instead. The marker is one-directional:
   plain-revision Debian archive builds (e.g. `3.13.5-1`) also miss it and
   fall to the ledger, whose rotation spans roughly a week at the current
   fleet size — a documented detection-delay trade-off for those packages,
   not a false clean. Advisory detail fetches interleave
   across components so one advisory-heavy package cannot starve the
   per-run detail cap.
2. **Map** — builds the bounded `Inventory` from the collected result as
   **instances**: one component per real thing — a container, a package
   inside a container (`<container>-<package>`), or a host's package
   (`<host>-<package>`). Two hosts running `curl` are two components, so an
   advisory always lands on the exact instance it affects; there is no
   cross-host merge to compensate for. Remote containers are host-scoped
   (`<alias>-<app>`). Running containers need a real version; their `notes`
   carry the collected exposure text. IDs are sanitized; only true
   duplicates (the same instance seen twice) collapse. The component cap
   is `max_components` (200, the code ceiling); overflow, skipped
   unknown versions, collection errors, and coverage gaps are recorded as
   limitations.
3. **Facts** — the agent receives the FULL inventory plus all collector
   results; the facts are data, not instructions. The orchestrator builds
   `<state>/runs/<stamp>/facts.json`: per-instance advisory receipts joined
   one-to-one by (origin, name, version) — every receipt row comes from the
   same collected inventory, so every advisory attaches to its instance and
   a row that joins nothing is a disclosed inconsistency, not a design
   state. Receipt status is `affected`/`clean`/`error`/`unchecked`
   (containers, the running kernel, and upstream builds have no advisory
   database speaking for them). A receipt-capable instance without a
   receipt is `error` — never a silent clear. The `attention` list flags
   instances worth a look (affected, errored, KEV-matched, recency-due,
   standing); the agent decides what to do with it. A
   verification ledger (`<state>/verification.json`) rotates ledger
   instances: a new or version-changed instance is due immediately; a
   stale one is due after `recency_days` (7), at most `recency_cap` (8)
   per run, oldest first.
   **Design epochs:** both state files carry `epoch`. Any change to the
   component-id or state scheme bumps `CURRENT_EPOCH`: the first run of a
   new epoch treats today as the baseline (no new/changed history, nothing
   due from history), so a redesign can never produce a research spike.
   State advances only after a successful `--notify` run.
4. **Run** — launches `bun run run.ts` in `runner/` with the full mapped
   inventory (`--inventory`), the facts (`--facts`), a per-run `--run-dir`,
   `--events-log`, and `--standing`, under the configured deadline.
   `EXA_API_KEY` and `OPENCODE_ENABLE_EXA` are removed from the child
   environment, so websearch stays keyless. The agent chooses its searches
   and submits findings, coverage decisions and an overview through tools.
   Python generates `research.jsonl` from the saved journal.
5. **Validate** — calls `security_watch.runner_validate` programmatically.
   It rebuilds the evidence ledger from the runner events, records the
   facts' advisory receipts as a second evidence class, and assembles the
   final report with inventory versions, deduplicated citations, and
   evidence IDs derived by cited URL. Findings
   must name real instances; every cited URL must be a recorded search
   result or a receipt URL; every receipt-affected instance must be
   accounted for — a finding naming it or an explicit disclosure in the
   limitations, with no finding cap to defer behind;
   an all-clear requires at least one successful search and no
   receipt-affected instance. A rejected submission gets up to five repair
   rounds with the errors and the affected records when identifiable.
   Degraded provenance checks are recorded.
6. **Report** — writes `reports/<stamp>.json` and `.md`, plus `latest.json`
   and `latest.md`. `latest.json` is dashboard-compatible (see below).
7. **State** — with `--notify`, reconciles standing findings, sends new/changed
   and resolved alerts, then commits state, including the verification ledger
   (agent-searched ledger instances are marked verified with the current
   version) and the epoch-tagged inventory snapshot. Without `--notify`,
   report artifacts are written but `standing.json`, `notified.json`,
   `dependabot.json`, `coverage_notified.json`, `verification.json`, and the
   inventory snapshot are not mutated.

Exit codes: **0** clean completed run; **2** partial run with a validated
report but source/collection errors; **3** operational failure (runner,
validation, state, or notification).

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
only after an explicit `fixed` or `not_affected` decision with the exact
current version, a reason and a search result attributed to that component.
A fix also requires a change from the recorded prior version.
A known advisory identifier must match the
evidence. A recorded fix release of the same product (the kernel's installed
stable branch, or an explicit `>= x.y.z`) is compared by version instead, and
so are `docker-ce` and `containerd.io` against the item's fix version. Conflicting receipts and matching findings prevent resolution.
Resolved items are appended to
`resolved_findings` in `latest.json` with a resolution text and `resolved_at`,
and the notification body lists it. Items without that evidence remain open.

Before the review, `security_watch/prune.py` closes items that today's
inventory and lookups already settle, so the agent only sees open questions:

- a host package that is no longer installed, if every host was read without
  errors and the inventory was not capped;
- an OS item whose identifiers all came from Ubuntu or Debian records that a
  successful lookup no longer lists for the installed version;
- a Python item citing a GHSA that today's lookup lists for another instance of
  that package, but not for the one in this container;
- an unconfirmed Python item that neither names nor links an advisory while the
  lookup is clean;
- a duplicate of an item that is at least as severe: the same title, or no
  advisory beyond those that other items on the instance already name;
- a host package or kernel item whose every CVE is fixed at or before the
  installed version according to that CVE's own public record (the Ubuntu or
  Debian record for the release, the upstream stable branch for kernels), and
  that no lookup still lists. This needs an advisory field of CVE ids only and
  a title that does not point at more ("batch", "large set", "+30 more"); for
  kernels every CVE mentioned anywhere in the item must be fixed too, and for
  packages each other mentioned CVE needs a record that, where it lists the
  release, shows the fix installed.

The same "names only ids" rule applies to closing on a distro lookup.

- a catch-all package entry (its title is about "advisories" or a "tracker", it
  is not confirmed or rated high) once every listed flaw on the instance is
  either quiet (see below) or named by a narrower open item. It is no catch-all
  if its advisory field names a DSA or USN, or if it names a CVE or GHSA and
  its title does not point at more.
- a package entry that names no advisory in its advisory field or title, and
  cites nothing but advisory records, once other open items name every flaw its
  text and sources mention and every flaw today's lookup lists for the
  instance. A confirmed entry needs a confirmed successor.

New findings must name a CVE or GHSA when a lookup covers the instance.
Without one, later runs could neither match nor close them.

An item that stays open but that the review did not report is still listed,
marked "(not rechecked)" with the date it was last confirmed.

The model does not read the full facts. `security_watch/modelview.py` writes
`model-facts.json` with at most a few advisory lines per instance from a shared
character budget, keeping those that open items cite or that are exploited; the
rest are counted and can be looked up with `review_status`. One lookup returns
at most 40 references. All checks still use the full facts.

## Flaws without a fix, and updates

The collector reads each advisory's fix and priority for the installed release.
A distribution package flaw with no fix that is not on CISA's list and not rated
high or critical by the distribution is "quiet": open items that cite it stay
open and it can still be cited, but it needs no finding and does not put an
instance on the attention list. PyPI and npm flaws are never quiet. CVSS scores
are not read: they often sit far above the project's own rating. Debian records
often have no rating yet, so a serious but new and unfixed flaw there is only
picked up through the daily news step. Instances of one package in one release
share one advisory list in `model-facts.json`.

Raspberry Pi rebuilds are looked up and compared without their `+rptN` suffix,
which would otherwise sort them past later Debian fixes.

Code alone also writes `package_updates` (listed flaws that have a fix, per
package and release), notifies each new fix and each item that becomes
`act_now` once, and shows findings with the same flaws, fix and priority as one
entry, titled by those flaws and naming what differs per instance. A flaw on
CISA's list is never quiet, and if the list could not be read nothing is. A flaw that
two databases list under their own ids counts once. The dashboard does not show
`package_updates`; `latest.md` does.

## Config

`security_watch/orchestrate.json` is tracked and contains no secrets. The
collection values are ported verbatim from
`scripts/security-watch-collect.json` (`host_alias`, `remote_hosts_file`,
`exposure`, `host_packages`, `host_package_prefixes`, `python_containers`),
with run state and delivery keys of its own (`state_dir`, `retention_days`,
`ntfy_url`, and `ntfy_token_file`). Runner settings are `deadline_seconds`
(3600, passed to the runner), `max_components` (200),
`recency_days` (7) and `recency_cap` (8) for the verification ledger.
The whole run also has an alarm-style bound of
`deadline_seconds + 900`, leaving room for collection and publishing.

The default state directory is `~/.local/state/security-watch`. The config is
read at startup; no option overrides the tracked values.

## Dashboard compatibility

The dashboard at `/opt/stacks/dashboard` reads
`~/.local/state/security-watch/latest.json` through
`app/security_report.py`, which validates the original report shape. The
orchestrator conforms without dashboard changes:

- required fields: `checked_at` (tz-aware ISO), `summary`, `checked_components`,
  `limitations`, `findings`, `searches`, `usage`;
- each finding carries nonempty `component`, `advisory`, `title`,
  `installed_version`, `affected_versions`, `fixed_version`, `reason`, `action`,
  `sources`, plus the dashboard enums for `priority`, `status`, `exploited`,
  and `confidence`;
- `inventory` is the raw collected inventory; `advisory_checks` carries
  `osv_matches`, `kev_candidates`, and `errors`; `dependabot` carries `open`
  and `new`; `resolved_findings` appears when items were cleared.

Contract findings map as: `component` ← component ID; `reason` ← impact;
`action` ← recommendation; installed version ← authoritative mapped inventory
version; advisory/affected/fixed/exploited/confidence ← the optional contract
fields with original-format fallbacks. Status maps `unverified` → `unknown`.
Priority is `act_now` for a confirmed finding that is exploited, critical, or
high with an update waiting for that host package; `update_soon` for other
critical, confirmed high or medium, and possible high findings; otherwise
`monitor`. Exploited means the model said so or the finding cites a CVE on
CISA's list. Waiting updates come from each host's local apt cache, which this
script does not refresh; container libraries never count as installable. An
item that becomes `act_now` later is notified once. Additive archive keys are retained by the dashboard. The orchestrator test suite imports the dashboard
validator by absolute path and fails closed if it is missing.

## Mapping policy

Only running containers with a version other than `unknown` are mapped. A
container's display name is its image's application leaf, or the container
name when the image is local, private or generic. Each host or container
has its own package instances. Receipt rows join by origin, name and version.
The inventory cap applies to containers, runtime packages, the kernel and
host packages in that order. The report discloses dropped items.

The staged inventory contains instance IDs including host aliases. Search
queries must use only public product information. The dashboard retains
the collected inventory in latest.json.

## Runner

The embedded OpenCode host grants the agent read access to three staged
inputs, web search and four review tools. The agent has no file write
permission. The runner records SDK events in the private archive. Python
owns the journal, research records and final report.

## State and alerts

```text
~/.local/state/security-watch/
  latest.json / latest.md
  reports/<stamp>.json / .md
  runs/<stamp>/{inventory.json,facts.json,research.jsonl,report.json,events.jsonl,runner.log}
  runs/<stamp>/{review.json,standing-input.json}
  standing.json
  inventory.json          # committed full-inventory snapshot
  notified.json
  dependabot.json
  coverage_notified.json
  verification.json     # recency ledger for components without a structured source
  run.lock
```

`latest.json` is the dashboard archive, a superset of `SecurityReport`; the
strict contract report for a run is `runs/<stamp>/report.json`. `latest.md` is
the human-readable rendering. A failed run keeps the collected inventory and
diagnostics for diagnosis; `report.json` and the latest files are written only
after a successful runner exit and validation.

Recurrence uses `notified.json`, keyed by the canonical finding identity. The
fingerprint is severity and status; sources are recorded in the snapshot but
do not trigger alerts, since the model re-picks URLs between runs. A finding
alerts only when its key is new (no identity match, no advisory-ID overlap
with an open item on the same component) or its fingerprint changed. Old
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

Report retention uses `retention_days`, matching the original cleanup of
timestamped report files.

## Cron

The successor owns the 07:00 slot; the overseer installed the line in the
user crontab (this repository does not install or manage it):

```
0 7 * * * cd /opt/stacks/security-watch-agent && env -u EXA_API_KEY -u OPENCODE_ENABLE_EXA .venv/bin/python -m security_watch.orchestrate --config security_watch/orchestrate.json --notify > /home/johannes/.local/state/security-watch/last-run.log 2>&1
```

The original line was removed in the same edit; `scripts/security-watch-collect.py` is
reachable only as the imported collection script.

## Validation

```bash
cd /opt/stacks/security-watch-agent
.venv/bin/python -m security_watch.runner_validate \
  --report ~/.local/state/security-watch/runs/<stamp>/report.json \
  --inventory ~/.local/state/security-watch/runs/<stamp>/inventory.json \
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
fake collector, runner, validator, and notifier; they cover mapping
policy, sanitization, cap/overflow, facts construction and receipts,
standing lifecycle and delivery-on-success, dashboard compatibility,
recurrence, dependabot/coverage state, validation, and exit codes.
