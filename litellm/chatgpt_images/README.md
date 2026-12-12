# ChatGPT subscription Images API shim

**Unofficial, personal-use integration. No OpenAI approval is implied.** It uses
only the ChatGPT/Codex subscription behind the existing LiteLLM route. Access,
features, and quotas may change; it does not bypass authentication, access
controls, rate limits, or safety refusals.

## Flow and credentials

```text
Open WebUI (OpenAI image + edit engines)
  -> http://chatgpt-images:8180/v1/images/generations   (JSON, text-to-image)
  -> http://chatgpt-images:8180/v1/images/edits         (multipart, image edit)
  -> http://litellm:4000/v1/responses, model chatgpt-gpt-6.2-sol
  -> LiteLLM's native chatgpt/ provider
```

The same shim also serves opencode on the host through the loopback binding
(`127.0.0.1:8180`, `compose.yml`): OpenCode's `generate_image` targets the
custom provider `chatgpt-images/chatgpt-image` with the same gateway key.

The image tool is pinned to **`gpt-image-2.5-sunburst`** (the quality-focused
GPT Image model) at reasoning effort low; the default `quality` is **high**
(`low`/`medium` also accepted). The coordinator model does not change the
underlying image model.

The adapter runs on the LiteLLM and existing `webui_default` Docker networks,
with **no published host port**. It requires the existing LiteLLM gateway Bearer
key on `/v1/*`; only a minimal `/health` response is unauthenticated. Never
publish it through a public reverse proxy or share the gateway key.

It mounts `/opt/secrets/litellm.key` read-only, **not** the OAuth token directory.
LiteLLM exclusively owns its existing login and refresh lifecycle. There are no
copies of OpenCode tokens, alternate upstreams, paid API credentials, redirects,
or automatic retries. The container is read-only, has all capabilities dropped,
and runs as UID/GID 1000 to match the gateway key's `0600` owner. Adjust that UID
if your host key has a different owner; do not loosen the secret's permissions.

No third-party plugin source was copied. This shim uses aiohttp and Pillow;
normal dependency licenses still apply.

## Start and configure

No `chatgpt/` route is currently configured in LiteLLM, so the shim has no
upstream. Re-enabling it, in order:

1. Authenticate the ChatGPT (Codex) provider: run `../login-chatgpt.sh` from a
   host terminal and complete the device-code login. Tokens persist in
   `/opt/secrets/chatgpt/auth.json` (`0600`/`0700`); never share them, and do
   not keep independent copies of the refresh token.
2. Add the route the shim calls to `../config.yaml` — the alias must match the
   shim's hardcoded upstream exactly:

   ```yaml
   - model_name: chatgpt-gpt-6.2-sol
     litellm_params:
       model: chatgpt/gpt-6.2-sol
     model_info:
       mode: responses
   ```

   Other `chatgpt/<model>` routes may be added the same way; this one is
   required for image generation.
3. Recreate only LiteLLM:
   `docker compose -f /opt/stacks/litellm/compose.yml up -d --no-deps litellm`.
   Do not enable routes before login: missing credentials can block
   deployment initialization.

Then, on this host:

```sh
docker compose -f /opt/stacks/litellm/compose.yml up -d --build --no-deps chatgpt-images
python3 /opt/stacks/litellm/chatgpt_images/configure_webui.py
```

The configuration helper updates only the Open WebUI image settings in the
current per-key SQLite config (3 keys): Open WebUI v0.13+ serves images
through the connections framework — `/images/generations` and `/images/edit`
resolve `image_generation.default_model` / `images.edit.default_model`
(`{connection_id}:{model_id}`) against the `images.connections` list, and the
legacy single-engine keys (`image_generation.engine` etc.) are inert once
connections exist. The helper adds (or refreshes) an openai-type
`ChatGPT Images` connection at `http://chatgpt-images:8180/v1` with the
LiteLLM gateway key and model_ids `["chatgpt-image"]` (quality high, PNG),
points both default-model keys at it, and disables comfyui-type connections
so ComfyUI stays reachable only through its MCP — the ComfyUI connection is
kept in place for rollback.
**That DB and any backups are secrets; never commit them.** If the gateway key
rotates, rerun the helper and restart the adapter to reload it.

Chat settings are preserved. The running WebUI reads these settings per
request, so no restart is needed — reload the browser to refresh its
settings. The helper prints a private rollback file path (`0700` directory,
`0600` file), never its credential contents. This is the active
configuration since 2026-12-12.

To restore the previous image configuration:

```sh
python3 /opt/stacks/litellm/chatgpt_images/configure_webui.py --restore /path/printed/by/helper/previous.json
```

Keep the printed backup until the switch is accepted; `/tmp/opencode` may be
cleaned on reboot. Do not roll back the whole DB or discard newer chat data.
If the helper is re-run after a switch, the new backup contains the currently
stored gateway key — treat every rollback file as a secret and delete it once
it is no longer needed.

## Supported surface and limits

- `GET /v1/models`: advertises only `chatgpt-image`.
- `POST /v1/images/generations`: JSON; one image (`n=1`); PNG; `b64_json` only.
- `POST /v1/images/edits`: `multipart/form-data`; exactly one input image file
  (`image`/`image[]`), PNG, JPEG or WebP; one edit per request; PNG `b64_json` out.
- Quality: `low`, `medium`, `high` (default). No model switching or paid fallback.
- `size`: `auto` or dimensions from 256 to 4096, conveyed as a **prompt hint**.
  Exact dimensions are not guaranteed; native tests returned 1774x887 for a
  1536x1024 request and 1254x1254 for square requests. WebUI defaults to a
  1024x1024 hint.
- `background`: `auto`, `transparent`, or `opaque`, prompt-driven on both
  endpoints. Native alpha-zero output has been verified, including on an edit
  that preserved the input's transparency, but is not guaranteed for every
  prompt. No automatic background removal, resize, or palette conversion.
- Edits are prompt-driven (`action: edit`); no masks, no multiple inputs, no
  variations, no image URLs, no client streaming.
- 16 KiB JSON body / 8 KiB UTF-8 prompt; 17 MiB edit form cap; compressed
  request bodies rejected; prompt-less or duplicate form fields rejected.
- The container needs a writable `/tmp` (compose mounts a small tmpfs):
  aiohttp spools multipart file parts above ~1 MiB to disk, and the adapter's
  read-only root filesystem would otherwise fail real photos with
  `FileNotFoundError`.
- One generation or edit in flight (shared slot); excess requests get 429
  without being queued.
- 180-second total timeout, 90-second upstream idle timeout.
- Bounded SSE: 24 MiB/event, 48 MiB/stream. Requires a completed response and
  exactly one valid image result; never treats a truncated/refused stream as
  success. Input images are Pillow-verified (format, single frame, 16 MiB and
  16-megapixel caps); output is PNG-only, signature-checked and decoded.
- Disconnects cancel the adapter handler and close its upstream stream. This
  cannot guarantee OpenAI stops work already submitted or refunds quota usage.
- No prompts, tokens, image payloads, or raw provider exceptions in adapter logs.

## Tests

Offline tests use a fake local Responses server; no secrets or subscription
quota are needed:

```sh
docker run --rm --network none --read-only --tmpfs /tmp \
  -v /opt/stacks/litellm/chatgpt_images:/tests:ro -w /tests \
  chatgpt-images:local python -B -m unittest -v test_app
```

35 tests cover authentication, known-length and chunked body limits, generation
and edit parameter validation, pinned model/quality, edit file and field rules,
input-image validation, PNG/SSE limits, refusals/truncation, no redirects or
retries, redacted errors, concurrency across both endpoints, timeout/disconnect
propagation, and scoped WebUI configuration rollback. Real native Responses
image generation and editing (including a cyan-to-magenta recolor that preserved
1254x1254 dimensions and alpha-zero transparency) were verified separately
before implementing the adapter, and the full Open WebUI generation path passed a
live test. Raw SSE payloads and credentials were not saved in the repository.
