#!/usr/bin/env bash
# Installs the sandbox for Claude Code and opencode. See README.md.
#
#   ./setup.sh install     install or update; running agents are not touched
#   ./setup.sh check       show what works and what is missing
#   ./setup.sh switch      make `claude`, `opencode` and the web service use the sandbox
#   ./setup.sh unswitch    undo that
#   ./setup.sh uninstall   remove everything but approvals, drafts and the SSH key
#
# Agents can edit this folder. So only the copy that `install` makes is ever used:
# look at `git diff` before you install.
set -euo pipefail

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
lib=$HOME/.local/lib/agentbox
state=$HOME/.local/state/agentbox
key=$HOME/.local/share/agentbox/ssh_key
units=$HOME/.config/systemd/user
dropin=/etc/systemd/system/opencode-web.service.d/agentbox.conf
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}

say() { printf '%s\n' "$*"; }
if [ -n "${AGENTBOX:-}" ]; then say "This works only outside the sandbox."; exit 1; fi

install_all() {
    for program in bwrap docker ssh-agent /usr/bin/python3; do
        command -v "$program" >/dev/null || { say "missing: $program"; exit 1; }
    done
    /usr/bin/python3 -c 'import yaml' || { say "missing: python3-yaml"; exit 1; }

    mkdir -p "$lib/shims" "$units" "$HOME/.local/bin"
    mkdir -p -m 700 "$state" "$state/run" "$(dirname "$key")"
    install -m 755 "$here/agentbox" "$here/deploy.py" "$here/drafts.py" "$lib/"
    install -m 644 "$here/agentbox.toml" "$here/ssh_config" "$lib/"
    install -m 755 "$here/shims/docker" "$lib/shims/"
    ln -sfn docker "$lib/shims/docker-compose"
    ln -sfn docker "$lib/shims/git-ssh"
    ln -sfn docker "$lib/shims/request-approval"
    ln -sfn "$lib/agentbox" "$HOME/.local/bin/agentbox"

    if [ ! -f "$key" ]; then
        ssh-keygen -q -t ed25519 -N '' -C "agents@$(hostname)" -f "$key"
        say "Made an SSH key for the agents."
    fi
    if [ ! -e "$state/baseline" ]; then
        say "Approving your compose projects as they are now:"
        "$lib/agentbox" baseline
    fi

    install -m 644 "$here"/services/*.service "$units/"
    systemctl --user daemon-reload
    systemctl --user enable -q agentbox-deploy agentbox-ssh-agent
    systemctl --user restart agentbox-deploy agentbox-ssh-agent
    # Keeps the two services running while nobody is logged in.
    loginctl enable-linger 2>/dev/null || say "Please run: sudo loginctl enable-linger $USER"

    # Claude Code reads the same skills as opencode, except `review`: that one needs
    # opencode's reviewer agent, and Claude Code has its own /code-review.
    mkdir -p "$HOME/.claude/skills"
    for skill in /opt/stacks/.opencode/skills/*/; do
        [ "$(basename "$skill")" = review ] && continue
        target=$HOME/.claude/skills/$(basename "$skill")
        [ -e "$target" ] || ln -s "${skill%/}" "$target"
    done
    say "Installed."
}

# Agents of this user that run with the host's view of the files.
outside() {
    local mine pid
    mine=$(readlink /proc/self/ns/mnt)
    for pid in $(pgrep -u "$(id -u)" -x 'opencode|claude|[0-9.]+' || true); do
        if [ "$(readlink "/proc/$pid/ns/mnt" 2>/dev/null)" = "$mine" ]; then
            tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null \
                | grep -E '(opencode|claude)' | cut -c1-90 | sed "s/^/  $pid  /" || true
        fi
    done
}

check() {
    local unit file bad=0
    result() { if [ "$1" = 0 ]; then say "ok       $2"; else say "PROBLEM  $2"; bad=1; fi; }
    for unit in agentbox-deploy agentbox-ssh-agent; do
        systemctl --user is-active -q "$unit" && result 0 "$unit is running" || result 1 "$unit is not running"
    done
    SSH_AUTH_SOCK=$state/run/ssh-agent.sock ssh-add -l >/dev/null 2>&1 \
        && result 0 "the agents' SSH key is loaded" || result 1 "the agents' SSH key is not loaded"
    if [ -f "$key.pub" ] && grep -qF "$(cut -d' ' -f2 "$key.pub")" "$HOME/.ssh/authorized_keys" 2>/dev/null; then
        result 1 "the agents' key opens THIS machine: remove it from ~/.ssh/authorized_keys"
    else
        result 0 "the agents' key does not open this machine"
    fi
    [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" = yes ] \
        && result 0 "the services survive a logout" || result 1 "run: sudo loginctl enable-linger $USER"
    curl -s -o /dev/null -m 3 http://127.0.0.1:8931/mcp \
        && result 0 "Playwright answers" || result 1 "Playwright: run docker compose up -d in playwright-mcp"
    for file in $(grep -ohE '/opt/secrets/[A-Za-z0-9._/-]+' /opt/stacks/opencode.json | sort -u); do
        grep -qF "\"$file\"" "$lib/agentbox.toml" \
            || result 1 "opencode.json reads $file, which agentbox.toml does not list"
    done
    for file in agentbox deploy.py drafts.py agentbox.toml ssh_config shims/docker; do
        cmp -s "$here/$file" "$lib/$file" || result 1 "$file differs from the installed copy"
    done
    if [ -d "$lib/bin" ]; then
        say "switched on"
        for file in claude opencode; do
            for unit in -ic -lic; do  # a new terminal, and a login as in tmux or over SSH
                [ "$(env -i HOME="$HOME" TERM=dumb bash "$unit" "command -v $file" 2>/dev/null)" = "$lib/bin/$file" ] \
                    && result 0 "$file starts in the sandbox (bash $unit)" \
                    || result 1 "$file starts outside the sandbox (bash $unit)"
            done
        done
    else
        say "not switched on yet: run ./setup.sh switch"
    fi
    file=$(outside)
    if [ -n "$file" ]; then say "running outside the sandbox:"; say "$file"; fi
    return $bad
}

switch_on() {
    [ -x "$lib/agentbox" ] || { say "Run ./setup.sh install first."; exit 1; }
    say "This restarts opencode-web and stops opencode's background server."
    say "Work that runs there now is interrupted."
    read -rp "Go on? [y/N] " answer
    [ "$answer" = y ] || exit 1
    sudo mkdir -p "$(dirname "$dropin")"
    # In here the limits come from the service, see limits() in agentbox.
    limit() {
        /usr/bin/python3 -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))[sys.argv[2]])' \
            "$lib/agentbox.toml" "$1"
    }
    memory=$(limit memory)
    processes=$(limit processes)
    sudo tee "$dropin" >/dev/null <<UNIT
[Service]
ExecStart=
ExecStart=$lib/agentbox opencode serve --port 4096 --hostname 127.0.0.1
MemoryMax=$memory
TasksMax=$processes
UNIT
    sudo systemctl daemon-reload
    "$HOME/.opencode/bin/opencode" service stop || true
    sudo systemctl restart opencode-web
    mkdir -p "$lib/bin"
    for name in claude opencode; do
        printf '#!/bin/sh\nexec "%s/agentbox" %s "$@"\n' "$lib" "$name" > "$lib/bin/$name"
        chmod 755 "$lib/bin/$name"
    done
    if curl -s -o /dev/null --retry 30 --retry-delay 1 --retry-connrefused http://127.0.0.1:4096/; then
        say "The web service answers, now from inside the sandbox."
    else
        say "PROBLEM: the web service does not answer, see: journalctl -u opencode-web -n 30"
        say "To go back: ./setup.sh unswitch"
    fi
    say "Done. Open a new shell, and restart any claude or opencode still listed here:"
    outside
}

switch_off() {
    rm -rf "${lib:?}/bin"
    if [ -e "$dropin" ]; then
        sudo rm -f "$dropin"
        sudo systemctl daemon-reload
        sudo systemctl restart opencode-web
    fi
    say "claude and opencode start without the sandbox again. Open a new shell."
}

uninstall() {
    switch_off
    systemctl --user disable -q --now agentbox-deploy agentbox-ssh-agent 2>/dev/null || true
    rm -f "$units"/agentbox-{deploy,ssh-agent}.service "$HOME/.local/bin/agentbox"
    systemctl --user daemon-reload
    rm -rf "${lib:?}"
    say "Removed. Approvals stay in $state, drafts and the SSH key in $(dirname "$key")."
}

case ${1:-} in
    install) install_all ;;
    check) check ;;
    switch) switch_on ;;
    unswitch) switch_off ;;
    uninstall) uninstall ;;
    *) sed -n '2,12s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"; exit 1 ;;
esac
