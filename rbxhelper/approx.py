"""Approximate friends for a Roblox account.

Roblox hides a player's friend list, but followers and followings stay public. This module
builds a candidate pool from those public lists and checks candidates against their own
friend lists where Roblox shows them. Verification is the only thing that turns a guess into a
confirmed friendship, and it only happens when the candidate's friend list is visible to this
account (needs a cookie, and the candidate must not hide it).

Pure functions (pool building, verdicts) take plain sets and dicts so they can be checked
without the network. The walks go through the shared Http client (cache, retries, cookie rules).
"""
from __future__ import annotations

from dataclasses import dataclass

from .api import ApiError, AuthRequired, Http
from .privacy import is_hidden_status

PAGE = 100          # Roblox page size (the follower, following and friend endpoints)
MAX_PAGES = 300     # bound per list: at most 30,000 entries
VERIFY_CAP = 150    # most candidates whose friend list is checked per run (each is one or more requests)

BASIS_MUTUAL = "mutual follow"
BASIS_FOLLOWING = "you follow them"   # target follows them, they don't follow back
BASIS_FOLLOWER = "follows target"     # they follow the target, target doesn't follow back

VERDICT_CONFIRMED = "confirmed"       # candidate's visible friend list contains the target
VERDICT_NOT_FRIEND = "not friend"     # candidate's full friend list was read and the target isn't in it
VERDICT_UNVERIFIED = "unverified"     # friend list hidden, unavailable, unread, or never checked


@dataclass(frozen=True)
class IdWalk:
    ids: frozenset[int]
    complete: bool    # True only when every page was read to the end
    refused: bool     # Roblox refused the list (HTTP 403)


def build_pool(followers: set[int], followings: set[int]) -> list[tuple[int, str]]:
    """Candidate ids with the reason they are in the pool, mutual follows first.

    Order is deterministic: mutual, then followings-only, then followers-only, each sorted by id.
    """
    mutual = followers & followings
    following_only = followings - followers
    follower_only = followers - followings
    pool = [(i, BASIS_MUTUAL) for i in sorted(mutual)]
    pool += [(i, BASIS_FOLLOWING) for i in sorted(following_only)]
    pool += [(i, BASIS_FOLLOWER) for i in sorted(follower_only)]
    return pool


def verdict(candidate_friend_ids: frozenset[int] | None, complete: bool, target_id: int) -> str:
    """What a candidate's friend list says about the target.

    candidate_friend_ids is None when the list was refused or not read at all.
    A missing target in a partial list proves nothing, so it stays unverified.
    """
    if candidate_friend_ids is None:
        return VERDICT_UNVERIFIED
    if target_id in candidate_friend_ids:
        return VERDICT_CONFIRMED
    return VERDICT_NOT_FRIEND if complete else VERDICT_UNVERIFIED


def walk_ids(http: Http, uid: int, kind: str) -> IdWalk:
    """Read one public list (followers | followings) to the end, keeping ids only.

    Roblox returns ids here; names are resolved separately for the rows that get shown.
    """
    if kind not in ("followers", "followings"):
        raise ValueError(f"unknown follow list: {kind}")
    return _walk(http, uid, kind, auth=True)


def friend_ids(http: Http, uid: int) -> tuple[frozenset[int] | None, bool]:
    """Ids in a user's friend list, plus whether the read reached the end.

    Returns (None, False) when Roblox refuses the list. AuthRequired is raised so the caller can
    stop verifying when there is no cookie.
    """
    walk = _walk(http, uid, "friends", auth=True)
    if walk.refused:
        return None, False
    return walk.ids, walk.complete


def _walk(http: Http, uid: int, kind: str, auth: bool) -> IdWalk:
    ids: set[int] = set()
    cursor = ""
    try:
        for _ in range(MAX_PAGES):
            params: dict = {"limit": PAGE, "sortOrder": "Asc"}
            if cursor:
                params["cursor"] = cursor
            page = http.request("GET", f"https://friends.roblox.com/v1/users/{uid}/{kind}",
                                params=params, ttl=120, auth=auth)
            for row in page.get("data", []):
                rid = row.get("id", 0)
                if rid > 0:
                    ids.add(rid)
            cursor = page.get("nextPageCursor") or ""
            if not cursor:
                return IdWalk(frozenset(ids), complete=True, refused=False)
        return IdWalk(frozenset(ids), complete=False, refused=False)
    except AuthRequired:
        raise
    except ApiError as e:
        if is_hidden_status(e.status):
            return IdWalk(frozenset(), complete=False, refused=True)
        raise
