"""Evil-mode hardening: conservative request pacing and hygiene so the account's traffic
pattern reads as a cautious person, not a poller.

Pure decision makers live here (testable without I/O); callers do the applying:
- `apply(cfg)` mutates a Config-like object and returns the human-readable changes it made.
- `leak_lines`/`scrub_history` remove anything containing the session token from the REPL
  history file, because prompt histories are plaintext and tokens must not rest there.
- `hardened_headers` are added to every request while evil mode is on.
Values are app policy, not build-dependent game data.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

MIN_POLL_S = 10            # watchers may not poll faster than this in evil mode
DEFAULT_POLL_S = 10        # poll interval substituted when the saved one is too hot
MIN_GAP_S = 0.75           # minimum spacing between two outgoing API requests (any thread)
PROFILE_MAX_AGE_H = 12     # throwaway browser profiles older than this get purged on next useUA_MARK = "+hardened"      # appended to our User-Agent while evil mode is on
FORCE_DEPTH = "light"      # deep watches fan out ~10 checks per player per poll — too hot
BOT_ALERTS_OFF = ("online", "game", "studio")   # instant-join toasts reward sitting on presence


@dataclass
class Report:
    """What apply() changed, so the command can print each line honestly."""
    changes: list[str]

    def say(self, text: str) -> None:
        self.changes.append(text)


def clamp_poll(seconds: int) -> int:
    """Evil-mode floor for the watcher poll interval; politely capped at 15 min."""
    return max(MIN_POLL_S, min(900, int(seconds)))


def apply(cfg) -> Report:
    """Bring a Config in line with evil-mode limits and report every change (pure aside from
    mutating the fields of the object handed in)."""
    rep = Report([])
    if int(getattr(cfg, "poll", MIN_POLL_S)) < MIN_POLL_S:
        cfg.poll = DEFAULT_POLL_S
        rep.say(f"watch poll set to {DEFAULT_POLL_S}s (evil floor {MIN_POLL_S}s)")
    if getattr(cfg, "watch_depth", FORCE_DEPTH) != FORCE_DEPTH:
        cfg.watch_depth = FORCE_DEPTH
        rep.say("watch depth → light (full-depth re-checks every poll are a bot-shaped spike)")
    notify = getattr(cfg, "notify", None)
    if isinstance(notify, dict):
        for key in BOT_ALERTS_OFF:
            if notify.get(key):
                notify[key] = False
                rep.say(f"'{key}' toast off (live-presence alerts make the watcher read constantly)")
    return rep


# ------------------------------------------------------------------ history hygiene
_ESCAPES = re.compile(r"\\x([0-9a-fA-F]{2})")


def unescape_line(line: str) -> str:
    """prompt_toolkit FileHistory stores quotes as \\xNN escapes; undo that so token
    comparison works on the pasted form."""
    return _ESCAPES.sub(lambda m: chr(int(m.group(1), 16)), line)


def leak_lines(history_text: str, token: str) -> list[int]:
    """1-based numbers of history lines that contain `token` (raw or escaped form). Empty
    token -> nothing leaks."""
    if not token:
        return []
    hits = []
    for i, line in enumerate(history_text.splitlines(), 1):
        if token in line or token in unescape_line(line):
            hits.append(i)
    return hits


def scrub_history(path: Path, token: str) -> int:
    """Rewrite the history file without any line mentioning `token`. Returns how many lines
    went away; the file stays byte-for-byte alone when nothing matched. Creates nothing."""
    try:
        text = path.read_text("utf-8")
    except OSError:
        return 0
    drops = set(leak_lines(text, token))
    if not drops:
        return 0
    kept = [ln for i, ln in enumerate(text.splitlines(), 1) if i not in drops]
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text("\n".join(kept) + ("\n" if kept else ""), "utf-8")
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        return 0
    return len(drops)


# ------------------------------------------------------------------ request appearance
def hardened_headers(base: dict | None = None) -> dict[str, str]:
    """Header additions that make our requests read like a normal logged-in browser tab
    rather than a bare library call."""
    out = dict(base or {})
    out.setdefault("Accept-Language", "en-US,en;q=0.9")
    out.setdefault("Referer", "https://www.roblox.com/")
    return out


def pace_request(last_ts: float, now: float | None = None, enabled: bool = True) -> float:
    """Seconds to wait before the next request so two calls are never closer than MIN_GAP_S.
    0.0 when sleeping isn't wanted. Pure."""
    if not enabled:
        return 0.0
    now = time.time() if now is None else now
    return max(0.0, last_ts + MIN_GAP_S - now)
