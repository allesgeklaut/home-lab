#!/usr/bin/env bash
# Persistent power-management setup for the B550 home-lab host.
#
# Generated 2026-11-29 from the live powertop(2.15)-tuned state
# (full snapshot: state-2026-11-29.txt next to this script).
# Machine: Gigabyte B550M AORUS ELITE AX, Pop!_OS 24.04, kernel 7.2.15-generic.
#
# Deliberately NOT done here (powertop keeps showing these as "Bad"):
#   * SATA ALPM host0-5: the kernel refuses min_power on this platform
#     (powertop GitHub issue #204). Worth ~0.3 W; 5 of 6 ports are empty.
#   * Steam Controller Puck (28de:1304) autosuspend: kept awake on purpose
#     (the wireless dongle has flaky wake-from-suspend behaviour).
#   * powertop.service stays disabled: a boot-time --auto-tune would flip the
#     Puck back to auto and override the choices encoded in this script.
set -euo pipefail

EXPECTED_BOARD="B550M AORUS ELITE AX"
MOUSE_DELAY_MS=900000

SYSCTL_FILE=/etc/sysctl.d/99-powertop-tune.conf
UDEV_FILE=/etc/udev/rules.d/90-usb-powersave.rules
MODPROBE_FILE=/etc/modprobe.d/audio-powersave.conf

SYSCTL_CONTENT=$(cat <<'EOF'
# powertop persistence — written by powertop/setup.sh
kernel.nmi_watchdog = 0
vm.dirty_writeback_centisecs = 1500
EOF
)

UDEV_CONTENT=$(cat <<'EOF'
# USB/PCI power persistence — written by powertop/setup.sh
# ITE Device + Bluetooth Radio: autosuspend (as powertop tuned)
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="048d", ATTR{idProduct}=="5702", ATTR{power/control}="auto"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="0bda", ATTR{idProduct}=="0852", ATTR{power/control}="auto"
# G203 LIGHTSYNC mouse: autosuspend after 15 min (manual fix made permanent)
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="046d", ATTR{idProduct}=="c092", ATTR{power/control}="auto", ATTR{power/autosuspend_delay_ms}="900000"
# Steam Controller Puck: deliberately kept AWAKE (wake reliability)
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="28de", ATTR{idProduct}=="1304", ATTR{power/control}="on"
# Runtime PM for PCI devices — mirrors powertop --auto-tune
ACTION=="add", SUBSYSTEM=="pci", TEST=="power/control", ATTR{power/control}="auto"
EOF
)

MODPROBE_CONTENT=$(cat <<'EOF'
# Audio codec power management — written by powertop/setup.sh
options snd_hda_intel power_save=1
EOF
)

usage() {
  cat <<'USAGE'
usage: setup.sh [--apply | --revert | --status]

  (no flag)   dry run: print the plan, change nothing
  --status    read-only: current live values vs targets
  --apply     write the config files, apply live, verify (needs sudo)
  --revert    remove the files (needs sudo; kernel defaults return on reboot)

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
  show_file "1/3 $SYSCTL_FILE" "$SYSCTL_CONTENT"
  show_file "2/3 $UDEV_FILE" "$UDEV_CONTENT"
  show_file "3/3 $MODPROBE_FILE" "$MODPROBE_CONTENT"
  echo "then:"
  echo "  sysctl --load=$SYSCTL_FILE"
  echo "  udevadm control --reload-rules"
  echo "  live-set USB power/control + mouse delay + audio power_save + PCI runtime PM"
  echo
  echo "apply with: sudo $0 --apply"
}

status() {
  echo "board: $(cat /sys/class/dmi/id/product_name 2>/dev/null || echo '?')"
  echo
  printf '%-50s %s\n' "TARGET" "LIVE"
  printf '%-50s %s\n' "kernel.nmi_watchdog (want 0)" \
    "$(cat /proc/sys/kernel/nmi_watchdog 2>/dev/null || echo '?')"
  printf '%-50s %s\n' "vm.dirty_writeback_centisecs (want 1500)" \
    "$(cat /proc/sys/vm/dirty_writeback_centisecs 2>/dev/null || echo '?')"
  printf '%-50s %s\n' "snd_hda_intel power_save (want 1)" \
    "$(cat /sys/module/snd_hda_intel/parameters/power_save 2>/dev/null || echo '?')"
  echo
  for d in /sys/bus/usb/devices/*; do
    [ -f "$d/idVendor" ] || continue
    local vid pid want label live
    vid=$(cat "$d/idVendor")
    pid=$(cat "$d/idProduct" 2>/dev/null || true)
    case "$vid:$pid" in
      048d:5702) want="auto" ;;
      0bda:0852) want="auto" ;;
      046d:c092) want="auto + delay ${MOUSE_DELAY_MS}ms" ;;
      28de:1304) want="on (deliberate)" ;;
      *) continue ;;
    esac
    label="$vid:$pid $(cat "$d/product" 2>/dev/null || echo '')"
    live="$(cat "$d/power/control" 2>/dev/null || echo '?')/$(cat "$d/power/autosuspend_delay_ms" 2>/dev/null || echo '-')"
    printf '%-50s %s (want %s)\n' "$label" "$live" "$want"
  done
  echo
  local pci_auto=0 pci_total=0
  for c in /sys/bus/pci/devices/*/power/control; do
    pci_total=$((pci_total + 1))
    if [ "$(cat "$c" 2>/dev/null || true)" = "auto" ]; then
      pci_auto=$((pci_auto + 1))
    fi
  done
  printf 'PCI runtime PM auto: %s/%s (want all auto)\n' "$pci_auto" "$pci_total"
  echo
  local f
  for f in "$SYSCTL_FILE" "$UDEV_FILE" "$MODPROBE_FILE"; do
    if [ -f "$f" ]; then
      echo "persisted: $f"
    else
      echo "MISSING:   $f"
    fi
  done
}

apply() {
  printf '%s\n' "$SYSCTL_CONTENT"   > "$SYSCTL_FILE";   echo "wrote $SYSCTL_FILE"
  printf '%s\n' "$UDEV_CONTENT"     > "$UDEV_FILE";     echo "wrote $UDEV_FILE"
  printf '%s\n' "$MODPROBE_CONTENT" > "$MODPROBE_FILE"; echo "wrote $MODPROBE_FILE"
  sysctl --load="$SYSCTL_FILE" >/dev/null
  udevadm control --reload-rules

  # Live state for the running boot; the files cover future boots and replugs.
  for d in /sys/bus/usb/devices/*; do
    [ -f "$d/idVendor" ] || continue
    case "$(cat "$d/idVendor"):$(cat "$d/idProduct" 2>/dev/null || true)" in
      048d:5702|0bda:0852)
        echo auto > "$d/power/control"
        ;;
      046d:c092)
        echo auto > "$d/power/control"
        echo "$MOUSE_DELAY_MS" > "$d/power/autosuspend_delay_ms" 2>/dev/null || true
        ;;
      28de:1304)
        echo on > "$d/power/control"
        ;;
    esac
  done
  if [ -f /sys/module/snd_hda_intel/parameters/power_save ]; then
    echo 1 > /sys/module/snd_hda_intel/parameters/power_save
  fi
  for c in /sys/bus/pci/devices/*/power/control; do
    echo auto > "$c" 2>/dev/null || true
  done
  echo "applied. verification:"
  echo
  status
}

revert() {
  rm -f "$SYSCTL_FILE" "$UDEV_FILE" "$MODPROBE_FILE"
  udevadm control --reload-rules
  echo "removed the three config files. Kernel defaults return on reboot."
  echo "(Run powertop --auto-tune again if you want the old live state back.)"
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
