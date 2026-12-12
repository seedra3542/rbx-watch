import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rich.console import Console  # noqa: E402

from rbxhelper import pixel, theme, watchlist  # noqa: E402
from rbxhelper.commands import Ctx  # noqa: E402
from rbxhelper.evil import classify  # noqa: E402


class ThemeTests(unittest.TestCase):
    def tearDown(self):
        theme.set_mode("normal")

    def test_palettes_define_every_token(self):
        self.assertEqual(set(theme.PALETTES["normal"]), set(theme.PALETTES["evil"]))
        for mode, pal in theme.PALETTES.items():
            for k, v in pal.items():
                with self.subTest(mode=mode, token=k):
                    self.assertTrue(isinstance(v, str) and v)

    def test_set_mode_swaps_live(self):
        theme.set_mode("evil")
        self.assertEqual(theme.ACCENT, "#C8102E")
        self.assertTrue(theme.is_evil())
        self.assertEqual(theme.table().header_style, "bold #C8102E")
        theme.set_mode("normal")
        self.assertEqual(theme.ACCENT, "#3058F8")
        with self.assertRaises(ValueError):
            theme.set_mode("chaotic")

    def test_initial_mode(self):
        self.assertEqual(theme.initial_mode(["main.py", "--evil"], {}, False), "evil")
        self.assertEqual(theme.initial_mode(["main.py"], {"RBXHELPER_EVIL": "1"}, False), "evil")
        self.assertEqual(theme.initial_mode(["main.py"], {}, True), "evil")
        self.assertEqual(theme.initial_mode(["main.py"], {}, False), "normal")


class CatTests(unittest.TestCase):
    def tearDown(self):
        theme.set_mode("normal")

    def test_grids_are_rectangular_and_known_letters(self):
        for grid in (pixel._CAT, pixel._CAT_EVIL):
            self.assertEqual(len(grid) % 2, 0)
            for row in grid:
                self.assertEqual(len(row), pixel.CAT_WIDTH)
                self.assertTrue(set(row) <= pixel.CAT_LETTERS, row)

    def test_evil_cat_is_symmetric(self):
        for row in pixel._CAT_EVIL:
            self.assertEqual(row, row[::-1], row)

    def test_both_cats_render(self):
        for mode in ("normal", "evil"):
            theme.set_mode(mode)
            rows = pixel.cat_logo_rows()
            self.assertEqual(len(rows), len(pixel.cat_grid()) // 2)
            self.assertTrue(all(r.cell_len == pixel.CAT_WIDTH for r in rows))


class QuietHoursTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(watchlist.parse_quiet("23:00-07:30"), (1380, 450))
        for bad in ("", "23-07", "25:00-07:00", "23:00-07:60", "08:00-08:00", "a:b-c:d"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                watchlist.parse_quiet(bad)

    def test_window_across_midnight(self):
        spec = "23:00-07:00"
        self.assertTrue(watchlist.in_quiet_hours(23 * 60, spec))
        self.assertTrue(watchlist.in_quiet_hours(0, spec))
        self.assertTrue(watchlist.in_quiet_hours(6 * 60 + 59, spec))
        self.assertFalse(watchlist.in_quiet_hours(7 * 60, spec))
        self.assertFalse(watchlist.in_quiet_hours(22 * 60 + 59, spec))

    def test_same_day_window_and_off(self):
        self.assertTrue(watchlist.in_quiet_hours(13 * 60, "12:00-14:00"))
        self.assertFalse(watchlist.in_quiet_hours(14 * 60, "12:00-14:00"))
        self.assertFalse(watchlist.in_quiet_hours(13 * 60, ""))
        self.assertFalse(watchlist.in_quiet_hours(13 * 60, "garbage"))


class WatchlistImportTests(unittest.TestCase):
    EXISTING = [{"id": 1, "name": "alice", "tags": [], "note": "", "paused": False}]

    def test_normalize(self):
        self.assertEqual(watchlist.normalize({"id": 5, "name": "bob"}),
                         {"id": 5, "name": "bob", "tags": [], "note": "", "paused": False})
        e = watchlist.normalize({"id": 5, "name": "bob", "tags": ["Rival", "rival", " ", 3], "paused": "yes"})
        self.assertEqual((e["tags"], e["paused"]), (["rival"], False))
        for bad in ({"id": 0, "name": "x"}, {"id": "5", "name": "x"}, {"id": True, "name": "x"},
                    {"id": 5, "name": ""}, {"name": "x"}, "x", None):
            with self.subTest(bad=bad):
                self.assertIsNone(watchlist.normalize(bad))

    def test_plan_import(self):
        doc = {"version": 1, "players": [{"id": 1, "name": "alice"}, {"id": 2, "name": "bob"},
                                         {"id": 2, "name": "bob again"}, {"id": -3, "name": "neg"},
                                         {"id": 4, "name": "dan", "tags": ["x"]}]}
        add, skipped, invalid = watchlist.plan_import(doc, self.EXISTING)
        self.assertEqual([e["id"] for e in add], [2, 4])
        self.assertEqual(len(skipped), 2)            # alice already there, bob duplicated in the file
        self.assertEqual(len(invalid), 1)

    def test_plan_import_cap(self):
        doc = [{"id": i, "name": f"p{i}"} for i in range(2, 10)]
        add, skipped, _ = watchlist.plan_import(doc, self.EXISTING, cap=4)
        self.assertEqual(len(add), 3)
        self.assertEqual(len(skipped), 5)

    def test_plan_import_rejects_bad_documents(self):
        for doc in ({"players": "nope"}, {"version": 9, "players": []}, "text", 5, {"x": 1}):
            with self.subTest(doc=doc), self.assertRaises(ValueError):
                watchlist.plan_import(doc, self.EXISTING)

    def test_export_roundtrip(self):
        doc = json.loads(json.dumps(watchlist.export_doc(self.EXISTING)))
        add, skipped, invalid = watchlist.plan_import(doc, [])
        self.assertEqual(add, self.EXISTING)
        self.assertEqual((skipped, invalid), ([], []))

    def test_summarize(self):
        evs = [{"ts": 50, "uid": 1, "user": "alice", "kind": "game", "text": "old"},
               {"ts": 100, "uid": 1, "user": "alice", "kind": "online", "text": "a"},
               {"ts": 200, "uid": 1, "user": "alice", "kind": "game", "text": "b"},
               {"ts": 150, "uid": 2, "user": "bob", "kind": "game", "text": "c"}, "junk"]
        s = watchlist.summarize(evs, since_ts=100)
        self.assertEqual(s[1]["counts"], {"online": 1, "game": 1})
        self.assertEqual(s[1]["last"]["text"], "b")
        self.assertEqual(s[2]["counts"], {"game": 1})


class ClassifyTests(unittest.TestCase):
    def test_changes(self):
        self.assertIsNone(classify(None, None, 2, 9))           # first reading is the baseline
        self.assertIsNone(classify(1, None, 1, None))
        self.assertEqual(classify(1, None, 2, 9), "game")
        self.assertEqual(classify(2, 9, 2, 10), "game")         # hopped to another game/server
        self.assertIsNone(classify(2, 9, 2, 9))
        self.assertEqual(classify(2, 9, 0, None), "offline")
        self.assertEqual(classify(0, None, 1, None), "online")
        self.assertEqual(classify(1, None, 3, None), "studio")


class EmitTests(unittest.TestCase):
    def _ctx(self, **opts):
        buf = io.StringIO()
        ctx = Ctx(console=Console(file=buf, width=200), cfg=None, rbx=None, rol=None)
        ctx.opts = opts
        return ctx, buf

    def test_json_mode_prints_json_not_render(self):
        ctx, buf = self._ctx(json=True)
        called = []
        ctx.emit({"a": [1, 2], "b": "x"}, lambda: called.append(1))
        self.assertEqual(json.loads(buf.getvalue()), {"a": [1, 2], "b": "x"})
        self.assertEqual(called, [])
        self.assertTrue(ctx.emitted)

    def test_render_mode(self):
        ctx, buf = self._ctx()
        called = []
        ctx.emit({"a": 1}, lambda: called.append(1))
        self.assertEqual(called, [1])
        self.assertEqual(buf.getvalue(), "")

    def test_limit(self):
        self.assertEqual(self._ctx()[0].limit(15), 15)
        self.assertEqual(self._ctx(limit=3)[0].limit(15), 3)
        self.assertEqual(self._ctx(limit=0)[0].limit(15), 1)


class EvilCommandSetTests(unittest.TestCase):
    def tearDown(self):
        theme.set_mode("normal")

    def test_evil_mode_keeps_only_scouting_and_four_app_commands(self):
        from rbxhelper import shell  # noqa: F401  (registers every command module)
        from rbxhelper.commands import COMMANDS, EVIL_APP_COMMANDS, disabled_reason, hidden_now

        class Cfg:
            disabled, trading = [], True
        theme.set_mode("evil")
        visible = {n for n, c in COMMANDS.items() if not hidden_now(n, c)}
        for n in visible:
            c = COMMANDS[n]
            self.assertTrue(c.category in {"People", "Watch", "Groups", "Games"} or n in EVIL_APP_COMMANDS, n)
        self.assertTrue(EVIL_APP_COMMANDS <= visible)
        for gone in ("item", "deals", "inventory", "rolimons", "asset", "cookie", "clear", "debug"):
            self.assertNotIn(gone, visible)
            self.assertEqual(disabled_reason(Cfg(), gone), "not part of evil mode")
        for kept in ("scout", "watch", "watchlist", "groups", "game", "bestserver"):
            self.assertIn(kept, visible)
        theme.set_mode("normal")
        self.assertEqual(disabled_reason(Cfg(), "item"), "")


if __name__ == "__main__":
    unittest.main()
