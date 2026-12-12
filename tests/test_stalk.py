"""Stalk-suite pure tests: ranking, summarizing, diffing, CSV roundtrip."""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rbxhelper.stalk import (CsvSink, dedupe_diff, flatten_presence,  # noqa: E402
                             load_csv, presence_rank, summarize_day)


class RankTests(unittest.TestCase):
    def test_order(self):
        self.assertGreater(presence_rank(2), presence_rank(1))       # website > in-game label num
        self.assertGreater(presence_rank(2), presence_rank(3))
        self.assertGreater(presence_rank(3), presence_rank(0))

    def test_none_safe(self):
        self.assertEqual(presence_rank(None), 0)


class SummarizeTests(unittest.TestCase):
    def test_counts_and_peak(self):
        dt = lambda h: datetime(2026, 12, 1, h, tzinfo=timezone.utc)  # noqa: E731
        rows = [
            {"utc_ts": 1, "_dt": dt(3), "presence": "InGame", "place": "Adopt Me"},
            {"utc_ts": 2, "_dt": dt(3), "presence": "InGame", "place": "Adopt Me"},
            {"utc_ts": 3, "_dt": dt(22), "presence": "Online", "place": "Website"},
            {"utc_ts": 4, "_dt": dt(22), "presence": "Offline", "place": ""},
        ]
        s = summarize_day(rows)
        self.assertEqual(s["samples"], 4)
        self.assertEqual(s["online_pct"], 75)
        self.assertEqual(s["peak_hour_utc"], 3)
        self.assertEqual(s["top_place"], "Adopt Me")
        self.assertEqual(s["distinct_places"], 1)          # website/studio excluded

    def test_empty(self):
        self.assertEqual(summarize_day([])["samples"], 0)


class DiffTests(unittest.TestCase):
    def test_change_detection(self):
        prev = [{"presence": "Offline", "place": "", "server_id": ""}]
        curr = [{"presence": "InGame", "place": "Doors", "server_id": "abcd1234"}]
        ev = dedupe_diff(prev, curr)
        kinds = {k for k, _ in ev}
        self.assertEqual(kinds, {"presence", "place", "server_id"})

    def test_same_produces_nothing(self):
        row = [{"presence": "InGame", "place": "Doors", "server_id": "x"}]
        self.assertEqual(dedupe_diff(row, [dict(row[0])]), [])

    def test_first_sample_quiet(self):
        self.assertEqual(dedupe_diff([], [{"presence": "Online"}]), [])


class FlattenTests(unittest.TestCase):
    def test_fields(self):
        row = flatten_presence({"username": "seedra", "userPresenceType": 2,
                                "lastLocation": "Bee Swarm", "gameId": "abcdef1234567890",
                                "rootPlaceId": 987})
        self.assertEqual(row["presence"], "InGame")
        self.assertEqual(row["username"], "seedra")
        self.assertEqual(row["server_id"], "abcdef12")
        self.assertEqual(row["game_instance"], 987)


class CsvTests(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "t.csv"
            sink = CsvSink(p)
            row = {"utc_ts": 1734000000, "username": "seedra", "presence": "InGame",
                   "place": "Doors", "server_id": "abcd1234", "game_instance": 55}
            sink.add(row)
            sink.add({**row, "presence": "Offline", "place": ""})
            rows = load_csv(p)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["username"], "seedra")
            self.assertEqual(rows[1]["presence"], "Offline")
            self.assertEqual(rows[1]["_dt"].tzinfo is not None, True)

    def test_missing_file_empty(self):
        self.assertEqual(load_csv(Path(tempfile.gettempdir()) / "none_xy.csv"), [])


if __name__ == "__main__":
    unittest.main()
