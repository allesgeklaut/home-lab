# Strata — local MoE engine

[Strata](https://github.com/Niko1221/Strata) runs large mixture-of-experts
models on a single consumer GPU by keeping the hot experts in VRAM and streaming
the rest from RAM. It serves an OpenAI-compatible API (`/v1/chat/completions`,
`/v1/models`) and an Anthropic-compatible one (`/v1/messages`), plus a web chat
and monitor.

**Not in use since 2026-12-26:** `mistral-5-nano-ultra` moved to Radiance
(`../radiance/`), like Qwen4-35B before it. This stack is kept as the way back.
Qwen4 and Qwen3.8-Flash-Next were removed from it the same day; git history has
their services, settings and measurements.

## Shape

One service in `compose.yml`, `restart: "no"`: `strata-nano`, port 8093. No
LiteLLM route points at it. It stays in the comfyui-proxy and
`EXTRA_GPU_CONTAINERS` lists, so it is stopped when another model needs the card,
also while it is answering.

To go back, restore from git history the route in `litellm/config/config.yaml`
and the whole `mistral-5-nano-ultra` entry of `MODEL_CONTAINERS` with
`STRATA_NANO_API_BASE` in `litellm/compose.yml`, stop `radiance-nano` first, and
recreate LiteLLM. That entry carries the settings the idle manager needs for
Strata (metrics URL, key, boot timeout).

## Mistral 5 Nano

The route keeps its old name; since 2026-12-25 it serves the GSQ-RCO `IQ3_S`
GGUF, not the Ultra pack. The `nano-iq3s` preset runs the image pinned in
`compose.yml` (`STRATA_IMAGE_TAG`, currently `0.2.42-rocm-gfx120x`), with a
262,144-token context, one active slot, CPU vision and DMTP5 drafting. The host
cache parks up to three conversations of at least 2,048 tokens within
3,072 MiB. Check `nano-iq3s.engine.log` under `data/state/strata/launch/` for
`DMTP-5 loaded` and `conv-cache: restored`.

`NCX_SPEC_SAMPLED=1` lets sampled requests, which agent runs are, use drafting
too. Writing speed in tok/s on 2026-12-25 (engine 0.1.94, sampled requests,
six CPU workers, 196,608 context, 700 tokens per reply):

| Model and task | Drafting off | Drafting on |
|---|---|---|
| Ultra, explaining files | 38.8 | 44.1 |
| Ultra, rewriting a file | 38.6 | 82.1 |
| `IQ3_S`, explaining files | 48.2 | 57.9 |
| `IQ3_S`, rewriting a file | 47.7 | 102.5 |

At 262,144 context `IQ3_S` wrote 55.6 and 103.8, and it read a 197,000-token
prompt in about 7 minutes. It solved `query`, `sheet` and `journal` from
`eval/`, each in one run.

To go back to Ultra: set `MODEL=Ultra`, `PRESET=nano-extended-mtp` and
`CONTEXT=196608`, set the context in `opencode.json` to match, and recreate
`strata-nano`. The Ultra pack was deleted on 2026-12-25, so Strata downloads it
again (51 GB).

`NCX_CPU_EXPERTS=6` in `.env-nano` computes missed experts on the CPU during
decode. Strata turns that off by itself here (pinned host link 28.2 GB/s,
its cutoff is 20), but on 2026-12-22 the same five requests through LiteLLM
decoded at 34.8 tok/s without it and 38.3 tok/s with it (engine 0.1.88, one
run each). Prefill did not change (630 / 629 tok/s cold). Eight threads gave
38.5 tok/s, so six stays. CPU temperature averaged 58 C without, 65 C with
six. Answer quality was not compared.

## Hardware

64 GB RAM, Ryzen 5 5600XT, **Radeon RX 9060 XT 16 GB** (RDNA 4, `gfx1200`) →
image flavor `rocm-gfx120x`.

## First start

```sh
cd /opt/stacks/strata
cp .env.example .env             # fresh checkout: once, then edit
cp .env-nano.example .env-nano
docker compose create strata-nano
```

Strata downloads the [`IQ3_S` GGUF](https://huggingface.co/ISTA-DASLab/NemoChonk-Nano-95B-A7B-Preview-GSQ-RCO-GGUF)
and its companions into `data/` on the first launch. Allow about 43 GB of disk
space. Leave `MODEL_PATH` unset.

## Removing it again

```sh
cd /opt/stacks/strata && docker compose rm -sf strata-nano
```

Then take `strata-nano` out of `EXTRA_GPU_CONTAINERS` and `GPU_CONTAINERS` and
drop the `/opt/secrets/strata.env` env_file line in `litellm/compose.yml`, remove
it from `gpu_containers` in `/opt/secrets/lifecycle-policy.json` (restart the
gateway) and from `scripts/server-health.sh`.

## Notes

- The container runs as **root with `no-new-privileges:true`**. uid 1000 was
  tried on 2026-11-25 and reverted the same day: it served fine, but every start
  printed `cannot create /run/strata-phase: Permission denied`, and the launcher
  refuses a `state/strata/runtime` owned by another user.
- No memory limit on the container on purpose: Strata plans from the whole
  computer's RAM. A limit turns a tight fit into an OOM kill.
- `ulimits.memlock: -1` lets it pin the expert weights in RAM; without it the
  kernel swaps them out and throughput collapses.
- `./data` is gitignored. The key is defined in `/opt/secrets/strata.env`; the
  engine also keeps its own copy at `data/state/api-key` (mode 0600), which is
  gitignored but does ride along in the NAS backup.
- Every setting is declarative: the entrypoint turns `.env-nano` into
  `strata launch` flags and re-saves the launch preset on every start. The one
  exception is `STRATA_SET`: it stays in the preset's `extra` object after the
  variable is emptied, so clear it in that file (root-owned).
- **Firewall:** 8093 is not in the LAN allowlist of `firewall/firewall-setup.py`
  (`TCP_PORTS`), so only this host and containers reach it. Opening it would
  send the service key in cleartext over the LAN.
