"""Terminal UI pieces: shimmer loader, animated header, boot checklist, prompt chrome."""
from __future__ import annotations

import os
import random
import shutil
import time

from rich.console import Console, Group, NewLine
from rich.control import Control
from rich.padding import Padding
from rich.live import Live
from rich.table import Table
from rich.text import Text

from . import pixel
from . import theme

VERSION = "1.2.0"

TIPS = [
    "Run `scout <user>` for a quick trade-safety report on anyone.",
    "`watch <user>` live-monitors someone and pings you when they join a game.",
    "Switch autofill to your friends with `settings autofill friends`.",
    "`server <user>` shows which of their friends are in the same server.",
    "`compare <a> <b>` puts two players side by side.",
    "`snapshot <user>` saves what's visible about a player and shows what changed since last time.",
    "Type `?` any time to list every command.",
]
PLACEHOLDERS = ['Try "user builderman"', 'Try "scout builderman"', 'Try "item Dominus"',
                'Try "group Roblox"', 'Try "game 920587237"', 'Try "compare builderman roblox"']

EVIL_TIPS = [
    "`scout <user> --full` lays out every public section; `--diff` adds what changed since last time.",
    "`watch <a> <b> <c>` watches several players in one live panel. Filter with `--only game`.",
    "Tag your watchlist: `watchlist tag <user> rival`, then `watchlist list --tag rival`.",
    "`watchlist today` sums up what the watcher logged today, per player.",
    "`settings quiet 23:00-07:00` silences desktop alerts overnight; events still get logged.",
    "Any spec'd command takes `--json`: `scout builderman --json`.",
    "`help <command>` shows flags and examples. `evil off` brings the blue back.",
]
EVIL_PLACEHOLDERS = ['Try "scout builderman --full"', 'Try "watch builderman roblox"',
                     'Try "watchlist today"', 'Try "help scout"', 'Try "scout builderman --diff"']


def tips() -> list[str]:
    return EVIL_TIPS if theme.is_evil() else TIPS


def placeholders() -> list[str]:
    return EVIL_PLACEHOLDERS if theme.is_evil() else PLACEHOLDERS

_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


class IndentConsole(Console):
    """Console that indents everything printed while `indent` > 0 (command results sit under their ◆ line)."""
    indent = 0
    before_output = None    # set by the shell: stops the loader as soon as a command prints real output
    _stopping = False

    def print(self, *objects, **kwargs):
        if objects and self.before_output and not self._stopping                 and not all(isinstance(o, (Control, NewLine)) for o in objects):
            self._stopping = True
            try:
                self.before_output()
            finally:
                self._stopping = False
        # Never pad cursor-control codes: Live (the loader) uses them to redraw/erase itself,
        # and padding turns them into real blank lines, leaving stale frames on screen.
        # Only pad real content. Control codes and bare newlines (which Live emits while drawing/erasing
        # the loader) must pass through untouched: a padded newline becomes a full-width line of spaces
        # that wraps on a real terminal, and Live's erase then misses a line and leaves it on screen.
        if self.indent and objects and not any(isinstance(o, (Control, NewLine)) for o in objects):
            objects = tuple(Padding(o, (0, 0, 0, self.indent)) for o in objects)
        super().print(*objects, **kwargs)


def shimmer(msg: str, el: float, speed: float = 16, base: str = "grey58") -> Text:
    """A bright highlight that sweeps across the text, with an accent-blue glow around it."""
    out = Text()
    pos = (el * speed) % (len(msg) + 10) - 5
    for i, ch in enumerate(msg):
        d = abs(i - pos)
        out.append(ch, style="bold white" if d < 1.5 else (f"bold {theme.ACCENT}" if d < 4 else base))
    return out


class Loader:
    """Two-line loading animation.

    Line 1: braille spinner + a shimmering title + elapsed time.
    Line 2: a shimmering "loading..." (switches to the current step) plus a bouncing bar.
    """
    BAR = 18      # bar width
    SEG = 5       # width of the bright segment

    def __init__(self, console):
        self.console = console
        self.title = "Working…"
        self.detail = "loading"
        self.live: Live | None = None
        self.t0 = 0.0

    def set_title(self, msg: str) -> None:
        self.title, self.detail = msg, "loading"

    def set(self, msg: str) -> None:
        """Current step (what ctx.step() reports) — shown on the second line."""
        self.detail = msg.rstrip("…. ") or "loading"

    def __rich__(self):
        el = time.time() - self.t0
        line1 = Text()
        line1.append(_FRAMES[int(el * 12) % len(_FRAMES)] + " ", style=f"bold {theme.ACCENT}")
        line1.append_text(shimmer(self.title, el))
        line1.append(f"  {el:.1f}s", style="grey39")

        span = self.BAR - self.SEG
        p = (el * 14) % (2 * span)
        p = p if p < span else 2 * span - p            # bounce left <-> right
        bar = Text()
        for i in range(self.BAR):
            on = p <= i < p + self.SEG
            bar.append("━", style=f"bold {theme.ACCENT}" if on else "grey23")
        dots = "." * (int(el * 3) % 4)
        line2 = Text("  ⎿ ", style="grey42")
        line2.append_text(shimmer(self.detail + dots.ljust(3), el + 0.6, speed=12, base=theme.ACCENT))
        line2.append("  ")
        line2.append_text(bar)
        return Group(line1, line2)

    def start(self) -> None:
        self.t0 = time.time()
        self.live = Live(self, console=self.console, refresh_per_second=20, transient=True)
        self.live.start()

    def stop(self) -> None:
        if self.live:
            self.live.stop()
            self.live = None


# ------------------------------------------------------------------ header + boot
def header(console, ctx, animate: bool = True) -> None:
    """Animated welcome: the cat logo builds up row by row next to the app info."""
    logo = pixel.cat_logo_rows()
    blank = Text(" " * pixel.CAT_WIDTH)
    cookie = "cookie ✓" if ctx.cfg.cookie else "no cookie"
    title = Text.assemble(("Rbx Helper ", "bold"), (f"v{VERSION}", "grey50"))
    if theme.is_evil():
        title.append("  † evil mode", style=f"bold {theme.ACCENT}")
    info = [
        title,
        Text(f"Roblox · Rolimons · {cookie}", style="grey62"),
        Text(os.getcwd(), style="grey62"),
    ]

    def frame(k: int):
        g = Table.grid(padding=(0, 2))
        g.add_column(); g.add_column()
        left = Text("\n").join(logo[:k] + [blank] * (len(logo) - k))
        right = Text("\n").join([Text("")] + info[: max(0, k - 1)])
        g.add_row(left, right)
        return g

    if not animate:
        console.print(frame(len(logo) + 1))
        console.print()
        return
    with Live(frame(0), console=console, refresh_per_second=30, transient=False) as live:
        for k in range(1, len(logo) + 1):
            live.update(frame(k), refresh=True)
            time.sleep(0.06)
        live.update(frame(len(logo) + 1), refresh=True)
    console.print()


def tip_line(console) -> None:
    console.print(Text.assemble(("┃ ", theme.ACCENT), ("Tip: ", "bold"), (random.choice(tips()), "grey62")))
    console.print()


def boot(console, checks: list) -> None:
    """Animated checklist. Each check is (label, fn) where fn() -> None (pending) or (ok, detail)."""
    t0 = time.time()
    done: dict[int, tuple[bool, str]] = {}

    def view():
        el = time.time() - t0
        lines = []
        for i, (label, _) in enumerate(checks):
            if i in done:
                ok, detail = done[i]
                lines.append(Text.assemble(("  ✓ " if ok else "  ! ", "green" if ok else "yellow"),
                                           (label, "white"), (f"  {detail}", "grey50")))
            else:
                lines.append(Text.assemble((f"  {_FRAMES[int(el * 12) % len(_FRAMES)]} ", theme.ACCENT),
                                           (label, "grey62")))
        return Group(*lines)

    with Live(view(), console=console, refresh_per_second=24, transient=True) as live:
        while len(done) < len(checks) and time.time() - t0 < 4.0:
            for i, (_, fn) in enumerate(checks):
                if i not in done:
                    r = fn()
                    if r is not None:
                        done[i] = r
            live.update(view())
            time.sleep(0.05)
    # leave a compact summary behind
    for i, (label, _) in enumerate(checks):
        ok, detail = done.get(i, (False, "slow — continuing in background"))
        console.print(Text.assemble(("  ✓ " if ok else "  ! ", "green" if ok else "yellow"),
                                    (label, "white"), (f"  {detail}", "grey50")))
    console.print()


# ------------------------------------------------------------------ prompt chrome
def rule(color: str = "#3a3a3a") -> str:
    return f"<rule>{'─' * max(10, shutil.get_terminal_size((100, 20)).columns - 1)}</rule>"
