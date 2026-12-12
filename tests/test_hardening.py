"""Tests for evil-mode hardening: poll clamps, history scrubbing, request pacing."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rbxhelper import hardening  # noqa: E402


class PollClampTests(unittest.TestCase):
    def test_floor_and_ceiling(self):
        self.assertEqual(hardening.clamp_poll(5), hardening.MIN_POLL_S)
        self.assertEqual(hardening.clamp_poll(9), hardening.MIN_POLL_S)
        self.assertEqual(hardening.clamp_poll(10), 10)
        self.assertEqual(hardening.clamp_poll(15), 15)
        self.assertGreaterEqual(hardening.clamp_poll(31), hardening.MIN_POLL_S)
        self.assertLessEqual(hardening.clamp_poll(99999), 900)

    def test_ok_values_pass_through(self):
        self.assertEqual(hardening.clamp_poll(60), 60)


class ApplyTests(unittest.TestCase):
    def _cfg(self, **kw):
        c = type("C", (), {"poll": 60, "watch_depth": "light",
                           "notify": {"online": True, "game": True, "studio": True, "offline": False}})
        for k, v in kw.items():
            setattr(c, k, v)
        return c

    def test_hot_config_gets_slowed(self):
        c = self._cfg(poll=5, watch_depth="full")
        rep = hardening.apply(c)
        self.assertEqual(c.poll, hardening.DEFAULT_POLL_S)
        self.assertEqual(c.watch_depth, "light")
        self.assertTrue(any("poll" in x for x in rep.changes))
    def test_already_calm_untouched(self):
        calm = {k: False for k in hardening.BOT_ALERTS_OFF}
        c = self._cfg(notify=calm)
        rep = hardening.apply(c)
        self.assertEqual(rep.changes, [])
        self.assertEqual(c.poll, 60)
        self.assertTrue(all(c.notify[k] is False for k in hardening.BOT_ALERTS_OFF))


class HistoryScrubTests(unittest.TestCase):
    TOKEN = "SECRET TOKEN VALUE"

    def test_leak_lines_finds_raw_and_escaped(self):
        text = "login --json\nlogin SECRET TOKEN VALUE\nevil on\nlogin \\x53ECRET TOKEN VALUE"
        hits = hardening.leak_lines(text, self.TOKEN)
        self.assertEqual(hits, [2, 4])

    def test_no_token_no_hits(self):
        self.assertEqual(hardening.leak_lines("a\nb\n", ""), [])

    def test_scrub_rewrites_and_preserves_others(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "history.txt"
            p.write_text("one\nlogin " + self.TOKEN + "\nthree\n", "utf-8")
            n = hardening.scrub_history(p, self.TOKEN)
            self.assertEqual(n, 1)
            self.assertEqual(p.read_text("utf-8"), "one\nthree\n")

    def test_scrub_missing_file_is_zero(self):
        self.assertEqual(hardening.scrub_history(Path(tempfile.gettempdir()) / "nope-none.xyz", "tok"), 0)


class PaceTests(unittest.TestCase):
    def test_disabled_means_no_wait(self):
        self.assertEqual(hardening.pace_request(time.time(), enabled=False), 0.0)

    def test_first_call_is_free(self):
        self.assertEqual(hardening.pace_request(0.0, now=time.time()), 0.0)

    def test_recent_call_creates_gap(self):
        now = time.time()
        gap = hardening.pace_request(now - 0.1, now=now)
        self.assertGreater(gap, 0.0)
        self.assertLessEqual(gap, hardening.MIN_GAP_S)


class HeadersTests(unittest.TestCase):
    def test_adds_browser_extras_without_stomping_base(self):
        out = hardening.hardened_headers({"User-Agent": "RbxHelper/1.0"})
        self.assertEqual(out["User-Agent"], "RbxHelper/1.0")
        self.assertIn("Accept-Language", out)
        self.assertIn("Referer", out)


if __name__ == "__main__":
    unittest.main()
