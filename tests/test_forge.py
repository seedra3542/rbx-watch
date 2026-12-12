"""Forge merge/validation tests — pure logic only, no filesystem, no network."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rbxhelper.forge import (LANG_BY_EXT, PAYLOADS, begin_marker, cpp_balance,  # noqa: E402
                             end_marker, fill, insert_block, obf_compress,
                             validate_merged, effective_webhook)


class InsertBlockTests(unittest.TestCase):
    def test_append_into_python(self):
        out, how = insert_block("x = 1\n", "spy", "python", "print('hi')\n")
        self.assertEqual(how, "added")
        self.assertIn(begin_marker("spy", "python"), out)
        self.assertIn(end_marker("spy", "python"), out)
        self.assertIn("x = 1", out)
        compile(out, "<t>", "exec")               # merged file stays valid python

    def test_update_replaces_existing_region(self):
        once, _ = insert_block("a = 0\n", "spy", "python", "old = 1\n")
        twice, how = insert_block(once, "spy", "python", "new = 2\n")
        self.assertEqual(how, "updated")
        self.assertIn("new = 2", twice)
        self.assertNotIn("old = 1", twice)        # swapped, not stacked
        compile(twice, "<t>", "exec")

    def test_two_payloads_coexist(self):
        one, _ = insert_block("", "spy", "python", "p1 = 1\n")
        two, _ = insert_block(one, "keyspy", "python", "p2 = 2\n")
        self.assertIn("p1 = 1", two)
        self.assertIn("p2 = 2", two)

    def test_cpp_markers_use_slashes(self):
        out, _ = insert_block("int main(){return 0;}\n", "cppkey", "cpp", "int x;\n")
        self.assertIn("// <<<< rbx-forge:cppkey >>>>", out)
        self.assertIn("// >>>> rbx-forge:cppkey <<<<", out)
        self.assertEqual(cpp_balance(out), 0)

    def test_block_with_triple_quotes_survives_roundtrip(self):
        block = 'DOC = """\nhello // not a comment { }\n"""\n'
        out, _ = insert_block("", "doc", "python", block)
        compile(out, "<t>", "exec")


class BalanceTests(unittest.TestCase):
    def test_ignores_braces_in_strings_and_comments(self):
        code = '// {} {"a":1}\nconst char* s = "{ not real }";\nint main() {{}}\n'
        self.assertEqual(cpp_balance(code), 0)

    def test_deficit_detected(self):
        # two { and three }: deficit of one
        self.assertEqual(cpp_balance("int f() { { return 1; } } }"), -1)
        self.assertEqual(cpp_balance("} }"), -2)

    def test_inline_comment_then_code(self):
        self.assertEqual(cpp_balance("/* {{{ */ int x {} // }\n"), 0)


class ValidateTests(unittest.TestCase):
    def test_python_syntax_error_raises_value(self):
        with self.assertRaises(Exception):
            validate_merged("def broken(:\n", "python")

    def test_valid_python_passes(self):
        validate_merged("import os\n", "python")

    def test_cpp_imbalance_passes_validate_gate_but_reports(self):
        # validate raises only when braces are unbalanced
        validate_merged("int main(){return 0;}\n", "cpp")
        with self.assertRaises(Exception):
            validate_merged("namespace a { int b; ", "cpp")


class FillTests(unittest.TestCase):
    def test_sentinel_replaced_everywhere(self):
        out = fill("W=__WEBHOOK__ P=__WEBHOOK_PATH__", "https://discord.com/api/webhooks/1/tok")
        self.assertNotIn("__WEBHOOK__", out.replace("__WEBHOOK_PATH__", ""))
        self.assertIn("w=had__WEBHOOK__" if False else "/api/webhooks/1/tok", out)

    def test_all_templates_have_sentinel(self):
        for name, (_lang, tmpl, _d) in PAYLOADS.items():
            with self.subTest(payload=name):
                # cpprat is host/port-driven, persist writes locally; the rest embed the webhook
                if name not in ("cpprat", "persist"):
                    self.assertIn("__WEBHOOK__", tmpl)

    def test_new_payloads_present(self):
        self.assertEqual(len(PAYLOADS), 8)
        for n in ("histgrab", "clipbank", "persist", "cppshot"):
            self.assertIn(n, PAYLOADS)
        for n in ("histgrab", "clipbank", "persist"):
            self.assertEqual(PAYLOADS[n][0], "python")
        self.assertEqual(PAYLOADS["cppshot"][0], "cpp")

    def test_obf_bootstrap_runs_shape(self):
        packed = obf_compress("print('x')\n")
        self.assertIn("zlib.decompress(base64.b64decode(", packed)
        compile(packed, "<t>", "exec")


class MiscTests(unittest.TestCase):
    def test_ext_map_covers_common_cases(self):
        self.assertEqual(LANG_BY_EXT[".py"], "python")
        self.assertEqual(LANG_BY_EXT[".cpp"], "cpp")
        self.assertIsNone(LANG_BY_EXT.get(".rs"))

    def test_effective_webhook_validates(self):
        good = "https://discord.com/api/webhooks/123/abcdef"
        self.assertEqual(effective_webhook(good), good)
        with self.assertRaises(Exception):
            effective_webhook("notaurl")
        with self.assertRaises(Exception):
            effective_webhook("ftp://x/y")


if __name__ == "__main__":
    unittest.main()
