# stacks

<!-- Hero image: generated locally with Qwen-Image-2.1 (ComfyUI), seed 968889135 -->
<p align="center">
  <img src="assets/home-lab.png" width="480"
       alt="Cozy isometric illustration of the home lab: a small server rack with glowing LEDs and a robot cat asleep on top">
</p>

Docker Compose configurations for a homelab running on a single host
(`/opt/stacks`). Each subdirectory is one stack. All secrets are kept
outside this repository in `/opt/secrets/<stack>.env` and loaded via
`env_file` — nothing secret is ever committed.

## Layout

| Stack              | What it is                                            |
| ------------------ | ----------------------------------------------------- |
| `audiobookshelf`   | Audiobookshelf + calibre-web (ebooks) + storyteller    |
| `cloudflare`       | Cloudflare Tunnel (remote access)                      |
| `code-server`      | VS Code in the browser (Tailscale-only access)         |
| `freshrss`         | RSS reader                                             |
| `immich`           | Photo library (server, ML, redis, postgres)            |
| `jellyfin`         | Media server                                           |
| `llama-cpp`        | llama.cpp OpenAI-compatible server (GPU)               |
| `litellm`          | LiteLLM proxy with idle-stop / on-demand start         |
| `mcp-searxng`      | Shared SearXNG MCP tool server (stacks-shared)          |
| `memos`            | Lightweight note-taking                                 |
| [`security-watch-agent`](security-watch-agent/README.md) | Security-watch SDK agent successor development (not a scheduled service) |
| `navidrome`        | Music streaming                                        |
| `ntfy`             | Push notifications                                     |
| `ollama`           | Ollama model runner (ROCm)                             |
| `opencode-web`     | opencode web UI via systemd (Tailscale-only access)    |
| `paperless`        | Document management (paperless-ngx)                    |
| `playwright-mcp`   | Shared Playwright MCP server for the agents            |
| `portainer`        | Container management UI                                |
| [`strata`](strata/README.md) | Strata MoE engine — Qwen3.8-Flash-Next, experts streamed (GPU) |
| `sandbox`          | Sandbox for Claude Code and opencode                   |
| `trilium`          | TriliumNext notes                                       |
| `watchtower`       | Automatic container image updates                      |

## Secrets

Secrets live in `/opt/secrets/<stack>.env`, loaded by compose via
`env_file`. They are not part of this repository.

- Gitleaks pre-commit hook scans staged changes once enabled for the checkout
- `.gitignore` excludes `.env*`, data/runtime directories, and backups
- `*.env.example` files are committed instead with placeholder values

### Enable secret scanning

Install [Gitleaks](https://github.com/gitleaks/gitleaks#installing), then run:

```bash
bash scripts/install-git-hooks.sh

# Offline checks in disposable repositories
python3 -S -B -m unittest discover -s scripts -p test_git_hooks.py -v
```

This sets the local `core.hooksPath` to the tracked `hooks/` directory. Repeat
after cloning on another machine; Git does not enable hooks automatically.
The hook blocks commits if scanning fails or Gitleaks is missing, scans the
staged changes (not unstaged edits), and fully redacts detected secrets in its
output. Gitleaks in `~/.local/bin` is supported.

Before publishing an existing repository, also scan its history:

```bash
gitleaks git --redact=100 --no-banner .
```

Hooks are a local safeguard, not a guarantee: they can be bypassed, and they do
not audit old commits or prevent pushes. Review any findings before publishing;
rotate exposed credentials even if they are later removed from Git.

## Server health

`scripts/server-health.sh` runs daily at **06:30 Europe/Vienna** with ntfy
notifications. It checks resources, Docker/services, backup freshness, hardware
temperatures, SMART drive health and recent kernel hardware errors across boots.
See [setup, restricted SMART permissions and tests](scripts/server-health.md).

## Security watch

The scheduled daily watcher is the keyless SDK successor in
[`security-watch-agent/`](security-watch-agent/README.md): it collects the
inventory through the collection script (`scripts/security-watch-collect.py`),
triages the day's security news against the full component list with a local
OpenCode SDK runner (model route bound in
`security-watch-agent/runner/opencode.json`, built-in keyless websearch), re-verifies standing
findings, validates the report fail-closed against a reconstructed evidence
ledger, publishes dashboard-compatible state, and notifies via ntfy. It owns
the 07:00 cron.

`scripts/security-watch-collect.py` is the collection script the successor
imports. It is standard-library-only Python: it inventories the **main host
and configured SSH hosts**, queries OSV for selected npm/Python versions,
fetches CISA's known-exploited catalog and the repository's `dependabot/*`
remote branches (scoped refspec; no working-tree changes), and provides the
ntfy delivery helper the successor calls. It never patched anything, changed
containers, or executed model-generated commands.

### Collection script (debug commands)

The collection script is not scheduled; the 07:00 cron runs the successor.
Running it directly prints the sanitized inventory for debugging:

```bash
# Sanitized local/SSH inventory: no LLM/API calls, credential reads, or alerts
python3 -S scripts/security-watch-collect.py

# Offline tests; no credentials, network, or live container changes
python3 -S -B -m unittest discover -s scripts -p test_security_watch_collect.py -v
```

Collection settings live in `scripts/security-watch-collect.json`.

Reports and delivery state are private files in
`~/.local/state/security-watch/` (directory `0700`, files `0600`):

- `latest.json` — last validated report: findings with derived evidence, the
  raw collected inventory, advisory checks, scope, alert state, and usage.
- `latest.md` — readable current briefing.
- `reports/*.json` and `reports/*.md` — dated reports, retained for 30 days.
- `notified.json` — successfully delivered finding fingerprints; manual reports
  do not consume alerts, and failed deliveries remain retryable.
- `coverage_notified.json` — bounded, successfully delivered coverage-issue
  fingerprints; unchanged source errors and rejected claims stay local and do
  not re-notify daily. Manual runs and failed deliveries do not consume this
  state.
- `dependabot.json` — Dependabot update branches already announced; same
  delivery semantics (manual runs do not consume them, failures retry).
- `standing.json` — standing findings re-verified every run; cleared only
  after a successful re-check shows no match.
- `inventory.json` — committed inventory baseline for new/changed-component
  scope.
- `runs/<stamp>/` — per-run artifacts (scope, report, events log), retained
  like the dated reports.
- `last-run.log` — output of the scheduled run, overwritten each run.

Research input is built per run: the mandated news queries, the full
sanitized component list as triage reference, and standing items as full
snapshots. The agent can only append a component to the run scope when news
evidence explicitly names it; it can never remove or rewrite scope entries.
The full inventory and raw advisory checks stay in the JSON report.

Each report also includes the deterministic OSV/CISA collection results
separate from findings (`advisory_checks`): queried package-version pairs, raw
OSV match receipts, and grouped component/package/version advisories. These
upstream package matches have unverified applicability and never create alerts
or confirmed findings; the summary is computed locally from the collection
receipts and performs no extra search.

Standing findings persist in `standing.json` and are re-verified by every
run; an item is cleared only after a successful re-check shows no match.
Alert identity is the component plus its cited advisory IDs (GHSA preferred
over CVE, title only when no ID is cited), and a finding also matches an open
item when their advisory IDs overlap on the same component — so re-wording or
re-citing the same advisory under a different ID no longer re-alerts. Alerts
fire only for new items or severity/status changes; the model is prompted to
keep standing items' advisory IDs and
titles.

Runs **daily at 07:00 Europe/Vienna** from the user crontab; the daily
server-health entry runs at 06:30. The installed command is the successor
(`security_watch.orchestrate --notify`, launched keyless with
`EXA_API_KEY`/`OPENCODE_ENABLE_EXA` stripped), redirecting output to
`~/.local/state/security-watch/last-run.log`. To disable it, remove only the
security-watch entry with `crontab -e`. Live inventory, findings and delivery
records stay in private runtime state, never in this repository.

### Remote inventory over existing SSH

Inventory collection is deterministic code, not an LLM operation. The main host
streams its fixed, read-only collector to `python3 -S -B -` over SSH; nothing is
installed on remote hosts. It collects OS/kernel, selected distro packages
(including OMV/PHP/kernel packages), locally cached pending updates and Docker
image/version metadata when the existing user already has access. Remote Python
dependency probing is not enabled. No sudo or new Docker-group membership is
requested.

The connection list is private: `remote_hosts_file` points to
`/opt/secrets/security-watch-hosts.json` (mode `0600`). Example structure, with
placeholder targets to replace locally:

```json
[
  {"alias": "nas", "target": "user@nas.example"},
  {"alias": "dns", "target": "user@dns.example"}
]
```

Use an existing SSH alias, hostname or IPv4 target, optionally with `user@`.
SSH uses the cron user's existing keys with `BatchMode=yes`, strict known-host
verification, connection/whole-collector timeouts and no agent/port forwarding.
There are no new accounts or keys; existing SSH permissions are unchanged.
Keys must work without an interactive passphrase/agent prompt in cron. Set up
and verify host keys interactively yourself if they are not already known;
the runner never automatically accepts them.

Only the sanitized result goes to research, never SSH targets, usernames,
connection stderr or credentials. Remote containers use IDs such as `nas:app`;
remote distro packages use `host:nas:openssl`, retaining each host's distro
context. An unreachable host remains a coverage gap and becomes a partial-run
signal and limitation in the report. To opt out of remote collection, remove
`remote_hosts_file` from the configuration.

### Scope and safeguards

- Inventory contains allowlisted product/version information, a host alias,
  and exposure categories. It does not include Docker environments, credentials,
  raw configuration, private registry domains, IP addresses or host paths.
- Runtime binary/Python/npm versions are preferred. Image tags/labels are marked
  as hints; inherited Ubuntu/uv labels must not masquerade as app versions.
- Unknown exposure is not assumed private. Cloudflare Access is context, not
  proof that a vulnerability is fixed or irrelevant.
- Host package assessment requires distro-aware research because of backports.
  The collector only reads the local apt cache; it does not refresh or upgrade
  it.
- This is **not a full image or transitive-dependency scan**. Unconfigured hosts,
  custom app dependencies and unexamined components remain explicit coverage
  gaps. Existing Dependabot checks remain complementary.
- Findings require source URLs copied exactly from actual search results; the
  report contract rejects any citation the run's evidence ledger does not
  contain. These citations establish provenance, not a guarantee that the model
  interpreted them correctly. Review urgent advice against the original
  advisory.
- Evidence IDs are derived locally from the cited URLs against the run's event
  log; nothing the model writes about evidence is trusted.
- Validation is fail-closed: a report that breaks the contract publishes
  nothing and sends no alerts, and the previous state stays live. Failed runs
  exit nonzero and, with `--notify` enabled, send a failure notice rather than
  an all-clear.
- Delivery state is recorded only after a successful notification; runs without
  `--notify` and failed deliveries do not consume it, and unchanged findings
  do not re-alert.
- A lock prevents concurrent runs; the configured one-hour deadline bounds the
  runner. The researcher is a local model using keyless built-in websearch — no
  paid API and no per-search budget is involved.

## Dotfiles

Shell and git config live in `dotfiles/` and are symlinked into `$HOME`,
same strategy as the opencode config at the repo root:

| Home path        | Tracked file                     |
| ---------------- | -------------------------------- |
| `~/.bashrc`      | `dotfiles/bashrc`                |
| `~/.profile`     | `dotfiles/profile`               |
| `~/.gitconfig`   | `dotfiles/gitconfig`             |
| `~/.config/nvim` | `dotfiles/nvim` (whole directory)|

Generated nvim spell dictionaries (`spell/*.spl`, `spell/*.sug`) and
`lazy-lock.json` (rewritten on every plugin sync) are git-ignored; the
source word lists (`spell/*.add`) are tracked.

Edit the file in the repo — the home symlink points straight at it. To set
this up on a new machine:

```bash
ln -sfn /opt/stacks/dotfiles/bashrc    ~/.bashrc
ln -sfn /opt/stacks/dotfiles/profile   ~/.profile
ln -sfn /opt/stacks/dotfiles/gitconfig ~/.gitconfig
ln -sfn /opt/stacks/dotfiles/nvim      ~/.config/nvim
```

`dotfiles/nvim/install.sh` automates the nvim step (prerequisite check,
safe backup of any existing config, idempotent symlink).

No secrets are stored here; `~/.bashrc` reads them from `/opt/secrets/*`
at shell startup.

## llama.cpp

LiteLLM starts one ROCm server on demand. The main route `mistral-5-nano`
uses Mistral 5 Nano Preview (NemoChonk 95B-A7B) on port 8084. The `bolt`
route keeps its own MiMo image, weights and template on port 8085.

Copy `llama-cpp/.env.example` to `llama-cpp/.env` for a new installation
and set LLAMA_HOST_IP to the LAN address used by LiteLLM. Download both
Unsloth shards and the matching vision projector together.

```bash
cd llama-cpp
hf download unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF \
  --revision 25d0e9572ce7fec24a70273d1b1e745f5f052290 \
  --include 'UD-Q4_K_XL/*' --include 'mmproj-F16.gguf' \
  --local-dir models/mistral-5-nano
docker compose create llama-server
```

Nano uses a single 262144-token slot with F16 KV and CPU vision.
`--moe-cache-fit` chooses expert placement and GPU cache size
from available memory. On ROCm, keep Flash Attention off and batches at
128 tokens. Larger batches with Flash Attention and Q8 KV produced repetitive
output on a 26K prompt. See [the related upstream report](https://github.com/ggml-org/llama.cpp/issues/35129).
With Nano running, check long prompt retrieval and a streamed follow-up using
`python3 llama-cpp/check-nano.py http://<LAN_IP>:8084`. Allow several minutes.
The server reads
host weights into RAM at startup with `--load-mode none`. Allow roughly 50 GiB
of available host RAM and stop other GPU tenants before starting Nano.
Keep LLAMA_ALIAS in sync with the LiteLLM upstream model and idle manager.

## Setting up a new stack

1. Create `stack/compose.yml`.
2. Put any secrets in `/opt/secrets/stack.env` and reference them with
   `env_file: - /opt/secrets/stack.env`.
3. If you need to expose variables, copy `.env.example` and fill in
   `/opt/stacks/stack/.env`; keep placeholders in the example file.
4. Add ignore rules to `.gitignore` for any runtime/data directories.
5. `docker compose -f stack/compose.yml up -d`
