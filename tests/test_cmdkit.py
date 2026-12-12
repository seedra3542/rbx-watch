import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rbxhelper.cmdkit import (GLOBAL_FLAGS, Arg, Flag, UsageError, parse, split_flags,  # noqa: E402
                              suggest, usage_line)

ARGS = [Arg("user", "user"), Arg("n", "int", required=False, default=5)]
FLAGS = [Flag("full", bool, short="f"), Flag("every", int), Flag("only", list, choices=("game", "online")),
         Flag("mode", str, choices=("any", "busy"))]
USAGE = usage_line("x", ARGS, FLAGS)


class ParseTests(unittest.TestCase):
    def test_positional_and_default(self):
        a = parse(ARGS, FLAGS, ["bob"], USAGE)
        self.assertEqual(a["user"], "bob")
        self.assertEqual(a["n"], 5)
        self.assertFalse(a["full"])
        self.assertIsNone(a["every"])

    def test_missing_required(self):
        with self.assertRaises(UsageError) as cm:
            parse(ARGS, FLAGS, [], USAGE)
        self.assertIn("missing <user>", str(cm.exception))
        self.assertIn("usage: x <user>", str(cm.exception))

    def test_int_coercion(self):
        self.assertEqual(parse(ARGS, FLAGS, ["bob", "12"], USAGE)["n"], 12)
        with self.assertRaises(UsageError):
            parse(ARGS, FLAGS, ["bob", "twelve"], USAGE)

    def test_extra_token(self):
        with self.assertRaises(UsageError) as cm:
            parse(ARGS, FLAGS, ["bob", "1", "2"], USAGE)
        self.assertIn("unexpected '2'", str(cm.exception))

    def test_flags_forms(self):
        a = parse(ARGS, FLAGS, ["--every", "30", "bob", "-f", "--mode=BUSY"], USAGE)
        self.assertEqual((a["every"], a["full"], a["mode"], a["user"]), (30, True, "busy", "bob"))
        self.assertTrue(parse(ARGS, FLAGS, ["bob", "--full=on"], USAGE)["full"])
        self.assertFalse(parse(ARGS, FLAGS, ["bob", "--full=off"], USAGE)["full"])

    def test_flag_errors(self):
        for argv in (["bob", "--nope"], ["bob", "--every"], ["bob", "--every", "x"], ["bob", "--mode", "zzz"],
                     ["bob", "--full=maybe"], ["bob", "-z"]):
            with self.subTest(argv=argv), self.assertRaises(UsageError):
                parse(ARGS, FLAGS, argv, USAGE)

    def test_list_flag(self):
        self.assertEqual(parse(ARGS, FLAGS, ["bob", "--only", "game,Online"], USAGE)["only"], ["game", "online"])
        with self.assertRaises(UsageError):
            parse(ARGS, FLAGS, ["bob", "--only", "game,party"], USAGE)
        with self.assertRaises(UsageError):
            parse(ARGS, FLAGS, ["bob", "--only", ","], USAGE)

    def test_double_dash_makes_literal(self):
        a = parse([Arg("q", variadic=True)], FLAGS, ["--", "--full", "name"], "")
        self.assertEqual(a["q"], "--full name")
        self.assertFalse(a["full"])

    def test_variadic_text_and_list(self):
        self.assertEqual(parse([Arg("q", variadic=True)], [], ["dominus", "empyreus"])["q"], "dominus empyreus")
        self.assertEqual(parse([Arg("g", "place", variadic=True)], [], ["tower", "defense"])["g"], "tower defense")
        a = parse([Arg("users", "user", variadic=True)], [], ["a", "b", "c"])
        self.assertEqual(a["users"], ["a", "b", "c"])
        with self.assertRaises(ValueError):
            parse([Arg("a", variadic=True), Arg("b")], [], ["x"])

    def test_quoted_name_with_spaces_stays_one_token(self):
        # shlex keeps "Dominus Empyreus" as one token; the parser must not split it again
        self.assertEqual(parse([Arg("item", "item")], [], ["Dominus Empyreus"])["item"], "Dominus Empyreus")

    def test_negative_number_is_positional(self):
        self.assertEqual(parse([Arg("n", "int")], FLAGS, ["-5"])["n"], -5)

    def test_choice_arg(self):
        spec = [Arg("state", "choice", required=False, choices=("on", "off"))]
        self.assertEqual(parse(spec, [], ["ON"])["state"], "on")
        self.assertIsNone(parse(spec, [], [])["state"])
        with self.assertRaises(UsageError):
            parse(spec, [], ["maybe"])


class GlobalFlagTests(unittest.TestCase):
    def test_non_strict_keeps_command_flags(self):
        rest, gl = split_flags(["bob", "--json", "--full", "--limit", "3", "--", "--x"], GLOBAL_FLAGS, strict=False)
        self.assertEqual(rest, ["bob", "--full", "--", "--x"])
        self.assertTrue(gl["json"])
        self.assertEqual(gl["limit"], 3)
        self.assertFalse(gl["fresh"])
        self.assertIsNone(gl["out"])


class UsageSuggestTests(unittest.TestCase):
    def test_usage_line(self):
        self.assertEqual(USAGE, "x <user> [n] [--full] [--every EVERY] [--only game|online] [--mode any|busy]")

    def test_suggest(self):
        names = ["friends", "follows", "scout", "server", "servers", "snapshot"]
        self.assertEqual(suggest("frends", names)[0], "friends")
        self.assertIn("scout", suggest("scuot", names))
        self.assertEqual(suggest("serv", names)[:2], ["server", "servers"])
        self.assertEqual(suggest("", names), [])
        self.assertEqual(suggest("zzzzzz", names), [])


if __name__ == "__main__":
    unittest.main()
