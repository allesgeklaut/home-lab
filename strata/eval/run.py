#!/usr/bin/env python3
"""Compare two local models on coding (OpenCode agent) and logic puzzles.

    ./run.py verify                     check tasks and puzzles, no model needed
    ./run.py run [--out DIR] [...]      run both models; DIR resumes a stopped run
    ./run.py report DIR                 summarise a run
"""

import argparse
import json
import os
import shutil
import statistics
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import puzzles

HERE = Path(__file__).resolve().parent
TASKS = HERE / "tasks"
MODELS = {"qwen4": "qwen4-35b", "nano": "mistral-5-nano-ultra"}
# Each model's highest thinking level ("high" is one step below it on both).
EFFORT = {"qwen4": "xhigh", "nano": "max"}
# Per reply, the same for both. Thinking counts against the output limit, so Strata
# closes it at the budget and leaves the rest for the code or the answer.
MAX_TOKENS = 16384
THINKING_BUDGET = 12288
# --quick: small rounds that alternate between the models, so that whenever the
# run stops, both have done the same work. Hardest coding tasks and smaller puzzles.
QUICK = [
    ("spreadsheet", "logic-01-5x5"),
    ("regex", "logic-07-5x6"),
    ("recurrence", "logic-02-5x5"),
    ("config-loader", "logic-08-5x6"),
    ("calc", "logic-03-5x5"),
    ("loggroup", "logic-09-5x6"),
]
IMAGE = "strata-eval:1"
NETWORK = "strata-eval"
PROXY = "strata-eval-proxy"
LITELLM_URL = "http://127.0.0.1:4000/v1/chat/completions"
KEY_FILE = Path("/opt/secrets/litellm.key")
OPENCODE = Path.home() / ".opencode/bin/opencode"
USER = f"{os.getuid()}:{os.getgid()}"

# Every container we start: no privileges, nothing writable except what we mount.
CONFINED = [
    "--rm",
    "--user", USER,
    "--read-only",
    "--cap-drop", "ALL",
    "--security-opt", "no-new-privileges",
    "--pids-limit", "256",
    "--memory", "1536m",
    "--memory-swap", "1536m",
    "--cpus", "4",
    "--tmpfs", "/tmp:exec,size=256m,mode=1777",
]


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], capture_output=True, text=True, **kwargs)


def checked(*args):
    result = docker(*args)
    if result.returncode:
        raise SystemExit(f"docker {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def build_image():
    if docker("image", "inspect", IMAGE).returncode == 0:
        return
    with tempfile.TemporaryDirectory() as context:
        shutil.copy(HERE / "Dockerfile", context)
        checked("build", "-t", IMAGE, context)


def start_network():
    """An internal network whose only other member is the proxy."""
    stop_network()
    checked(
        "network", "create", "--internal",
        "-o", "com.docker.network.bridge.gateway_mode_ipv4=isolated",
        NETWORK,
    )
    checked(
        "run", "-d", "--name", PROXY, *CONFINED,
        "--network", "litellm_default",
        "-v", f"{HERE / 'proxy.py'}:/proxy.py:ro",
        "-v", f"{KEY_FILE}:/run/litellm.key:ro",
        IMAGE, "python", "-I", "/proxy.py", str(MAX_TOKENS), str(THINKING_BUDGET),
        *MODELS.values(),
    )
    checked("network", "connect", "--alias", "proxy", NETWORK, PROXY)
    time.sleep(1)


def stop_network():
    docker("rm", "-f", PROXY)
    docker("network", "rm", NETWORK)


def sandbox_args(work):
    home = "/home/agent"
    return [
        *CONFINED,
        "--network", NETWORK,
        "--tmpfs", f"{home}:exec,size=256m,uid={os.getuid()},gid={os.getgid()}",
        # OpenCode writes its own state next to its config; all of it is thrown away.
        "--tmpfs", f"{home}/.config/opencode:size=16m,uid={os.getuid()},gid={os.getgid()}",
        "-e", f"HOME={home}",
        "-v", f"{OPENCODE}:/usr/local/bin/opencode:ro",
        "-v", f"{HERE / 'opencode.json'}:{home}/.config/opencode/opencode.json:ro",
        "-v", f"{work}:/work",
        "-w", "/work",
    ]


def grade(work, task):
    """Run the hidden tests on a copy, in a container with no network at all."""
    result = None
    try:
        result = docker(
            "run", *CONFINED, "--network", "none",
            "-v", f"{work}:/work:ro",
            "-v", f"{task / 'hidden'}:/hidden:ro",
            IMAGE, "sh", "-c",
            "cp -r /work /tmp/g && cp /hidden/*.py /tmp/g/ && cd /tmp/g && "
            "timeout 90 python -m pytest -q --noconftest -c /dev/null --rootdir . "
            "-p no:cacheprovider test_hidden.py 2>&1 || true",
            timeout=150,
        )
    except subprocess.TimeoutExpired:
        pass
    text = result.stdout if result else ""
    counts = {"passed": 0, "failed": 0, "errors": 0, "error": 0}
    for line in reversed(text.strip().splitlines()):
        words = line.replace(",", " ").split()
        found = {w: int(words[i - 1]) for i, w in enumerate(words)
                 if w in counts and i and words[i - 1].isdigit()}
        if found:
            counts.update(found)
            break
    total = sum(counts.values())
    return counts["passed"], total, text


def tool_stats(events):
    calls = failed = 0
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        part = event.get("part") if isinstance(event, dict) else None
        if isinstance(part, dict) and part.get("type") == "tool":
            calls += 1
            failed += part.get("state", {}).get("status") == "error"
    return calls, failed


def run_coding(model, task, folder, limit):
    work = folder / "work"
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(task / "repo", work)
    name = f"strata-eval-agent-{os.getpid()}"
    command = [
        "docker", "run", "--name", name, *sandbox_args(work), IMAGE,
        "opencode", "run", "--standalone", "--auto", "--format", "json",
        "-m", f"local/{MODELS[model]}", (task / "prompt.md").read_text(),
    ]
    started = time.monotonic()
    timed_out = False
    with open(folder / "events.jsonl", "w") as out, open(folder / "stderr.log", "w") as err:
        process = subprocess.Popen(
            command, stdout=out, stderr=err, stdin=subprocess.DEVNULL
        )
        try:
            process.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            if process.poll() is None:
                docker("kill", name)
                process.wait(timeout=60)
    seconds = time.monotonic() - started
    passed, total, output = grade(work, task)
    (folder / "grade.log").write_text(output)
    calls, failed = tool_stats((folder / "events.jsonl").read_text(errors="replace"))
    return {
        "passed": passed,
        "total": total,
        "solved": total > 0 and passed == total,
        "seconds": round(seconds),
        "timed_out": timed_out,
        "exit": process.returncode,
        "tool_calls": calls,
        "tool_failures": failed,
    }


def chat(model, text, max_tokens=MAX_TOKENS, effort=None, limit=None):
    """One streamed request through LiteLLM, sampling left at its default."""
    body = {
        "model": MODELS[model],
        "messages": [{"role": "user", "content": text}],
        "max_tokens": max_tokens,
        "reasoning_budget_tokens": THINKING_BUDGET,
        "reasoning_effort": effort or EFFORT[model],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    request = urllib.request.Request(
        LITELLM_URL,
        json.dumps(body).encode(),
        {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {KEY_FILE.read_text().strip()}",
        },
    )
    started = time.monotonic()
    answer, finish, usage = [], None, {}
    with urllib.request.urlopen(request, timeout=3600) as response:
        for raw in response:
            if limit and time.monotonic() - started > limit:
                finish = "timeout"
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line.endswith("[DONE]"):
                continue
            chunk = json.loads(line[5:])
            usage = chunk.get("usage") or usage
            for choice in chunk.get("choices") or []:
                answer.append(choice.get("delta", {}).get("content") or "")
                finish = choice.get("finish_reason") or finish
    return {
        "answer": "".join(answer),
        "finish": finish,
        "seconds": round(time.monotonic() - started),
        "output_tokens": usage.get("completion_tokens"),
        "thinking_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
    }


def run_logic(model, puzzle, folder, limit):
    reply = chat(model, puzzles.prompt(puzzle), limit=limit)
    folder.mkdir(parents=True, exist_ok=True)
    answer = reply.pop("answer")
    (folder / "answer.txt").write_text(answer)
    cells = puzzles.score(puzzle, answer)
    return {**reply, "timed_out": reply["finish"] == "timeout",
            "cells": round(cells, 3), "solved": cells == 1.0}


def load_results(out):
    path = out / "results.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def next_time(clock):
    """The next moment the wall clock shows HH:MM."""
    hour, minute = map(int, clock.split(":"))
    now = time.localtime()
    when = time.mktime((*now[:3], hour, minute, 0, 0, 0, -1))
    return when if when > time.time() else when + 86400


def run(args):
    out = Path(args.out or HERE / "results" / time.strftime("%Y%m%dT%H%M%S")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    done = {(r["model"], r["id"]) for r in load_results(out) if "error" not in r}
    tasks = sorted(p for p in TASKS.iterdir() if p.is_dir())
    grids = puzzles.all_puzzles() if "logic" in args.parts else []
    if "coding" not in args.parts:
        tasks = []
    if args.only:
        tasks = [t for t in tasks if t.name in args.only]
        grids = [g for g in grids if g["id"] in args.only]

    deadline = next_time(args.until)
    build_image()
    try:
        if tasks:
            start_network()
        everything = [("coding", t.name, t) for t in tasks] + [
            ("logic", g["id"], g) for g in grids
        ]
        batches = [everything]
        if args.quick:
            by_id = {item[1]: item for item in everything}
            batches = [[by_id[i] for i in ids if i in by_id] for ids in QUICK]
        for batch in batches:
            for model in args.models:
                todo = [item for item in batch if (model, item[1]) not in done]
                if not todo or time.time() >= deadline:
                    continue
                print(f"loading {model}", flush=True)
                chat(model, "Reply with OK.", max_tokens=16, effort="low")
                for part, ident, subject in todo:
                    if time.time() >= deadline:
                        break
                    folder = out / model / ident
                    try:
                        if part == "coding":
                            result = run_coding(model, subject, folder, args.limit)
                        else:
                            result = run_logic(model, subject, folder, args.puzzle_limit)
                    except Exception as error:  # record it and carry on
                        result = {"error": f"{type(error).__name__}: {error}", "solved": False}
                    record = {"model": model, "part": part, "id": ident,
                              "effort": EFFORT[model], **result}
                    with open(out / "results.jsonl", "a") as handle:
                        handle.write(json.dumps(record) + "\n")
                    print(time.strftime("%T"), json.dumps(record), flush=True)
        if time.time() >= deadline:
            print(f"stopped at {args.until}; resume with --out {out}", flush=True)
    finally:
        stop_network()
    report(out)


def report(out):
    latest = {(r["model"], r["id"]): r for r in load_results(out)}
    print(f"\nResults in {out}")
    # Compare like with like: only what every model in the run has attempted.
    models = {m for m, _ in latest}
    shared = [i for i in {i for _, i in latest} if all((m, i) in latest for m in models)]
    unpaired = len(latest) - len(shared) * len(models)
    latest = {(m, i): r for (m, i), r in latest.items() if i in shared}
    if unpaired:
        print(f"{unpaired} result(s) left out: the other model has not done them yet")
    print(f"{'part':8} {'model':6} {'solved':>9} {'partial':>8} {'median s':>9} "
          f"{'total min':>10} {'timeouts':>8} {'errors':>7}")
    for part in ("coding", "logic"):
        for model in MODELS:
            rows = [r for (m, _), r in latest.items() if m == model and r["part"] == part]
            if not rows:
                continue
            good = [r for r in rows if "error" not in r]
            if part == "coding":
                partial = [r["passed"] / r["total"] if r["total"] else 0 for r in good]
            else:
                partial = [r["cells"] for r in good]
            seconds = [r["seconds"] for r in good] or [0]
            print(f"{part:8} {model:6} {sum(r['solved'] for r in rows):>4}/{len(rows):<4} "
                  f"{sum(partial) / len(rows):>8.0%} {statistics.median(seconds):>9.0f} "
                  f"{sum(seconds) / 60:>10.0f} {sum(r.get('timed_out', False) for r in good):>8} "
                  f"{len(rows) - len(good):>7}")


def verify():
    """Every task: hidden tests must fail on the start code and pass on the solution."""
    build_image()
    ok = True
    for task in sorted(p for p in TASKS.iterdir() if p.is_dir()):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "work"
            shutil.copytree(task / "repo", work)
            before, before_total, _ = grade(work, task)
            shutil.copytree(task / "solution", work, dirs_exist_ok=True)
            after, after_total, output = grade(work, task)
        good = after_total > 0 and after == after_total and before < after_total
        ok &= good
        print(f"{'ok ' if good else 'BAD'} {task.name:16} start {before}/{before_total}  "
              f"solution {after}/{after_total}")
        if not good:
            print(output[-3000:])
    grids = puzzles.all_puzzles()
    for grid in grids:
        ok &= puzzles.score(grid, json.dumps({"houses": grid["solution"]})) == 1.0
    print(f"{len(grids)} puzzles, clues per puzzle: {[len(g['clues']) for g in grids]}")
    raise SystemExit(0 if ok else 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify")
    runner = commands.add_parser("run")
    runner.add_argument("--out")
    runner.add_argument("--models", nargs="+", choices=MODELS, default=list(MODELS))
    runner.add_argument("--parts", nargs="+", choices=["coding", "logic"],
                        default=["coding", "logic"])
    runner.add_argument("--only", nargs="+", help="task or puzzle ids")
    runner.add_argument("--limit", type=int, default=3600, help="seconds per coding task")
    runner.add_argument("--quick", action="store_true",
                        help="alternating rounds of one coding task and one puzzle")
    runner.add_argument("--puzzle-limit", type=int, default=3600, help="seconds per puzzle")
    runner.add_argument("--until", default="05:30",
                        help="start nothing new after this time (the 07:00 job needs the GPU)")
    summary = commands.add_parser("report")
    summary.add_argument("out")
    args = parser.parse_args()
    if args.command == "verify":
        verify()
    elif args.command == "run":
        run(args)
    else:
        report(Path(args.out).resolve())


if __name__ == "__main__":
    main()
