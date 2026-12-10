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
from .commands import (COMMANDS, Command, Ctx, date_of, disabled_reason, fmt_n, kv_table, need,
                       presence_or_warn, status_text, user_link)
from .theme import ACCENT, panel, table


# ------------------------------------------------------------------ follows
def cmd_follows(ctx: Ctx, args):
    """Who a user follows (and their followers) — public even when the friend list is hidden."""
    u = user_link(ctx, need(args, "follows <username|id> [followers]"))
    kind = "followers" if len(args) > 1 and args[1].lower().startswith("follower") else "followings"
    ctx.step(f"Reading who {u['name']} {'is followed by' if kind == 'followers' else 'follows'}…")
    data = ctx.rbx.follow_list(u["id"], kind, 100)
    pres = {}
    if ctx.cfg.cookie and data:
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
def cmd_debug(ctx: Ctx, args):
    """Show the raw HTTP status Roblox gives for each friend-related endpoint (never prints your cookie)."""
    u = user_link(ctx, need(args, "debug <username|id>"))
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
        return panel(g, title=f"[bold]{title}[/]", border_style=ACCENT, box=box.ROUNDED, padding=(1, 2))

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
        pres=lambda: ctx.rbx.presence([uid]).get(uid) if ctx.cfg.cookie else None,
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
            ("Social", f"{fmt_n(r['friends'] or 0)} friends · {fmt_n(r['followers'] or 0)} followers · "
                       f"{fmt_n(r['following'] or 0)} following")]
    if r["groups"] is not None:
        rows.append(("Groups", f"{len(r['groups'])}"))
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
        ctx.console.print(panel(kv_table(rows), title=f"[bold]{info['name']}[/]", border_style=ACCENT,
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
        ctx.console.print(panel(right, title=f"{u['name']}'s avatar", border_style=ACCENT))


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
        m = {"Account age (days)": age_of(info.get("created"))[1], "Friends": r["friends"] or 0,
             "Followers": r["followers"] or 0, "Groups": r["groups"] or 0, "Games made": r["made"] or 0}
        if ctx.cfg.trading:
            m.update({"RAP": rol.get("rap") or 0, "Value": rol.get("value") or 0,
                      "Rolimons rank (lower=better)": rol.get("rank") or 0})
        return m
    ma, mb = metrics(ra), metrics(rb)
    t = table(title="Head to head")
    t.add_column("", style="grey62")
    t.add_column(a["name"], justify="right"); t.add_column(b["name"], justify="right")
    for k in ma:
        va, vb = ma[k], mb[k]
        better_low = "rank" in k
        wa = (va < vb if better_low else va > vb) and va != vb and (va or not better_low)
        wb = (vb < va if better_low else vb > va) and va != vb and (vb or not better_low)
        t.add_row(k, Text(fmt_n(va), style=f"bold {ACCENT}" if wa else ""),
                  Text(fmt_n(vb), style=f"bold {ACCENT}" if wb else ""))
    ctx.stop_loader()
    ctx.console.print(t)


# ------------------------------------------------------------------ scout
def cmd_scout(ctx: Ctx, args):
    """Scouting report built from public signals (heuristics, not proof)."""
    u = user_link(ctx, need(args, "scout <username|id>"))
    uid = u["id"]
    ctx.step(f"Scouting {u['name']}…")
    r = par(info=lambda: ctx.rbx.user(uid), friends=lambda: ctx.rbx.count(uid, "friends"),
            followers=lambda: ctx.rbx.count(uid, "followers"), following=lambda: ctx.rbx.count(uid, "followings"),
            groups=lambda: ctx.rbx.user_groups(uid), rol=lambda: ctx.rol.player(uid),
            inv=lambda: ctx.rbx.collectibles(uid) if ctx.cfg.trading else None,
            badges=lambda: ctx.rbx.roblox_badges(uid), history=lambda: ctx.rbx.username_history(uid),
            games=lambda: ctx.rbx.user_games(uid), favs=lambda: ctx.rbx.favorite_games(uid),
            pres=lambda: ctx.rbx.presence([uid]).get(uid) if ctx.cfg.cookie else None)
    info, rol = r["info"] or {}, r["rol"] or {}
    age, days = age_of(info.get("created"))
    groups = r["groups"] or []
    games = r["games"] or []
    history = r["history"] or []
    flags: list[tuple[str, str]] = []   # (level, text)  level: good | warn | bad

    # ---- account
    if info.get("isBanned") or rol.get("terminated"):
        flags.append(("bad", "Account is banned/terminated"))
    if days < 30:
        flags.append(("bad", f"Brand-new account ({days} days)"))
    elif days < 180:
        flags.append(("warn", f"Young account ({age})"))
    elif days > 365 * 3:
        flags.append(("good", f"Established account ({age})"))
    if info.get("hasVerifiedBadge"):
        flags.append(("good", "Verified badge"))
    if rol.get("premium"):
        flags.append(("good", "Has Roblox Premium"))
    disp = (info.get("displayName") or "").lower()
    if not info.get("hasVerifiedBadge") and any(w in disp for w in ("roblox", "admin", "moderator", "official", "staff")):
        flags.append(("warn", f"Display name looks official ('{info.get('displayName')}') but isn't verified"))
    if len(history) >= 4:
        flags.append(("warn", f"{len(history)} previous usernames"))
    bio = (info.get("description") or "").strip()
    scammy = [w for w in ("free robux", "giveaway", "cheap robux", "robux for", "discord.gg", ".gg/", "paypal",
                          "cashapp", "cash app", "venmo", "dm for", "trade first") if w in bio.lower()]
    if scammy:
        flags.append(("warn", f"Bio mentions: {', '.join(scammy[:3])}"))

    # ---- social reach
    if r["friends"] == 0:
        flags.append(("warn", "No friends"))
    elif (r["friends"] or 0) >= 30:
        flags.append(("good", f"{r['friends']} friends"))
    owned = [g for g in groups if (g.get("role") or {}).get("rank") == 255]
    if owned:
        flags.append(("good", f"Owns {len(owned)} group{'s' if len(owned) != 1 else ''}"))
    visits = sum(g.get("placeVisits") or 0 for g in games)
    if visits >= 1000:
        flags.append(("good", f"Made games with {fmt_n(visits)} visits"))
    if r["badges"]:
        flags.append(("good", "Official Roblox badge(s): " + ", ".join(b["name"] for b in r["badges"][:3])))

    # ---- trading
    if ctx.cfg.trading:
        if r["inv"] is None:
            flags.append(("warn", "Inventory is private — can't verify what they own"))
        elif r["inv"]:
            flags.append(("good", f"{len(r['inv'])} limiteds visible"))
        if rol.get("privacy_enabled"):
            flags.append(("warn", "Rolimons privacy mode on"))

    score = sum({"good": 1, "warn": -1, "bad": -3}[lv] for lv, _ in flags)
    verdict, vstyle = (("Looks solid", "green") if score >= 2 else
                       ("Mixed signals — verify before trading", "yellow") if score >= -1 else
                       ("Caution advised", "red"))

    # ---- report sections
    name = Text(f"{info.get('displayName')} (@{info.get('name')})")
    if info.get("hasVerifiedBadge"):
        name.append(" ✓", style="bright_blue")
    profile = [("Player", name), ("ID", str(uid)),
               ("Created", f"{date_of(info.get('created'))} · {age}"),
               ("Premium", Text("yes", style="green") if rol.get("premium") else
                Text("no" if rol else "unknown", style="grey50"))]
    if history:
        profile.append(("Past names", ", ".join(history[:4]) + (f" +{len(history) - 4} more" if len(history) > 4 else "")))
    if bio:
        profile.append(("Bio", Text(bio.replace("\n", " ")[:160] + ("…" if len(bio) > 160 else ""), style="grey70")))

    reach = [("Social", f"{fmt_n(r['friends'] or 0)} friends · {fmt_n(r['followers'] or 0)} followers · "
                        f"{fmt_n(r['following'] or 0)} following")]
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
        reach.append(("Groups", "none"))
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
    if r["favs"]:
        activity.append(("Favorites", ", ".join(g["name"] for g in r["favs"][:4])))

    trading = []
    if ctx.cfg.trading and rol.get("rap") is not None:
        trading.append(("Rolimons", f"RAP {fmt_n(rol['rap'])} · Value {fmt_n(rol.get('value'))} · "
                                    f"Rank #{fmt_n(rol.get('rank'))}"))
        if rol.get("rolibadges"):
            trading.append(("Roli badges", ", ".join(k.replace("_", " ") for k in list(rol["rolibadges"])[:5])))
    if r["inv"] and ctx.cfg.trading:
        items = ctx.rol.items()
        top = sorted(r["inv"], key=lambda c: -((items.get(c["assetId"]) or {}).get("value") or
                                               c.get("recentAveragePrice") or 0))[:3]
        trading.append(("Top items", ", ".join(c["name"] for c in top)))

    def section(title: str, rows):
        return [Text(title, style=f"bold {ACCENT}"), kv_table(rows), Text()]

    parts = section("Profile", profile) + section("Reach", reach)
    if activity:
        parts += section("Activity", activity)
    if trading:
        parts += section("Trading", trading)
    icons = {"good": ("✓", "green"), "warn": ("!", "yellow"), "bad": ("✗", "red")}
    order = {"bad": 0, "warn": 1, "good": 2}
    flag_text = Text("\n").join(Text.assemble((f" {icons[lv][0]} ", icons[lv][1]), (txt, "white"))
                                for lv, txt in sorted(flags, key=lambda f: order[f[0]])) if flags \
        else Text("No notable signals")
    parts += [Text("Signals", style=f"bold {ACCENT}"), flag_text, Text(),
              Text.assemble(("Verdict: ", "bold"), (verdict, f"bold {vstyle}"), (f"   (score {score:+d})", "grey62")),
              Text("✓ +1   ! -1   ✗ -3   ·   2 or more: solid   -1 to 1: mixed   below -1: caution", style="grey50"),
              Text("Heuristics from public data — not proof of anything.", style="grey50")]
    ctx.stop_loader()
    ctx.console.print(panel(Group(*parts), title=f"[bold]Scout report — {u['name']}[/]", border_style=ACCENT,
                            box=box.ROUNDED, padding=(1, 2)))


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
    ctx.console.print(panel(kv_table(rows), title=f"[bold]{a.get('Name')}[/]", border_style=ACCENT,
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
        owner = Text.assemble(("Owner  ", "bold"), (g["owner"]["username"], ACCENT),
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
    if not ctx.cfg.cookie:
        raise ApiError("watch needs a cookie for presence — run: cookie")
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
        head = Text.assemble((f"{pulse} ", f"bold {ACCENT}"), (u["name"], "bold"), ("  ", ""),
                             status_text(p) if p else Text("checking…", style="grey50"))
        sub = Text(f"in this state for {int(now - state['since'])}s · check #{state['checks']} · "
                   f"next in {max(0, int(state['next'] - now))}s · Ctrl+C to stop", style="grey50")
        if state["err"]:
            sub.append(f"\n{state['err']}", style="red")
        return panel(Group(head, sub, Text(), *log[-8:]) if log else Group(head, sub),
                     title="[bold]watch[/]", border_style=ACCENT, box=box.ROUNDED)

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
CATEGORIES = {
    "People":  ["user", "avatar", "friends", "server", "mutual", "activity", "games", "badges",
                "search", "scout", "compare", "connections", "follows", "watchlist", "watch"],
    "Groups":  ["groups", "group", "staff"],
    "Trading": ["rolimons", "item", "deals", "inventory", "asset"],
    "Games":   ["game", "servers", "bestserver", "join"],
    "App":     ["settings", "export", "cookie", "debug", "clear", "help"],
}


def cmd_help(ctx: Ctx, args):
    ctx.stop_loader()
    for cat, names in CATEGORIES.items():
        t = table(title=cat, show_header=False, padding=(0, 1))
        t.add_column(no_wrap=True); t.add_column()
        for n in names:
            c = COMMANDS.get(n)
            if not c:
                continue
            off = disabled_reason(ctx.cfg, n)
            if off:
                t.add_row(Text(c.usage, style="grey42 strike"), Text(f"({off})", style="grey42"))
            else:
                t.add_row(Text(c.usage, style=f"bold {ACCENT}"), Text(c.desc, style="grey62"))
        ctx.console.print(t)
    ctx.console.print("[grey50]Tab completes · ↑/↓ history · `/` prefix optional · `exit` or Ctrl+D quits[/]")


# ------------------------------------------------------------------ register
COMMANDS.update({
    "user":    Command(cmd_user, "user <name|id>", "Full profile with avatar, badges, worn items, Rolimons", "user"),
    "avatar":  Command(cmd_avatar, "avatar <name|id>", "Full-body avatar + worn items with RAP/value", "user"),
    "games":   Command(cmd_games, "games <name|id>", "Games they made + their favorites", "user"),
    "compare": Command(cmd_compare, "compare <a> <b>", "Two players head to head", "user"),
    "scout":   Command(cmd_scout, "scout <name|id>", "Trade-safety scouting report with flags", "user"),
    "asset":   Command(cmd_asset, "asset <id|name>", "Any catalog item: price, sales, creator", "none"),
    "staff":   Command(cmd_staff, "staff <group id|name>", "Owner + who holds the top ranks", "none"),
    "watch":   Command(cmd_watch, "watch <name|id> [secs]", "Live status monitor, beeps on change", "user", True),
    "follows": Command(cmd_follows, "follows <name|id> [followers]", "Who they follow / who follows them (public)", "user"),
    "debug":   Command(cmd_debug, "debug <name|id>", "Raw Roblox responses for friend endpoints (diagnostics)", "user"),
    "help":    Command(cmd_help, "help", "Show all commands", "none"),
})
