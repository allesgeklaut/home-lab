"""In-container checks for two Nano slots. Uses the existing smoke and speed tests."""
import json
import random
import runpy
import sys
import time
import http.client
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

BASE = "http://127.0.0.1:8083"
KEPT = Path("/tmp/kept-chat.json")  # outlasts a restart of the container


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=4) as response:
        return json.load(response)


def status():
    root = Path("/sys/fs/cgroup")
    stats = dict(line.split() for line in (root / "memory.stat").read_text().splitlines())
    used = int((root / "memory.current").read_text()) - int(stats["inactive_file"])
    avail = int(next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
                     if line.startswith("MemAvailable:"))) / 2**20
    print(f"Host available: {avail:.2f} GiB")
    print(f"Container excluding inactive file cache: {used / 2**30:.2f} GiB")
    print("Memory events:", (root / "memory.events").read_text().splitlines())
    return min(avail, (int((root / "memory.max").read_text()) - used) / 2**30)


def parallel(count):
    bench = runpy.run_path("/bench/bench.py")
    run = bench["run_parallel"]
    run.__globals__["PARALLEL_PROMPTS"] = bench["PARALLEL_PROMPTS"][:count]
    rows = []
    run.__globals__["emit"] = rows.append
    print(f"Simultaneous requests: {count}")
    args = SimpleNamespace(model="nemochonk", timeout=90, url=BASE + "/v1/chat/completions")
    ok = run(args, None)
    for row in rows:
        row.pop("text_preview", None)
        print(json.dumps(row))
    assert ok
    if count == 2:
        assert max(r["ttft_s"] for r in rows[:-1]) < min(r["wall_s"] for r in rows[:-1]), "No stream overlap"
        print("PASS: both streams emitted tokens before either finished")


def parking():
    rng = random.Random(222)
    words = "river stone garden apple winter summer road house paper chair window field bridge rain cloud lake forest light night book".split()
    histories = {}
    for label, n in [("Alpine", 15800), ("Bay", 3300), ("Coast", 4200)]:
        archive = " ".join(rng.choices(words, k=n))
        histories[label] = [{"role": "user", "content": f"Archive {label}: {archive}\nEnd of archive {label}. Answer only OK."}]
    # Three distinct histories ensure at least one must leave the two active slots.
    for turn in range(2):
        for label, history in histories.items():
            payload = dict(model="nemochonk", messages=history, temperature=0,
                           reasoning_effort="none", max_tokens=16, stream=False)
            req = urllib.request.Request(BASE + "/v1/chat/completions", json.dumps(payload).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=90) as response:
                data = json.load(response)
            used = data["usage"]
            n = used["prompt_tokens"]
            cached = used["prompt_tokens_details"]["cached_tokens"]
            text = data["choices"][0]["message"]["content"]
            print(label, "cached", cached, "of", n, "prompt ms", data["timings"]["prompt_ms"], "reply", repr(text))
            if turn:
                assert n - cached < 64, "Too many tokens reread"
            history.extend([{"role": "assistant", "content": text},
                            {"role": "user", "content": "Which archive label did I send? Only give the label."}])
    print("PASS: all three conversation prefixes reused")


def ask(history, label):
    payload = dict(model="nemochonk", messages=history, temperature=0,
                   reasoning_effort="none", max_tokens=16, stream=False)
    req = urllib.request.Request(BASE + "/v1/chat/completions", json.dumps(payload).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=400) as response:
        data = json.load(response)
    used = data["usage"]
    n, cached = used["prompt_tokens"], used["prompt_tokens_details"]["cached_tokens"]
    text = data["choices"][0]["message"]["content"]
    print(label, "cached", cached, "of", n, "prompt ms", data["timings"]["prompt_ms"], "reply", repr(text))
    history.append({"role": "assistant", "content": text})
    return n, cached, text


def restored():
    """After a restart: the long chat must come back from the SSD."""
    code, history = json.loads(KEPT.read_text())
    history.append({"role": "user", "content": "And the number again, please."})
    n, cached, reply = ask(history, "Vault after restart")
    assert n - cached < 256 and code in reply, "The chat did not come back from the SSD"
    print("PASS: 200K-token chat back from the SSD after a restart")


def long_chat():
    rng = random.Random(777)
    words = "river stone garden apple winter summer road house paper chair window field bridge rain cloud lake forest light night book".split()

    def filler(n):
        return " ".join(rng.choices(words, k=n))

    chats = {}
    for label, code, n in [("Vault", "58213", 200000), ("Cellar", "90417", 150000)]:
        text = f"{filler(n // 2)} The {label.lower()} number is {code}. {filler(n // 2)}"
        chats[label] = code, [{"role": "user", "content": f"{text}\nWhat is the {label.lower()} number? Only give the number."}]
        _, _, reply = ask(chats[label][1], label)
        assert code in reply, "Number not found"
        status()
    # Two other chats take both slots, so both long ones have to be parked: more than 2 GiB.
    for label in ("Dune", "Elm"):
        ask([{"role": "user", "content": f"Archive {label}: {filler(3000)}\nAnswer only OK."}], label)
    for label, (code, history) in chats.items():
        history.append({"role": "user", "content": "Say the number once more."})
        n, cached, reply = ask(history, label + " again")
        assert n - cached < 64 and code in reply, "The long chat was not restored"
        status()
    print("PASS: 200K-token and 150K-token chats parked and restored")
    KEPT.write_text(json.dumps(chats["Vault"]))
    # Chats are written to the SSD once nothing has happened for ten seconds.
    time.sleep(45)


deadline = time.monotonic() + 150
while time.monotonic() < deadline:
    try:
        health = get("/health")
        break
    except urllib.error.URLError as exc:
        if getattr(exc, "code", 503) != 503:
            raise
        time.sleep(1)
    except (TimeoutError, ConnectionResetError, http.client.RemoteDisconnected):
        time.sleep(1)
else:
    raise TimeoutError("Pyroclast failed to become ready")
print("Health:", health)
print("Props:", get("/props"))
assert get("/stats")["slots"] == 2
assert health["max_ctx"] == 262144 and health["vision"]
if sys.argv[1:] == ["restart"]:
    restored()
    status()
    sys.exit()
try:
    smoke = runpy.run_path("/bench/smoke.py")
    status()
    smoke["tools"]()
    parallel(2)
    parallel(4)
    parking()
    smoke["vision"]()
    status()
    long_chat()
finally:
    status()
