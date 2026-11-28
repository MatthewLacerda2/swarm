"""`tools/house_lint.py`: which files a scan reads, and how it reads them."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from tools import house_lint

BIG = "\n".join(f"x{i} = {i}" for i in range(house_lint.MAX_FILE_LINES + 1)) + "\n"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class InAGitWorkTree(unittest.TestCase):
    """Ruff skips what .gitignore names, and CI never sees it: neither does this."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        git(self.root, "init", "--quiet")
        (self.root / ".gitignore").write_text("*.local.py\nruns/\n.claude/worktrees/\n")
        (self.root / "ok.py").write_text("x = 1\n")
        git(self.root, "add", "ok.py")

    def test_gitignored_files_are_not_judged(self) -> None:
        (self.root / "scratch.local.py").write_text(BIG)
        (self.root / "runs" / "work").mkdir(parents=True)
        (self.root / "runs" / "work" / "agent.py").write_text(BIG)
        self.assertEqual(house_lint.scan(self.root), [])

    def test_a_worktree_inside_the_checkout_is_not_judged(self) -> None:
        # Worktrees live in the main checkout, gitignored: a walk of the folder
        # would judge every one of them from the main checkout.
        worktree = self.root / ".claude" / "worktrees" / "feature"
        (worktree / "taskswarm").mkdir(parents=True)
        (worktree / ".git").write_text("gitdir: elsewhere\n")
        (worktree / "taskswarm" / "big.py").write_text(BIG)
        self.assertEqual(house_lint.scan(self.root), [])
        self.assertEqual(len(house_lint.scan(worktree)), 1, "a walk would have judged it")

    def test_an_untracked_file_git_would_commit_is_judged(self) -> None:
        (self.root / "new.py").write_text(BIG)
        findings = house_lint.scan(self.root)
        self.assertEqual(len(findings), 1)
        self.assertIn("new.py: file has", findings[0])

    def test_a_tracked_file_deleted_from_disk_is_not_read(self) -> None:
        (self.root / "gone.py").write_text("x = 1\n")
        git(self.root, "add", "gone.py")
        (self.root / "gone.py").unlink()
        self.assertEqual(house_lint.scan(self.root), [])

    def test_a_scan_of_a_folder_inside_the_work_tree_reads_only_that_folder(self) -> None:
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_x.py").write_text("def test_ok():\n    assert True\n")
        (self.root / "big.py").write_text(BIG)
        self.assertEqual(house_lint.scan(self.root / "tests"), [])


class Encodings(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_a_byte_order_mark_is_not_a_syntax_error(self) -> None:
        (self.root / "bom.py").write_bytes("﻿x = 1  # é\n".encode())
        self.assertEqual(house_lint.scan(self.root), [])

    def test_a_file_that_is_not_utf8_is_a_finding_that_names_it(self) -> None:
        (self.root / "latin.py").write_bytes("x = 'caf\xe9'\n".encode("latin-1"))
        (self.root / "ok.py").write_text("x = 1\n")
        findings = house_lint.scan(self.root)
        self.assertEqual(len(findings), 1)
        self.assertIn("latin.py: not UTF-8", findings[0])
        self.assertIn("save it as UTF-8", findings[0])


if __name__ == "__main__":
    unittest.main()
