"""Terminal pixel art: half-block rendering for the cat logo and Roblox avatar images.

Each text cell shows two vertical pixels using '▀' (top = foreground, bottom = background).
"""
from __future__ import annotations

import io

from rich.style import Style
from rich.text import Text

from . import theme

Pixel = tuple[int, int, int] | None


def _hex(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _c(p: tuple[int, int, int]) -> str:
    return f"rgb({p[0]},{p[1]},{p[2]})"


def render_rows(px: list[list[Pixel]]) -> list[Text]:
    """Turn a pixel grid into one rich Text per two pixel-rows."""
    h = len(px)
    w = len(px[0]) if h else 0
    out: list[Text] = []
    for y in range(0, h, 2):
        t = Text(no_wrap=True)
        for x in range(w):
            top = px[y][x]
            bot = px[y + 1][x] if y + 1 < h else None
            if top is None and bot is None:
                t.append(" ")
            elif bot is None:
                t.append("▀", Style(color=_c(top)))
            elif top is None:
                t.append("▄", Style(color=_c(bot)))
            elif top == bot:
                t.append("█", Style(color=_c(top)))
            else:
                t.append("▀", Style(color=_c(top), bgcolor=_c(bot)))
        out.append(t)
    return out


# ---- the mascot: a Roblox-style block with a cat face (the dark "hole" doubles as its mouth)
_CAT = [
    "..BB........BB..",
    "..BBB......BBB..",
    "..BBBBBBBBBBBB..",
    "..BBBBBBBBBBBB..",
    "..BWWBBBBBBWWB..",
    "..BWKBBBBBBKWB..",
    "WWBBBBBPPBBBBBWW",
    ".WBBBBBKKBBBBBW.",
    "..BBBBBKKBBBBB..",
    "................",
]


# Evil twin: red horns, angled brows (dark), glowing red eyes, fangs under the mouth.
_CAT_EVIL = [
    ".H............H.",
    ".HH..........HH.",
    "..HBBBBBBBBBBH..",
    "..BBBBBBBBBBBB..",
    "..BKBBBBBBBBKB..",
    "..BBKRBBBBRKBB..",
    "WWBBRRBBBBRRBBWW",
    ".WBBBBBPPBBBBBW.",
    "..BBBBBKKBBBBB..",
    "..BBBBFKKFBBBB..",
]
CAT_LETTERS = {"B", "W", "K", "P", "H", "R", "F", "."}


def cat_grid() -> list[str]:
    return _CAT_EVIL if theme.is_evil() else _CAT


def cat_logo_rows() -> list[Text]:
    if theme.is_evil():
        pal = {"B": _hex(theme.CAT_BODY), "W": _hex(theme.CAT_EYE_WHITE), "K": _hex(theme.CAT_PUPIL),
               "P": _hex(theme.CAT_NOSE), "H": _hex(theme.CAT_HORN), "R": _hex(theme.CAT_EYE),
               "F": _hex(theme.CAT_FANG), ".": None}
    else:
        pal = {"B": _hex(theme.CAT_BODY), "W": _hex(theme.CAT_EYE_WHITE), "K": _hex(theme.CAT_PUPIL),
               "P": _hex(theme.CAT_NOSE), ".": None}
    return render_rows([[pal[ch] for ch in row] for row in cat_grid()])


CAT_WIDTH = len(_CAT[0])


# ---- images
def image_rows(data: bytes, max_w: int, max_h: int, crop: bool = True) -> list[Text]:
    """Decode PNG bytes and render them as terminal rows (max_h counts *pixels*, 2 per text row)."""
    from PIL import Image  # imported lazily so the rest of the app works without Pillow

    im = Image.open(io.BytesIO(data)).convert("RGBA")
    if crop:
        bbox = im.getchannel("A").point(lambda a: 255 if a > 20 else 0).getbbox()
        if bbox:
            im = im.crop(bbox)
    w, h = im.size
    scale = min(max_w / w, max_h / h)
    nw, nh = max(1, round(w * scale)), max(2, round(h * scale))
    nh += nh % 2
    im = im.resize((nw, nh), Image.Resampling.LANCZOS)
    flat = list(im.getdata())
    px: list[list[Pixel]] = []
    for y in range(nh):
        row = []
        for x in range(nw):
            r, g, b, a = flat[y * nw + x]
            row.append((r, g, b) if a >= 110 else None)
        px.append(row)
    return render_rows(px)
