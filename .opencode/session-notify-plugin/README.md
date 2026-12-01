# Session notify

OpenCode server plugin that pushes session events to ntfy: finished runs,
errors, permission asks and agent questions arrive as phone notifications
on the configured topic.

Enabled in `/opt/stacks/opencode.json`, which is also the symlinked global
OpenCode configuration at `~/.config/opencode/opencode.json`:

```jsonc
{
  "package": "/opt/stacks/.opencode/session-notify-plugin",
  "options": {
    "server": "https://ntfy.johannesnetwork.org",
    "topic": "opencode",
    "tokenFile": "/opt/secrets/ntfy-backup.token",
    "minDurationMs": 60000,
    "quietMs": 30000,
    "permissionDelayMs": 2000
  }
}
```

All options have defaults; `events` toggles kinds individually
(`idle`, `error`, `permission`, `question`). Invalid values fail plugin
setup loudly instead of silently dropping notifications.

## What the phone shows

Every push is titled `project · session-name` (the session title clipped
to 25 characters; a session no push could name falls back to the kind, and
a session this copy never saw named is looked up once during the
permission delay). The kind rides on the emoji and the body:

- `✅ stacks · Deploy nightly` — `Finished after 2m 41s · 17:42`
- `❌ stacks · Deploy nightly` — `Failed: api_error: … · 17:42`
- `🔐 stacks · Deploy nightly` — `Approval needed: shell · rm *`
- `❓ stacks · Deploy nightly` — `Deploy: Ship it? (+1 more)`

## Behavior

- **Finished runs** (`session.execution.succeeded`) notify only when they
  lasted at least `minDurationMs` (default 60s): quick interactive turns
  stay quiet while you are at the machine, without any presence detection.
  A run whose start the plugin never saw still notifies. `quietMs`
  (default 30s) bounds pushes per session, e.g. when a background shell
  ends and the session returns to idle.
- **Errors** (`session.execution.failed`) always notify, with the error
  type and message — never a stack trace or response body. `failureQuietMs`
  (default 10s) keeps a retry loop from spamming without ever swallowing
  the first failure — at most one error push per session per
  `failureQuietMs`. Interrupted runs notify too, except on shutdown.
- **Permission asks** (`permission.asked`) notify after `permissionDelayMs`
  (default 2s); answering at the keyboard first cancels the push
  (`permission.replied`), so an approval you give while present never buzzes.
  A pending push is also cancelled when its session is deleted.
- **Questions** (the built-in `question` tool, via the `execute.before` tool
  hook) notify immediately with the question text, one per session per
  `quietMs`, deduplicated across loaded copies by the tool call id. Only the
  session's own location may push; a copy that cannot resolve the session's
  location defers past the lookup window and pushes only if no copy that
  could resolve it did — a rare, documented fail-open that never beats a
  correctly attributed push.
- Subagent runs never notify: the parent session reports the whole turn.
- Each event notifies exactly once: only the plugin instance of the event's
  own location handles it, and per-session bookkeeping (locations, titles,
  parents, timings) is bounded to 4096 sessions with least-recently-used
  eviction; a run's start refreshes its session, so a long run keeps its
  location. An event for a session evicted from the location registry
  stays quiet.

## Delivery

Publishing is one JSON POST to the public ntfy URL with the topic in the
body, authenticated with the Bearer token from `tokenFile`, re-read on
every publish (rotating the file needs no restart; the token never appears
in logs or error messages). The same URL works from any machine that can
reach the server — the stacks server and the laptop share this config
verbatim; the laptop just needs the token file at the same path (the token
belongs to the `backup-alerts` ntfy user and works everywhere). Phone
delivery rides the server's `upstream-base-url` (ntfy.sh/APNs) as usual.
A publish failure is a warning in the opencode log, never a broken session.

Run the tests with `node --test` in this directory.
