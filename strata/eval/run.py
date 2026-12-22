#!/usr/bin/env python3
"""Compare two local models as OpenCode agents on a set of everyday tasks.

    ./run.py verify                     check the tasks, no model needed
    ./run.py run [--out DIR] [...]      run the models; DIR resumes a stopped run
    ./run.py report DIR                 summarise a run
"""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASKS = HERE / "tasks"
MODELS = {"qwen4": "qwen4-35b", "nano": "mistral-5-nano-ultra"}
# Each model's highest thinking level, set in opencode.json.
EFFORT = {"qwen4": "xhigh", "nano": "max"}
# Seconds per task. Nano writes about 2.3 to 2.5 times slower than Qwen here.
LIMITS = {"qwen4": 600, "nano": 1500}
# Per reply, the same for both, and generous: neither maker advises a tight limit
# or a thinking budget. Sampling is left to Strata, which applies each model card's
# own values to a request that names none.
MAX_TOKENS = 65536
# The order in which they run; a mix of lighter and heavier ones.
SUITE = ["compose", "outage", "shop", "advisories", "runner",
         "energy", "rotate", "trace", "migrator", "resolver"]
IMAGE = "strata-eval:2"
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
        IMAGE, "python", "-I", "/proxy.py", str(MAX_TOKENS),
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


def warm_up(model):
    """Makes LiteLLM load the model before the first task's clock starts."""
    body = {"model": MODELS[model], "max_tokens": 16, "reasoning_effort": "low",
            "messages": [{"role": "user", "content": "Reply with OK."}]}
    request = urllib.request.Request(
        LITELLM_URL,
        json.dumps(body).encode(),
        {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {KEY_FILE.read_text().strip()}",
        },
    )
    with urllib.request.urlopen(request, timeout=900) as response:
        response.read()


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
    names = [n for n in SUITE if not args.only or n in args.only]
    deadline = next_time(args.until)
    build_image()
    try:
        start_network()
        for model in args.models:
            todo = [n for n in names if (model, n) not in done]
            if not todo or time.time() >= deadline:
                continue
            print(f"loading {model}", flush=True)
            warm_up(model)
            for name in todo:
                if time.time() >= deadline:
                    break
                limit = args.limit or LIMITS[model]
                try:
                    result = run_coding(model, TASKS / name, out / model / name, limit)
                except Exception as error:  # record it and carry on
                    result = {"error": f"{type(error).__name__}: {error}", "solved": False}
                record = {"model": model, "id": name, "effort": EFFORT[model],
                          "limit": limit, **result}
                with open(out / "results.jsonl", "a") as handle:
                    handle.write(json.dumps(record) + "\n")
                print(time.strftime("%T"), json.dumps(record), flush=True)
        if time.time() >= deadline:
            print(f"stopped at {args.until}; resume with --out {out}", flush=True)
    finally:
        with open(out / "proxy.log", "a") as handle:  # what reached the models
            handle.write(docker("logs", PROXY).stdout)
        stop_network()
    report(out)


def report(out):
    latest = {(r["model"], r["id"]): r for r in load_results(out)}
    models = [m for m in MODELS if any(key[0] == m for key in latest)]
    print(f"\nResults in {out}\n")
    print(f"{'task':12}" + "".join(f"  {m + ' tests':>12} {'min':>5}" for m in models))
    for name in SUITE:
        line = f"{name:12}"
        for model in models:
            r = latest.get((model, name))
            if r is None:
                line += f"  {'-':>12} {'':>5}"
            elif "error" in r:
                line += f"  {'error':>12} {'':>5}"
            else:
                tests = f"{r['passed']}/{r['total']}" + (" *" if r["timed_out"] else "  ")
                line += f"  {tests:>12} {r['seconds'] / 60:>5.1f}"
        print(line)
    for model in models:
        rows = [r for (m, _), r in latest.items() if m == model and "error" not in r]
        partial = sum(r["passed"] / r["total"] for r in rows if r["total"])
        print(f"{model}: {sum(r['solved'] for r in rows)} of {len(rows)} tasks fully solved, "
              f"{partial / max(len(rows), 1):.0%} of tests, "
              f"{sum(r['seconds'] for r in rows) / 60:.0f} min")
    print("* stopped at the time limit; the code on disk was still tested")


def verify():
    """Every task: hidden tests must fail on the start code and pass on the solution."""
    build_image()
    ok = sorted(p.name for p in TASKS.iterdir() if p.is_dir()) == sorted(SUITE)
    for name in SUITE:
        task = TASKS / name
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "work"
            shutil.copytree(task / "repo", work)
            before, before_total, _ = grade(work, task)
            shutil.copytree(task / "solution", work, dirs_exist_ok=True)
            after, after_total, output = grade(work, task)
        good = after_total > 0 and after == after_total and before < after_total
        ok &= good
        print(f"{'ok ' if good else 'BAD'} {name:12} start {before}/{before_total}  "
              f"solution {after}/{after_total}")
        if not good:
            print(output[-3000:])
    raise SystemExit(0 if ok else 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify")
    runner = commands.add_parser("run")
    runner.add_argument("--out")
    runner.add_argument("--models", nargs="+", choices=MODELS, default=list(MODELS))
    runner.add_argument("--only", nargs="+", choices=SUITE, help="tasks to run")
    runner.add_argument("--limit", type=int, help="seconds per task, instead of LIMITS")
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
