"""Watchlist storage + control of the separate dashboard terminal."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .config import CONFIG_DIR

WATCH_FILE = CONFIG_DIR / "watchlist.json"
EVENTS_FILE = CONFIG_DIR / "events.jsonl"
ALIVE_FILE = CONFIG_DIR / "dashboard.alive"
STOP_FILE = CONFIG_DIR / "dashboard.stop"
MAX_WATCH = 50


def load() -> list[dict]:
    try:
        return json.loads(WATCH_FILE.read_text("utf-8"))
    except Exception:
        return []


def save(items: list[dict]) -> None:
    CONFIG_DIR.mkdir(exist_ok=True)
    tmp = WATCH_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items), "utf-8")
    os.replace(tmp, WATCH_FILE)           # atomic: the dashboard may be reading it


def add(user: dict) -> bool:
    items = load()
    if any(u["id"] == user["id"] for u in items):
        return False
    if len(items) >= MAX_WATCH:
        raise ValueError(f"watchlist is full ({MAX_WATCH})")
    items.append({"id": user["id"], "name": user["name"]})
    save(items)
    return True


def remove(key: str) -> dict | None:
    items = load()
    for u in items:
        if str(u["id"]) == key or u["name"].lower() == key.lower().lstrip("@"):
            items.remove(u)
            save(items)
            return u
    return None


def log_event(ev: dict) -> None:
    try:
        CONFIG_DIR.mkdir(exist_ok=True)
        with EVENTS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev) + "\n")
    except OSError:
        pass


def recent_events(n: int = 20) -> list[dict]:
    """Last n events, reading only the tail of the log (it is read several times a second)."""
    try:
        with EVENTS_FILE.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 256 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()
        if size > 256 * 1024:
            lines = lines[1:]                   # first line may be cut in half
        out = []
        for x in lines[-n:]:
            try:
                out.append(json.loads(x))
            except ValueError:
                pass
        return out
    except OSError:
        return []


def events_for(uid: int | None, name: str = "") -> list[dict]:
    """Every logged event for one player, oldest first (streams the whole log).
    Matches by user id; events written before ids were logged fall back to the name."""
    name = name.lower()
    out = []
    try:
        with EVENTS_FILE.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if (uid is not None and e.get("uid") == uid) or \
                        ((uid is None or "uid" not in e) and name and e.get("user", "").lower() == name):
                    out.append(e)
    except OSError:
        pass
    return out


def trim_events(keep: int = 60000) -> None:
    """Keep the event log from growing forever (~60k events of history is kept)."""
    try:
        if EVENTS_FILE.stat().st_size > 12 * 1024 * 1024:
            lines = EVENTS_FILE.read_text("utf-8").splitlines()[-keep:]
            tmp = EVENTS_FILE.with_suffix(".tmp")
            tmp.write_text("\n".join(lines) + "\n", "utf-8")
            os.replace(tmp, EVENTS_FILE)
    except OSError:
        pass


def dashboard_alive() -> bool:
    """True only while a dashboard window really exists. Closing it with the window's X kills
    the process before it can delete ALIVE_FILE, so a recent file alone isn't proof."""
    try:
        if time.time() - ALIVE_FILE.stat().st_mtime > 20:
            return False
        pid = int(ALIVE_FILE.read_text().strip() or 0)
    except (OSError, ValueError):
        return False                          # old-format file (a timestamp) or unreadable
    if pid_alive(pid):
        return True
    ALIVE_FILE.unlink(missing_ok=True)        # leftover from a window that was killed
    return False


def request_stop() -> None:
    CONFIG_DIR.mkdir(exist_ok=True)
    STOP_FILE.write_text("1")


def pid_alive(pid: int) -> bool:
    """True while process `pid` is still running."""
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x00100000, False, pid)        # SYNCHRONIZE
        if not h:
            return False
        try:
            return k32.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT -> still running
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def launch_dashboard() -> None:
    """Open the dashboard in its own console window, tied to this console's lifetime."""
    main = Path(__file__).resolve().parent.parent / "main.py"
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen([sys.executable, str(main), "--dashboard", "--owner", str(os.getpid())],
                     creationflags=flags, cwd=str(main.parent))


def rename(uid: int, name: str) -> None:
    """Keep the stored name current when a watched player changes username."""
    items = load()
    for u in items:
        if u["id"] == uid and u["name"] != name:
            u["name"] = name
            save(items)
            return
