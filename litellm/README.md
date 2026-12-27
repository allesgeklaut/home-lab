# LiteLLM Proxy (+ GPU lifecycle managers)

LiteLLM fronts the local and remote LLMs, and this stack also owns the
lifecycle of every GPU-holding container on the host.

## Services

| service | role |
|---|---|
| **litellm** | OpenAI-compatible proxy on `:4000`. The route set lives in `config/config.yaml`; `GET /v1/models` lists it live. |
| **chatgpt-images** | Images API shim bridging Open WebUI and opencode (loopback `:8180`) to a `chatgpt/` Responses route when one is configured. No LAN port, no OAuth-token access. |
| **comfyui-proxy** | ComfyUI-protocol lifecycle proxy on `:8189`. Open WebUI's ComfyUI image engine points here instead of at ComfyUI. |

Secrets: master key in `/opt/secrets/litellm.key`; provider credentials in
`/opt/secrets/litellm.env`; Mistral's `MISTRAL_API_KEY` (parked, see below) in
`/opt/secrets/mistral.env`; Strata's `API_KEY` for Nano requests and metrics
in `/opt/secrets/strata.env`; separate restricted lifecycle credentials in
`/opt/secrets/lifecycle-litellm.env` and `/opt/secrets/lifecycle-comfyui-proxy.env`.
The Portainer administrator credential belongs only to the lifecycle gateway.
Keep secret files outside the repository with restricted permissions (`0600`).
After changing an env file, recreate the LiteLLM container to load it;
a plain restart does not reload Compose `env_file` values.
When rotating Strata's key, also recreate `strata-nano` (leave it stopped)
and the dashboard's `radiance-metrics` relay if installed.
When adding or removing a Go route, keep `OPENCODE_GO_MODELS` in compose.yml in
sync so the session-header callback keeps tagging the Go routes.

## Parked providers

OpenCode Go and the Mistral API are switched off since 2026-12 because their
subscriptions ended. Keys, callbacks and model settings are kept.

To bring back **OpenCode Go**:

1. `config/config.yaml`: uncomment the `PARKED: OpenCode Go` block. If the key
   changed, update `OPENCODE_GO_API_KEY` in `/opt/secrets/litellm.env`.
   Then `docker compose up -d --force-recreate --no-deps litellm`.
2. `../opencode.json`: delete the `opencode-go` line under `policies`, and
   `/connect` again if the key changed.
3. `../dashboard/.env`: `OPENCODE_GO_ENABLED=true`, then in `../dashboard`
   `docker compose up -d --force-recreate --no-deps homelab-ctrl`.
4. `../webui/opencode/config/opencode.json`: allow `opencode-go` under
   `policies` and in the plugin's `models`; `docker restart open-terminal`.
5. Optional, these ran on Go before: the Open WebUI system models
   (`system_model.default` and `.external`, was `hy4-flash`) and
   `../.opencode/agent/vision.md` (was `opencode-go/deepseek-v4.1-flash#low`).

To bring back **Mistral**: uncomment the `PARKED: Mistral API` block, recreate
LiteLLM, and delete the `mistral` line under `policies` in `../opencode.json`.
Speech now runs locally; `../webui/README.md` has the old Voxtral values.

## Response speed in Open WebUI

For new streamed chat replies, hover the **Info** button beneath the response
(the `chat.usage` control must be visible). `InferenceMetrics` adds:

- **Speed [tok/s]**: provider-reported completion tokens
  divided by full proxy request duration, including time before the first output.
- **First output [s]**: time until the first text, reasoning,
  refusal or tool-call delta; empty/role-only/tool-placeholder chunks are ignored.
- **Total time [s]**: time from the pre-call hook to that usage chunk.

These are **end-to-end proxy estimates, not GPU decode speed**. They include
network waits, routing, prefill and local cold starts. Reasoning is included to
the extent the provider includes it in `completion_tokens`; no tokens are guessed.
Metrics accompany existing usage chunks only, so missing usage, cancelled/failed
replies, and non-chat/native Responses/audio APIs may have no speed figures.
Tool follow-ups are separate requests: token totals can accumulate in WebUI, but
these timing/speed fields describe the latest model call, not the whole agent run.
Existing chats are not backfilled. No WebUI patch or rebuild is required.
Earlier replies retain the longer `proxy_*` field names they were saved with.

## GPU lifecycle

The RX 9060 XT has 16 GB, so only one container may hold the GPU at a time.
Two managers cover two different traffic paths, because neither sees the
other's requests:

- **`LlamaCppIdleManager`** (`config/custom_callbacks.py`) — LLM traffic flows
  *through* litellm, so `async_pre_call_hook` cold-starts the requested
  llama.cpp container and a background watcher stops it after `IDLE_TIMEOUT`
  (900 s) without requests. Configured via `MODEL_CONTAINERS`. Despite the
  name it manages every LLM tenant of the card: llama.cpp, Radiance and Strata.
- **`comfyui-proxy`** (`comfyui_proxy/app.py`) — image traffic never touches
  litellm (Open WebUI speaks ComfyUI's own protocol), so a proxy in front of
  ComfyUI does the same job.

There is one local llama.cpp route, from `llama-cpp/compose.yml`:

- `bolt` (`llama-bolt`, port 8085): Nemotron 3.5 Bolt E4B, Unsloth
  UD-Q4_K_XL with its DFlash drafter and Q8_0 vision projector, 64K
  (65536-token) context, q8_0 KV. Small and fast (loads in about 4 s, writes
  about 95 tok/s); the web scout uses it. The route allows
  `chat_template_kwargs`, whose boolean `enable_thinking` toggles thinking.

`muse-glimmer` and `qwen4-35b` run on Radiance (`../radiance/README.md`).
`mistral-5-nano-ultra` runs on Strata (`strata-nano`, port 8093, see
`../strata/README.md`). All three share a switch group, so none is stopped for
another while busy.

Nano's `MODEL_CONTAINERS` entry differs from the others: a `?format=prometheus`
metrics URL (the bare `/metrics` answers JSON), a `metrics_key_env` bearer token
(`/metrics` is not anonymous) and a `boot_timeout` of 1800. The watcher never
stops a backend it cannot probe, so a repeating `[idle-manager] strata-nano
backend probe unknown; not stopping` in the proxy log means the model will stay
on the card.

The bolt slot's runtime tuning (context, batch/ubatch, KV and cache-ram) lives
in the `BOLT_*` block of `llama-cpp/.env` (gitignored, mirrored by
`.env.example`). Client context limits (OpenCode's and vibe's `bolt` entries,
and any other client) must not exceed the server's `BOLT_CTX_SIZE`.

Idle safety: managed containers are adopted at worker startup. Stream logging
is heartbeat-only; the in-flight token is released by the streaming iterator's
`finally` block (or terminal success/failure hooks). The watcher trusts the
backend's "requests in flight" gauges — llama.cpp's `requests_processing` and
`requests_deferred`, or vLLM's `num_requests_running` and `num_requests_waiting`
— clears stale tokens only after three consecutive authoritative
idle checks, and treats missing/malformed metrics as unknown (fail-safe: keep
running). `IDLE_TIMEOUT` remains 900 s. This describes the current guard, not a
definitive account of historical triggers.

Idle verification covers normal, streaming, cancelled, and failed requests,
shared watcher identity across both loader paths, and backend busy/unknown
guards. A live test with the production timeout confirmed automatic shutdown
after the idle window and release of GPU resources.

Each manager stops the other's tenants before starting its own:

- litellm stops `EXTRA_GPU_CONTAINERS` (`comfyui`) and every other container in `MODEL_CONTAINERS` before a local
  model's cold start.
- the proxy stops `GPU_CONTAINERS` (every local model container, see
  `compose.yml`) before starting `comfyui`.

Both call Portainer through the shared `config/gpu_containers.py` helpers. There is no
shared lock — with a single user the window for two simultaneous switches is
negligible.

`ollama` is deliberately **not** managed: it serves cloud models only and never
holds the GPU.

## comfyui-proxy

Sits between Open WebUI and ComfyUI so `comfyui` can be stopped when idle and
started on demand. `comfyui/compose.yml` therefore sets `restart: "no"` — the
proxy owns it.

| request | behaviour |
|---|---|
| `POST /prompt` | wake ComfyUI (stopping the llama tenants first), **strip unused multi-reference `LoadImage` slots and their alpha joins** (`prompt_clean.py`), then reverse-proxy |
| `POST /interrupt`, `/queue`, `/api/upload/image` | wake ComfyUI (stopping the llama tenants first), then reverse-proxy |
| `GET /ws` | wake ComfyUI, connect the upstream websocket, **then** upgrade the client |
| `GET /object_info` | served from cache — never wakes the GPU |
| `GET /system_stats` | proxied when running, else `{"proxy":"up","comfyui":"down"}` |
| `GET /health` | this proxy's own health |
| `GET /view` | proxied while running; when stopped, serves `type=output` files from the mounted output directory (realpath-checked) so media links keep working. |
| other `GET`s | proxied when ComfyUI is running, else `503` — except `/history`, which answers `200 {}` while cold so client liveness probes (e.g. comfy-cli's) do not wake the GPU |

`POST /prompt` is sanitized: `LoadImage` nodes still on the sentinel
`multi_ref_unused.png` (unfilled multi-reference slots) and their dependent
`JoinImageWithAlpha` helpers are dropped before forwarding. Used references
retain their alpha joins; dangling links are removed from consumer inputs.
The why lives in `prompt_clean.py`. Tests:
`cd comfyui_proxy && python3 -m unittest test_prompt_clean.py`.

Two non-obvious details:

- **`/object_info` is answered from cache** so that Open WebUI's model dropdown
  and its "Verify URL" button do not start the GPU. Only the model node's
  `*_name` list is read by Open WebUI, so the static seed in `app.py` is enough
  for the very first call; the cache is then refreshed on every successful
  proxy. The trade-off: Verify URL reports success even when ComfyUI is
  stopped.
- **The websocket `101` is delayed** until ComfyUI is up and the upstream ws is
  connected. Open WebUI's client has no ws handshake timeout
  (`ClientTimeout(total=None)`), and this ordering guarantees it cannot send
  `POST /prompt` before the proxy can receive completion events — otherwise the
  generation would hang waiting for `executing`.

Tunables (compose-interpolated, overridable in `.env`):
`COMFYUI_IDLE_TIMEOUT` (900), `COMFYUI_BOOT_TIMEOUT` (90).

### Open WebUI wiring

`image_generation.comfyui.base_url` and `images.edit.comfyui.base_url` point at
`http://<LAN_IP>:8189` (the proxy), not at ComfyUI's `:8188`. See
`../webui/README.md`.

The ComfyUI MCP server (`../comfyui-mcp/`) also points at the proxy and adds
LTX-2.5 video, first-frame I2V, and GIF. Open WebUI registers it directly at
`http://comfyui-mcp:8000/mcp` (type `mcp`); opencode uses the tailnet-only
endpoint `https://<tailnet-host>:8444/mcp`.

Both active image engines use local ComfyUI with the plain Qwen-Image-2.1-Turbo
workflows (2048² generation, 1024 edit budget). The ChatGPT Images API shim
described above is an alternative, not the active backend.

## Restricted container lifecycle migration

Deploy the gateway before these consumers; see the
[lifecycle runbook](../portainer/lifecycle/README.md) for provisioning and rollout.
