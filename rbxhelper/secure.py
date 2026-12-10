"""Encrypt secrets at rest with Windows DPAPI (the same mechanism browsers use for saved passwords).

The encrypted blob can only be decrypted by *your* Windows account on *this* PC, so a copied
config file, a synced backup, or another user on the machine gets nothing usable.
"""
from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes

_ENTROPY = b"rbxhelper/roblosecurity/v1"   # extra app-specific secret mixed into the encryption
_UI_FORBIDDEN = 0x1                        # never pop a Windows prompt

AVAILABLE = sys.platform == "win32"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _call(fn, data: bytes) -> bytes:
    inp, _keep1 = _blob(data)
    ent, _keep2 = _blob(_ENTROPY)
    out = _Blob()
    if fn is _crypt32.CryptProtectData:
        ok = fn(ctypes.byref(inp), "rbxhelper", ctypes.byref(ent), None, None, _UI_FORBIDDEN, ctypes.byref(out))
    else:
        ok = fn(ctypes.byref(inp), None, ctypes.byref(ent), None, None, _UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise OSError(ctypes.get_last_error(), "DPAPI call failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


if AVAILABLE:
    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    for _f in (_crypt32.CryptProtectData, _crypt32.CryptUnprotectData):
        _f.restype = wintypes.BOOL
    _crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_Blob), wintypes.LPCWSTR, ctypes.POINTER(_Blob),
                                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    _crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                                            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]


def protect(text: str) -> str:
    """Plain text -> base64 DPAPI blob."""
    return base64.b64encode(_call(_crypt32.CryptProtectData, text.encode("utf-8"))).decode("ascii")


def unprotect(blob: str) -> str:
    """base64 DPAPI blob -> plain text. Raises OSError if this Windows account can't decrypt it."""
    return _call(_crypt32.CryptUnprotectData, base64.b64decode(blob)).decode("utf-8")
