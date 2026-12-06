"""A bare `origin` and a clone of it in a temporary directory, for the suites
that run the merge queue against real git: no network, and no git config from
this machine (`GIT_CONFIG_GLOBAL`, `GIT_CONFIG_NOSYSTEM`): a test sets the
config it means to test against."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools.merge_queue import repo


def git(cwd: Path, *args: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", *who, *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


class GitWorld(unittest.TestCase):
    """`origin` with one commit on `main`; `work`, its clone, and `clone`, the queue's view of it."""

    def setUp(self) -> None:
        hermetic = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self.enterContext(mock.patch.dict(os.environ, hermetic))
        place = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.origin, self.work = place / "origin.git", place / "work"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.work)], check=True)
        git(self.work, "remote", "add", "origin", str(self.origin))
        self.commit("a.txt", "one\ntwo\nthree\n", "base")
        git(self.work, "push", "-q", "origin", "HEAD:main")
        git(self.work, "fetch", "-q", "origin")
        self.clone = repo.Clone(str(self.work))

    def commit(self, name: str, text: str, message: str) -> str:
        (self.work / name).parent.mkdir(parents=True, exist_ok=True)
        (self.work / name).write_text(text)
        git(self.work, "add", name)
        git(self.work, "commit", "-q", "-m", message)
        return git(self.work, "rev-parse", "HEAD")

    def branch(self, name: str, file: str, text: str) -> str:
        git(self.work, "checkout", "-q", "-b", name, "origin/main")
        head = self.commit(file, text, name)
        git(self.work, "push", "-q", "origin", f"HEAD:{name}")
        git(self.work, "checkout", "-q", "--detach", "origin/main")
        return head

    def advance_main(self, file: str, text: str) -> str:
        git(self.work, "checkout", "-q", "--detach", "origin/main")
        sha = self.commit(file, text, "main moves")
        git(self.work, "push", "-q", "origin", "HEAD:main")
        return sha
