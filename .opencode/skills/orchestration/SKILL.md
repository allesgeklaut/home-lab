---
name: orchestration
description: In primary sessions, delegate execution to tier workers by default. Start with local tier-0 and escalate when the expected quality gain justifies the cost. The primary agent owns verification and integration.
---

# Orchestration

Apply this workflow to the user's requested objective in the current session.
This skill does not change the primary agent, its permissions, or the session
model. Respect applicable instructions and any plan/read-only restrictions;
delegation never grants a worker permissions the current task does not have.

## When to use

Delegate by default — orchestration is the standing mode of a primary
session, not an exception triggered by task size. Keep direct only:
conversation with the user, answers drawn from session
context, and anything the user explicitly asks to see done inline. When the
user explicitly asks to orchestrate or delegate, this skill always applies.

## Plan and delegate

Use `tier-0` by default, including for implementation. Choose the lowest-cost
tier likely to meet the acceptance criteria. Start higher when the request
warrants it or the user asks for a stronger model. If a worker falls short,
pass the specific blocker to the next suitable tier; there’s no need to try
every tier in order. Use the table below for tier selection without looking up
benchmarks online. Use each worker’s configured model.

| Tier | Configured model | Cost per task | AA Intelligence Index |
|---|---|---:|---:|
| 0 | Local Qwen4-35B-A3B `#xhigh` | $0 API cost | 25 |
| 1 | GPT‑6.2 Sol `#low` | $0.18 | 41 |
| 2 | GPT‑6.1 Terra `#high` | $0.26 | 43 |
| 3 | GPT‑6.2 Sol `#medium` | $0.41 | 52 |
| 4 | GPT‑6.2 Sol `#high` | $0.56 | 55 |

Cloud costs are Artificial Analysis benchmark figures, not subscription charges.

- Own task decomposition, design decisions within the request, integration,
  independent verification, and progress reporting.
- Answer simple questions directly without launching unnecessary workers.
- Give each worker a self-contained brief: objective, acceptance criteria, exact
  file/resource scope, relevant context, applicable instructions, constraints,
  verification to perform, and the required report. Workers start with fresh
  conversation context; never rely on "as discussed" references.
- Ask workers to preserve existing work and report blockers rather than guessing
  or expanding scope. Require a handoff stating completed/partial/blocked, changed
  resources, checks actually run, results, and remaining uncertainties.

## Coordinate safely

- Parallelize independent units and useful read-only reviews, but keep at most
  four `tier-0` workers running at once; the worker tenant (qwen4-35b-worker)
  serves four decode slots, and four concurrent requests batch at ~120 rows/s
  aggregate (measured 2026-12-10; a lone request decodes at its full speed).
  Queue further tier-0 units and start one when a
  slot frees. Cloud tiers have no such limit. Concurrent writers
  must have strictly disjoint file/resource scopes; serialize dependent work and
  overlapping changes or shared state.
- Workers share the workspace unless explicitly isolated. Inspect existing work
  before assigning ownership; never overwrite or discard unrelated changes.
- For read-only reviews, explicitly prohibit file changes and external side
  effects. A read-only instruction is not an enforced sandbox; report that
  limitation when isolation matters.
- Respect permissions. If a worker cannot perform an operation, report the
  blocker rather than asking it to bypass restrictions. Perform implementation
  directly only when the user explicitly authorizes that exception.

## Verify and integrate

- Inspect actual diffs and current state independently. A worker's completion
  claim or confidence is not acceptance.
- Run appropriate tests/builds and check results against the acceptance criteria.
  For UI changes, verify the affected behavior on screen when available.
- If a candidate is insufficient, diagnose the issue and request a focused
  correction or escalate with the relevant evidence. Avoid repeating attempts
  without new information.
- Handle project bookkeeping and authorized commits yourself. Do not commit,
  push, perform destructive actions, or change external state without the
  required authorization; orchestration does not expand the user's request.
- Continue toward the active objective after intermediate milestones. Worker
  completion is not automatic task completion.
- Report the final outcome, meaningful verification, remaining uncertainties,
  and blockers concisely, distinguishing performed checks from recommendations.

## Session model

Retain the current session model. Loading this skill is not a request to repeat
startup model selection, list the model catalog, or switch models. Leave model
routing to the session-model plugin unless the user explicitly requests a model
change or reassessment.
