"""Test pyroclast-nano once (see README.md), then release the GPU, including on failure."""
import datetime
from pathlib import Path
import subprocess
import threading
import time

NAME = "pyroclast-nano"
ROOT = Path(__file__).resolve().parent
VRAM = Path("/sys/class/drm/card1/device/mem_info_vram_used")
# Real chats wait in here during a run, so that the test chats can neither push
# them out nor be mistaken for them. Pyroclast only reads auto-*.chat in CHATS.
CHATS = ROOT / "saved-chats"
ASIDE = CHATS / "set-aside"


def memory():
    m = {k: int(v.split()[0]) / 2**20 for k, v in
         (s.split(":") for s in Path("/proc/meminfo").read_text().splitlines())}
    return (m["MemTotal"] - m["MemAvailable"], m["MemAvailable"], m["SwapTotal"] - m["SwapFree"])


# The host swaps into compressed RAM (zram), so a short stall or little "available"
# memory is normal here. Stop only if swap use keeps growing: something is then
# really short, long before the kernel would have to kill anything.
SWAP_GROWTH = 8  # GiB more than at the start


def stalled():
    full = next(s for s in Path("/proc/pressure/memory").read_text().splitlines() if s.startswith("full "))
    return int(full.split("total=")[1]) / 1e6


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], cwd=ROOT, text=True, timeout=kwargs.pop("timeout", 60), **kwargs)


def set_aside():
    put_back()  # what a killed run left behind
    ASIDE.mkdir()
    for f in CHATS.glob("auto-*"):
        f.rename(ASIDE / f.name)


def put_back():
    """Call only while the container is stopped."""
    if ASIDE.is_dir():
        for f in ASIDE.iterdir():
            f.replace(CHATS / f.name)
        ASIDE.rmdir()


def main():
    busy = set(docker("ps", "--format", "{{.Names}}", check=True, capture_output=True).stdout.splitlines())
    if busy & {"llama-bolt", "strata-nano", "comfyui", "radiance-glimmer", "radiance-qwen4", "pyroclast-qwen4", NAME}:
        raise SystemExit("Another GPU job is active")
    if int(VRAM.read_text()) > 2**30 or memory()[1] < 44:
        raise SystemExit("Insufficient free GPU or host memory")
    (ROOT / "results").mkdir(exist_ok=True)
    out = ROOT / "results" / datetime.datetime.now().strftime("check-%Y%m%d-%H%M%S.log")
    print(out, flush=True)
    samples = [memory()]
    vram_total = int(VRAM.with_name("mem_info_vram_total").read_text())
    vram_used = [int(VRAM.read_text())]
    psi = [stalled()]
    done = threading.Event()
    abort = threading.Event()

    def monitor():
        while not done.wait(0.1):
            samples.append(memory())
            vram_used.append(int(VRAM.read_text()))
            psi.append(stalled())
            if samples[-1][2] - samples[0][2] > SWAP_GROWTH:
                abort.set()
                docker("stop", NAME)
                return

    with out.open("x") as log:
        docker("inspect", "-f", "{{json .Config.Cmd}}", NAME, stdout=log, check=True)
        print("Before start (used, available, swap GiB):", samples[0], file=log, flush=True)
        set_aside()
        docker("start", NAME, check=True)
        watcher = threading.Thread(target=monitor, daemon=True)
        try:
            watcher.start()
            test = docker("exec", NAME, "python3", "-I", "-u", "/bench/slots.py",
                          stdout=log, stderr=subprocess.STDOUT, timeout=900)
            if test.returncode == 0 and not abort.is_set():
                docker("logs", "--tail", "40", NAME, stdout=log, stderr=subprocess.STDOUT)
                docker("stop", NAME, check=True)
                docker("start", NAME, check=True)
                test = docker("exec", NAME, "python3", "-I", "-u", "/bench/slots.py", "restart",
                              stdout=log, stderr=subprocess.STDOUT, timeout=600)
        finally:
            done.set()
            docker("stop", NAME, check=True)  # if it fails, the chats stay set aside
            watcher.join()
            for f in CHATS.glob("auto-*"):
                print("Saved chat from this run: %.2f GiB, deleted" % (f.stat().st_size / 2**30), file=log)
                f.unlink()
            put_back()
            docker("logs", "--tail", "32", NAME, stdout=log, stderr=subprocess.STDOUT)
            print("Host peak used %.2f GiB; min available %.2f GiB; most swap growth %+.2f GiB; cutoff triggered: %s"
                  % (max(x[0] for x in samples), min(x[1] for x in samples),
                     max(x[2] for x in samples) - samples[0][2], abort.is_set()), file=log)
            print("Host memory full stall time: %.2f s" % (psi[-1] - psi[0]), file=log)
            print("Card VRAM: %.3f GiB peak of %.3f GiB; %.0f MiB minimum free"
                  % (max(vram_used) / 2**30, vram_total / 2**30,
                     (vram_total - max(vram_used)) / 2**20), file=log)
    print(out.read_text())
    if abort.is_set():
        raise SystemExit("Stopped: swap grew by more than %d GiB" % SWAP_GROWTH)
    test.check_returncode()


if __name__ == "__main__":
    main()
