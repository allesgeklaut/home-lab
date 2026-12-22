# Local model comparison: Qwen4 vs Mistral 5 Nano Ultra

Both models work as OpenCode agents on the same seven tasks. Hidden tests score
the result.

| Task | What the agent does |
|---|---|
| `runner` | write an async job runner with limits, retries and timeouts |
| `cache` | fix an async cache that misbehaves when calls overlap |
| `rotate` | write a backup pruning shell script |
| `cron` | compute cron run times across clock changes |
| `migrator` | extend a database migration tool |
| `leases` | make an address allocator fast without changing its behaviour |
| `resolver` | solve package version dependencies |

Each task folder has `prompt.md`, `repo/` (what the agent gets), `hidden/` (tests
it never sees) and `solution/` (proves the task can be done).

```bash
./run.py verify                      # the tasks are sound (no model needed)
./run.py run --models qwen4          # one model
./run.py run --out results/<run>     # both, or resume a stopped run
./run.py report results/<run>
```

## Model settings

Taken from the makers' model cards, not tuned on these tasks.

- **Thinking:** each model's highest level (Qwen `xhigh`, Nano `max`).
- **Sampling:** OpenCode sends none, so Strata applies the card's own values
  (Qwen 1.0 / top_p 0.95 / top_k 20; Nano 1.0 / top_p 1.0 / min_p 0.005).
- **Earlier reasoning** is sent back with later steps.
- **Output:** up to 64k tokens per reply, no thinking budget.

`results/<run>/proxy.log` records what reached the models in each request.

## Time

Qwen gets 10 minutes per task, Nano 22. On this machine Nano writes about 38 and
reads about 480 tokens a second, Qwen about 80 and 1470. Most of a run is writing,
and over a whole run Nano took 2.18 times as long per written token. A task stopped
at its limit is still tested on what is on disk. Nothing new starts after `--until`
(default 05:30, ahead of the 07:00 security watch). Loading any other local model
during a run swaps the tested one out, so leave the GPU alone.

## Sandbox

Agents and the grading of their code run in containers with a read-only file
system, no capabilities, a non-root user and memory and process limits.

- An agent can write only its own copy of the task (`/work`) and throwaway temp
  space. Its only network peer is `proxy.py`, which passes chat requests for the
  two models to LiteLLM and adds the key, so the key never enters the sandbox.
- Grading has no network at all.

## Reading the results

- Seven tasks, one run each: only a clear gap means anything.
- The `leases` start code already passes 6 of its 8 tests (behaviour is right, speed
  is not), so look at solved tasks before the share of tests.
- The set is meant to have Qwen pass about half. It was chosen by judgement.
