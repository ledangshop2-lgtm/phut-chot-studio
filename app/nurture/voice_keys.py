"""Mượn API key Groq mà dự án VOICE đã lưu sẵn.

VOICE (``external/voice``) giữ key trong ``settings.ini``, mục
``[batch_tts] groq_api_keys``, mã hoá bằng **Windows DPAPI** — chuỗi bắt đầu
bằng ``dpapi:`` rồi tới base64. Đúng chỗ node Voice/SRT vẫn lấy key.

Vì sao đọc lại chỗ đó thay vì bắt nhập key lần nữa: một key nằm ở hai nơi thì
sớm muộn cũng lệch nhau, và người dùng đổi key ở VOICE xong lại không hiểu vì
sao phần nuôi kênh vẫn báo 429.

Vì sao TỰ GIẢI MÃ chứ không import ``secure_store`` của VOICE: thư mục VOICE là
đường dẫn người dùng đổi được. Nhét nó vào ``sys.path`` để import vừa có thể kéo
theo cả ``app.py`` của họ, vừa hỏng hẳn nếu thư mục đó dời đi — trong khi phép
giải mã chỉ là một lệnh Windows chuẩn, không có gì phải chia sẻ.
"""
from __future__ import annotations

import pathlib

from app.core import dpapi, voice_store
from app.core.logging_setup import get_logger

log = get_logger("nurture-keys")

SETTINGS_NAME = "settings.ini"
INI_KEY = "groq_api_keys"
INI_SECTION = "batch_tts"


# -- Windows DPAPI ----------------------------------------------------------
# Phép giải mã nằm ở ``app.core.dpapi`` vì token Git cũng cất cùng kiểu. Vẫn
# KHÔNG import ``secure_store`` của VOICE: thư mục VOICE là đường dẫn người
# dùng đổi được, nhét nó vào ``sys.path`` để import vừa có thể kéo theo cả
# ``app.py`` của họ, vừa hỏng hẳn nếu thư mục đó dời đi.
unprotect = dpapi.unprotect
mask = dpapi.mask


# -- đọc settings.ini -------------------------------------------------------
def settings_path(cfg) -> pathlib.Path:
    """File settings.ini của VOICE — ưu tiên đường dẫn khai riêng cho Groq.

    Chuyển tiếp sang :mod:`app.core.voice_store`, nơi cửa sổ Cài đặt GHI khoá
    vào cùng file này. Hai chỗ tự tính lấy đường dẫn là hai chỗ có quyền lệch
    nhau — và lệch ở đây nghĩa là ghi khoá vào một file, đọc ở file khác.
    """
    return voice_store.settings_path(cfg)


def read_raw(path: str | pathlib.Path) -> str:
    """Lấy giá trị ``[batch_tts] groq_api_keys`` còn nguyên dạng mã hoá.

    Đọc bằng tay chứ không dùng ``configparser``: file này do QSettings ghi và
    có những dòng như ``geometry=@ByteArray(\\x1\\xd9…)`` mà một parser INI chặt
    chẽ có quyền từ chối. Ta chỉ cần đúng một dòng, không cần hiểu cả file.
    """
    file = pathlib.Path(path)
    if not file.is_file():
        return ""
    section = ""
    for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip().lower()
            continue
        if section != INI_SECTION or "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        if name.strip().lower() == INI_KEY:
            return value.strip()
    return ""


def split_keys(text: str) -> list[str]:
    """Tách chuỗi nhiều key — cùng luật với ``parse_api_keys`` của VOICE.

    Chuyển tiếp sang :mod:`app.core.voice_store` vì cùng lý do như
    :func:`settings_path`: cửa sổ Cài đặt GHI khoá bằng luật tách của
    ``voice_store``, chỗ này ĐỌC. Hai bản sao chép tay của cùng một luật là hai
    bản có quyền lệch nhau, và lệch ở đây nghĩa là đếm thiếu một key.
    """
    return voice_store.split_keys(text)


def keys_from_voice(cfg) -> list[str]:
    """Danh sách key Groq lấy từ VOICE. Trả [] và ghi log nếu không lấy được —
    KHÔNG ném lỗi: người dùng vẫn có thể dán key thẳng vào Cài đặt."""
    path = settings_path(cfg)
    try:
        raw = read_raw(path)
    except Exception as exc:  # noqa: BLE001
        log.warning("không đọc được %s: %s", path, exc)
        return []
    if not raw:
        log.debug("VOICE chưa lưu key Groq nào trong %s", path)
        return []
    try:
        return split_keys(unprotect(raw))
    except Exception as exc:  # noqa: BLE001
        log.warning("không giải mã được key Groq của VOICE (%s): %s", path, exc)
        return []


def describe(cfg) -> str:
    """Một dòng trạng thái cho cửa sổ Cài đặt."""
    if not cfg.groq.use_voice_keys:
        return "Đang tắt — chỉ dùng key nhập tay bên dưới."
    path = settings_path(cfg)
    if not path.is_file():
        return f"Không thấy {path} — kiểm tra Cài đặt → Voice."
    keys = keys_from_voice(cfg)
    if not keys:
        return f"Đọc được {path} nhưng chưa lấy ra key nào (VOICE chưa lưu key?)."
    return f"Đã lấy {len(keys)} key từ VOICE: " + ", ".join(mask(k) for k in keys)

