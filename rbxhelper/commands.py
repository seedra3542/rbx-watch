"""Command implementations. Each command is fn(ctx, args: list[str])."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from rich import box
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .api import ApiError, AuthRequired, Http, Roblox, Rolimons
from .config import Config
from .theme import ACCENT, panel, table

PRESENCE = {0: ("Offline", "grey50"), 1: ("Online", "green"), 2: ("In game", f"bold {ACCENT}"),
            3: ("In Studio", "yellow")}


@dataclass
class Ctx:
    console: Console
    cfg: Config
    rbx: Roblox
    rol: Rolimons
    item_names: list[str] = field(default_factory=list)  # filled for autocomplete
    ask_secret: Callable[[str], str] | None = None
    friend_names: list[str] = field(default_factory=list)   # your own friends, for autofill
    on_autofill_change: Callable[[], None] | None = None
    friendbook: object = None
    last_servers: list = field(default_factory=list)    # (placeId, server) rows from bestserver
    step: Callable[[str], None] = lambda msg: None      # update the loading message
    stop_loader: Callable[[], None] = lambda: None      # stop spinner before animated output


# ------------------------------------------------------------------ helpers
def fmt_n(n) -> str:
    return f"{n:,}" if isinstance(n, (int, float)) else str(n)


def date_of(iso: str | None) -> str:
    return (iso or "?")[:10]


def need(args: list[str], usage: str) -> str:
    if not args:
        raise ApiError(f"usage: {usage}")
    return " ".join(args)


def user_link(ctx: Ctx, who: str) -> dict:
    u = ctx.rbx.resolve_user(who)
    ctx.cfg.remember_user(u["name"])
    return u


def status_text(p: dict | None) -> Text:
    if not p:
        return Text("?", style="grey50")
    label, style = PRESENCE.get(p.get("userPresenceType", 0), ("?", "white"))
    t = Text(label, style=style)
    loc = p.get("lastLocation")
    if p.get("userPresenceType") == 2 and loc:
        t.append(f"  {loc}", style="white")
    return t


def kv_table(rows: list[tuple[str, object]]) -> Table:
    t = Table.grid(padding=(0, 2))
    t.add_column(style=f"bold {ACCENT}", justify="right")
    t.add_column()
    for k, v in rows:
        t.add_row(k, v if isinstance(v, (Text, Table, Group)) else str(v))
    return t


def presence_or_warn(ctx: Ctx, ids: list[int]) -> dict[int, dict]:
    if not ctx.cfg.cookie:
        ctx.console.print("[yellow]![/] Presence (online / in-game / server) needs a cookie. "
                          "Run [bold]cookie[/] to add one — see [bold]help cookie[/].")
        return {}
    try:
        return ctx.rbx.presence(ids)
    except AuthRequired:
        ctx.console.print("[red]Cookie rejected or expired.[/] Run [bold]cookie[/] to update it.")
        return {}


# ------------------------------------------------------------------ user
# ------------------------------------------------------------------ friends / server
def cmd_friends(ctx: Ctx, args):
    u = user_link(ctx, need(args, "friends <username|id>"))
    fr = ctx.rbx.friends(u["id"])
    hidden = ctx.rbx.hidden_friends.get(u["id"], 0)
    pres = presence_or_warn(ctx, [f["id"] for f in fr])
    order = {2: 0, 3: 1, 1: 2, 0: 3}
    fr.sort(key=lambda f: (order.get(pres.get(f["id"], {}).get("userPresenceType", 0), 3), f["name"].lower()))
    t = table(title=f"{u['name']}'s friends ({len(fr)})")
    for c in ("Username", "Display", "ID", "Status"):
        t.add_column(c)
    for f in fr:
        t.add_row(f["name"], f["displayName"], str(f["id"]), status_text(pres.get(f["id"])))
    ctx.console.print(t)
    if hidden:
        ctx.console.print(f"[grey50]+ {hidden} more Roblox won't show you (placeholder ID -1: "
                          "private, deleted or moderated accounts)[/]")


def cmd_server(ctx: Ctx, args):
    """Who among a user's friends is in the same server as them?"""
    u = user_link(ctx, need(args, "server <username|id>"))
    hidden = False
    try:
        fr = ctx.rbx.friends(u["id"])
    except AuthRequired:
        raise
    except ApiError:
        # Their friend list is hidden from us — fall back to checking *our own* friends instead.
        me = ctx.rbx.me()
        fr = [f for f in ctx.rbx.friends(me["id"]) if f["id"] != u["id"]]
        hidden = True
        ctx.console.print(f"[yellow]![/] {u['name']}'s friend list is hidden by Roblox, so I'm checking "
                          "[bold]your[/] friends against their server instead.")
    names = {f["id"]: f["name"] for f in fr}
    pres = presence_or_warn(ctx, [u["id"]] + list(names))
    me = pres.get(u["id"])
    if not me:
        return
    ctx.console.print(panel(kv_table([("User", u["name"]), ("Status", status_text(me))]),
                            border_style=ACCENT, title="Target"))
    if me.get("userPresenceType") != 2:
        ctx.console.print(f"[yellow]{u['name']} isn't in a game right now[/] "
                          "(or their privacy settings hide it from your account).")
        return

    place, job = me.get("rootPlaceId") or me.get("placeId"), me.get("gameId")
    same_server, same_game = [], []
    for fid, name in names.items():
        p = pres.get(fid)
        if not p or p.get("userPresenceType") != 2:
            continue
        if job and p.get("gameId") == job:
            same_server.append((name, fid, p))
        elif (p.get("rootPlaceId") or p.get("placeId")) == place:
            same_game.append((name, fid, p))

    if not job:
        ctx.console.print("[yellow]Their server id is hidden[/] (they aren't joinable by you), so I can only "
                          "match by game, not by exact server.")
    t = table(title=(f"Your friends in {u['name']}'s game {place}" if hidden
                                    else f"Friends of {u['name']} in game {place}"))
    t.add_column("Friend"); t.add_column("ID"); t.add_column("Where")
    for name, fid, _ in same_server:
        t.add_row(f"[bold green]{name}[/]", str(fid), "[green]SAME SERVER[/]")
    for name, fid, p in same_game:
        t.add_row(name, str(fid), "[yellow]same game, different/hidden server[/]")
    if same_server or same_game:
        ctx.console.print(t)
    else:
        ctx.console.print("[grey50]None of their friends are in that game.[/]")
    if job:
        ctx.console.print(f"[grey50]server id: {job}[/]")


def cmd_mutual(ctx: Ctx, args):
    if len(args) != 2:
        raise ApiError("usage: mutual <user1> <user2>")
    a, b = user_link(ctx, args[0]), user_link(ctx, args[1])
    fa = {f["id"]: f for f in ctx.rbx.friends(a["id"])}
    fb = {f["id"]: f for f in ctx.rbx.friends(b["id"])}
    common = [fa[i] for i in fa.keys() & fb.keys()]
    t = table(title=f"Mutual friends: {a['name']} & {b['name']} ({len(common)})")
    t.add_column("Username"); t.add_column("ID")
    for f in sorted(common, key=lambda f: f["name"].lower()):
        t.add_row(f["name"], str(f["id"]))
    ctx.console.print(t)
    if b["id"] in fa:
        ctx.console.print("[green]They are friends with each other.[/]")


# ------------------------------------------------------------------ groups
def cmd_groups(ctx: Ctx, args):
    u = user_link(ctx, need(args, "groups <username|id>"))
    gs = ctx.rbx.user_groups(u["id"])
    gs.sort(key=lambda g: -g["role"]["rank"])
    t = table(title=f"{u['name']} is in {len(gs)} groups")
    t.add_column("Group"); t.add_column("ID"); t.add_column("Role"); t.add_column("Rank", justify="right")
    t.add_column("Members", justify="right")
    for g in gs:
        gr = g["group"]
        t.add_row(gr["name"], str(gr["id"]), g["role"]["name"], str(g["role"]["rank"]),
                  fmt_n(gr.get("memberCount", "?")))
    ctx.console.print(t)


def cmd_group(ctx: Ctx, args):
    q = need(args, "group <id|name>")
    if q.isdigit():
        gid = int(q)
    else:
        res = ctx.rbx.search_groups(q, 10)
        if not res:
            raise ApiError("no groups found")
        if len(res) > 1:
            t = table(title=f"Groups matching '{q}' (showing top hit below)")
            t.add_column("ID"); t.add_column("Name"); t.add_column("Members", justify="right")
            for g in res:
                t.add_row(str(g["id"]), g["name"], fmt_n(g.get("memberCount", "?")))
            ctx.console.print(t)
        gid = res[0]["id"]
    g = ctx.rbx.group(gid)
    owner = g.get("owner")
    rows = [
        ("Name", g["name"] + ("  ✓" if g.get("hasVerifiedBadge") else "")),
        ("ID", g["id"]),
        ("Owner", f"{owner['username']} ({owner['userId']})" if owner else "[none]"),
        ("Members", fmt_n(g.get("memberCount"))),
        ("Public entry", "yes" if g.get("publicEntryAllowed") else "no (approval required)"),
        ("Link", f"https://www.roblox.com/communities/{g['id']}"),
    ]
    if g.get("description"):
        rows.append(("About", g["description"][:400].strip()))
    if g.get("shout") and g["shout"].get("body"):
        rows.append(("Shout", g["shout"]["body"][:200]))
    ctx.console.print(panel(kv_table(rows), title=f"[bold]{g['name']}[/]", border_style=ACCENT))
    roles = ctx.rbx.group_roles(gid)
    t = table(title="Roles")
    t.add_column("Rank", justify="right"); t.add_column("Role"); t.add_column("Members", justify="right")
    for r in sorted(roles, key=lambda r: -r["rank"]):
        t.add_row(str(r["rank"]), r["name"], fmt_n(r.get("memberCount", "?")))
    ctx.console.print(t)
    try:
        games = ctx.rbx.group_games(gid)
        if games:
            t = table(title="Group games")
            t.add_column("Name"); t.add_column("Visits", justify="right"); t.add_column("Playing", justify="right")
            for gm in games[:8]:
                t.add_row(gm["name"], fmt_n(gm.get("placeVisits", 0)), fmt_n(gm.get("playing", 0)))
            ctx.console.print(t)
    except ApiError:
        pass


# ------------------------------------------------------------------ games
def _place_from(ctx: Ctx, q: str) -> int:
    if q.isdigit():
        return int(q)
    res = ctx.rbx.search_games(q)
    if not res:
        raise ApiError(f"no games found for '{q}'")
    top = res[0]
    ctx.console.print(f"[grey50]using top result: {top.get('name')} ({top.get('rootPlaceId')})[/]")
    return int(top["rootPlaceId"])


def cmd_game(ctx: Ctx, args):
    place = _place_from(ctx, need(args, "game <placeId|name>"))
    uni = ctx.rbx.universe_of_place(place)
    g = ctx.rbx.game(uni)
    v = ctx.rbx.votes(uni)
    up, down = v.get("upVotes", 0), v.get("downVotes", 0)
    pct = f"{100 * up / (up + down):.0f}%" if up + down else "n/a"
    creator = g.get("creator", {})
    rows = [
        ("Name", g["name"]), ("Creator", f"{creator.get('name')} ({creator.get('type')})"),
        ("Place / Universe", f"{place} / {uni}"),
        ("Playing", fmt_n(g.get("playing"))), ("Visits", fmt_n(g.get("visits"))),
        ("Favorites", fmt_n(g.get("favoritedCount"))), ("Likes", f"{fmt_n(up)} ({pct})"),
        ("Max players", g.get("maxPlayers")), ("Created", date_of(g.get("created"))),
        ("Updated", date_of(g.get("updated"))),
        ("Link", f"https://www.roblox.com/games/{place}"),
    ]
    if g.get("description"):
        rows.append(("About", g["description"][:300]))
    ctx.console.print(panel(kv_table(rows), title=f"[bold]{g['name']}[/]", border_style=ACCENT))


def cmd_servers(ctx: Ctx, args):
    place = _place_from(ctx, need(args, "servers <placeId|name>"))
    sv = ctx.rbx.servers(place, 25)
    t = table(title=f"Public servers for {place} (top {len(sv)})")
    t.add_column("Server id"); t.add_column("Players", justify="right")
    t.add_column("Ping", justify="right"); t.add_column("FPS", justify="right")
    for s in sv:
        t.add_row(s["id"][:13] + "…", f"{s.get('playing', 0)}/{s.get('maxPlayers', '?')}",
                  f"{s.get('ping', '?')}", f"{s.get('fps', 0):.0f}")
    ctx.console.print(t)


# ------------------------------------------------------------------ rolimons
def deal_score(item: dict) -> float:
    """Return how good a 'deal' this item looks like; higher = better, <= 0 = not a deal.

    `item` has: name, rap, value (None if Rolimons hasn't valued it), demand
    ('Terrible'..'Amazing'), trend ('Lowering'..'Raising'), projected, hyped, rare.
    """
    # TODO(human): replace this placeholder with your own deal-scoring logic.
    if not item["value"] or item["rap"] <= 0:
        return 0.0
    return (item["value"] - item["rap"]) / item["value"]


def cmd_item(ctx: Ctx, args):
    q = need(args, "item <name|acronym|id>")
    res = ctx.rol.find_item(q)
    if not res:
        raise ApiError("no matching limited")
    if len(res) > 1:
        t = table(title=f"Matches for '{q}'")
        for c in ("ID", "Name", "RAP", "Value"):
            t.add_column(c)
        for i in res:
            t.add_row(str(i["id"]), i["name"], fmt_n(i["rap"]), fmt_n(i["value"] or "—"))
        ctx.console.print(t)
        return
    i = res[0]
    tags = [n for n, on in (("projected", i["projected"]), ("hyped", i["hyped"]), ("rare", i["rare"])) if on]
    rows = [("Name", f"{i['name']}" + (f" [{i['acronym']}]" if i["acronym"] else "")),
            ("ID", i["id"]), ("RAP", fmt_n(i["rap"])), ("Value", fmt_n(i["value"] or "unvalued")),
            ("Default value", fmt_n(i["default"])), ("Demand", i["demand"]), ("Trend", i["trend"]),
            ("Flags", ", ".join(tags) or "none"),
            ("Rolimons", f"https://www.rolimons.com/item/{i['id']}")]
    ctx.console.print(panel(kv_table(rows), title=f"[bold]{i['name']}[/]", border_style=ACCENT))


def cmd_deals(ctx: Ctx, args):
    items = ctx.rol.items().values()
    ranked = sorted(((deal_score(i), i) for i in items), key=lambda x: -x[0])
    ranked = [(s, i) for s, i in ranked if s > 0][:15]
    t = table(title="Top deals (by your deal_score)")
    for c in ("Score", "Item", "RAP", "Value", "Demand", "Trend"):
        t.add_column(c, justify="right" if c in ("Score", "RAP", "Value") else "left")
    for s, i in ranked:
        t.add_row(f"{s:.2f}", i["name"], fmt_n(i["rap"]), fmt_n(i["value"]), i["demand"], i["trend"])
    ctx.console.print(t)


def cmd_rolimons(ctx: Ctx, args):
    u = user_link(ctx, need(args, "rolimons <username|id>"))
    r = ctx.rol.player(u["id"])
    if not r.get("playerExists", True):
        raise ApiError("Rolimons has no data for that player")
    import datetime as _dt
    stamps = {"last_online", "stats_updated"}
    rows = []
    for k in ("name", "rank", "value", "rap", "premium", "privacy_enabled", "terminated",
              "last_online", "last_location", "stats_updated", "rap_was", "value_was"):
        if k not in r:
            continue
        v = r[k]
        if k in stamps and isinstance(v, (int, float)):
            v = _dt.datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M")
        elif k in ("premium", "privacy_enabled", "terminated"):
            v = "yes" if v else "no"
        rows.append((k.replace("_", " ").title(), fmt_n(v)))
    rows.append(("Profile", f"https://www.rolimons.com/player/{u['id']}"))
    ctx.console.print(panel(kv_table(rows), title=f"[bold]Rolimons — {u['name']}[/]", border_style=ACCENT))


def cmd_inventory(ctx: Ctx, args):
    u = user_link(ctx, need(args, "inventory <username|id>"))
    try:
        inv = ctx.rbx.collectibles(u["id"])
    except ApiError as e:
        raise ApiError(f"couldn't read inventory ({e}) — it's probably private")
    items = ctx.rol.items()
    total_rap = total_val = 0
    rows = []
    for c in inv:
        ri = items.get(c["assetId"])
        val = (ri["value"] if ri and ri["value"] else c.get("recentAveragePrice") or 0)
        total_rap += c.get("recentAveragePrice") or 0
        total_val += val
        rows.append((val, c["name"], c.get("recentAveragePrice") or 0, c.get("serialNumber")))
    rows.sort(reverse=True)
    t = table(title=f"{u['name']}'s limiteds — {len(inv)} items · "
                                         f"RAP {fmt_n(total_rap)} · Value {fmt_n(total_val)}")
    t.add_column("Item"); t.add_column("RAP", justify="right"); t.add_column("Value", justify="right")
    t.add_column("Serial", justify="right")
    for val, name, rap, serial in rows[:15]:
        t.add_row(name, fmt_n(rap), fmt_n(val), str(serial or "—"))
    ctx.console.print(t)
    if len(rows) > 15:
        ctx.console.print(f"[grey50]…and {len(rows) - 15} more[/]")


def cmd_badges(ctx: Ctx, args):
    u = user_link(ctx, need(args, "badges <username|id>"))
    bs = ctx.rbx.badges(u["id"])
    t = table(title=f"Recent badges for {u['name']}")
    t.add_column("Badge"); t.add_column("Game")
    for b in bs:
        t.add_row(b["name"], (b.get("awarder") or {}).get("name", "") or str((b.get("awarder") or {}).get("id", "")))
    ctx.console.print(t)


def cmd_activity(ctx: Ctx, args):
    """Infer what an (offline) user has been playing from their most recent badges."""
    u = user_link(ctx, need(args, "activity <username|id>"))
    rows = [("User", u["name"])]
    if ctx.cfg.cookie:
        try:
            p = ctx.rbx.presence([u["id"]]).get(u["id"])
            if p:
                rows.append(("Status", status_text(p)))
                if p.get("lastOnline"):
                    rows.append(("Last online", p["lastOnline"][:16].replace("T", " ") + " UTC"))
        except ApiError:
            pass
    try:
        r = ctx.rol.player(u["id"])
        if r.get("last_location"):
            rows.append(("Rolimons last seen", r["last_location"]))
    except ApiError:
        pass
    ctx.console.print(panel(kv_table(rows), title="Last known", border_style=ACCENT))

    badges = ctx.rbx.badges(u["id"], 25)
    if not badges:
        ctx.console.print("[grey50]No public badges — nothing to infer a recent game from.[/]")
        return
    dates = ctx.rbx.badge_dates(u["id"], [b["id"] for b in badges])
    names: dict = {}
    entries = []
    for b in badges:
        uni = (b.get("awardingUniverse") or {})
        key = uni.get("id") or (b.get("awarder") or {}).get("id")
        if key not in names:
            if uni.get("name"):
                names[key] = uni["name"]
            else:
                try:  # awarder is a place id → look the game up
                    names[key] = ctx.rbx.game(ctx.rbx.universe_of_place(int(key)))["name"]
                except (ApiError, TypeError, ValueError):
                    names[key] = f"place {key}"
        entries.append((dates.get(b["id"], ""), names[key], b["name"]))
    entries.sort(reverse=True)
    t = table(title=f"Recent badge activity — {u['name']} (inferred)")
    t.add_column("When (UTC)"); t.add_column("Game"); t.add_column("Badge")
    for when, game, badge in entries[:15]:
        t.add_row(when[:16].replace("T", " "), game, badge)
    ctx.console.print(t)
    ctx.console.print("[grey50]Badges only show games where they earned one, so this is a hint, not a full history.[/]")


# ------------------------------------------------------------------ meta
def cmd_cookie(ctx: Ctx, args):
    if args and args[0] == "clear":
        ctx.cfg.set_cookie("")
        ctx.cfg.save()
        ctx.console.print("[green]Cookie removed.[/]")
        return
    ctx.console.print(panel(
        "Presence (who is online / in which server) only works with a logged-in session.\n"
        "• Use an [bold]alt account[/] if you can — never paste this cookie anywhere else.\n"
        "• It's stored [bold]encrypted[/] (Windows DPAPI) in ~/.rbxhelper/config.json and only ever sent to *.roblox.com.\n"
        "• Alternatively set the ROBLOX_COOKIE environment variable instead of saving it.\n"
        "• Get it: browser dev tools → Application → Cookies → roblox.com → .ROBLOSECURITY",
        title="cookie", border_style=ACCENT))
    val = ctx.ask_secret("paste .ROBLOSECURITY (hidden, Enter to cancel): ") if ctx.ask_secret else ""
    if val.strip():
        ctx.cfg.set_cookie(val.strip())
        ctx.cfg.save()
        if ctx.on_autofill_change:
            ctx.on_autofill_change()
        ctx.console.print("[green]Saved.[/] Try: [bold]friends <user>[/]")


AUTOFILL_MODES = {
    "recent":  "usernames you've looked up before",
    "friends": "recent + your own friends (needs cookie)",
    "all":     "recent + friends + live search of every Roblox user as you type",
}


def cmd_clear(ctx: Ctx, args):
    """Wipe all command output (screen + scrollback), then redraw just the header and tip."""
    import sys
    from .ui import header, tip_line
    ctx.stop_loader()
    sys.stdout.write("[2J[3J[H")   # clear screen, scrollback, cursor home
    sys.stdout.flush()
    prev = getattr(ctx.console, "indent", 0)
    ctx.console.indent = 0
    try:
        ctx.console.print()
        header(ctx.console, ctx, animate=False)
        tip_line(ctx.console)
    finally:
        ctx.console.indent = prev


@dataclass
class Command:
    fn: Callable
    usage: str
    desc: str
    arg: str  # completion kind: user | item | group | none
    interactive: bool = False  # runs its own live UI / prompts (no spinner)
    group: str = ""            # "trading" commands can be switched off in settings
    completer: Callable | None = None  # fn(ctx, done_args, idx) -> [(text, meta)] | "user" | None


COMMANDS: dict[str, Command] = {
    "friends":   Command(cmd_friends, "friends <name|id>", "Friend list with live presence", "user"),
    "server":    Command(cmd_server, "server <name|id>", "Which of their friends are in THEIR server", "user"),
    "mutual":    Command(cmd_mutual, "mutual <a> <b>", "Mutual friends between two users", "user"),
    "groups":    Command(cmd_groups, "groups <name|id>", "All groups a user is in + roles", "user"),
    "group":     Command(cmd_group, "group <id|name>", "Group details, roles, games", "group"),
    "inventory": Command(cmd_inventory, "inventory <name|id>", "Limiteds with RAP/value totals", "user"),
    "badges":    Command(cmd_badges, "badges <name|id>", "Recent badges", "user"),
    "activity":  Command(cmd_activity, "activity <name|id>", "Last seen + games inferred from recent badges (works offline)", "user"),
    "rolimons":  Command(cmd_rolimons, "rolimons <name|id>", "Rolimons player stats", "user"),
    "item":      Command(cmd_item, "item <name|acronym|id>", "Rolimons item value/demand/trend", "item"),
    "deals":     Command(cmd_deals, "deals", "Rank limiteds by deal score", "none"),
    "game":      Command(cmd_game, "game <placeId|name>", "Game stats", "none"),
    "servers":   Command(cmd_servers, "servers <placeId|name>", "Public servers: players/ping/fps", "none"),
    "cookie":    Command(cmd_cookie, "cookie [clear]", "Set session cookie (needed for presence)", "none", True),
    "clear":     Command(cmd_clear, "clear", "Clear the screen", "none"),
}


def disabled_reason(cfg, name: str) -> str:
    """Why a command is unavailable ('' if it's fine): switched off individually, or trading is off."""
    c = COMMANDS.get(name)
    if name in cfg.disabled:
        return "disabled in settings"
    if c and c.group == "trading" and not cfg.trading:
        return "trading features are off"
    return ""
