"""Drafts: what reaches the host, and that links in a draft lead nowhere.

    python3 -m unittest discover -s sandbox/tests
"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import drafts  # noqa: E402


class Drafts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(os.path.realpath(folder.name))
        self.real = self.root / "work/scripts"
        (self.real / "sub").mkdir(parents=True)
        (self.real / "run.sh").write_text("one\ntwo\n")
        (self.real / "run.sh").chmod(0o755)
        (self.real / "sub/b").write_text("b\n")
        (self.root / "secret").write_text("secret\n")
        for name in ("STATE", "DRAFTS"):
            patch = mock.patch.object(drafts, name, self.root / name)
            patch.start()
            self.addCleanup(patch.stop)
        self.settings = {"common": {"write": [str(self.root / "work")], "layers": [".venv"],
                                    "drafts": [str(self.real)]}}
        self.draft = self.sync().draft

    def sync(self):
        return drafts.folders(self.settings)[0].sync()

    def approve(self, *answers):
        output = io.StringIO()
        with mock.patch("builtins.input", side_effect=answers), \
                contextlib.redirect_stdout(output):
            drafts.approve(self.sync())
        return output.getvalue()

    def test_starts_as_a_copy(self):
        self.assertEqual((self.draft / "run.sh").read_text(), "one\ntwo\n")
        self.assertTrue(os.access(self.draft / "run.sh", os.X_OK))
        self.assertFalse(os.access(self.draft / "sub/b", os.X_OK))
        self.assertIsNone(drafts.summary(self.sync()))

    def test_approve(self):
        (self.draft / "run.sh").write_text("one\nthree\n")
        (self.draft / "new/deep").mkdir(parents=True)
        (self.draft / "new/deep/c").write_text("c\n")
        (self.draft / "sub/b").unlink()
        self.sync()
        self.assertEqual((self.real / "run.sh").read_text(), "one\ntwo\n")
        self.approve("n")
        self.assertEqual((self.real / "run.sh").read_text(), "one\ntwo\n")
        shown = self.approve("y")
        self.assertIn("+three", shown)
        self.assertEqual((self.real / "run.sh").read_text(), "one\nthree\n")
        self.assertEqual((self.real / "run.sh").stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.real / "new/deep/c").read_text(), "c\n")
        self.assertFalse((self.real / "sub").exists())
        self.assertIsNone(drafts.summary(self.sync()))

    def test_drop(self):
        (self.draft / "run.sh").write_text("bad\n")
        (self.draft / "extra").write_text("x\n")
        self.approve("d")
        self.assertEqual((self.draft / "run.sh").read_text(), "one\ntwo\n")
        self.assertFalse((self.draft / "extra").exists())

    def test_owner_changes_follow(self):
        (self.draft / "run.sh").write_text("agent\n")
        (self.real / "sub/b").write_text("owner\n")
        (self.real / "d").write_text("d\n")
        folder = self.sync()
        self.assertEqual((self.draft / "sub/b").read_text(), "owner\n")
        self.assertEqual((self.draft / "d").read_text(), "d\n")
        self.assertEqual((folder.changed, folder.both), (["run.sh"], []))
        (self.real / "d").unlink()
        self.sync()
        self.assertFalse((self.draft / "d").exists())

    def test_both_changed(self):
        for answer, winner in ("n", None), ("m", "owner"), ("a", "agent"):
            with self.subTest(answer):
                (self.draft / "run.sh").write_text(f"agent {answer}\n")
                (self.real / "run.sh").write_text(f"owner {answer}\n")
                self.approve(answer)
                self.assertEqual((self.real / "run.sh").read_text(),
                                 f"{winner or 'owner'} {answer}\n")
                self.assertEqual((self.draft / "run.sh").read_text(),
                                 f"{winner or 'agent'} {answer}\n")

    def test_only_what_was_shown_is_taken(self):
        (self.draft / "run.sh").write_text("shown\n")
        folder = self.sync()
        (self.draft / "run.sh").write_text("swapped\n")
        folder.settle(folder.changed, True)
        self.assertEqual((self.real / "run.sh").read_text(), "shown\n")
        self.assertEqual(self.sync().changed, ["run.sh"])

    def test_owner_edit_during_the_question_wins(self):
        (self.draft / "run.sh").write_text("agent\n")
        folder = self.sync()
        (self.real / "run.sh").write_text("owner\n")
        with contextlib.redirect_stdout(io.StringIO()):
            folder.settle(folder.changed, True)
        self.assertEqual((self.real / "run.sh").read_text(), "owner\n")

    def test_links_lead_nowhere(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.draft / "leak").symlink_to(self.root / "secret")
        (self.draft / "leaks").symlink_to(self.root)
        self.assertEqual(self.sync().left, ["leak", "leaks"])
        # The owner's edit must not be written through a link either.
        (self.draft / "sub/b").unlink()
        (self.draft / "sub").rmdir()
        (self.draft / "sub").symlink_to(outside)
        (self.real / "sub/new").write_text("new\n")
        self.sync()
        self.assertEqual(list(outside.iterdir()), [])
        (self.draft / "run.sh").unlink()
        (self.draft / "run.sh").symlink_to(self.root / "secret")
        self.approve("d", "n", "n", "n")
        self.assertEqual((self.root / "secret").read_text(), "secret\n")

    def test_git_settings_and_layers_stay_behind(self):
        for name in ".git", ".venv", "__pycache__":
            (self.draft / name).mkdir()
            (self.draft / name / "config").write_text("x\n")
        (self.draft / "sub/.git").write_text("gitdir: /elsewhere\n")
        folder = self.sync()
        self.assertEqual(folder.changed, [])
        self.assertIn("sub/.git", folder.left)

    def test_nothing_hides_in_the_output(self):
        (self.draft / "run.sh").write_text("one\nrm x\r\x1b[2Kfine\u202e\ntwo\n")
        shown = self.approve("n")
        self.assertIn(r"rm x\r\x1b[2Kfine\u202e", shown)

    def test_too_large_a_draft_can_be_dropped(self):
        (self.draft / "big").write_bytes(b"x" * 3000)
        with mock.patch.object(drafts, "MAX_TOTAL", 2000):
            folder = drafts.folders(self.settings)[0]
            with self.assertRaises(drafts.Problem) as caught:
                folder.sync()
            with mock.patch("builtins.input", return_value="y"), \
                    contextlib.redirect_stdout(io.StringIO()):
                drafts.discard(folder, caught.exception)
        self.assertIsNone(drafts.summary(self.sync()))
        self.assertTrue((self.real / "run.sh").exists())

    def test_failed_fresh_copy_deletes_nothing(self):
        with mock.patch.object(drafts, "MAX_TOTAL", 3), \
                mock.patch("builtins.input", return_value="y"), \
                contextlib.redirect_stdout(io.StringIO()):
            drafts.discard(drafts.folders(self.settings)[0], "too large")
        self.assertIsNone(drafts.summary(self.sync()))
        self.assertEqual((self.draft / "run.sh").read_text(), "one\ntwo\n")

    def test_lost_draft_deletes_nothing(self):
        import shutil
        shutil.rmtree(self.draft)
        self.assertIsNone(drafts.summary(self.sync()))
        self.assertTrue((self.real / "run.sh").exists())


if __name__ == "__main__":
    unittest.main()
