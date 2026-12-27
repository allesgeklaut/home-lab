# Sandbox for Claude Code and opencode

Both tools run in a [bubblewrap](https://github.com/containers/bubblewrap) sandbox:
the whole program, with its shell, file tools and MCP servers. It shows them the folders
they work in and hides the rest of the machine. A helper outside does the Docker work
they ask for.

```
agentbox ── Claude Code or opencode
   │          reads and writes /opt/stacks, ~/projects, its own state; has the network
   ├─ docker ...  ──► deploy helper ──► Docker      asks you when settings change
   ├─ git push    ──► deploy helper ──► GitHub      no force, nothing deleted
   ├─ ssh ...     ──► ssh-agent                     the agents' own key
   └─ Playwright  ──► playwright-mcp                one shared container
```

## Install

```bash
./setup.sh install    # or update; running agents are not touched
./setup.sh check
./setup.sh switch     # `claude`, `opencode`, `oc` and the web service use the sandbox
```

**Only the installed copy in `~/.local/lib/agentbox` runs.** Agents can edit this folder,
so look at `git diff` before you install again. `./setup.sh unswitch` goes back.

For the agents to reach another server, create a dedicated `agents` account
there without sudo or Docker access. On OMV it needs the `_ssh` group.
Install the public key from `~/.local/share/agentbox/ssh_key.pub` on that
account with the `restrict` option to disable forwarding and PTYs. Add a
`User agents` entry for the target in `ssh_config` before installing.

Test `ssh agents@server id` inside the sandbox. When migrating, remove only
the Agentbox key from the old account after testing. Check that the old
login now fails from the sandbox: setting a default user alone still allows
an explicit username.

Never add it to this machine: that would be a way out of the sandbox. The same goes for
a server that can itself log in here.

## Use

`claude` and `opencode` work as before. To see what an agent sees:
`agentbox shell opencode`.

When an agent needs your approval, it says so, and you get a message in the same ntfy
channel as from opencode. Then, in your own terminal:

```bash
agentbox pending
agentbox approve      # shows what changes and asks
```

| The agent wants to | |
|---|---|
| deploy changed code, Dockerfiles or environment values | allowed |
| see status and logs, restart, stop, `exec` | allowed |
| look up an image in its registry (`docker manifest inspect`) | allowed |
| change anything else in a compose file: image, mounts, ports, privileges, command | asks, once per change |
| pull new versions of images without a version number, delete volumes | asks every time |
| deploy, stop or restart `portainer`, `watchtower`, `lifecycle` | asks every time |
| deploy the dashboard or enter `homelab-ctrl`, which sees the host's processes | asks every time |
| enter `portainer`, `watchtower`, `lifecycle-gateway` | refused |
| use `provider`, `label_file` or `include` in a compose file | refused |
| change files this machine runs, such as `scripts` or `dotfiles` | goes into a draft, see below |
| `docker run`, `cp`, `compose run` and the like | refused |

Strata may change its image version without asking. `up` there only prepares the
container; LiteLLM starts it. All of this is set in `agentbox.toml`.

## Drafts

This machine runs files from a few folders outside the sandbox: cron, systemd, your shell,
git and vibe. They are listed as `drafts` in `agentbox.toml`; add to that list when a new
cron job, service or linked dotfile uses a folder.

Agents work on a copy of these folders, at the usual path. They can edit, run and commit it.
This machine keeps using your version until you run `agentbox approve`, look at the
difference and answer `y`. `d` throws the agent's version away.

- **Your own edits** go into the draft when an agent starts, and when you run
  `agentbox pending` or `approve`. If you and an agent changed the same file, `approve` shows
  both and asks which to keep.
- **Git** has one history for both sides. If an agent commits a draft, `git status` outside
  shows the file as modified until you approve. **Approve before you use `git commit -a`,**
  or you commit the old version again.
- **`.venv`, `node_modules` and `.state`** in these folders are the real ones, but what an
  agent writes there is gone when its sandbox ends. Install new packages yourself.
- **Links and very large files** are not taken over.

## Good to know

- **One configuration.** opencode uses the repository's `opencode.json` and plugins. Claude
  Code's MCP servers are made from the same file each time it starts. Its Engram server
  comes from `engram setup claude-code`.
- **opencode's own window** (`opencode`) has a private server that ends with it. For work
  that should go on, use `oc` or the web interface.
- **Git config and hooks** of every repository that exists when an agent starts are read-only
  for it, so `git push -u` fails in the sandbox. Plain `git push` works. The sandbox never
  writes to a `.git` folder itself.
- **Memory**: one sandbox may use 60 GB (`memory` in `agentbox.toml`). Containers do not count.
- **Claude Code's own state** (`.claude.json`: trusted folders, MCP servers) is a copy in
  `~/.claude`, made at the first start. Without the sandbox, Claude Code uses the original in
  your home folder. Settings, logins and sessions are the same for both.
- **Files that containers mount one by one**, such as `entrypoint.sh`, can be edited but not
  replaced. `sed -i` fails, and `git switch` leaves the old version in place. Mounting a
  folder instead, as in `litellm/compose.yml`, avoids this.
- **`claude rc`** names its first session after the folder you start it in, such as
  `stacks/strata`. `--name` gives it another one.
- **Updates**: `claude update` and `opencode upgrade` run outside. Automatic updates are off
  in the sandbox.
- **`/tmp` and most of the home folder** are empty at every start.
- **Variables set in front of a command** (`X=1 docker compose up`) do not reach Docker. Use
  the project's `.env`, or `agentbox.toml` for values from `/opt/secrets`.
- **`webui/start.sh`** writes to `/opt/secrets`, so agents cannot run it. They can deploy
  webui with `docker compose up -d`.

## What it does not protect

- Everything the agents may write: repositories, app data, whatever their SSH key opens.
- Secrets they need: the listed files in `/opt/secrets`, their own logins, and secrets in
  containers they can enter. opencode also sees Claude's login, for its Claude Agent
  provider.
- Your own git commands where an agent tampered with git. Only the config and hooks of
  repositories that existed when it started are read-only. In a new one, or with a file like
  `.git/commondir`, an agent could make git run its program. Nothing warns you about that.
- The network: data can leave, and services on the LAN can be reached.
- `dashboard/.env`: `desktop-power-handler.sh` passes its `DESKTOP_SSH` to `ssh` outside
  the sandbox. This is a known and accepted gap.
- Files you run yourself after an agent changed them.
- Agents started without the sandbox. They run the same `opencode.json`, plugins and
  Claude settings, which sandboxed agents can edit. `./setup.sh check` lists them.
- A determined attacker. The kernel is shared, and links swapped in at the right moment
  can get past the deploy helper's checks.

## Tests

```bash
python3 -m unittest discover -s tests
```
