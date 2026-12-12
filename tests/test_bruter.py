"""Tests for the brute forcer's pure parts: wordlist expansion, year parsing, response
classification, and the audit loop driven with an injectable clock (offline, no network)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rbxhelper.bruter import (classify_attempt, expand_wordlist,  # noqa: E402
                              parse_years, run_audit)


class YearTests(unittest.TestCase):
    def test_range_inclusive(self):
        self.assertEqual(parse_years("2018-2020"), [2018, 2019, 2020])

    def test_single_year(self):
        self.assertEqual(parse_years("2020"), [2020])

    def test_reversed_swaps(self):
        self.assertEqual(parse_years("2022-2019"), [2019, 2020, 2021, 2022])

    def test_wide_range_refused(self):
        with self.assertRaises(ValueError):
            parse_years("1900-2100")

    def test_empty(self):
        self.assertEqual(parse_years(""), [])
        self.assertEqual(parse_years("  "), [])


class ExpandTests(unittest.TestCase):
    def test_cap_respected(self):
        words = expand_wordlist(["aaa", "bbb"], cap=7)
        self.assertEqual(len(words), 7)

    def test_variants_ordered_and_unique(self):
        words = expand_wordlist(["shadow"], years=[2018], suffixes=["!"], leet=True)
        for w in ("shadow", "Shadow", "shadow123", "shadow2018", "shadow18", "shadow!",
                  "sh4d0w", "sh4d0w2018", "sh4d0w123", "sh4d0w!"):
            self.assertIn(w, words)
        self.assertEqual(len(words), len(set(words)))

    def test_blank_bases_skipped(self):
        self.assertEqual(expand_wordlist(["", "  "]), [])


class ClassifyTests(unittest.TestCase):
    def test_rate(self):
        self.assertEqual(classify_attempt(429, {}, False)[0], "rate")

    def test_success_with_cookie(self):
        self.assertEqual(classify_attempt(200, {}, True), ("ok", ""))

    def test_200_without_cookie_is_error_not_ok(self):
        self.assertEqual(classify_attempt(200, {}, False)[0], "error")

    def test_twostep(self):
        out, det = classify_attempt(200, {"twoStepVerificationRequired": True,
                                          "errors": [{"code": 5, "message": "2FA on"}]}, False)
        self.assertEqual(out, "twostep")
        self.assertEqual(det, "2FA on")

    def test_wrong_password_code_one(self):
        out, _ = classify_attempt(400, {"errors": [{"code": 1, "message": "Incorrect username or password."}]}, False)
        self.assertEqual(out, "bad")

    def test_challenge_code_two(self):
        out, _ = classify_attempt(403, {"errors": [{"code": 2, "message": "Verification required"}]}, False)
        self.assertEqual(out, "challenge")

    def test_unknown_is_error_with_message(self):
        out, det = classify_attempt(500, {"errors": [{"code": 99, "message": "boom"}]}, False)
        self.assertEqual((out, det), ("error", "HTTP 500: boom"))

    def test_bodyless_403_reported_as_csrf_hint(self):
        out, det = classify_attempt(403, {}, False)
        self.assertEqual(out, "error")
        self.assertIn("CSRF", det)


class OfflineAuditTests(unittest.TestCase):
    """Drive run_audit with a scripted responder and a fake clock."""

    def _ctx(self):
        ctx = type("Ctx", (), {})()
        ctx.console = type("C", (), {"print": staticmethod(lambda *a, **k: None)})()
        ctx.rbx = type("R", (), {})()
        return ctx

    def test_hit_midway(self):
        seq = iter(["x"] * 5)
        state = {"n": 0}

        def fake_post(url, json, timeout, headers):
            state["n"] += 1
            r = type("Resp", (), {})()
            r.status_code = 200 if json["password"] == "hunter2" else 400
            r.cookies = {".ROBLOSECURITY": "TOK"} if r.status_code == 200 else {}
            r.content = b"{}" if r.status_code == 200 else b'{"errors":[{"code":1,"message":"wrong"}]}'

            def J():
                import json
                return json.loads(r.content)
            r.json = J
            return r

        ctx = self._ctx()

        class H:
            s = type("Sess", (), {"post": staticmethod(fake_post)})()
            _pace = lambda self: None
        ctx.rbx.h = H()
        ticks = []
        res = run_audit(ctx, "me", ["a", "b", "c", "hunter2", "d"], delay=0, cap=10,
                        sleep_fn=ticks.append)
        self.assertTrue(res["found"])
        self.assertEqual(res["detail"], "hunter2")
        self.assertEqual(res["tried"], 4)
        self.assertEqual(res["token"], "TOK")

    def test_challenge_stops_the_walk(self):
        def fake_post(url, json, timeout, headers):
            r = type("Resp", (), {})()
            r.status_code = 403
            r.cookies = {}
            r.content = b'{"errors":[{"code":2,"message":"Challenge required"}]}'
            r.json = lambda: {"errors": [{"code": 2, "message": "Challenge required"}]}
            return r

        class H:
            s = type("Sess", (), {"post": staticmethod(fake_post)})()
            _pace = lambda self: None
        ctx = self._ctx()
        ctx.rbx.h = H()
        res = run_audit(ctx, "me", ["a", "b", "c", "d"], delay=0, cap=10, sleep_fn=lambda s: None)
        self.assertFalse(res["found"])
        self.assertEqual(res["stopped"], "challenge")

    def test_cap_limits_attempts(self):
        state = {"n": 0}

        def fake_post(url, json, timeout, headers):
            state["n"] += 1
            r = type("Resp", (), {})()
            r.status_code = 400
            r.cookies = {}
            r.content = b'{"errors":[{"code":1,"message":"wrong"}]}'
            r.json = lambda: {"errors": [{"code": 1, "message": "wrong"}]}
            return r

        class H:
            s = type("Sess", (), {"post": staticmethod(fake_post)})()
            _pace = lambda self: None
        ctx = self._ctx()
        ctx.rbx.h = H()
        res = run_audit(ctx, "me", ["w"] * 50, delay=0, cap=7, sleep_fn=lambda s: None)
        self.assertEqual(state["n"], 7)
        self.assertEqual(res["stopped"], "exhausted")


if __name__ == "__main__":
    unittest.main()
