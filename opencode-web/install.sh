#!/usr/bin/env bash
set -euo pipefail

PORT="${OPENCODE_WEB_PORT:-4096}"
RUN_USER="${OPENCODE_WEB_USER:-}"
SECRET_FILE="${OPENCODE_WEB_SECRET:-/opt/secrets/opencode-web.env}"
SERVICE="opencode-web"
UNIT="/etc/systemd/system/${SERVICE}.service"
WORKDIR="${OPENCODE_WEB_WORKDIR:-}"
OPENCODE_BIN="${OPENCODE_BIN:-}"
WITH_TAILSCALE=0
DO_UNINSTALL=0
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: install.sh [options]

Installs the opencode v2 server (web UI + API) as a systemd system service
bound to 127.0.0.1, optionally exposed to your tailnet with Tailscale Serve.

Requires opencode v2 (`opencode --version` prints v2.x). The server always
requires a password; the web UI signs in once per device (30-day session).

Options:
  --port <port>     Port to listen on (default: 4096)
  --user <user>     User to run as (default: the invoking user)
  --workdir <dir>   Default project directory (default: repository root)
  --bin <path>      Path to the opencode binary (default: autodetect)
  --tailscale       Run `tailscale serve --bg <port>` after install
  --uninstall       Stop and remove the service
  --dry-run         Show what would be done, change nothing
  -h, --help        Show this help

Environment overrides: OPENCODE_WEB_PORT, OPENCODE_WEB_USER,
OPENCODE_WEB_WORKDIR, OPENCODE_WEB_SECRET, OPENCODE_BIN.
EOF
}

ORIG_ARGS=("$@")
while [ $# -gt 0 ]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --user) RUN_USER="$2"; shift 2 ;;
    --workdir) WORKDIR="$2"; shift 2 ;;
    --bin) OPENCODE_BIN="$2"; shift 2 ;;
    --tailscale) WITH_TAILSCALE=1; shift ;;
    --no-auth)
      # opencode v2 has no unauthenticated mode; kept as a no-op so old
      # invocations do not hard-fail. A server password is always required.
      echo "warning: --no-auth is not supported by opencode v2 (the server always requires a password); ignoring" >&2
      shift
      ;;
    --uninstall) DO_UNINSTALL=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" -ne 0 ] && [ "$DRY_RUN" -eq 0 ]; then
  SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
  exec sudo -- "$SELF" "${ORIG_ARGS[@]}"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_USER="${RUN_USER:-${SUDO_USER:-$(id -un)}}"
if ! HOME_DIR="$(getent passwd "$RUN_USER" | cut -d: -f6)" || [ -z "$HOME_DIR" ]; then
  echo "user not found: $RUN_USER" >&2
  exit 1
fi
GROUP="$(id -gn "$RUN_USER")"
WORKDIR="${WORKDIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"

if [ "$DO_UNINSTALL" -eq 1 ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "+ systemctl disable --now $SERVICE"
    echo "+ rm -f $UNIT"
    echo "+ systemctl daemon-reload"
    echo "Would remove $SERVICE (secret kept: $SECRET_FILE)"
  else
    systemctl disable --now "$SERVICE" 2>/dev/null || true
    rm -f "$UNIT"
    systemctl daemon-reload
    echo "Removed $SERVICE."
    echo "Secret left in place: $SECRET_FILE"
    echo "If Tailscale Serve was configured: sudo tailscale serve reset"
  fi
  exit 0
fi

LEGACY_USER_UNIT="$HOME_DIR/.config/systemd/user/${SERVICE}.service"
LEGACY_PRESENT=0
if [ -f "$LEGACY_USER_UNIT" ]; then
  LEGACY_PRESENT=1
  USER_UID="$(id -u "$RUN_USER")"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "+ systemctl --user disable --now $SERVICE   (as $RUN_USER)"
    echo "+ mv $LEGACY_USER_UNIT ${LEGACY_USER_UNIT}.disabled"
    echo "+ rm -f $HOME_DIR/.config/systemd/user/default.target.wants/${SERVICE}.service"
  else
    if [ -d "/run/user/$USER_UID" ]; then
      sudo -u "$RUN_USER" env XDG_RUNTIME_DIR="/run/user/$USER_UID" \
        systemctl --user disable --now "$SERVICE" 2>/dev/null || true
    fi
    mv "$LEGACY_USER_UNIT" "${LEGACY_USER_UNIT}.disabled"
    rm -f "$HOME_DIR/.config/systemd/user/default.target.wants/${SERVICE}.service"
    if [ -d "/run/user/$USER_UID" ]; then
      sudo -u "$RUN_USER" env XDG_RUNTIME_DIR="/run/user/$USER_UID" \
        systemctl --user daemon-reload 2>/dev/null || true
    fi
    echo "Disabled legacy user unit (kept as ${LEGACY_USER_UNIT}.disabled)"
  fi
  if [ "$DRY_RUN" -eq 0 ]; then
    for _ in $(seq 1 20); do
      ss -ltn 2>/dev/null | grep -q "127.0.0.1:$PORT " || break
      sleep 0.25
    done
  fi
fi

if [ ! -d "$(dirname "$SECRET_FILE")" ] && [ "$DRY_RUN" -eq 1 ]; then
  echo "+ install -d -m 700 $(dirname "$SECRET_FILE")"
elif [ "$DRY_RUN" -eq 0 ]; then
  install -d -m 700 "$(dirname "$SECRET_FILE")"
fi
if [ ! -s "$SECRET_FILE" ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "+ generate $SECRET_FILE with a random OPENCODE_SERVER_PASSWORD"
  else
    umask 077
    printf 'OPENCODE_SERVER_PASSWORD=%s\n' "$(openssl rand -hex 24)" > "$SECRET_FILE"
    echo "Generated $SECRET_FILE"
  fi
fi

# The service gets a minimal environment (no shell rc files). Mirror the
# opencode-related exports from ~/.bashrc here. Values are written into the
# EnvironmentFile at install time because systemd does not execute shell
# substitutions.
#
# These keys are upserted on every run, so re-running after rotating
# engram-cloud.token refreshes them. OPENCODE_SERVER_PASSWORD is never
# touched here.
# systemd's EnvironmentFile parses quotes, backslashes and strips trailing
# whitespace. Quote + escape values that contain characters outside the safe
# set so future key formats cannot corrupt the file.
env_value() {
  case "$1" in
    *[!A-Za-z0-9_/=+-]*)
      escaped="$(printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g')"
      printf '"%s"' "$escaped"
      ;;
    *) printf '%s' "$1" ;;
  esac
}

set_env() {
  key="$1"
  value="$2"
  if [ "$DRY_RUN" -eq 1 ]; then
    if grep -q "^${key}=" "$SECRET_FILE" 2>/dev/null; then
      echo "+ update ${key}=... in $SECRET_FILE"
    else
      echo "+ append ${key}=... to $SECRET_FILE"
    fi
    return 0
  fi
  tmp="$(mktemp "$(dirname "$SECRET_FILE")/.${SERVICE}.env.XXXXXX")"
  grep -v "^${key}=" "$SECRET_FILE" > "$tmp" || true
  printf '%s=%s\n' "$key" "$(env_value "$value")" >> "$tmp"
  chmod 600 "$tmp"
  chown "$RUN_USER:$GROUP" "$tmp" 2>/dev/null || true
  mv -f "$tmp" "$SECRET_FILE"
}

unset_env() {
  key="$1"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "+ remove ${key} from $SECRET_FILE"
    return 0
  fi
  if grep -q "^${key}=" "$SECRET_FILE" 2>/dev/null; then
    tmp="$(mktemp "$(dirname "$SECRET_FILE")/.${SERVICE}.env.XXXXXX")"
    grep -v "^${key}=" "$SECRET_FILE" > "$tmp" || true
    chmod 600 "$tmp"
    chown "$RUN_USER:$GROUP" "$tmp" 2>/dev/null || true
    mv -f "$tmp" "$SECRET_FILE"
  fi
}

# Websearch is keyless and configured in /opt/stacks/opencode.json
# ("websearch": {"provider": "random"}). Strip legacy v1 settings left in
# the env file by older installs.
unset_env OPENCODE_ENABLE_EXA
unset_env OPENCODE_WEBSEARCH_PROVIDER
unset_env EXA_API_KEY
unset_env OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS
if [ -s /opt/secrets/engram-cloud.token ]; then
  set_env ENGRAM_CLOUD_AUTOSYNC 1
  set_env ENGRAM_CLOUD_TOKEN "$(cat /opt/secrets/engram-cloud.token)"
else
  echo "warning: /opt/secrets/engram-cloud.token missing; Engram cloud sync disabled" >&2
fi

# If the password line vanished from a hand-edited file, restore it without
# rotating an existing one. opencode v2 always requires a server password.
if [ "$DRY_RUN" -eq 0 ] && ! grep -q '^OPENCODE_SERVER_PASSWORD=' "$SECRET_FILE"; then
  printf 'OPENCODE_SERVER_PASSWORD=%s\n' "$(openssl rand -hex 24)" >> "$SECRET_FILE"
  echo "Restored missing OPENCODE_SERVER_PASSWORD in $SECRET_FILE"
fi

if [ "$DRY_RUN" -eq 0 ]; then
  chown "$RUN_USER:$GROUP" "$SECRET_FILE"
  chmod 600 "$SECRET_FILE"
fi

if [ -z "$OPENCODE_BIN" ]; then
  for candidate in "$HOME_DIR/.opencode/bin/opencode" /usr/local/bin/opencode /usr/bin/opencode; do
    if [ -x "$candidate" ]; then
      OPENCODE_BIN="$candidate"
      break
    fi
  done
fi
if [ -z "$OPENCODE_BIN" ]; then
  OPENCODE_BIN="$(sudo -u "$RUN_USER" env PATH="$HOME_DIR/.opencode/bin:/usr/local/bin:/usr/bin:/bin" sh -c 'command -v opencode' || true)"
fi
if [ -z "$OPENCODE_BIN" ] || [ ! -x "$OPENCODE_BIN" ]; then
  echo "opencode binary not found; install it first or pass --bin <path>" >&2
  exit 1
fi

if [ ! -d "$WORKDIR" ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "+ mkdir -p $WORKDIR && chown $RUN_USER:$GROUP $WORKDIR"
  else
    mkdir -p "$WORKDIR"
    chown "$RUN_USER:$GROUP" "$WORKDIR"
  fi
fi

if ! systemctl is-active --quiet "$SERVICE"; then
  if ss -ltn 2>/dev/null | grep -q "127.0.0.1:$PORT "; then
    if [ "$DRY_RUN" -eq 1 ] && [ "$LEGACY_PRESENT" -eq 1 ]; then
      echo "note: port $PORT is in use by the legacy user unit; install would stop it first"
    else
      echo "port $PORT is already in use on 127.0.0.1" >&2
      exit 1
    fi
  fi
fi

UNIT_CONTENT="[Unit]
Description=opencode v2 serve (web UI + API, localhost + Tailscale Serve)
After=network-online.target
Wants=network-online.target

[Service]
User=$RUN_USER
Group=$GROUP
WorkingDirectory=$WORKDIR
Environment=HOME=$HOME_DIR
Environment=PATH=$HOME_DIR/.local/bin:$HOME_DIR/.opencode/bin:/usr/local/bin:/usr/bin:/bin
EnvironmentFile=$SECRET_FILE
ExecStart=$OPENCODE_BIN serve --port $PORT --hostname 127.0.0.1
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target"

if [ "$DRY_RUN" -eq 1 ]; then
  echo "Would write $UNIT:"
  echo "----------------------------------------"
  echo "$UNIT_CONTENT"
  echo "----------------------------------------"
  echo "+ systemctl daemon-reload"
  echo "+ systemctl enable $SERVICE"
  if systemctl is-active --quiet "$SERVICE"; then
    echo "+ systemctl restart $SERVICE"
  else
    echo "+ systemctl start $SERVICE"
  fi
  if [ "$WITH_TAILSCALE" -eq 1 ]; then
    echo "+ tailscale serve --bg $PORT"
  fi
  exit 0
fi

printf '%s\n' "$UNIT_CONTENT" > "$UNIT"

systemctl daemon-reload
systemctl enable "$SERVICE"
if systemctl is-active --quiet "$SERVICE"; then
  systemctl restart "$SERVICE"
else
  systemctl start "$SERVICE"
fi

CODE=""
for _ in $(seq 1 30); do
  CODE="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/" || true)"
  if [ "$CODE" = "200" ]; then
    break
  fi
  sleep 0.5
done
# v2 serves the web shell without auth; the API is what the password guards.
# An unauthenticated request to /api/event must get 401, otherwise the password
# is not being enforced.
AUTH_CODE="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/api/event" || true)"
if [ "$AUTH_CODE" != "401" ]; then
  echo "warning: API answered ${AUTH_CODE:-nothing} without credentials - password not enforced?" >&2
fi

if [ "$WITH_TAILSCALE" -eq 1 ]; then
  if command -v tailscale >/dev/null 2>&1; then
    tailscale serve --bg "$PORT" || true
  else
    echo "tailscale not installed; skipping Tailscale Serve" >&2
  fi
fi

echo
echo "service:  systemctl status $SERVICE"
echo "logs:     journalctl -u $SERVICE -f"
echo "password: grep OPENCODE_SERVER_PASSWORD $SECRET_FILE  (web sign-in / API basic auth user: opencode)"
echo "local:    http://127.0.0.1:$PORT  (HTTP check: ${CODE:-failed}, auth check: ${AUTH_CODE:-failed})"
if [ "$WITH_TAILSCALE" -eq 1 ]; then
  echo "tailnet:  sudo tailscale serve status"
fi
echo "attach:   $OPENCODE_BIN --server http://127.0.0.1:$PORT"
