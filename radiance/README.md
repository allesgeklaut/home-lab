# Radiance

A third-party AMD inference engine (Apache-2.0), run from the author's prebuilt
image, pinned by digest (2.14.0). Glimmer's image adds a plugin, see
[The KTQ plugin](#the-ktq-plugin). It serves two LiteLLM routes, one container
each, started and stopped by the idle manager:

| Container | Route | Model | Settings |
|---|---|---|---|
| `radiance-glimmer` | `muse-glimmer` | Muse Glimmer 1.5 30B KTQ `m335` | `glimmer.yaml` |
| `radiance-qwen4` | `qwen4-35b` | Qwen4-35B-A3B `IQ5R` | `qwen4.yaml` |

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
docker compose build         # Glimmer's image, needs about 40 GB while it builds
docker compose create        # the containers and the network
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
| `muse-glimmer-15-ktq` | `ktquant/muse-glimmer-1.5-30b-ktq`, file `muse-glimmer-1.5-30b-ktq-v1-m335-dflash2.rad` | the KTQ plugin's author, calibrated |
| `qwen4-35b-iq5r` | `StillDeadcode/qwen4-35b-a3b-iqr-v4` | Radiance's author |

## The KTQ plugin

Glimmer's file is in ktquant's KTQ format, which Radiance reads only with a
plugin: [radiance-ktq](https://git.stilldeadco.de/ktquant/radiance-ktq)
(Apache-2.0). It adds to the official Radiance and is not a fork. Its ready-made
downloads are for other cards (gfx1201), so `ktq/Dockerfile` compiles it for this
one (gfx1200) and puts it on top of Radiance 2.14.0. The source is fetched at a
fixed commit during the build; there is no clone to keep.

A plugin build fits exactly one Radiance version. To update, change the pins in
`ktq/Dockerfile` (Radiance, the plugin's commit, and the ROCm image if Radiance
moved to another ROCm) and the tag in `compose.yml`, then:

```sh
docker compose build radiance-glimmer
docker compose up -d radiance-glimmer
```

Measured on 2026-12-29 (short tests, uncached prompts, tok/s):

| | KTQ `m335` | `IQ4R-S` before |
|---|---|---|
| Reading a 14.7K-token prompt | about 1440 | 1510-1690 |
| Reasoning | 87-109 | 54-73 |
| Code | 98-104 | 54-166, different tests |

## Measured on the RX 9060 XT (2026-12-25)

Glimmer here is the older `IQ4R-S` file.

| | Radiance | Before |
|---|---|---|
| Glimmer, reasoning / code (tok/s) | 54-57 / 166 | 37-38 / 108 (llama.cpp) |
| Qwen4, reasoning / code (tok/s) | 102-105 / 272 | 75-78 / 118 (Strata) |
| Qwen4, 4 requests at once (tok/s in total) | 258-277 | about 121 (Strata) |

Glimmer passed the eval's `journal` (46/46) and `query` (71/71) on Radiance.
Qwen4's answer quality on Radiance has not been measured.

Measured on 2026-12-26: Qwen4 moved from `IQ4R` to `IQ5R` (reasoning 90-92 tok/s
against 95, four at once 186 against 177).

Measured on 2026-12-29: Qwen4 moved from Radiance 2.13.0 to 2.14.0. Reading a
14.6K-token prompt went from about 2700 to 5200 tok/s; reasoning was 134-157
against 118-140, code 107-171 against 153-154. The first answers after a start
are slower, until the busiest experts are on the card.

Mistral 5 Nano ran here as `IQ3R-S` until 2026-12-27. It moved back to
[Strata](../strata/README.md)'s Ultra pack after the eval's `tariff` task (110
hidden tests, 45 minutes, no helpers, one run each): 17 passed here, 110 on
Ultra.

## Things to know

* Glimmer runs 2 requests at once; they share one pool of about 212K tokens,
  so `max-model-len` and OpenCode's limit sit just below that.
* Both models reject some `reasoning_effort` names with an error;
  `reasoning-effort-map` in the settings translates them.
* Qwen4 keeps the experts that do not fit on the card in pinned RAM (about 26 GB).
* The original repository (codeberg.org/StillDeadcode/radiance) stopped being
  publicly readable on 2026-12-25. A copy of the 2.13.0 source is in `source/`
  (not in git, commit `fdf733d9307e`, from github.com/ErikBAndersen/radiance).

## Going back

Glimmer's earlier file (`dannybastos/Muse-Glimmer-1.5-30B-IQ4R-S-V4-DFlash2-Radiance`,
uncalibrated, on stock Radiance) was deleted on 2026-12-29. To return to it,
download it again and restore `compose.yml`, `glimmer.yaml` and both
`opencode.json` limits from before the KTQ commit.

Glimmer also ran on Strata for a day (2026-12-28) and was slower. That setup is on
the branch `feature/glimmer-on-strata`; Strata downloads the model again.

The older servers for these routes (llama.cpp Glimmer and Strata) were removed
on 2026-12-26, with their model files. Git history has their services and
settings; going back means restoring them and downloading the models again.
