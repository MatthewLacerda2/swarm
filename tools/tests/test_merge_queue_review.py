"""`tools/merge_queue/review.py`: the `Independent review` record, the head it
vouches for, and the reviewer's verdict it carries."""

from __future__ import annotations

import unittest

from tools.merge_queue import review
from tools.merge_queue.review import Record

HEAD, OLD = "a" * 40, "b" * 40
CODERS = {"dev"}
CLEAR = "Verdict: does not block"
# When `main` first told the reviewer to give a verdict, and a time either side.
TOLD, BEFORE, AFTER = "2026-12-07T12:00:00+00:00", "2026-12-07T11:59:59Z", "2026-12-07T12:00:01Z"


def found(*bodies: str, login: str = "dev", posted: str = "") -> list[Record]:
    return review.records([(login, body, "OWNER", posted) for body in bodies], CODERS)


def named(*bodies: str, login: str = "dev") -> list[str]:
    return [record.head for record in found(*bodies, login=login)]


def verdict(body: str) -> str:
    return found(body)[0].verdict


def never() -> str | None:
    raise AssertionError("asked when `main` told the reviewer, for a record with a verdict")


class TheRecord(unittest.TestCase):
    def test_the_heading_alone_then_the_reviewed_head(self) -> None:
        for heading in ("## Independent review", "**Independent review**", "Independent review:"):
            self.assertEqual(named(f"{heading}\n\nReviewed head: {HEAD}\n- fixed"), [HEAD])
        self.assertEqual(
            named(f"## Independent review\n**Reviewed head:** `{HEAD.upper()}`"), [HEAD]
        )

    def test_a_short_note_after_the_heading_is_fine(self) -> None:
        for heading in ("## Independent review (second round)", "**Independent review (round 3)**"):
            self.assertEqual(named(f"{heading}\nReviewed head: {HEAD}"), [HEAD], heading)

    def test_a_sentence_starting_with_the_words_is_no_record(self) -> None:
        self.assertEqual(named(f"Independent review is pending\nReviewed head: {HEAD}"), [])

    def test_a_record_without_the_line_names_no_head(self) -> None:
        self.assertEqual(named("## Independent review\nNo findings."), [""])
        self.assertEqual(named(f"## Independent review\nReviewed head: {HEAD[:7]}"), [""])
        self.assertEqual(named(f"## Independent review\nFindings\nReviewed head: {HEAD}"), [""])

    def test_only_the_author_or_an_assignee_writes_one(self) -> None:
        self.assertEqual(named(f"## Independent review\nReviewed head: {HEAD}", login="x"), [])

    def test_it_carries_when_it_was_posted(self) -> None:
        record = f"## Independent review\nReviewed head: {HEAD}\n{CLEAR}"
        self.assertEqual(found(record, posted=AFTER), [Record(HEAD, "does not block", AFTER)])
        self.assertEqual(review.records([("dev", record)], CODERS)[0].posted, "")


class TheVerdict(unittest.TestCase):
    def test_either_verdict_on_the_line_under_the_head(self) -> None:
        top = f"## Independent review\nReviewed head: {HEAD}\n"
        self.assertEqual(verdict(f"{top}Verdict: blocks\n\n- fixed in abc"), "blocks")
        self.assertEqual(verdict(f"{top}\n{CLEAR}"), "does not block")
        self.assertEqual(verdict(f"{top}**Verdict:** `Does Not Block`."), "does not block")

    def test_anything_else_there_is_no_verdict(self) -> None:
        top = f"## Independent review\nReviewed head: {HEAD}\n"
        for line in ("Verdict: blocking", "Verdict:", "No findings.", "The verdict: blocks"):
            self.assertEqual(verdict(f"{top}{line}"), "", line)

    def test_only_the_line_under_the_head_counts(self) -> None:
        later = f"## Independent review\nReviewed head: {HEAD}\nNo findings.\n{CLEAR}"
        self.assertEqual(verdict(later), "")
        above = f"## Independent review\n{CLEAR}\nReviewed head: {HEAD}"
        self.assertEqual(found(above), [Record("", "")])


class DoesItCoverTheHead(unittest.TestCase):
    def stands(self, records, covers=lambda sha: False, told=never):
        return review.stands(records, HEAD, covers, told)

    def test_a_record_naming_the_head_covers_it(self) -> None:
        records = [Record(OLD, "blocks"), Record(HEAD, "does not block")]
        self.assertEqual(self.stands(records), (True, []))

    def test_no_record_is_the_missing_line(self) -> None:
        self.assertEqual(self.stands([], lambda sha: True), (False, [review.MISSING]))

    def test_an_older_head_covers_it_only_for_the_same_change(self) -> None:
        records = [Record(OLD, "blocks")]
        self.assertTrue(self.stands(records, lambda sha: sha == OLD)[0])
        ok, why = self.stands(records)
        self.assertFalse(ok)
        self.assertIn(OLD, why[0])

    def test_a_record_naming_no_head_never_covers_it(self) -> None:
        ok, why = self.stands([Record("", "does not block")], lambda sha: True)
        self.assertFalse(ok)
        self.assertIn("names no head", why[0])


class AVerdictIsOwed(unittest.TestCase):
    """The case the check must refuse, and the ones it must pass."""

    def stands(self, *records: Record, told: str | None = TOLD, covers=lambda sha: False):
        return review.stands(list(records), HEAD, covers, lambda: told)

    def test_a_record_without_a_verdict_is_refused_and_told_the_line(self) -> None:
        ok, why = self.stands(Record(HEAD, "", AFTER))
        self.assertFalse(ok)
        self.assertIn(f"naming {HEAD} carries no verdict", why[0])
        self.assertIn("`Verdict: blocks` or `Verdict: does not block`", why[0])
        self.assertIn("an edit of the comment is enough", why[1])

    def test_a_record_with_either_verdict_passes(self) -> None:
        for said in ("blocks", "does not block"):
            self.assertEqual(self.stands(Record(HEAD, said, AFTER)), (True, []), said)

    def test_the_newest_record_for_the_head_is_the_one_judged(self) -> None:
        self.assertFalse(self.stands(Record(HEAD, "blocks", AFTER), Record(HEAD, "", AFTER))[0])
        self.assertTrue(self.stands(Record(HEAD, "", AFTER), Record(HEAD, "blocks", AFTER))[0])

    def test_a_clean_rebase_carries_the_reviewed_heads_verdict(self) -> None:
        def same(sha: str) -> bool:
            return sha == OLD

        self.assertTrue(self.stands(Record(OLD, "does not block", AFTER), covers=same)[0])
        ok, why = self.stands(Record(OLD, "", AFTER), covers=same)
        self.assertFalse(ok)
        self.assertIn(f"naming {OLD} carries no verdict", why[0])

    def test_a_record_posted_before_main_told_the_reviewer_needs_none(self) -> None:
        self.assertTrue(self.stands(Record(HEAD, "", BEFORE))[0])

    def test_none_is_owed_while_main_has_not_told_the_reviewer(self) -> None:
        self.assertTrue(self.stands(Record(HEAD, "", AFTER), told=None)[0])
        self.assertTrue(self.stands(Record(HEAD, ""), told=None)[0])

    def test_a_record_of_unknown_time_is_held_to_it(self) -> None:
        self.assertFalse(self.stands(Record(HEAD, ""))[0])


if __name__ == "__main__":
    unittest.main()
