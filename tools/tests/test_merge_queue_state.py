"""`tools/merge_queue/state.py`: one queue at a time, and a memory that outlives it."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from tools.merge_queue.state import Held, Memory, acquire, adopt

NOW = datetime(2026, 10, 1, tzinfo=UTC)


class Lock(unittest.TestCase):
    def test_a_second_queue_is_refused_naming_the_first(self) -> None:
        with tempfile.TemporaryDirectory() as place:
            path = Path(place) / "lock"
            held = acquire(path)
            with self.assertRaises(Held) as refused:
                acquire(path)
            self.assertIn("already running", str(refused.exception))
            held.close()
            acquire(path).close()  # freed with the process (here, the file)

    def test_a_watch_started_again_adopts_the_lock_it_kept_open(self) -> None:
        with tempfile.TemporaryDirectory() as place:
            path = Path(place) / "lock"
            first = acquire(path)
            kept = os.dup(first.fileno())
            first.close()  # as `os.execv` does: the object gone, a descriptor still open
            held = adopt(kept, path)
            with self.assertRaises(Held):
                acquire(path)  # never free in between
            held.close()
            acquire(path).close()

    def test_a_descriptor_that_is_not_the_lock_is_not_adopted(self) -> None:
        with tempfile.TemporaryDirectory() as place:
            path, other = Path(place) / "lock", Path(place) / "other"
            stranger = open(other, "w", encoding="utf-8")  # noqa: SIM115 (closed below)
            held = adopt(stranger.fileno(), path)  # the lock is taken anew instead
            self.assertNotEqual(held.fileno(), stranger.fileno())
            with self.assertRaises(Held):
                acquire(path)
            held.close()
            stranger.close()
            acquire(path).close()  # a closed descriptor: taken anew too
            adopt(9999, path).close()


class TheMemory(unittest.TestCase):
    def test_it_outlives_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as place:
            path = Path(place) / "state.json"
            memory = Memory(path)
            memory.seen(1, "a", NOW)
            memory.passed_over([1])
            memory.reruns.add(7)
            memory.save()
            again = Memory(path)
            self.assertEqual(again.first_seen["1"]["head"], "a")
            self.assertEqual((again.passes, again.reruns), ({"1": 1}, {7}))

    def test_a_new_head_restarts_its_clock_but_not_its_place(self) -> None:
        memory = Memory(None)
        memory.seen(1, "a", NOW)
        later = NOW.replace(hour=1)
        entry = memory.seen(1, "b", later)
        self.assertEqual((entry["line"], entry["at"]), (NOW.isoformat(), later.isoformat()))

    def test_a_hand_back_is_news_once_per_head_and_reason(self) -> None:
        memory = Memory(None)
        self.assertTrue(memory.first_time(1, "a", "red"))
        self.assertFalse(memory.first_time(1, "a", "red"))
        self.assertTrue(memory.first_time(1, "b", "red"))

    def test_a_read_only_memory_reads_but_never_writes(self) -> None:
        with tempfile.TemporaryDirectory() as place:
            path = Path(place) / "state.json"
            written = Memory(path)
            written.seen(1, "a", NOW)
            written.save()
            looking = Memory(path, read_only=True)
            self.assertEqual(looking.first_seen["1"]["head"], "a")
            looking.seen(2, "b", NOW)
            looking.save()
            self.assertNotIn("2", Memory(path).first_seen)

    def test_an_unreadable_file_is_an_empty_memory(self) -> None:
        with tempfile.TemporaryDirectory() as place:
            path = Path(place) / "state.json"
            path.write_text("{not json")
            self.assertEqual(Memory(path).first_seen, {})


if __name__ == "__main__":
    unittest.main()
