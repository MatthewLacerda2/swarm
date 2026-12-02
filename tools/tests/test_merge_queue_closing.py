"""`tools/merge_queue/closing.py`: what a description closes, and whether it may."""

from __future__ import annotations

import unittest

from tools.merge_queue import closing

REPO = "owner/name"


def issue(state: str = "open", *labels: str, pull: bool = False) -> dict:
    found = {"state": state, "labels": [{"name": label} for label in labels]}
    return {**found, "pull_request": {}} if pull else found


class WhatItCloses(unittest.TestCase):
    def test_every_keyword_form_github_honours(self) -> None:
        body = "Closes #1, fixes #2. Resolved: #3\nclose owner/name#4 and fix https://github.com/owner/name/issues/5"
        self.assertEqual(closing.closes(body, REPO), [1, 2, 3, 4, 5])

    def test_another_repositorys_issue_is_not_this_ones(self) -> None:
        self.assertEqual(closing.closes("Closes other/repo#7, fixes #8", REPO), [8])

    def test_a_mention_is_not_a_close(self) -> None:
        self.assertEqual(closing.closes("refs #3; see #4; blocked by #5", REPO), [])


class WhatTheMergeCloses(unittest.TestCase):
    PULL = {"number": 9, "title": "t", "body": "", "branch": "fix/x", "head_repo": REPO}

    def test_the_description_the_title_and_the_commits_each_close(self) -> None:
        pull = {**self.PULL, "body": "Closes #1", "title": "Fix #2: it broke"}
        found = closing.closed(pull, closing.DEFAULT_SETTINGS, ["Resolves #3", "Fixes #1"], REPO)
        self.assertEqual(found, ([1, 2, 3], frozenset({3})))

    def test_the_title_closes_only_where_the_merge_commit_carries_it(self) -> None:
        pull = {**self.PULL, "title": "Fix #2: it broke"}
        self.assertEqual(closing.closed(pull, ("MERGE_MESSAGE", "BLANK"), [], REPO)[0], [])

    def test_what_a_fix_owes_a_test_for_counts_the_title_whatever_the_settings(self) -> None:
        # CI's read-only token is not shown the settings, so the job and the
        # queue both read without them; never less than what the merge closes.
        pull = {**self.PULL, "title": "Fix #2: it broke"}
        self.assertEqual(closing.owing(pull, ["Fixes #3"], REPO), [2, 3])
        for title in ("MERGE_MESSAGE", "PR_TITLE"):
            for message in ("PR_TITLE", "PR_BODY", "BLANK"):
                closes = closing.closed(pull, (title, message), [], REPO)[0]
                self.assertLessEqual(set(closes), set(closing.owing(pull, [], REPO)))

    def test_settings_github_does_not_show_are_its_defaults(self) -> None:
        self.assertEqual(closing.settings({}), closing.DEFAULT_SETTINGS)
        shown = {"merge_commit_title": "PR_TITLE", "merge_commit_message": "BLANK"}
        self.assertEqual(closing.settings(shown), ("PR_TITLE", "BLANK"))


class MayItClose(unittest.TestCase):
    def test_a_startable_open_issue_may_be_closed(self) -> None:
        self.assertEqual(closing.refusal({1: issue("open", "feat")}), [])

    def test_a_stage_label_refuses(self) -> None:
        for stage in closing.STAGES:
            lines = closing.refusal({1: issue("open", stage)})
            self.assertEqual(lines[0], f"it closes #1, which is labelled `{stage}`.")

    def test_a_pull_request_or_a_closed_issue_refuses(self) -> None:
        self.assertIn("pull request", closing.refusal({2: issue(pull=True)})[0])
        self.assertIn("already closed", closing.refusal({3: issue("closed")})[0])


class ABranchNamedForAnIssue(unittest.TestCase):
    def test_its_number_is_read_with_or_without_a_prefix(self) -> None:
        self.assertEqual(closing.issue_of("47-merge-queue"), 47)
        self.assertEqual(closing.issue_of("feat/47-merge-queue"), 47)
        self.assertIsNone(closing.issue_of("feat/merge-queue"))
        self.assertIsNone(closing.issue_of("feat/v2"))

    def test_the_description_closes_or_refers_to_it(self) -> None:
        self.assertEqual(closing.unnamed("feat/47-q", "Closes #47", REPO), [])
        self.assertEqual(closing.unnamed("feat/47-q", "Leaves it open: refs #47", REPO), [])
        self.assertIn("#47", closing.unnamed("feat/47-q", "Closes #470", REPO)[0])
        self.assertEqual(closing.unnamed("feat/q", "", REPO), [])

    def test_its_advice_does_not_promise_that_an_edit_needs_no_run(self) -> None:
        # An edit that makes a test owed gets a fresh `regression` verdict.
        advice = closing.unnamed("feat/47-q", "", REPO)[1]
        self.assertNotIn("no new run", advice)
        self.assertIn("re-runs the `regression` job", advice)

    def test_every_spelling_closes_reads_names_it_too(self) -> None:
        for body in ("Closes owner/name#47", "refs https://github.com/owner/name/issues/47"):
            self.assertEqual(closing.unnamed("feat/47-q", body, REPO), [], body)
        self.assertNotEqual(closing.unnamed("feat/47-q", "Closes other/repo#47", REPO), [])

    def test_a_commit_message_that_closes_is_named_as_one(self) -> None:
        lines = closing.refusal({5: issue("open", "planning")}, frozenset({5}))
        self.assertEqual(lines[0], "a commit message closes #5, which is labelled `planning`.")
        self.assertIn("rewording the commit", lines[-1])


if __name__ == "__main__":
    unittest.main()
