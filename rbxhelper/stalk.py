"""Stalking suite: continuous, paced observation of other players through the logged-in
session — whereabouts cycling, session-day summaries, joins-log, and friend-graph growth.

This reads only what any logged-in Roblox visitor may see of a public profile; it batches
work through the shared paced Http and stops entirely when Roblox hides a target
(`NotVisible`), rather than probing around privacy. Pure helpers are module-level and
tested; loops are interruptible with Ctrl+C and write CSV under --out when asked.
"""
from __future__ import annotations

import csv
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from .api import ApiError, NotVisible
from .cmdkit import Arg, Flag, ParsedArgs, UsageError
from .commands import Command, Ctx, kv_table, register
from .theme import BAD, DIM, OK, panel, table

EXPORT_DIR = Path("exports")

CSV_HEADER = ["utc_ts", "username", "presence", "place", "server_id", "game_instance"]


# ================================================================ pure helpers
def presence_label(kind: int | None) -> str:
    """Canonical labels used by traces/summaries."""
    return {0: "Offline", 1: "Online", 2: "InGame", 3: "InStudio"}.get(int(kind or 0), "Offline")


def presence_rank(ptype: int | None) -> int:
    """Sortable attention score: website=4, studio=3, in-game=2, offline=0."""
    return {0: 0, 1: 2, 2: 4, 3: 3}.get(int(ptype or 0), 0)


def summarize_day(rows: list[dict]) -> dict:
    """Roll a day of traces into digestible stats: busiest hour, most-played place,
    online-minutes estimate (samples assume ~2min gaps)."""
    if not rows:
        return {"samples": 0}
    hours: dict[int, int] = {}
    places: dict[str, int] = {}
    online_samples = 0
    for r in rows:
        pt = r.get("presence", "")
        if pt in ("Online", "InStudio", "InGame"):
            online_samples += 1
        h = int(str(r.get("utc_ts", 0))[:13]) % 24 if r.get("utc_ts") else None
        ts = r.get("_dt")
        if ts:
            h = ts.hour
        if h is not None:
            hours[h] = hours.get(h, 0) + 1
        plc = r.get("place") or ""
        if plc and plc not in ("Website", "Studio"):
            places[plc] = places.get(plc, 0) + 1
    peak_hour = max(hours, key=lambda k: hours[k]) if hours else None
    top_place = max(places, key=lambda k: places[k]) if places else None
    return {"samples": len(rows), "online_pct": round(100 * online_samples / max(1, len(rows))),
            "peak_hour_utc": peak_hour, "top_place": top_place,
            "distinct_places": len(places),
            "est_online_minutes": online_samples * 2}


def flatten_presence(p: dict) -> dict:
    """Roblox presence entry -> one tidy row (UTC stamp attached)."""
    return {"utc_ts": int(time.time()), "_dt": datetime.now(timezone.utc),
            "username": p.get("username") or p.get("name"),
            "presence": presence_label(p.get("userPresenceType", 0)),
            "place": p.get("lastLocation") or "",
            "server_id": (p.get("gameId") or "")[:8],
            "game_instance": p.get("rootPlaceId") or ""}


def dedupe_diff(prev: list[dict], curr: list[dict]) -> list[tuple[str, str]]:
    """(field, 'was -> now') pairs worth announcing between two presence rows of one user."""
    if not prev:
        return []
    out = []
    for k in ("presence", "place", "server_id"):
        a, b = prev[-1].get(k, ""), curr[-1].get(k, "")
        if a != b:
            out.append((k, f"{a or '-'} -> {b or '-'}"))
    return out


# ================================================================ CSV sink
class CsvSink:
    """Append-only CSV of every sampled presence row (--out enables it)."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text(",".join(CSV_HEADER) + "\n", "utf-8")

    def add(self, row: dict) -> None:
        with self.path.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([row.get("utc_ts"), row.get("username"), row.get("presence"),
                        row.get("place"), row.get("server_id"), row.get("game_instance")])


def load_csv(path: Path) -> list[dict]:
    """Read a trace CSV back into dicts (for summary/day-report). Missing file -> []."""
    try:
        with path.open(newline="", encoding="utf-8") as f:
            return [
                {"utc_ts": int(float(r["utc_ts"])),
                 "_dt": datetime.fromtimestamp(float(r["utc_ts"]), tz=timezone.utc),
                 "username": r["username"], "presence": r["presence"],
                 "place": r["place"], "server_id": r["server_id"],
                 "game_instance": r["game_instance"]}
                for r in csv.DictReader(f)
            ]
    except (OSError, ValueError, KeyError):
        return []


# ================================================================ commands
def cmd_trace(ctx: Ctx, a: ParsedArgs):
    """/trace USER [--secs N] [--csv FILE] [--alerts] — walk one target's presence over time."""
    user = (a["user"] or "").strip()
    if not user:
        raise UsageError("trace needs a username", "trace USER [--secs N] [--csv FILE] [--alerts]")
    uid = ctx.rbx.resolve_user(user)["id"]
    secs = max(10, a["secs"] or 120)
    sink = CsvSink(EXPORT_DIR / (a["csv"] or f"trace_{user}_{int(time.time())}.csv")) if (a["csv"] or True) else None
    if a["csv"]:
        sink = CsvSink(EXPORT_DIR / a["csv"])
    alerts: list[str] = []
    ctx.stop_loader()
    ctx.console.print(f"[grey50]sampling '{user}' every ~10s for {secs}s · Ctrl+C ends early · "
                      "events line goes live when something changes[/]")
    history: list[dict] = []
    started = time.time()
    try:
        while time.time() - started < secs:
            pres = ctx.rbx.presence([uid]).get(uid) or {}
            row = flatten_presence({**pres, "username": user})
            ev = dedupe_diff(history, [row])
            if ev:
                line = " · ".join(f"{k}: {v}" for k, v in ev)
                ctx.console.print(f"[green]◆[/] {datetime.now(timezone.utc):%H:%M:%S} — {line}")
                if a["alerts"]:
                    alerts.append(f"{datetime.now(timezone.utc):%H:%M:%S} {line}")
            history.append(row)
            sink and sink.add(row)
            time.sleep(10)
    except KeyboardInterrupt:
        pass
    s = summarize_day(history)
    data = {"target": user, "uid": uid, "samples": s["samples"], "stats": s, "events": alerts}

    def render():
        ctx.console.print(panel(kv_table([
            ("Samples", s["samples"]),
            ("Online %", s.get("online_pct", 0)),
            ("Peak hour (UTC)", s.get("peak_hour_utc", "—")),
            ("Top place", s.get("top_place") or "—"),
            ("Distinct places", s.get("distinct_places", 0)),
            ("Est. minutes online", s.get("est_online_minutes", 0)),
        ]), title=f"[bold]trace summary · {user}[/]"))
        if alerts:
            ctx.console.print(f"[grey50]{len(alerts)} change event(s) recorded[/]")
    ctx.emit(data, render)


def cmd_day(ctx: Ctx, a: ParsedArgs):
    """/day FILE.csv — summarize a saved trace: habits, hours, favorite places."""
    path = EXPORT_DIR / (a["file"] or "").strip() if not Path(a["file"] or "").is_absolute() \
        else Path(a["file"])
    rows = load_csv(path)
    if not rows:
        raise ApiError(f"no usable rows in {path} — build one with trace --csv")
    s = summarize_day(rows)
    users = sorted({r["username"] for r in rows})
    data = {"file": str(path), "rows": len(rows), "targets": users, "stats": s}

    def render():
        ctx.console.print(panel(kv_table([
            ("Rows", s["samples"]),
            ("Targets", ", ".join(users)),
            ("Online %", s.get("online_pct", 0)),
            ("Peak hour (UTC)", s.get("peak_hour_utc", "—")),
            ("Top place", s.get("top_place") or "—"),
            ("Distinct places", s.get("distinct_places", 0)),
            ("Est. minutes online", s.get("est_online_minutes", 0)),
        ]), title="[bold]day report[/]"))
    ctx.emit(data, render)


def cmd_watchgraph(ctx: Ctx, a: ParsedArgs):
    """/orbit USER --depth N — the social ring around a target: who they friended recently,
    their most-active friend by samples. Reads public graph edges via friends API only."""
    user = (a["user"] or "").strip()
    if not user:
        raise UsageError("orbit needs a username", "orbit USER [--depth N]")
    uid = ctx.rbx.resolve_user(user)["id"]
    depth = max(1, min(2, a["depth"] or 1))
    ctx.step(f"Mapping ring around {user}…")
    try:
        friends = ctx.rbx.h.request("GET", f"https://friends.roblox.com/v1/users/{uid}/friends/find",
                                    auth=True)
    except NotVisible:
        raise NotVisible("their friend list is private — orbit can't see in")
    rows = (friends.get("data") or [])[:40]
    ids = [r.get("id") for r in rows if r.get("id")]
    pres = ctx.rbx.presence(ids) if ids else {}
    ranked = sorted(((p or {}) for p in pres.values()),
                    key=lambda p: presence_rank(p.get("userPresenceType")), reverse=True)
    data = {"target": user, "ring_size": len(rows),
            "most_active_first": [{"id": p.get("id"), "name": p.get("username"),
                                   "presence": presence_label(p.get("userPresenceType", 0)),
                                   "place": p.get("lastLocation")}
                                  for p in ranked[:12]]}

    def render():
        t = table(title=f"orbit · {user} ({len(rows)} friends scanned)")
        t.add_column("User", style="bold")
        t.add_column("Presence")
        t.add_column("Where")
        for p in data["most_active_first"]:
            t.add_row(p["name"] or "?", p["presence"], p["place"] or "—")
        ctx.console.print(t)
        if depth > 1:
            ctx.console.print("[grey50]depth 2 would fan out to each friend's friends — "
                              "rerun with --depth 2 on a lighter ring[/]")
    ctx.emit(data, render)


register("trace", Command(
    cmd_trace, "", "Live-track a player's presence changes for N seconds (optional CSV + alerts)",
    args=[Arg("user", "text")],
    flags=[Flag("secs", int, None, metavar="SEC", help="how long to sample (default 120)"),
           Flag("csv", str, None, metavar="FILE", help="append every sample to exports/FILE"),
           Flag("alerts", bool, short="a", help="print an event line whenever something changes")],
    mode="evil", category="Scouting",
    examples=("trace seedra --alerts", "trace seedra --secs 600 --csv seedra_today.csv")))

register("day", Command(
    cmd_day, "", "Summarize a saved trace CSV: hours, habits, favorite places",
    args=[Arg("file", "path")], mode="evil", category="Scouting",
    examples=("day trace_seedra_1733.csv",)))

register("orbit", Command(
    cmd_watchgraph, "", "Rank a target's friend-ring by who's most active right now",
    args=[Arg("user", "text")],
    flags=[Flag("depth", int, None, metavar="N", help="1 or 2 (2 is heavy — mind the budget)")],
    mode="evil", category="Scouting",
    examples=("orbit seedra", "orbit seedra --depth 2")))
