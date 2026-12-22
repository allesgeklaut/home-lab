# Local model comparison: Qwen4 vs Mistral 5 Nano Ultra

Two parts, both scored by a script, each model at its highest thinking level
(Qwen `xhigh`, Nano `max`), normal sampling, requests through LiteLLM. Each reply
is limited to 16k output tokens, of which thinking may use 12k.

- **Coding** (`tasks/`): 10 small projects for an OpenCode agent. Each has
  `prompt.md` (the specification), `repo/` (what the agent gets), `hidden/`
  (tests it never sees) and `solution/` (proves the task can be done).
- **Logic** (`puzzles.py`): 20 generated "who lives in which house" puzzles,
  asked directly, without tools.

```bash
./run.py verify                      # tasks and puzzles are sound (no model)
./run.py run --quick --until 15:30   # alternating rounds, stops at a set time
./run.py run                         # everything; very long at top thinking levels
./run.py run --out results/<run>     # resume a stopped run
./run.py report results/<run>
```

The report only counts what both models have attempted. Loading any other local
model during a run swaps the tested one out, so leave the GPU alone. Nothing new
starts after `--until` (default 05:30, ahead of the 07:00 security watch).

## Sandbox

Agents and the grading of their code run in containers with a read-only file
system, no capabilities, a non-root user and memory and process limits.

- An agent can write only its own copy of the task (`/work`) and throwaway temp
  space. Its only network peer is `proxy.py`, which passes chat requests for the
  two models to LiteLLM and adds the key, so the key never enters the sandbox.
- Grading has no network at all.

## Reading the results

- Small samples: only a clear gap means anything.
- A timeout counts as unsolved and is listed separately; the slower model is more
  exposed to it.
- The second, independent check that each puzzle has one solution has been done
  for the five-house puzzles, not for the seven 6×5 ones.
