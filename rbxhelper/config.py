"""Persistent local config (stored in your home folder, never sent anywhere but roblox.com)."""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import secure

CONFIG_DIR = Path.home() / ".rbxhelper"
CONFIG_FILE = CONFIG_DIR / "config.json"
HISTORY_FILE = CONFIG_DIR / "history.txt"

# Which watchlist events raise a desktop notification (master switch: "enabled").
DEFAULT_NOTIFY = {"enabled": True, "online": True, "offline": False, "game": True, "leave": False,
                  "badge": True, "limited": True, "name": True, "avatar": False, "bio": False,
                  "groups": True, "social": False, "status": True, "favorites": False,
                  "creations": True, "together": True, "studio": True}


class Config:
    def __init__(self):
        self.cookie: str = os.environ.get("ROBLOX_COOKIE", "")
        self._cookie_from_env = bool(self.cookie)  # env-var cookies are never written to disk
        self._cookie_enc: str = ""                 # encrypted copy as stored on disk
        self.cookie_error: str = ""                # set if the saved cookie couldn't be decrypted
        self.recent_users: list[str] = []
        self.autofill: str = "recent"  # recent | friends | all
        self.friend_cache: list[str] = []
        self.trading: bool = True              # master switch for trading commands/data/notifications
        self.disabled: list[str] = []          # individually disabled commands
        self.notify: dict = dict(DEFAULT_NOTIFY)
        self.poll: int = 15                    # watch polling interval (seconds) — every check runs each poll
        self.always_active: bool = False       # run the watcher in the background from Windows login
        self.watch_depth: str = "light"        # light = presence only (1 batched request/poll); full = every deep check
        self.evil: bool = False                # red/grey evil mode + upgraded command variants
        self.quiet_hours: str = ""             # "HH:MM-HH:MM": no desktop toasts in that window ("" = off)
        self.sound: str = "beep"               # multi-watch alert: beep | off | path to a .wav
        self._load()

    def _load(self):
        if CONFIG_FILE.exists():
            try:
                d = json.loads(CONFIG_FILE.read_text("utf-8"))
                self._cookie_enc = d.get("cookie_enc", "")
                legacy_plain = d.get("cookie", "")
                if not self._cookie_from_env:
                    if self._cookie_enc and secure.AVAILABLE:
                        try:
                            self.cookie = secure.unprotect(self._cookie_enc)
                        except (OSError, ValueError):
                            self.cookie_error = ("saved cookie can't be decrypted on this Windows account — "
                                                 "run `cookie` to enter it again")
                    elif legacy_plain:
                        self.cookie = legacy_plain
                self.recent_users = d.get("recent_users", [])
                self.autofill = d.get("autofill", "recent")
                self.friend_cache = d.get("friend_cache", [])
                self.trading = d.get("trading", True)
                self.disabled = d.get("disabled", [])
                self.notify = {**DEFAULT_NOTIFY, **d.get("notify", {})}
                self.poll = int(d.get("poll", 15))
                self.always_active = bool(d.get("always_active", False))
                self.watch_depth = d.get("watch_depth") if d.get("watch_depth") in ("light", "full") else "light"
                self.evil = bool(d.get("evil", False))
                self.quiet_hours = d.get("quiet_hours") if isinstance(d.get("quiet_hours"), str) else ""
                self.sound = d.get("sound") if isinstance(d.get("sound"), str) and d.get("sound") else "beep"
                if legacy_plain and secure.AVAILABLE:
                    self.save()                    # migrate: replace the plain-text cookie with the encrypted one
            except Exception:
                pass

    def set_cookie(self, value: str) -> None:
        """Set (or clear, with '') the cookie typed by the user; it will be stored encrypted."""
        self.cookie = value
        self._cookie_from_env = False
        self.cookie_error = ""
        self._cookie_enc = ""

    def _cookie_fields(self) -> dict:
        if self._cookie_from_env:                  # keep whatever was saved before; never persist the env var
            return {"cookie_enc": self._cookie_enc} if self._cookie_enc else {}
        if not self.cookie:
            return {}
        if secure.AVAILABLE:
            if not self._cookie_enc:
                self._cookie_enc = secure.protect(self.cookie)
            return {"cookie_enc": self._cookie_enc}
        return {"cookie": self.cookie}             # non-Windows: no DPAPI available

    def save(self):
        CONFIG_DIR.mkdir(exist_ok=True)
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(
            {**self._cookie_fields(), "recent_users": self.recent_users[-50:],
             "autofill": self.autofill, "friend_cache": self.friend_cache,
             "trading": self.trading, "disabled": self.disabled, "notify": self.notify,
             "poll": self.poll, "always_active": self.always_active,
             "watch_depth": self.watch_depth, "evil": self.evil, "quiet_hours": self.quiet_hours,
             "sound": self.sound}), "utf-8")
        os.replace(tmp, CONFIG_FILE)               # atomic, so the dashboard never reads a half-written file

    def remember_user(self, name: str):
        if name in self.recent_users:
            self.recent_users.remove(name)
        self.recent_users.append(name)
        self.save()
