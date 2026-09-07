"""Small Windows DPAPI helper for secrets persisted by the desktop app."""

from __future__ import annotations

import base64
import ctypes
import os
from ctypes import wintypes


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _input_blob(data: bytes):
    buffer = ctypes.create_string_buffer(data)
    blob = _DATA_BLOB(
        len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
    )
    return blob, buffer


def _crypt32():
    if os.name != "nt":
        raise RuntimeError("Chỉ hỗ trợ lưu khóa an toàn bằng Windows DPAPI")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    return crypt32


def _free_output(blob: _DATA_BLOB):
    if blob.pbData:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))


def protect_secret(secret: str) -> str:
    text = str(secret or "")
    if not text:
        return ""
    raw = text.encode("utf-8")
    source, source_buffer = _input_blob(raw)
    output = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN: never display a Windows credential prompt.
    if not _crypt32().CryptProtectData(
        ctypes.byref(source), "OmniVoice Gemini API key", None,
        None, None, 0x1, ctypes.byref(output)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        encrypted = ctypes.string_at(output.pbData, output.cbData)
        return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
    finally:
        _free_output(output)
        del source_buffer


def unprotect_secret(value: str) -> str:
    encoded = str(value or "")
    if not encoded:
        return ""
    if not encoded.startswith("dpapi:"):
        raise ValueError("Định dạng khóa đã lưu không hợp lệ")
    raw = base64.b64decode(encoded[6:].encode("ascii"), validate=True)
    source, source_buffer = _input_blob(raw)
    output = _DATA_BLOB()
    description = wintypes.LPWSTR()
    if not _crypt32().CryptUnprotectData(
        ctypes.byref(source), ctypes.byref(description), None,
        None, None, 0x1, ctypes.byref(output)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.pbData, output.cbData).decode("utf-8")
    finally:
        _free_output(output)
        if description:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.LocalFree(ctypes.cast(description, ctypes.c_void_p))
        del source_buffer
