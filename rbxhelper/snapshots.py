"""Manual lookups: `snapshot` reads what Roblox shows your account about a player ONCE, stores it,
and compares it with the previous snapshot. `snapshots` lists what was stored.

Nothing here polls. A field Roblox doesn't return (private, or the request failed) is stored as
None with the reason beside it; it is never filled with a default and never fetched another way.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import time
from datetime import datetime
from pathlib import Path

from rich.text import Text

from . import watchlist
from .api import ApiError, AuthRequired, NotVisible
from .commands import COMMANDS, Command, Ctx, date_of, kv_table, need, register, user_link
from .config import CONFIG_DIR
from .privacy import describe_presence, is_hidden_status, shown
from . import theme
from .theme import panel, table
from .watcher import KINDS, NOISE  # noqa: F401  (KINDS: the event names `history` filters on)

SNAP_DIR = CONFIG_DIR / "snapshots"
KEEP = 30            # snapshots kept per player
LIST_CAP = 5         # entries named per kind in one diff before "…and N more"
SCHEMA = 1


# ====================================================================== storage
def store_path(uid: int) -> Path:
    return SNAP_DIR / f"{int(uid)}.json"


def load_history(uid: int) -> list[dict]:
    try:
        d = json.loads(store_path(uid).read_text("utf-8"))
        rows = d.get("snapshots", [])
        return [s for s in rows if isinstance(s, dict) and "ts" in s]
    except (OSError, ValueError, AttributeError):
        return []


def save_snapshot(snap: dict) -> tuple[Path, int]:
    """Append and trim, via a temp file so a crash never leaves a half-written store."""
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    rows = (load_history(snap["id"]) + [snap])[-KEEP:]
    path = store_path(snap["id"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"id": snap["id"], "name": snap["name"], "snapshots": rows}), "utf-8")
    os.replace(tmp, path)
    return path, len(rows)


def stored_players() -> list[dict]:
    out = []
    try:
        for f in SNAP_DIR.glob("*.json"):
            try:
                d = json.loads(f.read_text("utf-8"))
                out.append({"id": int(d["id"]), "name": str(d["name"])})
            except (OSError, ValueError, KeyError, TypeError):
                continue
    except OSError:
        pass
    return out


# ====================================================================== collecting
def _probe(fn):
    """(value, reason). value is None when Roblox didn't return it; reason says why, from the response only."""
    try:
        return fn(), None
    except AuthRequired:
        return None, "refused by Roblox (HTTP 401)"
    except NotVisible as e:
        return None, f"refused by Roblox (HTTP {e.status})"
    except ApiError as e:
        if is_hidden_status(e.status):
            return None, f"refused by Roblox (HTTP {e.status})"
        return None, f"couldn't be read ({e})"


def collect(ctx: Ctx, uid: int) -> dict:
    """One lookup of everything visible. Raises ApiError only if the profile itself can't be read."""
    rbx, rol, h = ctx.rbx, ctx.rol, ctx.rbx.h
    base = "https://friends.roblox.com/v1/users"

    def count(kind):
        return h.request("GET", f"{base}/{uid}/{kind}/count", ttl=120).get("count")

    def badges():
        bs = rbx.badges(uid, 25)
        try:
            dates = rbx.badge_dates(uid, [b["id"] for b in bs])
        except ApiError:
            dates = {}
        return {str(b["id"]): [b["name"], dates.get(b["id"])] for b in bs}

    def avatar():
        d = rbx.avatar(uid)
        assets = {str(a["id"]): a["name"] for a in d.get("assets", [])
                  if not (a.get("assetType") or {}).get("name", "").endswith(NOISE)}
        return {"assets": assets, "type": d.get("playerAvatarType")}

    def presence():
        p = rbx.presence([uid]).get(uid)          # asks even with no cookie; a 401 is recorded as refused
        if not p:
            return None
        v = describe_presence(p)
        place_name = None
        if v.state == "in_game" and v.place_id:
            try:
                place_name = rbx.game(rbx.universe_of_place(v.place_id))["name"]
            except ApiError:
                pass                                # name stays None: "not resolved"
        return {"state": v.state, "location": v.location, "place_id": v.place_id, "place_name": place_name,
                "server_shown": v.server_id is not None, "last_online": v.last_online}

    def limiteds():
        items = rbx.collectibles(uid)
        return {"count": len(items), "rap": sum(c.get("recentAveragePrice") or 0 for c in items)}

    def rolimons():
        r = rol.player(uid)
        if not r.get("playerExists", True):
            return None
        return {k: r.get(k) for k in ("rap", "value", "rank") if r.get(k) is not None}

    jobs = {
        "info": lambda: rbx.user(uid),
        "friends": lambda: count("friends"),
        "followers": lambda: count("followers"),
        "following": lambda: count("followings"),
        "past_names": lambda: [x["name"] for x in h.request(
            "GET", f"https://users.roblox.com/v1/users/{uid}/username-history",
            params={"limit": 25, "sortOrder": "Desc"}, ttl=300).get("data", [])],
        "groups": lambda: {str(g["group"]["id"]): [g["group"]["name"], g["role"]["name"], g["role"].get("rank", 0)]
                           for g in rbx.user_groups(uid)},
        "badges": badges,
        "favorites": lambda: {str(g["id"]): g["name"] for g in rbx.favorite_games(uid)},
        "creations": lambda: {str(g["id"]): [g.get("name", "?"), g.get("updated"), g.get("placeVisits")]
                              for g in rbx.user_games(uid)},
        "avatar": avatar,
        "presence": presence,
    }
    if ctx.cfg.trading:
        jobs["limiteds"] = limiteds
        jobs["rolimons"] = rolimons

    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {k: ex.submit(_probe, fn) for k, fn in jobs.items()}
        got = {k: f.result() for k, f in futs.items()}

    info, why = got.pop("info")
    if not info:
        raise ApiError(f"couldn't read that profile ({why or 'no data returned'})")
    unavailable = {k: (why or "not returned by Roblox") for k, (val, why) in got.items() if val is None}
    val = {k: v for k, (v, _) in got.items()}
    name = info.get("name") or str(uid)
    return {
        "schema": SCHEMA, "ts": time.time(), "id": uid, "name": name,
        "display": info.get("displayName") or name, "created": info.get("created"),
        "bio": (info.get("description") or "").strip(),
        "banned": bool(info.get("isBanned")), "verified": bool(info.get("hasVerifiedBadge")),
        "counts": {k: val[k] for k in ("friends", "followers", "following")},
        "past_names": val["past_names"], "groups": val["groups"], "badges": val["badges"],
        "favorites": val["favorites"], "creations": val["creations"], "avatar": val["avatar"],
        "presence": val["presence"], "limiteds": val.get("limiteds"), "rolimons": val.get("rolimons"),
        "unavailable": unavailable,
    }


# ====================================================================== comparing (pure)
def _capped(kind: str, msgs: list[str]) -> list[tuple[str, str]]:
    out = [(kind, m) for m in msgs[:LIST_CAP]]
    if len(msgs) > LIST_CAP:
        out.append((kind, f"…and {len(msgs) - LIST_CAP} more"))
    return out


def _names(d: dict, ids, limit: int = 3) -> str:
    ids = sorted(ids)
    s = ", ".join(str(d[i] if not isinstance(d[i], list) else d[i][0]) for i in ids[:limit])
    return s + (f" +{len(ids) - limit} more" if len(ids) > limit else "")


def diff_snapshots(prev: dict, cur: dict) -> list[tuple[str, str]]:
    """What changed between two snapshots, as (event kind, text). A field is compared only when
    BOTH snapshots have it: a field that was hidden in either one is never reported as a change."""
    out: list[tuple[str, str]] = []
    if prev.get("name") != cur.get("name"):
        out.append(("name", f"username: {prev.get('name')} -> {cur.get('name')}"))
    if prev.get("display") != cur.get("display"):
        out.append(("name", f"display name: {prev.get('display')} -> {cur.get('display')}"))
    if prev.get("bio") != cur.get("bio"):
        b = cur.get("bio") or ""
        snippet = b.replace("\n", " ")[:70] + ("…" if len(b) > 70 else "")
        out.append(("bio", f'bio is now: "{snippet}"' if b else "bio was cleared"))
    if prev.get("banned") != cur.get("banned"):
        out.append(("status", "account is now banned/terminated" if cur.get("banned") else "account is no longer banned"))
    if cur.get("verified") and not prev.get("verified"):
        out.append(("status", "now has the verified badge"))
    elif prev.get("verified") and not cur.get("verified"):
        out.append(("status", "no longer has the verified badge"))

    parts = []
    for k, word in (("friends", "friends"), ("followers", "followers"), ("following", "following")):
        a, b = (prev.get("counts") or {}).get(k), (cur.get("counts") or {}).get(k)
        if a is not None and b is not None and a != b:
            parts.append(f"{b - a:+d} {word} ({b})")
    if parts:
        out.append(("social", " · ".join(parts)))

    pg, cg = prev.get("groups"), cur.get("groups")
    if pg is not None and cg is not None:
        msgs = [f"joined {cg[g][0]} as {cg[g][1]}" for g in sorted(cg.keys() - pg.keys())]
        msgs += [f"left {pg[g][0]}" for g in sorted(pg.keys() - cg.keys())]
        for g in sorted(cg.keys() & pg.keys()):
            if cg[g][2] != pg[g][2]:
                msgs.append(f"rank in {cg[g][0]}: {pg[g][1]} -> {cg[g][1]}")
        out += _capped("groups", msgs)

    pb, cb = prev.get("badges"), cur.get("badges")
    if pb is not None and cb is not None:
        new = [i for i in cb if i not in pb]
        out += _capped("badge", [f"badge listed: {cb[i][0]}" + (f" (awarded {date_of(cb[i][1])})" if cb[i][1] else "")
                                 for i in new])

    pf, cf_ = prev.get("favorites"), cur.get("favorites")
    if pf is not None and cf_ is not None:
        out += _capped("favorites", [f"favorites now include {cf_[i]}" for i in cf_ if i not in pf])

    pc, cc = prev.get("creations"), cur.get("creations")
    if pc is not None and cc is not None:
        msgs = [f"new public game listed: {cc[i][0]}" for i in cc if i not in pc]
        msgs += [f"game updated: {cc[i][0]}" for i in cc if i in pc and cc[i][1] and pc[i][1] and cc[i][1] != pc[i][1]]
        out += _capped("creations", msgs)

    pa, ca = prev.get("avatar"), cur.get("avatar")
    if pa is not None and ca is not None:
        add, rem = ca["assets"].keys() - pa["assets"].keys(), pa["assets"].keys() - ca["assets"].keys()
        msgs = []
        if add:
            msgs.append("now wearing " + _names(ca["assets"], add))
        if rem:
            msgs.append("no longer wearing " + _names(pa["assets"], rem))
        if pa.get("type") != ca.get("type") and ca.get("type"):
            msgs.append(f"avatar type: {pa.get('type')} -> {ca.get('type')}")
        out += _capped("avatar", msgs)

    pl, cl = prev.get("limiteds"), cur.get("limiteds")
    if pl is not None and cl is not None and (pl["count"], pl["rap"]) != (cl["count"], cl["rap"]):
        out.append(("limited", f"limiteds {pl['count']} -> {cl['count']} · RAP {pl['rap']:,} -> {cl['rap']:,}"))
    return out


def visibility_changes(prev: dict, cur: dict) -> list[str]:
    """Fields whose visibility differs between two snapshots (shown to you, never logged as activity)."""
    pu, cu = prev.get("unavailable") or {}, cur.get("unavailable") or {}
    out = [f"{k}: no longer visible ({cu[k]})" for k in sorted(cu.keys() - pu.keys())]
    out += [f"{k}: visible again" for k in sorted(pu.keys() - cu.keys())]
    return out


# ====================================================================== rendering
def snapshot_rows(snap: dict) -> list[tuple[str, object]]:
    un = snap.get("unavailable") or {}
    c = snap.get("counts") or {}
    name = f"{snap['display']} (@{snap['name']})" + (" ✓" if snap.get("verified") else "") \
        + ("  [BANNED]" if snap.get("banned") else "")
    rows: list[tuple[str, object]] = [
        ("User", name), ("ID", snap["id"]), ("Created", date_of(snap.get("created"))),
        ("Social", " · ".join(f"{shown(c.get(k))} {k}" for k in ("friends", "followers", "following")))]
    if snap.get("groups") is not None:
        rows.append(("Groups", len(snap["groups"])))
    if snap.get("past_names"):
        old = [n for n in snap["past_names"] if n != snap["name"]]
        if old:
            rows.append(("Past names", ", ".join(old[:6])))
    if snap.get("badges") is not None:
        rows.append(("Badges", f"{len(snap['badges'])} most recent listed"))
    if snap.get("favorites") is not None:
        rows.append(("Favorites", ", ".join(list(snap["favorites"].values())[:4]) or "none listed"))
    if snap.get("creations") is not None:
        cr = snap["creations"]
        rows.append(("Creations", f"{len(cr)} public game{'s' if len(cr) != 1 else ''}" +
                     (f" · {sum(v[2] or 0 for v in cr.values()):,} visits" if cr else "")))
    if snap.get("avatar") is not None:
        rows.append(("Avatar", f"{len(snap['avatar']['assets'])} items · {snap['avatar'].get('type') or 'type not returned'}"))
    p = snap.get("presence")
    if p is not None:
        s = p["state"].replace("_", " ")
        if p["state"] == "in_game":
            s += f" · lastLocation: {p['location'] or 'not returned'}"
            if p.get("place_id"):
                s += f" · place {p['place_id']}" + (f" = {p['place_name']} (resolved)" if p.get("place_name") else "")
            s += "" if p["server_shown"] else " · server id not returned"
        rows.append(("Presence", s + (f" · last online {p['last_online'][:16].replace('T', ' ')} UTC"
                                      if p.get("last_online") else "")))
    if snap.get("limiteds") is not None:
        rows.append(("Limiteds", f"{snap['limiteds']['count']:,} · RAP {snap['limiteds']['rap']:,}"))
    if snap.get("rolimons"):
        r = snap["rolimons"]
        rows.append(("Rolimons", " · ".join(f"{k} {shown(v)}" for k, v in r.items())))
    if snap.get("bio"):
        rows.append(("Bio", snap["bio"].replace("\n", " ")[:220]))
    if un:
        rows.append(("Not shown", Text("\n").join(Text(f"{k}: {why}", style="grey50") for k, why in sorted(un.items()))))
    return rows


# ====================================================================== commands
def _targets(ctx: Ctx, args: list[str]) -> list[dict]:
    if len(args) == 1 and args[0].lower() in ("all", "--all"):
        wl = watchlist.load()
        if not wl:
            raise ApiError("your watchlist is empty — add people with: watchlist add <user>")
        return [{"id": u["id"], "name": u["name"]} for u in wl]
    return [user_link(ctx, a) for a in args]


def take(ctx: Ctx, uid: int):
    """Collect, store and log one snapshot. Returns (snap, prev or None, changes, path, kept)."""
    prev_all = load_history(uid)
    snap = collect(ctx, uid)
    prev = prev_all[-1] if prev_all else None
    changes = diff_snapshots(prev, snap) if prev else []
    path, kept = save_snapshot(snap)
    for kind, text in changes:                      # same log `history` reads
        watchlist.log_event({"ts": snap["ts"], "uid": uid, "user": snap["name"], "kind": kind,
                             "text": text, "src": "snapshot"})
    if prev and prev.get("name") != snap["name"]:
        watchlist.rename(uid, snap["name"])
    return snap, prev, changes, path, kept


def print_changes(ctx: Ctx, snap: dict, prev: dict | None, changes: list) -> None:
    if not prev:
        ctx.console.print(f"[grey50]First snapshot of {snap['name']} — nothing to compare with yet.[/]")
        return
    when = datetime.fromtimestamp(prev["ts"]).strftime("%Y-%m-%d %H:%M")
    if changes:
        t = table(title=f"Changed since {when}")
        t.add_column("Kind", style="grey62", no_wrap=True); t.add_column("Details")
        for kind, text in changes:
            t.add_row(kind, text)
        ctx.console.print(t)
    else:
        ctx.console.print(f"[grey50]Nothing visible has changed since {when}.[/]")
    for line in visibility_changes(prev, snap):
        ctx.console.print(f"[yellow]![/] {line}")


def _one(ctx: Ctx, uid: int) -> None:
    snap, prev, changes, path, kept = take(ctx, uid)
    ctx.stop_loader()
    ctx.console.print(panel(kv_table(snapshot_rows(snap)), title=f"[bold]Snapshot — {snap['name']}[/]"))
    print_changes(ctx, snap, prev, changes)
    ctx.console.print(f"[grey50]saved → {path} ({kept} kept) · read-only lookup of what Roblox shows your account[/]")


def cmd_snapshot(ctx: Ctx, args):
    """One lookup per player; stored and compared with the last one. Nothing runs in the background."""
    need(args, "snapshot <user|id> [more users]   or   snapshot all   (everyone on your watchlist)")
    targets = _targets(ctx, args)
    for i, u in enumerate(targets):
        if i:
            time.sleep(1.0)                          # spread requests when doing several players
        ctx.step(f"Reading {u['name']}…")
        try:
            _one(ctx, u["id"])
        except ApiError as e:
            if len(targets) == 1:
                raise
            ctx.stop_loader()
            ctx.console.print(f"[red]✗[/] {u['name']}: {e}")


def _find_stored(ctx: Ctx, who: str) -> dict:
    key = who.lower().lstrip("@")
    for p in stored_players():
        if str(p["id"]) == key or p["name"].lower() == key:
            return p
    u = user_link(ctx, who)
    return {"id": u["id"], "name": u["name"]}


def cmd_snapshots(ctx: Ctx, args):
    """Saved snapshots of one player, with what changed between each pair."""
    if not args:
        known = stored_players()
        ctx.stop_loader()
        if not known:
            ctx.console.print("[grey50]No snapshots yet.[/] Take one: [bold]snapshot <user>[/]")
            return
        t = table(title=f"Players with saved snapshots ({len(known)})")
        t.add_column("Player"); t.add_column("ID", style="grey62"); t.add_column("Snapshots", justify="right")
        for p in sorted(known, key=lambda p: p["name"].lower()):
            t.add_row(p["name"], str(p["id"]), str(len(load_history(p["id"]))))
        ctx.console.print(t)
        return
    p = _find_stored(ctx, need(args, "snapshots <user|id>"))
    hist = load_history(p["id"])
    ctx.stop_loader()
    if not hist:
        ctx.console.print(f"[grey50]No snapshots of[/] [bold]{p['name']}[/][grey50]. Take one:[/] "
                          f"[bold]snapshot {p['name']}[/]")
        return
    t = table(title=f"{p['name']} — {len(hist)} snapshot{'s' if len(hist) != 1 else ''}")
    t.add_column("#", justify="right", style="grey62"); t.add_column("Taken", no_wrap=True)
    t.add_column("Friends", justify="right"); t.add_column("Followers", justify="right")
    t.add_column("Following", justify="right"); t.add_column("Groups", justify="right")
    t.add_column("Changes vs previous")
    for i, s in enumerate(hist):
        c = s.get("counts") or {}
        ch = diff_snapshots(hist[i - 1], s) if i else []
        t.add_row(str(i + 1), datetime.fromtimestamp(s["ts"]).strftime("%Y-%m-%d %H:%M"),
                  shown(c.get("friends")), shown(c.get("followers")), shown(c.get("following")),
                  shown(len(s["groups"]) if s.get("groups") is not None else None),
                  "first" if not i else (str(len(ch)) if ch else "—"))
    ctx.console.print(t)
    ctx.console.print(f"[grey50]n/a = Roblox didn't return it that time. Details of each change: "
                      f"history {p['name']}[/]")


for _name, _cmd in {
    "snapshot":  Command(cmd_snapshot, "snapshot <user|id|all>",
                         "One manual lookup: store what's visible, show what changed", "user",
                         aliases=("snap",), category="Watch", loading="Reading public information…"),
    "snapshots": Command(cmd_snapshots, "snapshots [user|id]",
                         "Saved snapshots and how they differ", "user", category="Watch",
                         loading="Reading saved snapshots…"),
}.items():
    register(_name, _cmd)
