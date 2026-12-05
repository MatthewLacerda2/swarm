"""`tools/merge_queue/aftermath.py`'s guards that need no repository: the
branch goes only after GitHub says merged, never a fork's, and only at the
head that merged (`test_merge_queue_repo.py` holds the lease against real git)."""

from __future__ import annotations

import unittest
from unittest import mock

from tools.merge_queue import aftermath, talk
from tools.tests.queue_world import FakeHub
from tools.tests.queue_world import pull_request as pr


class Cleanup(unittest.TestCase):
    def setUp(self) -> None:
        self.hub = FakeHub()
        # FakeHub answers what GitHub would, without being one.
        self.after = aftermath.Aftermath(self.hub, "/nowhere", dry=False)  # ty: ignore[invalid-argument-type]
        self.after.worktrees = lambda pull: []
        self.after.delete_branch = self.delete_branch
        self.deleted: list[tuple[str, str]] = []
        self.enterContext(mock.patch.object(aftermath.time, "sleep"))

    def delete_branch(self, name: str, head: str) -> str:
        self.deleted.append((name, head))
        if name == "refused":
            raise talk.AuthFailed("HTTP 403: Resource not accessible by integration")
        return f"remote branch `{name}` deleted."

    def test_nothing_is_deleted_until_github_says_merged(self) -> None:
        settled, lines = self.after.run(pr(1))
        self.assertFalse(settled)
        self.assertEqual(self.deleted, [])
        self.hub.merges.append(1)
        self.assertTrue(self.after.run(pr(1))[0])
        self.assertEqual(self.deleted, [("feat/x1", pr(1)["head"])])  # at the merged head

    def test_a_forks_branch_is_never_deleted(self) -> None:
        self.hub.merges.append(1)
        _, lines = self.after.run(pr(1, head_repo="someone/r"))
        self.assertEqual(self.deleted, [])
        self.assertIn("fork", lines[0])

    def test_a_refused_deletion_is_said_and_stops_nothing(self) -> None:
        self.hub.merges.append(1)
        settled, lines = self.after.run(pr(1, branch="refused"))
        self.assertTrue(settled)
        self.assertIn("left undone", lines[0])

    def test_a_branch_whose_merged_head_is_not_known_is_left(self) -> None:
        self.hub.merges.append(1)
        _, lines = self.after.run(pr(1, head=None))  # remembered by an older queue
        self.assertEqual(self.deleted, [])
        self.assertIn("the head that merged is not known", lines[0])
        self.assertIn("`git push origin --delete feat/x1`", lines[0])  # what a person can do

    def test_a_dry_run_says_which_head_it_would_delete_at(self) -> None:
        # FakeHub answers what GitHub would, without being one.
        dry = aftermath.Aftermath(self.hub, "/nowhere", dry=True)  # ty: ignore[invalid-argument-type]
        dry.worktrees = lambda pull: []
        line = dry.run(pr(1))[1][0]
        self.assertEqual(
            line,
            f"would delete the remote branch `feat/x1` while it points at {pr(1)['head'][:7]}.",
        )


if __name__ == "__main__":
    unittest.main()
