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


MAX_TAGS = 10
MAX_NOTE = 200


def normalize(entry) -> dict | None:
    """A watchlist row with every optional field filled; None if the row is unusable.
    Old rows only have id + name and load fine."""
    if not isinstance(entry, dict):
        return None
    uid, name = entry.get("id"), entry.get("name")
    if isinstance(uid, bool) or not isinstance(uid, int) or uid <= 0 or not isinstance(name, str) or not name:
        return None
    tags = entry.get("tags") if isinstance(entry.get("tags"), list) else []
    tags = [t.strip().lower()[:24] for t in tags if isinstance(t, str) and t.strip()][:MAX_TAGS]
    note = entry.get("note") if isinstance(entry.get("note"), str) else ""
    return {"id": uid, "name": name, "tags": list(dict.fromkeys(tags)), "note": note[:MAX_NOTE],
            "paused": entry.get("paused") is True}


def load() -> list[dict]:
    try:
        raw = json.loads(WATCH_FILE.read_text("utf-8"))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    return [e for e in (normalize(x) for x in raw) if e]


def find(key: str, items: list[dict] | None = None) -> dict | None:
    key = key.lower().lstrip("@")
    for u in (load() if items is None else items):
        if str(u["id"]) == key or u["name"].lower() == key:
            return u
    return None


def update(key: str, change) -> dict | None:
    """Apply change(entry) to one row (by id or name) and save. Returns the row, or None if not found."""
    items = load()
    u = find(key, items)
    if u is None:
        return None
    change(u)
    save(items)
    return u


# ---- import / export (pure validation + thin file wrappers)
EXPORT_VERSION = 1


def export_doc(items: list[dict]) -> dict:
    return {"version": EXPORT_VERSION, "players": [dict(u) for u in items]}


def plan_import(doc, existing: list[dict], cap: int = MAX_WATCH) -> tuple[list[dict], list[str], list[str]]:
    """What importing `doc` would do, without touching disk: (rows to add, skipped notes, invalid notes).
    Raises ValueError if the document itself isn't a watchlist export."""
    if isinstance(doc, list):
        rows = doc                                   # a bare list of rows is accepted too
    elif isinstance(doc, dict) and isinstance(doc.get("players"), list):
        if doc.get("version") not in (None, EXPORT_VERSION):
            raise ValueError(f"unsupported export version {doc.get('version')!r}")
        rows = doc["players"]
    else:
        raise ValueError("not a watchlist export (expected {\"version\":1,\"players\":[...]})")
    have = {u["id"] for u in existing}
    room = cap - len(existing)
    add, skipped, invalid = [], [], []
    for i, raw in enumerate(rows, 1):
        e = normalize(raw)
        if e is None:
            invalid.append(f"row {i}: needs a positive integer id and a name")
            continue
        if e["id"] in have:
            skipped.append(f"{e['name']}: already on the watchlist")
            continue
        if len(add) >= room:
            skipped.append(f"{e['name']}: watchlist is full ({cap})")
            continue
        have.add(e["id"])
        add.append(e)
    return add, skipped, invalid


# ---- quiet hours (pure)
def parse_quiet(spec: str) -> tuple[int, int]:
    """'23:00-07:00' -> (1380, 420) minutes of the day. Raises ValueError on anything else."""
    try:
        a, b = spec.strip().split("-")
        out = []
        for part in (a, b):
            hh, mm = part.strip().split(":")
            h, m = int(hh), int(mm)
            if not (0 <= h <= 23 and 0 <= m <= 59):
                raise ValueError
            out.append(h * 60 + m)
    except ValueError:
        raise ValueError(f"quiet hours must look like 23:00-07:00, got '{spec}'") from None
    if out[0] == out[1]:
        raise ValueError("quiet hours start and end can't be the same time")
    return out[0], out[1]


def in_quiet_hours(minute_of_day: int, spec: str) -> bool:
    """True if minute_of_day falls inside the window. Windows may cross midnight. Bad/empty spec = never quiet."""
    if not spec:
        return False
    try:
        start, end = parse_quiet(spec)
    except ValueError:
        return False
    if start < end:
        return start <= minute_of_day < end
    return minute_of_day >= start or minute_of_day < end


# ---- summaries (pure)
def summarize(events: list[dict], since_ts: float) -> dict:
    """Per-player counts by event kind since `since_ts`, plus each player's latest event."""
    out: dict = {}
    for e in events:
        if not isinstance(e, dict) or (e.get("ts") or 0) < since_ts:
            continue
        key = e.get("uid") or e.get("user")
        row = out.setdefault(key, {"name": e.get("user", "?"), "counts": {}, "last": None})
        k = e.get("kind", "?")
        row["counts"][k] = row["counts"].get(k, 0) + 1
        if row["last"] is None or e["ts"] >= row["last"]["ts"]:
            row["last"] = e
            row["name"] = e.get("user", row["name"])
    return out


def events_since(since_ts: float) -> list[dict]:
    """Every logged event at or after since_ts (streams the log)."""
    out = []
    try:
        with EVENTS_FILE.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and (e.get("ts") or 0) >= since_ts:
                    out.append(e)
    except OSError:
        pass
    return out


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
    items.append({"id": user["id"], "name": user["name"], "tags": [], "note": "", "paused": False})
    save(items)
    return True


def remove(key: str) -> dict | None:
    items = load()
    u = find(key, items)
    if u is None:
        return None
    items.remove(u)
    save(items)
    return u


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
    from .watcher import app_dir, self_command
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen(self_command("--dashboard", "--owner", str(os.getpid())),
                     creationflags=flags, cwd=app_dir())


def rename(uid: int, name: str) -> None:
    """Keep the stored name current when a watched player changes username."""
    items = load()
    for u in items:
        if u["id"] == uid and u["name"] != name:
            u["name"] = name
            save(items)
            return
