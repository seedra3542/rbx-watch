"""Command implementations. Each command is fn(ctx, args: list[str])."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from rich import box
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .api import ApiError, AuthRequired, Http, NotVisible, Roblox, Rolimons
from .approx import (BASIS_MUTUAL, VERDICT_CONFIRMED, VERDICT_NOT_FRIEND, VERDICT_UNVERIFIED, VERIFY_CAP,
                     build_pool, friend_ids, verdict, walk_ids)
from .config import Config
from .privacy import describe_presence, shown, summarize_public_servers
from . import theme
from .cmdkit import Arg, Flag, ParsedArgs, parse, usage_line
from .theme import panel, table


def presence_style(kind: int) -> tuple[str, str]:
    """(label, style) for a userPresenceType; read at call time so the theme can switch live."""
    return {0: ("Offline", "grey50"), 1: ("Online", theme.OK), 2: ("In game", f"bold {theme.ACCENT}"),
            3: ("In Studio", theme.WARN)}.get(kind, ("?", "white"))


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
    opts: dict = field(default_factory=dict)            # global flags for the running command (--json, --limit…)
    emitted: bool = False                               # set when the running command called emit()

    def limit(self, default: int) -> int:
        """Row cap: --limit N if given (at least 1), else the command's default."""
        n = self.opts.get("limit")
        return max(1, n) if isinstance(n, int) else default

    def emit(self, data, render: Callable[[], None]) -> None:
        """Hand over a result. --json prints `data` as JSON instead of calling `render`;
        --out PATH also writes the JSON to that file."""
        import json as _json
        from pathlib import Path
        self.emitted = True
        text = None
        if self.opts.get("json") or self.opts.get("out"):
            text = _json.dumps(data, indent=2, default=str, ensure_ascii=False)
        if self.opts.get("json"):
            self.stop_loader()
            self.console.print(text, markup=False, highlight=False, soft_wrap=True)
        else:
            render()
        if self.opts.get("out"):
            path = Path(self.opts["out"]).expanduser()
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text + "\n", "utf-8")
            except OSError as e:
                raise ApiError(f"couldn't write {path}: {e}")
            if not self.opts.get("json"):
                self.console.print(f"[green]✓[/] saved → [bold]{path}[/]")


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
    label, style = presence_style(p.get("userPresenceType", 0))
    t = Text(label, style=style)
    loc = p.get("lastLocation")
    if p.get("userPresenceType") == 2 and loc:
        t.append(f"  {loc}", style="white")
    return t


def kv_table(rows: list[tuple[str, object]]) -> Table:
    t = Table.grid(padding=(0, 2))
    t.add_column(style=f"bold {theme.ACCENT}", justify="right")
    t.add_column()
    for k, v in rows:
        t.add_row(k, v if isinstance(v, (Text, Table, Group)) else str(v))
    return t


def presence_or_warn(ctx: Ctx, ids: list[int]) -> dict[int, dict]:
    """Presence for these ids (an anonymous endpoint; a saved cookie is sent along if there is one)."""
    try:
        return ctx.rbx.presence(ids)
    except AuthRequired:                      # not expected for this endpoint: report it, don't build around it
        ctx.console.print("[yellow]![/] Roblox answered the presence request with HTTP 401, which is unexpected "
                          "for this endpoint. Run [bold]debug presence <user>[/] to see the raw response.")
        return {}


# ------------------------------------------------------------------ user
# ------------------------------------------------------------------ friends / server
def cmd_friends(ctx: Ctx, a: ParsedArgs):
    u = user_link(ctx, a["user"])
    try:
        fr = ctx.rbx.friends(u["id"])
    except NotVisible:
        n = ctx.rbx.count(u["id"], "friends")
        ctx.console.print(f"[yellow]![/] {u['name']} has {shown(n)} friends (count as returned by Roblox). "
                          "The list itself was refused (HTTP 403), so none of them are shown.")
        ctx.console.print(f"[grey50]Public info still works: follows {u['name']} · groups {u['name']} · "
                          f"user {u['name']} · snapshot {u['name']}[/]")
        return
    hidden = ctx.rbx.hidden_friends.get(u["id"], 0)
    pres = presence_or_warn(ctx, [f["id"] for f in fr])
    order = {2: 0, 3: 1, 1: 2, 0: 3}
    fr.sort(key=lambda f: (order.get(pres.get(f["id"], {}).get("userPresenceType", 0), 3), f["name"].lower()))
    if a.get("online"):
        fr = [f for f in fr if pres.get(f["id"], {}).get("userPresenceType", 0) != 0]
    total = len(fr)
    fr = fr[:ctx.limit(len(fr))]
    data = {"user": {"id": u["id"], "name": u["name"]}, "count": total, "hidden": hidden,
            "friends": [{"id": f["id"], "name": f["name"], "displayName": f["displayName"],
                         "presence": presence_style(pres.get(f["id"], {}).get("userPresenceType", 0))[0]
                         if f["id"] in pres else None} for f in fr]}

    def render():
        t = table(title=f"{u['name']}'s friends ({total})" + (f" · showing {len(fr)}" if len(fr) < total else ""))
        for c in ("Username", "Display", "ID", "Status"):
            t.add_column(c)
        for f in fr:
            t.add_row(f["name"], f["displayName"], str(f["id"]), status_text(pres.get(f["id"])))
        ctx.console.print(t)
        if hidden:
            ctx.console.print(f"[grey50]+ {hidden} more Roblox won't show you (placeholder ID -1: "
                              "private, deleted or moderated accounts)[/]")
    ctx.emit(data, render)


def _public_server_note(ctx: Ctx, u: dict, view) -> None:
    """Joining is restricted for this account: say what the public data does and doesn't show."""
    ctx.console.print(f"[yellow]No server id returned[/] — Roblox doesn't show {u['name']}'s server to your account "
                      "(joins restricted, or not visible to you; the response doesn't say which), "
                      "so I won't try to work out which server they're in.")
    if not view.place_id:
        ctx.console.print(f"[grey50]Roblox returned no place id"
                          + (f" (lastLocation as returned: {view.location})" if view.location else "")
                          + ", so there's nothing public to look up.[/]")
        return
    rows = [("lastLocation", view.location or "not returned"), ("Place id", view.place_id)]
    try:        # games.roblox.com/v1/games by universe id; the universe comes from the place id
        rows.append(("Game name", f"{ctx.rbx.game(ctx.rbx.universe_of_place(view.place_id))['name']}"
                                  "  (resolved from the place id)"))
    except ApiError as e:
        rows.append(("Game name", f"couldn't be resolved ({e})"))
    try:
        info = summarize_public_servers(ctx.rbx.servers(view.place_id, 100))
    except ApiError as e:
        rows.append(("Public servers", f"couldn't list them ({e})"))
    else:
        if info["servers"]:
            rows.append(("Public servers", f"{info['servers']} listed · {info['players']} players "
                                           f"(first page of the public list)"))
            verdict = "They appear to be in this game, which has public servers."
        else:
            rows.append(("Public servers", "none listed"))
            verdict = ("They appear to be in this game, but it lists no public servers "
                       "(it may be private, VIP-only or restricted).")
        rows.append(("Read", verdict))
    ctx.console.print(panel(kv_table(rows), border_style=theme.ACCENT, title="Public information only"))
    ctx.console.print("[grey50]Roblox's public data can't say whether they're in a public, private or VIP "
                      "server, or which one.[/]")


def cmd_server(ctx: Ctx, args):
    """Is this player in a game, and which of their friends are in the same server?

    Uses only what Roblox shows your account: no server matching when the server id is withheld,
    and no substitute data when their friend list is private.
    """
    u = user_link(ctx, need(args, "server <username|id>"))
    p = presence_or_warn(ctx, [u["id"]]).get(u["id"])
    if not p:
        return
    view = describe_presence(p)
    ctx.console.print(panel(kv_table([("User", u["name"]), ("Status", status_text(p))]),
                            border_style=theme.ACCENT, title="Target"))
    if view.state != "in_game":
        ctx.console.print(f"[yellow]{u['name']} isn't in a game right now[/] "
                          "(or their privacy settings hide it from your account).")
        return
    if view.server_hidden:
        _public_server_note(ctx, u, view)
        return

    try:
        fr = ctx.rbx.friends(u["id"])
    except NotVisible:
        ctx.console.print(f"[yellow]![/] Roblox didn't return {u['name']}'s friend list (HTTP 403), "
                          "so I can't list friends in their server.")
        ctx.console.print(f"[grey50]server id: {view.server_id} · public alternatives: follows, groups, connections[/]")
        return
    names = {f["id"]: f["name"] for f in fr}
    pres = presence_or_warn(ctx, list(names))
    place, job = view.place_id, view.server_id
    same_server, same_game = [], []
    for fid, name in names.items():
        fp = describe_presence(pres.get(fid))
        if fp.state != "in_game":
            continue
        if fp.server_id == job:
            same_server.append((name, fid))
        elif fp.place_id == place:
            same_game.append((name, fid))

    t = table(title=f"Friends of {u['name']} in game {place}")
    t.add_column("Friend"); t.add_column("ID"); t.add_column("Where")
    for name, fid in same_server:
        t.add_row(f"[bold green]{name}[/]", str(fid), "[green]SAME SERVER[/]")
    for name, fid in same_game:
        t.add_row(name, str(fid), "[yellow]same game, different/hidden server[/]")
    if same_server or same_game:
        ctx.console.print(t)
    else:
        ctx.console.print("[grey50]None of their visible friends are in that game.[/]")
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


def cmd_approx(ctx: Ctx, args):
    """Approximate friends from public follow lists, checked against each candidate's own friend list."""
    u = user_link(ctx, need(args, "approx <username|id>"))
    uid = u["id"]
    real = ctx.rbx.count(uid, "friends")
    fol = walk_ids(ctx.rbx.h, uid, "followers")
    fing = walk_ids(ctx.rbx.h, uid, "followings")
    refused = [label for label, w in (("followers", fol), ("followings", fing)) if w.refused]
    if refused:
        ctx.console.print(f"[yellow]![/] Roblox refused {u['name']}'s {' and '.join(refused)} list (HTTP 403), "
                          "so the candidate pool can't be built.")
        return

    pool = build_pool(set(fol.ids), set(fing.ids))
    verdicts: dict[int, str] = {}
    note = ""
    if not ctx.cfg.cookie:
        note = "No cookie, so candidate friend lists can't be read and nothing is confirmed. Run cookie to enable."
    else:
        for cid, _basis in pool[:VERIFY_CAP]:
            try:
                ids, complete = friend_ids(ctx.rbx.h, cid)
            except AuthRequired:
                note = "Cookie was rejected, so candidate friend lists couldn't be read."
                break
            except ApiError:
                ids, complete = None, False          # one bad candidate doesn't stop the run
            verdicts[cid] = verdict(ids, complete, uid)

    # Show confirmed friends, every mutual follow that isn't ruled out, and one-way follows only when confirmed.
    shown_rows = [(cid, basis) for cid, basis in pool
                  if verdicts.get(cid) != VERDICT_NOT_FRIEND
                  and (basis == BASIS_MUTUAL or verdicts.get(cid) == VERDICT_CONFIRMED)]
    names = ctx.rbx.users_by_ids([cid for cid, _ in shown_rows]) if shown_rows else {}
    order = {VERDICT_CONFIRMED: 0, VERDICT_UNVERIFIED: 1}
    shown_rows.sort(key=lambda r: (order.get(verdicts.get(r[0]), 2), r[1] != BASIS_MUTUAL,
                                   (names.get(r[0], {}).get("name") or "").lower()))

    t = table(title=f"Approx friends of {u['name']} ({len(shown_rows)} shown)")
    for c in ("Username", "ID", "Status", "Basis"):
        t.add_column(c)
    for cid, basis in shown_rows:
        v = verdicts.get(cid)
        status = {VERDICT_CONFIRMED: "confirmed friend", VERDICT_UNVERIFIED: "unverified"}.get(v, "not checked")
        t.add_row(names.get(cid, {}).get("name") or f"<{cid}>", str(cid), status, basis)
    ctx.console.print(t)

    confirmed = sum(1 for v in verdicts.values() if v == VERDICT_CONFIRMED)
    not_friend = sum(1 for v in verdicts.values() if v == VERDICT_NOT_FRIEND)
    ctx.console.print(f"[grey50]Followers {len(fol.ids):,}{'' if fol.complete else ' (truncated, read partly)'} · "
                      f"followings {len(fing.ids):,}{'' if fing.complete else ' (truncated, read partly)'} · "
                      f"candidates {len(pool):,} · friend lists checked {len(verdicts):,} "
                      f"(cap {VERIFY_CAP}) · confirmed {confirmed} · ruled out {not_friend} · "
                      f"friends {shown(real)} (count as returned by Roblox)[/]")
    if not fol.complete or not fing.complete:
        ctx.console.print("[yellow]![/] A list was cut off at the read limit, so the pool may miss people.")
    if note:
        ctx.console.print(f"[yellow]![/] {note}")
    ctx.console.print("[grey50]Finds friends who follow or are followed by the target. A friend with no follow "
                      "link in either direction can't be found from public lists. Unverified rows are mutual "
                      "follows only: not confirmed friendships.[/]")


# ------------------------------------------------------------------ groups
def cmd_groups(ctx: Ctx, a: ParsedArgs):
    u = user_link(ctx, a["user"])
    gs = ctx.rbx.user_groups(u["id"])
    gs.sort(key=lambda g: -g["role"]["rank"])
    total = len(gs)
    gs = gs[:ctx.limit(total)]
    data = {"user": {"id": u["id"], "name": u["name"]}, "count": total,
            "groups": [{"id": g["group"]["id"], "name": g["group"]["name"], "role": g["role"]["name"],
                        "rank": g["role"]["rank"], "members": g["group"].get("memberCount")} for g in gs]}

    def render():
        t = table(title=f"{u['name']} is in {total} groups" + (f" · showing {len(gs)}" if len(gs) < total else ""))
        t.add_column("Group"); t.add_column("ID"); t.add_column("Role"); t.add_column("Rank", justify="right")
        t.add_column("Members", justify="right")
        for g in gs:
            gr = g["group"]
            t.add_row(gr["name"], str(gr["id"]), g["role"]["name"], str(g["role"]["rank"]),
                      fmt_n(gr.get("memberCount", "?")))
        ctx.console.print(t)
    ctx.emit(data, render)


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
    ctx.console.print(panel(kv_table(rows), title=f"[bold]{g['name']}[/]", border_style=theme.ACCENT))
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


def cmd_game(ctx: Ctx, a: ParsedArgs):
    place = _place_from(ctx, a["game"])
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
    data = {"placeId": place, "universeId": uni, "name": g.get("name"), "creator": creator,
            "playing": g.get("playing"), "visits": g.get("visits"), "favorites": g.get("favoritedCount"),
            "upVotes": up, "downVotes": down, "maxPlayers": g.get("maxPlayers"),
            "created": g.get("created"), "updated": g.get("updated")}
    ctx.emit(data, lambda: ctx.console.print(panel(kv_table(rows), title=f"[bold]{g['name']}[/]",
                                                   border_style=theme.ACCENT)))


def cmd_servers(ctx: Ctx, a: ParsedArgs):
    place = _place_from(ctx, a["game"])
    sv = ctx.rbx.servers(place, 100 if ctx.limit(25) > 25 else 25)[:ctx.limit(25)]
    data = {"placeId": place, "servers": [{"id": s["id"], "playing": s.get("playing"), "maxPlayers": s.get("maxPlayers"),
                                           "ping": s.get("ping"), "fps": s.get("fps")} for s in sv]}

    def render():
        t = table(title=f"Public servers for {place} (top {len(sv)})")
        t.add_column("Server id"); t.add_column("Players", justify="right")
        t.add_column("Ping", justify="right"); t.add_column("FPS", justify="right")
        for s in sv:
            t.add_row(s["id"][:13] + "…", f"{s.get('playing', 0)}/{s.get('maxPlayers', '?')}",
                      f"{s.get('ping', '?')}", f"{s.get('fps', 0):.0f}")
        ctx.console.print(t)
    ctx.emit(data, render)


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


def cmd_item(ctx: Ctx, a: ParsedArgs):
    q = a["item"]
    res = ctx.rol.find_item(q)
    if not res:
        raise ApiError("no matching limited")
    keys = ("id", "name", "acronym", "rap", "value", "default", "demand", "trend", "projected", "hyped", "rare")
    if len(res) > 1:
        res = res[:ctx.limit(len(res))]

        def render_many():
            t = table(title=f"Matches for '{q}'")
            for c in ("ID", "Name", "RAP", "Value"):
                t.add_column(c)
            for i in res:
                t.add_row(str(i["id"]), i["name"], fmt_n(i["rap"]), fmt_n(i["value"] or "—"))
            ctx.console.print(t)
        ctx.emit({"query": q, "matches": [{k: i.get(k) for k in keys} for i in res]}, render_many)
        return
    i = res[0]
    tags = [n for n, on in (("projected", i["projected"]), ("hyped", i["hyped"]), ("rare", i["rare"])) if on]
    rows = [("Name", f"{i['name']}" + (f" [{i['acronym']}]" if i["acronym"] else "")),
            ("ID", i["id"]), ("RAP", fmt_n(i["rap"])), ("Value", fmt_n(i["value"] or "unvalued")),
            ("Default value", fmt_n(i["default"])), ("Demand", i["demand"]), ("Trend", i["trend"]),
            ("Flags", ", ".join(tags) or "none"),
            ("Rolimons", f"https://www.rolimons.com/item/{i['id']}")]
    ctx.emit({"query": q, "item": {k: i.get(k) for k in keys}},
             lambda: ctx.console.print(panel(kv_table(rows), title=f"[bold]{i['name']}[/]",
                                             border_style=theme.ACCENT)))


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
    ctx.console.print(panel(kv_table(rows), title=f"[bold]Rolimons — {u['name']}[/]", border_style=theme.ACCENT))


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
    """Last presence Roblox returns, plus the badges they were awarded (listed as returned, nothing concluded)."""
    u = user_link(ctx, need(args, "activity <username|id>"))
    rows = [("User", u["name"])]
    try:
        p = ctx.rbx.presence([u["id"]]).get(u["id"])
        if p:
            rows.append(("Status", status_text(p)))
            if p.get("lastOnline"):
                rows.append(("Last online", p["lastOnline"][:16].replace("T", " ") + " UTC"))
        else:
            rows.append(("Status", Text("no presence entry returned", style="grey50")))
    except ApiError as e:
        rows.append(("Status", Text(f"not returned by Roblox ({e})", style="grey50")))
    try:
        r = ctx.rol.player(u["id"])
        if r.get("last_location"):
            rows.append(("Rolimons last seen", r["last_location"]))
    except ApiError:
        pass
    ctx.console.print(panel(kv_table(rows), title="As returned", border_style=theme.ACCENT))

    badges = ctx.rbx.badges(u["id"], 25)
    if not badges:
        ctx.console.print("[grey50]No badges were returned for this player.[/]")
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
    t = table(title=f"Badges awarded to {u['name']} (latest {min(15, len(entries))} returned)")
    t.add_column("Awarded (UTC)"); t.add_column("Game"); t.add_column("Badge")
    for when, game, badge in entries[:15]:
        t.add_row(when[:16].replace("T", " ") or "date not returned", game, badge)
    ctx.console.print(t)
    ctx.console.print("[grey50]This is only the badge list Roblox returned; it says nothing about time spent or "
                      "games played without a badge.[/]")


# ------------------------------------------------------------------ meta
def cmd_cookie(ctx: Ctx, args):
    if args and args[0] == "clear":
        ctx.cfg.set_cookie("")
        ctx.cfg.save()
        ctx.console.print("[green]Cookie removed.[/]")
        return
    ctx.console.print(panel(
        "A cookie unlocks what is tied to your account: your friends list (autofill), friends-in-server, "
        "badge dates and launching as you. Presence itself doesn't need one.\n"
        "• Use an [bold]alt account[/] if you can — never paste this cookie anywhere else.\n"
        "• It's stored [bold]encrypted[/] (Windows DPAPI) in ~/.rbxhelper/config.json and only ever sent to *.roblox.com.\n"
        "• Alternatively set the ROBLOX_COOKIE environment variable instead of saving it.\n"
        "• Get it: browser dev tools → Application → Cookies → roblox.com → .ROBLOSECURITY",
        title="cookie", border_style=theme.ACCENT))
    val = ctx.ask_secret("paste .ROBLOSECURITY (hidden, Enter to cancel): ") if ctx.ask_secret else ""
    if val.strip():
        ctx.cfg.set_cookie(val.strip())
        ctx.cfg.save()
        if ctx.on_autofill_change:
            ctx.on_autofill_change()
        from . import hardening
        hardening.scrub_history(HISTORY_FILE, ctx.cfg.cookie)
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


CATEGORY_ORDER = ("People", "Watch", "Groups", "Trading", "Games", "App")


@dataclass
class Command:
    fn: Callable                 # legacy: fn(ctx, list[str]); with `args` set: fn(ctx, ParsedArgs)
    usage: str
    desc: str
    arg: str = "none"            # legacy completion kind: user | item | group | none
    interactive: bool = False    # runs its own live UI / prompts (no spinner)
    group: str = ""              # "trading" commands can be switched off in settings
    completer: Callable | None = None  # fn(ctx, done_args, idx) -> [(text, meta)] | "user" | None
    args: list[Arg] | None = None      # declarative spec; None = legacy hand-parsed command
    flags: list[Flag] = field(default_factory=list)
    aliases: tuple[str, ...] = ()
    category: str = "App"
    loading: str = ""            # spinner title while it runs
    examples: tuple[str, ...] = ()
    mode: str = "any"            # "evil" = only available in evil mode
    evil: "Command | None" = None  # upgraded variant used instead of this one while evil mode is on

    @property
    def spec(self) -> bool:
        return self.args is not None


COMMANDS: dict[str, Command] = {}
ALIASES: dict[str, str] = {}


def register(name: str, cmd: Command) -> Command:
    """Add a command (or replace it). Spec'd commands get their usage line generated."""
    for c in (cmd, cmd.evil):
        if c is not None and c.spec and not c.usage:
            c.usage = usage_line(name, c.args, c.flags)
    COMMANDS[name] = cmd
    for al in cmd.aliases:
        ALIASES[al] = name
    return cmd


def resolve(word: str) -> tuple[str, Command] | None:
    """Command name or alias -> (canonical name, Command)."""
    w = word.lower()
    name = w if w in COMMANDS else ALIASES.get(w)
    return (name, COMMANDS[name]) if name else None


def active(cmd: Command) -> Command:
    """The variant that runs right now: the evil upgrade while evil mode is on, else the command itself."""
    return cmd.evil if (cmd.evil is not None and theme.is_evil()) else cmd


def invoke(ctx: "Ctx", cmd: Command, argv: list[str]) -> None:
    """Run a command's active variant: spec'd ones get parsed args, legacy ones the raw token list."""
    c = active(cmd)
    if c.spec:
        c.fn(ctx, parse(c.args, c.flags, argv, c.usage))
    else:
        c.fn(ctx, argv)


_U = [Arg("user", "user", help="username or user id")]
_G = [Arg("game", "place", variadic=True, help="place id, or a name to search")]

for _name, _cmd in {
    "friends":   Command(cmd_friends, "", "Friend list with live presence", "user", args=_U,
                         flags=[Flag("online", bool, help="only friends who aren't offline")],
                         aliases=("f",), category="People", loading="Reading friend list…",
                         examples=("friends builderman", "friends builderman --online --limit 20")),
    "server":    Command(cmd_server, "server <name|id>", "Which of their friends are in THEIR server", "user",
                         category="People", loading="Checking who's in their server…"),
    "mutual":    Command(cmd_mutual, "mutual <a> <b>", "Mutual friends between two users", "user", category="People"),
    "approx":    Command(cmd_approx, "approx <name|id>", "Approx friends: mutual follows (works when friends are hidden)",
                         "user", category="People"),
    "groups":    Command(cmd_groups, "", "All groups a user is in + roles", "user", args=_U, category="Groups",
                         loading="Reading groups…", examples=("groups builderman", "groups builderman --json")),
    "group":     Command(cmd_group, "group <id|name>", "Group details, roles, games", "group", category="Groups",
                         loading="Reading group…"),
    "inventory": Command(cmd_inventory, "inventory <name|id>", "Limiteds with RAP/value totals", "user",
                         aliases=("inv",), category="Trading", loading="Counting limiteds…"),
    "badges":    Command(cmd_badges, "badges <name|id>", "Recent badges", "user", category="People"),
    "activity":  Command(cmd_activity, "activity <name|id>", "Last presence + badges awarded, as Roblox returns them",
                         "user", category="People", loading="Reading presence and badges…"),
    "rolimons":  Command(cmd_rolimons, "rolimons <name|id>", "Rolimons player stats", "user", aliases=("rol",),
                         category="Trading"),
    "item":      Command(cmd_item, "", "Rolimons item value/demand/trend", "item",
                         args=[Arg("item", "item", variadic=True, help="name, acronym or asset id")],
                         category="Trading", loading="Checking Rolimons…", examples=("item Dominus Empyreus",)),
    "deals":     Command(cmd_deals, "deals", "Rank limiteds by deal score", category="Trading",
                         loading="Scanning the market…"),
    "game":      Command(cmd_game, "", "Game stats", args=_G, category="Games", loading="Fetching game stats…",
                         examples=("game 920587237", "game adopt me --json")),
    "servers":   Command(cmd_servers, "", "Public servers: players/ping/fps", args=_G, category="Games",
                         loading="Listing servers…", examples=("servers 920587237 --limit 10",)),
    "cookie":    Command(cmd_cookie, "cookie [clear]", "Set session cookie (friends autofill, launch as you)",
                         interactive=True),
    "clear":     Command(cmd_clear, "clear", "Clear the screen", aliases=("cls",)),
}.items():
    register(_name, _cmd)


# Evil mode keeps only scouting categories plus these app commands; everything else is hidden there.
EVIL_CATEGORIES = frozenset({"People", "Watch", "Groups", "Games"})
EVIL_APP_COMMANDS = frozenset({"evil", "login", "forge", "brute", "alts", "trace", "day", "orbit",
                               "help", "export", "settings"})
REASON_EVIL_ONLY = "evil mode only"
REASON_NOT_IN_EVIL = "not part of evil mode"


def in_evil_set(name: str, cmd: Command) -> bool:
    """Whether a command belongs to the evil-mode command set."""
    return cmd.mode == "evil" or name in EVIL_APP_COMMANDS or cmd.category in EVIL_CATEGORIES


def hidden_now(name: str, cmd: Command) -> bool:
    """Out of the current mode's command set: kept out of help, completion and typo suggestions."""
    if theme.is_evil():
        return not in_evil_set(name, cmd)
    return cmd.mode == "evil"


def disabled_reason(cfg, name: str) -> str:
    """Why a command is unavailable ('' if it's fine): wrong mode, switched off individually, or trading is off."""
    c = COMMANDS.get(name)
    if c and c.mode == "evil" and not theme.is_evil():
        return REASON_EVIL_ONLY
    if c and theme.is_evil() and not in_evil_set(name, c):
        return REASON_NOT_IN_EVIL
    if name in cfg.disabled:
        return "disabled in settings"
    if c and c.group == "trading" and not cfg.trading:
        return "trading features are off"
    return ""
