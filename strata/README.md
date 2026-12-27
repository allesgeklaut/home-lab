# Strata

[Strata](https://github.com/Niko1221/Strata) serves Mistral 5 Nano (NemoChonk
95B, the `Ultra` pack) as LiteLLM's `mistral-5-nano-ultra`: 262144 tokens of
context, q8_0 KV cache, one request at a time. LiteLLM starts `strata-nano` on
the first request and stops it after 15 idle minutes
([litellm](../litellm/README.md)).

## Set up

1. Copy `.env.example` to `.env` and `.env-nano.example` to `.env-nano`. Check
   the LAN address in `.env` (port 8093). Set `API_KEY` in
   `/opt/secrets/strata.env` (mode `0600`). Keep this HTTP endpoint on a
   trusted network. If you change the address or port, update LiteLLM's
   `STRATA_NANO_API_BASE` and `MODEL_CONTAINERS` health and metrics URLs in
   `../litellm/compose.yml` and the dashboard relay's `STRATA_METRICS_URL`.
2. Download the model, about 54 GB, into `data` (mounted at `/data`):

   ```sh
   hf download strata-engine/NemoChonk-Nano-95B-A7B-Preview-Strata \
     --revision d3b310494081437ae27c6617e733d733ce43a098 \
     --include '*-Ultra.strata' --include '*-DMTP5.strata' \
     --include '*-Vision.strata' --include 'tokenizer/*' \
     --local-dir data/Strata-data/models/nemochonk
   ```

3. Run `docker compose create strata-nano` in this directory. Leave it stopped.

## Enable on-demand switching

1. Pause incoming GPU work and let existing requests finish. If migrating
   from Radiance Nano, stop and remove **only** the old `radiance-nano`
   container (`docker stop radiance-nano`, then `docker rm radiance-nano`).
   Removing the service from the Compose file leaves the old container in place.
2. In `/opt/secrets/lifecycle-policy.json`, add `strata-nano` to
   `gpu_containers` and remove `radiance-nano` if present. Preserve the other
   entries. The gateway reads this file at startup. After editing it, run
   `docker compose up -d --force-recreate lifecycle-gateway` from
   `../portainer/lifecycle` with `LAN_IP` set as in [gateway setup](../portainer/lifecycle/README.md).
3. From `../litellm`, run
   `docker compose up -d --force-recreate litellm comfyui-proxy` so both
   clients use the new GPU container list.
4. Send a Nano request through LiteLLM and confirm `strata-nano` starts.
   Once the request finishes, request Qwen4 and check that Nano stops.
   Request Nano again and verify it stops after 15 idle minutes in the
   LiteLLM logs. Resume normal traffic.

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
