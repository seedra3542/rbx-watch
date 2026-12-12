"""Alt fleet tests: username rules, identity/password generation, vault CRUD (temp dir),
and the session-swapping glue. Endpoint calls stay offline."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rbxhelper import alts  # noqa: E402
from rbxhelper.alts import (_dec, _enc, alt_session, entry_cookie, entry_password,  # noqa: E402
                            gen_password, gen_username, new_identity, valid_username,
                            vault_add, vault_entry, vault_load)


class UsernameRuleTests(unittest.TestCase):
    def test_good_names(self):
        for u in ("SilentWolf42", "ab1", "Swift_Hawk7", "Zz9"):
            self.assertTrue(valid_username(u), u)

    def test_bad_names(self):
        for u in ("", "ab", "_under", "under_", "double__under", "has space", "x" * 21, "!!!"):
            self.assertFalse(valid_username(u), u)


class GenTests(unittest.TestCase):
    def test_username_unique_and_valid(self):
        taken = set()
        for _ in range(30):
            u = gen_username(random_mod(), taken)
            self.assertTrue(valid_username(u))
            taken.add(u)

    def test_password_strength(self):
        for _ in range(20):
            p = gen_password(random_mod())
            self.assertGreaterEqual(len(p), 8)
            self.assertTrue(any(c.isupper() for c in p))
            self.assertTrue(any(c.isdigit() for c in p))
            self.assertIn("-", p)

    def test_new_identity_shape(self):
        ident = new_identity(random_mod())
        self.assertEqual(set(ident), {"username", "password"})
        self.assertTrue(valid_username(ident["username"]))


def random_mod():
    import random
    import secrets
    return random.Random(secrets.randbits(64))


class VaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patcher = mock.patch.object(alts, "ALT_FILE", Path(self.tmp.name) / "alts.json")
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_add_load_entry(self):
        alts.vault_add("a1", "SomeUser", "pw123456", "COOKIE/X")
        v = alts.vault_load()
        self.assertIn("a1", v)
        self.assertEqual(v["a1"]["user"], "SomeUser")
        self.assertEqual(alts.entry_password(v["a1"]), "pw123456")
        self.assertEqual(alts.entry_cookie(v["a1"]), "COOKIE/X")
        self.assertEqual(v["a1"]["state"], "banked")

    def test_encryption_roundtrip_when_available(self):
        if not alts.secure.AVAILABLE:
            self.skipTest("DPAPI unavailable")
        e = alts.vault_add("a2", "U", "SECRET_PW", "CK")
        self.assertNotIn("SECRET_PW", str(e))
        self.assertEqual(alts.entry_password(e), "SECRET_PW")

    def test_entry_unknown_raises(self):
        with self.assertRaises(Exception):
            alts.vault_entry("ghost")

    def test_plaintext_fallback_marks_state(self):
        e = alts.vault_add("a3", "U", "pw", "")            # no cookie -> cred-only
        self.assertEqual(e["state"], "cred-only")


class SessionSwapTests(unittest.TestCase):
    def test_alt_session_uses_given_cookie(self):
        rbx = alts.alt_session(None, "THE_ALT_COOKIE")
        self.assertEqual(rbx.h.cfg.cookie, "THE_ALT_COOKIE")

    def test_pace_wired(self):
        rbx = alts.alt_session(None, "CK")
        self.assertTrue(callable(rbx.h._pace))


if __name__ == "__main__":
    unittest.main()
