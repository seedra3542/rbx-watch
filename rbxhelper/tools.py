"""Richer `user` profile + scouting tools. Importing this module registers them in COMMANDS."""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import time

from rich import box
from rich.console import Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import pixel
from .api import ApiError
from .cmdkit import GLOBAL_FLAGS, Arg, ParsedArgs, suggest
from .commands import (ALIASES, CATEGORY_ORDER, COMMANDS, Command, Ctx, active, date_of, disabled_reason, fmt_n,
                       hidden_now,
                       kv_table, need, presence_or_warn, register, resolve, status_text, user_link)
from .privacy import shown
from . import theme
from .theme import panel, table


# ------------------------------------------------------------------ follows
def cmd_follows(ctx: Ctx, args):
    """Who a user follows (and their followers) — public even when the friend list is hidden."""
    u = user_link(ctx, need(args, "follows <username|id> [followers]"))
    kind = "followers" if len(args) > 1 and args[1].lower().startswith("follower") else "followings"
    ctx.step(f"Reading who {u['name']} {'is followed by' if kind == 'followers' else 'follows'}…")
    data = ctx.rbx.follow_list(u["id"], kind, 100)
    pres = {}
    if data:
        try:
            pres = ctx.rbx.presence([x["id"] for x in data])
        except ApiError:
            pass
    order = {2: 0, 3: 1, 1: 2, 0: 3}
    data.sort(key=lambda x: (order.get(pres.get(x["id"], {}).get("userPresenceType", 0), 3), x["name"].lower()))
    t = table(title=f"{u['name']} — {kind} (latest {len(data)})")
    t.add_column("Username"); t.add_column("Display"); t.add_column("ID")
    if pres:
        t.add_column("Status")
    for x in data:
        row = [x["name"], x["displayName"], str(x["id"])]
        if pres:
            row.append(status_text(pres.get(x["id"])))
        t.add_row(*row)
    ctx.stop_loader()
    ctx.console.print(t)
    ctx.console.print("[grey50]Following ≠ friends. Roblox shows these lists publicly.[/]")


# ------------------------------------------------------------------ debug
PRESENCE_FIELDS = ("userPresenceType", "lastLocation", "placeId", "rootPlaceId", "universeId", "gameId", "lastOnline")


def _debug_presence(ctx: Ctx, who: str):
    """The raw presence entry exactly as Roblox sends it: anonymous first, then with your cookie if one is set.
    Each field is shown as absent / null / empty / its value, since those mean different things."""
    import json as _json
    u = user_link(ctx, who)
    url = "https://presence.roblox.com/v1/presence/users"
    runs = [("anonymous", False)] + ([("with your cookie", True)] if ctx.cfg.cookie else [])
    t = table(title=f"Raw presence for {u['name']} ({u['id']})")
    t.add_column("Field")
    for label, _ in runs:
        t.add_column(label)
    results = []
    for label, auth in runs:
        code, body = ctx.rbx.h.raw_post(url, {"userIds": [u["id"]]}, auth=auth)
        entry, note = None, ""
        try:
            entries = _json.loads(body).get("userPresences") or []
            entry = next((e for e in entries if e.get("userId") == u["id"]), None)
            note = "" if entry else "no entry for this user"
        except (ValueError, AttributeError):
            note = " ".join(body.split())[:60]
        results.append((code, entry, note))

    def cell(entry, k):
        if entry is None:
            return Text("—", style="grey42")
        if k not in entry:
            return Text("absent", style="yellow")
        v = entry[k]
        return Text("null" if v is None else "empty string" if v == "" else str(v), style="grey62" if v in (None, "") else "white")
    t.add_row("HTTP status", *[Text(str(c), style="green" if c == 200 else "red") for c, _, _ in results])
    for k in PRESENCE_FIELDS:
        t.add_row(k, *[cell(e, k) for _, e, _ in results])
    extra = sorted({k for _, e, _ in results if e for k in e} - set(PRESENCE_FIELDS) - {"userId"})
    if extra:
        t.add_row("other keys", *[Text(", ".join(sorted(set(e) - set(PRESENCE_FIELDS) - {"userId"})) if e else "—")
                                  for _, e, _ in results])
    ctx.stop_loader()
    ctx.console.print(t)
    for (label, _), (_, _, note) in zip(runs, results):
        if note:
            ctx.console.print(f"[grey50]{label}: {note}[/]")
    ctx.console.print("[grey50]absent = key not sent · null / empty string = sent with no value. "
                      "Paste this table to confirm how joins-restricted players appear.[/]")


def cmd_debug(ctx: Ctx, args):
    """Raw HTTP status for each friend-related endpoint; `debug presence <user>` shows the raw presence entry."""
    if len(args) > 1 and args[0].lower() == "presence":
        return _debug_presence(ctx, " ".join(args[1:]))
    u = user_link(ctx, need(args, "debug <username|id>   or   debug presence <username|id>"))
    uid = u["id"]
    me = None
    try:
        me = ctx.rbx.me()
    except ApiError as e:
        ctx.console.print(f"[yellow]![/] couldn't identify your account: {e}")
    base = "https://friends.roblox.com/v1"
    tests = [("friends", f"{base}/users/{uid}/friends", None),
             ("friends sorted", f"{base}/users/{uid}/friends", {"userSort": "StatusAlphabetical"}),
             ("friends/find", f"{base}/users/{uid}/friends/find", {"limit": 10}),
             ("friends/count", f"{base}/users/{uid}/friends/count", None),
             ("followings", f"{base}/users/{uid}/followings", {"limit": 10}),
             ("is friend?", f"{base}/users/{me['id'] if me else 0}/friends/statuses", {"userIds": uid})]
    t = table(title=f"Raw responses for {u['name']} ({uid})")
    t.add_column("Endpoint"); t.add_column("Status", justify="right"); t.add_column("Body (trimmed)")
    for name, url, params in tests:
        code, body = ctx.rbx.h.raw(url, params)
        style = "green" if code == 200 else "red"
        t.add_row(name, Text(str(code), style=style), " ".join(body.split())[:90])
    ctx.stop_loader()
    who = f"{me['name']} ({me['id']})" if me else "unknown"
    ctx.console.print(Text(f"signed in as: {who}", style="grey62"))
    ctx.console.print(t)


# ------------------------------------------------------------------ helpers
def par(**jobs):
    """Run independent lookups concurrently; a failed one just yields None."""
    out = {}
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {k: ex.submit(fn) for k, fn in jobs.items()}
        for k, f in futs.items():
            try:
                out[k] = f.result()
            except Exception:
                out[k] = None
    return out


def age_of(iso: str | None) -> tuple[str, int]:
    if not iso:
        return "?", 0
    created = dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    days = (dt.datetime.now(dt.timezone.utc) - created).days
    if days >= 365:
        return f"{days // 365}y {days % 365 // 30}m old", days
    return f"{days} days old", days


def ago(iso: str | None) -> str:
    if not iso:
        return "?"
    t = dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    s = int((dt.datetime.now(dt.timezone.utc) - t).total_seconds())
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{s // n}{unit} ago"
    return "just now"


def worn_summary(ctx: Ctx, assets: list[dict]) -> tuple[list[dict], int, int]:
    """Cross-reference worn items with Rolimons → (limiteds, total_rap, total_value)."""
    items = ctx.rol.items()
    lim = [items[a["id"]] for a in assets if a["id"] in items]
    return lim, sum(i["rap"] for i in lim), sum((i["value"] or i["rap"]) for i in lim)


def reveal(ctx: Ctx, avatar_rows: list[Text], right, title: str) -> None:
    """Animate the avatar being drawn top-to-bottom beside the details panel."""
    ctx.stop_loader()
    w = max((r.cell_len for r in avatar_rows), default=0)
    blank = Text(" " * w)

    def frame(k: int):
        g = Table.grid(padding=(0, 3))
        g.add_column(); g.add_column()
        left = Text("\n").join(avatar_rows[:k] + [blank] * (len(avatar_rows) - k))
        g.add_row(left, right)
        return panel(g, title=f"[bold]{title}[/]", border_style=theme.ACCENT, box=box.ROUNDED, padding=(1, 2))

    if getattr(ctx.console, "record", False):       # exporting: no animation, just the final frame
        ctx.console.print(frame(len(avatar_rows)))
        return
    from rich.padding import Padding
    pad = (0, 0, 0, getattr(ctx.console, "indent", 0))
    with Live(Padding(frame(0), pad), console=ctx.console, refresh_per_second=30, transient=False) as live:
        for k in range(1, len(avatar_rows) + 1):
            live.update(Padding(frame(k), pad), refresh=True)
            time.sleep(0.035)


def avatar_rows_for(ctx: Ctx, uid: int, kind: str, size: str, max_w: int, max_h: int) -> list[Text]:
    try:
        data = ctx.rbx.thumbnail(uid, kind, size)
        return pixel.image_rows(data, max_w, max_h, crop=(kind == "avatar")) if data else []
    except ImportError:
        ctx.console.print("[yellow]![/] Install Pillow for avatar images: [bold]pip install pillow[/]")
    except Exception:
        pass
    return []


# ------------------------------------------------------------------ user
def cmd_user(ctx: Ctx, args):
    u = user_link(ctx, need(args, "user <username|id>"))
    uid = u["id"]
    ctx.step(f"Pulling {u['name']}'s profile…")
    r = par(
        info=lambda: ctx.rbx.user(uid),
        friends=lambda: ctx.rbx.count(uid, "friends"),
        followers=lambda: ctx.rbx.count(uid, "followers"),
        following=lambda: ctx.rbx.count(uid, "followings"),
        groups=lambda: ctx.rbx.user_groups(uid),
        history=lambda: ctx.rbx.username_history(uid),
        badges=lambda: ctx.rbx.roblox_badges(uid),
        made=lambda: ctx.rbx.user_games(uid),
        worn=lambda: ctx.rbx.avatar(uid),
        rolimons=lambda: ctx.rol.player(uid),
        pres=lambda: ctx.rbx.presence([uid]).get(uid),
        face=lambda: avatar_rows_for(ctx, uid, "avatar-headshot", "150x150", 30, 30),
    )
    info = r["info"]
    if not info:
        raise ApiError("couldn't load that profile")
    age, _ = age_of(info.get("created"))
    name = f"{info['displayName']} (@{info['name']})"
    if info.get("hasVerifiedBadge"):
        name += " ✓"
    if info.get("isBanned"):
        name += "  [BANNED]"

    rows = [("User", name), ("ID", info["id"]), ("Created", f"{date_of(info.get('created'))} · {age}"),
            ("Social", f"{shown(r['friends'])} friends · {shown(r['followers'])} followers · "
                       f"{shown(r['following'])} following")]
    if r["groups"] is not None:
        top = max(r["groups"], key=lambda g: (g.get("role") or {}).get("rank", 0), default=None)
        rows.append(("Groups", f"{len(r['groups'])}" + (
            f" · highest rank: {top['role']['name']} in {top['group']['name']}" if top else "")))
    hidden_bits = [label for key, label in (("friends", "friends count"), ("followers", "followers count"),
                                            ("following", "following count"), ("groups", "groups"),
                                            ("made", "public games"), ("worn", "avatar"))
                   if r[key] is None]
    if hidden_bits:
        rows.append(("Not returned", Text(", ".join(hidden_bits) + " (private, or the request failed)",
                                          style="grey50")))
    if r["made"]:
        rows.append(("Made games", f"{len(r['made'])}+  (top: {r['made'][0]['name'][:30]})"))
    if r["pres"]:
        rows.append(("Status", status_text(r["pres"])))
        if r["pres"].get("lastOnline"):
            rows.append(("Last online", ago(r["pres"]["lastOnline"])))
    old = [n for n in (r["history"] or []) if n != info["name"]]
    if old:
        rows.append(("Past names", ", ".join(old[:6])))
    if r["badges"]:
        rows.append(("Roblox badges", ", ".join(b["name"] for b in r["badges"][:5])))
    if r["worn"] and r["worn"].get("assets"):
        lim, rap, val = worn_summary(ctx, r["worn"]["assets"])
        wearing = f"{len(r['worn']['assets'])} items"
        if lim and ctx.cfg.trading:
            wearing += f" · {len(lim)} limited (RAP {fmt_n(rap)})"
        rows.append(("Wearing", wearing))
    rl = r["rolimons"] or {}
    if rl.get("rap") is not None and ctx.cfg.trading:
        rows.append(("Rolimons", f"RAP {fmt_n(rl['rap'])} · Value {fmt_n(rl.get('value'))} · "
                                 f"Rank #{fmt_n(rl.get('rank'))}"))
    if info.get("description"):
        rows.append(("Bio", info["description"].strip().replace("\n", " ")[:220]))
    rows.append(("Profile", f"https://www.roblox.com/users/{uid}/profile"))

    face = r["face"] or []
    if face:
        reveal(ctx, face, kv_table(rows), info["name"])
    else:
        ctx.console.print(panel(kv_table(rows), title=f"[bold]{info['name']}[/]", border_style=theme.ACCENT,
                                box=box.ROUNDED, padding=(1, 2)))


# ------------------------------------------------------------------ avatar
def cmd_avatar(ctx: Ctx, args):
    u = user_link(ctx, need(args, "avatar <username|id>"))
    ctx.step("Rendering avatar…")
    r = par(body=lambda: avatar_rows_for(ctx, u["id"], "avatar", "420x420", 40, 40),
            worn=lambda: ctx.rbx.avatar(u["id"]))
    worn = r["worn"] or {}
    assets = worn.get("assets", [])
    items = ctx.rol.items()
    t = table()
    trading = ctx.cfg.trading
    t.add_column("Item"); t.add_column("Type", style="grey62")
    if trading:
        t.add_column("RAP", justify="right"); t.add_column("Value", justify="right")
    tot_rap = tot_val = 0
    NOISE = ("Animation", "Arm", "Leg", "Torso", "Head")   # body parts / animations: just count them
    hidden = [a for a in assets if (a.get("assetType") or {}).get("name", "").endswith(NOISE)]
    shown = [a for a in assets if a not in hidden]
    for a in sorted(shown, key=lambda a: -(items.get(a["id"], {}).get("rap", 0))):
        ri = items.get(a["id"])
        if ri:
            tot_rap += ri["rap"]; tot_val += ri["value"] or ri["rap"]
        row = [a["name"][:34], (a.get("assetType") or {}).get("name", "")]
        if trading:
            row += [fmt_n(ri["rap"]) if ri else "—", fmt_n(ri["value"] or "—") if ri else "—"]
        t.add_row(*row)
    worth = f"limited RAP {fmt_n(tot_rap)} · value {fmt_n(tot_val)} · " if trading else ""
    foot = Text(f"\nWearing {len(assets)} items ({len(hidden)} body parts/animations hidden) · "
                f"{worth}{worn.get('playerAvatarType', '?')}", style="grey62")
    right = Group(t, foot)
    if r["body"]:
        reveal(ctx, r["body"], right, f"{u['name']}'s avatar")
    else:
        ctx.console.print(panel(right, title=f"{u['name']}'s avatar", border_style=theme.ACCENT))


# ------------------------------------------------------------------ games
def cmd_games(ctx: Ctx, args):
    u = user_link(ctx, need(args, "games <username|id>"))
    ctx.step("Looking up their games…")
    r = par(made=lambda: ctx.rbx.user_games(u["id"]), favs=lambda: ctx.rbx.favorite_games(u["id"]))
    for key, title in (("made", f"Games created by {u['name']}"), ("favs", f"{u['name']}'s favorites")):
        data = r[key]
        if data is None:
            ctx.console.print(f"[yellow]![/] {title}: hidden or unavailable.")
            continue
        t = table(title=title)
        t.add_column("Game"); t.add_column("Place id"); t.add_column("Visits", justify="right")
        t.add_column("Updated")
        for g in data[:12]:
            t.add_row(g["name"][:40], str((g.get("rootPlace") or {}).get("id", "—")),
                      fmt_n(g.get("placeVisits", "—")), date_of(g.get("updated")))
        ctx.console.print(t if data else Text(f"{title}: none", style="grey50"))


# ------------------------------------------------------------------ compare
def cmd_compare(ctx: Ctx, args):
    if len(args) != 2:
        raise ApiError("usage: compare <user1> <user2>")
    a, b = user_link(ctx, args[0]), user_link(ctx, args[1])
    ctx.step(f"Comparing {a['name']} vs {b['name']}…")

    def pull(u):
        uid = u["id"]
        return par(info=lambda: ctx.rbx.user(uid), friends=lambda: ctx.rbx.count(uid, "friends"),
                   followers=lambda: ctx.rbx.count(uid, "followers"),
                   groups=lambda: len(ctx.rbx.user_groups(uid)), rol=lambda: ctx.rol.player(uid),
                   made=lambda: len(ctx.rbx.user_games(uid)))
    with cf.ThreadPoolExecutor(max_workers=2) as ex:
        ra, rb = ex.map(pull, (a, b))

    def metrics(r):
        info, rol = r["info"] or {}, r["rol"] or {}
        m = {"Account age (days)": age_of(info["created"])[1] if info.get("created") else None,
             "Friends": r["friends"], "Followers": r["followers"], "Groups": r["groups"],
             "Games made": r["made"]}
        if ctx.cfg.trading:
            m.update({"RAP": rol.get("rap"), "Value": rol.get("value"),
                      "Rolimons rank (lower=better)": rol.get("rank")})
        return m           # None = Roblox didn't return it; shown as n/a and never compared
    ma, mb = metrics(ra), metrics(rb)
    t = table(title="Head to head")
    t.add_column("", style="grey62")
    t.add_column(a["name"], justify="right"); t.add_column(b["name"], justify="right")
    for k in ma:
        va, vb = ma[k], mb[k]
        better_low = "rank" in k
        both = va is not None and vb is not None and va != vb
        wa = both and (va < vb if better_low else va > vb) and (va or not better_low)
        wb = both and (vb < va if better_low else vb > va) and (vb or not better_low)
        t.add_row(k, Text(shown(va), style=f"bold {theme.ACCENT}" if wa else ""),
                  Text(shown(vb), style=f"bold {theme.ACCENT}" if wb else ""))
    ctx.stop_loader()
    ctx.console.print(t)


# ------------------------------------------------------------------ scout
def collect_scout(ctx: Ctx, uid: int) -> dict:
    """Every public lookup the scout report uses, in parallel. A failed or refused one is None."""
    return par(info=lambda: ctx.rbx.user(uid), friends=lambda: ctx.rbx.count(uid, "friends"),
               followers=lambda: ctx.rbx.count(uid, "followers"), following=lambda: ctx.rbx.count(uid, "followings"),
               groups=lambda: ctx.rbx.user_groups(uid), rol=lambda: ctx.rol.player(uid),
               inv=lambda: ctx.rbx.collectibles(uid) if ctx.cfg.trading else None,
               badges=lambda: ctx.rbx.roblox_badges(uid), history=lambda: ctx.rbx.username_history(uid),
               games=lambda: ctx.rbx.user_games(uid), favs=lambda: ctx.rbx.favorite_games(uid),
               pres=lambda: ctx.rbx.presence([uid]).get(uid))


def scout_data(ctx: Ctx, u: dict, r: dict) -> dict:
    """JSON-friendly summary of a scout collection (what --json prints)."""
    info, rol = r["info"] or {}, r["rol"] or {}
    age, days = age_of(info.get("created"))
    out = {
        "id": u["id"], "name": info.get("name") or u["name"], "displayName": info.get("displayName"),
        "created": info.get("created"), "ageDays": days if info.get("created") else None,
        "verified": info.get("hasVerifiedBadge"), "banned": info.get("isBanned"),
        "bio": info.get("description"), "pastNames": r["history"],
        "counts": {"friends": r["friends"], "followers": r["followers"], "following": r["following"]},
        "groups": None if r["groups"] is None else [
            {"id": g["group"]["id"], "name": g["group"]["name"], "role": g["role"]["name"],
             "rank": g["role"]["rank"], "members": g["group"].get("memberCount")} for g in r["groups"]],
        "games": None if r["games"] is None else [
            {"name": g.get("name"), "visits": g.get("placeVisits")} for g in r["games"]],
        "favorites": None if r["favs"] is None else [g.get("name") for g in r["favs"]],
        "officialBadges": None if r["badges"] is None else [b.get("name") for b in r["badges"]],
        "presence": r["pres"],
        "notReturned": [k for k in ("info", "friends", "followers", "following", "groups", "games", "favs", "rol")
                        if r[k] is None],
    }
    if ctx.cfg.trading:
        out["rolimons"] = {k: rol.get(k) for k in ("rap", "value", "rank", "premium", "privacy_enabled")} if rol else None
        out["limiteds"] = None if r["inv"] is None else len(r["inv"])
    return out


def render_scout(ctx: Ctx, u: dict, r: dict, level: str = "normal") -> None:
    """level: brief (profile, reach, facts) · normal (the classic report) · full (adds detail tables)."""
    uid = u["id"]
    info, rol = r["info"] or {}, r["rol"] or {}
    age, days = age_of(info.get("created"))
    groups = r["groups"] or []
    games = r["games"] or []
    history = r["history"] or []
    bio = (info.get("description") or "").strip()
    owned = [g for g in groups if (g.get("role") or {}).get("rank") == 255]
    visits = sum(g.get("placeVisits") or 0 for g in games)
    facts: list[str] = []                    # only what Roblox returned: no scoring, no guesses
    if info.get("isBanned") or rol.get("terminated"):
        facts.append("Account is banned/terminated (as returned)")
    if info.get("hasVerifiedBadge"):
        facts.append("Has the verified badge")
    if rol.get("premium"):
        facts.append("Roblox Premium (per Rolimons)")
    if owned:
        facts.append(f"Owns {len(owned)} group{'s' if len(owned) != 1 else ''}")
    if r["badges"]:
        facts.append("Official Roblox badge(s): " + ", ".join(b["name"] for b in r["badges"][:3]))
    if ctx.cfg.trading and r["inv"]:
        facts.append(f"{len(r['inv'])} limiteds visible")
    if ctx.cfg.trading and rol.get("privacy_enabled"):
        facts.append("Rolimons privacy mode is on")
    not_returned = [label for key, label in (("friends", "friend count"), ("followers", "follower count"),
                                             ("following", "following count"), ("groups", "groups"),
                                             ("games", "public games"), ("favs", "favorites"),
                                             ("rol", "Rolimons data")) if r[key] is None]
    if ctx.cfg.trading and r["inv"] is None:
        not_returned.append("inventory")

    # ---- report sections
    name = Text(f"{info.get('displayName')} (@{info.get('name')})")
    if info.get("hasVerifiedBadge"):
        name.append(" ✓", style=theme.VERIFIED)
    profile = [("Player", name), ("ID", str(uid)),
               ("Created", f"{date_of(info.get('created'))} · {age}"),
               ("Premium", Text("yes", style="green") if rol.get("premium") else
                Text("no" if rol else "unknown", style="grey50"))]
    if history:
        if level == "full":
            profile.append(("Past names", ", ".join(history)))
        else:
            profile.append(("Past names", ", ".join(history[:4]) + (f" +{len(history) - 4} more" if len(history) > 4 else "")))
    if bio:
        cap = 600 if level == "full" else 160
        profile.append(("Bio", Text(bio.replace("\n", " ")[:cap] + ("…" if len(bio) > cap else ""), style="grey70")))

    reach = [("Social", f"{shown(r['friends'])} friends · {shown(r['followers'])} followers · "
                        f"{shown(r['following'])} following")]
    if groups:
        big = max(groups, key=lambda g: (g.get("group") or {}).get("memberCount") or 0)
        high = sorted((g for g in groups if (g.get("role") or {}).get("rank", 0) >= 200),
                      key=lambda g: -g["role"]["rank"])
        gline = f"{len(groups)} total"
        if owned:
            gline += f" · owns {', '.join(g['group']['name'] for g in owned[:2])}"
        elif high:
            gline += f" · {high[0]['role']['name']} in {high[0]['group']['name']}"
        reach.append(("Groups", gline))
        reach.append(("Biggest group", f"{big['group']['name']} ({fmt_n(big['group'].get('memberCount') or 0)} members)"))
    else:
        reach.append(("Groups", "n/a" if r["groups"] is None else "none"))
    if games:
        top = max(games, key=lambda g: g.get("placeVisits") or 0)
        reach.append(("Creations", f"{len(games)} public game{'s' if len(games) != 1 else ''} · "
                                   f"{fmt_n(visits)} visits · top: {top.get('name')}"))

    activity = []
    if r["pres"]:
        activity.append(("Status", status_text(r["pres"])))
    if rol.get("last_online"):
        activity.append(("Last online", time.strftime("%Y-%m-%d %H:%M", time.localtime(rol["last_online"]))
                         + (f" · {rol['last_location']}" if rol.get("last_location") else "")))
    if r["favs"] and level != "full":
        activity.append(("Favorites", ", ".join(g["name"] for g in r["favs"][:4])))

    trading = []
    if ctx.cfg.trading and rol.get("rap") is not None:
        trading.append(("Rolimons", f"RAP {fmt_n(rol['rap'])} · Value {fmt_n(rol.get('value'))} · "
                                    f"Rank #{fmt_n(rol.get('rank'))}"))
        if rol.get("rolibadges"):
            trading.append(("Roli badges", ", ".join(k.replace("_", " ") for k in list(rol["rolibadges"])[:5])))
    if r["inv"] and ctx.cfg.trading and level == "normal":
        items = ctx.rol.items()
        top = sorted(r["inv"], key=lambda c: -((items.get(c["assetId"]) or {}).get("value") or
                                               c.get("recentAveragePrice") or 0))[:3]
        trading.append(("Top items", ", ".join(c["name"] for c in top)))

    def section(title: str, rows):
        return [Text(title, style=f"bold {theme.ACCENT}"), kv_table(rows), Text()]

    parts = section("Profile", profile) + section("Reach", reach)
    if activity and level != "brief":
        parts += section("Activity", activity)
    if trading and level != "brief":
        parts += section("Trading", trading)
    parts += [Text("Returned facts", style=f"bold {theme.ACCENT}"),
              Text("\n").join(Text(f" • {x}") for x in facts) if facts else Text("nothing notable was returned", style="grey50")]
    if not_returned:
        parts += [Text(), Text("Not returned", style=f"bold {theme.ACCENT}"),
                  Text(", ".join(not_returned) + " (private, or the request failed)", style="grey50")]
    parts += [Text(),
              Text("No score or verdict: this lists only fields Roblox returned for your account.", style="grey50")]
    ctx.stop_loader()
    tag = "" if level == "normal" else f" · {level}"
    ctx.console.print(panel(Group(*parts), title=f"[bold]Scout report — {u['name']}{tag}[/]", border_style=theme.ACCENT,
                            box=box.ROUNDED, padding=(1, 2)))
    if level == "full":
        _scout_full_tables(ctx, r)


def _scout_full_tables(ctx: Ctx, r: dict) -> None:
    lim = ctx.limit(15)
    groups = sorted(r["groups"] or [], key=lambda g: -(g.get("role") or {}).get("rank", 0))
    if groups:
        t = table(title=f"Groups ({len(groups)})", min_width=44)
        t.add_column("Group"); t.add_column("Role"); t.add_column("Rank", justify="right")
        t.add_column("Members", justify="right")
        for g in groups[:lim]:
            t.add_row(g["group"]["name"][:40], g["role"]["name"], str(g["role"]["rank"]),
                      fmt_n(g["group"].get("memberCount") or 0))
        ctx.console.print(t)
    games = sorted(r["games"] or [], key=lambda g: -(g.get("placeVisits") or 0))
    if games:
        t = table(title=f"Creations ({len(games)})", min_width=44)
        t.add_column("Game"); t.add_column("Visits", justify="right")
        for g in games[:lim]:
            t.add_row(str(g.get("name"))[:44], fmt_n(g.get("placeVisits") or 0))
        ctx.console.print(t)
    if r["favs"]:
        t = table(title=f"Favorite games ({len(r['favs'])} returned)", min_width=44)
        t.add_column("Game")
        for g in r["favs"][:lim]:
            t.add_row(str(g.get("name")))
        ctx.console.print(t)
    if ctx.cfg.trading and r["inv"]:
        items = ctx.rol.items()

        def val(c):
            return (items.get(c["assetId"]) or {}).get("value") or c.get("recentAveragePrice") or 0
        inv = sorted(r["inv"], key=lambda c: -val(c))
        t = table(title=f"Top limiteds ({len(inv)} visible)", min_width=44)
        t.add_column("Item"); t.add_column("RAP", justify="right"); t.add_column("Value", justify="right")
        for c in inv[:min(lim, 10)]:
            t.add_row(c["name"][:40], fmt_n(c.get("recentAveragePrice") or 0), fmt_n(val(c)))
        ctx.console.print(t)


def cmd_scout(ctx: Ctx, args):
    """Profile report: what Roblox returned for your account, and what it did not. No scoring."""
    u = user_link(ctx, need(args, "scout <username|id>"))
    ctx.step(f"Scouting {u['name']}…")
    render_scout(ctx, u, collect_scout(ctx, u["id"]), "normal")



# ------------------------------------------------------------------ asset
def cmd_asset(ctx: Ctx, args):
    q = need(args, "asset <id|name>")
    if not q.isdigit():
        ctx.step("Searching the catalog…")
        res = ctx.rbx.search_catalog(q, 10)
        if not res:
            raise ApiError("nothing found in the catalog")
        t = table(title=f"Catalog results for '{q}'")
        t.add_column("ID"); t.add_column("Name"); t.add_column("Creator"); t.add_column("Price", justify="right")
        for it in res:
            t.add_row(str(it.get("id")), str(it.get("name"))[:40], str(it.get("creatorName", "")),
                      fmt_n(it.get("price", "—")))
        ctx.stop_loader()
        ctx.console.print(t)
        return
    a = ctx.rbx.asset_details(int(q))
    lim = "limited unique" if a.get("IsLimitedUnique") else "limited" if a.get("IsLimited") else "no"
    rows = [("Name", a.get("Name")), ("ID", a.get("AssetId")),
            ("Creator", f"{(a.get('Creator') or {}).get('Name')} ({(a.get('Creator') or {}).get('CreatorType')})"),
            ("Price", f"{fmt_n(a['PriceInRobux'])} R$" if a.get("PriceInRobux") is not None else "off sale"),
            ("Limited", lim), ("Sales", fmt_n(a.get("Sales", 0))), ("Created", date_of(a.get("Created"))),
            ("Updated", date_of(a.get("Updated"))), ("For sale", "yes" if a.get("IsForSale") else "no")]
    if a.get("Remaining") is not None:
        rows.append(("Remaining", fmt_n(a["Remaining"])))
    rows.append(("Link", f"https://www.roblox.com/catalog/{a.get('AssetId')}"))
    ctx.stop_loader()
    ctx.console.print(panel(kv_table(rows), title=f"[bold]{a.get('Name')}[/]", border_style=theme.ACCENT,
                            box=box.ROUNDED, padding=(1, 2)))


# ------------------------------------------------------------------ staff
def cmd_staff(ctx: Ctx, args):
    q = need(args, "staff <group id|name>")
    if q.isdigit():
        gid = int(q)
    else:
        res = ctx.rbx.search_groups(q, 10)
        if not res:
            raise ApiError("no groups found")
        gid = res[0]["id"]
    g = ctx.rbx.group(gid)
    ctx.step(f"Reading {g['name']}'s leadership…")
    roles = [r for r in ctx.rbx.group_roles(gid) if r["rank"] > 1 and r.get("memberCount", 0) > 0]
    roles.sort(key=lambda r: -r["rank"])
    roles = [r for r in roles if r.get("memberCount", 0) <= 400][:6]
    if g.get("owner"):
        owner = Text.assemble(("Owner  ", "bold"), (g["owner"]["username"], theme.ACCENT),
                              (f"  ({g['owner']['userId']})", "grey50"))
    else:
        owner = Text("Owner  none (group is unowned)", style="yellow")
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        users = list(ex.map(lambda r: _safe(lambda: ctx.rbx.role_users(gid, r["id"], 10)), roles))
    t = table(title=f"Leadership of {g['name']}")
    t.add_column("Rank", justify="right"); t.add_column("Role"); t.add_column("People")
    for r, us in zip(roles, users):
        names = ", ".join(x["username"] for x in (us or [])[:8]) or "—"
        more = f" (+{r['memberCount'] - 8})" if r["memberCount"] > 8 else ""
        t.add_row(str(r["rank"]), r["name"], names + more)
    ctx.stop_loader()
    ctx.console.print(owner)
    ctx.console.print(t)


def _safe(fn):
    try:
        return fn()
    except Exception:
        return None


# ------------------------------------------------------------------ watch
def cmd_watch(ctx: Ctx, args):
    """Live presence monitor. Ctrl+C to stop."""
    if not args:
        raise ApiError("usage: watch <username|id> [seconds]")
    u = user_link(ctx, args[0])
    interval = max(5, int(args[1])) if len(args) > 1 and args[1].isdigit() else 10
    log: list[Text] = []
    state = {"p": None, "since": time.time(), "key": None, "err": "", "next": 0.0, "checks": 0}

    def view():
        now = time.time()
        pulse = "●" if int(now * 2) % 2 == 0 else "○"
        p = state["p"]
        head = Text.assemble((f"{pulse} ", f"bold {theme.ACCENT}"), (u["name"], "bold"), ("  ", ""),
                             status_text(p) if p else Text("checking…", style="grey50"))
        sub = Text(f"in this state for {int(now - state['since'])}s · check #{state['checks']} · "
                   f"next in {max(0, int(state['next'] - now))}s · Ctrl+C to stop", style="grey50")
        if state["err"]:
            sub.append(f"\n{state['err']}", style="red")
        return panel(Group(head, sub, Text(), *log[-8:]) if log else Group(head, sub),
                     title="[bold]watch[/]", border_style=theme.ACCENT, box=box.ROUNDED)

    ctx.stop_loader()
    with Live(view(), console=ctx.console, refresh_per_second=8, transient=False) as live:
        try:
            while True:
                try:
                    p = ctx.rbx.presence([u["id"]]).get(u["id"])
                    state["err"] = ""
                    state["checks"] += 1
                    key = (p or {}).get("userPresenceType"), (p or {}).get("gameId") or (p or {}).get("placeId")
                    if key != state["key"]:
                        if state["key"] is not None:
                            ctx.console.bell()
                        stamp = time.strftime("%H:%M:%S")
                        log.append(Text.assemble((f" {stamp}  ", "grey50"), status_text(p)))
                        state["key"], state["since"] = key, time.time()
                    state["p"] = p
                except ApiError as e:
                    state["err"] = f"error: {e} (will retry)"
                state["next"] = time.time() + interval
                while time.time() < state["next"]:
                    live.update(view())
                    time.sleep(0.15)
        except KeyboardInterrupt:
            pass
    ctx.console.print("[grey50]stopped watching[/]")


# ------------------------------------------------------------------ help
def _help_one(ctx: Ctx, word: str) -> None:
    hit = resolve(word)
    if not hit:
        close = suggest(word, list(COMMANDS) + list(ALIASES))
        raise ApiError(f"no command '{word}'" + (f" — did you mean: {', '.join(close)}?" if close else ""))
    name, base = hit
    c = active(base)
    rows = [("Usage", Text(c.usage, style=f"bold {theme.ACCENT}")), ("What", c.desc)]
    if base.aliases:
        rows.append(("Aliases", ", ".join(base.aliases)))
    if c is not base:
        rows.append(("Variant", Text("evil-mode upgrade (normal mode runs the classic version)", style="grey62")))
    elif base.evil is not None:
        rows.append(("Variant", Text("an upgraded version runs in evil mode — see `evil on`", style="grey62")))
    off = disabled_reason(ctx.cfg, name)
    if off:
        rows.append(("Status", Text(f"unavailable: {off}", style="yellow")))
    ctx.console.print(panel(kv_table(rows), title=f"[bold]help · {name}[/]", padding=(0, 2)))
    if c.spec and c.args:
        t = table(title="Arguments")
        t.add_column("Name", style="bold"); t.add_column("Kind", style="grey62"); t.add_column("Required")
        t.add_column("About")
        for a in c.args:
            t.add_row(a.name + ("..." if a.variadic else ""), "|".join(a.choices) if a.choices else a.kind,
                      "yes" if a.required else "no", a.help)
        ctx.console.print(t)
    if c.spec:
        t = table(title="Flags")
        t.add_column("Flag", style="bold"); t.add_column("About")
        for f in c.flags:
            label = f"--{f.name}" + (f" / -{f.short}" if f.short else "")
            if f.type is not bool:
                label += f" {f.metavar or ('|'.join(f.choices) if f.choices else f.name.upper())}"
            t.add_row(label, f.help)
        for f in GLOBAL_FLAGS:
            t.add_row(Text(f"--{f.name}" + ("" if f.type is bool else f" {f.metavar}"), style="grey62"),
                      Text(f"{f.help} (any spec'd command)", style="grey62"))
        ctx.console.print(t)
    else:
        ctx.console.print("[grey50]Classic command: positional arguments only; --json / --limit don't apply to it.[/]")
    if c.examples:
        ctx.console.print(Text("Examples", style=f"bold {theme.ACCENT}"))
        for ex in c.examples:
            ctx.console.print(Text(f"  {ex}", style="white"))


def cmd_help(ctx: Ctx, a: ParsedArgs):
    ctx.stop_loader()
    if a.get("command"):
        return _help_one(ctx, a["command"])
    by_cat: dict[str, list[str]] = {}
    for n, c in COMMANDS.items():
        if hidden_now(n, c):
            continue                                    # not part of the current mode's command set
        by_cat.setdefault(c.category, []).append(n)
    cats = [x for x in CATEGORY_ORDER if x in by_cat] + sorted(set(by_cat) - set(CATEGORY_ORDER))
    for cat in cats:
        t = table(title=cat, show_header=False, padding=(0, 1))
        t.add_column(no_wrap=True); t.add_column()
        for n in by_cat[cat]:
            c = active(COMMANDS[n])
            off = disabled_reason(ctx.cfg, n)
            if off:
                t.add_row(Text(c.usage, style="grey42 strike"), Text(f"({off})", style="grey42"))
            else:
                desc = Text(c.desc, style="grey62")
                if c is not COMMANDS[n]:
                    desc.append("  †", style=theme.ACCENT)
                t.add_row(Text(c.usage, style=f"bold {theme.ACCENT}"), desc)
        ctx.console.print(t)
    ctx.console.print("[grey50]help <command> for flags + examples · Tab completes · ↑/↓ history · "
                      "`/` prefix optional · `exit` or Ctrl+D quits[/]")


def complete_help(ctx: Ctx, done: list[str], idx: int):
    if idx == 0:
        return [(n, c.desc[:40]) for n, c in COMMANDS.items() if not hidden_now(n, c)]
    return None


# ------------------------------------------------------------------ register
for _name, _cmd in {
    "user":    Command(cmd_user, "user <name|id>", "Full profile with avatar, badges, worn items, Rolimons", "user",
                       aliases=("u",), category="People", loading="Pulling profile…"),
    "avatar":  Command(cmd_avatar, "avatar <name|id>", "Full-body avatar + worn items with RAP/value", "user",
                       category="People", loading="Rendering avatar…"),
    "games":   Command(cmd_games, "games <name|id>", "Games they made + their favorites", "user", category="People"),
    "compare": Command(cmd_compare, "compare <a> <b>", "Two players head to head", "user", category="People",
                       loading="Comparing players…"),
    "scout":   Command(cmd_scout, "scout <name|id>", "Profile facts: what is public, what isn't (no scoring)", "user",
                       category="People", loading="Scouting…"),
    "asset":   Command(cmd_asset, "asset <id|name>", "Any catalog item: price, sales, creator", category="Trading"),
    "staff":   Command(cmd_staff, "staff <group id|name>", "Owner + who holds the top ranks", category="Groups",
                       loading="Reading leadership…"),
    "watch":   Command(cmd_watch, "watch <name|id> [secs]", "Live status monitor, beeps on change", "user", True,
                       category="Watch"),
    "follows": Command(cmd_follows, "follows <name|id> [followers]", "Who they follow / who follows them (public)",
                       "user", category="People", loading="Reading follow list…"),
    "debug":   Command(cmd_debug, "debug <name|id>", "Raw Roblox responses for friend endpoints (diagnostics)", "user"),
    "help":    Command(cmd_help, "", "Show all commands, or one in detail",
                       args=[Arg("command", required=False, help="command to explain")],
                       aliases=("?", "h"), completer=complete_help, examples=("help", "help scout")),
}.items():
    register(_name, _cmd)
