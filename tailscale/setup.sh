#!/usr/bin/env bash
# Persistent sysctl config for the Tailscale exit node / subnet router
# on the B550 home-lab host (node name: pop-os).
#
# Created 2026-12-02. `tailscale set --advertise-exit-node` advertises
# 0.0.0.0/0 + ::/0 (next to the long-standing 192.168.0.0/24 subnet route).
# Tailscale's relay check requires BOTH IPv4 and IPv6 forwarding to be on;
# net.ipv4.ip_forward already was 1 (Docker enables it globally), but
# net.ipv6.conf.all.forwarding was 0 — hence the admin-console
# "Unable to relay traffic" banner and the local health warnable
# ip-forwarding-off.
#
# accept_ra=2 is the load-bearing subtlety: with forwarding enabled the
# kernel ignores Router Advertisements at the default accept_ra=1, so this
# desktop's native SLAAC IPv6 would silently expire a few hours after
# --apply. accept_ra=2 keeps processing RAs even while forwarding
# (ip-sysctl: "Overrules forwarding behaviour").
#
# enp5s0 is this machine's wired WAN NIC; the all/default entries cover
# interfaces that appear later (e.g. a WiFi NIC).
set -euo pipefail

EXPECTED_BOARD="B550M AORUS ELITE AX"
WAN_IFACE=enp5s0

SYSCTL_FILE=/etc/sysctl.d/99-tailscale.conf

SYSCTL_CONTENT=$(cat <<EOF
# Tailscale exit node / subnet router — written by tailscale/setup.sh
net.ipv4.ip_forward = 1
net.ipv6.conf.all.forwarding = 1
# accept_ra=2: keep accepting RAs despite forwarding, so the host's own
# SLAAC IPv6 (2a02:8388:...) does not silently die within hours.
net.ipv6.conf.all.accept_ra = 2
net.ipv6.conf.default.accept_ra = 2
net.ipv6.conf.$WAN_IFACE.accept_ra = 2
EOF
)

usage() {
  cat <<'USAGE'
usage: setup.sh [--apply | --revert | --status]

  (no flag)   dry run: print the plan, change nothing
  --status    read-only: live sysctls vs targets, plus tailscale relay health
  --apply     write the config file, load it, verify (needs sudo)
  --revert    remove the file (needs sudo; kernel defaults return on reboot)

FORCE=1 overrides the board check for --apply / --revert.
USAGE
}

show_file() {
  echo "would write $1:"
  printf '%s\n' "$2" | sed 's/^/    /'
  echo
}

plan() {
  echo "== DRY RUN — nothing is written =="
  echo
  show_file "1/1 $SYSCTL_FILE" "$SYSCTL_CONTENT"
  echo "then:"
  echo "  sysctl --load=$SYSCTL_FILE"
  echo
  echo "after --apply, still needed outside this script:"
  echo "  1. approve: login.tailscale.com/admin/machines -> pop-os -> Edit route settings -> 'Use as exit node'"
  echo "  2. on the travel device: tailscale set --exit-node=pop-os   (iOS: app -> ⋯ -> Use exit node)"
  echo
  echo "apply with: sudo $0 --apply"
}

check_sysctl() {
  local path="/proc/sys/${1//./\/}" want="$2" live
  live=$(cat "$path" 2>/dev/null || echo '?')
  if [ "$live" = "$want" ]; then
    printf '  OK    %-48s %s\n' "$1" "$live"
  else
    printf '  FIX   %-48s %s (want %s)\n' "$1" "$live" "$want"
  fi
}

status() {
  echo "board: $(cat /sys/class/dmi/id/product_name 2>/dev/null || echo '?')"
  echo "tailscaled: $(systemctl is-active tailscaled 2>/dev/null || echo '?')"
  echo
  echo "sysctls:"
  check_sysctl net.ipv4.ip_forward 1
  check_sysctl net.ipv6.conf.all.forwarding 1
  check_sysctl net.ipv6.conf.all.accept_ra 2
  check_sysctl net.ipv6.conf.default.accept_ra 2
  check_sysctl net.ipv6.conf.$WAN_IFACE.accept_ra 2
  echo
  if [ -f "$SYSCTL_FILE" ]; then
    echo "persisted: $SYSCTL_FILE"
  else
    echo "MISSING:   $SYSCTL_FILE (not installed yet — run: sudo $0 --apply)"
  fi
  echo
  echo "tailscale:"
  if tailscale status 2>/dev/null | grep -q "IP forwarding is disabled"; then
    echo "  BAD: health warnable ip-forwarding-off still active"
  else
    echo "  OK:  no forwarding warning in tailscale status"
  fi
  echo "  advertised: $(tailscale debug prefs 2>/dev/null | tr -d '\n\t' | grep -o '"AdvertiseRoutes": \[[^]]*\]' || echo '?')"
}

apply() {
  printf '%s\n' "$SYSCTL_CONTENT" > "$SYSCTL_FILE"
  echo "wrote $SYSCTL_FILE"
  sysctl --load="$SYSCTL_FILE" >/dev/null
  echo
  echo "applied. verification:"
  echo
  status
  echo
  echo "note: tailscale re-evaluates the forwarding health warnable within ~a"
  echo "minute; if status above still shows BAD, re-run: $0 --status"
  echo
  echo "next steps outside this script:"
  echo "  1. approve: login.tailscale.com/admin/machines -> pop-os -> Edit route settings -> 'Use as exit node'"
  echo "     (the console's 'Unable to relay traffic' banner clears once the node re-reports healthy)"
  echo "  2. on the travel device: tailscale set --exit-node=pop-os   (iOS: app -> ⋯ -> Use exit node)"
  echo "  3. verify there: ifconfig.me must show the home IP, not the wifi's"
}

revert() {
  rm -f "$SYSCTL_FILE"
  echo "removed $SYSCTL_FILE. Kernel defaults return on reboot."
  echo "(Live values stay until then; manual live undo would be:"
  echo " sysctl net.ipv4.ip_forward=0 net.ipv6.conf.all.forwarding=0 net.ipv6.conf.all.accept_ra=1)"
}

mode=plan
case "${1:-}" in
  "") ;;
  --apply)  mode=apply ;;
  --revert) mode=revert ;;
  --status) mode=status ;;
  -h|--help) usage; exit 0 ;;
  *) echo "error: unknown option: $1" >&2; usage >&2; exit 2 ;;
esac

board=$(cat /sys/class/dmi/id/product_name 2>/dev/null || echo "unknown")
if [ "$mode" = "apply" ] || [ "$mode" = "revert" ]; then
  if [ "$(id -u)" -ne 0 ]; then
    echo "error: '$mode' needs root — run: sudo $0 $1" >&2
    exit 1
  fi
  if [ "${FORCE:-0}" != "1" ] && [ "$board" != "$EXPECTED_BOARD" ]; then
    echo "refusing: host board is '$board'; this script was generated for '$EXPECTED_BOARD'." >&2
    echo "Set FORCE=1 to run anyway." >&2
    exit 1
  fi
fi

case "$mode" in
  plan)   plan ;;
  status) status ;;
  apply)  apply ;;
  revert) revert ;;
esac
