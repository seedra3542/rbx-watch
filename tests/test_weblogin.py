"""Tests for the /login command's pure parts: cookie extraction and the websocket framer."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rbxhelper.weblogin import (COOKIE_NAME, Incomplete, encode_frame,  # noqa: E402
                                extract_roblosecurity, parse_frame)

TOKEN = "|" + "WORD" * 40  # 161 chars, real tokens are hundreds of chars with no spaces


class ExtractTests(unittest.TestCase):
    def test_bare_token(self):
        self.assertEqual(extract_roblosecurity(TOKEN), TOKEN)

    def test_key_value_pair(self):
        self.assertEqual(extract_roblosecurity(f'{COOKIE_NAME}={TOKEN}; other=1'), TOKEN)
        self.assertEqual(extract_roblosecurity(f'roblosecurity = "{TOKEN}"'), TOKEN)

    def test_devtools_table_row(self):
        row = (f'[{{ "name": "{COOKIE_NAME}", "value": "{TOKEN}", "domain": ".roblox.com", '
               f'"path": "/", "expires": 1735000000, "size": 210, "httpOnly": true }}]')
        self.assertEqual(extract_roblosecurity(row), TOKEN)

    def test_rejects_words_and_empty(self):
        self.assertEqual(extract_roblosecurity(""), "")
        self.assertEqual(extract_roblosecurity("hello there friend"), "")

    def test_prefers_labeled_over_random_blob(self):
        noisy = f'value=AAAA.{TOKEN}'
        self.assertEqual(extract_roblosecurity(noisy), TOKEN)


class FrameTests(unittest.TestCase):
    def test_roundtrip_small(self):
        data = encode_frame(1, b"hello", b"\x01\x02\x03\x04")
        op, payload, used = parse_frame(data)
        self.assertEqual((op, payload, used), (1, b"hello", len(data)))

    def test_roundtrip_large_needs_extended_length(self):
        payload = os.urandom(300)
        data = encode_frame(1, payload, b"\xaa\xbb\xcc\xdd")
        op, got, used = parse_frame(data)
        self.assertEqual(op, 1)
        self.assertEqual(got, payload)
        self.assertEqual(used, len(data))

    def test_partial_raises_incomplete(self):
        data = encode_frame(1, b"x" * 200, b"\x00" * 4)
        with self.assertRaises(Incomplete):
            parse_frame(data[:5])
        op, payload, used = parse_frame(data)
        self.assertEqual(payload, b"x" * 200)

    def test_client_mask_flips_bits_back(self):
        payload = bytes(range(120))
        data = encode_frame(2, payload, b"MASK")
        _, got, _ = parse_frame(data)
        self.assertEqual(got, payload)


if __name__ == "__main__":
    unittest.main()
