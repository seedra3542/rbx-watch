"""Evil mode: the red/grey theme toggle and the upgraded command set.

Importing this module registers `evil` and attaches evil-mode variants to `watchlist`, `watch`
and `scout` (Command.evil). In normal mode the classic commands run unchanged.

Everything here reads only what Roblox returns to your account, same as the rest of the app.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from rich import box
from rich.console import Group
from rich.live import Live
from rich.text import Text

from . import theme, watchlist, weblogin
from .api import ApiError
from .cmdkit import Arg, Flag, ParsedArgs, UsageError, split_flags, usage_line
from .commands import COMMANDS, Command, Ctx, register, status_text, user_link
from .config import HISTORY_FILE
from .scouting import EXPORT_DIR, cmd_watchlist, complete_watchlist
from .theme import panel, table
from .tools import collect_scout, render_scout, scout_data

MAX_MULTI = 20
WATCH_KINDS = ("game", "online", "offline", "studio")


# ====================================================================== toggle
def set_evil(ctx: Ctx, on: bool) -> None:
    """Persist the mode, recolor everything in place, and redraw the header."""
    from .commands import cmd_clear
    from . import hardening
    ctx.cfg.evil = on
    hard_rep = hardening.apply(ctx.cfg) if on else None
    ctx.cfg.save()
    # tokens typed in normal mode leave no trace either; the check is cheap
    hardening.scrub_history(HISTORY_FILE, ctx.cfg.cookie)
    theme.set_mode("evil" if on else "normal")
    cmd_clear(ctx, [])
    if on:
        ctx.console.print(Text.assemble(("† ", f"bold {theme.ACCENT}"), ("evil mode on", "bold"),
                                        ("  · upgraded: watchlist, watch, scout, login", "grey50")))
        ctx.console.print(Text.assemble(("  hardened: ", f"bold {theme.ACCENT}"),
                                        ("slow polling (≥30s, depth light) · throttled requests · "
                                         "browser-style headers · history scrubbed of cookies",
                                         "grey50")))
        for line in (hard_rep.changes if hard_rep else []):
            ctx.console.print(f"  [grey50]· {line}[/]")
    else:
        ctx.console.print("[grey50]evil mode off — classic commands and colors are back[/]")


def cmd_evil(ctx: Ctx, a: ParsedArgs):
    state = a.get("state")
    set_evil(ctx, (not theme.is_evil()) if state is None else state == "on")


# ====================================================================== watchlist+
def _wl_target(key: str) -> dict:
    u = watchlist.find(key)
    if u is None:
        raise ApiError(f"'{key}' isn't on your watchlist")
    return u


def _wl_list(ctx: Ctx, tag: str | None) -> None:
    wl = watchlist.load()
    shown = [u for u in wl if tag is None or tag in u["tags"]]
    ctx.stop_loader()
    if not wl:
        ctx.console.print("[grey50]Your watchlist is empty.[/] Add someone: [bold]watchlist add <user>[/]")
        return
    if not shown:
        ctx.console.print(f"[grey50]Nobody on your watchlist is tagged '{tag}'.[/]")
        return
    # live presence for everyone shown (paced, one batched call — EVIL upgrade over the
    # classic watchlist which is just a static storage table)
    ids = [u["id"] for u in shown]
    ctx.step("Reading live presence…")
    try:
        pres = ctx.rbx.presence(ids)
    except ApiError:
        pres = {}
    place_to_name = {}
    rps = [p.get("rootPlaceId") for p in pres.values() if p.get("rootPlaceId")]
    if rps:
        try:
            games = ctx.rbx.games_info(rps)          # universe details: real names
            for g in games or []:
                if g.get("rootPlaceId"):
                    place_to_name[g["rootPlaceId"]] = g.get("name") or ""
        except ApiError:
            pass
    title = f"Watchlist ({len(shown)}" + (f" tagged '{tag}' of {len(wl)}" if tag else "") + ")"
    t = table(title=title)
    t.add_column("Player", style="bold")
    t.add_column("Presence")
    t.add_column("Game / Where", style=theme.ACCENT)
    t.add_column("Since", style="grey62")
    t.add_column("Tags"); t.add_column("Note", style="grey70"); t.add_column("St", justify="center")
    now = time.time()
    for u in shown:
        p = pres.get(u["id"]) or {}
        ptype = p.get("userPresenceType", 0)
        label, _sty = presence_style(ptype)
        where = p.get("lastLocation") or ""
        game = place_to_name.get(p.get("rootPlaceId")) or (where if ptype == 2 else "")
        seen_col = ""
        if ptype:
            since = p.get("lastOnline") or ""
            seen_col = datetime.fromisoformat(since.replace("Z", "+00:00")).strftime("%H:%M") \
                if since else "—"
        t.add_row(
            u["name"],
            Text(label, style=_sty),
            (game if ptype == 2 else where) or "—",
            seen_col,
            Text(" ".join(f"#{x}" for x in u["tags"]), style=theme.ACCENT),
            u["note"][:40],
            Text("paused", style="grey50") if u["paused"] else Text("●", style=theme.OK))
    ctx.console.print(t)
    tip = "[grey50]live view · watcher records traces for all of them · dashboard `t` shows habit digests[/]"
    ctx.console.print(tip)
    paused = sum(1 for u in wl if u["paused"])
    if paused:
        ctx.console.print(f"[grey50]{paused} paused — the watcher skips them until[/] [bold]watchlist resume <user>[/]")


def _wl_today(ctx: Ctx) -> None:
    now = datetime.now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    ctx.step("Reading today's events…")
    summary = watchlist.summarize(watchlist.events_since(start), start)
    ctx.stop_loader()
    if not summary:
        ctx.console.print("[grey50]Nothing logged today yet. The watcher logs while the dashboard or the "
                          "background watcher runs.[/]")
        return
    from .dashboard import icon_of
    t = table(title=f"Today · {now:%a %d %b}")
    t.add_column("Player", style="bold"); t.add_column("Events", justify="right")
    t.add_column("Breakdown"); t.add_column("Latest", style="grey70")
    rows = sorted(summary.values(), key=lambda r: -(r["last"] or {}).get("ts", 0))
    for r in rows[:ctx.limit(30)]:
        bd = Text()
        for k, n in sorted(r["counts"].items(), key=lambda kv: -kv[1]):
            icon, style = icon_of(k, ("·", "white"))
            bd.append(f"{icon} {k} {n}  ", style=style)
        last = r["last"] or {}
        when = datetime.fromtimestamp(last.get("ts", 0)).strftime("%H:%M")
        t.add_row(r["name"], str(sum(r["counts"].values())), bd, f"{when} {last.get('text', '')}"[:60])
    ctx.console.print(t)
    ctx.console.print("[grey50]details per player: history <user>[/]")


def _wl_export(ctx: Ctx, rest: list[str]) -> None:
    items = watchlist.load()
    if not items:
        raise ApiError("the watchlist is empty — nothing to export")
    if rest:
        path = Path(" ".join(rest).strip('"')).expanduser()
    else:
        path = EXPORT_DIR / f"watchlist-{datetime.now():%Y%m%d-%H%M%S}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(watchlist.export_doc(items), indent=2), "utf-8")
    except OSError as e:
        raise ApiError(f"couldn't write {path}: {e}")
    ctx.console.print(f"[green]✓[/] exported {len(items)} players → [bold]{path}[/]")


def _wl_import(ctx: Ctx, rest: list[str]) -> None:
    if not rest:
        raise ApiError("usage: watchlist import <file.json>")
    path = Path(" ".join(rest).strip('"')).expanduser()
    try:
        doc = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as e:
        raise ApiError(f"couldn't read {path}: {e} — nothing imported")
    existing = watchlist.load()
    try:
        add, skipped, invalid = watchlist.plan_import(doc, existing)
    except ValueError as e:
        raise ApiError(f"{e} — nothing imported")
    if add:
        watchlist.save(existing + add)
    ctx.console.print(f"[green]✓[/] imported {len(add)} · skipped {len(skipped)} · invalid {len(invalid)}")
    for line in (skipped + invalid)[:12]:
        ctx.console.print(f"[grey50]  · {line}[/]")
    if len(skipped) + len(invalid) > 12:
        ctx.console.print(f"[grey50]  …and {len(skipped) + len(invalid) - 12} more[/]")


def cmd_watchlist_plus(ctx: Ctx, args: list[str]):
    sub = args[0].lower() if args else "list"
    rest = args[1:]
    if sub in ("list", "ls"):
        pos, fl = split_flags(rest, [Flag("tag", str)], "watchlist list [--tag t]")
        if pos:
            raise UsageError(f"unexpected '{pos[0]}'", "watchlist list [--tag t]")
        _wl_list(ctx, fl["tag"].lower() if fl["tag"] else None)
        state = "[green]open[/]" if watchlist.dashboard_alive() else "[grey50]closed[/]"
        ctx.console.print(f"Dashboard: {state}   [grey50]· open it with[/] [bold]watchlist open[/]")
    elif sub in ("tag", "untag"):
        if len(rest) < 2:
            raise ApiError(f"usage: watchlist {sub} <user> <tag> [tag ...]")
        tags = [t.strip().lower().lstrip("#")[:24] for t in rest[1:] if t.strip("# ")]

        def change(u):
            if sub == "tag":
                u["tags"] = list(dict.fromkeys(u["tags"] + tags))[:watchlist.MAX_TAGS]
            else:
                u["tags"] = [t for t in u["tags"] if t not in tags]
        u = watchlist.update(_wl_target(rest[0])["name"], change)
        ctx.console.print(f"[green]✓[/] {u['name']}: " + (" ".join(f"#{t}" for t in u["tags"]) or "no tags"))
    elif sub == "note":
        if not rest:
            raise ApiError("usage: watchlist note <user> <text>   (no text clears it)")
        text = " ".join(rest[1:])[:watchlist.MAX_NOTE]
        u = watchlist.update(_wl_target(rest[0])["name"], lambda u: u.__setitem__("note", text))
        ctx.console.print(f"[green]✓[/] note for {u['name']}: " + (text or "[grey50]cleared[/]"))
    elif sub in ("pause", "resume"):
        if not rest:
            raise ApiError(f"usage: watchlist {sub} <user> [user ...]   or   watchlist {sub} all")
        targets = [u["name"] for u in watchlist.load()] if rest[0].lower() == "all" else rest
        for key in targets:
            u = watchlist.update(_wl_target(key)["name"], lambda u: u.__setitem__("paused", sub == "pause"))
            ctx.console.print(f"[green]✓[/] {u['name']} {'paused' if sub == 'pause' else 'resumed'}")
    elif sub == "today":
        _wl_today(ctx)
    elif sub == "trace":
        # trace <user> [limit] — the watcher's accumulated history for one watched player
        if not rest:
            raise ApiError("usage: watchlist trace <user> [last-N-samples]")
        u = _wl_target(rest[0])
        from . import tracelog
        rows = tracelog.load(u["id"], limit=int(rest[1]) if len(rest) > 1 and rest[1].isdigit() else 200)
        if not rows:
            raise ApiError(f"no trace history for {u['name']} yet — the watcher samples while "
                           "evil mode is on (and the dashboard shows digests with t)")
        s = tracelog.summarize(rows)
        data = {"target": u["name"], "uid": u["id"], "samples": s["samples"], "stats": s}

        def render():
            tops = "\n".join(f"  {n} ×{c}" for n, c in s.get("top_places", [])) or "  —"
            ctx.console.print(panel(kv_table([
                ("Samples", s["samples"]),
                ("Online %", s.get("online_pct", 0)),
                ("Peak hour (UTC)", s.get("peak_hour_utc", "—")),
                ("Longest streak", f"{s.get('longest_online_streak_min', 0)} min"),
                ("Servers seen", s.get("servers_seen", 0)),
                ("Top places", tops),
            ]), title=f"[bold]trace · {u['name']}[/]"))
        ctx.emit(data, render)
    elif sub == "day":
        # day <user> — summarize just today's slice of their trace
        if not rest:
            raise ApiError("usage: watchlist day <user>")
        u = _wl_target(rest[0])
        from . import tracelog
        midnight = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        rows = [r for r in tracelog.load(u["id"]) if r["ts"] >= midnight.timestamp()]
        if not rows:
            raise ApiError(f"nothing sampled today for {u['name']}")
        s = tracelog.summarize(rows)
        evs = tracelog.events_between(rows, midnight.timestamp(), time.time() + 1)
        data = {"target": u["name"], "stats": s, "events": len(evs)}

        def render():
            ctx.console.print(panel(kv_table([
                ("Today's samples", s["samples"]),
                ("Online %", s.get("online_pct", 0)),
                ("Peak hour (UTC)", s.get("peak_hour_utc", "—")),
                ("Events today", len(evs)),
                ("Latest", tracelog.LABELS.get(rows[-1]["p"], "?") +
                 (f" · {rows[-1]['loc']}" if rows[-1].get("loc") else "")),
            ]), title=f"[bold]day · {u['name']}[/]"))
            for ts, what, where in evs[-8:]:
                ctx.console.print(f"  [grey50]{datetime.fromtimestamp(ts, tz=timezone.utc):%H:%M}[/] "
                                  f"{what} {[theme.ACCENT]}{where}[/{theme.ACCENT}]")
        ctx.emit(data, render)
    elif sub == "when":
        # when <user> — from their trace: which hours are they usually online?
        if not rest:
            raise ApiError("usage: watchlist when <user>")
        u = _wl_target(rest[0])
        from . import tracelog
        rows = tracelog.load(u["id"])
        if len(rows) < 20:
            raise ApiError(f"need more history for {u['name']} (have {len(rows)} samples, want 20+)")
        hist: dict[int, int] = {}
        for r in rows:
            if r["p"]:
                h = datetime.fromtimestamp(r["ts"], tz=timezone.utc).hour
                hist[h] = hist.get(h, 0) + 1
        tot = max(hist.values()) if hist else 1
        bars = " ".join(f"{h:02d}{'█' * max(1, int(6 * hist.get(h, 0) / tot))}".ljust(9)
                        for h in range(24) if hist.get(h))
        ctx.console.print(panel(f"[bold]{u['name']}[/] online-hour histogram (UTC, from "
                                f"{len(rows)} samples):\n{bars or 'no online samples yet'}",
                                title="[bold]when[/]"))
        return
    elif sub == "export":
        _wl_export(ctx, rest)
    elif sub == "import":
        _wl_import(ctx, rest)
    else:
        cmd_watchlist(ctx, args)                     # add / remove / open / stop / log / test


def complete_watchlist_plus(ctx: Ctx, done: list[str], idx: int):
    if idx == 0:
        base = complete_watchlist(ctx, done, idx) or []
        return base + [("tag", "label players"), ("untag", "remove labels"), ("note", "attach a note"),
                       ("pause", "stop polling someone"), ("resume", "poll them again"),
                       ("today", "what the watcher logged today"), ("trace", "habit digest from history"),
                       ("day", "today's slice of a trace"), ("when", "online-hours histogram"),
                       ("export", "save to JSON"), ("import", "load from JSON")]
    sub = done[0].lower() if done else ""
    if sub in ("tag", "untag", "note", "pause", "resume") and idx == 1:
        extra = [("all", "everyone")] if sub in ("pause", "resume") else []
        return [(u["name"], "paused" if u["paused"] else " ".join(f"#{t}" for t in u["tags"]))
                for u in watchlist.load()] + extra
    if sub == "untag" and idx >= 2:
        u = watchlist.find(done[1]) if len(done) > 1 else None
        return [(t, "") for t in (u["tags"] if u else [])]
    if sub in ("list", "ls") and idx >= 1:
        return [("--tag", "filter by tag")] + sorted({(t, "tag") for u in watchlist.load() for t in u["tags"]})
    return complete_watchlist(ctx, done, idx)


# ====================================================================== multi-watch
def classify(prev_type: int | None, prev_game, cur_type: int, cur_game) -> str | None:
    """Change kind between two presence readings, or None if nothing changed. Pure."""
    if prev_type is None:
        return None                                   # first reading is the baseline, not a change
    if cur_type == 2 and (prev_type != 2 or cur_game != prev_game):
        return "game"
    if cur_type == prev_type:
        return None
    return {0: "offline", 1: "online", 3: "studio", 2: "game"}.get(cur_type)


def play_alert(ctx: Ctx, sound: str) -> None:
    if sound == "off":
        return
    if sys.platform == "win32":
        try:
            import winsound
            if sound == "beep":
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            else:
                winsound.PlaySound(sound, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            return
        except (ImportError, RuntimeError, OSError):
            pass
    ctx.console.bell()


def cmd_multiwatch(ctx: Ctx, a: ParsedArgs):
    """Several players in one live panel; one batched presence request per tick."""
    usage = COMMANDS["watch"].evil.usage
    every = a["every"] if a["every"] is not None else 10
    if every < 5:
        raise UsageError("--every must be at least 5 seconds", usage)
    if len(a["users"]) > MAX_MULTI:                  # checked before any lookup
        raise UsageError(f"at most {MAX_MULTI} players at once (got {len(a['users'])})", usage)
    users, seen = [], set()
    for who in a["users"]:
        ctx.step(f"Looking up {who}…")
        u = user_link(ctx, who)
        if u["id"] not in seen:
            seen.add(u["id"])
            users.append(u)
    only = set(a["only"] or WATCH_KINDS)
    sound = "off" if a["mute"] else ctx.cfg.sound
    ids = [u["id"] for u in users]
    st = {u["id"]: {"p": None, "type": None, "game": None, "since": time.time(), "last": ""} for u in users}
    log: list[Text] = []
    meta = {"checks": 0, "next": 0.0, "err": ""}

    def view():
        now = time.time()
        pulse = "●" if int(now * 2) % 2 == 0 else "○"
        t = table(box=box.SIMPLE_HEAD, padding=(0, 1))
        t.add_column("Player", style="bold", no_wrap=True); t.add_column("Status")
        t.add_column("For", justify="right", style="grey62"); t.add_column("Last change", style="grey62")
        order = {2: 0, 3: 1, 1: 2, 0: 3, None: 4}
        for u in sorted(users, key=lambda u: (order.get(st[u["id"]]["type"], 4), u["name"].lower())):
            s = st[u["id"]]
            t.add_row(u["name"], status_text(s["p"]) if s["p"] else Text("checking…", style="grey50"),
                      _short(now - s["since"]), s["last"])
        sub = Text(f"{pulse} {len(users)} players · check #{meta['checks']} · next in "
                   f"{max(0, int(meta['next'] - now))}s · alerts: {', '.join(k for k in WATCH_KINDS if k in only)}"
                   f" · sound {sound if sound in ('beep', 'off') else 'wav'} · Ctrl+C to stop", style="grey50")
        if meta["err"]:
            sub.append(f"\n{meta['err']}", style=theme.BAD)
        parts = [sub, t]
        if log:
            parts += [Text("Changes", style=f"bold {theme.ACCENT}"), *log[-8:]]
        return panel(Group(*parts), title=f"[bold]watch · {len(users)}[/]", border_style=theme.ACCENT,
                     box=box.ROUNDED, padding=(0, 1))

    ctx.stop_loader()
    with Live(view(), console=ctx.console, refresh_per_second=8, transient=False) as live:
        try:
            while True:
                try:
                    pres = ctx.rbx.presence(ids)
                    meta["err"] = ""
                    meta["checks"] += 1
                    alert = False
                    for u in users:
                        s, p = st[u["id"]], pres.get(u["id"]) or {}
                        cur_t = p.get("userPresenceType", 0)
                        cur_g = p.get("gameId") or p.get("placeId")
                        kind = classify(s["type"], s["game"], cur_t, cur_g)
                        if s["type"] is not None and (kind or cur_t != s["type"]):
                            s["since"] = time.time()
                        if kind:
                            stamp = time.strftime("%H:%M:%S")
                            s["last"] = f"{stamp} {kind}"
                            if kind in only:
                                log.append(Text.assemble((f" {stamp}  ", "grey50"), (u["name"], "bold"), "  ",
                                                         status_text(p)))
                                alert = True
                        s["p"], s["type"], s["game"] = p or None, cur_t, cur_g
                    if alert:
                        play_alert(ctx, sound)
                except ApiError as e:
                    meta["err"] = f"error: {e} (will retry)"
                meta["next"] = time.time() + every
                while time.time() < meta["next"]:
                    live.update(view())
                    time.sleep(0.15)
        except KeyboardInterrupt:
            pass
    ctx.console.print(f"[grey50]stopped watching {len(users)} players · {meta['checks']} checks[/]")


def _short(sec: float) -> str:
    sec = int(sec)
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m{sec % 60:02d}s"
    return f"{sec // 3600}h{sec % 3600 // 60:02d}m"


# ====================================================================== scout+
def cmd_scout_plus(ctx: Ctx, a: ParsedArgs):
    if a["brief"] and a["full"]:
        raise UsageError("pick one of --brief or --full", COMMANDS["scout"].evil.usage)
    u = user_link(ctx, a["user"])
    ctx.step(f"Scouting {u['name']}…")
    r = collect_scout(ctx, u["id"])
    level = "brief" if a["brief"] else "full" if a["full"] else "normal"
    diff = None
    if a["diff"]:
        from . import snapshots
        ctx.step(f"Snapshotting {u['name']} for the diff…")
        snap, prev, changes, path, kept = snapshots.take(ctx, u["id"])
        diff = (snapshots, snap, prev, changes, path, kept)
    data = scout_data(ctx, u, r)
    if diff:
        _, snap, prev, changes, path, _ = diff
        data["diff"] = {"since": prev["ts"] if prev else None, "changes": [{"kind": k, "text": t} for k, t in changes],
                        "snapshotFile": str(path)}

    def render():
        render_scout(ctx, u, r, level)
        if diff:
            snapshots, snap, prev, changes, path, kept = diff
            snapshots.print_changes(ctx, snap, prev, changes)
            ctx.console.print(f"[grey50]snapshot saved → {path} ({kept} kept)[/]")
    ctx.emit(data, render)


# ====================================================================== login
def login_flow(ctx: Ctx, paste: str) -> dict:
    """Shared spine: extract the token, store it, verify live, return who it belongs to.
    `paste` may be empty to reuse the cookie already configured."""
    token = weblogin.extract_roblosecurity(paste)
    if token:
        ctx.cfg.set_cookie(token)
        ctx.cfg.save()
        if ctx.on_autofill_change:
            ctx.on_autofill_change()
    elif not ctx.cfg.cookie:
        raise ApiError("no usable .ROBLOSECURITY in that paste and no cookie saved — run: login <token>")
    ctx.rbx.h._csrf = None           # a new account means a stale token, force a fresh handshake
    ctx.step("Checking who that is…")
    me = ctx.rbx.me()                # rejects a dead/wrong cookie honestly instead of storing silently
    return {"id": me["id"], "name": me["name"], "displayName": me.get("displayName") or me["name"]}


def cmd_login(ctx: Ctx, a: ParsedArgs):
    """/login: asks for the .ROBLOSECURITY cookie when it wasn't typed inline, logs this
    helper in as that account (verified live), optionally opens a browser as it."""
    from . import hardening
    paste = (a["paste"] or "").strip()
    prompted = False
    if not paste and not ctx.cfg.cookie:
        ctx.stop_loader()
        ctx.console.print(f"[bold {theme.ACCENT}]please input a roblosecurity cookie to login[/]")
        ctx.console.print("[grey50]browser dev tools → Application → Cookies → roblox.com → .ROBLOSECURITY "
                          "(hidden input, Enter to cancel)[/]")
        val = (ctx.ask_secret("cookie: ") if ctx.ask_secret else "").strip()
        if not val:
            raise ApiError("login cancelled — no cookie given")
        paste = f"{weblogin.COOKIE_NAME}={val}"    # routed through the same extract/verify pipeline
        prompted = True
    me = login_flow(ctx, paste)
    # evil hygiene: whatever landed in the REPL history (typed or pasted) must not rest there
    dropped = hardening.scrub_history(HISTORY_FILE, ctx.cfg.cookie)
    data = {"logged_in_as": me, "stored": "encrypted (~/.rbxhelper/config.json)",
            "history_scrubbed": dropped, "prompted": prompted, "browser": None}

    def render():
        ctx.console.print(panel(
            f"[bold]{me['name']}[/] · {me['displayName']}\n"
            f"[grey50]you are now logged into this account · cookie saved encrypted, "
            "sent only to *.roblox.com[/]",
            title="logged in", border_style=theme.OK))
        if dropped:
            ctx.console.print(f"[grey50]removed {dropped} cookie line(s) from the command history[/]")
        if a["open"]:
            ctx.step("Opening a logged-in browser window…")
            info = weblogin.open_logged_in(ctx.cfg.cookie)
            data["browser"] = {"browser": info["browser"], "url": info["url"]}
            ctx.console.print(f"[green]✓[/] {info['browser']} is open as [bold]{me['name']}[/] → {info['url']}")
            ctx.console.print("[grey50]separate throwaway profile; close the window when you're done[/]")
    ctx.emit(data, render)


# ====================================================================== register
def _upgrade(name: str, variant: Command) -> None:
    if variant.spec and not variant.usage:
        variant.usage = usage_line(name, variant.args, variant.flags)
    variant.category = variant.category if variant.category != "App" else COMMANDS[name].category
    COMMANDS[name].evil = variant


_upgrade("watchlist", Command(
    cmd_watchlist_plus,
    "watchlist [list [--tag t]|add|remove|tag|untag|note|pause|resume|today|trace|day|when|export|import|open|stop|log|test]",
    "Watchlist with tags, notes, pause/resume, trace digests, import/export",
    completer=complete_watchlist_plus, loading="Reading watchlist…",
    examples=("watchlist tag builderman rival", "watchlist list --tag rival", "watchlist pause builderman",
              "watchlist today", "watchlist export", "watchlist import C:/backup/watchlist.json")))
_upgrade("watch", Command(
    cmd_multiwatch, "", "Live presence for up to 20 players in one panel",
    args=[Arg("users", "user", variadic=True, help="usernames or ids")],
    flags=[Flag("every", int, None, metavar="SECS", help="seconds between checks (min 5, default 10)"),
           Flag("only", list, None, choices=WATCH_KINDS, metavar="KINDS",
                help="alert only on these changes: game,online,offline,studio"),
           Flag("mute", bool, help="no alert sound (settings sound sets which one plays)")],
    interactive=True,
    examples=("watch builderman", "watch alice bob carol --only game", "watch alice bob --every 30 --mute")))
_upgrade("scout", Command(
    cmd_scout_plus, "", "Scout report: --brief, --full tables, --diff vs last snapshot, --json",
    args=[Arg("user", "user", help="username or user id")],
    flags=[Flag("brief", bool, short="b", help="profile, reach and returned facts only"),
           Flag("full", bool, short="f", help="adds groups, creations, favorites and limiteds tables"),
           Flag("diff", bool, short="d", help="take a snapshot and show what changed since the last one")],
    loading="Scouting…",
    examples=("scout builderman", "scout builderman --full", "scout builderman --diff", "scout builderman --json")))

register("evil", Command(cmd_evil, "", "Toggle evil mode (red/grey theme + upgraded commands)",
                         args=[Arg("state", "choice", required=False, choices=("on", "off"))],
                         examples=("evil", "evil on", "evil off")))

register("login", Command(
    cmd_login, "", "Log in as a cookie's account here, optionally open a browser logged in too",
    args=[Arg("paste", "text", required=False, variadic=True,
              help=".ROBLOSECURITY value (bare, KEY=value, or the devtools row) — empty reuses the saved one")],
    flags=[Flag("open", bool, short="o", help="also open a browser window logged in as that account")],
    mode="evil", interactive=True, category="App",
    examples=("/login --open", "/login <token> --open", "/login")))

