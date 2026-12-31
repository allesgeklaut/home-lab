# Strata

[Strata](https://github.com/Niko1221/Strata) serves Mistral 5 Nano (NemoChonk
95B, the `Ultra` pack): 262144 tokens of context, q8_0 KV cache, one request at
a time.

**No LiteLLM route since 2026-12-30.** `mistral-5-nano-ultra` now runs on
[Pyroclast](../pyroclast/README.md). The model packs were deleted the same day, so
download them again (step 2) before starting or restoring Strata.
The stack stays for the eval and as a way back; start it by hand (below). To restore the route, first `docker stop
pyroclast-nano` (the old GPU stop lists do not name it), then revert the commit
that moved the route in `../litellm` and recreate `litellm` and `comfyui-proxy`.

## Set up

1. Copy `.env.example` to `.env` and `.env-nano.example` to `.env-nano`. Check
   the LAN address in `.env` (port 8093). Set `API_KEY` in
   `/opt/secrets/strata.env` (mode `0600`). Keep this HTTP endpoint on a
   trusted network.
2. Download the model, about 54 GB, into `data` (mounted at `/data`):

   ```sh
   hf download strata-engine/NemoChonk-Nano-95B-A7B-Preview-Strata \
     --revision d3b310494081437ae27c6617e733d733ce43a098 \
     --include '*-Ultra.strata' --include '*-DMTP5.strata' \
     --include '*-Vision.strata' --include 'tokenizer/*' \
     --local-dir data/Strata-data/models/nemochonk
   ```

3. Run `docker compose create strata-nano` in this directory. Leave it stopped.

After a change to `.env-nano`, stop the container and recreate it with
`docker compose create --force-recreate strata-nano`.

## Engine version

The image is pinned to `0.2.47-rocm-gfx120x` (also `STRATA_IMAGE_TAG` in `.env`)
and keeps the engine it ships with unless `ALLOW_ENGINE_UPDATE=1` is set. Nano has
not been run on this image. The version is in the startup logs
(`docker logs strata-nano`).

## By hand

Stop every other GPU tenant first, and stop it afterwards: nothing stops it when
idle, only the next LiteLLM model or ComfyUI takes the card from it. The API is at
`http://127.0.0.1:8093/v1`. `/metrics` takes the same key; with
`?format=prometheus` it answers in vLLM's metric names.

See [`eval/`](eval/README.md) for the benchmark tasks and runner.
