"""The `regression` verdict a merge rests on (`tools/merge_queue/owed.py`): a
pull request whose head was judged for another reading of what it closes gets
the job re-run and waits for it; one judged for this reading merges."""

from __future__ import annotations

import contextlib
import io
import unittest
from datetime import UTC, datetime, timedelta

from tools.merge_queue import owed
from tools.merge_queue.state import Memory
from tools.regression_owed import READING, UNREAD, reading
from tools.tests.queue_world import FakeClone, FakeHub, check_run, make_queue
from tools.tests.queue_world import pull_request as pr

FIX = {"number": 12, "state": "open", "labels": [{"name": "fix"}]}
FEAT = {"number": 12, "state": "open", "labels": [{"name": "feat"}]}
OWES = reading([12], "")
NOW = datetime(2026, 11, 1, tzinfo=UTC)


def judged(
    run_id: int, said: str | None = None, conclusion="success", status="completed", **fields
) -> dict:
    """A `regression` check run, and the notice it left (none when `said` is None)."""
    found = check_run(conclusion, status, run_id=run_id, name="regression")
    return {**found, **fields, "notice": [{"title": READING, "message": said}] if said else []}


class Queue(unittest.TestCase):
    def setUp(self) -> None:
        self.hub, self.clone = FakeHub(), FakeClone()
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.queue = make_queue(self.hub, self.clone)

    def ran(self, pull: dict, *regression: dict) -> None:
        """CI on the head: these `regression` runs, then a green `CI ok` after them."""
        for run in regression:
            self.hub.notices[run["id"]] = run.pop("notice")
        last = max(run["id"] for run in regression)
        self.hub.runs[pull["head"]] = [*regression, check_run(run_id=last + 1)]
        self.hub.pulls[pull["number"]] = pull

    def test_a_head_that_moved_is_not_re_run(self) -> None:
        # A re-run of an old head would cancel the new head's run.
        pull = pr(1, body="Closes #12")
        self.hub.issues[12] = FIX
        self.ran(pull, judged(1, reading([], "")))
        self.hub.pulls[1] = {**pull, "head": "b" * 40}
        self.assertFalse(self.queue.sweep([pull]))
        self.assertEqual(self.hub.jobs_rerun, [])

    def test_a_red_head_is_handed_back_when_a_re_run_is_refused(self) -> None:
        pull = pr(1, body="Closes #12")
        self.hub.issues[12] = FIX
        self.ran(pull, judged(1, reading([], ""), conclusion="failure"))
        self.hub.runs[pull["head"]][-1]["conclusion"] = "failure"  # `CI ok`
        self.hub.rerun_refusal = "HTTP 403: the workflow is already running"
        self.queue.sweep([pull])
        self.assertIn("`CI ok` concluded failure", self.queue.handed[1])

    def test_a_settled_run_with_no_record_is_asked_about_once(self) -> None:
        pull = pr(1)  # owes nothing: merges on a run with no record
        self.ran(pull, judged(1))
        self.hub.runs[pull["head"]][-1]["conclusion"] = "failure"  # held, not merged
        for _ in range(3):
            self.queue.sweep([pull])
        self.assertEqual(self.hub.annotation_reads, 1)

    def test_closes_written_after_ci_went_green_re_runs_the_job(self) -> None:
        pull = pr(1, body="Closes #12")
        self.hub.issues[12] = FIX
        self.ran(pull, judged(1, reading([], "")))
        self.assertFalse(self.queue.sweep([pull]))
        self.assertFalse(self.queue.sweep([pull]))  # re-run once, then waited on
        self.assertEqual((self.hub.jobs_rerun, self.hub.merges), ([1], []))
        self.assertIn(1, self.queue.in_line)
        self.ran(pull, judged(1, reading([], "")), judged(3, OWES))
        self.assertTrue(self.queue.sweep([pull]))
        self.assertEqual(self.hub.merges, [1])

    def test_fix_put_on_the_issue_after_ci_ran_re_runs_the_job(self) -> None:
        pull = pr(1, body="Closes #12")
        self.hub.issues[12] = FEAT
        self.ran(pull, judged(1, reading([], "")))
        self.assertTrue(make_queue(self.hub, self.clone).sweep([pull]))  # nothing owed
        self.hub.merges, self.hub.issues[12] = [], FIX
        self.assertFalse(self.queue.sweep([pull]))
        self.assertEqual((self.hub.jobs_rerun, self.hub.merges), ([1], []))

    def test_a_title_or_a_commit_that_closes_a_fix_re_runs_the_job(self) -> None:
        self.hub.issues[12] = FIX
        titled, committed = pr(1, title="Fix #12: it broke"), pr(2)
        self.hub.messages[2] = ["Fixes #12"]
        self.ran(titled, judged(1, reading([], "")))
        self.ran(committed, judged(5, reading([], "")))
        self.assertFalse(self.queue.sweep([titled, committed]))
        self.assertEqual((sorted(self.hub.jobs_rerun), self.hub.merges), ([1, 5], []))

    def test_a_run_from_before_the_record_is_handed_back_not_re_run(self) -> None:
        # A re-run tests the same merge commit, so it could not record one either.
        pull = pr(1, body="Closes #12")
        self.hub.issues[12] = FIX
        self.ran(pull, judged(1))
        self.assertFalse(self.queue.sweep([pull]))
        self.assertEqual((self.hub.jobs_rerun, self.hub.merges), ([], []))
        self.assertIn(1, self.queue.handed)

    def test_a_record_read_before_it_landed_is_read_again(self) -> None:
        pull = pr(1, body="Closes #12")
        self.hub.issues[12] = FIX
        late = judged(1, OWES, completed_at=datetime.now(UTC).isoformat())
        self.ran(pull, late)
        self.hub.notices[1] = []  # not there yet on the first read
        self.assertFalse(self.queue.sweep([pull]))
        self.hub.notices[1] = [{"title": READING, "message": OWES}]
        self.hub.runs[pull["head"]][0]["completed_at"] = None
        self.assertTrue(self.queue.sweep([pull]))
        self.assertEqual(self.hub.jobs_rerun, [])

    def test_a_watch_restarted_mid_wait_does_not_ask_again(self) -> None:
        pull = pr(1, body="Closes #12")
        self.hub.issues[12] = FIX
        self.ran(pull, judged(1, reading([], "")))
        memory = Memory(None)
        make_queue(self.hub, self.clone, memory=memory).sweep([pull])
        make_queue(self.hub, self.clone, memory=memory).sweep([pull])  # after a reboot
        self.assertEqual(self.hub.jobs_rerun, [1])

    def test_settings_the_job_cannot_see_do_not_split_the_readings(self) -> None:
        # The job's token is not shown `BLANK`; both read the title all the same.
        self.hub.settings = ("MERGE_MESSAGE", "BLANK")
        pull = pr(1, title="Fix #12: it broke")
        self.hub.issues[12] = FIX
        self.ran(pull, judged(1, OWES))
        self.assertTrue(self.queue.sweep([pull]))
        self.assertEqual(self.hub.jobs_rerun, [])

    def test_a_verdict_for_this_reading_merges_without_a_re_run(self) -> None:
        pull = pr(1, body="Closes #12")
        self.hub.issues[12] = FIX
        self.ran(pull, judged(1, OWES))
        self.assertTrue(self.queue.sweep([pull]))
        self.assertEqual((self.hub.jobs_rerun, self.hub.merges), ([], [1]))

    def test_a_dry_run_says_it_would_re_run_and_does_not(self) -> None:
        pull = pr(1, body="Closes #12")
        self.hub.issues[12] = FIX
        self.ran(pull, judged(1, reading([], "")))
        queue = make_queue(self.hub, self.clone, dry_run=True)
        self.assertEqual(queue.assess(pull)[0], "pending")
        self.assertIn("would re-run", queue.assess(pull)[1][-1])
        self.assertEqual(self.hub.jobs_rerun, [])


class Stands(unittest.TestCase):
    def stands(self, runs, said, asked=None, red=False, now=OWES):
        return owed.stands(now, runs, said, asked, red, NOW)

    def test_the_same_reading_stands_once_its_run_passed(self) -> None:
        self.assertIsNone(self.stands([judged(1)], OWES))
        failed = self.stands([judged(1, conclusion="failure")], OWES)
        self.assertEqual(failed[0], owed.HAND)
        self.assertIsNone(self.stands([judged(1, conclusion="failure")], OWES, red=True))

    def test_nothing_owed_needs_no_reading(self) -> None:
        self.assertIsNone(self.stands([judged(1)], None, now=owed.NOTHING))
        self.assertIsNone(self.stands([], None, now=owed.NOTHING))

    def test_a_test_owed_with_no_regression_run_is_handed_back(self) -> None:
        self.assertEqual(self.stands([], None)[0], owed.HAND)

    def test_a_red_from_another_job_is_left_to_speak(self) -> None:
        self.assertIsNone(self.stands([judged(1)], owed.NOTHING, red=True))
        refused = judged(1, conclusion="failure")  # the job itself refused: an edit may pass it
        self.assertEqual(self.stands([refused], owed.NOTHING, red=True)[0], owed.RERUN)

    def test_a_re_run_is_waited_on_then_handed_back_if_it_still_disagrees(self) -> None:
        asked, none = owed.Asked(OWES, 1), owed.NOTHING
        self.assertEqual(self.stands([judged(1)], none, asked)[0], owed.WAIT)
        going = judged(2, status="in_progress")
        self.assertEqual(self.stands([judged(1), going], none, asked)[0], owed.WAIT)
        self.assertEqual(self.stands([judged(1), judged(2)], none, asked)[0], owed.HAND)
        moved = owed.Asked(owed.NOTHING, 1)  # asked for another reading: ask again
        self.assertEqual(self.stands([judged(1), judged(2)], none, moved)[0], owed.RERUN)

    def test_a_run_that_could_not_read_is_re_run_and_one_with_no_record_is_not(self) -> None:
        self.assertEqual(self.stands([judged(1)], UNREAD)[0], owed.RERUN)
        self.assertEqual(self.stands([judged(1)], None)[0], owed.HAND)
        # One that failed before `plan` printed (a runner's blip) is re-run once.
        failed = judged(1, conclusion="failure")
        self.assertEqual(self.stands([failed], None)[0], owed.RERUN)
        again = self.stands([failed, judged(2, conclusion="failure")], None, owed.Asked(OWES, 1))
        self.assertEqual(again[0], owed.HAND)

    def test_red_is_an_answer_while_regression_still_runs(self) -> None:
        going = judged(1, status="in_progress")
        self.assertIsNone(self.stands([going], None, red=True))
        self.assertEqual(self.stands([going], None)[0], owed.WAIT)

    def test_a_re_run_that_never_starts_is_handed_back(self) -> None:
        soon = owed.Asked(OWES, 1, NOW - timedelta(seconds=60))
        self.assertEqual(self.stands([judged(1)], owed.NOTHING, soon)[0], owed.WAIT)
        late = owed.Asked(OWES, 1, NOW - timedelta(seconds=owed.RERUN_STARTS_SECONDS + 1))
        self.assertEqual(self.stands([judged(1)], owed.NOTHING, late)[0], owed.HAND)

    def test_a_re_run_that_just_finished_waits_for_ci_ok(self) -> None:
        done = (NOW - timedelta(seconds=5)).isoformat()
        runs = [judged(1), judged(2, completed_at=done)]
        self.assertEqual(self.stands(runs, OWES)[0], owed.WAIT)

    def test_the_notice_is_read_by_its_title(self) -> None:
        notes = [{"title": "", "message": "runner"}, {"title": READING, "message": OWES}]
        self.assertEqual(owed.recorded(notes), OWES)
        self.assertIsNone(owed.recorded(notes[:1]))
        # The first is `plan`'s: a test's output printed later cannot replace it.
        printed = {"title": READING, "message": owed.NOTHING}
        self.assertEqual(owed.recorded([*notes, printed]), OWES)


if __name__ == "__main__":
    unittest.main()
