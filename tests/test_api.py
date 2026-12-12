"""Http-layer tests: header sanitization + domain gating (offline, no network)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rbxhelper.api import Http  # noqa: E402


def _http(cookie="CLEAN|Cookie==", csrf="TOK"):
    h = Http.__new__(Http)                  # skip __init__ (no network/session wiring)
    h.cfg = type("C", (), {"cookie": cookie, "evil": False})()
    h.s = None                              # attached per-test
    h._cache = {}
    h._csrf = csrf
    h._last_send = 0.0
    h.fresh = False
    return h


class HeaderSanitizeTests(unittest.TestCase):
    def test_dirty_values_cleaned(self):
        h = _http()
        self.assertEqual(h._hdr("AB\nCD\rEF\tGH"), "ABCDEFGH")
        self.assertEqual(h._hdr("  padded  "), "padded")
        self.assertEqual(h._hdr("REAL|TOKEN_like=="), "REAL|TOKEN_like==")
        self.assertEqual(h._hdr(""), "")

    def test_request_sends_sanitized_cookie_and_headers(self):
        h = _http(cookie="DIRTY\nCOOKIE\tVAL")
        sent = {}

        class Resp:
            status_code = 200
            content = b'{"userPresences":[]}'
            headers = {}
            cookies = {}
            ok = True
            text = '{"userPresences":[]}'

            def json(self):
                return {"userPresences": []}

        def spy(method, url, **kw):
            sent.update(kw)
            return Resp()
        h.s = type("S", (), {"request": staticmethod(spy)})()
        h.request("POST", "https://presence.roblox.com/v1/presence/users",
                  json={"userIds": [1]}, auth=True)
        cookie_val = (sent.get("cookies") or {}).get(".ROBLOSECURITY", "")
        self.assertEqual(cookie_val, "DIRTYCOOKIEVAL")
        for v in (sent.get("headers") or {}).values():
            self.assertEqual(v, h._hdr(v))


class IsRobloxTests(unittest.TestCase):
    def test_domains(self):
        h = _http()
        self.assertTrue(h._is_roblox("https://presence.roblox.com/v1/x"))
        self.assertTrue(h._is_roblox("https://roblox.com/home"))
        self.assertFalse(h._is_roblox("https://discord.com/api/webhooks/1/2"))
        self.assertFalse(h._is_roblox("https://evil-roblox.com"))


if __name__ == "__main__":
    unittest.main()
