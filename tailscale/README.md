# Tailscale exit node / subnet router sysctls for the B550 host

`pop-os` (this machine) advertises `192.168.0.0/24` as a subnet route and,
since 2026-12-02, also acts as a **tailscale exit node** (`0.0.0.0/0` +
`::/0`) — so a device on hostile wifi can tunnel all its traffic home.
Relaying requires kernel packet forwarding, which is *not* a default and
was only half-on here: `net.ipv4.ip_forward=1` (Docker sets it globally)
but `net.ipv6.conf.all.forwarding=0`. Tailscale checks **both** families
when `::/0` is advertised, so the admin console showed *"Unable to relay
traffic"* and `tailscale status` carried the `ip-forwarding-off` warnable.

**Machine:** Gigabyte B550M AORUS ELITE AX · Pop!_OS 24.04 · tailscaled 1.104.7 · WAN NIC `enp5s0`

## What gets persisted

| File | Contents |
| --- | --- |
| `/etc/sysctl.d/99-tailscale.conf` | `net.ipv4.ip_forward=1`, `net.ipv6.conf.all.forwarding=1`, `accept_ra=2` for `all`/`default`/`enp5s0` |

The `accept_ra=2` lines are the subtle part: with forwarding enabled the
kernel stops processing Router Advertisements at the default
`accept_ra=1`, so the host's own SLAAC IPv6 (`2a02:8388:…`) would
*silently expire a few hours later*. `accept_ra=2` keeps the desktop's
native IPv6 alive while it forwards other people's packets.

## Usage

```bash
./setup.sh            # dry run — print the plan, change nothing
./setup.sh --status   # read-only: live sysctls + tailscale relay health
sudo ./setup.sh --apply   # write the file, load it, verify
sudo ./setup.sh --revert  # remove the file (defaults return on reboot)
```

Re-running is safe (idempotent). `--apply`/`--revert` refuse to run on a
different board unless `FORCE=1` is set.

## After `--apply` — the parts this script cannot do

1. **Approve the exit node** in the admin console:
   `login.tailscale.com/admin/machines` → pop-os → ⋯ → *Edit route
   settings* → enable *Use as exit node*. The console's relay banner
   clears once the node re-reports healthy (~a minute).
2. **On the travel device**, select it: `sudo tailscale set
   --exit-node=pop-os` (Linux) or Tailscale app → ⋯ → *Use exit node*
   (iOS). Verify with `tailscale exit-node list` there.
3. **Check the tunnel**: ifconfig.me from the travel device must show
   the home IP, not the wifi's.

## Field notes for public-wifi use

- Sign into the venue's **captive portal first**, *then* enable the exit
  node — while it is on, the portal page won't load. Toggle off, sign in,
  toggle back on.
- **pop-os must stay on and awake.** With an exit node selected the
  client fails closed: if pop-os sleeps or powers off, the travel device
  has no internet at all. Check Settings → Power → automatic suspend.
- Throughput is bounded by the **home connection's upload**, since every
  packet detours through it.

## References

- Tailscale KB 1103 (exit nodes) and KB 1019 (subnet routers — "enable
  IP forwarding" requires both `ip_forward` and
  `net.ipv6.conf.all.forwarding`)
- tailscale/tailscale#12345 — v4-only nodes tripping the relay banner
  when `::/0` is advertised but v6 forwarding is off
- `ip-sysctl.rst` — `accept_ra`: `2` = accept RAs even with forwarding on
- `powertop/` — sibling host-tuning stack this one is modelled on
