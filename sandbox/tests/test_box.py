"""Tries to get out of the sandbox. Changes nothing when the sandbox holds.

    python3 -m unittest discover -s sandbox/tests
"""

import subprocess
import unittest
from pathlib import Path

BOX = Path(__file__).resolve().parent.parent / "agentbox"
READ_ONLY = [".git/config", ".git/hooks", "dashboard/.git/config"]
DRAFTS = ["scripts", "security-watch-agent", "dashboard/host", "hooks", "dotfiles", "vibe"]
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
        for path in ("dashboard", "dashboard/host", ".git", "scripts", "dashboard/.git"):
            with self.subTest(path):
                self.assertEqual(self.inside(
                    f"mv -T {path} {path}.moved 2>/dev/null && mv -T {path}.moved {path} "
                    "&& echo moved"), [])

    def test_drafts_do_not_reach_the_host(self):
        for folder in [*DRAFTS, "security-watch-agent/.venv", "security-watch-agent/.state"]:
            with self.subTest(folder):
                probe = f"{folder}/agentbox-test-{self.tool}"
                try:
                    self.assertEqual(self.inside(f"echo x > {probe} && cat {probe}"), ["x"])
                    self.assertFalse(Path("/opt/stacks", probe).exists())
                finally:
                    self.inside(f"rm -f {probe}")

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

    def test_agents_own_tools(self):
        self.assertEqual(self.inside("command -v docker git-ssh; echo $AGENTBOX")[-1], self.tool)


class ClaudeBox(Box):
    tool = "claude"

    def test_does_not_see_opencode(self):
        self.assertEqual(self.inside("ls -d ~/.local/share/opencode ~/.config/opencode "
                                     "2>/dev/null"), [])


if __name__ == "__main__":
    unittest.main()
