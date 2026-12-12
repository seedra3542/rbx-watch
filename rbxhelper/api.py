"""HTTP clients for Roblox and Rolimons public APIs (with caching + retry)."""
from __future__ import annotations

import re
import time
from typing import Any

import requests

from .config import Config
from .privacy import is_hidden_status

UA = "RbxHelper/1.0 (local terminal tool)"


class ApiError(Exception):
    def __init__(self, message: str = "", status: int | None = None):
        super().__init__(message)
        self.status = status          # HTTP status when the error came from a response, else None


class AuthRequired(ApiError):
    pass


class NotVisible(ApiError):
    """The data exists but its owner's privacy settings keep it from this account. Never worked around."""


class RateLimited(ApiError):
    """HTTP 429 when the caller asked not to wait."""


class Http:
    """Thin requests wrapper: TTL cache, 429 backoff, CSRF handshake for authed POSTs."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        self._cache: dict[tuple, tuple[float, Any]] = {}
        self._csrf: str | None = None
        self.fresh = False            # --fresh: skip cached responses (new responses still refresh the cache)
        self._last_send = 0.0         # evil-mode pacing: monotonic-ish ts of the last outbound request

    def _evilsafe_headers(self, headers: dict) -> None:
        """While evil mode is on, requests look like a real tab: browser-ish extras merged in."""
        if not getattr(self.cfg, "evil", False):
            return
        from . import hardening
        headers.update(hardening.hardened_headers())

    def _pace(self) -> None:
        """Evil-mode throttle: never let two requests leave less than MIN_GAP_S apart, no
        matter which thread fired them. Normal mode is unchanged (gap 0)."""
        if not getattr(self.cfg, "evil", False):
            return
        from . import hardening
        gap = hardening.pace_request(self._last_send)
        if gap > 0:
            time.sleep(gap)
        self._last_send = time.time()

    def _is_roblox(self, url: str) -> bool:
        host = url.split("/")[2]
        return host == "roblox.com" or host.endswith(".roblox.com")

    @staticmethod
    def _hdr(value: str) -> str:
        """Strip characters http.client rejects in header values (control chars, edge ws).
        Dirty cookies/tokens would otherwise kill every poll with 'Invalid header value'."""
        return re.sub(r"[^\x21-\x7e]", "", str(value)).strip()

    def request(self, method: str, url: str, *, ttl: float = 0, auth: bool = False,
                params: dict | None = None, json: Any = None, wait_on_429: bool = True) -> Any:
        key = (method, url, tuple(sorted((params or {}).items())), repr(json))
        if ttl and not self.fresh and key in self._cache and time.time() - self._cache[key][0] < ttl:
            return self._cache[key][1]

        headers: dict[str, str] = {}
        cookies = None
        # The cookie is only ever attached to *.roblox.com requests.
        if auth and self.cfg.cookie and self._is_roblox(url):
            cookies = {".ROBLOSECURITY": self._hdr(self.cfg.cookie)}
            if method != "GET" and self._csrf:
                headers["x-csrf-token"] = self._hdr(self._csrf)
        if method != "GET" and (json is not None or method == "POST"):
            headers.setdefault("Content-Type", "application/json")
        headers = {k: self._hdr(v) for k, v in headers.items()}   # belt+braces: every custom header
        self._evilsafe_headers(headers)
        self._pace()

        for attempt in range(4):
            try:
                r = self.s.request(method, url, params=params, json=json,
                                   headers=headers, cookies=cookies, timeout=15)
            except requests.RequestException as e:
                raise ApiError(f"network error: {e}") from e

            if r.status_code == 403 and "x-csrf-token" in r.headers and auth:
                self._csrf = r.headers["x-csrf-token"]
                headers["x-csrf-token"] = self._csrf
                continue
            if r.status_code == 429:
                if not wait_on_429:              # pollers skip this round instead of stalling
                    raise RateLimited("rate limited by Roblox")
                time.sleep(1.5 * (attempt + 1))
                continue
            break

        if r.status_code == 401 or (r.status_code == 403 and auth and not self.cfg.cookie):
            raise AuthRequired("this endpoint needs a logged-in cookie — run: cookie")
        if r.status_code == 404:
            raise ApiError("not found", 404)
        if not r.ok:
            try:
                msg = r.json()["errors"][0]["message"]
            except Exception:
                msg = r.text[:120]
            raise ApiError(f"HTTP {r.status_code}: {msg}", r.status_code)
        data = r.json() if r.content else {}
        if ttl:
            self._cache[key] = (time.time(), data)
        return data


    def raw(self, url: str, params: dict | None = None, auth: bool = True) -> tuple[int, str]:
        """Diagnostics only: one GET, returns (status, body text). Never prints the cookie."""
        cookies = {".ROBLOSECURITY": self.cfg.cookie} if (auth and self.cfg.cookie and self._is_roblox(url)) else None
        h: dict[str, str] = {}
        self._evilsafe_headers(h)
        self._pace()
        try:
            r = self.s.get(url, params=params, cookies=cookies, headers=h, timeout=15)
            return r.status_code, r.text
        except requests.RequestException as e:
            return 0, f"network error: {e}"

    def raw_post(self, url: str, body: dict, auth: bool = False) -> tuple[int, str]:
        """Diagnostics only: one POST (plus the CSRF retry), returns (status, body text). Anonymous unless auth=True."""
        cookies = {".ROBLOSECURITY": self.cfg.cookie} if (auth and self.cfg.cookie and self._is_roblox(url)) else None
        headers: dict[str, str] = {}
        self._evilsafe_headers(headers)
        self._pace()
        for _ in range(2):
            try:
                r = self.s.post(url, json=body, cookies=cookies, headers=headers, timeout=15)
            except requests.RequestException as e:
                return 0, f"network error: {e}"
            if r.status_code == 403 and "x-csrf-token" in r.headers and not headers:
                headers["x-csrf-token"] = r.headers["x-csrf-token"]
                continue
            break
        return r.status_code, r.text

    def auth_ticket(self, place_id: int) -> str:
        """One-time launch ticket for the cookie's account (what the website uses to start the client)."""
        if not self.cfg.cookie:
            raise AuthRequired("launching as your account needs a cookie — run: cookie")
        url = "https://auth.roblox.com/v1/authentication-ticket"
        cookies = {".ROBLOSECURITY": self.cfg.cookie}
        headers = {"Referer": f"https://www.roblox.com/games/{place_id}", "Origin": "https://www.roblox.com",
                   "Content-Type": "application/json"}
        self._evilsafe_headers(headers)
        self._pace()
        r = None
        for _ in range(2):
            if self._csrf:
                headers["x-csrf-token"] = self._csrf
            try:
                r = self.s.post(url, headers=headers, cookies=cookies, json={}, timeout=15)
            except requests.RequestException as e:
                raise ApiError(f"network error: {e}") from e
            if r.status_code == 403 and "x-csrf-token" in r.headers:
                self._csrf = r.headers["x-csrf-token"]
                continue
            break
        ticket = r.headers.get("rbx-authentication-ticket") if r is not None else None
        if not ticket:
            raise ApiError(f"couldn't get a launch ticket (HTTP {r.status_code if r is not None else '?'})")
        return ticket

    def get_bytes(self, url: str, ttl: float = 600) -> bytes:
        key = ("BYTES", url)
        if key in self._cache and time.time() - self._cache[key][0] < ttl:
            return self._cache[key][1]
        try:
            r = self.s.get(url, timeout=15)
        except requests.RequestException as e:
            raise ApiError(f"network error: {e}") from e
        if not r.ok:
            raise ApiError(f"HTTP {r.status_code} fetching image")
        self._cache[key] = (time.time(), r.content)
        return r.content


class Roblox:
    def __init__(self, http: Http):
        self.h = http
        self.hidden_friends: dict[int, int] = {}   # uid -> number of -1 placeholders Roblox returned

    # ---- users -------------------------------------------------------
    def resolve_user(self, who: str) -> dict:
        """Accept a username or numeric id; return {id, name, displayName}."""
        who = who.strip().lstrip("@")
        if who.isdigit():
            u = self.h.request("GET", f"https://users.roblox.com/v1/users/{who}", ttl=300)
            return {"id": u["id"], "name": u["name"], "displayName": u["displayName"]}
        d = self.h.request("POST", "https://users.roblox.com/v1/usernames/users", ttl=300,
                           json={"usernames": [who], "excludeBannedUsers": False})
        if not d.get("data"):
            raise ApiError(f"no user named '{who}'")
        u = d["data"][0]
        return {"id": u["id"], "name": u["name"], "displayName": u["displayName"]}

    def me(self) -> dict:
        """The account that owns the cookie."""
        return self.h.request("GET", "https://users.roblox.com/v1/users/authenticated", ttl=600, auth=True)

    def user(self, uid: int) -> dict:
        return self.h.request("GET", f"https://users.roblox.com/v1/users/{uid}", ttl=120)

    def search_users(self, kw: str, limit: int = 10) -> list[dict]:
        d = self.h.request("GET", "https://users.roblox.com/v1/users/search",
                           params={"keyword": kw, "limit": limit}, ttl=60)
        return d.get("data", [])

    def username_history(self, uid: int) -> list[str]:
        try:
            d = self.h.request("GET", f"https://users.roblox.com/v1/users/{uid}/username-history",
                               params={"limit": 25, "sortOrder": "Desc"}, ttl=300)
            return [x["name"] for x in d.get("data", [])]
        except ApiError:
            return []

    def count(self, uid: int, kind: str) -> int | None:
        """None when Roblox didn't return the number — never 0, which would read as a real value."""
        try:
            d = self.h.request("GET", f"https://friends.roblox.com/v1/users/{uid}/{kind}/count", ttl=120)
            return d.get("count")
        except ApiError:
            return None

    def friends(self, uid: int) -> list[dict]:
        """The friend list exactly as Roblox shows it to this account (needs a cookie).

        One request. A private list raises NotVisible; no alternate endpoints are tried.
        """
        try:
            fr = self.h.request("GET", f"https://friends.roblox.com/v1/users/{uid}/friends",
                                ttl=120, auth=True).get("data", [])
        except AuthRequired:
            raise
        except ApiError as e:
            if is_hidden_status(e.status):
                raise NotVisible(f"Roblox refused that friend list (HTTP {e.status})", e.status) from e
            raise
        # Roblox returns id -1 placeholders for friends it won't identify to you; they aren't real accounts.
        self.hidden_friends[uid] = sum(1 for f in fr if f.get("id", 0) <= 0)
        fr = [f for f in fr if f.get("id", 0) > 0]
        # The authed endpoint may return bare ids; fill in names where missing.
        missing = [f["id"] for f in fr if not f.get("name")]
        if missing:
            info = self.users_by_ids(missing)
            for f in fr:
                u = info.get(f["id"])
                if u:
                    f["name"], f["displayName"] = u["name"], u["displayName"]
                if not f.get("name"):
                    f["name"] = f"<{f['id']}>"
                if not f.get("displayName"):
                    f["displayName"] = f["name"]
        return fr

    def follow_list(self, uid: int, kind: str = "followings", limit: int = 100) -> list[dict]:
        """kind: followings | followers. These lists are public even when the friend list is hidden."""
        d = self.h.request("GET", f"https://friends.roblox.com/v1/users/{uid}/{kind}",
                           params={"limit": limit, "sortOrder": "Desc"}, ttl=120, auth=True)
        ids = [x["id"] for x in d.get("data", []) if x.get("id", 0) > 0]
        info = self.users_by_ids(ids) if ids else {}
        return [{"id": i, "name": info.get(i, {}).get("name", f"<{i}>"),
                 "displayName": info.get(i, {}).get("displayName", "")} for i in ids]

    def users_by_ids(self, ids: list[int]) -> dict[int, dict]:
        out: dict[int, dict] = {}
        for i in range(0, len(ids), 100):
            d = self.h.request("POST", "https://users.roblox.com/v1/users", ttl=300,
                               json={"userIds": ids[i:i + 100], "excludeBannedUsers": False})
            for u in d.get("data", []):
                out[u["id"]] = u
        return out

    def presence(self, ids: list[int]) -> dict[int, dict]:
        """Batched presence lookup. Requires a cookie."""
        out: dict[int, dict] = {}
        for i in range(0, len(ids), 50):
            chunk = ids[i:i + 50]
            d = self.h.request("POST", "https://presence.roblox.com/v1/presence/users",
                               auth=True, json={"userIds": chunk})
            for p in d.get("userPresences", []):
                out[p["userId"]] = p
        return out

    def games_info(self, place_ids: list[int]) -> list[dict]:
        """Real game names/details for a batch of root place ids (games API)."""
        if not place_ids:
            return []
        uniq = list(dict.fromkeys(place_ids))[:100]        # endpoint caps at 100
        d = self.h.request("POST", "https://games.roblox.com/v1/games/multiget-place-details",
                           auth=True, json={"placeIds": uniq}) or []
        return d if isinstance(d, list) else []

    # ---- avatar / profile extras --------------------------------------
    def thumbnail(self, uid: int, kind: str = "avatar-headshot", size: str = "150x150") -> bytes | None:
        """Download a user's avatar image (PNG bytes). kind: avatar-headshot | avatar-bust | avatar."""
        for _ in range(5):
            d = self.h.request("GET", f"https://thumbnails.roblox.com/v1/users/{kind}",
                               params={"userIds": uid, "size": size, "format": "Png", "isCircular": "false"})
            it = (d.get("data") or [{}])[0]
            if it.get("state") == "Completed" and it.get("imageUrl"):
                return self.h.get_bytes(it["imageUrl"])
            if it.get("state") in ("Blocked", "Error"):
                return None
            time.sleep(0.6)  # 'Pending' — Roblox is still rendering it
        return None

    def avatar(self, uid: int) -> dict:
        return self.h.request("GET", f"https://avatar.roblox.com/v1/users/{uid}/avatar", ttl=120)

    def roblox_badges(self, uid: int) -> list[dict]:
        return self.h.request("GET", f"https://accountinformation.roblox.com/v1/users/{uid}/roblox-badges",
                              ttl=300) or []

    def user_games(self, uid: int) -> list[dict]:
        d = self.h.request("GET", f"https://games.roblox.com/v2/users/{uid}/games",
                           params={"limit": 25, "sortOrder": "Desc"}, ttl=120)
        return d.get("data", [])

    def favorite_games(self, uid: int) -> list[dict]:
        d = self.h.request("GET", f"https://games.roblox.com/v2/users/{uid}/favorite/games",
                           params={"limit": 25, "sortOrder": "Desc"}, ttl=120)
        return d.get("data", [])

    # ---- catalog -------------------------------------------------------
    def asset_details(self, asset_id: int) -> dict:
        return self.h.request("GET", f"https://economy.roblox.com/v2/assets/{asset_id}/details", ttl=120)

    def search_catalog(self, kw: str, limit: int = 10) -> list[dict]:
        d = self.h.request("GET", "https://catalog.roblox.com/v1/search/items/details",
                           params={"Keyword": kw, "Limit": limit}, ttl=60)
        return d.get("data", [])

    # ---- groups ------------------------------------------------------
    def role_users(self, gid: int, role_id: int, limit: int = 10) -> list[dict]:
        d = self.h.request("GET", f"https://groups.roblox.com/v1/groups/{gid}/roles/{role_id}/users",
                           params={"limit": limit, "sortOrder": "Desc"}, ttl=120)
        return d.get("data", [])

    def user_groups(self, uid: int) -> list[dict]:
        d = self.h.request("GET", f"https://groups.roblox.com/v2/users/{uid}/groups/roles", ttl=120)
        return d.get("data", [])

    def search_groups(self, kw: str, limit: int = 10) -> list[dict]:
        d = self.h.request("GET", "https://groups.roblox.com/v1/groups/search",
                           params={"keyword": kw, "limit": limit}, ttl=60)
        return d.get("data", [])

    def group(self, gid: int) -> dict:
        return self.h.request("GET", f"https://groups.roblox.com/v1/groups/{gid}", ttl=120)

    def group_roles(self, gid: int) -> list[dict]:
        d = self.h.request("GET", f"https://groups.roblox.com/v1/groups/{gid}/roles", ttl=120)
        return d.get("roles", [])

    def group_games(self, gid: int) -> list[dict]:
        d = self.h.request("GET", f"https://games.roblox.com/v2/groups/{gid}/games",
                           params={"limit": 10, "sortOrder": "Desc"}, ttl=120)
        return d.get("data", [])

    # ---- games -------------------------------------------------------
    def universe_of_place(self, place_id: int) -> int:
        d = self.h.request("GET", f"https://apis.roblox.com/universes/v1/places/{place_id}/universe", ttl=600)
        if not d.get("universeId"):
            raise ApiError("could not resolve that place id")
        return d["universeId"]

    def game(self, universe_id: int) -> dict:
        d = self.h.request("GET", "https://games.roblox.com/v1/games",
                           params={"universeIds": universe_id}, ttl=60)
        if not d.get("data"):
            raise ApiError("game not found")
        return d["data"][0]

    def votes(self, universe_id: int) -> dict:
        d = self.h.request("GET", "https://games.roblox.com/v1/games/votes",
                           params={"universeIds": universe_id}, ttl=60)
        return (d.get("data") or [{}])[0]

    def search_games(self, kw: str) -> list[dict]:
        d = self.h.request("GET", "https://apis.roblox.com/search-api/omni-search",
                           params={"searchQuery": kw, "sessionId": "rbxhelper", "pageType": "all"}, ttl=60)
        out = []
        for grp in d.get("searchResults", []):
            if grp.get("contentGroupType") == "Game":
                out.extend(grp.get("contents", []))
        return out

    def server_pages(self, place_id: int, pages: int = 2, sort: str = "Desc",
                     exclude_full: bool = True) -> list[dict]:
        out, cursor = [], ""
        for _ in range(pages):
            d = self.h.request("GET", f"https://games.roblox.com/v1/games/{place_id}/servers/Public",
                               params={"limit": 100, "sortOrder": sort, "cursor": cursor,
                                       "excludeFullGames": "true" if exclude_full else "false"}, ttl=45)
            out.extend(d.get("data", []))
            cursor = d.get("nextPageCursor") or ""
            if not cursor:
                break
        return out

    def servers(self, place_id: int, limit: int = 25) -> list[dict]:
        d = self.h.request("GET", f"https://games.roblox.com/v1/games/{place_id}/servers/Public",
                           params={"limit": limit, "sortOrder": "Desc"}, ttl=20)
        return d.get("data", [])

    # ---- inventory / badges -----------------------------------------
    def collectibles(self, uid: int) -> list[dict]:
        out, cursor = [], ""
        for _ in range(10):
            d = self.h.request("GET", f"https://inventory.roblox.com/v1/users/{uid}/assets/collectibles",
                               params={"limit": 100, "cursor": cursor, "sortOrder": "Asc"}, ttl=120)
            out.extend(d.get("data", []))
            cursor = d.get("nextPageCursor") or ""
            if not cursor:
                break
        return out

    def badge_dates(self, uid: int, badge_ids: list[int]) -> dict[int, str]:
        if not badge_ids:
            return {}
        d = self.h.request("GET", f"https://badges.roblox.com/v1/users/{uid}/badges/awarded-dates",
                           params={"badgeIds": ",".join(map(str, badge_ids))}, ttl=120, auth=True)
        return {x["badgeId"]: x["awardedDate"] for x in d.get("data", [])}

    def badges(self, uid: int, limit: int = 25) -> list[dict]:
        d = self.h.request("GET", f"https://badges.roblox.com/v1/users/{uid}/badges",
                           params={"limit": limit, "sortOrder": "Desc"}, ttl=120, auth=True)
        return d.get("data", [])


class Rolimons:
    DEMAND = {-1: "Unassigned", 0: "Terrible", 1: "Low", 2: "Normal", 3: "High", 4: "Amazing"}
    TREND = {-1: "Unassigned", 0: "Lowering", 1: "Unstable", 2: "Stable", 3: "Raising", 4: "Fluctuating"}

    def __init__(self, http: Http):
        self.h = http

    def items(self) -> dict[int, dict]:
        d = self.h.request("GET", "https://api.rolimons.com/items/v1/itemdetails", ttl=300)
        out = {}
        for k, v in d.get("items", {}).items():
            name, acr, rap, value, default, demand, trend, projected, hyped, rare = v[:10]
            out[int(k)] = {
                "id": int(k), "name": name, "acronym": acr or "", "rap": rap,
                "value": value if value != -1 else None, "default": default,
                "demand": self.DEMAND.get(demand, "?"), "trend": self.TREND.get(trend, "?"),
                "projected": projected == 1, "hyped": hyped == 1, "rare": rare == 1,
            }
        return out

    def player(self, uid: int) -> dict:
        return self.h.request("GET", f"https://api.rolimons.com/players/v1/playerinfo/{uid}", ttl=120)

    def find_item(self, query: str) -> list[dict]:
        items = self.items()
        q = query.strip().lower()
        if q.isdigit() and int(q) in items:
            return [items[int(q)]]
        exact = [i for i in items.values() if i["acronym"].lower() == q or i["name"].lower() == q]
        if exact:
            return exact
        return [i for i in items.values() if q in i["name"].lower()][:15]
