"""本地敏感配置加密：Windows 上用 DPAPI（按当前用户绑定的系统密钥），其他平台退化为 Base64。

API Key 属于“泄露也无所谓但没必要写明文”的级别，DPAPI 足够：文件被拷到别的机器或别的
Windows 账号下就解不开，也不需要用户设置主密码。
"""
from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes

DPAPI_PREFIX = "dpapi:"
PLAIN_PREFIX = "plain:"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _make_blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data: bytes, protect: bool) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        if protect:
            func = crypt32.CryptProtectData
            func.argtypes = [ctypes.POINTER(_Blob), wintypes.LPCWSTR, ctypes.POINTER(_Blob),
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                             ctypes.POINTER(_Blob)]
        else:
            func = crypt32.CryptUnprotectData
            func.argtypes = [ctypes.POINTER(_Blob), ctypes.POINTER(wintypes.LPWSTR),
                             ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                             wintypes.DWORD, ctypes.POINTER(_Blob)]
        func.restype = wintypes.BOOL

        in_blob, _keep = _make_blob(data)
        out = _Blob()
        ok = func(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out))
        if not ok:
            return None
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out.pbData)
    except Exception:  # noqa: BLE001 - 加密不可用时不能挡住功能
        return None


def protect(text: str) -> str:
    """把明文变成可安全落盘的字符串。"""
    if not text:
        return ""
    raw = text.encode("utf-8")
    sealed = _dpapi(raw, True)
    if sealed is not None:
        return DPAPI_PREFIX + base64.b64encode(sealed).decode("ascii")
    return PLAIN_PREFIX + base64.b64encode(raw).decode("ascii")


def unprotect(token: str) -> str:
    """还原 protect() 的结果；认不出来就当明文用。"""
    if not token:
        return ""
    try:
        if token.startswith(DPAPI_PREFIX):
            raw = _dpapi(base64.b64decode(token[len(DPAPI_PREFIX):]), False)
            return (raw or b"").decode("utf-8", "replace")
        if token.startswith(PLAIN_PREFIX):
            return base64.b64decode(token[len(PLAIN_PREFIX):]).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""
    return token


def mask(text: str, keep: int = 4) -> str:
    """配置页展示用：只露出尾部几位。"""
    if not text:
        return ""
    if len(text) <= keep * 2:
        return "*" * len(text)
    return text[:2] + "*" * 8 + text[-keep:]
