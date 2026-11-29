# Power-management persistence for the B550 host

`powertop --auto-tune` results do not survive a reboot, and powertop 2.15 has no
`--auto-tune-dump` flag, so the tuned state of this machine is encoded here as
three config files, written by `setup.sh`.

**Machine:** Gigabyte B550M AORUS ELITE AX · Pop!_OS 24.04 · kernel 7.2.15-generic
**State captured:** 2026-11-29 (full snapshot: `state-2026-11-29.txt`)

## What gets persisted

| File | Contents |
| --- | --- |
| `/etc/sysctl.d/99-powertop-tune.conf` | `kernel.nmi_watchdog=0`, `vm.dirty_writeback_centisecs=1500` |
| `/etc/udev/rules.d/90-usb-powersave.rules` | USB autosuspend for ITE `048d:5702` + Bluetooth `0bda:0852`; G203 mouse `046d:c092` autosuspend with a **15-min delay** (the manual mouse fix, made permanent); Steam Controller Puck `28de:1304` kept **awake** on purpose; runtime PM = `auto` for PCI devices |
| `/etc/modprobe.d/audio-powersave.conf` | `snd_hda_intel power_save=1` |

USB/PCI rules match by vendor/product ID, so moving devices between ports
changes nothing.

## Deliberately not tuned (powertop shows these as "Bad" — ignore them)

- **SATA ALPM (host0–5):** the kernel refuses the `min_power` write on this
  platform (powertop GitHub issue #204; affects recent kernels, we're on 7.2).
  Worth ~0.3 W, and five of the six ports are empty anyway.
- **Steam Controller Puck autosuspend:** the wireless dongle has flaky
  wake-from-suspend behaviour; it stays awake on purpose.
- **powertop.service:** stays disabled (it ships with the powertop package,
  currently disabled). A boot-time `--auto-tune` would flip the Puck back to
  `auto` and override the choices encoded here.

## Usage

```bash
./setup.sh            # dry run — print the plan, change nothing
./setup.sh --status   # read-only: live values vs targets (use after reboot to verify)
sudo ./setup.sh --apply   # write the files, apply live, verify
sudo ./setup.sh --revert  # remove the files (kernel defaults return on reboot)
```

Re-running is safe (idempotent). `--apply`/`--revert` refuse to run on a
different board unless `FORCE=1` is set.

## Re-auditing after hardware or kernel changes

1. Run `sudo powertop` and compare the Tunables tab against `state-2026-11-29.txt`.
2. Anything new worth keeping → add a rule to `UDEV_CONTENT` in `setup.sh`,
   re-run, commit. (A fresh report can be dumped with
   `sudo powertop --html=/tmp/powertop.html`.)
3. The six SATA "Bad" rows will remain on recent kernels — expected, not a todo.

## References

- powertop issue #204 — SATA link PM broken on kernels newer than 6.14
- ArchWiki: Powertop — marks udev/sysctl persistence as the recommended route
- TLP FAQ — why `powertop --auto-tune` should not be combined with TLP
