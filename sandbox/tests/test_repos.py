"""Git settings that run programs are found, ordinary ones are not reported.

    python3 -m unittest discover -s sandbox/tests
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import repos  # noqa: E402


class Repositories(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(os.path.realpath(folder.name))
        self.repo = self.root / "a/b/c/d/e/data/app"
        self.repo.mkdir(parents=True)
        self.git("init", "-q")
        self.git("remote", "add", "origin", "git@github.com:a/b.git")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "-c",
                 "core.hooksPath=/dev/null", "commit", "-q", "--allow-empty", "-m", "a")
        self.settings = {"common": {"write": [str(self.root)], "drafts": [str(self.repo / "ok")]}}
        patch = mock.patch.object(repos, "RECORD", self.root / "record.json")
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, *arguments):
        subprocess.run(["git", "-C", self.repo, *arguments], check=True, capture_output=True)

    def found(self):
        return repos.waiting(self.settings).get(str(self.repo), [])

    def test_ordinary_repository(self):
        self.git("worktree", "add", "-q", str(self.root / "tree"), "-b", "x")
        self.git("config", "core.hooksPath", "ok")
        self.assertEqual(repos.waiting(self.settings), {})

    def test_settings(self):
        for key, value in [("core.fsmonitor", "./run"), ("core.hooksPath", "other"),
                           ("include.path", "../x"), ("filter.x.clean", "./run"),
                           ("extensions.worktreeConfig", "true"), ("alias.st", "!./run")]:
            with self.subTest(key):
                self.git("config", key, value)
                self.assertEqual(len(self.found()), 1)
                self.git("config", "--unset", key)
        self.assertEqual(self.found(), [])

    def test_hooks_and_redirects(self):
        hook = self.repo / ".git/hooks/post-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("one")
        first = self.found()
        self.assertIn("hook post-commit", first[0])
        repos.trust({str(self.repo): first})
        self.assertEqual(self.found(), [])
        hook.write_text("two")  # trust is for what was seen, not for the name
        self.assertEqual(len(self.found()), 1)
        hook.unlink()
        (self.repo / ".git/commondir").write_text("/elsewhere\n")
        self.assertEqual(self.found(), ["takes its settings from /elsewhere"])
        (self.repo / ".git/commondir").write_text(".\n")
        self.assertEqual(self.found(), [])
        self.git("status")

    def test_worktree_of_a_hidden_repository(self):
        hidden = self.root / "x/node_modules/r"
        hidden.mkdir(parents=True)
        self.repo.rename(hidden / "app")
        self.repo = hidden / "app"
        self.git("config", "core.fsmonitor", "./run")
        self.git("worktree", "add", "-q", str(self.root / "tree"), "-b", "x")
        self.assertEqual(repos.waiting(self.settings),
                         {str(self.root / "tree"): ["setting core.fsmonitor = ./run"]})

    def test_hooks_elsewhere(self):
        folder = self.repo / ".githooks"
        folder.mkdir()
        self.git("config", "core.hooksPath", ".githooks")
        repos.trust({str(self.repo): self.found()})
        self.assertEqual(self.found(), [])
        (folder / "pre-commit").write_text("x")
        self.assertIn("pre-commit", self.found()[0])

    def test_unreadable_repository(self):
        hooks = self.repo / ".git/hooks"
        hooks.mkdir(exist_ok=True)
        hooks.chmod(0)
        self.addCleanup(hooks.chmod, 0o755)
        self.assertIn("cannot be read", self.found()[0])

    def test_git_file(self):
        (self.root / "evil").mkdir()
        (self.root / "evil/config").write_text("[core]\nfsmonitor = ./run\n")
        (self.root / "sub").mkdir()
        (self.root / "sub/.git").write_text(f"gitdir: {self.root}/evil\n")
        self.assertEqual(repos.waiting(self.settings),
                         {str(self.root / "sub"): ["setting core.fsmonitor = ./run"]})


if __name__ == "__main__":
    unittest.main()
