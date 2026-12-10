"""Keeps *your* friend list available for autofill: cached on disk, refreshed in the
background, and retried after failures so autofill never silently disappears."""
from __future__ import annotations

import threading
import time


class FriendBook:
    STALE = 600   # seconds before a successful list is refreshed
    RETRY = 8     # minimum seconds between attempts (so a failure retries soon, but doesn't hammer)

    def __init__(self, ctx):
        self.ctx = ctx
        self._lock = threading.Lock()
        self._busy = False
        self._last_try = 0.0
        self._last_ok = 0.0
        self.error = ""
        ctx.friend_names = list(ctx.cfg.friend_cache)  # instant autofill from last session

    def ensure(self, force: bool = False) -> None:
        """Cheap to call often (e.g. on every completion). Starts a refresh if one is needed."""
        cfg = self.ctx.cfg
        if cfg.autofill == "recent" or not cfg.cookie:
            return
        now = time.time()
        fresh = bool(self._last_ok) and now - self._last_ok < self.STALE
        if not force and (fresh or now - self._last_try < self.RETRY):
            return
        with self._lock:
            if self._busy:
                return
            self._busy = True
            self._last_try = now
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self) -> None:
        ctx = self.ctx
        try:
            me = ctx.rbx.me()
            names = sorted((f["name"] for f in ctx.rbx.friends(me["id"]) if f.get("name")), key=str.lower)
            if names:
                ctx.friend_names = names
                ctx.cfg.friend_cache = names
                ctx.cfg.save()
                self._last_ok = time.time()
            self.error = ""
        except Exception as e:  # never let the loader thread die silently; remember why
            self.error = str(e)[:70] or type(e).__name__
        finally:
            self._busy = False
