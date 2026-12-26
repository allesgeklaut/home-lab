# Radiance

A third-party AMD inference engine (Apache-2.0), run from the author's prebuilt
image, pinned by digest (2.13.0). It serves two LiteLLM routes, one container
each, started and stopped by the idle manager:

| Container | Route | Model | Settings |
|---|---|---|---|
| `radiance-glimmer` | `muse-glimmer` | Muse Glimmer 1.5 30B `IQ4R-S` | `glimmer.yaml` |
| `radiance-qwen4` | `qwen4-35b` | Qwen4-35B-A3B `IQ4R` | `qwen4.yaml` |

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
docker compose create        # both containers and the network
docker start radiance-qwen4  # by hand; normally LiteLLM does this
```

On a rebuild, in this order:

1. Download the models (below) and run `docker compose create` here. This makes
   `radiance_llm`, which `litellm/compose.yml` needs: LiteLLM does not start
   without it.
2. Add `radiance-glimmer` and `radiance-qwen4` to `gpu_containers` in
   `/opt/secrets/lifecycle-policy.json` (see
   `portainer/lifecycle/policy.example.json`) and restart `lifecycle-gateway`.
   Without this LiteLLM cannot stop them, and local models answer 503.
3. Start LiteLLM.

## Models

In `models/` (not in git), downloaded with `hf download <repo> <file> --local-dir models/<folder>`:

| Folder | Repository | Publisher |
|---|---|---|
| `muse-glimmer-15` | `dannybastos/Muse-Glimmer-1.5-30B-IQ4R-S-V4-DFlash2-Radiance` | community conversion, no calibration |
| `qwen4-35b-iq4r` | `StillDeadcode/qwen4-35b-a3b-iqr-v4` | Radiance's author |

## Measured on the RX 9060 XT (2026-12-25)

| | Radiance | Before |
|---|---|---|
| Glimmer, reasoning / code (tok/s) | 54-57 / 166 | 37-38 / 108 (llama.cpp) |
| Qwen4, reasoning / code (tok/s) | 102-105 / 272 | 75-78 / 118 (Strata) |
| Qwen4, 4 requests at once (tok/s in total) | 258-277 | about 121 (Strata) |

Glimmer passed the eval's `journal` (46/46) and `query` (71/71) on Radiance.
Qwen4's answer quality on Radiance has not been measured.

## Things to know

* Glimmer runs 2 requests at once; they share one pool of about 259K tokens.
  4 also loads, but cuts the pool to about 236K.
* Both models reject some `reasoning_effort` names with an error;
  `reasoning-effort-map` in the settings translates them.
* Qwen4 keeps the experts that do not fit on the card in pinned RAM (about 26 GB).
* Resizable BAR is off on this machine; Radiance warns about it at start.
* The original repository (codeberg.org/StillDeadcode/radiance) stopped being
  publicly readable on 2026-12-25. A copy of the 2.13.0 source is in `source/`
  (not in git, commit `fdf733d9307e`, from github.com/ErikBAndersen/radiance).

## Going back

Both old containers are kept. Restore the route and its **whole** old entry in
`MODEL_CONTAINERS` (`litellm/compose.yml`), then recreate LiteLLM.

`muse-glimmer` on llama.cpp: set `api_base: os.environ/LLAMA_GLIMMER_API_BASE`
in `litellm/config/config.yaml`, and the entry to

```json
"muse-glimmer":{"container":"llama-glimmer","health":"http://${LAN_IP}:8086/health","boot_timeout":180}
```

That server has 128K context, so also set `muse-glimmer` back to 131072 in
`opencode.json`, and in `security-watch-agent/runner/opencode.json` lower its
`context` to 131072 and `input` to what leaves room for the output limit.

`qwen4-35b` on Strata: set model `openai/qwen4-35b-a3b`,
`api_base: os.environ/STRATA_QWEN4_API_BASE` and `api_key: os.environ/API_KEY`,
and the entry to

```json
"qwen4-35b":{"container":"strata-qwen4","health":"http://${LAN_IP}:8091/health","metrics":"http://${LAN_IP}:8091/metrics?format=prometheus","metrics_key_env":"API_KEY","boot_timeout":1800,"aliases":["qwen4-35b-a3b"],"switch_group":"llm"}
```

Then take that container out of `EXTRA_GPU_CONTAINERS`, which stops its members
without asking whether they are busy.
