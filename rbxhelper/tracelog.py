"""Per-player rolling presence traces for the watch engine + dashboard traces view.

Storage: one JSONL file per watched player (traces/<uid>.jsonl), rotated when > MAX_ROWS.
Each row: {"ts","p","loc","srv","rp"}. Written by watcher.step() every poll; read by the
dashboard's traces mode and by `watchlist trace`/`watchlist day`.
"""
from __future__ import annotations

import json
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from .config import CONFIG_DIR

TRACE_DIR = CONFIG_DIR / "traces"
MAX_ROWS = 3000          # per player, roughly a week of 3-min sampling before rotation

LABELS = {0: "Offline", 1: "Online", 2: "InGame", 3: "InStudio"}
RANK = {0: 0, 1: 2, 2: 4, 3: 3}


def row(ts: float, ptype: int | None, loc: str = "", srv: str = "", rp: int | None = None) -> dict:
    """One normalized trace sample. Server ids are trimmed for table neatness."""
    return {"ts": round(float(ts), 3), "p": int(ptype or 0),
            "loc": (loc or "")[:60], "srv": (srv or "")[:8], "rp": rp or None}


def append(uid: int, r: dict) -> None:
    TRACE_DIR.mkdir(exist_ok=True)
    f = TRACE_DIR / f"{uid}.jsonl"
    with f.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(r) + "\n")
    _rotate_if_huge(f)


def _rotate_if_huge(f: Path) -> None:
    try:
        if f.stat().st_size < 1_500_000:          # ~1.5MB ≈ far more than MAX_ROWS rows
            return
        lines = f.read_text(encoding="utf-8").splitlines()
        keep = lines[-MAX_ROWS:]
        tmp = f.with_suffix(".tmp")
        tmp.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
        tmp.replace(f)
    except OSError:
        pass


def load(uid: int, limit: int | None = None) -> list[dict]:
    f = TRACE_DIR / f"{uid}.jsonl"
    try:
        lines = f.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    if limit:
        lines = lines[-limit:]
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def clear(uid: int) -> bool:
    try:
        (TRACE_DIR / f"{uid}.jsonl").unlink()
        return True
    except OSError:
        return False


def tracked_uids() -> list[int]:
    if not TRACE_DIR.is_dir():
        return []
    out = []
    for f in TRACE_DIR.glob("*.jsonl"):
        try:
            out.append(int(f.stem))
        except ValueError:
            continue
    return sorted(out)


# ================================================================ pure analysis
def summarize(rows: list[dict], *, buckets: int = 24) -> dict:
    """Habit profile of a trace: pct online, peak bucket-hour, top places, streaks, server churn."""
    if not rows:
        return {"samples": 0}
    online = sum(1 for r in rows if r["p"] in (1, 2, 3))
    hours: dict[int, int] = {}
    places: dict[str, int] = {}
    servers: set[str] = set()
    for r in rows:
        if r["p"]:
            dt = datetime.fromtimestamp(r["ts"], tz=timezone.utc)
            hours[dt.hour] = hours.get(dt.hour, 0) + 1
        if r["p"] == 2 and r.get("loc"):
            places[r["loc"]] = places.get(r["loc"], 0) + 1
        if r.get("srv"):
            servers.add(r["srv"])
    peak = max(hours, key=lambda k: hours[k]) if hours else None
    top = sorted(places.items(), key=lambda kv: -kv[1])[:5]
    longest, cur, prev_ts = 0, 0, None
    for r in rows:
        if r["p"]:
            cur = cur + 1 if prev_ts is not None and r["ts"] - prev_ts <= 2.5 * 60 else 1
            longest = max(longest, cur)
        else:
            cur = 0
        prev_ts = r["ts"]
    return {"samples": len(rows),
            "online_pct": round(100 * online / len(rows)),
            "peak_hour_utc": peak,
            "top_places": top,
            "servers_seen": len(servers),
            "longest_online_streak_min": round(longest * 2.5) if longest else 0}


def events_between(rows: list[dict], t0: float, t1: float) -> list[tuple[float, str, str]]:
    """Transitions within a window: ('went online', 'Adopt Me'), ('changed server', ...)."""
    out = []
    prev = None
    for r in rows:
        if not (t0 <= r["ts"] <= t1):
            prev = r
            continue
        if prev is not None:
            if r["p"] != prev["p"]:
                a, b = LABELS.get(prev["p"], "?"), LABELS.get(r["p"], "?")
                if b != "Offline" and a == "Offline":
                    out.append((r["ts"], "came online", r["loc"] or ""))
                elif b == "Offline":
                    out.append((r["ts"], "went offline", ""))
                else:
                    out.append((r["ts"], f"{a} -> {b}", r["loc"] or ""))
            elif r["p"] == 2 and r.get("srv") and r["srv"] != prev.get("srv"):
                out.append((r["ts"], "changed server", r["loc"] or ""))
        prev = r
    return out


def active_score(rows: list[dict]) -> float:
    """0..100 recency-weighted activity — dashboard sorts the traces column by this."""
    if not rows:
        return 0.0
    now = time.time() if (time := __import__("time")) else 0
    score = 0.0
    for r in rows[-40:]:
        age_min = max(0.0, (now - r["ts"]) / 60)
        decay = max(0.0, 1 - age_min / 720)          # half-life-ish over 12h
        score += RANK.get(r["p"], 0) * decay
    return round(score, 1)
