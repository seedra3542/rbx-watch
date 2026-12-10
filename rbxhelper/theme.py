"""Single source of truth for the UI look: accent color plus table/panel factories."""
from rich import box
from rich.panel import Panel
from rich.table import Table

ACCENT = "#3058F8"
GRID = "#3a3a3a"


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
    kw.setdefault("padding", (1, 2))
    return Panel(renderable, **kw)
