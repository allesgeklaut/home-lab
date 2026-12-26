# Radiance

A third-party AMD inference engine (Apache-2.0), run from the author's prebuilt
image, pinned by digest (2.13.0). It serves three LiteLLM routes, one container
each, started and stopped by the idle manager:

| Container | Route | Model | Settings |
|---|---|---|---|
| `radiance-glimmer` | `muse-glimmer` | Muse Glimmer 1.5 30B `IQ4R-S` | `glimmer.yaml` |
| `radiance-qwen4` | `qwen4-35b` | Qwen4-35B-A3B `IQ5R` | `qwen4.yaml` |
| `radiance-nano` | `mistral-5-nano-ultra` | Mistral 5 Nano 95B `IQ3R-S` | `nano.yaml` |

LiteLLM reaches them over the `radiance_llm` network. The server has no key and
publishes no port. To talk to it by hand, go through LiteLLM.

## What it can reach

`radiance_llm` is internal and its gateway mode is `isolated`, so a Radiance
container reaches LiteLLM and the dashboard's metrics relay, and nothing else:
not the internet, the LAN or this machine. It needs none of them: the models are
downloaded on the host and mounted read-only.

Its system calls are filtered by `seccomp-radiance.json`: Docker's default plus
io_uring and the NUMA memory calls.

```sh
docker compose create        # the containers and the network
docker start radiance-qwen4  # by hand; normally LiteLLM does this
```

On a rebuild, in this order:

1. Download the models (below) and run `docker compose create` here. This makes
   `radiance_llm`, which `litellm/compose.yml` needs: LiteLLM does not start
   without it.
2. Add `radiance-glimmer`, `radiance-qwen4` and `radiance-nano` to `gpu_containers` in
   `/opt/secrets/lifecycle-policy.json` (see
   `portainer/lifecycle/policy.example.json`) and restart `lifecycle-gateway`.
   Without this LiteLLM cannot stop them, and local models answer 503.
3. Start LiteLLM.

## Models

In `models/` (not in git), downloaded with `hf download <repo> <file> --local-dir models/<folder>`:

| Folder | Repository | Publisher |
|---|---|---|
| `muse-glimmer-15` | `dannybastos/Muse-Glimmer-1.5-30B-IQ4R-S-V4-DFlash2-Radiance` | community conversion, no calibration |
| `qwen4-35b-iq5r` | `StillDeadcode/qwen4-35b-a3b-iqr-v4` | Radiance's author |
| `nemochonk-iq3r-s` | `danielcherubini/NemoChonk-Nano-95B-A7B-Preview-Radiance` | community conversion |

## Measured on the RX 9060 XT (2026-12-25)

| | Radiance | Before |
|---|---|---|
| Glimmer, reasoning / code (tok/s) | 54-57 / 166 | 37-38 / 108 (llama.cpp) |
| Qwen4, reasoning / code (tok/s) | 102-105 / 272 | 75-78 / 118 (Strata) |
| Qwen4, 4 requests at once (tok/s in total) | 258-277 | about 121 (Strata) |

Glimmer passed the eval's `journal` (46/46) and `query` (71/71) on Radiance.
The answer quality of Qwen4 and Nano on Radiance has not been measured.

Measured on 2026-12-26: Qwen4 moved from `IQ4R` to `IQ5R` (reasoning 90-92 tok/s
against 95, four at once 186 against 177). Nano with four requests writes 77
tok/s in total and 55 alone; Strata did 65, one request at a time. Draft length
2 was the best middle: without drafting, four at once reach 102 but one alone 46.

## Things to know

* Glimmer runs 2 requests at once; they share one pool of about 259K tokens.
  4 also loads, but cuts the pool to about 236K.
* All three models reject some `reasoning_effort` names with an error;
  `reasoning-effort-map` in the settings translates them.
* Qwen4 and Nano keep the experts that do not fit on the card in pinned RAM.
  Nano needs about 48 GiB of memory available to load, so it can fail to start
  while something else uses a lot of RAM.
* Resizable BAR is off on this machine; Radiance warns about it at start.
* The original repository (codeberg.org/StillDeadcode/radiance) stopped being
  publicly readable on 2026-12-25. A copy of the 2.13.0 source is in `source/`
  (not in git, commit `fdf733d9307e`, from github.com/ErikBAndersen/radiance).

## Going back

Only `muse-glimmer` has an old server left (`llama-glimmer`). Stop
`radiance-glimmer` first (`docker stop radiance-glimmer`): once its entry is
gone, LiteLLM no longer stops it. Then restore the route and its **whole** old
entry in `MODEL_CONTAINERS` (`litellm/compose.yml`), and recreate LiteLLM.

`qwen4-35b` has no old server any more: Strata's Qwen4 was removed on
2026-12-26. `mistral-5-nano-ultra` can go back to Strata: see
`../strata/README.md`.

`muse-glimmer` on llama.cpp: set `api_base: os.environ/LLAMA_GLIMMER_API_BASE`
in `litellm/config/config.yaml`, and the entry to

```json
"muse-glimmer":{"container":"llama-glimmer","health":"http://${LAN_IP}:8086/health","boot_timeout":180,"switch_group":"llm"}
```

That server has 128K context, so also set `muse-glimmer` back to 131072 in
`opencode.json`, and in `security-watch-agent/runner/opencode.json` lower its
`context` to 131072 and `input` to what leaves room for the output limit.

Then take `llama-glimmer` out of `EXTRA_GPU_CONTAINERS`, which stops its members
without asking whether they are busy.
