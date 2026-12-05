# OpenCode sandbox — clean, minimal plan

Status: **plan only.** Nothing installed or restarted.

## Goal

Sandbox the OpenCode service and TUI so that:

- the agent can work normally in `/opt/stacks`;
- the agent can inspect Docker and read existing health/security reports;
- Engram memory and cloud sync keep working;
- no API key, SSH key, Docker socket, or other host credential is readable
  from inside the sandbox;
- the host filesystem outside the approved roots is read-only or absent.

This is intentionally **not** a zero-trust redesign. It is the smallest
design that still meets those five requirements.

## Non-negotiable constraints

1. **Docker socket access is host root.** It must never be mounted into the
   sandbox, even read-only. A filtered host proxy is required if the agent is
   to inspect containers.
2. **OpenCode v2 keeps provider credentials in `opencode.db`.** Therefore the
   sandbox cannot share the existing read-write OpenCode database and still
   claim to hide provider credentials. It needs fresh sandbox state.
3. **Engram cloud sync must keep working.** The cloud token must stay on the
   host. The sandbox talks to a host-side Engram bridge; it never gets the
   token or the cloud config.
4. **`opencode serve` requires a password.** OpenCode v2 has no unauthenticated
   mode. The service password therefore remains the one unavoidable
   credential inside the sandbox. Everything else stays outside.

If any of these four constraints is unacceptable, the design changes; do not
quietly weaken the sandbox to avoid them.

## Architecture

```text
TUI / iOS
   │
   ▼
oc-sandbox (bwrap)
   ├── /opt/stacks rw
   ├── fresh OpenCode state rw
   ├── /opt/secrets absent
   ├── old OpenCode state absent
   ├── filtered Docker socket only
   ├── security-watch + server-health reports ro
   └── host relay for model + Engram

Host side
   ├── oc-relay: model provider + Engram cloud sync
   └── oc-docker-ro: read-only Docker API proxy
```

The sandbox never holds:

- `/opt/secrets`;
- the existing OpenCode credential database;
- the Engram cloud token or `cloud.json`;
- the real Docker or containerd socket;
- SSH, AWS, GPG, gh, netrc, or kube credentials.

## Filesystem profile

Use one Bubblewrap profile for both the TUI and the service:

- `--ro-bind / /` for the base system;
- `/opt/stacks` rw;
- fresh OpenCode data/state/cache rw;
- `~/.opencode` and reviewed `~/.local/bin` ro;
- curated `~/.config/opencode` ro;
- `$HOME` otherwise tmpfs;
- `/opt/secrets` empty;
- `/run` tmpfs, then bind only the filtered Docker socket directory;
- security-watch and server-health state read-only;
- `/tmp` and `/dev` private.

Project-local dependencies and temporary user-prefix installs work normally
inside the sandbox; user-prefix installs disappear with the sandbox and are not
persistent host changes.

The old OpenCode sessions are not imported in this first version. They stay on
the host. If needed later, migrate selected sessions through supported OpenCode
APIs, not by copying the credential-bearing database.

## Host relay

One small host service handles the two capabilities that must not carry their
secrets into the sandbox:

1. **Model provider access**
   - listens on loopback;
   - injects the real provider credentials host-side;
   - forwards to OpenCode Go and/or LiteLLM;
   - streams responses;
   - never logs bodies or auth headers.

2. **Engram access**
   - runs the existing Engram MCP server host-side;
   - keeps the existing cloud token and `~/.engram` store on the host;
   - exposes only a local MCP endpoint to the sandbox;
   - preserves project/session attribution and cloud sync.

The sandbox contains dummy provider credentials and the relay URL only.

## Docker visibility

One host-side proxy publishes a filtered Docker API socket:

- allows only the read-only routes needed for `docker ps`, `logs`, `inspect`,
  `stats`, and `top`;
- redacts `.Config.Env` and other credential-bearing fields from inspect
  responses;
- denies every mutation and every non-read route;
- never exposes the real socket to the sandbox.

`docker compose ps/logs` work. `docker run`, `exec`, `build`, and
`compose up/down` do not.

## Monitoring

Read-only mounts only:

- `~/.local/state/security-watch/latest.json`
- `~/.local/state/security-watch/latest.md`
- `~/.local/state/security-watch/reports/`
- `~/.local/state/server-health/latest.json`

The agent can inspect the reports but cannot run the collectors or rewrite
their state.

## Rollout

### 1. Wrapper and mounts
Build `oc-sandbox`, verify the filesystem profile, DNS, PTY behavior, and that
secret canaries are absent.

### 2. Relay and Docker proxy
Start the host relay and Docker proxy. Point only the sandbox OpenCode config at
them.

### 3. Service
Switch `opencode-web` to the sandbox wrapper, restart, and test from the TUI
and iOS app.

## Acceptance tests

- `/opt/secrets`, old OpenCode state, `~/.ssh`, `~/.aws`, `~/.gnupg`,
  `~/.config/gh`, and `~/.netrc` are absent;
- the real Docker socket is absent;
- `docker ps/logs/inspect` work and mutations fail;
- Engram `mem_search` and `mem_save` work and sync host-side;
- security-watch and server-health reports are readable and not writable;
- the model provider works without a real key inside the sandbox;
- a normal project edit/test/commit works;
- rollback removes the drop-in and restores the old service.

## Deferred

- other secret-bearing MCPs (GitHub, Trilium, deep-research, ComfyUI, etc.);
- Playwright as a host-side container;
- network egress filtering;
- git push/signing;
- a dedicated agent UID.

Add each one only when its absence is actually a problem.
