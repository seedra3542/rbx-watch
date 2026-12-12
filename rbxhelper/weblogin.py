"""Browser session login: launches a Chromium-family browser with a throwaway profile and
injects the .ROBLOSECURITY cookie over the DevTools websocket, then navigates to roblox.com —
a browser window that is logged in as the account, without touching the user's real profile.

Pure pieces (`extract_roblosecurity`, the websocket framer) are module-level functions so they
can be tested without a browser or network. Nothing here talks to Roblox.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from .api import ApiError

COOKIE_NAME = ".ROBLOSECURITY"
HOME_URL = "https://www.roblox.com/home"
DEBUG_TIMEOUT_S = 20          # how long to wait for the browser's debug port to answer


# ------------------------------------------------------------------ cookie parsing
def extract_roblosecurity(raw: str) -> str:
    """Pull the .ROBLOSECURITY token out of pasted text. Accepts a bare token, a `KEY=value`
    pair (quoted or not, case-insensitive label) or a devtools cookie-table row that happens
    to carry the label. '' when nothing token-like is found — the caller verifies it live."""
    text = raw.strip()
    if not text:
        return ""
    m = re.search(r"(?i)roblosecurity[\"']?\s*[:=]\s*", text)
    if m:
        tok = re.match(r"[\"']?([^\"'\s,;.]+)", text[m.end():])
        if tok:
            return tok.group(1)
    # fall back: the longest unbroken blob, real tokens are hundreds of chars
    words = re.findall(r"[^\"'\s,;.]+", text)
    cand: list[str] = []
    for w in words:
        if len(w) >= 80:
            cand.append(w)
            tail = w.rsplit("=", 1)[-1]      # a stuck-on "key=" prefix isn't part of the token
            if len(tail) >= 80:
                cand.append(tail)
    return max(cand, key=len) if cand else ""


# ------------------------------------------------------------------ websocket framing (RFC 6455 subset)
class Incomplete(Exception):
    """parse_frame needs more bytes than it got."""


def encode_frame(opcode: int, payload: bytes, mask: bytes) -> bytes:
    """One masked client frame: FIN|opcode header, masked length, mask, XORed payload."""
    if len(mask) != 4:
        raise ValueError("websocket masks are 4 bytes")
    first = 0x80 | opcode                             # FIN set, no fragmentation
    n = len(payload)
    if n < 126:
        header = bytes((first, 0x80 | n))
    elif n < 1 << 16:
        header = bytes((first, 0x80 | 126)) + struct.pack(">H", n)
    else:
        header = bytes((first, 0x80 | 127)) + struct.pack(">Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return header + mask + masked


def parse_frame(data: bytes) -> tuple[int, bytes, int]:
    """Decode one frame from the front of `data`: (opcode, unmasked payload, bytes consumed).
    Raises Incomplete when `data` doesn't hold the whole frame yet."""
    if len(data) < 2:
        raise Incomplete
    opcode = data[0] & 0x0F
    masked = bool(data[1] & 0x80)
    ln = data[1] & 0x7F
    off = 2
    if ln == 126:
        if len(data) < 4:
            raise Incomplete
        ln = struct.unpack(">H", data[2:4])[0]
        off = 4
    elif ln == 127:
        if len(data) < 10:
            raise Incomplete
        ln = struct.unpack(">Q", data[2:10])[0]
        off = 10
    if masked:
        if len(data) < off + 4 + ln:
            raise Incomplete
        mask = data[off:off + 4]
        off += 4
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(data[off:off + ln]))
    else:
        if len(data) < off + ln:
            raise Incomplete
        payload = data[off:off + ln]
    return opcode, payload, off + ln


class DevTools:
    """Minimal CDP websocket client: connect, `call(method, params) -> result`, close."""

    def __init__(self, ws_url: str, timeout: float = DEBUG_TIMEOUT_S):
        m = re.match(r"^ws://([^:/\s]+):(\d+)(/\S*)$", ws_url)
        if not m:
            raise ApiError(f"the debugger gave an unusable url: {ws_url}")
        host, port, path = m.group(1), int(m.group(2)), m.group(3)
        self.timeout = timeout
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((
            f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ApiError("the browser dropped the debugger handshake")
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ApiError("the browser refused the debugger websocket upgrade")
        self.buf = rest
        self.seq = 0

    def call(self, method: str, params: dict | None = None) -> dict:
        self.seq += 1
        sid = self.seq
        self._send(1, json.dumps({"id": sid, "method": method, "params": params or {}}).encode("utf-8"))
        return self._wait_result(sid, method)

    def _send(self, opcode: int, payload: bytes) -> None:
        self.sock.sendall(encode_frame(opcode, payload, os.urandom(4)))

    def _wait_result(self, sid: int, method: str) -> dict:
        deadline = time.time() + self.timeout
        while True:
            while True:                                   # drain every complete frame already buffered
                try:
                    op, payload, used = parse_frame(self.buf)
                except Incomplete:
                    break
                self.buf = self.buf[used:]
                if op == 1:                               # text
                    try:
                        msg = json.loads(payload.decode("utf-8"))
                    except ValueError:
                        continue
                    if msg.get("id") == sid:
                        if "error" in msg:
                            raise ApiError(f"{method}: {msg['error'].get('message', 'debugger error')}")
                        return msg.get("result", {})
                elif op == 8:                             # close
                    raise ApiError(f"{method}: the browser closed the debugger session")
                elif op == 9:                             # ping → pong
                    self._send(10, payload)
            remaining = deadline - time.time()
            if remaining <= 0:
                raise ApiError(f"{method}: the browser's debugger stopped answering")
            self.sock.settimeout(min(remaining, 1.0))
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                continue
            except OSError as e:
                raise ApiError(f"{method}: debugger connection lost ({e})") from e
            if not chunk:
                raise ApiError(f"{method}: the debugger connection closed")
            self.buf += chunk

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


# ------------------------------------------------------------------ browser plumbing
def _browser_candidates() -> list[str]:
    pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", pf)
    la = os.environ.get("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local"))
    return [pf + r"\Google\Chrome\Application\chrome.exe",
            pf86 + r"\Google\Chrome\Application\chrome.exe",
            la + r"\Google\Chrome\Application\chrome.exe",
            pf + r"\Microsoft\Edge\Application\msedge.exe",
            pf86 + r"\Microsoft\Edge\Application\msedge.exe",
            la + r"\Microsoft\Edge\Application\msedge.exe",
            pf + r"\BraveSoftware\Brave-Browser\Application\brave.exe",
            pf86 + r"\BraveSoftware\Brave-Browser\Application\brave.exe"]


def find_browser() -> str:
    for p in _browser_candidates():
        if os.path.isfile(p):
            return p
    raise ApiError("no Chrome, Edge or Brave found in its usual install locations")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _cleanup_old_profiles(max_age_s: float | None = None) -> None:
    """Remove throwaway profiles left over from login windows closed a while ago
    (evil mode tightens the window: less residue on disk)."""
    if max_age_s is None:
        from . import hardening
        max_age_s = hardening.PROFILE_MAX_AGE_H * 3600
    base = tempfile.gettempdir()
    cutoff = time.time() - max_age_s
    try:
        names = os.listdir(base)
    except OSError:
        return
    for name in names:
        if name.startswith("rbxhelper-login-"):
            p = os.path.join(base, name)
            try:
                if os.path.getmtime(p) < cutoff:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass


def _debug_ready(port: int) -> None:
    deadline = time.time() + DEBUG_TIMEOUT_S
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
                json.load(r)
                return
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(0.3)
    raise ApiError(f"the browser's debug port {port} never answered (its startup may be blocked)")


def _new_tab(port: int) -> str:
    """Open a blank tab via the HTTP side of CDP; newer Chromium wants PUT here."""
    last: Exception | None = None
    for method in ("PUT", "GET"):
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?about:blank", method=method)
            with urllib.request.urlopen(req, timeout=5) as r:
                info = json.load(r)
            ws = info.get("webSocketDebuggerUrl")
            if not ws:
                raise ApiError("the browser didn't return a debugger url for the new tab")
            return ws
        except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError) as e:
            last = e
    raise ApiError(f"couldn't open a debuggable tab: {last}")


def open_logged_in(cookie_value: str, url: str = HOME_URL) -> dict:
    """Launch a throwaway-profile browser, inject the cookie, land on `url`, and detach.
    The window stays open on purpose — closing the socket only stops controlling it."""
    if not cookie_value:
        raise ApiError("no cookie to inject")
    exe = find_browser()
    _cleanup_old_profiles()
    profile = tempfile.mkdtemp(prefix="rbxhelper-login-")
    port = free_port()
    try:
        proc = subprocess.Popen(
            [exe, f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
             "--no-first-run", "--no-default-browser-check", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        shutil.rmtree(profile, True)
        raise ApiError(f"couldn't start {os.path.basename(exe)}: {e}")
    try:
        _debug_ready(port)
        ws = DevTools(_new_tab(port))
        try:
            ws.call("Network.enable")
            set = ws.call("Network.setCookie", {
                "name": COOKIE_NAME, "value": cookie_value, "domain": ".roblox.com",
                "path": "/", "secure": True, "httpOnly": True})
            if not set.get("success"):
                raise ApiError("the browser refused to set the session cookie")
            ws.call("Page.enable")
            ws.call("Page.navigate", {"url": url})
        finally:
            ws.close()
    except ApiError:
        shutil.rmtree(profile, True)
        proc.terminate()
        raise
    return {"browser": os.path.basename(exe), "profileDir": profile, "pid": proc.pid, "url": url}
