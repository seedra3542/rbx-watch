"""Rbx Watch engine: polls every watched player on one interval and records what changed.

Depth (settings depth light|full). `light` (default) polls presence only: one batched request per
poll. Deep reads are manual: `snapshot <user|all>` stores what is publicly visible and diffs it.
`full` restores every check below on every poll (settings poll <s>); it is request-heavy:
  presence  online / offline / joined, switched or left a game / opened Studio
  profile   username, display name, bio, banned / restored, verified badge
  badges    newly earned badges
  avatar    outfit changes (items put on / taken off)
  social    friend / follower / following counts
  groups    joined / left a group, rank changes
  limiteds  gained / lost limited items (only while trading features are on)
  favorites newly favorited games
  creations newly published / updated games they own
  sessions  online + in-game time today, how long each game lasted, watched players in the same server

The engine runs either inside the dashboard window (closes with your console) or, with
`settings always on`, as a hidden background process started at Windows login. A named mutex
guarantees only one engine runs at a time, so notifications are never doubled.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import notify, watchlist
from .api import ApiError, AuthRequired, Http, RateLimited, Roblox
from .config import CONFIG_DIR, Config

STATE_FILE = CONFIG_DIR / "watch_state.json"
STOP_FILE = CONFIG_DIR / "watcher.stop"
LOG_FILE = CONFIG_DIR / "watcher.log"
MAIN = Path(__file__).resolve().parent.parent / "main.py"
FROZEN = getattr(sys, "frozen", False)                 # running as the packaged RbxHelper.exe


def self_command(*args: str, windowless: bool = False) -> list[str]:
    """How to start this app again with extra arguments: the exe itself when packaged,
    otherwise python (or pythonw for windowless runs) + main.py."""
    if FROZEN:
        return [sys.executable, *args]
    exe = Path(sys.executable)
    if windowless and exe.with_name("pythonw.exe").exists():
        exe = exe.with_name("pythonw.exe")
    return [str(exe), str(MAIN), *args]


def app_dir() -> str:
    return str(Path(sys.executable).parent if FROZEN else MAIN.parent)
NOISE = ("Animation", "Arm", "Leg", "Torso", "Head")   # body parts / animations aren't outfit changes
MAX_PER_KIND = 3                                       # cap messages of one kind per player per poll

# Priority under Roblox's rate limits (highest first):
#   1. presence  -> online/offline, game, leave, together   (one batched request, waits + retries on 429)
#   2. badges    -> every player, every poll
#   3. the rest  -> only with leftover capacity; throttled + rotated when Roblox pushes back
LOW_CHECKS = ("_profile", "_avatar", "_social", "_groups", "_limiteds", "_favorites", "_creations")

KINDS = {   # event kind -> what it means (also the keys of `settings notify <event>`)
    "online": "comes online", "studio": "opens / closes Roblox Studio", "offline": "goes offline", "game": "joins or switches game",
    "leave": "leaves a game", "badge": "earns a badge", "avatar": "changes avatar",
    "name": "changes username / display name", "bio": "edits their bio", "groups": "joins, leaves or ranks in a group",
    "social": "friend / follower / following count changes", "status": "banned, restored or verified",
    "limited": "gains/loses a limited (trading)", "favorites": "favorites a game",
    "creations": "publishes or updates a game", "together": "is in the same server as another watched player",
}


def dur(sec: float) -> str:
    sec = int(max(0, sec))
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m {sec % 60:02d}s"
    if sec < 86400:
        return f"{sec // 3600}h {sec % 3600 // 60:02d}m"
    return f"{sec // 86400}d {sec % 86400 // 3600}h"


def _today() -> str:
    return time.strftime("%Y-%m-%d")


# ====================================================================== single-engine lock
_MUTEX = "Local\\RbxHelperWatchEngine"


def _k32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = wintypes.HANDLE
    k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenMutexW.restype = wintypes.HANDLE
    k.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k, ctypes


def acquire_engine_lock():
    """Returns a handle if this process may run the engine, None if another engine is running."""
    if sys.platform != "win32":
        return True
    k, ctypes = _k32()
    h = k.CreateMutexW(None, False, _MUTEX)
    if not h:
        return None
    if ctypes.get_last_error() == 183:          # ERROR_ALREADY_EXISTS
        k.CloseHandle(h)
        return None
    return h


def engine_running() -> bool:
    if sys.platform != "win32":
        return False
    k, _ = _k32()
    h = k.OpenMutexW(0x00100000, False, _MUTEX)  # SYNCHRONIZE
    if h:
        k.CloseHandle(h)
        return True
    return False


# ====================================================================== always-active (autostart)
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VALUE = "RbxHelperWatch"


def autostart_command() -> str:
    return subprocess.list2cmdline(self_command("--watcher", windowless=True))


def set_autostart(on: bool) -> None:
    """Add/remove the per-user 'run at login' entry (HKCU, no admin needed)."""
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
        if on:
            winreg.SetValueEx(k, _RUN_VALUE, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, _RUN_VALUE)
            except FileNotFoundError:
                pass


def autostart_enabled() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            winreg.QueryValueEx(k, _RUN_VALUE)
            return True
    except OSError:
        return False


def start_background() -> None:
    """Launch the hidden background engine now (it also starts by itself at every login)."""
    STOP_FILE.unlink(missing_ok=True)
    flags = 0
    for f in ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW"):
        flags |= getattr(subprocess, f, 0)
    subprocess.Popen(self_command("--watcher", windowless=True), creationflags=flags, cwd=app_dir(),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True)


def ensure_always_active() -> list[str]:
    """Called when the helper launches with always-active on: repair the login entry
    (missing, or pointing at an old folder/Python) and start the engine if it isn't running."""
    notes = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            current = winreg.QueryValueEx(k, _RUN_VALUE)[0]
    except OSError:
        current = None
    if current != autostart_command():
        try:
            set_autostart(True)
            notes.append("repaired the Windows startup entry")
        except OSError:
            notes.append("couldn't write the Windows startup entry")
    if not engine_running():
        start_background()
        notes.append("background watcher wasn't running, started it")
    return notes


def stop_background() -> None:
    CONFIG_DIR.mkdir(exist_ok=True)
    STOP_FILE.write_text("1")


def read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


# ====================================================================== engine
def _blank(u: dict) -> dict:
    return {"id": u["id"], "name": u["name"], "display": u.get("displayName") or u["name"],
            "seen": False, "type": 0, "loc": "", "place": None, "key": None, "since": time.time(),
            "last": None, "friends": None, "followers": None, "following": None, "groups": None,
            "badges": None, "last_badge": "", "assets": None, "bio": None, "banned": None, "verified": None,
            "owned": None, "rap": None, "inv_private": False,
            "session_start": None, "game_start": None, "history": [], "with": [],
            "today": {"date": _today(), "online": 0.0, "game": 0.0},
            "favorites": None, "fav_top": [], "creations": None, "created": None}


class Watcher:
    def __init__(self, http: Http, mode: str = "window", cfg_factory=Config, notifier=notify.toast):
        self.http, self.rbx, self.mode = http, Roblox(http), mode
        self.cfg_factory, self.notifier = cfg_factory, notifier
        self.cfg = cfg_factory()
        self.players: dict[int, dict] = {}
        self.lock = threading.Lock()
        self.err = ""
        self.polls = 0
        self.limited = 0            # checks skipped last poll because Roblox rate-limited us
        self._hit_limit = False     # set the moment any request this poll gets a 429
        self.low_budget: int | None = None   # low-priority checks allowed per poll (None = all of them)
        self.low_queue: deque = deque()      # rotating (uid, check) queue so throttled checks still cover everyone
        self.low_done = self.low_total = 0
        self.next_at = 0.0
        self.started = time.time()
        self._last_step = 0.0
        self._prev = read_state().get("players", {})      # carry history + today's totals across restarts

    # ------------------------------------------------------------ helpers
    def _get(self, url: str, auth: bool = False, params: dict | None = None):
        return self.http.request("GET", url, auth=auth, params=params, wait_on_429=False)   # never cached

    def _record_trace(self, st: dict, p: dict | None) -> None:
        """One sample per poll per player into traces/<uid>.jsonl (evil traces feature)."""
        if not p or not getattr(self.cfg, "evil", False):
            return
        from . import tracelog
        tracelog.append(st["id"], tracelog.row(
            time.time(), p.get("userPresenceType"),
            p.get("lastLocation") or "", p.get("gameId") or "", p.get("rootPlaceId")))

    def emit(self, st: dict, kind: str, text: str) -> None:
        ev = {"ts": time.time(), "uid": st["id"], "user": st["name"], "kind": kind, "text": text}
        with self.lock:
            st["last"] = (ev["ts"], text)
        watchlist.log_event(ev)
        n = self.cfg.notify
        lt = time.localtime(ev["ts"])
        quiet = watchlist.in_quiet_hours(lt.tm_hour * 60 + lt.tm_min, getattr(self.cfg, "quiet_hours", ""))
        if n.get("enabled") and n.get(kind) and (kind != "limited" or self.cfg.trading) and not quiet:
            self.notifier(st["display"] if st["display"] != st["name"] else st["name"], text)

    # ------------------------------------------------------------ one poll
    def step(self) -> None:
        self.cfg = self.cfg_factory()
        self.http.cfg = self.cfg                            # cookie / settings changes apply live
        wl = [u for u in watchlist.load() if not u.get("paused")]    # paused players aren't polled
        if getattr(self.cfg, "evil", False):
            from . import hardening
            self.cfg.poll = hardening.clamp_poll(self.cfg.poll)      # keep the evil floor honored
        ids = [u["id"] for u in wl]
        with self.lock:
            for k in [k for k in self.players if k not in ids]:
                del self.players[k]
            for u in wl:
                if u["id"] not in self.players:
                    st = self.players[u["id"]] = _blank(u)
                    prev = self._prev.get(str(u["id"])) or {}
                    st["history"] = list(prev.get("history") or [])[-12:]
                    if (prev.get("today") or {}).get("date") == _today():
                        st["today"] = dict(prev["today"])
        self.limited, self._hit_limit = 0, False
        errs = []
        if wl:
            try:
                pres = self.rbx.presence(ids)
                self._accrue()
                for uid in ids:
                    self._presence(self.players[uid], pres.get(uid))
                    self._record_trace(self.players[uid], pres.get(uid))
                self._together(pres)
            except AuthRequired:
                errs.append("presence answered HTTP 401 (unexpected for this endpoint) — try `debug presence <user>`")
            except RateLimited:
                self.limited += 1
            except ApiError as e:
                errs.append(f"presence: {e}")
            if self.cfg.watch_depth == "full":
                # priority 2: badges for everyone
                with ThreadPoolExecutor(max_workers=min(6, len(wl))) as pool:
                    list(pool.map(lambda st: self._run(st, self._badges), [self.players[i] for i in ids]))
                # priority 3: everything else, only with what's left
                self._poll_low(ids)
            else:                                          # light: presence only; deep reads are `snapshot`
                self.low_done = self.low_total = 0
        self.err = "; ".join(errs)
        self.polls += 1
        watchlist.trim_events()

    def _run(self, st: dict, check) -> None:
        try:
            check(st)
        except RateLimited:
            self.limited += 1
            self._hit_limit = True
        except (AuthRequired, ApiError):
            pass
        except Exception:                                  # one bad response never kills the poller
            _log(traceback.format_exc())

    def _poll_low(self, ids: list[int]) -> None:
        """Low-priority checks: all of them while Roblox is happy; a shrinking, rotating share when it isn't."""
        total = len(ids) * len(LOW_CHECKS)
        self.low_total = total
        if self._hit_limit:                                # high-priority work was already rate-limited
            self.low_done = 0
            self._adapt(total)
            return
        want = total if self.low_budget is None else min(self.low_budget, total)
        tasks, seen = [], set()
        while len(tasks) < want:
            if not self.low_queue:
                self.low_queue.extend((uid, c) for uid in ids for c in LOW_CHECKS)
            uid, c = self.low_queue.popleft()
            if uid in self.players and (uid, c) not in seen:
                seen.add((uid, c))
                tasks.append((self.players[uid], getattr(self, c)))
            elif (uid, c) in seen:
                self.low_queue.appendleft((uid, c))        # wrapped around: this poll is full
                break
        done = [0]

        def go(t):
            if self._hit_limit:                            # stop spending requests the moment Roblox objects
                self.low_queue.appendleft((t[0]["id"], t[1].__name__))   # retry it first next time round
                return
            self._run(*t)
            done[0] += 1

        with ThreadPoolExecutor(max_workers=min(6, max(1, len(tasks)))) as pool:
            list(pool.map(go, tasks))
        self.low_done = done[0]
        self._adapt(total)

    def _adapt(self, total: int) -> None:
        if self._hit_limit:                                # back off hard
            self.low_budget = max(2, (self.low_budget or total) // 2)
        elif self.low_budget is not None:                  # recover gently
            self.low_budget = int(self.low_budget * 1.5) + 1
            if self.low_budget >= total:
                self.low_budget = None

    # ------------------------------------------------------------ checks
    def _presence(self, st: dict, p: dict | None) -> None:
        p = p or {}
        t, loc = p.get("userPresenceType", 0), p.get("lastLocation") or ""
        key = (t, p.get("gameId") or p.get("placeId"))
        now = time.time()
        if st["seen"] and key != st["key"]:
            prev = st["type"]
            played = ""
            if prev == 2 and st["game_start"]:               # a game session just ended: record it
                length = now - st["game_start"]
                played = f" after {dur(length)}"
                st["history"].append({"loc": st["loc"] or "a game", "place": st["place"],
                                      "start": st["game_start"], "end": now})
                st["history"] = st["history"][-12:]
            if prev == 3 and t != 3:                          # a Studio session just ended
                took = f" after {dur(now - st['studio_start'])}" if st.get("studio_start") else ""
                self.emit(st, "studio", f"closed Roblox Studio{took}")
            if t == 2:
                self.emit(st, "game", f"switched from {st['loc'] or 'a game'}{played} to {loc or 'another game'}"
                          if prev == 2 else f"joined {loc or 'a game'}")
            elif t == 3:
                if prev == 2:
                    self.emit(st, "leave", f"left {st['loc'] or 'the game'}{played}")
                what = f" · editing {loc}" if loc and "studio" not in loc.lower() else ""
                if prev != 3:
                    self.emit(st, "studio", f"opened Roblox Studio{what}")
                elif what:
                    self.emit(st, "studio", f"switched Studio place{what}")
            elif t == 1:
                if prev == 2:
                    self.emit(st, "leave", f"left {st['loc'] or 'the game'}{played}")
                elif prev == 0:
                    self.emit(st, "online", "came online")
            elif t == 0:
                online = f" after {dur(now - st['session_start'])} online" if st["session_start"] else ""
                self.emit(st, "offline", f"went offline{online}")
        if key != st["key"]:
            st["since"] = now
        if t == 0:
            st["session_start"] = None
        elif st["session_start"] is None:
            st["session_start"] = now
        if t == 2 and (key != st["key"] or st["game_start"] is None):
            st["game_start"] = now
        elif t != 2:
            st["game_start"] = None
        if t == 3 and st.get("type") != 3:
            st["studio_start"] = now
        elif t != 3:
            st["studio_start"] = None
        st.update(seen=True, type=t, loc=loc, key=key, place=p.get("placeId"), game_id=p.get("gameId"))

    def _accrue(self) -> None:
        """Add the time since the last poll to each online player's totals for today."""
        now = time.time()
        dt = min(now - self._last_step, 600) if self._last_step else 0
        self._last_step = now
        for st in self.players.values():
            if st["today"].get("date") != _today():
                st["today"] = {"date": _today(), "online": 0.0, "game": 0.0}
            if st["seen"] and st["type"] > 0:
                st["today"]["online"] += dt
                if st["type"] == 2:
                    st["today"]["game"] += dt
                elif st["type"] == 3:
                    st["today"]["studio"] = st["today"].get("studio", 0.0) + dt

    def _together(self, pres: dict) -> None:
        """Watched players sharing a server (needs their gameId, which Roblox shows to their friends)."""
        servers: dict[str, list[dict]] = {}
        for st in self.players.values():
            gid = st.get("game_id") if st["type"] == 2 else None
            if gid:
                servers.setdefault(gid, []).append(st)
        for st in self.players.values():
            mates = [o for o in servers.get(st.get("game_id") or "", []) if o is not st] if st["type"] == 2 else []
            names = sorted(o["name"] for o in mates)
            new = [o for o in mates if o["name"] not in st["with"] and o["id"] > st["id"]]   # one alert per pair
            if new and self.polls > 0:                    # not for pairs already together at startup
                self.emit(st, "together", f"is in the same server as {', '.join(o['name'] for o in new)}"
                          + (f" ({st['loc']})" if st["loc"] else ""))
            st["with"] = names

    def _profile(self, st: dict) -> None:
        d = self._get(f"https://users.roblox.com/v1/users/{st['id']}")
        name, disp, bio = d.get("name", st["name"]), d.get("displayName", ""), (d.get("description") or "").strip()
        banned, verified = bool(d.get("isBanned")), bool(d.get("hasVerifiedBadge"))
        if st["bio"] is not None:                          # not the first poll: compare
            if name != st["name"]:
                self.emit(st, "name", f"changed username: {st['name']} -> {name}")
                watchlist.rename(st["id"], name)
            if disp != st["display"]:
                self.emit(st, "name", f"changed display name: {st['display']} -> {disp}")
            if bio != st["bio"]:
                snippet = bio.replace("\n", " ")[:70] + ("…" if len(bio) > 70 else "")
                self.emit(st, "bio", f'updated their bio: "{snippet}"' if bio else "cleared their bio")
            if banned != st["banned"]:
                self.emit(st, "status", "account was banned/terminated" if banned else "account was restored")
            if verified and not st["verified"]:
                self.emit(st, "status", "got the verified badge")
        st.update(name=name, display=disp or name, bio=bio, banned=banned, verified=verified)

    def _badges(self, st: dict) -> None:
        if not self.cfg.cookie:
            return
        bs = self._get(f"https://badges.roblox.com/v1/users/{st['id']}/badges", auth=True,
                       params={"limit": 10, "sortOrder": "Desc"}).get("data", [])
        ids = {b["id"] for b in bs}
        if st["badges"] is not None:
            new = [b for b in bs if b["id"] not in st["badges"]]
            for b in reversed(new[:MAX_PER_KIND]):
                game = (b.get("awardingUniverse") or {}).get("name")
                self.emit(st, "badge", f"earned '{b['name']}'" + (f" in {game}" if game else ""))
            if len(new) > MAX_PER_KIND:
                self.emit(st, "badge", f"…and {len(new) - MAX_PER_KIND} more badges")
            ids |= st["badges"]
        if bs:
            st["last_badge"] = bs[0]["name"]
        st["badges"] = ids

    def _avatar(self, st: dict) -> None:
        d = self._get(f"https://avatar.roblox.com/v1/users/{st['id']}/avatar")
        assets = {a["id"]: a["name"] for a in d.get("assets", [])
                  if not (a.get("assetType") or {}).get("name", "").endswith(NOISE)}
        body = json.dumps([d.get("bodyColors"), d.get("scales"), d.get("playerAvatarType")], sort_keys=True)
        if st["assets"] is not None and assets != st["assets"]:
            add = [assets[i] for i in assets.keys() - st["assets"].keys()]
            rem = [st["assets"][i] for i in st["assets"].keys() - assets.keys()]
            parts = [f"+{n}" for n in add[:3]] + [f"-{n}" for n in rem[:2]]
            extra = len(add) + len(rem) - len(parts)
            self.emit(st, "avatar", "changed avatar: " + ", ".join(parts) + (f" +{extra} more" if extra > 0 else ""))
        elif st.get("body") is not None and body != st["body"]:
            was_type = json.loads(st["body"])[2]
            what = (f"switched to {d.get('playerAvatarType')}" if was_type != d.get("playerAvatarType")
                    else "changed skin colour / body scale")
            self.emit(st, "avatar", f"changed avatar: {what}")
        st["assets"], st["body"] = assets, body

    def _social(self, st: dict) -> None:
        base = f"https://friends.roblox.com/v1/users/{st['id']}"
        now = {k: self._get(f"{base}/{k}/count").get("count", 0) for k in ("friends", "followers", "followings")}
        parts = []
        for k, label in (("friends", "friend"), ("followers", "follower"), ("followings", "following")):
            key = "following" if k == "followings" else k
            old, new = st[key], now[k]
            if old is not None and new != old:
                diff = new - old
                word = label if label == "following" else label + ("s" if abs(diff) != 1 else "")
                parts.append(f"{diff:+d} {word} ({new})")
            st[key] = new
        if parts:
            self.emit(st, "social", " · ".join(parts))

    def _groups(self, st: dict) -> None:
        data = self._get(f"https://groups.roblox.com/v2/users/{st['id']}/groups/roles").get("data", [])
        groups = {g["group"]["id"]: (g["group"]["name"], g["role"]["name"], g["role"].get("rank", 0)) for g in data}
        old = st["groups"]
        if old is not None:
            msgs = [f"joined {groups[g][0]} as {groups[g][1]}" for g in groups.keys() - old.keys()]
            msgs += [f"left {old[g][0]}" for g in old.keys() - groups.keys()]
            for g in groups.keys() & old.keys():
                if groups[g][2] != old[g][2]:
                    verb = "promoted" if groups[g][2] > old[g][2] else "demoted"
                    msgs.append(f"{verb} to {groups[g][1]} in {groups[g][0]} (was {old[g][1]})")
            for m in msgs[:MAX_PER_KIND]:
                self.emit(st, "groups", m)
            if len(msgs) > MAX_PER_KIND:
                self.emit(st, "groups", f"…and {len(msgs) - MAX_PER_KIND} more group changes")
        st["groups"] = groups

    def _favorites(self, st: dict) -> None:
        data = self._get(f"https://games.roblox.com/v2/users/{st['id']}/favorite/games",
                         params={"limit": 10, "sortOrder": "Desc"}).get("data", [])
        ids = {g["id"] for g in data}
        if st["favorites"] is not None:
            new = [g for g in data if g["id"] not in st["favorites"]]
            for g in new[:MAX_PER_KIND]:
                self.emit(st, "favorites", f"favorited {g['name']}")
            ids |= st["favorites"]
        st["favorites"] = ids
        st["fav_top"] = [g["name"] for g in data[:3]]

    def _creations(self, st: dict) -> None:
        data = self._get(f"https://games.roblox.com/v2/users/{st['id']}/games",
                         params={"limit": 10, "sortOrder": "Desc", "accessFilter": "Public"}).get("data", [])
        games = {g["id"]: (g.get("name", "?"), g.get("updated", "")) for g in data}
        old = st["creations"]
        if old is not None:
            for gid, (name, upd) in games.items():
                if gid not in old:
                    self.emit(st, "creations", f"published a new experience: {name}")
                elif upd and old[gid][1] and upd != old[gid][1]:
                    self.emit(st, "creations", f"updated their game {name}")
        st["creations"] = games
        st["created"] = sum(g.get("placeVisits") or 0 for g in data), len(data)

    def _limiteds(self, st: dict) -> None:
        if not self.cfg.trading:
            st["owned"], st["rap"] = None, None             # trading off: forget the baseline
            return
        owned, cursor = {}, ""
        for _ in range(10):
            try:
                d = self._get(f"https://inventory.roblox.com/v1/users/{st['id']}/assets/collectibles",
                              params={"limit": 100, "cursor": cursor, "sortOrder": "Asc"})
            except ApiError as e:
                if "403" in str(e) or "not found" in str(e):
                    st["inv_private"] = True
                    return
                raise
            owned.update({c["userAssetId"]: c for c in d.get("data", [])})
            cursor = d.get("nextPageCursor") or ""
            if not cursor:
                break
        st["inv_private"] = False
        if st["owned"] is not None:
            gained = [owned[i] for i in owned.keys() - st["owned"].keys()]
            lost = [st["owned"][i] for i in st["owned"].keys() - owned.keys()]
            if gained:
                names = ", ".join(f"{c['name']} ({c.get('recentAveragePrice') or '?'} RAP)" for c in gained[:2])
                self.emit(st, "limited", f"gained {names}" + (f" +{len(gained) - 2} more" if len(gained) > 2 else ""))
            if lost:
                self.emit(st, "limited", "lost/traded " + ", ".join(c["name"] for c in lost[:3])
                          + (f" +{len(lost) - 3} more" if len(lost) > 3 else ""))
        st["owned"] = owned
        st["rap"] = sum(c.get("recentAveragePrice") or 0 for c in owned.values())

    # ------------------------------------------------------------ state for the dashboard
    def snapshot(self) -> dict:
        with self.lock:
            players = {}
            for uid, st in self.players.items():
                players[str(uid)] = {
                    "id": uid, "name": st["name"], "display": st["display"], "seen": st["seen"],
                    "type": st["type"], "loc": st["loc"], "place": st["place"], "since": st["since"],
                    "last": st["last"], "friends": st["friends"], "followers": st["followers"],
                    "following": st["following"], "groups": len(st["groups"]) if st["groups"] is not None else None,
                    "badges_seen": len(st["badges"]) if st["badges"] is not None else None,
                    "last_badge": st["last_badge"], "worn": len(st["assets"]) if st["assets"] is not None else None,
                    "bio": st["bio"], "banned": st["banned"], "verified": st["verified"],
                    "limiteds": len(st["owned"]) if st["owned"] is not None else None, "rap": st["rap"],
                    "inv_private": st["inv_private"], "session_start": st["session_start"],
                    "game_start": st["game_start"], "studio_start": st.get("studio_start"), "history": st["history"][-12:], "with": st["with"],
                    "today": st["today"], "fav_top": st["fav_top"],
                    "created": list(st["created"]) if st["created"] else None}
        return {"ts": time.time(), "pid": os.getpid(), "mode": self.mode, "polls": self.polls,
                "next_at": self.next_at, "poll": max(5, self.cfg.poll), "depth": self.cfg.watch_depth, "err": self.err,
                "limited": self.limited, "started": self.started, "players": players,
                "low": {"done": self.low_done, "total": self.low_total, "throttled": self.low_budget is not None}}

    def write_state(self) -> None:
        try:
            CONFIG_DIR.mkdir(exist_ok=True)
            tmp = STATE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.snapshot()), "utf-8")
            os.replace(tmp, STATE_FILE)
        except OSError:
            pass

    # ------------------------------------------------------------ loop
    def run(self, stop: threading.Event, keep_going=lambda: True) -> None:
        while not stop.is_set() and keep_going():
            try:
                self.step()
            except Exception as e:                         # never let the poller die
                self.err = f"{type(e).__name__}: {e}"
                _log(traceback.format_exc())
            interval = max(5, self.cfg.poll)
            self.next_at = time.time() + interval
            self.write_state()
            while time.time() < self.next_at and not stop.is_set() and keep_going():
                stop.wait(0.5)
                if STATE_FILE.exists() and time.time() - STATE_FILE.stat().st_mtime > 2:
                    self.write_state()                     # keep the heartbeat fresh between polls


def _log(msg: str) -> None:
    try:
        CONFIG_DIR.mkdir(exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg.rstrip() + "\n")
    except OSError:
        pass


def run_background() -> None:
    """Entry point for `main.py --watcher` (hidden, started at login when always-active is on)."""
    STOP_FILE.unlink(missing_ok=True)

    def wanted() -> bool:
        if STOP_FILE.exists():
            return False
        try:
            return Config().always_active
        except Exception:
            return True

    lock = None
    while wanted():                                        # another engine (a dashboard window) may hold it
        lock = acquire_engine_lock()
        if lock:
            break
        time.sleep(5)
    if not lock:
        return
    _log("background watcher started")
    cfg = Config()
    stop = threading.Event()
    last_check = [0.0, True]

    def keep_going() -> bool:                              # re-read the setting at most every 2s
        if time.time() - last_check[0] > 2:
            last_check[0], last_check[1] = time.time(), wanted()
        return last_check[1]

    try:
        Watcher(Http(cfg), mode="background").run(stop, keep_going)
    finally:
        STOP_FILE.unlink(missing_ok=True)
        _log("background watcher stopped")
