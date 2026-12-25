# Strata — local MoE engine

[Strata](https://github.com/Niko1221/Strata) runs large mixture-of-experts
models on a single consumer GPU by keeping the hot experts in VRAM and
streaming the rest from RAM (and, for Hy4-Flash, from the SSD). It serves an
OpenAI-compatible API (`/v1/chat/completions`, `/v1/models`) and an
Anthropic-compatible one (`/v1/messages`), plus a web chat and monitor.

Strata serves three models: Qwen3.8-Flash-Next, Qwen4-35B-A3B and
Mistral 5 Nano.

## Shape: three models, four containers, one GPU

`strata/compose.yml` defines four services on one GPU,
like `llama-cpp` and `comfyui`, with `restart: "no"`: the card is 16 GB and
only one tenant may hold it. Each is **cold-started on demand by litellm** and
stopped after `IDLE_TIMEOUT`, exactly like
`llama-bolt` and `llama-glimmer`:

```
client → litellm :4000 → (start strata, wait health) → strata :8090 → engine
                        ↑ stops it again after 900 s without requests
```

`strata-qwen4` (8091), `strata-worker` (8092) and `strata-nano` (8093) use the same path. The
four entries share `switch_group: strata` in LiteLLM's `MODEL_CONTAINERS`.
When another Strata tenant has active requests or its idle status is
unknown, LiteLLM returns HTTP 503. Retry after the tenant becomes idle.

Wiring, all in `litellm/`:

| What | Where |
| --- | --- |
| Route `qwen3.8-flash-next` → `http://<lan>:8090/v1` | `litellm/config/config.yaml` |
| Idle management of the `strata` container | `litellm/compose.yml` → `MODEL_CONTAINERS` |
| Stopped before ComfyUI starts | `litellm/compose.yml` → `GPU_CONTAINERS` (comfyui-proxy) |
| LiteLLM allowed to start/stop the containers | `portainer/lifecycle/policy.example.json` → `gpu_containers` (live copy: `/opt/secrets/lifecycle-policy.json`) |
| Shared service key | `/opt/secrets/strata.env` (`API_KEY`), loaded by all tenants |

Since 2026-12-26 LiteLLM's `qwen4-35b` runs on Radiance (`../radiance/`) and the
`qwen4-35b-worker` route is gone; the two Strata Qwen4 containers are kept as a
way back.

`strata-worker` (port 8092, formerly LiteLLM `qwen4-35b-worker`) was the tier‑0
profile: Qwen4-35B-A3B (`UD-Q4_K_XL`), the same build as the main tenant,
served from its own `.env-qwen4-worker` (gitignored; `.env-qwen4-worker.example`
is the committed mirror) under a separate `qwen4-worker` launch preset —
deliberately not the old QFN preset name `worker`, whose persisted choices
still carried QFN serving overrides (kv k8v4 pins, a 6 GiB conversation
cache, a 42.8 GiB resident budget) and re-applied them to every launch
(found in review 2026-12-10). Measured on the original non-Swift build (same
450-token decode bench, effort off): PARALLEL=4 at the tenant's 262,144
context — solo 73.9/74.9 tok/s, inside the tenant's same-day single-slot
session band (74.3–85.0); four concurrent requests batch at 121.2 rows/s
aggregate; MTP drafting on (draft head downsized to Q4_K, ~53–55%
accepted). At PARALLEL=4 the launcher derives kv k8v4 (1.99 GiB per
slot) so four slots fit in RAM — the tenant's single slot runs kv int8.
Since 2026-12-11 the worker forces `kv=int8` over that derivation via
`STRATA_SET`: int8 prefilled 2.3-2.5x faster than k8v4 at every prompt
size on this pack (era-matched engine-log comparison; this worker
re-measured 712-724 tok/s on 5.2K fresh reads at k8v4, vs 1868 at 5.2K
and 2226 at 26.5K at int8), worth the ~2.3 GiB of RAM headroom for
prefill-heavy tier-0 runs. Exact int8 V values instead of rotated Q4_0
are a side benefit. Gotcha: the `KV=` env knob is NOT enough on this
profile — the launcher silently re-derives k8v4 at PARALLEL=4 over it;
only the STRATA_SET override wins.
Cutting the window to 64K was tried and rejected: ~3 tok/s solo, nothing
on aggregate. The original `strata` route keeps the QFN interactive profile;
Deep Research and security-watch run on the Qwen4 tenant instead
(switched 2026-12-10 — their runners' model line, `#xhigh` effort). All
four Strata tenants share the `strata` switch group, so a request to
another tenant gets a retryable 503 while any peer is still busy:
create the worker with `docker compose create strata-worker` and
let LiteLLM start it on demand. Dashboard
deployments use `STRATA_WORKER_URL` to display the worker's metrics.

The last two are the ones a rebuild forgets: the lifecycle gateway enforces its
own container allowlist, so a correct `MODEL_CONTAINERS` entry still 403s until
`strata` is in the policy — and a missing key file silently turns every metrics
probe into `unknown` (see "Verify on first boot").

## Mistral 5 Nano

LiteLLM `mistral-5-nano-ultra` starts `strata-nano` on port 8093. The route
keeps its old name; since 2026-12-25 it serves the GSQ-RCO `IQ3_S` GGUF, not
the Ultra pack. The separate `nano-iq3s` preset runs the same image as the
other tenants (`STRATA_IMAGE_TAG`, currently `0.2.42-rocm-gfx120x`), with a
262,144-token context, one active slot, CPU vision and DMTP5 drafting.
The host cache parks up to three conversations of at least 2,048 tokens
within 3,072 MiB. Check `nano-iq3s.engine.log` under
`data/state/strata/launch/` for `DMTP-5 loaded` and `conv-cache: restored`.

For a new deployment, copy `.env-nano.example` to `.env-nano`, include
`strata-nano` in the live lifecycle GPU allowlist, restart the gateway and
recreate LiteLLM and comfyui-proxy with the updated environment. Use
`docker compose create strata-nano` in this directory and request the model
through LiteLLM. Strata downloads the [`IQ3_S` GGUF](https://huggingface.co/ISTA-DASLab/NemoChonk-Nano-95B-A7B-Preview-GSQ-RCO-GGUF)
and its companions into the shared data volume on first launch. Allow about
43 GB of disk space. Leave `MODEL_PATH` unset.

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

## Second tenant: Qwen4-35B-A3B on the same stack

`strata-qwen4` is the same image and the same shape as the other managed GPU
tenants: another tenant of the one card, cold-started by litellm on the first
request for its model and stopped when idle. It runs Qwen4-35B-A3B — the
`qwen4exp` architecture on the `q4_lite` shape, 3B active of 35B — on its own
shape engine (`strata-q4-lite`, bundled with the pinned image; the version
it ships is in the engine log and the release notes).

Set `MODEL` in `.env-qwen4` for the main tenant and
`.env-qwen4-worker` for the worker. The catalog includes native
Compact, Balanced and Ultra tiers and GGUF builds from Unsloth,
ISTA-DASLab and UkisAI.

Both the main tenant and the worker use **UD-Q4_K_XL**. Keep the
UD-Q4_K_XL second shard (11.52 GB IQ4_NL lookup table).

Historical Swift measurements on 2026-12-15 through LiteLLM, reasoning off, two
runs per profile with 3,153 uncached input tokens and 450 output tokens:

| Profile | Prefill (tok/s) | Decode (tok/s) |
| --- | ---: | ---: |
| Main | 2,043–2,151 | 71.9–73.1 |
| Worker, one request | 1,973–2,028 | 70.4–73.0 |

Four concurrent worker requests (59 input and 450 output tokens each)
reached 123.0 rows/s during batched decode and 105.3 output tok/s
end to end. The earlier benchmarks used a different prompt.

The original **GSQ-RCO-IQ3_S** build kept ~95% of expert chunks on
the 16 GB card. Historical results from
2026-12-10, same bench (450-token decode at effort off, ~3.3K-token cold
prefill): Balanced 41-44 tok/s decode / 670-704 tok/s prefill;
GSQ-RCO-IQ3_S 58 tok/s / 1.4-1.5K tok/s; with the MTP drafter (below)
82-85 tok/s / 1.9-2.1K tok/s — decode ~1.9x and prefill ~2.9x Balanced.
These speed measurements do not measure answer quality.

Below a build's recommended card it still runs: what does not fit in VRAM is
read from pinned RAM, same answers, slower.

Beside the weights the engine reads the **PLE n-gram lookup table** — the
same mechanism as the main tenant's 28.8 GB shard 2: `per_layer_token_embd`,
~160M rows, no VRAM cost. The `.strata` tiers read the separate
`PLE-Q8_0.gguf` (21.76 GB; `PLE=q8` pins it, q4 would be 11.52 GB); the
UD-Q4_K_XL build uses shard 2 (11.52 GB IQ4_NL) and ignores `PLE=`. Total first
download for this build: ~37.1 GB (36.2 GB two-part model + 0.9 GB picture
reader; the MTP sidecar converts locally).

Deliberate settings:

- **`DRAFTING=auto`** (engine picks the MTP sidecar; DFlash2 is
  Flash-Next only). On GSQ-RCO-IQ3_S it pays: measured 2026-12-10, off
  58 tok/s decode / 1.4-1.5K tok/s prefill, auto (MTP) 82-85 tok/s /
  1.9-2.1K tok/s, ~65% of drafts accepted, answers identical. On the
  card-oversizing `.strata` tiers off was the measured best instead —
  spec-2 verification cost more than the drafts saved while experts sat
  in RAM — and the old `MTP init: cudaMalloc … out of memory` load
  failure of 0.1.74 is gone in 0.1.76 (the drafter's cost is priced into
  the cache, ~175 MiB draft head). Re-check when the build changes.
- **`VISION=on`** works on this card's serve path (measured): the reader
  runs as a CPU tower, keeping ~1.1 GiB of the card free for itself out of
  expert residency. The 0.2.29 app-level picture support for
  Compact/Balanced/Ultra is NVIDIA-only — an app limitation, not an
  engine one; the API path here answers pictures either way.
- **`STRATA_SET="kv=int8"`** — the KV cache format is pinned to int8. The
  150K-parking sessions (2026-12-10) had written `kv=k8v4` into the
  preset's saved choices, and it survived unnoticed in every start after
  (STRATA_SET settings persist in the preset's `extra` after the variable
  is emptied). Era-matched engine-log comparison 2026-12-11: k8v4
  prefilled 2.3-2.5x slower than int8 on this pack at every prompt size
  (1-5K fresh reads avg 610 vs 1497 tok/s, 10-20K avg 653 vs 1422).
  Re-measured on int8 with fresh cold prompts: ~5.2K reads 1977-2029
  tok/s, a 26.5K read 2296 tok/s — no length penalty at int8; the
  k8v4-era "prefill falls with prompt size" curve was the pin, not the
  engine. Decode and free-VRAM headroom unchanged. At PARALLEL=1 int8 is
  the launcher's own derivation anyway (only multi-slot profiles derive
  k8v4 so slots fit in RAM). The trade: k8v4 shrank parked-conversation
  bytes for 150K-class parking; if that is ever needed again, set
  `kv=k8v4` here and restart.

`vram-reserve` lowers the q4-lite tier floor (default 640 MiB on this
card) so more expert chunks stay on the card, but it is deliberately NOT
set: a floor of 256 starves the GDN prefill path — `forward: gdn_run(conv):
out of memory` from ~34K-token prompts. `--vram-budget-gib` is ignored by
q4-lite (Ling-only); `vram-reserve` is the working VRAM knob if one is ever
needed. `TUNE` is left at skip: the GGUF builds of this family ship a tuner
(thorough), the `.strata` tiers ship none — a tune writes its artifacts into
the data volume, so run it deliberately, not on every start.



| What | Value |
| --- | --- |
| Service / container | `strata-qwen4`, port `8091` |
| Settings | `strata/.env-qwen4` (gitignored; `.env-qwen4.example` is the template) |
| Build | `UD-Q4_K_XL` via `MODEL` — 24.7 GB GGUF weights the engine prepares (trunk, expert profile, mtp-rt); two-part file, its PLE table rides in part 2 |
| `PRESET` | `qwen4` — the tenants share `/data`, so distinct names keep presets, launch files and engine logs apart |
| Context | `262144` (the `.strata` tiers support 512K; chat memory is 10,560 B/token at int8) |
| Route | `qwen4-35b` → `http://<lan>:8091/v1`; the route and the idle alias keep the pack-agnostic `qwen4-35b-a3b`, the *served* id is build-specific (`qwen4-35b-a3b-ud-q4_k_xl`); OpenCode lists only this one |
| Vision | on — CPU reader tower, works on the serve path (the 0.2.29 app picture UI is NVIDIA-only) |
| Idle management | its own `MODEL_CONTAINERS` entry, `boot_timeout` 1800 (first start downloads ~37.1 GB) |

**The draft vocabulary has to be copied by hand.** With Strata 0.2.37 the
prepared `mtp-rt` folder of this build has no `draft_vocab.bin`, the engine
log says `strata mtp: cannot open .../draft_vocab.bin`, and drafting searches
the full vocabulary. Copy the shipped list from the running container, then
restart it:

```bash
docker exec strata-qwen4 cp /opt/strata/terminal/data/draft_vocab.bin \
  /data/Strata-data/models/qwen4-35b-a3b/mtp-rt/draft_vocab.bin
```

Repeat this if `mtp-rt` is ever prepared again. On 2026-12-22, eight requests
went from 73.8 to 77.9 tok/s with it (one run each), with 86 fewer experts
cached in VRAM.

All four tenants share the pin `STRATA_IMAGE_TAG=0.2.42-rocm-gfx120x`. Upstream does
not build every release for every flavor (several recent tags have no
gfx120x image — check with `docker manifest inspect` against a known-good
tag first). The pin freezes the *app*, not the engines: the launcher's
update feed can move an engine under a pinned app, and engine bumps have
lagged app bumps in practice.

**Never start multiple services by hand:** the tenants share one data volume
and Strata runs one model from it at a time; litellm's mutual exclusion is
what keeps them apart.

Three details make the idle manager work with Strata, because Strata is not
llama.cpp:

1. **Metrics dialect.** Strata publishes vLLM's metric names
   (`vllm:num_requests_running`, `vllm:num_requests_waiting`) instead of
   llama.cpp's `requests_processing`/`requests_deferred`. `IDLE_GAUGE_FAMILIES`
   in `litellm/config/custom_callbacks.py` accepts both; llama.cpp's gauges win when a
   backend offers both, so the existing slots are unchanged.
2. **The text body.** `/metrics` answers JSON to a plain request (the web
   monitor reads it) and Prometheus text only for `?format=prometheus` — hence
   the query string in the `metrics` URL.
3. **The key.** `/metrics` is not anonymous; the probe sends the service key as
   a bearer token (`metrics_key_env: API_KEY`).

## Hardware and model

Host after the RAM upgrade: 64 GB, Ryzen 5 5600XT, **Radeon RX 9060 XT 16 GB**
(RDNA 4, `gfx1200`) → image flavor `rocm-gfx120x`.

Configured pack: **Qwen3.8-Flash-Next IQ3_S** (ISTA-DASLab), 54.8 GB of weights.

| Size | Weights | Note |
| --- | ---: | --- |
| Q2_0 | 37.6 GB | fastest, "good" |
| IQ2_XS | 39.2 GB | fast, "better" |
| IQ3_XXS | 47.0 GB | slower, "great" |
| **IQ3_S** | **54.8 GB** | slowest, "best"; matches the full model on the published tests |

Upstream says IQ3_S fits 64 GB "with little else open". This host idles at
~10 GB used (immich, jellyfin, paperless, open-webui, litellm, engram…), so the
fit is tight by design. If it thrashes:

- drop `CONTEXT` (the KV cache competes with the experts for VRAM),
- stop a heavy service while using the model, or
- switch `MODEL` to `IQ3_XXS` (47 GB) — a new download, which is why the size
  is worth deciding once.

Switching family (`FAMILY=hy4-flash` with `MODEL=SQ-64`) is possible at any
time; that pack is 62 GB plus a 67.6 GB Engram shard streamed from the SSD.

## First start

```sh
cd /opt/stacks/strata
cp .env.example .env                      # fresh checkout: once, then edit
cp .env-qwen4.example .env-qwen4          # once; compose parses all services
cp .env-qwen4-worker.example .env-qwen4-worker
cp .env-nano.example .env-nano
docker compose up -d strata               # only the Qwen tenant
docker logs -f strata                     # first start: the download
docker exec -it strata strata monitor     # live monitor (q to leave)
```

Do not use a bare `docker compose up -d` here: it starts all tenants, and
they share `/data`. Litellm normally cold-starts whichever model is requested,
so after the first download none needs to stay up.

Expect a long first start: the first run downloads the pack — for IQ3_S that
is two shards, 54.8 GB + 28.8 GB = **83.6 GB** — plus the ~6 GB MTP drafter,
into `./data`, and then prepares the pack (~1.5 GB). Later starts re-read the
prepared pack from the SSD — still tens of seconds to minutes, which is why
`boot_timeout` is 600 in `MODEL_CONTAINERS`.

### Qwen4 tenant first start

The second tenant has its own settings file and its own service. Its first
start downloads the build (~37.1 GB: the 36.2 GB two-part model, weights
plus the IQ4_NL PLE table in part 2, and the 0.9 GB picture
reader; the MTP sidecar converts locally into `mtp-rt`);
`boot_timeout` is 1800 for that reason. Run
it only while `strata` is stopped, then stop it again and let litellm
cold-start it on demand:

```sh
cd /opt/stacks/strata
cp .env-qwen4.example .env-qwen4          # fresh checkout: once, then edit
docker compose stop strata                # they share /data
docker compose up -d strata-qwen4
docker logs -f strata-qwen4               # first start: the downloads
docker compose stop strata-qwen4
```

After changing `.env-qwen4`, recreate the tenant with
`docker compose up -d --force-recreate strata-qwen4` (again, only while
`strata` is stopped). The entrypoint rewrites the launch preset on every
start; `STRATA_SET` values persist in the launch preset's `extra` object
(`data/config/strata/launch-presets/qwen4.json`), so a key removed from
`.env-qwen4` must also be deleted there (root-owned; edit inside the running
container, then recreate).

Two gotchas when switching `MODEL` to a *different build* (a tier change
inside the same build family is a plain recreate):

1. **The saved launch state belongs to the old model.** The launcher
   refuses (exit 6) to write over another model's launch config —
   "The saved launch at /data/state/strata/launch/qwen4.json belongs to
   qwen4-35b-a3b-<old>, not qwen4-35b-a3b-<new>… Run again with --name" —
   and the entrypoint has no env knob for `--name`. Drop the derived
   state (the preset settings and the key survive elsewhere) and start
   again; finished download/prepare steps are not repeated:

   ```sh
   docker compose run --rm --entrypoint sh strata-qwen4 \
     -c 'rm -f /data/state/strata/launch/qwen4.json /data/state/strata/launch/qwen4.choices.json'
   docker compose up -d strata-qwen4
   ```
2. **A hand-started tenant is stopped by the idle manager at its next
   tick.** The 900 s idle clock counts *litellm-routed* requests; direct
   curls to :8091 do not touch it, and the stop gate only needs the
   backend gauges to answer `0` — which a freshly loaded, idle model
   does. During the download the probe cannot answer, so long installs
   survive; once serving, bench quickly or expect a clean stop
   (`[idle-manager] strata-qwen4 idle for 900s; … stopping`).

To use files downloaded elsewhere instead (no download, no re-pack):

```sh
# one model's files, directly in ./models/IQ3_S (not a folder of folders)
hf download ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF --include "IQ3_S/*" --local-dir /opt/stacks/strata/models
# then set MODEL_PATH=/models/IQ3_S in .env and:
docker compose up -d strata
```

The pack layout is one folder per size (`Q2_0/`, `IQ2_XS/`, `IQ3_XXS/`,
`IQ3_S/`), so `MODEL_PATH` names the size folder, not the repo root: shard 1
carries the weights (the experts go to RAM, the rest to VRAM) and shard 2 is
the 28.8 GB lookup table that Strata reads from the SSD at request time — which
is why this wants the NVMe, not a SATA disk.

Upstream publishes the packs on Hugging Face
(`ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF` for these,
`strata-engine/Hy4-Flash-Strata` for the native Hy4 packs).

## Verify on first boot

The first check decides whether idle management works at all; the rest are
cheap confirmations. All of them use the key:

```sh
KEY=$(docker exec strata strata launch --show-key --preset docker)
```

1. **Idle-stop wiring — the one that matters.** The idle manager probes the
   backend *before every stop* and refuses to stop unless the probe answers
   `idle` (`custom_callbacks.py`, `_idle_container`). So a metrics endpoint it
   cannot read means strata is never stopped and 55 GB stay resident — the
   failure is silent apart from one log line per tick. Rehearse the exact
   request it makes, with the model idle:

   ```sh
   curl -s -H "Authorization: Bearer $KEY" 'http://192.168.0.46:8090/metrics?format=prometheus' | grep -E 'vllm:num_requests_(running|waiting)'
   ```

   Both gauges must appear and read `0`. A `401`, a JSON body, or no lines at
   all kills the stop gate; the likely causes are the key (a later `env_file`
   in litellm shadowing `API_KEY`), the missing `?format=prometheus`, a renamed
   gauge upstream, or an unreachable address. Afterwards the watcher names its
   verdict — `docker logs litellm 2>&1 | grep 'strata backend probe'` must say
   `idle`, never `unknown; not stopping`.
   *Measured 2026-11-25:* both gauges `0` (with a `model_name` label — the
   parser handles labels), `401` without the key, JSON without the query
   string, and the watcher logged `registered strata token=…` /
   `released … reason=post_call_success` for a real request.
2. **Model id.** `curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:8090/v1/models | jq -r '.data[].id'`
   lists the family **plus the size**: measured `qwen3.8-flash-next-iq3_s` on
   this host, which is why `litellm/config/config.yaml` names that id upstream and
   `MODEL_CONTAINERS` carries it under `aliases` (the idle timer resolves the
   upstream name from the logs). Strata answers to any name unless started with
   `--strict-model`, so a mismatch would not 400 — it would only make responses
   and logs disagree.
3. **Readiness — measured 2026-11-25, no action needed.** A cold start is safe
   by construction, not by luck: Strata's `Service.__init__` blocks until the
   engine reports READY and only then calls `serve()` to bind the port
   (`terminal/serve/server.py`; `--lazy` is off by default). Measured: a
   cold start triggered through litellm answered in **35 s** (`http=200`), so
   `wait_health` waited instead of admitting the request early. After an engine
   *restart* the server is already up while the engine reloads: `/health` then
   answers `200` with `"loaded": false` and requests get `503 starting` — a
   surfaced error, not a hang.
4. **Stop grace — measured 2026-11-25, the 10 s default does not bite.**
   `docker inspect strata --format '{{.HostConfig.StopTimeout}}'` is `null`:
   Compose's `stop_grace_period: 2m` is not stored on the container, so the idle
   stop (gateway → Portainer → Docker `POST /stop` without `t`) gives the engine
   10 s. Measured with the same call: **stopped in 2 s with exit 0**, logged
   "Stop requested: shutting down", and released all 51 GiB. A clean unload fits
   inside the default, so nothing needs changing — re-check if a future release
   ever takes longer than 10 s to unload.

### The Qwen4 tenant

The same four checks apply to `strata-qwen4`; substitute the container,
preset and port:

```sh
KEY=$(docker exec strata-qwen4 strata launch --show-key --preset qwen4)
curl -s -H "Authorization: Bearer $KEY" 'http://192.168.0.46:8091/metrics?format=prometheus' | grep -E 'vllm:num_requests_(running|waiting)'
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:8091/v1/models | jq -r '.data[].id'
```

The route and the idle alias keep the pack-agnostic `qwen4-35b-a3b`
(`litellm/config/config.yaml`, `MODEL_CONTAINERS`); Strata answers to any name,
so requests work regardless of the build. The *served* id
(`GET /v1/models`, and the label on the metrics gauges) is
build-specific — `qwen4-35b-a3b-ud-q4_k_xl` on this build,
where the `.strata` tiers served plain `qwen4-35b-a3b`; the metrics
parser handles the label either way. With the files on
disk a cold start is seconds (the first start downloads ~37.1 GB, which
is why `boot_timeout` is 1800). The stop gate is the same
vLLM gauges; the watcher's backend-probe line must say `idle`, never
`unknown; not stopping`. The stop-grace numbers above are from `strata`;
`strata-qwen4` has the same 2m compose grace, but its unload was not
measured.

## Removing it again

Remove the Qwen tenant:

```sh
cd /opt/stacks/strata && docker compose stop strata && docker compose rm -f strata
# then drop the five pieces in litellm/: the qwen3.8-flash-next entry in
# config.yaml, the entry in MODEL_CONTAINERS, STRATA_API_BASE, the
# /opt/secrets/strata.env env_file line, and `strata` from the comfyui-proxy
# GPU_CONTAINERS list; restart litellm.
```

Remove the Qwen4 tenant:

```sh
cd /opt/stacks/strata && docker compose stop strata-qwen4 && docker compose rm -f strata-qwen4
# then drop: the qwen4-35b entry in litellm/config/config.yaml, its
# MODEL_CONTAINERS entry, STRATA_QWEN4_API_BASE, strata-qwen4 from
# GPU_CONTAINERS (comfyui-proxy), strata-qwen4 from
# scripts/server-health.sh ALLOW_STOPPED, `strata-qwen4` from the lifecycle
# policy's gpu_containers, and .env-qwen4; restart litellm. The build's
# files (GGUF parts, prepared trunk, expert profile, mtp-rt, picture
# reader) and the packs/ dirs live under data/Strata-data/ and can be
# deleted — as can the orphaned .strata-tier companions (PLE-Q8_0.gguf
# 21.76 GB, MTP.strata, Vision.strata).
```

The `/opt/secrets/lifecycle-policy.json` grant and the secret file itself
outlive this; remove the tenant names from `gpu_containers` (and recreate the
gateway) and delete the secret if the stack is gone for good.

## Pictures

`VISION=on` fetches Strata's picture reader (0.9 GB) and loads it as a CPU
tower: `strata-vision: own tower (qwen3vl_merger, 27 layers, width 1152) loaded
in 0.7 s, on the CPU, 6 threads`. It uses RAM, not VRAM.

Measured on a generated 720x400 test card through litellm: all four text lines
read exactly and both shapes named correctly, 5.5 s round trip of which ~2 s is
the CPU encode. The same request logged `prompt 384 tokens … read in 1355 ms
(283.5 tok/s)` — the image's tokens arrive as prompt tokens and prefill faster
than short text prompts because the batch is bigger — with decode unchanged at
48.4 tok/s.

`gpu` does not fit this card: with the model loaded there are under 900 MiB of
VRAM spare. Open WebUI needs the model flagged vision-capable in its own model
settings before it offers an upload button; the API path (`image_url` parts
through litellm) needs nothing extra.

The Qwen4 tenant runs `VISION=on`: measured on this card's serve path the
reader works (CPU tower), and the API path answers pictures — the 0.2.29
app-level picture support for the `.strata` tiers is NVIDIA-only, which
does not affect the Terminal/serve deployment.

## Context and caching

`CONTEXT=196608` on this card, measured 2026-11-25 up from 64k: no VRAM cost
(835-884 MiB free at every step, because only `--kv-resident 32768` sits in
VRAM and the rest streams) and no decode cost (48.0-49.0 tok/s). The raised
window costs pinned RAM instead, since the whole K/V is kept there: 0.84 GiB at
128k, 1.27 GiB at 192k. Prefill grows with the batch — 707 tok/s at 3k, 983 at
30k, 924 at 48k, 985 on a 135107-token prompt that took 137 s end to end
(measured past the old 128k ceiling, so the window is real).

`--expert-cache` stays on `auto` on purpose. Pinning it to 5400 slots clamped
to 5284 slots / 10.05 GiB and left 203 MiB of the card free, at which point the
engine printed `decode can be several times slower with the card this full`.
Auto keeps ~835 MiB back in three named pieces the launcher logs: 700 MiB
reserve, +380 for the draft head, +256 for what is allocated after the cache.
That is the working margin, not waste — and the reason `STRATA_SET` must not
pin `expert_cache`; its two entries only size the conversation cache.

The KV format is `KV=k8v4` (INT8 K, so exact attention scores, plus a rotated
Q4_0 V, 816 B/cell). Measured 2026-11-25 at 192k against `q4_0` (528 B/cell):
same speed (49.2 vs 48.0 tok/s decode, 925 vs 931 tok/s on a 12.1k prompt) and
same VRAM, for 0.52 GiB more pinned RAM (1.79 vs 1.27 GiB for the whole K/V).

Two different caches, easy to confuse in the log:

- **Prefix reuse is on** (`--prompt-cache-spread`). A second turn on the same
  conversation reuses the parked KV: measured `3123 tokens = 3069 reused + 54
  read in 791 ms` for a turn that cost 4.3 s cold. This is the normal case.
- **The conversation cache is on** since 2026-11-25, but it needs two settings,
  not one — a budget **and** a floor. It ships as
  `STRATA_SET="conversation_cache_mib=2048 conversation_cache_min_free_mib=512"`;
  4096/1024 was the first pair tried, and the measurements below are what walked
  it down. Lowering only the floor left the log saying `conversation
  cache off: not enough free RAM to park conversations`; the auto-sized budget
  never cleared the engine's own floor.
  Turning it on also brings the engine's overflow tier, `conversation cache: SSD
  tier in /data/Strata-data/conversation-spill/<id>, up to 32768 MiB` — no flag
  sizes or disables it, and it writes only when an eviction actually sticks.
  The budget decides the **largest** conversation it can park, not how many. A
  snapshot costs ~20-22 MiB per 1k tokens (12k → 356 MiB, 30k → 664 MiB, 48k →
  971 MiB), so the 512 MiB first try could never hold a 30k conversation and
  4096 can. Admission needs snapshot + floor under MemAvailable and evicts
  parked snapshots when that covers the shortfall: `evicted 3 parked
  conversations to admit this snapshot (664 MiB plus 1024 MiB floor)`, then
  `parked 30170 tokens in 968.9 ms`, repeat prompt **1.29 s against 32.0 s
  cold** (`restored 30102 tokens (checkpoint) in 56.3 ms`).
  Where the floor puts the ceiling: admission is snapshot + floor under
  MemAvailable, so the floor decides what can ever be parked. At 1024 a 48k
  conversation was refused (`need 971 MiB plus 1024 MiB floor, 965 MiB
  available ... short by 1029 MiB`); at **512** it parks — `parked 48170 tokens
  in 290.1 ms; parked=1 bytes=1018591768` (971 MiB), repeat in 1.45 s against
  84.6 s cold. Caveat: that snapshot did not survive the next request
  (`parked=0` right after), so the fast repeat came from the VRAM checkpoint ring
  (`restored 48102 tokens (checkpoint) in 77.3 ms`) — on a tight host, parked
  snapshots are the first thing given back. A temporary floor of 128 was backed
  out as too aggressive.
  A real 157–160k session needs **~2.5 GiB** per snapshot (`need 2485 MiB plus
  1024 MiB floor, 986 MiB available ... short by 2523 MiB`), so no budget size
  saves it — the snapshot already fits a 4096 budget and admission is what
  refuses it. At that size the prefix checkpoints carry the session: the same
  log shows turns reusing in 0.31–1.33 s between the occasional 163 s cold
  prefill. `conversation_cache_swap_block_mib` is not a way around this; it is
  only documented as `host K/V exchange block, 0..256 MiB (default 0: off)` and
  a 48k probe with 256 parked nothing, so it was reverted.
  The engine also sets its own `--conversation-cache-min-tokens 1024`, so tiny
  side requests are skipped (`skip parking (53 tokens, below the 1024 minimum)`).

## Notes

- The container runs as **root with `no-new-privileges:true`**. uid 1000
  (`user: "1000:1000"`, the image's own `ubuntu` user) was tried on 2026-11-25
  and reverted the same day: it served fine, but every start printed `cannot
  create /run/strata-phase: Permission denied`, a future `TUNE=quick` would fail
  writing the dflash2-tuned artifacts into the read-only image layer, and
  switching back is not free — the launcher refuses `state/strata/runtime`
  (`runtime directory must be owner-only (mode 0700)`, exit 2) because that
  directory is owned by 1000; `rm -rf data/state/strata/runtime` and let root
  recreate it. `data/` therefore still carries 1000 ownership on the host, which
  root writes fine, so no chown back is required.
- No memory limit on the container on purpose: Strata plans from the whole
  computer's RAM. A limit turns a tight fit into an OOM kill.
- `ulimits.memlock: -1` lets it pin the expert weights in RAM; without it the
  kernel swaps them out and throughput collapses.
- `stop_grace_period: 2m` gives a 55 GB model time to unload (Docker's 10 s
  default would kill it with exit 137).
- The image ships its own healthcheck (`GET /v1/models` with the key); do not
  add a second one.
- `./data` and `./models` are gitignored. The key is defined in
  `/opt/secrets/strata.env`; the engine also keeps its own copy at
  `data/state/api-key` (mode 0600) so a restart needs no injection. That copy is
  gitignored but it does ride along in the NAS backup, which excludes only
  `models/` and `data/Strata-data/`.
- Every setting is declarative: the entrypoint turns `.env` into `strata launch`
  flags and re-saves the launch preset (`data/config/strata/launch-presets/
  docker.json`) on every start, so a fresh
  `docker compose up -d --force-recreate` reproduces the state with nothing to
  change inside the container — that is how 192k and `k8v4` were applied. The
  one exception is an engine setting passed through `STRATA_SET`: it lands in
  the preset's `extra` object and stays there after the variable is emptied, so
  clear it in that file (root-owned; use `docker exec ... sed`).
- Qwen3.8-Flash-Next is also the coding CLIs' backend, both through litellm so
  idle management still applies: `qwen3.8-flash-next` in `vibe/config.toml`
  (provider `llamacpp`, 196608 window, images on) and
  `llama-cpp/qwen3.8-flash-next` in `opencode.json`. Verified 2026-11-25 by a
  real turn each way (`vibe -p ... --model qwen3.8-flash-next`, `opencode run
  -m llama-cpp/qwen3.8-flash-next`). Images work, at the CPU reader's ~5.5 s
  each. Qwen4-35B-A3B is `llama-cpp/qwen4-35b` in `opencode.json`
  (262144 window, text-only); it is not in Vibe.
- Qwen3.8-Flash-Next's reasoning levels work, and they are the four that
  engine accepts — `none/off`, `low`, `medium`, `high|max|xhigh` (both `high`
  and `xhigh` land on `xhigh`; anything else is a 400 naming the four).
  Measured on one arithmetic prompt: `none` = 0 reasoning tokens, `low` = 225,
  `xhigh` = 158. Vibe selects them with `/thinking` (default `medium`),
  OpenCode with the model's variants. Qwen4-35B-A3B takes `off|low|high|xhigh`
  levels; its OpenCode entry exposes the four, default `high`, and a request
  with `reasoning_effort: off` measured 0 reasoning tokens on a 34K prompt.
  Open WebUI carries a Thinking control for it (Off/Low/High/X-High,
  default High; model row in `webui/data/webui.db`, house pattern).
- **Firewall:** neither 8090 (`strata`) nor 8091 (`strata-qwen4`) is in the
  LAN allowlist of `firewall/firewall-setup.py` (`TCP_PORTS`), so only this
  host and containers reach them today — enough for litellm and Open WebUI via
  litellm. To open a Strata web UI / monitor to other devices, add that port to
  `TCP_PORTS` there and re-run the firewall deployment (a deliberate change to
  host policy, not part of this stack). Note what that publishes: this stack
  has no TLS, so the service key travels in cleartext on every request and on
  every metrics probe, and the keyed chat UI becomes reachable by every LAN
  device. Keep the key strong and treat the LAN as trusted, or front it with
  the tunnel.
