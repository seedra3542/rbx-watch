"""The Rbx Watch dashboard window.

Launched with `watchlist open` (python main.py --dashboard). It shows what the watcher engine
(rbxhelper/watcher.py) has seen. If no background engine is running (always-active off), the
window runs the engine itself and stops when your main console closes.

Keys:  ↑/↓ (or k/j) pick a player · s sort · f feed (everyone / selected) · o online only · q quit
"""
from __future__ import annotations

import os
import sys
import threading
import time

from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.table import Table
from rich.text import Text

from . import pixel, watcher, watchlist
from .api import Http
from .config import Config
from .theme import ACCENT, GRID, panel
from .ui import VERSION
from .watcher import dur

STATUS = {0: ("Offline", "grey50", "○"), 1: ("Online", "green", "●"),
          2: ("In game", f"bold {ACCENT}", "▸"), 3: ("In Studio", "yellow", "◆")}
ICON = {"game": ("▸", ACCENT), "online": ("●", "green"), "offline": ("○", "grey50"), "leave": ("◂", "grey62"),
        "badge": ("★", "yellow"), "limited": ("◆", "magenta"), "name": ("✎", "cyan"), "avatar": ("◈", "cyan"),
        "bio": ("✎", "grey70"), "groups": ("▤", "bright_blue"), "social": ("⇄", "green"), "status": ("!", "red"),
        "favorites": ("☆", "yellow"), "creations": ("+", "bright_green"), "together": ("◎", ACCENT), "studio": ("◆", "yellow")}
STATUS_ORDER = {2: 0, 3: 1, 1: 2, 0: 3}
SORTS = ("status", "activity", "name", "added")
HEADER_H, FEED_H, FOOTER_H, LIST_W = 5, 10, 2, 40


def clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: max(0, n - 1)] + "…"


class Viewer:
    def __init__(self):
        self.sel: int | None = None
        self.sort = 0
        self.feed_all = True
        self.online_only = False
        self.quit = False
        self.opened = time.time()
        self.seen_at: dict[int, float] = {}     # last time you looked at each player (for "new" markers)
        self.order: list[int] = []

    # ------------------------------------------------------------ input
    def key(self, k: str) -> None:
        if k in ("q", "Q", "\x1b"):
            self.quit = True
        elif k in ("UP", "k"):
            self._move(-1)
        elif k in ("DOWN", "j"):
            self._move(1)
        elif k == "HOME":
            self._move(-10 ** 6)
        elif k == "END":
            self._move(10 ** 6)
        elif k in ("s", "S"):
            self.sort = (self.sort + 1) % len(SORTS)
        elif k in ("f", "F", "\t"):
            self.feed_all = not self.feed_all
        elif k in ("o", "O"):
            self.online_only = not self.online_only

    def _move(self, d: int) -> None:
        if not self.order:
            return
        i = self.order.index(self.sel) if self.sel in self.order else 0
        self.sel = self.order[max(0, min(len(self.order) - 1, i + d))]

    # ------------------------------------------------------------ data
    def players(self, wl: list[dict], state: dict) -> list[dict]:
        sp = state.get("players", {})
        rows = []
        for n, u in enumerate(wl):
            p = dict(sp.get(str(u["id"])) or {"id": u["id"], "name": u["name"], "display": u["name"], "seen": False,
                                               "type": 0, "loc": "", "since": time.time(), "last": None})
            p["added"] = n
            rows.append(p)
        if self.online_only:
            rows = [p for p in rows if p.get("type", 0) != 0]
        mode = SORTS[self.sort]
        if mode == "status":
            rows.sort(key=lambda p: (STATUS_ORDER.get(p.get("type", 0), 3), p["name"].lower()))
        elif mode == "activity":
            rows.sort(key=lambda p: -(p["last"][0] if p.get("last") else 0))
        elif mode == "name":
            rows.sort(key=lambda p: p["name"].lower())
        self.order = [p["id"] for p in rows]
        if self.sel not in self.order:
            self.sel = self.order[0] if self.order else None
        if self.sel is not None:
            self.seen_at[self.sel] = time.time()
        return rows

    # ------------------------------------------------------------ render
    def render(self, cfg: Config, state: dict, events: list[dict], height: int) -> Layout:
        now = time.time()
        wl = watchlist.load()
        rows = self.players(wl, state)
        by_id = {p["id"]: p for p in rows}
        sel = by_id.get(self.sel)

        root = Layout()
        root.split_column(Layout(name="head", size=HEADER_H), Layout(name="body"),
                          Layout(name="feed", size=FEED_H), Layout(name="foot", size=FOOTER_H))
        root["body"].split_row(Layout(name="list", size=LIST_W), Layout(name="detail"))
        body_h = max(6, height - HEADER_H - FEED_H - FOOTER_H)

        root["head"].update(self._header(cfg, state, wl, now))
        root["list"].update(self._list(rows, events, body_h - 2, now))
        root["detail"].update(self._detail(sel, cfg, events, body_h, now))
        root["feed"].update(self._feed(sel, events, FEED_H - 2))
        root["foot"].update(self._footer(state, now))
        return root

    def _header(self, cfg, state, wl, now):
        ps = state.get("players", {}).values()
        online = sum(1 for p in ps if p.get("type", 0) in (1, 3))
        ingame = sum(1 for p in ps if p.get("type", 0) == 2)
        alive = state and now - state.get("ts", 0) < max(5, cfg.poll) + 20
        engine = ("background · always active" if state.get("mode") == "background" else "this window") if alive \
            else "starting…"
        info = Text("\n").join([
            Text.assemble(("Rbx Watch ", "bold"), (f"v{VERSION}", "grey50")),
            Text.assemble((f"watching {len(wl)}", "grey70"), ("  ·  ", "grey42"), (f"{ingame} in game", ACCENT),
                          ("  ·  ", "grey42"), (f"{online} online", "green")),
            Text(f"notifications {'on' if cfg.notify.get('enabled') else 'off'} · every check runs each poll "
                 f"({max(5, cfg.poll)}s)" + ("" if cfg.trading else " · trading off"), style="grey62"),
            Text(f"engine: {engine}", style="grey50"),
        ])
        g = Table.grid(padding=(0, 2))
        g.add_column(); g.add_column()
        g.add_row(Text("\n").join(pixel.cat_logo_rows()), info)
        return g

    def _list(self, rows, events, h, now):
        title = f"[bold]Players[/] [grey50]({len(rows)}) · sort: {SORTS[self.sort]}" + \
                (" · online only" if self.online_only else "") + "[/]"
        if not rows:
            msg = "No one online right now." if self.online_only else \
                "Your watchlist is empty.\n\nIn the main terminal:\n  watchlist add <user>"
            return panel(Text(msg, style="grey62"), title=title, padding=(0, 1), border_style=GRID)
        i = self.order.index(self.sel) if self.sel in self.order else 0
        start = max(0, min(i - h // 2, len(rows) - h))
        unread = {}
        for ev in events:
            uid = ev.get("uid")
            if uid and ev["ts"] > self.seen_at.get(uid, self.opened):
                unread[uid] = unread.get(uid, 0) + 1
        lines = []
        inner = LIST_W - 4
        for p in rows[start:start + h]:
            label, style, icon = STATUS.get(p.get("type", 0), STATUS[0])
            if not p.get("seen"):
                short, sstyle = "checking…", "grey42"
            elif p["type"] == 2:
                short, sstyle = p.get("loc") or "in game", ACCENT
            elif p["type"] == 3:
                short, sstyle = "studio", "yellow"
            elif p["type"] == 1:
                short, sstyle = "online", "green"
            else:
                short, sstyle = "offline", "grey42"
            new = unread.get(p["id"], 0)
            tag = f" ✦{new}" if new and p["id"] != self.sel else ""
            name_w = 15
            line = Text.assemble((f"{icon} ", style), (clip(p["name"], name_w).ljust(name_w), "bold"), " ",
                                 (clip(short, inner - name_w - 3 - len(tag)), sstyle), (tag, "bold yellow"))
            if p["id"] == self.sel:
                line.pad_right(inner - line.cell_len)
                line.stylize(f"on #1c2c66")
                line = Text.assemble(("▌", f"bold {ACCENT}"), line)
            else:
                line = Text.assemble(" ", line)
            lines.append(line)
        more = []
        if start > 0:
            more.append(Text(f"  ↑ {start} more", style="grey42"))
        if start + h < len(rows):
            more.append(Text(f"  ↓ {len(rows) - start - h} more", style="grey42"))
        return panel(Group(*lines, *more), title=title, padding=(0, 0), border_style=GRID)

    def _detail(self, p, cfg, events, h, now):
        if not p:
            return panel(Text("Pick a player with ↑ ↓", style="grey50"), title="[bold]Details[/]", padding=(0, 2))
        label, style, icon = STATUS.get(p.get("type", 0), STATUS[0])
        kv = Table.grid(padding=(0, 2))
        kv.add_column(style=f"bold {ACCENT}", justify="right", no_wrap=True)
        kv.add_column(overflow="fold")

        def row(k, v):
            kv.add_row(k, v if isinstance(v, Text) else Text(str(v)))

        def num(v):
            return "?" if v is None else f"{v:,}"

        if not p.get("seen") and p.get("friends") is None:
            row("Status", Text("first check in progress…", style="grey50"))
        else:
            st = Text.assemble((f"{icon} {label}", style))
            if p.get("type") == 2 and p.get("loc"):
                st.append(f" · {p['loc']}", style="white")
            st.append(f"  for {dur(now - p.get('since', now))}", style="grey50")
            row("Status", st)
            if p.get("type") == 2 and p.get("place"):
                row("Game", Text(f"roblox.com/games/{p['place']}", style="grey62"))
            if p.get("with"):
                row("With", Text(", ".join(p["with"]) + "  (same server)", style=ACCENT))
            td = p.get("today") or {}
            if td.get("online") or td.get("game"):
                row("Today", f"{dur(td.get('online', 0))} online · {dur(td.get('game', 0))} in game"
                             + (f" · {dur(td['studio'])} in Studio" if td.get("studio") else ""))
            row("Social", f"{num(p.get('friends'))} friends · {num(p.get('followers'))} followers · "
                          f"{num(p.get('following'))} following")
            row("Groups", num(p.get("groups")))
            if p.get("last_badge"):
                row("Last badge", p["last_badge"])
            if p.get("fav_top"):
                row("Favorites", ", ".join(p["fav_top"]))
            if p.get("created") and p["created"][1]:
                row("Creations", f"{p['created'][1]} public game{'s' if p['created'][1] != 1 else ''} · "
                                 f"{p['created'][0]:,} visits")
            if p.get("worn") is not None:
                row("Avatar", f"{p['worn']} items worn")
            if cfg.trading:
                if p.get("inv_private"):
                    row("Limiteds", Text("inventory private", style="grey50"))
                elif p.get("limiteds") is not None:
                    row("Limiteds", f"{p['limiteds']:,} · RAP {num(p.get('rap'))}")
            flags = []
            if p.get("verified"):
                flags.append(("✓ verified  ", "bright_blue"))
            if p.get("banned"):
                flags.append(("✗ banned", "bold red"))
            if flags:
                row("Flags", Text.assemble(*flags))
            if p.get("bio"):
                row("Bio", Text(clip(p["bio"].replace("\n", " "), 140), style="grey70"))
        room = max(2, h - 2)
        side = [Text("Recent games", style="bold")]
        hist = list(reversed(p.get("history") or []))
        if p.get("type") == 2 and p.get("game_start"):
            side.append(Text.assemble(("now   ", "grey50"), ("▸ ", ACCENT), (clip(p.get("loc") or "a game", 26), "white"),
                                      (f"  {dur(now - p['game_start'])}", "grey50")))
        for g in hist[: max(1, room // 2 - 1)]:
            side.append(Text.assemble((time.strftime("%H:%M ", time.localtime(g["start"])), "grey50"),
                                      ("  ", ""), (clip(g["loc"], 26), "grey85"),
                                      (f"  {dur(g['end'] - g['start'])}", "grey50")))
        if len(side) == 1:
            side.append(Text("no finished games seen yet", style="grey42"))
        side.append(Text())
        side.append(Text("Recent activity", style="bold"))
        mine = [e for e in reversed(events) if e.get("uid") == p["id"]]
        for ev in mine[: max(1, room - len(side))]:
            i, c = ICON.get(ev["kind"], ("•", "white"))
            side.append(Text.assemble((time.strftime("%H:%M ", time.localtime(ev["ts"])), "grey50"),
                                      (f"{i} ", c), (ev["text"], "grey85"), no_wrap=True, overflow="ellipsis"))
        if not mine:
            side.append(Text("nothing yet — changes appear here as they happen", style="grey42"))
        cols = Table.grid(padding=(0, 3), expand=True)
        cols.add_column(ratio=1); cols.add_column(ratio=1)
        cols.add_row(kv, Group(*side))
        name = p.get("display") or p["name"]
        title = f"[bold]{name}[/] [grey50](@{p['name']})[/]" if name != p["name"] else f"[bold]{name}[/]"
        return panel(cols, title=title, padding=(0, 2))

    def _feed(self, sel, events, h):
        show = events if self.feed_all or not sel else [e for e in events if e.get("uid") == sel["id"]]
        lines = []
        for ev in list(reversed(show))[:h]:
            i, c = ICON.get(ev["kind"], ("•", "white"))
            lines.append(Text.assemble((time.strftime("%H:%M:%S  ", time.localtime(ev["ts"])), "grey50"),
                                       (f"{i} ", c), (clip(ev["user"], 18), "bold"), (f"  {ev['text']}", "white"),
                                       no_wrap=True, overflow="ellipsis"))
        if not lines:
            lines = [Text("Waiting for activity… alerts appear here and as desktop notifications.", style="grey50")]
        who = "everyone" if self.feed_all or not sel else sel["name"]
        return panel(Group(*lines), title=f"[bold]Activity[/] [grey50]· {who}[/]", padding=(0, 2))

    def _footer(self, state, now):
        keys = Text.assemble((" ↑↓", f"bold {ACCENT}"), (" select  ", "grey50"), ("s", f"bold {ACCENT}"),
                             (f" sort:{SORTS[self.sort]}  ", "grey50"), ("f", f"bold {ACCENT}"),
                             (f" feed:{'all' if self.feed_all else 'selected'}  ", "grey50"),
                             ("o", f"bold {ACCENT}"), (f" online only:{'on' if self.online_only else 'off'}  ", "grey50"),
                             ("q", f"bold {ACCENT}"), (" quit", "grey50"))
        if state:
            nxt = max(0, int(state.get("next_at", now) - now))
            info = Text(f" ⏵⏵ poll #{state.get('polls', 0)} · next in {nxt}s", style="grey50")
        else:
            info = Text(" ⏵⏵ starting the watcher…", style="grey50")
        if state.get("err"):
            info.append(f"  ✗ {state['err']}", style="red")
        else:
            low = state.get("low") or {}
            if low.get("throttled") or state.get("limited"):
                info.append(f"  ! rate-limited: status, games, badges stay every poll · other checks "
                            f"{low.get('done', 0)}/{low.get('total', 0)} this poll (they rotate so everyone gets a turn)",
                            style="yellow")
        return Group(keys, info)


def read_key() -> str | None:
    """Non-blocking key read (Windows console)."""
    if sys.platform != "win32":
        return None
    import msvcrt
    if not msvcrt.kbhit():
        return None
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        return {"H": "UP", "P": "DOWN", "G": "HOME", "O": "END", "I": "UP", "Q": "DOWN"}.get(msvcrt.getwch())
    return ch


def run_dashboard() -> None:
    owner = None
    if "--owner" in sys.argv:
        try:
            owner = int(sys.argv[sys.argv.index("--owner") + 1])
        except (IndexError, ValueError):
            pass
    console = Console()
    sys.stdout.write("\x1b]0;Rbx Watch\x07")
    watchlist.STOP_FILE.unlink(missing_ok=True)
    viewer = Viewer()
    stop = threading.Event()
    engine_lock = [None]

    def ensure_engine():
        """Run the engine here unless a background one already is (take over if it stops)."""
        if engine_lock[0] is None:
            lock = watcher.acquire_engine_lock()
            if lock:
                engine_lock[0] = lock
                eng = watcher.Watcher(Http(Config()), mode="window")
                threading.Thread(target=eng.run, args=(stop,), daemon=True).start()

    ensure_engine()
    last_owner = last_engine = 0.0
    cfg = Config()
    last_cfg = time.time()
    try:
        with Live(console=console, screen=True, auto_refresh=False) as live:
            while not viewer.quit:
                now = time.time()
                if now - last_cfg > 2:
                    cfg, last_cfg = Config(), now
                if now - last_engine > 5:
                    last_engine = now
                    ensure_engine()
                k = read_key()
                while k:
                    viewer.key(k)
                    k = read_key()
                live.update(viewer.render(cfg, watcher.read_state(), watchlist.recent_events(300),
                                          console.size.height), refresh=True)
                try:
                    watchlist.ALIVE_FILE.write_text(str(os.getpid()))   # pid lets the shell spot a killed window
                except OSError:
                    pass
                if watchlist.STOP_FILE.exists():
                    break
                if owner and now - last_owner > 1:        # main console closed or crashed
                    last_owner = now
                    if not watchlist.pid_alive(owner):
                        break
                time.sleep(0.15)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        watchlist.ALIVE_FILE.unlink(missing_ok=True)
        watchlist.STOP_FILE.unlink(missing_ok=True)
