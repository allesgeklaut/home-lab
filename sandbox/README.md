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

For the agents to reach another server, add their key there:

```bash
ssh-copy-id -f -i ~/.local/share/agentbox/ssh_key.pub user@server
```

Never add it to this machine: that would be a way out of the sandbox. The same goes for
a server that can itself log in here.

## Use

`claude` and `opencode` work as before. To see what an agent sees:
`agentbox shell opencode`.

When an agent needs your approval, it says so. Then, in your own terminal:

```bash
agentbox pending
agentbox approve      # shows what changes and asks
```

| The agent wants to | |
|---|---|
| deploy changed code, Dockerfiles or environment values | allowed |
| see status and logs, restart, stop, `exec` | allowed |
| change anything else in a compose file: image, mounts, ports, privileges, command | asks, once per change |
| pull new versions of images without a version number, delete volumes | asks every time |
| deploy, stop or restart `portainer`, `watchtower`, `lifecycle`; enter `homelab-ctrl` | asks every time |
| enter `portainer`, `watchtower`, `lifecycle-gateway` | refused |
| `docker run`, `cp`, `compose run` and the like | refused |

Strata may change its image version without asking. `up` there only prepares the
container; LiteLLM starts it. All of this is set in `agentbox.toml`.

## Good to know

- **One configuration.** opencode uses the repository's `opencode.json` and plugins. Claude
  Code's MCP servers are made from the same file each time it starts. Its Engram server
  comes from `engram setup claude-code`.
- **opencode's own window** (`opencode`) has a private server that ends with it. For work
  that should go on, use `oc` or the web interface.
- **Read-only for agents** is what this machine runs or reads settings from: see `protect`
  in `agentbox.toml`, plus every repository's git config and hooks. `git switch` and
  `git merge` fail in the sandbox when they would change those files, and so does
  `git push -u`. Add new cron jobs, services and linked dotfiles to that list.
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
