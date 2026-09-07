"""Cất bí mật vào file cấu hình bằng Windows DPAPI.

Ứng dụng để bàn này không có máy chủ nào để giữ hộ khoá, mà vẫn phải nhớ được
token Git và khoá API giữa hai lần mở app. DPAPI là chỗ đúng: Windows mã hoá
bằng thông tin đăng nhập của **chính tài khoản đang chạy**, nên chuỗi trong
``settings.json`` bê sang máy khác (hoặc lọt lên git) là vô dụng.

Đó không phải két sắt: ai chạy được mã dưới tài khoản này thì cũng giải mã
được. Nó chỉ giải quyết đúng một chuyện — **file cấu hình không còn chứa khoá
đọc được bằng mắt**.

Phần giải mã trước đây nằm riêng trong ``app/nurture/voice_keys.py`` để đọc lại
khoá Groq mà dự án VOICE đã cất. Giờ có hai chỗ cần (thêm token Git), nên nó
chuyển về đây; ``voice_keys`` gọi lại từ module này và giữ nguyên lý do cũ:
KHÔNG import ``secure_store`` của VOICE, vì thư mục đó người dùng đổi được.
"""
from __future__ import annotations

import base64
import ctypes
import os
from ctypes import wintypes

PREFIX = "dpapi:"
# Nhãn Windows gắn kèm khối mã hoá — hiện trong hộp thoại của hệ thống nếu có.
_DESCRIPTION = "PHUT CHOT secret"
# 0x1 = CRYPTPROTECT_UI_FORBIDDEN: không bao giờ bật hộp thoại Windows. App này
# chạy nền hàng giờ và một hộp thoại chờ bấm là treo cả vòng chạy.
_UI_FORBIDDEN = 0x1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _blob(payload: bytes) -> tuple[_DATA_BLOB, ctypes.Array]:
    """Trả kèm buffer để nơi gọi giữ tham chiếu — thả sớm là con trỏ treo."""
    buffer = ctypes.create_string_buffer(payload, len(payload))
    return _DATA_BLOB(len(payload),
                      ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def _take(blob: _DATA_BLOB, description: wintypes.LPWSTR) -> bytes:
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        if blob.pbData:
            kernel32.LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))
        if description:
            kernel32.LocalFree(ctypes.cast(description, ctypes.c_void_p))


def is_protected(value: str) -> bool:
    return str(value or "").strip().strip('"').startswith(PREFIX)


def protect(secret: str) -> str:
    """Mã hoá thành ``dpapi:<base64>``. Chuỗi rỗng trả về rỗng.

    Đã mã hoá rồi thì trả nguyên: nơi gọi hay lưu lại cả ô nhập mà người dùng
    không đụng tới, mã hoá hai lần là hỏng.
    """
    text = str(secret or "").strip()
    if not text or is_protected(text):
        return text
    if os.name != "nt":
        raise RuntimeError("DPAPI chỉ có trên Windows.")

    source, _keep = _blob(text.encode("utf-8"))
    output = _DATA_BLOB()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    if not crypt32.CryptProtectData(
            ctypes.byref(source), _DESCRIPTION, None, None, None,
            _UI_FORBIDDEN, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    raw = _take(output, wintypes.LPWSTR())
    return PREFIX + base64.b64encode(raw).decode("ascii")


def unprotect(value: str) -> str:
    """Giải mã ``dpapi:<base64>``.

    DPAPI buộc phải chạy dưới CÙNG tài khoản Windows đã mã hoá — chủ ý là thế.
    Chạy app bằng tài khoản khác thì đây là chỗ báo lỗi, và báo đúng lý do.
    Chuỗi không có tiền tố được trả nguyên: bản cũ có thể đã lưu khoá trần.
    """
    encoded = str(value or "").strip().strip('"')
    if not encoded:
        return ""
    if not encoded.startswith(PREFIX):
        return encoded
    if os.name != "nt":
        raise RuntimeError("Chuỗi mã hoá bằng Windows DPAPI, chỉ giải mã được "
                           "trên Windows.")

    source, _keep = _blob(base64.b64decode(encoded[len(PREFIX):].encode("ascii"),
                                           validate=True))
    output = _DATA_BLOB()
    description = wintypes.LPWSTR()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    if not crypt32.CryptUnprotectData(
            ctypes.byref(source), ctypes.byref(description), None,
            None, None, _UI_FORBIDDEN, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    return _take(output, description).decode("utf-8")


def mask(secret: str) -> str:
    """Dạng rút gọn để hiện lên giao diện mà không lộ khoá."""
    text = str(secret or "")
    return "***" if len(text) <= 10 else f"{text[:5]}…{text[-4:]}"
