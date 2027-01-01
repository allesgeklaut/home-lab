# Pyroclast

[Pyroclast](https://github.com/AlienTekOrigin/Pyroclast) 0.7.4 serves Mistral 5
Nano (NemoChonk 95B, Unsloth `UD-Q4_K_XL`) as LiteLLM's
`mistral-5-nano-ultra`: 262144 tokens of context, two requests in parallel, tool
calls and pictures. LiteLLM starts `pyroclast-nano` on the first request and
stops it after 15 idle minutes ([litellm](../litellm/README.md)). It replaced
[Strata](../strata/README.md) on 2026-12-30; the route kept its name.

## Qwen4

`qwen4-35b` uses `pyroclast-qwen4` (stock Pyroclast 0.7.4, RX 9060 XT).
It shares the GPU with Nano; start only one server at a time. The previous
Radiance Qwen4 container is kept stopped for rollback.

```sh
hf download unsloth/Qwen4-35B-A3B-GGUF \
  --revision e1bd2361e113c6445bcacb4f1f9c8b99e46a2dda \
  --include 'UD-Q6_K/*.gguf' --include MTP/mtp-Qwen4-35B-A3B-Q8_0.gguf \
  --include mmproj-BF16.gguf --local-dir models/qwen4
mkdir -p -m 700 saved-chats-qwen4
docker compose build pyroclast-qwen4
docker compose create pyroclast-qwen4
```

Add `pyroclast-qwen4` to `gpu_containers` in the lifecycle policy and
recreate the gateway before recreating LiteLLM and the ComfyUI proxy.
The dashboard metrics relay probes `/metrics` and `/stats` over `pyroclast_llm`.

The four slots share GPU memory; the maximum context is 262144 tokens.
`--table disk` reads the 20.3 GiB word table from the read-only model mount.
Keeping it in RAM left too little room to park a 260K chat in the trial.
`--park 12` budgets 12 GiB of RAM for displaced conversations. The separate
16 GiB SSD cache in `saved-chats-qwen4/` contains conversation text. Like
Nano's cache, it is excluded from Git and backups.

## Nano setup

1. Download the model files, about 61 GB (`models/` is not in git or the backup):

   ```sh
   hf download unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF \
     --revision 230bd63684ec5070de38c6feecec8ce2767de429 \
     --include 'UD-Q4_K_XL/*' --local-dir models
   hf download unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF \
     mmproj-BF16.gguf \
     --revision 230bd63684ec5070de38c6feecec8ce2767de429 --local-dir models/vision
   hf download unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF \
     mtp-NemoChonk-Nano-95B-A7B-Preview-Q8_0.gguf \
     --revision 230bd63684ec5070de38c6feecec8ce2767de429 --local-dir models/mtp
   ```

2. In this directory, `mkdir -m 700 saved-chats`, `docker compose build pyroclast-nano`, then
   `docker compose create pyroclast-nano`. Leave it stopped. The build image
   (AMD's ROCm) takes about 23 GB.
3. Add `pyroclast-nano` to `gpu_containers` in
   `/opt/secrets/lifecycle-policy.json` and recreate `lifecycle-gateway` from
   `../portainer/lifecycle`, which reads that file only at startup.
4. From `../litellm`, `docker compose up -d --force-recreate litellm comfyui-proxy`.

## Nano settings

| Setting | Why |
| --- | --- |
| `--reserve 1` | VRAM left free; the default of 2.5 GiB is meant for Windows. Peak use in the test was 15.4 of 15.9 GiB. |
| `--ram 47` | 42 GiB of experts page-locked, the other 1,408 only on the GPU, plus 3 GiB for parked chats. With all experts in RAM (49 and up) pictures and a long chat do not fit: tried with 51. |
| `--park 3` | GiB of RAM for chats set aside, used only while they are parked; needs a patch (below). |
| `--keep-chats 32` | Long chats are also written to `saved-chats/`, up to 32 GiB, and outlast the idle stop. |
| `--slots 2` | Two requests run at once; more wait. With `--kv int8` they take turns, which gives no more total speed but a much earlier first word. |
| `--kv int8` | Keys and values in 8 bits, half the memory of `f16`, not exact. |

Changing chats: the two slots keep two chats ready. Others are kept in RAM, up to
3 GiB in all, and read again in a fraction of a second. Upstream stops at 1 GiB
when not all experts fit into RAM, so `build/Dockerfile` makes an explicit
`--park` count.

Chats of more than 8,192 tokens are also written to `saved-chats/` after ten idle
seconds, and come back from there after LiteLLM has stopped the container or after
a reboot. **The files hold the conversations.** They are not in git or the backup;
delete the folder to be rid of them. They fit only the same model, engine version
and `--kv`.

Tool results: Nano's image also carries a second patch. Upstream renders a
result once for every call that has its id, and its ids differ only after the
ninth character, where OpenCode cuts them for models named `mistral`. Without
the patch each result of a parallel batch reaches the model once per call. Open
WebUI sends the ids back whole and was not affected. Qwen4 runs upstream's
image, and OpenCode does not cut ids for it.

## Check Nano

`python3 -I -u check.py`, with the GPU free, starts the container and tests tool
calls, two and four requests at once, returning to three chats, two pictures, and
two long chats (200,000 and 150,000 tokens) that are parked and taken up again.
It then restarts the container, takes up one of the long chats from the SSD,
records RAM and VRAM, and stops it. Logs go to `results/`. It stops the run only
if swap use grows by more than 8 GiB; short stalls on compressed swap are normal.

For the run, your saved chats are moved to `saved-chats/set-aside/` and then back;
if a run is killed, the next one brings them back. Chats that LiteLLM sends during
a run are not kept on the SSD.

Measured 2026-12-30 on 0.6.8 (RX 9060 XT, Ryzen 5 5600XT, 64 GB RAM) with the
present settings; 0.7.1 and, on 2026-12-31, 0.7.4 passed the same check with
about the same speed and memory:

- Start: 24 s; 26 s for the first reply through LiteLLM.
- Four requests at once: 79 tok/s in total.
- Reading a 200,000-token prompt: 100 s. Taking it up again: under a second, also
  after a restart, from the SSD.
- Host RAM: 61.5 GiB used at the peak, 1.2 GiB available at the lowest. VRAM: 15.4
  of 15.9 GiB.

Against Strata's Ultra pack, the same night, one request at a time and `--ram 44`
(`bench/bench.py` is the speed test):

| | Pyroclast | Strata Ultra |
| --- | ---: | ---: |
| Writing, reasoning / rewrite (tok/s) | 69-72 / 104-106 | 44-45 / 77-79 |
| First word after a 97,000-token prompt | 49 s | 92 s |

## Engine version

Each server's image is built from its own fixed commit (see `compose.yml`). To
update one, change its commit and image tag, then build. For Nano, also compare
`build/Dockerfile` with upstream's and run `check.py`; Qwen4 uses upstream's
Dockerfile and `check.py` does not test it.
