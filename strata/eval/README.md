# Local model comparison: Qwen4 vs Mistral 5 Nano Ultra

Both models work as OpenCode agents on the same twelve tasks. Hidden tests score
the result. `--agent vibe` uses Mistral Vibe instead of
OpenCode, with `vibe.toml`. Muse Glimmer 1.5 (`glimmer`, on Radiance) can be
run as a third model.

| Task | What the agent does |
|---|---|
| `runner` | write an async job runner with limits, retries and timeouts |
| `cache` | fix an async cache that misbehaves when calls overlap |
| `rotate` | write a backup pruning shell script |
| `cron` | compute cron run times across clock changes |
| `migrator` | extend a database migration tool |
| `leases` | make an address allocator fast without changing its behaviour |
| `resolver` | solve package version dependencies |
| `query` | write a SQL SELECT engine that behaves like SQLite |
| `sheet` | write a spreadsheet engine with cycles, row changes and speed limits |
| `journal` | find the bugs that break a crash-safe key-value store |
| `memo` | write an incremental engine that runs exactly the functions its rules allow |
| `tariff` | work out a fee calculator's rules from 2500 past bills and an outdated leaflet |

Each task folder has `prompt.md`, `repo/` (what the agent gets), `hidden/` (tests
it never sees) and `solution/` (proves the task can be done).

```bash
./run.py verify                      # the tasks are sound (no model needed)
./run.py run --models qwen4          # one model
./run.py run --agent vibe --models nano --out results/<run>
./run.py run --out results/<run>     # all models, or resume a stopped run
./run.py report results/<run>
```

## Model settings

Taken from the makers' model cards, not tuned on these tasks.

- **Thinking:** each model's highest level (Qwen `xhigh`, Nano `max`, Glimmer
  `xhigh`).
- **Sampling:** OpenCode sends none, so the server's settings apply: Radiance
  uses `radiance/nano.yaml`'s values for Nano (1.0 / top_p 1.0 / min_p 0.005)
  and its defaults for the other files. Earlier Qwen and Nano results ran on
  Strata, with each model card's own values.
- **Earlier reasoning** is sent back with later steps.
- **Output:** up to 64k tokens per reply, no thinking budget.

`results/<run>/proxy.log` records what reached the models in each request.

## Time

Qwen gets 10 minutes per task, Nano and Glimmer 22. `tariff` gets 45 minutes for
every model, and its prompt says so and asks to save working code early; runs
from before 2026-12-27 had neither line and do not compare. `--limit` overrides
the times, which then no longer match that prompt. On this machine Nano writes
about 38 and reads about 480 tokens a second, Qwen about 80 and 1470. Most of a run is writing,
and over a whole run Nano took 2.18 times as long per written token. A task stopped
at its limit is still tested on what is on disk. Nothing new starts after `--until`
(default 05:30, ahead of the 07:00 security watch). Loading any other local model
during a run swaps the tested one out, so leave the GPU alone.

## Sandbox

Agents and the grading of their code run in `bwrap` sandboxes. These see the
system's programs (`/usr`), the tools in `.tools/` and their task, not the rest of
the machine: no home folder, no repo, no secrets, an empty environment and no
privileges. A Vibe
  run also sees Vibe's install and uv's Python, read-only.

- An agent can write only its own copy of the task (`/work`) and throwaway temp
  space. It has no network, only a socket to `proxy.py`, which passes chat requests
  for the two models to LiteLLM and adds the key, so the key never enters the sandbox.
- Grading has no network and no socket.
- `systemd-run` limits each sandbox to 1.5 GB of memory, 256 processes and 4 CPUs.
  Without a user systemd (say, inside another sandbox) `run.py` says so and runs
  without these limits.

Needs `bwrap`, `socat` and Python's `venv` on the host. The first run downloads
pytest, PyYAML and ripgrep at fixed versions into `.tools/`.

Runs from before 2026-12-23 used Docker with other versions of Python and git. Do not
compare them with newer ones.

## Reading the results

- Twelve tasks, one run each: only a clear gap means anything.
- `query`, `sheet` and `journal` were added on 2026-12-23, after Nano had solved the
  other seven, to be harder.
- `memo` and `tariff` were added on 2026-12-26, after Glimmer had solved the three
  before them.
- The `leases` start code already passes 6 of its 8 tests (behaviour is right, speed
  is not), so look at solved tasks before the share of tests.
- The first seven are meant to have Qwen pass about half. All were chosen by judgement.
