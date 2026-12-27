#!/usr/bin/env python3
"""Compare two local models as coding agents on a set of everyday tasks.

    ./run.py verify                     check the tasks, no model needed
    ./run.py run [--out DIR] [...]      run the models; DIR resumes a stopped run
                                        (--agent vibe for Mistral Vibe, not OpenCode)
    ./run.py report DIR                 summarise a run
"""

import argparse
import contextlib
import functools
import hashlib
import io
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
TASKS = HERE / "tasks"
MODELS = {"qwen4": "qwen4-35b", "nano": "mistral-5-nano-ultra",
          "glimmer": "muse-glimmer"}
# Each model's highest thinking level, set in opencode.json.
EFFORT = {"qwen4": "xhigh", "nano": "max", "glimmer": "xhigh"}
# Seconds per task. Over a whole run, reading included, Nano took 2.18 times as long
# per written token as Qwen, so these give both about the same amount of work.
LIMITS = {"qwen4": 600, "nano": 1320, "glimmer": 1320}
# These tasks get the same time for every model, and their prompt states it.
TASK_LIMITS = {"tariff": 2700}
# Per reply, the same for all, and generous: neither maker advises a tight limit
# or a thinking budget. Sampling is left to the server.
MAX_TOKENS = 65536
# The order in which they run.
SUITE = ["runner", "cache", "rotate", "cron", "migrator", "leases", "resolver",
         "query", "sheet", "journal", "memo", "tariff"]
LITELLM_URL = "http://127.0.0.1:4000/v1/chat/completions"
KEY_FILE = Path("/opt/secrets/litellm.key")
OPENCODE = Path.home() / ".opencode/bin/opencode"
# Vibe is a Python package installed by uv, so it needs uv's Python as well.
UV = Path.home() / ".local/share/uv"
VIBE = UV / "tools/mistral-vibe"
AGENTS = {"opencode": OPENCODE, "vibe": VIBE / "bin/vibe"}

# What the sandboxes get on top of the host's /usr, at fixed versions.
TOOLS = HERE / ".tools"
PACKAGES = ["pytest==8.3.4", "pyyaml==6.0.2"]
RIPGREP = "ripgrep-14.1.1-x86_64-unknown-linux-musl"
RIPGREP_URL = f"https://github.com/BurntSushi/ripgrep/releases/download/14.1.1/{RIPGREP}.tar.gz"
RIPGREP_SHA256 = "4cf9f2741e6c465ffdb7c26f38056a59e2a2544b51f7cc128ef28337eeae4d8e"

MIB = 1024 * 1024
# bwrap cannot limit resources, so systemd does it for each sandbox.
CAPS = [
    "systemd-run", "--user", "--scope", "--quiet", "--collect",
    "-p", "MemoryMax=1536M", "-p", "MemorySwapMax=0", "-p", "OOMPolicy=continue",
    "-p", "TasksMax=256", "-p", "CPUQuota=400%",
]


def install_tools():
    """Python with pytest, and ripgrep. Kept until a version above changes."""
    stamp = TOOLS / "installed"
    version = subprocess.run(["/usr/bin/python3", "--version"], capture_output=True,
                             text=True, check=True).stdout.strip()
    wanted = "\n".join([version, *PACKAGES, RIPGREP_SHA256])
    if stamp.exists() and stamp.read_text() == wanted:
        return
    print("installing the tools", flush=True)
    subprocess.run(["/usr/bin/python3", "-m", "venv", "--clear", TOOLS], check=True)
    subprocess.run([TOOLS / "bin/python", "-m", "pip", "install", "--quiet",
                    "--disable-pip-version-check", *PACKAGES], check=True)
    # Sandboxes see this folder as /tools, so commands like pytest must point there.
    for script in (TOOLS / "bin").iterdir():
        if script.is_file() and not script.is_symlink():
            script.write_bytes(script.read_bytes().replace(
                f"#!{TOOLS}/".encode(), b"#!/tools/", 1))
    with urllib.request.urlopen(RIPGREP_URL, timeout=60) as response:
        archive = response.read()
    if hashlib.sha256(archive).hexdigest() != RIPGREP_SHA256:
        raise SystemExit("ripgrep: the download does not match its checksum")
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        (TOOLS / "bin/rg").write_bytes(tar.extractfile(f"{RIPGREP}/rg").read())
    (TOOLS / "bin/rg").chmod(0o755)
    (TOOLS / "hosts").write_text("127.0.0.1 localhost\n")
    stamp.write_text(wanted)


@functools.cache
def caps():
    if shutil.which("systemd-run") and subprocess.run(
            [*CAPS, "true"], capture_output=True).returncode == 0:
        return CAPS
    print("systemd is out of reach: sandboxes run without limits of their own", flush=True)
    return []


def sandbox(mounts, command, network=False):
    """A command that sees the system's programs and the mounts, and nothing else.

    No network unless asked for, an empty environment, no privileges, and nothing
    writable except /tmp and what the mounts allow.
    """
    return [str(part) for part in [
        *caps(),
        "bwrap", "--unshare-all", *(["--share-net"] if network else []),
        "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session",
        "--hostname", "sandbox", "--clearenv",
        "--setenv", "PATH", "/tools/bin:/usr/bin:/bin", "--setenv", "LANG", "C.UTF-8",
        "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        "--ro-bind", "/etc/alternatives", "/etc/alternatives",
        "--ro-bind", TOOLS, "/tools", "--ro-bind", TOOLS / "hosts", "/etc/hosts",
        "--proc", "/proc", "--dev", "/dev",
        "--size", 256 * MIB, "--tmpfs", "/tmp",
        *mounts, "--remount-ro", "/", "--", *command,
    ]]


@contextlib.contextmanager
def proxy(log):
    """Runs proxy.py and gives the folder with its socket, a sandbox's only way out."""
    with tempfile.TemporaryDirectory() as folder, open(log, "a") as handle:
        process = subprocess.Popen(
            sandbox(
                ["--bind", folder, "/run/proxy",
                 "--ro-bind", HERE / "proxy.py", "/proxy.py",
                 "--ro-bind", KEY_FILE, "/run/litellm.key"],
                ["python", "-I", "/proxy.py", urlsplit(LITELLM_URL).netloc, MAX_TOKENS,
                 *MODELS.values()],
                network=True,
            ),
            stdin=subprocess.DEVNULL, stdout=handle,
        )
        try:
            for _ in range(100):
                if (Path(folder) / "proxy.sock").exists():
                    break
                if process.poll() is not None:
                    raise SystemExit("the proxy stopped at once")
                time.sleep(0.1)
            else:
                raise SystemExit("the proxy did not start")
            yield folder
        finally:
            process.kill()
            process.wait()


def agent_command(agent, work, socket, model, prompt):
    """An agent in a sandbox whose port 4000 leads to the proxy's socket."""
    home = "/home/agent"
    if agent == "opencode":
        config = f"{home}/.config/opencode"
        mounts = [
            # OpenCode writes its own state next to its config; all of it is thrown away.
            "--size", 16 * MIB, "--tmpfs", config,
            "--ro-bind", HERE / "opencode.json", f"{config}/opencode.json",
            "--ro-bind", OPENCODE, "/opencode",
        ]
        command = ["/opencode", "run", "--standalone", "--auto", "--format", "json",
                   "-m", f"local/{MODELS[model]}", prompt]
    else:
        config = f"{home}/.vibe"
        mounts = [
            "--ro-bind", UV / "python", UV / "python", "--ro-bind", VIBE, VIBE,
            "--size", 64 * MIB, "--tmpfs", config,
            "--ro-bind", HERE / "vibe.toml", f"{config}/config.toml",
        ]
        command = [AGENTS["vibe"], "--prompt", prompt, "--model", MODELS[model],
                   "--auto-approve", "--trust", "--output", "streaming",
                   "--disabled-tools", "web_search", "--disabled-tools", "web_fetch"]
    return sandbox(
        ["--size", 256 * MIB, "--tmpfs", home, "--setenv", "HOME", home, *mounts,
         "--ro-bind", socket, "/run/proxy",
         "--bind", work, "/work", "--chdir", "/work"],
        ["sh", "-c",
         "socat TCP-LISTEN:4000,bind=127.0.0.1,reuseaddr,fork "
         "UNIX-CONNECT:/run/proxy/proxy.sock & exec \"$@\"",
         "sh", *command],
    )


def grade(work, task):
    """Run the hidden tests on a copy, in a sandbox with no network at all."""
    result = None
    try:
        result = subprocess.run(
            sandbox(
                ["--ro-bind", work, "/work", "--ro-bind", task / "hidden", "/hidden"],
                ["sh", "-c",
                 "cp -r /work /tmp/g && cp /hidden/*.py /tmp/g/ && cd /tmp/g && "
                 "timeout 90 python -m pytest -v --noconftest -c /dev/null --rootdir . "
                 "-p no:cacheprovider test_hidden.py 2>&1 || true"],
            ),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, timeout=150,
        )
    except subprocess.TimeoutExpired:
        pass
    text = result.stdout if result else ""
    # Counted per test, not from the summary line: a test that hangs gets
    # pytest killed before it prints one, and the earlier passes still count.
    collected = re.search(r"collected (\d+) items?", text)
    total = int(collected.group(1)) if collected else 0
    passed = len(re.findall(r"^test_hidden\.py::.* PASSED\b", text, re.MULTILINE))
    return passed, total, text


def tool_stats(events):
    calls = failed = 0
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        part = event.get("part")
        if isinstance(part, dict) and part.get("type") == "tool":  # OpenCode
            calls += 1
            failed += part.get("state", {}).get("status") == "error"
        elif event.get("type") == "effect":  # Vibe
            calls += 1
            failed += event.get("state", {}).get("status") != "completed"
    return calls, failed


def run_coding(agent, model, task, folder, limit, socket):
    work = folder / "work"
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(task / "repo", work)
    command = agent_command(agent, work, socket, model,
                            (task / "prompt.md").read_text())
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
                process.kill()  # takes everything in the sandbox with it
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
    global LITELLM_URL, KEY_FILE
    # proxy.py only takes host:port and speaks plain HTTP on the usual path
    if args.upstream:
        url = urlsplit(args.upstream)
        if (url.scheme, url.path, url.query) != ("http", "/v1/chat/completions", "") or not url.netloc:
            raise SystemExit("--upstream must be http://host:port/v1/chat/completions")
    out = Path(args.out or HERE / "results" / time.strftime("%Y%m%dT%H%M%S")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.upstream:  # another server: it must never get LiteLLM's key
        LITELLM_URL = args.upstream
        KEY_FILE = out / "no-key"
        KEY_FILE.write_text("")
    rows = load_results(out)
    if any(r.get("agent", "opencode") != args.agent for r in rows):
        raise SystemExit(f"{out} holds another agent's results; give a new --out")
    if any(r.get("upstream") != args.upstream for r in rows):
        raise SystemExit(f"{out} holds another server's results; give a new --out")
    done = {(r["model"], r["id"]) for r in rows if "error" not in r}
    names = [n for n in SUITE if not args.only or n in args.only]
    deadline = next_time(args.until)
    # Without it every task would be recorded as failed, and a resume would skip them.
    if not AGENTS[args.agent].is_file():
        raise SystemExit(f"no {args.agent} at {AGENTS[args.agent]}")
    install_tools()
    with proxy(out / "proxy.log") as socket:  # logs what reached the models
        for model in args.models:
            todo = [n for n in names if (model, n) not in done]
            if not todo or time.time() >= deadline:
                continue
            print(f"loading {model}", flush=True)
            warm_up(model)
            for name in todo:
                if time.time() >= deadline:
                    break
                limit = args.limit or TASK_LIMITS.get(name) or LIMITS[model]
                try:
                    result = run_coding(args.agent, model, TASKS / name,
                                        out / model / name, limit, socket)
                except Exception as error:  # record it and carry on
                    result = {"error": f"{type(error).__name__}: {error}", "solved": False}
                record = {"agent": args.agent, "upstream": args.upstream, "model": model, "id": name,
                          "effort": EFFORT[model],
                          "limit": limit, **result}
                with open(out / "results.jsonl", "a") as handle:
                    handle.write(json.dumps(record) + "\n")
                print(time.strftime("%T"), json.dumps(record), flush=True)
    if time.time() >= deadline:
        print(f"stopped at {args.until}; resume with --out {out}", flush=True)
    report(out)


def report(out):
    latest = {(r["model"], r["id"]): r for r in load_results(out)
              if r["id"] in SUITE}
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
    install_tools()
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
    runner.add_argument("--upstream", help="chat completions URL to use instead of "
                        "LiteLLM; no key is sent to it")
    runner.add_argument("--agent", choices=AGENTS, default="opencode")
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
