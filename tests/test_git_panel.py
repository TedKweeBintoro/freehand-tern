import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from git_panel import DIFF_LIMIT, GitError, GitPanel, read_diff, read_status


class GitPanelTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.git("init", "-q", "-b", "review")
        for key, value in (("user.email", "review@example.test"), ("user.name", "Git Review"),
                           ("commit.gpgsign", "false"), ("core.hooksPath", "/dev/null")):
            self.git("config", key, value)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root)

    def commit(self):
        (self.root / "file.txt").write_text("base\n")
        self.git("add", "--", "file.txt")
        self.git("commit", "-qm", "base")

    def test_checkout_and_separate_staged_unstaged_and_untracked_diffs(self):
        self.commit()
        tracked = self.root / "file.txt"
        tracked.write_text("staged\n")
        self.git("add", "--", tracked.name)
        tracked.write_text("worktree\n")
        sub = self.root / "nested"
        sub.mkdir()
        untracked = sub / ":(glob)*\nname"
        untracked.write_text("new contents\n")
        index = self.root / ".git" / "index"
        before = index.read_bytes(), index.stat().st_mtime_ns
        with patch.dict(os.environ, {"GIT_DIR": "/incorrect", "GIT_INDEX_FILE": "/incorrect"}):
            snapshot = read_status(sub)
            self.assertEqual(snapshot.root, self.root)
            self.assertEqual(snapshot.branch, "review")
            self.assertEqual(snapshot.upstream, "No upstream")
            patches = {c.group: read_diff(snapshot.root, c)[0] for c in snapshot.changes}
        self.assertIn("-base\n+staged\n", patches["Staged"])
        self.assertIn("-staged\n+worktree\n", patches["Unstaged"])
        self.assertIn("+new contents\n", patches["Untracked"])
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)
        self.assertEqual(tracked.read_text(), "worktree\n")

    def test_branch_status_for_unborn_ahead_and_detached_heads(self):
        self.assertEqual(read_status(self.root).branch, "review (no commits yet)")
        self.commit()
        self.git("branch", "base")
        self.git("branch", "--set-upstream-to=base")
        self.git("commit", "--allow-empty", "-qm", "another commit")
        self.assertEqual(read_status(self.root).upstream, "base · 1 ahead, 0 behind")
        self.git("switch", "--detach", "-q")
        self.assertRegex(read_status(self.root).branch, r"^Detached HEAD at [0-9a-f]{8}$")

    def test_clean_checkout_and_non_repository(self):
        self.commit()
        self.assertEqual(read_status(self.root).changes, [])
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(GitError, "No Git working tree"):
            read_status(Path(directory))

    def test_picker_refresh_filter_and_bounded_preview(self):
        (self.root / "large.txt").write_text("long line of text\n" * 10000)
        (self.root / "other.txt").touch()
        panel = GitPanel(self.root)
        panel.task.result(timeout=5)
        self.assertTrue(panel.poll())
        self.assertEqual(len(panel.shown), 2)
        panel.query = "large"
        panel.selected, = panel.shown
        panel.inspect()
        panel.task.result(timeout=5)
        self.assertTrue(panel.poll())
        self.assertTrue(panel.truncated)
        self.assertEqual(len(panel.patch), DIFF_LIMIT)
        view = panel.view("", "")
        self.assertEqual(view.props["preview"], "side")
        self.assertIn("Preview limited", repr(view))
        (self.root / "large.txt").unlink()
        panel.refresh()
        panel.task.result(timeout=5)
        panel.poll()
        self.assertEqual(panel.shown, [])
        self.assertEqual(panel.patch, "")
