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
    "server": "http://127.0.0.1:10000",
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
  the first failure. Interrupted runs notify too, except on shutdown.
- **Permission asks** (`permission.asked`) notify after `permissionDelayMs`
  (default 2s); answering at the keyboard first cancels the push
  (`permission.replied`), so an approval you give while present never buzzes.
- **Questions** (the built-in `question` tool, via the `execute.before` tool
  hook) notify immediately with the question text.
- Subagent runs never notify: the parent session reports the whole turn.
- Each event notifies exactly once: only the plugin instance of the event's
  own location handles it, and a shared claim dedups the question hook
  across loaded copies.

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
