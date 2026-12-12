"""Watchlist control, server scouting + join, connections, export, search and settings."""
from __future__ import annotations

import io
import os
import random
import re
import time
import urllib.parse
import webbrowser
from datetime import datetime

from rich.console import Console, Group
from rich.prompt import Confirm
from rich.terminal_theme import MONOKAI
from rich.text import Text

from . import notify, watcher, watchlist
from .api import ApiError
from .cmdkit import Arg, ParsedArgs
from .commands import (AUTOFILL_MODES, COMMANDS, Command, Ctx, _place_from, active, date_of, disabled_reason,
                       fmt_n, hidden_now, invoke, kv_table, need, register, resolve, user_link)
from .config import CONFIG_DIR, DEFAULT_NOTIFY
from . import theme
from .theme import panel, table
from .tools import par

EXPORT_DIR = CONFIG_DIR / "exports"
UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


# ====================================================================== watchlist
def cmd_watchlist(ctx: Ctx, args):
    sub = args[0].lower() if args else "list"
    rest = args[1:]
    if sub in ("list", "ls"):
        wl = watchlist.load()
        ctx.stop_loader()
        if wl:
            t = table(title=f"Watchlist ({len(wl)})")
            t.add_column("Player"); t.add_column("ID", style="grey62")
            for u in wl:
                t.add_row(u["name"], str(u["id"]))
            ctx.console.print(t)
        else:
            ctx.console.print("[grey50]Your watchlist is empty.[/] Add someone: [bold]watchlist add <user>[/]")
        state = "[green]open[/]" if watchlist.dashboard_alive() else "[grey50]closed[/]"
        ctx.console.print(f"Dashboard: {state}   [grey50]· open it with[/] [bold]watchlist open[/]")
        ctx.console.print("Watcher: " + _engine_status(ctx.cfg))
    elif sub == "add":
        if not rest:
            raise ApiError("usage: watchlist add <user> [user ...]")
        for who in rest:
            u = user_link(ctx, who)
            try:
                added = watchlist.add(u)
            except ValueError as e:
                raise ApiError(str(e))
            ctx.console.print(f"[green]✓[/] {'added' if added else 'already watching'} [bold]{u['name']}[/]")
    elif sub in ("remove", "rm", "del"):
        if not rest:
            raise ApiError("usage: watchlist remove <user>")
        gone = watchlist.remove(rest[0])
        ctx.console.print(f"[green]✓[/] removed [bold]{gone['name']}[/]" if gone else "[yellow]not on your watchlist[/]")
    elif sub == "open":
        if watchlist.dashboard_alive():
            ctx.console.print("[yellow]The dashboard is already running[/] — look for its window.")
            return
        if not ctx.cfg.cookie:
            ctx.console.print("[yellow]![/] No cookie set: the dashboard can't read presence until you run [bold]cookie[/].")
        watchlist.launch_dashboard()
        ctx.console.print("[green]✓[/] Dashboard opening in a new window.  [grey50]↑↓ pick a player · s sort · "
                          "f feed · o online only · q quit[/]")
        ctx.console.print("[grey50]" + ("The background watcher keeps tracking after you close it (always active)."
                                        if ctx.cfg.always_active else
                                        "It closes with this console. For 24/7 tracking: settings always on") + "[/]")
        if not watchlist.load():
            ctx.console.print("[grey50]Your watchlist is empty — add people with[/] [bold]watchlist add <user>[/]")
    elif sub == "stop":
        if not watchlist.dashboard_alive():
            ctx.console.print("[grey50]The dashboard isn't running.[/]")
            return
        watchlist.request_stop()
        ctx.console.print("[green]✓[/] Asked the dashboard to close.")
        if ctx.cfg.always_active:
            ctx.console.print("[grey50]The background watcher keeps running (always active). "
                              "Turn it off with[/] [bold]settings always off[/]")
    elif sub == "log":
        n = int(rest[0]) if rest and rest[0].isdigit() else 15
        evs = watchlist.recent_events(n)
        ctx.stop_loader()
        if not evs:
            ctx.console.print("[grey50]No events recorded yet.[/]")
            return
        t = table(title=f"Last {len(evs)} watchlist events")
        t.add_column("When", style="grey62"); t.add_column("Player", style="bold")
        t.add_column("Event", style="grey62"); t.add_column("Details")
        for e in reversed(evs):
            t.add_row(datetime.fromtimestamp(e["ts"]).strftime("%m-%d %H:%M:%S"), e["user"], e["kind"], e["text"])
        ctx.console.print(t)
    elif sub == "test":
        ok = notify.toast("Rbx Helper", "Test notification — desktop alerts are working.")
        ctx.console.print("[green]✓[/] Sent a test notification (check the bottom-right)." if ok
                          else "[red]✗[/] Couldn't send a notification on this system.")
    else:
        raise ApiError("usage: watchlist [list|add <user>|remove <user>|open|stop|log [n]|test]")


def _engine_status(cfg) -> str:
    st = watcher.read_state()
    fresh = st and time.time() - st.get("ts", 0) < max(5, cfg.poll) + 30
    if fresh and st.get("mode") == "background":
        return f"[green]running in the background[/] [grey50](always active · poll #{st.get('polls', 0)})[/]"
    if fresh:
        return "[green]running in the dashboard window[/]"
    return "[grey50]stopped[/]" + ("" if cfg.always_active else "  [grey50]· 24/7 tracking:[/] [bold]settings always on[/]")


def complete_watchlist(ctx: Ctx, done: list[str], idx: int):
    if idx == 0:
        return [("list", "show who you watch"), ("add", "watch someone"), ("remove", "stop watching"),
                ("open", "launch the dashboard window"), ("stop", "close the dashboard"),
                ("log", "recent events"), ("test", "send a test notification")]
    if done and done[0] == "add":
        return "user"
    if done and done[0] in ("remove", "rm"):
        return [(u["name"], "watching") for u in watchlist.load()]
    return None


# ====================================================================== history
def _history_target(ctx: Ctx, who: str) -> tuple[int | None, str]:
    """Watchlist entries resolve offline (no API call); anyone else goes through Roblox."""
    key = who.lower().lstrip("@")
    for u in watchlist.load():
        if str(u["id"]) == key or u["name"].lower() == key:
            return u["id"], u["name"]
    try:
        u = user_link(ctx, who)
        return u["id"], u["name"]
    except ApiError:
        if who.isdigit():
            return int(who), who
        return None, who                        # removed + renamed players: match old log lines by name


def cmd_history(ctx: Ctx, args):
    """Every event the watcher ever logged for one player, grouped by day."""
    if not args:
        raise ApiError("usage: history <user|id> [event ...] [n]   e.g. history bob game badge 50")
    who, rest = args[0], [a.lower() for a in args[1:]]
    limit = None
    if rest and (rest[-1].isdigit() or rest[-1] == "all"):
        limit = None if rest[-1] == "all" else int(rest[-1])
        rest = rest[:-1]
    bad = [k for k in rest if k not in EVENTS]
    if bad:
        raise ApiError(f"unknown event '{bad[0]}' — choose from: {', '.join(EVENTS)}")
    uid, name = _history_target(ctx, who)
    ctx.step(f"Reading {name}'s history…")
    evs = watchlist.events_for(uid, name)
    total = len(evs)
    if rest:
        evs = [e for e in evs if e.get("kind") in rest]
    shown = evs[-limit:] if limit else evs
    ctx.stop_loader()
    if not total:
        ctx.console.print(f"[grey50]No activity logged for[/] [bold]{name}[/][grey50]. The watcher only records "
                          f"players on your watchlist while it runs —[/] [bold]watchlist add {name}[/]")
        return

    from .dashboard import icon_of              # lazy: the dashboard pulls in the whole layout stack
    first, last = evs[0]["ts"] if evs else 0, evs[-1]["ts"] if evs else 0
    counts: dict[str, int] = {}
    for e in evs:
        counts[e["kind"]] = counts.get(e["kind"], 0) + 1
    breakdown = Text()
    for k, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        icon, style = icon_of(k, ("·", "white"))
        breakdown.append(f"{icon} {k} {n}   ", style=style)

    rows = [("Player", f"{name}" + (f"  [grey50]({uid})[/]" if uid else "")),
            ("Tracked", f"{datetime.fromtimestamp(first):%d %b %Y %H:%M} → {datetime.fromtimestamp(last):%d %b %Y %H:%M}"
                        f"  [grey50]({watcher.dur(last - first)})[/]" if evs else "—"),
            ("Events", f"{len(evs)}" + (f" of {total} (filtered: {', '.join(rest)})" if rest else "")
                       + (f" · showing last {len(shown)}" if len(shown) < len(evs) else "")),
            ("Breakdown", breakdown)]
    p = watcher.read_state().get("players", {}).get(str(uid)) if uid else None
    if p and p.get("seen"):
        now = {0: "[grey50]offline[/]", 1: "[green]online[/]", 2: f"[{theme.ACCENT}]in game[/] {p.get('loc') or ''}",
               3: "[yellow]in Studio[/]"}.get(p.get("type"), "?")
        rows.append(("Right now", now + f"  [grey50]for {watcher.dur(time.time() - (p.get('since') or time.time()))}[/]"))
    ctx.console.print(panel(kv_table(rows), title=f"[bold]History · {name}[/]"))
    if not shown:
        ctx.console.print("[grey50]Nothing matches that filter.[/]")
        return

    t = table()
    t.add_column("Day", style="bold", no_wrap=True); t.add_column("Time", style="grey62", no_wrap=True)
    t.add_column("", no_wrap=True); t.add_column("Event", no_wrap=True); t.add_column("Details")
    day = None
    for e in shown:
        when = datetime.fromtimestamp(e["ts"])
        d = when.strftime("%a %d %b %Y")
        if d != day and day is not None:
            t.add_section()
        icon, style = icon_of(e["kind"], ("·", "white"))
        t.add_row(d if d != day else "", when.strftime("%H:%M:%S"), Text(icon, style=style),
                  Text(e["kind"], style=style), e["text"])
        day = d
    ctx.console.print(t)
    ctx.console.print(Text("filter: history <user> <event ...> [n]  ·  events: " + " ".join(EVENTS), style="grey50"))


def complete_history(ctx: Ctx, done: list[str], idx: int):
    if idx == 0:
        return [(u["name"], "watching") for u in watchlist.load()] or "user"
    return [(k, v) for k, v in EVENTS.items() if k not in done[1:]] + [("all", "no limit"), ("50", "last 50")]


# ====================================================================== servers
MODES ={"any": "low ping + smooth FPS, some players", "busy": "prefers fuller servers",
         "quiet": "fewest players with low ping"}


def rank_servers(servers: list[dict], mode: str = "any") -> list[tuple[float, dict]]:
    """Lower score is better: reported ping, a penalty for choppy FPS, and a fill-level nudge by mode."""
    out = []
    for s in servers:
        mx, pl = s.get("maxPlayers") or 1, s.get("playing", 0)
        if pl >= mx:
            continue
        ping = s.get("ping")
        ping = 999 if ping is None else ping
        fps = s.get("fps") or 0
        score = ping + (max(0, 58 - fps) * 1.5 if fps else 0)
        fill = pl / mx
        if mode == "any" and fill < 0.25:
            score += (0.25 - fill) * 100          # near-empty servers report great ping but are dull
        if mode == "busy":
            score -= fill * 40
        elif mode == "quiet":
            score += pl * 2.5                      # every extra player costs as much as 2.5 ms of ping
        out.append((score, s))
    out.sort(key=lambda x: x[0])
    return out


def gauge(pl: int, mx: int, width: int = 8) -> str:
    filled = round(width * pl / max(1, mx))
    return "█" * filled + "░" * (width - filled)


def _scan(ctx: Ctx, place: int, mode: str):
    """Fetch as few pages as the mode needs (the server list is tightly rate-limited by Roblox)."""
    ctx.step("Scanning public servers…")
    try:
        # quiet mode wants the emptiest servers; otherwise the fuller ones carry the useful candidates
        servers = (ctx.rbx.server_pages(place, 1, "Asc") if mode == "quiet"
                   else ctx.rbx.server_pages(place, 2, "Desc"))
    except ApiError as e:
        if "429" in str(e):
            raise ApiError("Roblox is rate-limiting the server list — wait ~30 seconds and try again")
        raise
    ranked = rank_servers(servers, mode)
    if not ranked:
        raise ApiError("no joinable public servers found (the game may be private, or every server is full)")
    return ranked


def cmd_bestserver(ctx: Ctx, args):
    mode = "any"
    if args and args[-1].lower() in MODES:
        mode, args = args[-1].lower(), args[:-1]
    place = _place_from(ctx, need(args, "bestserver <placeId|name> [any|busy|quiet]"))
    ranked = _scan(ctx, place, mode)[:8]
    ctx.last_servers = [(place, s) for _, s in ranked]
    t = table(title=f"Best servers · place {place} · {mode}")
    t.add_column("#", justify="right", style="grey62"); t.add_column("Server")
    t.add_column("Players"); t.add_column("Ping", justify="right"); t.add_column("FPS", justify="right")
    t.add_column("Score", justify="right", style="grey62")
    for i, (score, s) in enumerate(ranked, 1):
        ping = s.get("ping")
        pstyle = "green" if (ping or 999) < 80 else "yellow" if (ping or 999) < 150 else "red"
        t.add_row(str(i), s["id"][:8] + "…", f"{gauge(s.get('playing', 0), s.get('maxPlayers', 1))} "
                  f"{s.get('playing', 0)}/{s.get('maxPlayers', '?')}", Text(f"{ping if ping is not None else '?'}", style=pstyle),
                  f"{s.get('fps', 0):.0f}", f"{score:.0f}")
    ctx.stop_loader()
    ctx.console.print(t)
    ctx.console.print(f"[grey50]mode {mode}: {MODES[mode]} · ping is Roblox's reported figure for that server, "
                      "not measured from your PC.[/]")
    ctx.console.print("Join the top one with [bold]join[/], or pick another with [bold]join <#>[/].")


def _simple_uri(place: int, job: str) -> str:
    return f"roblox://experiences/start?placeId={place}&gameInstanceId={job}"


def _ticket_uri(place: int, job: str, ticket: str) -> str:
    bid = random.randint(10**10, 10**11 - 1)
    launcher = ("https://assetgame.roblox.com/game/PlaceLauncher.ashx?request=RequestGameJob"
                f"&browserTrackerId={bid}&placeId={place}&gameId={job}&isPlayTogetherGame=false")
    return (f"roblox-player:1+launchmode:play+gameinfo:{ticket}+launchtime:{int(time.time() * 1000)}"
            f"+placelauncherurl:{urllib.parse.quote(launcher, safe='')}+browsertrackerid:{bid}"
            "+robloxLocale:en_us+gameLocale:en_us+channel:+LaunchExp:InApp")


def cmd_join(ctx: Ctx, args):
    """Launch Roblox into a server. Always asks for confirmation first."""
    server, mode, auto_picked = None, "quiet", False   # default: fewest players + best ping
    if args and args[-1].lower() in MODES:
        mode, args = args[-1].lower(), args[:-1]
    if not args:
        if not ctx.last_servers:
            raise ApiError("run `bestserver <game>` first, or use: join <placeId|name>")
        place, server = ctx.last_servers[0]
    elif len(args) == 1 and args[0].isdigit() and len(args[0]) <= 2:
        i = int(args[0])
        if not 1 <= i <= len(ctx.last_servers):
            raise ApiError("no such row — run `bestserver <game>` first")
        place, server = ctx.last_servers[i - 1]
    elif len(args) >= 2 and UUID.match(args[-1]):
        place, server = _place_from(ctx, " ".join(args[:-1])), {"id": args[-1]}
    else:
        place = _place_from(ctx, " ".join(args))
        server = _scan(ctx, place, mode)[0][1]
        auto_picked = True
    job = server["id"]

    gname = "?"
    try:
        gname = ctx.rbx.game(ctx.rbx.universe_of_place(place))["name"]
    except ApiError:
        pass
    rows = [("Game", gname), ("Place", place), ("Server", job)]
    if "playing" in server:
        rows += [("Players", f"{server['playing']}/{server.get('maxPlayers', '?')}"),
                 ("Ping / FPS", f"{server.get('ping', '?')} ms / {server.get('fps', 0):.0f}")]
    if auto_picked:
        rows.append(("Picked for", MODES[mode]))
    rows.append(("Launch as", "your cookie's account" if ctx.cfg.cookie else "whoever is logged in to the Roblox client"))
    ctx.console.print(panel(kv_table(rows), title="[bold]Join this server?[/]"))
    if not Confirm.ask("  Launch Roblox now?", console=ctx.console, default=False):
        ctx.console.print("[grey50]cancelled[/]")
        return

    uri, note = _simple_uri(place, job), ""
    if ctx.cfg.cookie:
        try:
            uri = _ticket_uri(place, job, ctx.rbx.h.auth_ticket(place))
        except ApiError as e:
            note = f" (couldn't use your cookie: {e}; falling back to your Roblox client's login)"
    try:
        if hasattr(os, "startfile"):
            os.startfile(uri)                      # hands the roblox-player:/roblox: link to Windows
        else:
            webbrowser.open(uri)
    except OSError as e:
        raise ApiError(f"couldn't launch Roblox: {e}")
    ctx.console.print(f"[green]✓[/] Launching Roblox…{note}")


# ====================================================================== connections
def cmd_connections(ctx: Ctx, args):
    if len(args) != 2:
        raise ApiError("usage: connections <user1> <user2>")
    a, b = user_link(ctx, args[0]), user_link(ctx, args[1])
    ctx.step(f"Mapping {a['name']} ⇄ {b['name']}…")

    def pull(u):
        uid = u["id"]
        return par(groups=lambda: ctx.rbx.user_groups(uid), friends=lambda: ctx.rbx.friends(uid),
                   follows=lambda: ctx.rbx.follow_list(uid, "followings", 100),
                   favs=lambda: ctx.rbx.favorite_games(uid))
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(max_workers=2) as ex:
        ra, rb = ex.map(pull, (a, b))

    ctx.stop_loader()
    notes, summary = [], []
    # --- direct relationship
    direct = []
    if ra["friends"] is not None and any(f["id"] == b["id"] for f in ra["friends"]):
        direct.append("friends")
    elif rb["friends"] is not None and any(f["id"] == a["id"] for f in rb["friends"]):
        direct.append("friends")
    if ra["follows"] and any(f["id"] == b["id"] for f in ra["follows"]):
        direct.append(f"{a['name']} follows {b['name']}")
    if rb["follows"] and any(f["id"] == a["id"] for f in rb["follows"]):
        direct.append(f"{b['name']} follows {a['name']}")

    # --- shared groups
    ga = {g["group"]["id"]: g for g in ra["groups"] or []}
    gb = {g["group"]["id"]: g for g in rb["groups"] or []}
    shared_groups = [(ga[i], gb[i]) for i in ga.keys() & gb.keys()]
    shared_groups.sort(key=lambda p: -p[0]["group"].get("memberCount", 0))

    # --- mutual friends / follows / favourite games
    def common(key, idf=lambda x: x["id"]):
        xa, xb = ra[key], rb[key]
        if xa is None or xb is None:
            return None
        da, db = {idf(x): x for x in xa}, {idf(x): x for x in xb}
        return [da[i] for i in da.keys() & db.keys()]
    mutual_friends = common("friends")
    mutual_follows = common("follows")
    shared_favs = common("favs", lambda g: g.get("id"))

    def count(x):
        return "n/a" if x is None else str(len(x))
    summary = [("Direct", ", ".join(direct) if direct else "no direct link found"),
               ("Shared groups", str(len(shared_groups))), ("Mutual friends", count(mutual_friends)),
               ("Mutual follows", count(mutual_follows)), ("Shared favorites", count(shared_favs))]
    ctx.console.print(panel(kv_table(summary), title=f"[bold]{a['name']} ⇄ {b['name']}[/]"))

    if shared_groups:
        t = table(title="Shared groups")
        t.add_column("Group"); t.add_column(a["name"]); t.add_column(b["name"]); t.add_column("Members", justify="right")
        for x, y in shared_groups[:15]:
            t.add_row(x["group"]["name"][:36], x["role"]["name"], y["role"]["name"], fmt_n(x["group"].get("memberCount", "?")))
        ctx.console.print(t)
    for title, data, name_of in (("Mutual friends", mutual_friends, lambda x: x["name"]),
                                 ("Mutual follows (latest 100 each)", mutual_follows, lambda x: x["name"]),
                                 ("Shared favorite games", shared_favs, lambda x: x["name"])):
        if data:
            t = table(title=f"{title} ({len(data)})")
            t.add_column("Name")
            for x in sorted(data, key=lambda x: name_of(x).lower())[:20]:
                t.add_row(name_of(x))
            ctx.console.print(t)
    if mutual_friends is None:
        notes.append("friend lists unavailable (hidden by Roblox, or no cookie) — mutual friends skipped")
    if mutual_follows is None:
        notes.append("following lists need a cookie")
    for n in notes:
        ctx.console.print(f"[grey50]· {n}[/]")


# ====================================================================== export
def cmd_export(ctx: Ctx, args):
    """Run another command and save its output: export [html|txt|md] <command ...>"""
    fmt = "html"
    if args and args[0].lower() in ("html", "txt", "md"):
        fmt, args = args[0].lower(), args[1:]
    if not args:
        raise ApiError("usage: export [html|txt|md] <command> [args]   e.g. export md scout builderman")
    hit = resolve(args[0].lstrip("/"))
    name, cmd = hit if hit else (args[0].lower(), None)
    if not cmd or name in ("export", "clear", "help", "settings", "evil") or active(cmd).interactive:
        raise ApiError(f"can't export '{name}' (interactive or not a report command)")
    why = disabled_reason(ctx.cfg, name)
    if why:
        raise ApiError(f"'{name}' is disabled ({why})")

    real = ctx.console
    width = min(max(60, real.width - getattr(real, "indent", 0) - 2), 120)
    buf = io.StringIO()
    rec = Console(file=buf, record=True, force_terminal=True, color_system="truecolor",
                  width=width, legacy_windows=False)
    ctx.console = rec
    try:
        invoke(ctx, cmd, args[1:])
    finally:
        ctx.console = real
    ctx.stop_loader()

    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", " ".join(args))[:50].strip("_")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = EXPORT_DIR / f"{slug}-{stamp}.{fmt}"
    if fmt == "html":
        path.write_text(rec.export_html(inline_styles=True, theme=MONOKAI), "utf-8")
    elif fmt == "txt":
        path.write_text(rec.export_text(styles=False), "utf-8")
    else:
        header = f"# {' '.join(args)}\n\n_Exported {datetime.now():%Y-%m-%d %H:%M} with Rbx Helper_\n\n"
        path.write_text(header + "```text\n" + rec.export_text(styles=False) + "```\n", "utf-8")
    real.print(Text.from_ansi(buf.getvalue()))
    real.print(f"[green]✓[/] saved → [bold]{path}[/]")


def complete_export(ctx: Ctx, done: list[str], idx: int):
    if idx == 0:
        return [("html", "styled page"), ("txt", "plain text"), ("md", "markdown")] + [
            (n, c.desc[:40]) for n, c in COMMANDS.items() if not c.interactive and n not in ("export", "clear", "help", "settings", "evil")
            and not hidden_now(n, c)]
    if idx == 1 and done and done[0] in ("html", "txt", "md"):
        return [(n, c.desc[:40]) for n, c in COMMANDS.items() if not c.interactive and n not in ("export", "clear", "help", "settings", "evil")
            and not hidden_now(n, c)]
    return None


# ====================================================================== search
def cmd_search(ctx: Ctx, a: ParsedArgs):
    kinds = {"user": "user", "users": "user", "player": "user", "game": "game", "games": "game",
             "group": "group", "groups": "group"}
    args = a["query"].split()
    kind = kinds.get(args[0].lower())
    kw = " ".join(args[1:] if kind else args).strip()
    kind = kind or "user"                       # `search <keyword>` still means users
    if not kw:
        raise ApiError("usage: search <game|user|group> <keyword>")
    n = ctx.limit(10)

    if kind == "user":
        res = ctx.rbx.search_users(kw, 10)[:n]
        t = table(title=f"Users matching '{kw}'")
        t.add_column("Username", style="bold"); t.add_column("Display"); t.add_column("ID", style="grey62")
        for u in res:
            t.add_row(u["name"] + (" ✓" if u.get("hasVerifiedBadge") else ""), u["displayName"], str(u["id"]))
        hint = "user <name> · scout <name> · avatar <name>"
    elif kind == "game":
        res = ctx.rbx.search_games(kw)[:ctx.limit(12)]
        t = table(title=f"Games matching '{kw}'")
        t.add_column("Name", style="bold"); t.add_column("Place id", style="grey62")
        t.add_column("Playing", justify="right"); t.add_column("Rating", justify="right"); t.add_column("Creator")
        for g in res:
            up, down = g.get("totalUpVotes", 0) or 0, g.get("totalDownVotes", 0) or 0
            t.add_row(str(g.get("name"))[:38], str(g.get("rootPlaceId", "—")), fmt_n(g.get("playerCount", 0)),
                      f"{100 * up / (up + down):.0f}%" if up + down else "—", str(g.get("creatorName", ""))[:20])
        hint = "game <place id> · bestserver <place id> · servers <place id>"
    else:
        res = ctx.rbx.search_groups(kw, 10)[:n]
        t = table(title=f"Groups matching '{kw}'")
        t.add_column("Name", style="bold"); t.add_column("ID", style="grey62"); t.add_column("Members", justify="right")
        for g in res:
            t.add_row(g["name"][:40] + (" ✓" if g.get("hasVerifiedBadge") else ""), str(g["id"]), fmt_n(g.get("memberCount", "?")))
        hint = "group <id> · staff <id>"
    if not res:
        raise ApiError(f"no {kind}s found for '{kw}'")
    ctx.stop_loader()

    def render():
        ctx.console.print(t)
        ctx.console.print(f"[grey50]next: {hint}[/]")
    ctx.emit({"kind": kind, "query": kw, "results": res}, render)


def complete_search(ctx: Ctx, done: list[str], idx: int):
    if idx == 0:
        return [("game", "search games"), ("user", "search players"), ("group", "search groups")]
    if idx == 1 and done and done[0].lower() in ("user", "users", "player"):
        return "user"
    return None


# ====================================================================== settings
EVENTS = watcher.KINDS          # every event the watcher can raise (settings notify <event> on|off)
PROTECTED = {"settings", "help", "clear", "cookie", "evil"}


def _onoff(v: str) -> bool:
    if v.lower() in ("on", "true", "yes", "1", "enable", "enabled"):
        return True
    if v.lower() in ("off", "false", "no", "0", "disable", "disabled"):
        return False
    raise ApiError("use on or off")


def _show_settings(ctx: Ctx):
    cfg = ctx.cfg
    flag = lambda v: Text("on", style="green") if v else Text("off", style="grey50")
    t = table(title="Settings")
    t.add_column("Setting", style=f"bold {theme.ACCENT}"); t.add_column("Value"); t.add_column("Change with", style="grey62")
    t.add_row("autofill", cfg.autofill, "settings autofill recent|friends|all")
    t.add_row("trading", flag(cfg.trading), "settings trading on|off   (commands, Rolimons data, notifications)")
    t.add_row("notifications", flag(cfg.notify.get("enabled")), "settings notify on|off")
    ev = Text()
    for k in EVENTS:
        ev.append(("✓ " if cfg.notify.get(k) else "✗ ") + k + "   ", style="green" if cfg.notify.get(k) else "grey50")
    t.add_row("  events", ev, "settings notify <event> on|off")
    t.add_row("poll interval", f"{cfg.poll}s", "settings poll <5-300>  (every watch check runs each poll)")
    t.add_row("watch depth", cfg.watch_depth, "settings depth light|full   (light = presence only; use `snapshot` for the rest)")
    t.add_row("always active", flag(cfg.always_active), "settings always on|off  (watch in the background from login)")
    t.add_row("quiet hours", cfg.quiet_hours or Text("off", style="grey50"),
              "settings quiet HH:MM-HH:MM|off   (no desktop alerts; events still logged)")
    t.add_row("alert sound", cfg.sound, "settings sound beep|off|<file.wav>   (multi-watch)")
    t.add_row("evil mode", flag(cfg.evil), "settings evil on|off   (or just: evil on)")
    t.add_row("disabled commands", ", ".join(cfg.disabled) or "none", "settings disable|enable <command>")
    ctx.stop_loader()
    ctx.console.print(t)
    off = [n for n, c in COMMANDS.items() if disabled_reason(cfg, n)]
    if off:
        ctx.console.print(f"[grey50]currently unavailable:[/] {', '.join(off)}")
    ctx.console.print("[grey50]events:[/] " + " · ".join(f"{k} ({v})" for k, v in EVENTS.items()))


def cmd_settings(ctx: Ctx, args):
    cfg = ctx.cfg
    if not args:
        return _show_settings(ctx)
    key, rest = args[0].lower(), args[1:]
    if key == "autofill":
        mode = (rest[0].lower() if rest else "")
        if mode not in AUTOFILL_MODES:
            raise ApiError(f"autofill must be one of: {', '.join(AUTOFILL_MODES)}")
        cfg.autofill = mode
        if mode != "recent" and not cfg.cookie:
            ctx.console.print("[yellow]![/] No cookie, so your friends can't load yet — run [bold]cookie[/].")
        if ctx.on_autofill_change:
            ctx.on_autofill_change()
        msg = f"autofill → {mode}"
    elif key == "trading":
        if not rest:
            raise ApiError("usage: settings trading on|off")
        cfg.trading = _onoff(rest[0])
        msg = ("trading features ON" if cfg.trading else
               "trading features OFF — " + ", ".join(n for n, c in COMMANDS.items() if c.group == "trading")
               + " disabled; limited-item alerts and RAP/value hidden")
    elif key == "notify":
        if not rest:
            raise ApiError("usage: settings notify on|off   or   settings notify <event> on|off")
        if rest[0].lower() in EVENTS:
            if len(rest) < 2:
                raise ApiError(f"usage: settings notify {rest[0]} on|off")
            cfg.notify[rest[0].lower()] = _onoff(rest[1])
            msg = f"notify {rest[0].lower()} → {'on' if cfg.notify[rest[0].lower()] else 'off'}"
        else:
            try:
                cfg.notify["enabled"] = _onoff(rest[0])
            except ApiError:
                raise ApiError(f"unknown event '{rest[0]}' — choose on|off or one of: {', '.join(EVENTS)}")
            msg = f"desktop notifications {'ON' if cfg.notify['enabled'] else 'OFF'}"
    elif key == "poll":
        if not rest or not rest[0].isdigit() or not 5 <= int(rest[0]) <= 300:
            raise ApiError("usage: settings poll <5-300>  (seconds between dashboard checks)")
        cfg.poll = int(rest[0])
        n = len(watchlist.load())
        msg = f"poll interval → {cfg.poll}s ({'every check, every poll' if cfg.watch_depth == 'full' else 'presence only'})"
        if cfg.watch_depth == "full" and n and cfg.poll * 1.0 < n * 1.5:
            msg += (f"\n  [yellow]![/] {n} players × ~10 checks every {cfg.poll}s is a lot of requests — "
                    "Roblox may rate-limit some checks (the dashboard shows when)")
    elif key == "depth":
        if not rest or rest[0].lower() not in ("light", "full"):
            raise ApiError("usage: settings depth light|full")
        cfg.watch_depth = rest[0].lower()
        msg = ("watch depth → light: presence only. For profile, social, groups, avatar and the rest use "
               "`snapshot <user|all>`" if cfg.watch_depth == "light" else
               "watch depth → full: every deep check runs each poll (request-heavy; Roblox may rate-limit)")
    elif key == "always":
        if not rest:
            raise ApiError("usage: settings always on|off")
        on = _onoff(rest[0])
        cfg.always_active = on
        cfg.save()                               # the background process reads this setting
        try:
            watcher.set_autostart(on)
        except OSError as e:
            raise ApiError(f"couldn't update the Windows startup entry: {e}")
        if on:
            st = watcher.read_state()
            bg_alive = st.get("mode") == "background" and time.time() - st.get("ts", 0) < cfg.poll + 30
            if not bg_alive:
                watcher.start_background()
            msg = ("always active ON — Rbx Watch now runs hidden in the background, starts when you log in, "
                   "and keeps sending notifications with no window open")
        else:
            watcher.stop_background()
            msg = "always active OFF — background watcher stopped and removed from startup"
    elif key == "quiet":
        if not rest:
            raise ApiError("usage: settings quiet HH:MM-HH:MM   or   settings quiet off")
        if rest[0].lower() in ("off", "none", "0"):
            cfg.quiet_hours = ""
            msg = "quiet hours OFF"
        else:
            try:
                watchlist.parse_quiet(rest[0])
            except ValueError as e:
                raise ApiError(str(e))
            cfg.quiet_hours = rest[0]
            msg = f"quiet hours → {rest[0]} (desktop alerts muted then; events are still logged)"
    elif key == "sound":
        if not rest:
            raise ApiError("usage: settings sound beep|off|<path to .wav>")
        val = " ".join(rest)
        if val.lower() in ("beep", "off"):
            cfg.sound = val.lower()
        else:
            from pathlib import Path
            p = Path(val.strip('"')).expanduser()
            if p.suffix.lower() != ".wav" or not p.is_file():
                raise ApiError(f"not a .wav file: {p}")
            cfg.sound = str(p)
        msg = f"alert sound → {cfg.sound}"
    elif key == "evil":
        if not rest:
            raise ApiError("usage: settings evil on|off")
        from .evil import set_evil                  # lazy: evil.py imports this module
        set_evil(ctx, _onoff(rest[0]))
        return
    elif key in ("disable", "enable"):
        if not rest:
            raise ApiError(f"usage: settings {key} <command>")
        name = rest[0].lower()
        if name not in COMMANDS:
            raise ApiError(f"unknown command '{name}'")
        if key == "disable":
            if name in PROTECTED:
                raise ApiError(f"'{name}' can't be disabled")
            if name not in cfg.disabled:
                cfg.disabled.append(name)
            msg = f"{name} disabled"
        else:
            if name in cfg.disabled:
                cfg.disabled.remove(name)
            msg = f"{name} enabled" + (" (but trading is off)" if COMMANDS[name].group == "trading" and not cfg.trading else "")
    else:
        raise ApiError("settings: autofill | trading | notify | poll | depth | always | quiet | sound | evil | "
                       "disable | enable")
    cfg.save()
    ctx.console.print(f"[green]✓[/] {msg}")


def complete_settings(ctx: Ctx, done: list[str], idx: int):
    if idx == 0:
        return [("autofill", "username suggestions"), ("trading", "trading commands + data"),
                ("notify", "desktop notifications"), ("poll", "watch interval"),
                ("always", "watch in the background from login"),
                ("depth", "light = presence only, full = every deep check"),
                ("quiet", "mute desktop alerts between two times"), ("sound", "multi-watch alert sound"),
                ("evil", "red/grey evil mode + upgraded commands"),
                ("disable", "turn a command off"), ("enable", "turn a command back on")]
    key = done[0].lower() if done else ""
    if idx == 1:
        if key == "quiet":
            return [("23:00-07:00", "overnight"), ("off", "no quiet hours")]
        if key == "sound":
            return [("beep", "system beep"), ("off", "silent")]
        if key == "evil":
            return [("on", "evil mode"), ("off", "normal mode")]
        if key == "autofill":
            return list(AUTOFILL_MODES.items())
        if key == "trading":
            return [("on", "enable trading features"), ("off", "disable trading features")]
        if key == "notify":
            return [("on", "all desktop alerts"), ("off", "mute all desktop alerts")] + list(EVENTS.items())
        if key == "poll":
            return [(s, "seconds") for s in ("10", "15", "30", "60")]
        if key == "depth":
            return [("light", "presence only (default); deep reads via snapshot"), ("full", "every check, every poll")]
        if key == "always":
            return [("on", "background watcher, starts at login"), ("off", "only while the dashboard is open")]
        if key == "disable":
            return [(n, "") for n in COMMANDS if n not in PROTECTED and n not in ctx.cfg.disabled]
        if key == "enable":
            return [(n, "") for n in ctx.cfg.disabled]
    if idx == 2 and key == "notify" and len(done) > 1 and done[1].lower() in EVENTS:
        return [("on", ""), ("off", "")]
    return None


# ====================================================================== register
for _name, _cmd in {
    "watchlist":   Command(cmd_watchlist, "watchlist [add|remove|open|stop|log|test]",
                           "Track players; `open` launches the live dashboard + desktop alerts",
                           completer=complete_watchlist, aliases=("wl",), category="Watch",
                           loading="Reading watchlist…"),
    "history":     Command(cmd_history, "history <user> [event ...] [n]",
                           "Everything the watcher logged for a player, by day",
                           completer=complete_history, category="Watch", loading="Reading history…"),
    "bestserver":  Command(cmd_bestserver, "bestserver <place|name> [any|busy|quiet]",
                           "Rank public servers by ping/FPS/fill", aliases=("bs",), category="Games",
                           loading="Scanning servers…"),
    "join":        Command(cmd_join, "join [#|place|name] [serverId]",
                           "Launch Roblox into a server (asks first)", interactive=True, category="Games"),
    "connections": Command(cmd_connections, "connections <a> <b>",
                           "Shared groups, mutual friends/follows, direct links", "user", category="People",
                           loading="Mapping connections…"),
    "export":      Command(cmd_export, "export [html|txt|md] <command ...>",
                           "Save any report to a file", completer=complete_export, loading="Building export…"),
    "search":      Command(cmd_search, "", "Search games, players or groups", completer=complete_search,
                           args=[Arg("query", variadic=True, help="[game|user|group] then the keyword")],
                           aliases=("s",), category="People", loading="Searching…",
                           examples=("search user builder", "search game tower defense --limit 5")),
    "settings":    Command(cmd_settings, "settings [autofill|trading|notify|poll|depth|always|quiet|sound|evil|"
                                         "disable|enable]",
                           "View/change settings, notifications, disabled commands",
                           completer=complete_settings, aliases=("set",)),
}.items():
    register(_name, _cmd)
for _n in ("rolimons", "item", "deals", "inventory", "asset"):
    COMMANDS[_n].group = "trading"
