"""Reading Roblox's visibility settings without working around them.

Pure functions over what Roblox actually returned. A hidden or missing field stays None /
"not returned": nothing is guessed, and no other endpoint is tried to get at it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Observed (`debug` on one account, build-independent HTTP behaviour): the friends endpoints answer 403
# with the message "The target user is invalid or does not exist" while friends/count answers 200 and
# the signed-in account is a friend of that user. So 403 means "not returned to this account"; the
# response does not say why, and nothing here claims a cause.
HIDDEN_STATUSES = (403,)

_STATES = {0: "offline", 1: "online", 2: "in_game", 3: "in_studio"}


def is_hidden_status(status: int | None) -> bool:
    return status in HIDDEN_STATUSES


@dataclass(frozen=True)
class PresenceView:
    state: str                    # offline | online | in_game | in_studio | unknown
    location: str | None          # lastLocation exactly as returned (None when empty)
    place_id: int | None          # rootPlaceId, else placeId, as returned
    server_id: str | None         # gameId as returned; None when Roblox did not include one
    last_online: str | None

    @property
    def server_hidden(self) -> bool:
        """In a game, but no server id came back. The response doesn't say why."""
        return self.state == "in_game" and not self.server_id


def describe_presence(p: dict | None) -> PresenceView:
    if not p:
        return PresenceView("unknown", None, None, None, None)
    return PresenceView(
        state=_STATES.get(p.get("userPresenceType"), "unknown"),
        location=p.get("lastLocation") or None,
        place_id=p.get("rootPlaceId") or p.get("placeId") or None,
        server_id=p.get("gameId") or None,
        last_online=p.get("lastOnline") or None,
    )


def summarize_public_servers(servers: list[dict]) -> dict:
    """Counts from a public-server listing: how many servers it shows and how many players are in them."""
    rows = [s for s in servers if isinstance(s, dict)]
    return {"servers": len(rows), "players": sum(int(s.get("playing") or 0) for s in rows)}


def shown(value: Any, missing: str = "n/a") -> str:
    """Display a value that may be None because Roblox did not return it (never shown as 0)."""
    if value is None:
        return missing
    return f"{value:,}" if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)
