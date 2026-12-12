"""Single source of truth for the UI look: palettes (normal / evil), plus table/panel factories.

Read colors as `theme.ACCENT` etc. at call time (never `from .theme import ACCENT`): `set_mode`
swaps them in place, so the whole UI recolors live when evil mode is toggled.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from rich import box
from rich.panel import Panel
from rich.table import Table

PALETTES: dict[str, dict[str, str]] = {
    "normal": {
        "ACCENT": "#3058F8", "ACCENT_SOFT": "#1c2c66", "GRID": "#3a3a3a", "DIM": "#8a8a8a",
        "MENU_BG": "#262626", "MENU_FG": "#d0d0d0", "MENU_META": "#808080", "MENU_META_CUR": "#dfe6ff",
        "OK": "green", "WARN": "yellow", "BAD": "red", "VERIFIED": "bright_blue", "GROUPS": "bright_blue",
        "CAT_BODY": "#3058F8", "CAT_EYE_WHITE": "#ebebf2", "CAT_PUPIL": "#0c1026", "CAT_NOSE": "#ff8fb1",
        "CAT_HORN": "#3058F8", "CAT_EYE": "#ebebf2", "CAT_FANG": "#ebebf2",
    },
    "evil": {
        "ACCENT": "#C8102E", "ACCENT_SOFT": "#3a0a12", "GRID": "#2e2e2e", "DIM": "#9a9a9a",
        "MENU_BG": "#1c1c1c", "MENU_FG": "#bdbdbd", "MENU_META": "#5a5a5a", "MENU_META_CUR": "#ffd6dc",
        "OK": "#9a9a9a", "WARN": "#e0a030", "BAD": "#ff3b3b", "VERIFIED": "#C8102E", "GROUPS": "#9a9a9a",
        "CAT_BODY": "#555555", "CAT_EYE_WHITE": "#7a7a7a", "CAT_PUPIL": "#151515", "CAT_NOSE": "#7A0F1C",
        "CAT_HORN": "#C8102E", "CAT_EYE": "#ff2a3d", "CAT_FANG": "#f2f2f2",
    },
}
TOKENS = tuple(PALETTES["normal"])

# Defaults so static analysis sees the names; _apply() overwrites them.
MODE = "normal"
ACCENT = ACCENT_SOFT = GRID = DIM = MENU_BG = MENU_FG = MENU_META = MENU_META_CUR = ""
OK = WARN = BAD = VERIFIED = GROUPS = ""
CAT_BODY = CAT_EYE_WHITE = CAT_PUPIL = CAT_NOSE = CAT_HORN = CAT_EYE = CAT_FANG = ""

_CONFIG_FILE = Path.home() / ".rbxhelper" / "config.json"


def _apply(mode: str) -> None:
    g = globals()
    for k, v in PALETTES[mode].items():
        g[k] = v
    g["MODE"] = mode


def set_mode(mode: str) -> None:
    """Switch palette for this process. Persisting it is the caller's job (config `evil`)."""
    if mode not in PALETTES:
        raise ValueError(f"unknown theme mode: {mode}")
    _apply(mode)


def is_evil() -> bool:
    return MODE == "evil"


def initial_mode(argv: list[str] | None = None, env: dict | None = None, saved: bool | None = None) -> str:
    """--evil / RBXHELPER_EVIL=1 force evil for this session; otherwise the saved config decides."""
    argv = sys.argv if argv is None else argv
    env = os.environ if env is None else env
    if "--evil" in argv or env.get("RBXHELPER_EVIL", "") in ("1", "true", "yes"):
        return "evil"
    if saved is None:
        try:
            saved = bool(json.loads(_CONFIG_FILE.read_text("utf-8")).get("evil", False))
        except (OSError, ValueError, AttributeError):
            saved = False
    return "evil" if saved else "normal"


_apply(initial_mode())


def table(**kw) -> Table:
    """Consistent result table: rounded grey frame, accent header, left-aligned bold title."""
    kw.setdefault("box", box.ROUNDED)
    kw.setdefault("border_style", GRID)
    kw.setdefault("header_style", f"bold {ACCENT}")
    kw.setdefault("title_style", "bold")
    kw.setdefault("title_justify", "left")
    return Table(**kw)


def panel(renderable, **kw) -> Panel:
    """Consistent result panel: rounded accent frame, left-aligned title."""
    kw.setdefault("box", box.ROUNDED)
    kw.setdefault("border_style", ACCENT)
    kw.setdefault("title_align", "left")
    kw.setdefault("padding", (0, 2))                # (1, 2) read as airy gaps inside dense tables
    return Panel(renderable, **kw)
