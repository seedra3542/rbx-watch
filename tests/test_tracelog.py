"""Trace store roundtrip + analysis tests (pure, temp dirs)."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rbxhelper import tracelog  # noqa: E402
from rbxhelper.tracelog import (active_score, append, clear, events_between,  # noqa: E402
                                load, row, summarize, tracked_uids)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(tracelog, "TRACE_DIR", Path(self.tmp.name) / "traces")
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_append_load_cycle(self):
        append(42, row(time.time(), 2, "Adopt Me", "abcd1234efgh", 999))
        append(42, row(time.time(), 0, "", "", None))
        rows = load(42)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["p"], 2)
        self.assertEqual(rows[0]["srv"], "abcd1234")
        self.assertEqual(rows[1]["p"], 0)

    def test_limit_reads_tail(self):
        for i in range(30):
            append(7, row(1000 + i, 1))
        self.assertEqual(len(load(7)), 30)
        self.assertEqual(len(load(7, limit=5)), 5)
        self.assertEqual(load(7, limit=5)[0]["ts"], 1025)

    def test_tracked_uids_and_clear(self):
        append(11, row(time.time(), 1))
        append(22, row(time.time(), 2))
        self.assertEqual(tracked_uids(), [11, 22])
        self.assertTrue(clear(11))
        self.assertEqual(tracked_uids(), [22])

    def test_load_missing_empty(self):
        self.assertEqual(load(999), [])


class SummarizeTests(unittest.TestCase):
    def test_habit_shape(self):
        t0 = time.time() - 1000
        rows = [row(t0 + 60 * i, 2 if i % 3 else 1, "Doors" if i % 3 else "Website",
                    "srvAAAA1111" if i % 3 else "")
                for i in range(60)]
        s = summarize(rows)
        self.assertEqual(s["samples"], 60)
        self.assertGreaterEqual(s["online_pct"], 99)
        self.assertGreaterEqual(s["servers_seen"], 1)
        self.assertIn("Doors", [n for n, _ in s["top_places"]])
        self.assertGreater(s["longest_online_streak_min"], 0)

    def test_offline_only(self):
        s = summarize([row(time.time() - i * 60, 0) for i in range(10)])
        self.assertEqual(s["online_pct"], 0)
        self.assertIsNone(s["peak_hour_utc"])

    def test_events_transitions(self):
        t0 = time.time() - 300
        rows = [row(t0, 0), row(t0 + 60, 2, "Doors", "AAA"), row(t0 + 120, 2, "Doors", "BBB"),
                row(t0 + 180, 0)]
        evs = events_between(rows, t0 - 1, t0 + 1000)
        kinds = [w for _t, w, _l in evs]
        self.assertIn("came online", kinds)
        self.assertIn("changed server", kinds)
        self.assertIn("went offline", kinds)


class ScoreTests(unittest.TestCase):
    def test_recent_activity_scores_higher(self):
        now = time.time()
        fresh = [row(now - 60, 2)]
        stale = [row(now - 12 * 3600, 2)]
        self.assertGreater(active_score(fresh), active_score(stale))

    def test_empty_zero(self):
        self.assertEqual(active_score([]), 0.0)


if __name__ == "__main__":
    unittest.main()
