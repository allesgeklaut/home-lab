# Radiance

A third-party AMD inference engine (Apache-2.0), run from the author's prebuilt
image, pinned by digest (2.13.0). It serves two LiteLLM routes, one container
each, started and stopped by the idle manager:

| Container | Route | Model | Host port | Settings |
|---|---|---|---|---|
| `radiance-glimmer` | `muse-glimmer` | Muse Glimmer 1.5 30B `IQ4R-S` | 127.0.0.1:8095 | `glimmer.yaml` |
| `radiance-qwen4` | `qwen4-35b` | Qwen4-35B-A3B `IQ4R` | 127.0.0.1:8097 | `qwen4.yaml` |

LiteLLM reaches them over the `radiance_llm` network. The server has no key, so
no port is published to the LAN.

```sh
docker compose create        # both containers and the network
docker start radiance-qwen4  # by hand; normally LiteLLM does this
```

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
* `seccomp` is unconfined because Radiance needs io_uring.
* The original repository (codeberg.org/StillDeadcode/radiance) stopped being
  publicly readable on 2026-12-25. A copy of the 2.13.0 source is in `source/`
  (not in git, commit `fdf733d9307e`, from github.com/ErikBAndersen/radiance).

## Going back

In `litellm/config/config.yaml`, point the route at its old server:
`LLAMA_GLIMMER_API_BASE` (llama.cpp), or model `openai/qwen4-35b-a3b` with
`STRATA_QWEN4_API_BASE` and `api_key: os.environ/API_KEY`. Give the route's
entry in `MODEL_CONTAINERS` (`litellm/compose.yml`) the old container and
health URL again. Both old containers are kept.
