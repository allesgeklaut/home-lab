# Strata — local MoE engine

[Strata](https://github.com/Niko1221/Strata) runs large mixture-of-experts
models on a single consumer GPU by keeping the hot experts in VRAM and streaming
the rest from RAM. It serves an OpenAI-compatible API (`/v1/chat/completions`,
`/v1/models`) and an Anthropic-compatible one (`/v1/messages`), plus a web chat
and monitor.

Here it serves one model, **Mistral 5 Nano** (`strata-nano`, port 8093), as
LiteLLM's `mistral-5-nano-ultra`. Qwen4-35B moved to Radiance
(`../radiance/`), and it and Qwen3.8-Flash-Next were removed from this stack on
2026-12-26; git history has their services, settings and measurements.

## Shape

One service in `compose.yml`, `restart: "no"`: the card is 16 GB and only one
tenant may hold it. LiteLLM cold-starts it on demand and stops it after
`IDLE_TIMEOUT` without requests:

```
client → litellm :4000 → (start strata-nano, wait health) → :8093 → engine
                        ↑ stops it again after 900 s without requests
```

It shares `switch_group: llm` with the two Radiance servers. While one of them
has active requests or its idle status is unknown, a request for another returns
HTTP 503. Retry after it becomes idle.

Wiring:

| What | Where |
| --- | --- |
| Route `mistral-5-nano-ultra` → `http://<lan>:8093/v1` | `litellm/config/config.yaml` |
| Idle management of the container | `litellm/compose.yml` → `MODEL_CONTAINERS` |
| Stopped before ComfyUI starts | `litellm/compose.yml` → `GPU_CONTAINERS` (comfyui-proxy) |
| LiteLLM allowed to start/stop it | `portainer/lifecycle/policy.example.json` → `gpu_containers` (live copy: `/opt/secrets/lifecycle-policy.json`) |
| Service key | `/opt/secrets/strata.env` (`API_KEY`), also loaded by LiteLLM |

The last two are the ones a rebuild forgets: the lifecycle gateway enforces its
own container allowlist, so a correct `MODEL_CONTAINERS` entry still 403s until
`strata-nano` is in the policy — and a missing key file silently turns every
metrics probe into `unknown` (see "Verify on first boot").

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

Add `strata-nano` to the live lifecycle GPU allowlist, restart the gateway,
recreate LiteLLM and comfyui-proxy, and request the model through LiteLLM.
Strata downloads the [`IQ3_S` GGUF](https://huggingface.co/ISTA-DASLab/NemoChonk-Nano-95B-A7B-Preview-GSQ-RCO-GGUF)
and its companions into `data/` on the first launch. Allow about 43 GB of disk
space. Leave `MODEL_PATH` unset.

## Verify on first boot

The idle manager probes the backend *before every stop* and refuses to stop
unless the probe answers `idle` (`custom_callbacks.py`, `_idle_container`). A
metrics endpoint it cannot read means the model is never stopped and stays in
RAM and VRAM, with one log line per tick as the only sign. With the model loaded
and idle, both gauges must appear and read `0`:

```sh
KEY=$(docker exec strata-nano strata launch --show-key --preset nano-iq3s)
curl -s -H "Authorization: Bearer $KEY" 'http://192.168.0.46:8093/metrics?format=prometheus' | grep -E 'vllm:num_requests_(running|waiting)'
```

A `401`, a JSON body or no lines at all breaks the stop gate: check the key, the
`?format=prometheus` and the address. `docker logs litellm` must say `idle` for
the backend probe, never `unknown; not stopping`.

## Removing it again

```sh
cd /opt/stacks/strata && docker compose rm -sf strata-nano
# then drop from litellm/: the mistral-5-nano-ultra entry in config.yaml, its
# MODEL_CONTAINERS entry, STRATA_NANO_API_BASE, the /opt/secrets/strata.env
# env_file line and `strata-nano` from the comfyui-proxy GPU_CONTAINERS list;
# recreate litellm and comfyui-proxy.
```

Also remove `strata-nano` from `gpu_containers` in
`/opt/secrets/lifecycle-policy.json` (and restart the gateway) and from
`scripts/server-health.sh`.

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
