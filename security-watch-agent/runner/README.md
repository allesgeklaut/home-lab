# Security Watch runner

The embedded OpenCode host runs two sessions in sequence. Bun loads the pinned SDK
plugin and local configuration with project discovery disabled. Python runs
the process with private XDG directories and removes EXA credentials.
Both sessions can search the web and use native `webfetch` for public
sources. URL rules deny localhost and common local IP literals, including
redirects. Hostnames can still resolve to private addresses. Successful
fetches receive S references.
The news session has up to ten steps. The assessment
receives the digest, can read three staged inputs, search public sources and use the
four review tools. It has no shell or file editing permissions.

## Setup and tests

Run from the security-watch-agent directory.

```bash
(cd runner && bun install --frozen-lockfile && bun run check)
(cd runner && bun run run.ts --dry-run --inventory ../fixtures/inventory.json)
WATCH_TEST_SDK=1 .venv/bin/python -m pytest -q
```

The dry run verifies agent binding without a prompt. The opt-in SDK test uses
a temporary project, loopback model and synthetic search provider. Live
sessions require the Python parent for the tool protocol.

## Evaluate without publishing

```bash
.venv/bin/python -m security_watch.replay "$archive" "$standing"
.venv/bin/python -m security_watch.diagnose "$archive"
```

The archive must contain inventory.json and facts.json. Supply the matching
standing list from standing-input.json or an older run's staging directory.
Replay uses the configured local model and live public searches. It prints
new evaluation and staging paths, bypasses collection and never calls the
publisher or notifier. It preserves those paths for inspection. Searches can
change between runs. Diagnose is offline and requires events.jsonl and
research.jsonl. It lists schema errors and distinguishes citations seen only
inside snippets from URLs missing entirely.

## Tool protocol

The runner sends one JSON line per request on stdout with method and input.
Python replies on stdin with result. The SDK serializes this exchange even
when several calls arrive together. A completed turn sends an ok summary.
Python can ask for corrections in the same session with a text message,
or close stdin. All turns share the original deadline.

- submit_findings accepts a batch. Each valid item receives an F ID.
  Repeating an item returns its existing ID. Use replace_id for corrections.
- record_review records checked instances, disclosures keyed by exact
  instance ID, and decisions about prior findings identified by W IDs.
- review_status recalls saved progress after compaction.
- finish_review supplies the assessment. Further mutations require another
  finish. Validation runs independently after the agent turn ends.

Python creates R references from instance, advisory and receipt URL. The
websearch hook returns S references derived from canonical primary result
URLs. Links embedded in snippets are research leads. The unheaded provider
format retains the legacy Markdown link fallback. A reference verifies
provenance. Applicability still requires judgment.

The private review.json snapshot holds accepted findings, source mappings,
decisions and the overview. Python replaces it atomically, then materializes
research.jsonl for the existing assembler. The runner appends SDK events to
events.jsonl outside the agent's permissions. Only a validated submission
produces report.json. Interrupted reviews retain diagnostic artifacts.

## Offline validation

```bash
.venv/bin/python -m security_watch.runner_validate \
  --report "$archive/research.jsonl" --inventory "$archive/inventory.json" \
  --facts "$archive/facts.json" --events "$archive/events.jsonl"
```

This checks the assembled report against the recorded evidence. It also
accepts legacy report.json files. The orchestrator additionally checks the
native journal references against the separate search and receipt namespaces.
