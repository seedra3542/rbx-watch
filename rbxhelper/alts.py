"""Alt fleet manager: generate/bank/create alt identities and drive each one's session.

Identity credentials live in ~/.rbxhelper/alts.json with passwords and session cookies
ENCRYPTED (same DPAPI path as the main config) — a vault leak still shouldn't leak logins.
Actions run the shared, paced session with the alt's cookie swapped in, so fleet traffic
honors the same evil-mode throttling as everything else.

Endpoint honesty (flags things I could not confirm from a live capture):
- signup     https://apis.roblox.com/signup/v1/signup — usually demands a funCaptcha token;
             there is no solver here, pass one via --captcha-token from your own solver.
- presence   https://presence.roblox.com/v1/presence/register-app-presence — community-known
             app-presence door; exact body is minimally guessed, verify on a live account.
- bio        https://accountinformation.roblox.com/v1/description
Pure parts (identity generation, username rules, vault CRUD) are module-level and tested.
"""
from __future__ import annotations

import json
import random
import re
import secrets
import time
from pathlib import Path

from . import secure
from .api import ApiError, Http, Roblox
from .bruter import try_login
from .cmdkit import Arg, Flag, ParsedArgs, UsageError
from .commands import Command, Ctx, kv_table, presence_style, register
from .config import CONFIG_DIR
from .theme import BAD, DIM, OK, panel, table

ALT_FILE = CONFIG_DIR / "alts.json"

SIGNUP_URL = "https://apis.roblox.com/signup/v1/signup"
LOGOUT_URL = "https://auth.roblox.com/v2/logout"
DESC_URL = "https://accountinformation.roblox.com/v1/description"
FR_URL = "https://friends.roblox.com/v1/users/{uid}/request-friendship"
DM_START = "https://chat.roblox.com/v2/start-one-to-one-conversation"
DM_LEGACY_START = "https://chat.roblox.com/v2/start-conversation"
DM_SEND = "https://chat.roblox.com/v2/send-message"
CHAT_SETTINGS = "https://chat.roblox.com/v2/chat-settings"
DM_WATCH_SHORT = "https://chat.roblox.com/v2/set-user-conversation-status"
PARTY_INVITE = "https://party.roblox.com/v1/users/{uid}/invite-to-party"
GROUP_JOIN = "https://groups.roblox.com/v1/groups/{gid}/membership"
GAME_LAUNCH = "https://gamejoin.roblox.com/v1/join-game-instance"
PRESENCE_FIREHOSE = "https://presence.roblox.com/v1/presence/users"
PRESENCE_ON = "https://presence.roblox.com/v1/presence/register-app-presence"

ADJ = ("silent rapid frost ember neon ghost cosmic tidal dusk lucid amber iron velvet "
       "storm lunar solar crisp feral noble swift misty bold").split()
NOUN = ("wolf hawk otter raven lynx falcon drifter ranger voyager anchor compass beacon "
        "summit delta cipher comet willow canyon quarry prisme harbor zenith nomad").split()


# ================================================================ identity generation (pure)
def valid_username(u: str) -> bool:
    """Roblox display-name rules: 3-20 chars, letters/digits/single underscore, no leading
    or trailing underscore, at least two letters/digits."""
    if not 3 <= len(u) <= 20:
        return False
    if not re.fullmatch(r"[A-Za-z0-9_]+", u):
        return False
    if u.startswith("_") or u.endswith("_") or "__" in u:
        return False
    return sum(ch.isalnum() for ch in u) >= 3


def gen_username(rng: random.Random, taken: set[str] | None = None) -> str:
    taken = taken or set()
    for _ in range(200):
        u = f"{rng.choice(ADJ).capitalize()}{rng.choice(NOUN).capitalize()}{rng.randint(10, 9999)}"
        if valid_username(u) and u not in taken:
            return u
    raise ApiError("couldn't mint a unique username in 200 tries — widen the pools")


def gen_password(rng: random.Random) -> str:
    """Memorable + strong: WordWord-Syllable + 2 digits (>8 chars, mixed case + digits)."""
    syll = "".join(rng.choice("aeiou") if i % 2 else rng.choice("bcdfghklmnprstvz")
                   for i in range(3))
    return f"{rng.choice(ADJ).capitalize()}{rng.choice(NOUN).capitalize()}-{syll.capitalize()}{rng.randint(10, 99)}"


def new_identity(rng: random.Random | None = None, taken: set[str] | None = None) -> dict:
    rng = rng or random.Random(secrets.randbits(64))
    return {"username": gen_username(rng, taken), "password": gen_password(rng)}


# ================================================================ vault
def _enc(v: str) -> str:
    return secure.protect(v) if (v and secure.AVAILABLE) else v


def _dec(v: str) -> str:
    return secure.unprotect(v) if (v and secure.AVAILABLE and v) else v


def vault_load() -> dict:
    try:
        return json.loads(ALT_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def vault_save(v: dict) -> None:
    ALT_FILE.parent.mkdir(exist_ok=True)
    tmp = ALT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(v, indent=1), "utf-8")
    tmp.replace(ALT_FILE)


def vault_add(name: str, user: str, password: str, cookie: str, uid: int | None = None) -> dict:
    v = vault_load()
    if not secure.AVAILABLE:
        pass                                        # plaintext fallback, warned by the caller
    v[name] = {"user": user, "pass_enc": _enc(password), "cookie_enc": _enc(cookie),
               "id": uid, "added": int(time.time()), "state": "banked" if cookie else "cred-only"}
    vault_save(v)
    return v[name]


def vault_entry(name: str) -> dict:
    e = vault_load().get(name)
    if not e:
        raise ApiError(f"no alt named '{name}' in the fleet (alts list shows what exists)")
    return e


def entry_password(e: dict) -> str:
    return _dec(e.get("pass_enc", ""))


def entry_cookie(e: dict) -> str:
    return _dec(e.get("cookie_enc", ""))


# ================================================================ session swapping
class _AltCfg:
    """Config stand-in so an alt's cookie rides the SAME paced Http ( evil throttle included)."""

    def __init__(self, cookie: str):
        self.cookie = cookie
        self.evil = True


def alt_session(ctx: Ctx | None, cookie: str) -> Roblox:
    rbx = Roblox(Http(_AltCfg(cookie)))
    if ctx is not None and ctx.rbx is not None:
        rbx.h.fresh = ctx.rbx.h.fresh
    return rbx


# ================================================================ actions
def do_logout(ctx: Ctx, cookie: str) -> bool:
    """Invalidate the alt's session server-side — reliably flips its presence to Offline."""
    h = alt_session(ctx, cookie).h
    try:
        h.request("POST", LOGOUT_URL, auth=True)
        return True
    except ApiError:
        return False


def do_bio(ctx: Ctx, cookie: str, text: str) -> dict:
    h = alt_session(ctx, cookie).h
    return h.request("POST", DESC_URL, json={"description": text}, auth=True)


def do_friend_req(ctx: Ctx, cookie: str, uid: int) -> dict:
    h = alt_session(ctx, cookie).h
    return h.request("POST", FR_URL.format(uid=uid), auth=True)


def do_party_invite(ctx: Ctx, cookie: str, uid: int, place_id: int) -> dict:
    h = alt_session(ctx, cookie).h
    return h.request("POST", PARTY_INVITE.format(uid=uid),
                     json={"placeId": place_id}, auth=True)


def do_group_join(ctx: Ctx, cookie: str, gid: int) -> dict:
    h = alt_session(ctx, cookie).h
    return h.request("POST", GROUP_JOIN.format(gid=gid), json={}, auth=True)


def do_game_launch(ctx: Ctx, cookie: str, place_id: int, instance_guid: str | None = None) -> dict:
    """Alt joins a place (specific server when a guid is given) — the website's own join call."""
    h = alt_session(ctx, cookie).h
    body: dict = {"placeId": place_id, "isTeleport": False}
    if instance_guid:
        body["gameInstanceId"] = instance_guid
    return h.request("POST", GAME_LAUNCH, json=body, auth=True)


def read_chat_settings(ctx: Ctx, cookie: str) -> dict:
    """Whether the alt may receive DMs at all (privacy gates silently eat outgoing messages)."""
    h = alt_session(ctx, cookie).h
    return h.request("GET", CHAT_SETTINGS, auth=True)


def deep_profile(ctx: Ctx, cookie: str, uid: int) -> dict:
    """Everything the alt's own session can legally see about another user, gathered once:
    profile, presence, follower/following counts, friends head, groups, recent badges."""
    h = alt_session(ctx, cookie).h
    out: dict = {}
    probes = (
        ("profile", f"https://users.roblox.com/v1/users/{uid}", None),
        ("presences", PRESENCE_FIREHOSE, {"userIds": [uid]}),
        ("follower_count", f"https://friends.roblox.com/v1/users/{uid}/followers/count", None),
        ("following_count", f"https://friends.roblox.com/v1/users/{uid}/followings/count", None),
        ("friends_head", f"https://friends.roblox.com/v1/users/{uid}/friends/find", None),
        ("groups", f"https://groups.roblox.com/v2/users/{uid}/groups/roles", None),
        ("badges_head", f"https://badges.roblox.com/v1/users/{uid}/badges?limit=10&sortOrder=Desc", None),
    )
    for key, url, body in probes:
        try:
            if body is None:
                out[key] = h.request("GET", url, auth=True)
            else:
                out[key] = h.request("POST", url, json=body, auth=True)
        except ApiError as e:
            out[key] = {"refused": str(e)}
    return out


def do_dm(ctx: Ctx, cookie: str, uid: int, text: str) -> dict:
    h = alt_session(ctx, cookie).h
    # chat is finicky for accounts that have never opened a chat session; ladder the starters
    conv: dict = {}
    cid = None
    for url, body in ((DM_START, {"partnerUserId": uid}),
                      (DM_LEGACY_START, {"userIds": [uid]})):
        try:
            conv = h.request("POST", url, json=body, auth=True)
        except ApiError as e:
            conv = {"starter_error": str(e)}
            continue
        cid = (conv.get("conversationId")
               or (conv.get("conversation") or {}).get("conversationId")
               or ((conv.get("conversationIds") or [None])[0]))
        if cid:
            break
    if not cid:
        return {"conversationRefusal": conv}        # Roblox's own refusal, shown honestly
    # send-message refuses conversations the user isn't actively watching; best effort
    try:
        h.request("POST", DM_WATCH_SHORT, json={"conversationId": cid}, auth=True)
    except ApiError:
        pass
    return h.request("POST", DM_SEND,
                     json={"conversationId": cid, "message": text}, auth=True)


def do_signup(ctx: Ctx, ident: dict, captcha_token: str) -> dict:
    """Attempt one account creation. Reports the raw refusals (including the captcha wall)
    instead of papering over them."""
    body = {"birthday": "2008-06-15T00:00:00Z", "gender": 2,          # 2 = female per signup page
            "password": ident["password"], "username": ident["username"], "agreeTOS": True}
    if captcha_token:
        body["captchaProvider"] = "provablyFirst"
        body["funCaptchaToken"] = captcha_token
    h = ctx.rbx.h
    h._pace()
    headers = {"Content-Type": "application/json"}
    r = None
    for _ in range(3):                          # signup is auth-class too: honor the CSRF dance
        if getattr(h, "_csrf", None):
            headers["x-csrf-token"] = h._csrf
        try:
            r = h.s.post(SIGNUP_URL, json=body, timeout=15, headers=headers)
        except Exception as e:
            return {"_status": 0, "error": f"network: {e}"}
        if r.status_code == 403 and "x-csrf-token" in getattr(r, "headers", {}):
            try:
                h._csrf = r.headers["x-csrf-token"]
            except AttributeError:
                pass
            continue
        break
    try:
        d = r.json() if r.content else {}
    except ValueError:
        d = {"raw": (getattr(r, "text", "") or "")[:200]}
    if not isinstance(d, dict):
        d = {"raw": str(d)[:200]}
    d["_status"] = getattr(r, "status_code", 0)
    return d


# ================================================================ command
def _fleet_table(ctx: Ctx, v: dict):
    ctx.stop_loader()
    t = table(title=f"Alt fleet ({len(v)})")
    t.add_column("Name", style="bold"); t.add_column("Login"); t.add_column("State")
    t.add_column("ID", style="grey62"); t.add_column("Added")
    for name, e in sorted(v.items()):
        t.add_row(name, e["user"], e.get("state", "?"), str(e.get("id") or "n/a"),
                  time.strftime("%m-%d %H:%M", time.localtime(e.get("added", 0))))
    ctx.console.print(t)
    if not secure.AVAILABLE:
        ctx.console.print("[yellow]![/] DPAPI unavailable on this box — credentials fell back to plaintext")


def cmd_alts(ctx: Ctx, a: ParsedArgs):
    act = a["action"]
    words = (a.get("rest") or "").split()
    name = words[0] if words else ""
    second = words[1] if len(words) > 1 else ""
    tail = " ".join(words[2:]) if len(words) > 2 else ""
    if act == "gen":
        n = max(1, a["count"] or 5)
        rng, taken, rows = random.Random(secrets.randbits(64)), set(), []
        for _ in range(n):
            ident = new_identity(rng, taken)
            taken.add(ident["username"])
            rows.append(ident)
        data = {"identities": rows}

        def render():
            for r in rows:
                ctx.console.print(f"  [bold]{r['username']}[/]  ·  {r['password']}")
            ctx.console.print(f"[grey50]{len(rows)} identities — bank usable ones with:[/] "
                              "[bold]alts add <name> <user> <password>[/]")
        ctx.emit(data, render)
        return
    if act == "list":
        v = vault_load()
        data = {"alts": [{"name": k, "user": e["user"], "state": e.get("state"),
                          "id": e.get("id")} for k, e in sorted(v.items())]}

        def render():
            _fleet_table(ctx, v)
        ctx.emit(data, render)
        return
    if act == "add":
        if not name or not second:
            raise UsageError("alts add needs a pet name and the login",
                             "alts add NAME USER [PASSWORD]")
        password = tail.strip() or secrets.token_urlsafe(12)
        ctx.step(f"Verifying {second}…")
        outcome, detail, token = try_login(ctx, second, password)
        if outcome not in ("ok", "twostep"):
            raise ApiError(f"login refused ({outcome}: {detail}) — nothing banked")
        e = vault_add(name, second, password, token)
        ctx.console.print(f"[green]✓[/] banked '{name}' ({e['user']})"
                          + (" with live session" if token else " — 2FA on, session not banked"))
        return
    if act == "use":
        e = vault_entry(name)
        ck = entry_cookie(e)
        if not ck:
            raise ApiError(f"'{name}' has no banked session — re-add it: alts add {name} …")
        ctx.cfg.set_cookie(ck)
        ctx.cfg.save()
        me = ctx.rbx.me()
        ctx.console.print(f"[green]✓[/] helper now acts as [bold]{me['name']}[/] (alt '{name}')")
        return
    if act == "drop":
        v = vault_load()
        e = v.pop(name, None)
        if not e:
            raise ApiError(f"no alt named '{name}'")
        ck = entry_cookie(e)
        if ck and do_logout(ctx, ck):
            ctx.console.print("[grey50]session invalidated server-side[/]")
        vault_save(v)
        ctx.console.print(f"[green]✓[/] '{name}' removed from the fleet")
        return
    if act == "off":
        e = vault_entry(name)
        ck = entry_cookie(e)
        if not ck:
            raise ApiError(f"'{name}' has no session to end")
        if do_logout(ctx, ck):
            v = vault_load()
            v[name]["cookie_enc"] = ""
            v[name]["state"] = "offline"
            vault_save(v)
            ctx.console.print(f"[green]✓[/] '{name}' logged out — presence will flip to Offline")
        else:
            ctx.console.print(f"[yellow]![/] logout call didn't confirm; session may still be live")
        return
    if act == "sit":
        e = vault_entry(name)
        ck = entry_cookie(e)
        if not ck:
            raise ApiError(f"'{name}' has no banked session — sit needs one")
        mins = max(1, a["minutes"] or 30)
        h = alt_session(ctx, ck).h
        ctx.stop_loader()
        ctx.console.print(f"[grey50]holding '{name}' online for {mins}min · Ctrl+C to stop · "
                          "presence endpoint is community-known, watch the first reply[/]")
        end = time.time() + mins * 60
        try:
            while time.time() < end:
                try:
                    h.request("POST", PRESENCE_ON, json={}, auth=True, wait_on_429=False)
                    left = int((end - time.time()) / 60)
                    ctx.console.print(f"  [grey50]♥ presence refreshed · ~{left}min left[/]")
                except ApiError as ex:
                    ctx.console.print(f"  [yellow]![/] {ex} — retrying next tick")
                time.sleep(55)
        except KeyboardInterrupt:
            pass
        ctx.console.print(f"[grey50]sit ended — '{name}' will idle to Offline[/]")
        return
    if act == "status":
        e = vault_entry(name)
        p = alt_session(ctx, entry_cookie(e) or "").rbx_presence_placeholder if False else None
        uid = e.get("id")
        if not uid:
            me_safe = alt_session(ctx, entry_cookie(e))
            try:
                uid = me_safe.me()["id"]
                v = vault_load(); v[name]["id"] = uid; vault_save(v)
            except ApiError:
                raise ApiError(f"'{name}' has neither a stored id nor a live session — use it once to bind")
        pres = alt_session(ctx, "").presence([uid]) if False else ctx.rbx.presence([uid])
        p = pres.get(uid) or {}
        data = {"alt": name, "user": e["user"], "id": uid,
                "presenceType": p.get("userPresenceType"), "place": p.get("lastLocation"),
                "state": e.get("state")}

        def render():
            ctx.console.print(panel(
                f"user: [bold]{e['user']}[/] · id {uid}\npresence: {data['presenceType']} · "
                f"{data['place'] or 'n/a'}\nfleet state: {data['state']}", title=f"alt {name}"))
        ctx.emit(data, render)
        return
    if act == "bio":
        e = vault_entry(name)
        ck = entry_cookie(e)
        if not ck:
            raise ApiError(f"'{name}' has no banked session — bio edits act as that account")
        text = ((second + " " + tail).strip() if second else tail.strip()) or ""
        if not text:
            raise UsageError("alts bio needs the new description text", "alts bio NAME TEXT...")
        do_bio(ctx, ck, text)
        ctx.console.print(f"[green]✓[/] description set on '{name}'")
        return
    if act == "fr":
        e = vault_entry(name)
        ck = entry_cookie(e)
        target = second.strip()
        if not ck or not target:
            raise UsageError("alts fr needs the alt name and target user", "alts fr NAME TARGETUSER")
        uid = ctx.rbx.resolve_user(target)["id"]
        do_friend_req(ctx, ck, uid)
        ctx.console.print(f"[green]✓[/] friend request sent from '{name}' → {target}")
        return
    if act == "dm":
        e = vault_entry(name)
        ck = entry_cookie(e)
        target = second.strip()
        text = tail.strip()
        if not ck or not target or not text:
            raise UsageError("alts dm needs alt, target and text", "alts dm NAME TARGET MESSAGE...")
        uid = ctx.rbx.resolve_user(target)["id"]
        do_dm(ctx, ck, uid, text)
        ctx.console.print(f"[green]✓[/] dm queued from '{name}' → {target}")
        return
    if act == "inv":
        e = vault_entry(name)
        ck = entry_cookie(e)
        target = second.strip()
        place = (tail or "").strip()
        if not ck or not target or not place.isdigit():
            raise UsageError("alts inv needs alt, target user and a place id",
                             "alts inv NAME TARGETUSER PLACE_ID")
        pid = int(place)
        uid = ctx.rbx.resolve_user(target)["id"]
        do_party_invite(ctx, ck, uid, pid)
        ctx.console.print(f"[green]✓[/] party invite sent from '{name}' → {target} (place {pid})")
        return
    if act == "joingroup":
        e = vault_entry(name)
        ck = entry_cookie(e)
        gid = (second or "").strip()
        if not ck or not gid.isdigit():
            raise UsageError("alts joingroup needs the alt name and numeric group id",
                             "alts joingroup NAME GROUP_ID")
        do_group_join(ctx, ck, int(gid))
        ctx.console.print(f"[green]✓[/] join request sent from '{name}' to group {gid}")
        return
    if act == "join":
        e = vault_entry(name)
        ck = entry_cookie(e)
        place = (second or "").strip()
        inst = (tail or "").strip()
        if not ck or not place.isdigit():
            raise UsageError("alts join needs the alt name and a place id (server guid optional)",
                             "alts join NAME PLACE_ID [SERVER_GUID]")
        d = do_game_launch(ctx, ck, int(place), inst or None)
        ctx.console.print(f"[green]✓[/] launch ticket obtained for '{name}' → place {place}"
                          + (f" (server {inst[:12]}…)" if inst else ""))
        ctx.console.print(f"[grey50]Roblox answered: {json.dumps(d)[:160]}[/]")
        return
    if act == "deep":
        e = vault_entry(name)
        ck = entry_cookie(e)
        target = second.strip()
        if not ck or not target:
            raise UsageError("alts deep needs the alt name and target user",
                             "alts deep NAME TARGETUSER")
        uid = ctx.rbx.resolve_user(target)["id"]
        ctx.step(f"Probing {target} from '{name}'…")
        data = deep_profile(ctx, ck, uid)
        data["target"] = target
        data["uid"] = uid

        def render():
            prof = data.get("profile") or {}
            pres = (data.get("presences") or {}).get("userPresences") or [{}]
            p0 = pres[0] if pres else {}
            label, style = presence_style(p0.get("userPresenceType", 0) if p0 else 0)
            rows = [
                ("Target", f"{prof.get('name', target)} · id {data['uid']}"),
                ("Blurb", (prof.get("description") or "—")[:160]),
                ("Presence", label + (f" · {p0.get('lastLocation')}" if p0.get("lastLocation") else "")),
                ("Followers/Following", f"{(data.get('follower_count') or {}).get('count', '?')} / "
                                        f"{(data.get('following_count') or {}).get('count', '?')}"),
                ("Friends (visible)", str((data.get('friends_head') or {}).get('count',
                                          len((data.get('friends_head') or {}).get('data', []) or [])))),
                ("Groups", ", ".join(g.get("group", {}).get("name", "?")
                                     for g in (data.get("groups") or {}).get("data", [])[:8]) or "—"),
                ("Recent badges", str(len((data.get("badges_head") or {}).get("data", []) or []))),
            ]
            refused = [k for k, v in data.items() if isinstance(v, dict) and "refused" in v]
            ctx.console.print(panel(kv_table(rows), title=f"[bold]deep · {target}[/]"))
            if refused:
                ctx.console.print(f"[grey50]refused by Roblox: {', '.join(refused)}[/]")
        ctx.emit(data, render)
        return
    if act == "bulk":
        # apply one action to every banked alt: bulk off | bulk sit MINUTES | bulk use
        verb = second.strip()
        arg = tail.strip()
        if verb not in ("off", "sit", "use"):
            raise UsageError("bulk verbs: off | sit MINUTES | use",
                             "alts bulk off · alts bulk sit 30 · alts bulk use")
        v = {k: e for k, e in vault_load().items() if entry_cookie(e)}
        if not v:
            raise ApiError("no alt with a live session in the fleet")
        if verb == "off":
            for k, e in v.items():
                if do_logout(ctx, entry_cookie(e)):
                    vv = vault_load()
                    vv[k]["cookie_enc"] = ""
                    vv[k]["state"] = "offline"
                    vault_save(vv)
                    ctx.console.print(f"  [grey50]· {k} logged out[/]")
            ctx.console.print(f"[green]✓[/] fleet grounded ({len(v)} alts offline)")
            return
        if verb == "use":
            k = next(iter(v))
            ctx.cfg.set_cookie(entry_cookie(v[k]))
            ctx.cfg.save()
            ctx.console.print(f"[green]✓[/] switched to first fleet member '{k}' "
                              "(alts list to pick another)")
            return
        mins = max(1, int(arg) if arg.isdigit() else 30)
        for k, e in v.items():
            hb = alt_session(ctx, entry_cookie(e)).h
            try:
                hb.request("POST", PRESENCE_ON, json={}, auth=True, wait_on_429=False)
                ctx.console.print(f"  [grey50]· {k} presence bumped[/]")
            except ApiError as ex:
                ctx.console.print(f"  [yellow]![/] {k}: {ex}")
        ctx.console.print(f"[green]✓[/] one presence wave over the fleet — repeat or script it; "
                          "a paced wave beats parallel spammers")
        return
    if act == "create":
        count = max(1, a["count"] or 1)
        cap_tok = (a.get("captcha") or "").strip()
        made = []
        for _ in range(count):
            ident = new_identity()
            d = do_signup(ctx, ident, cap_tok)
            reply = {k: v for k, v in (d or {}).items() if k != "_status"}
            made.append({"username": ident["username"], "password": ident["password"],
                         "userId": d.get("userId"), "reply": reply,
                         "ok": d.get("_status") == 200 and bool(d.get("userId"))})
        data = {"results": [{"username": m["username"], "ok": m["ok"],
                             "userId": m["userId"], "reply": m["reply"]} for m in made]}
        data["created"] = sum(1 for m in made if m["ok"])

        def render():
            for m in made:
                if m["ok"]:
                    ctx.console.print(f"[green]✓[/] {m['username']} · id {m['userId']}")
                else:
                    ctx.console.print(f"[red]✗[/] {m['username']} → "
                                      f"{json.dumps(m['reply'])[:140]}")
            if any(not m["ok"] for m in made) and not cap_tok:
                ctx.console.print("[grey50]signups usually demand a funCaptcha token — "
                                  "feed one with --captcha-token from your solver[/grey50]")
            ok_rows = [m for m in made if m["ok"]]
            if ok_rows:
                ctx.console.print("[grey50]bank one with:[/] [bold]alts add NAME "
                                  f"{ok_rows[0]['username']} PASS[/]")
        ctx.emit(data, render)
        return
    raise UsageError(f"unknown action '{act}'", "alts <gen|list|add|create|use|off|sit|status|bio|fr|dm|drop> …")


register("alts", Command(
    cmd_alts, "", "Alt fleet: generate, create, bank and remotely drive spare accounts",
    args=[Arg("action", "choice", choices=("gen", "list", "add", "create", "use", "off", "sit",
                                           "status", "bio", "fr", "dm", "inv", "joingroup", "join",
                                           "deep", "bulk", "drop")),
          Arg("rest", "text", required=False, variadic=True,
              help="action words; bio/dm take free text after NAME [+TARGET]")],
    flags=[Flag("count", int, None, metavar="N", help="gen/create: how many"),
           Flag("minutes", int, None, metavar="MIN", help="sit: how long to hold online (default 30)"),
           Flag("captcha", str, None, metavar="TOKEN", help="create: funCaptcha token from your solver")],
    mode="evil", interactive=True, category="People",
    examples=("alts gen 5", "alts add haze2 FrostWolf-kir42 MySecret-Pw1",
              "alts create --captcha-token FC_TOK",
              "alts list", "alts use haze2", "alts sit haze2 --minutes 60", "alts off haze2",
              "alts status haze2", "alts bio haze2 playing with friends mostly",
              "alts dm haze2 SomeFriend yo join me", "alts drop haze2")))
