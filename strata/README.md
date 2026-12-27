# Strata

[Strata](https://github.com/Niko1221/Strata) serves Mistral 5 Nano (NemoChonk
95B, the `Ultra` pack) as LiteLLM's `mistral-5-nano-ultra`: 262144 tokens of
context, q8_0 KV cache, one request at a time. LiteLLM starts `strata-nano` on
the first request and stops it after 15 idle minutes
([litellm](../litellm/README.md)).

## Set up

1. Copy `.env.example` to `.env` and `.env-nano.example` to `.env-nano`. Check
   the LAN address in `.env` (port 8093). The API key is `API_KEY` in
   `/opt/secrets/strata.env`.
2. Download the model, about 54 GB, into `data` (mounted at `/data`):

   ```sh
   hf download strata-engine/NemoChonk-Nano-95B-A7B-Preview-Strata \
     --revision d3b310494081437ae27c6617e733d733ce43a098 \
     --include '*-Ultra.strata' --include '*-DMTP5.strata' \
     --include '*-Vision.strata' --include 'tokenizer/*' \
     --local-dir data/Strata-data/models/nemochonk
   ```

3. `docker compose create strata-nano`.
4. Check that `strata-nano` is in `gpu_containers` in
   `/opt/secrets/lifecycle-policy.json`; without it LiteLLM cannot stop it.

After a change to `.env-nano`, stop the container and recreate it with
`docker compose create --force-recreate strata-nano`.

## Engine version

The image is pinned to `0.2.44-rocm-gfx120x`, but Strata can update its engine
by itself. The version is in the startup logs (`docker logs strata-nano`).

## By hand

Stop every other GPU tenant first, and do not leave it running: the idle manager
stops it only for the next LiteLLM model. The API is at
`http://127.0.0.1:8093/v1`. `/metrics` takes the same key; with
`?format=prometheus` it answers in vLLM's metric names.

See [`eval/`](eval/README.md) for the benchmark tasks and runner.
