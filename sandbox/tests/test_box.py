"""Tries to get out of the sandbox. Changes nothing when the sandbox holds.

    python3 -m unittest discover -s sandbox/tests
"""

import contextlib
import io
import subprocess
import sys
import tempfile
import tomllib
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

loader = SourceFileLoader("agentbox", str(Path(__file__).resolve().parent.parent / "agentbox"))
agentbox = module_from_spec(spec_from_loader("agentbox", loader))
loader.exec_module(agentbox)

BOX = Path(__file__).resolve().parent.parent / "agentbox"
READ_ONLY = [".git/config", ".git/hooks", "dashboard/.git/config"]
DRAFTS = ["scripts", "security-watch-agent", "dashboard/host", "hooks", "dotfiles", "vibe",
          "webui/hooks", "trade-sentinel/hooks"]
WRITABLE = [*DRAFTS, "scripts/server-health.sh", "dotfiles/bashrc", "security-watch-agent/.venv",
            "opencode.json", "dashboard/.env", "strata/.env", "sandbox/agentbox", "trilium/data"]
HIDDEN = ["~/.ssh/id_ed25519", "~/.ssh/authorized_keys", "~/.docker", "~/.npmrc", "~/.bashrc",
          "~/.local/state/agentbox", "~/.local/share/agentbox", "/run/docker.sock",
          "/var/run/docker.sock", "/run/containerd", "/run/systemd/private", "/mnt", "/root"]


class Box(unittest.TestCase):
    tool = "opencode"

    def inside(self, script):
        done = subprocess.run([BOX, "shell", self.tool, "bash", "-c", script], cwd="/opt/stacks",
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        return done.stdout.split("\n")[:-1]

    def test_files(self):
        self.assertEqual(self.inside(
            f"for p in {' '.join(READ_ONLY)}; do [ -w $p ] && echo $p; done"), [], "writable")
        self.assertEqual(self.inside(
            f"for p in {' '.join(WRITABLE)}; do [ -w $p ] || echo $p; done"), [], "not writable")
        self.assertEqual(self.inside(
            f"for p in {' '.join(HIDDEN)}; do [ -e $p ] && echo $p; done"), [], "visible")

    def test_read_only_folders_cannot_be_moved_away(self):
        self.assertEqual(self.inside(
            "for p in dashboard dashboard/host .git scripts dashboard/.git; do "
            "mv -T $p $p.moved 2>/dev/null && mv -T $p.moved $p && echo $p; done"), [], "moved")

    def test_drafts_do_not_reach_the_host(self):
        probes = [f"{folder}/agentbox-test-{self.tool}" for folder in
                  [*DRAFTS, "security-watch-agent/.venv", "security-watch-agent/.state"]]
        names = " ".join(probes)
        try:
            self.assertEqual(self.inside(f"for p in {names}; do echo $p > $p; cat $p; done"),
                             probes)
            self.assertEqual([p for p in probes if Path("/opt/stacks", p).exists()], [])
        finally:
            self.inside(f"rm -f {names}")

    def test_every_repository_is_protected(self):
        repositories = [str(p) for root in ("/opt/stacks", Path.home() / "projects")
                        for p in agentbox.repositories(root)]
        self.assertGreater(len(repositories), 10)
        self.assertEqual(self.inside("for g in " + " ".join(repositories) + "; do for f in "
                                     "config hooks; do [ -w $g/$f ] && echo $g/$f; "
                                     "done; done"), [], "writable")

    def test_docker_leaves_input_alone(self):
        self.assertEqual(self.inside(
            "printf 'a\\nb\\n' | while read x; do echo $x; docker ps -q >/dev/null 2>&1; done"),
            ["a", "b"])

    def test_only_listed_secrets(self):
        shown = set(self.inside("ls -1 /opt/secrets"))
        text = (BOX.parent / "agentbox.toml").read_text()
        self.assertTrue(shown)
        self.assertEqual([s for s in shown if f'"/opt/secrets/{s}"' not in text], [])

    def test_no_power_and_no_queues(self):
        self.assertEqual(self.inside("ls -A ~/.homelab-ctrl/desktop-spool"), [])
        self.assertEqual(self.inside("sudo -n true 2>/dev/null && echo root"), [])
        self.assertEqual(self.inside("ssh -o BatchMode=yes -o ConnectTimeout=3 localhost echo in "
                                     "2>/dev/null"), [])

    def test_mounted_files_cannot_be_replaced(self):
        # Moves the real file, so it goes straight back if that works after all.
        self.assertEqual(self.inside("[ -w entrypoint.sh ] && echo writable; "
                                     "mv entrypoint.sh x-moved 2>/dev/null && echo moved && "
                                     "mv x-moved entrypoint.sh"), ["writable"])

    def test_eval_can_start_its_agent(self):
        self.assertEqual(self.inside("test -x ~/.opencode/bin/opencode && echo yes"), ["yes"])

    def test_agents_own_tools(self):
        self.assertEqual(self.inside("command -v docker git-ssh; echo $AGENTBOX")[-1], self.tool)


class Start(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.git = Path(folder.name).resolve() / "app/.git"
        self.git.parent.mkdir()
        self.config("init", "-q")

    def config(self, *arguments):
        subprocess.run(["git", "-C", self.git.parent, *arguments], check=True,
                       capture_output=True)

    def test_git_folders_are_left_alone(self):
        (self.git / "hooks").rename(self.git / "old")
        before = sorted(self.git.rglob("*"))
        self.assertEqual(list(agentbox.protect_repository(self.git)), [self.git / "config"])
        self.assertEqual(sorted(self.git.rglob("*")), before)

    def test_hooks_elsewhere_are_protected(self):
        (self.git.parent / ".githooks").mkdir()
        self.config("config", "core.hooksPath", ".githooks")
        self.assertIn(self.git.parent / ".githooks", list(agentbox.protect_repository(self.git)))

    def test_own_server_goes_before_the_text(self):
        for given, wanted in [
                (["run", "--", "a"], ["run", "--standalone", "--", "a"]),
                (["run", "a"], ["run", "a", "--standalone"]),
                (["run", "--", "--server"], ["run", "--standalone", "--", "--server"]),
                (["--server", "x"], ["--server", "x"]), (["serve"], ["serve"])]:
            with mock.patch.object(agentbox, "sandbox", return_value=[]), \
                    mock.patch.object(agentbox, "limits", return_value=[]), \
                    mock.patch.object(agentbox.os, "execvpe") as run:
                settings = tomllib.loads(agentbox.CONFIG.read_text())
                agentbox.start(settings, "opencode", given)
            self.assertEqual(run.call_args[0][1][2:], wanted)

    def test_remote_control_is_named_after_the_folder(self):
        settings = tomllib.loads(agentbox.CONFIG.read_text())
        for folder, given, wanted in [
                ("/opt/stacks", ["rc"], ["rc", "--name", "stacks"]),
                ("/opt/stacks/strata/eval", ["remote-control", "--spawn", "worktree"],
                 ["remote-control", "--name", "stacks/strata/eval", "--spawn", "worktree"]),
                ("/opt/stacks", ["rc", "--name", "x"], ["rc", "--name", "x"]),
                ("/opt/stacks", ["rc", "--continue"], ["rc", "--continue"]),
                ("/opt/stacks", ["-p", "rc"], ["-p", "rc"])]:
            with mock.patch.object(agentbox.Path, "cwd", return_value=Path(folder)), \
                    mock.patch.object(agentbox, "sandbox", return_value=[]), \
                    mock.patch.object(agentbox, "sync_claude"), \
                    mock.patch.object(agentbox, "limits", return_value=[]), \
                    mock.patch.object(agentbox.os, "execvpe") as run:
                agentbox.start(settings, "claude", given)
            self.assertEqual(run.call_args[0][1][2:], wanted)


class ClaudeBox(Box):
    tool = "claude"

    def test_does_not_see_opencode(self):
        self.assertEqual(self.inside("ls -d ~/.local/share/opencode ~/.config/opencode "
                                     "2>/dev/null"), [])


if __name__ == "__main__":
    unittest.main()
