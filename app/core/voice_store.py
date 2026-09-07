"""Đọc/ghi phần dữ liệu dùng chung của dự án VOICE (``external/voice``).

PHÚT CHÓT không tự giữ thư viện giọng: node Voice gọi ``voice_cli.py`` bên
VOICE, và chính ``voice_cli.py`` đọc ``voices/voices.json`` + ``favorites.json``
+ khoá API trong ``settings.ini``. Nếu Cài đặt của PHÚT CHÓT giữ một bản sao
riêng thì sớm muộn hai bên lệch nhau: đổi giọng yêu thích ở đây mà lượt chạy
vẫn đọc giọng cũ, và không ai hiểu vì sao.

Nên module này **ghi thẳng vào file của VOICE**, đúng những file mà
``voice_cli.py`` đọc:

* ``voices/voices.json``             — danh mục giọng đang dùng
* ``voices/user_cloned_voices.json`` — riêng giọng do người dùng clone
* ``favorites.json``                 — danh sách id giọng yêu thích
* ``settings.ini`` mục ``[batch_tts]`` — khoá Gemini/Groq, mã hoá bằng DPAPI

Vì sao KHÔNG dùng ``QSettings`` để ghi ``settings.ini``: QSettings đọc cả file
vào bộ nhớ rồi ghi đè toàn bộ. File đó còn giữ vị trí cửa sổ và bảng đọc hàng
loạt của app VOICE; một lượt ghi hỏng là mất sạch. Sửa đúng một dòng thì phần
còn lại của file không bao giờ bị đụng tới — kể cả kiểu xuống dòng CRLF.
"""
from __future__ import annotations

import json
import pathlib
import re
import unicodedata

from app.core import dpapi
from app.core.logging_setup import get_logger

log = get_logger("voice-store")

INI_SECTION = "batch_tts"
GEMINI_KEY = "gemini_api_key"
GROQ_KEYS = "groq_api_keys"
GROQ_MODEL = "groq_model"

SETTINGS_NAME = "settings.ini"
FAVORITES_NAME = "favorites.json"
CATALOG_NAME = "voices.json"
CLONES_NAME = "user_cloned_voices.json"
IMPORT_SCRIPT = "import_user_voice_clone.py"

mask = dpapi.mask


# -- đường dẫn ---------------------------------------------------------------
def project_dir(cfg) -> pathlib.Path:
    return pathlib.Path(cfg.voice.project_dir)


def voices_dir(cfg) -> pathlib.Path:
    return project_dir(cfg) / "voices"


def settings_path(cfg) -> pathlib.Path:
    """``settings.ini`` của VOICE — tôn trọng đường dẫn khai riêng cho Groq."""
    explicit = (getattr(cfg.groq, "voice_settings_path", "") or "").strip()
    return pathlib.Path(explicit) if explicit else project_dir(cfg) / SETTINGS_NAME


def favorites_path(cfg) -> pathlib.Path:
    return project_dir(cfg) / FAVORITES_NAME


def catalog_path(cfg) -> pathlib.Path:
    return voices_dir(cfg) / CATALOG_NAME


def clones_path(cfg) -> pathlib.Path:
    return voices_dir(cfg) / CLONES_NAME


def import_script_path(cfg) -> pathlib.Path:
    return project_dir(cfg) / IMPORT_SCRIPT


# -- settings.ini ------------------------------------------------------------
def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _read_ini_text(file: pathlib.Path) -> str:
    """Đọc giữ nguyên kiểu xuống dòng.

    ``read_text()`` mặc định dịch CRLF thành LF, nên nếu dùng nó thì mọi lượt
    ghi lại đều đổi kiểu xuống dòng của cả file — file do QSettings ghi trên
    Windows là CRLF, và một diff toàn file chỉ vì sửa một khoá là thứ không ai
    muốn nhìn.
    """
    with open(file, "r", encoding="utf-8", errors="replace", newline="") as fh:
        return fh.read()


def _write_ini_text(file: pathlib.Path, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    with open(file, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def read_ini(path: str | pathlib.Path, name: str,
             section: str = INI_SECTION) -> str:
    """Giá trị thô của ``[section] name``, còn nguyên dạng đã mã hoá.

    Đọc bằng tay chứ không dùng ``configparser``: file do QSettings ghi có
    những dòng nhị phân mà một parser INI chặt chẽ có quyền từ chối. Ta chỉ
    cần đúng một dòng, không cần hiểu cả file.
    """
    file = pathlib.Path(path)
    if not file.is_file():
        return ""
    current = ""
    for line in _read_ini_text(file).splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current = stripped[1:-1].strip().lower()
            continue
        if current != section.lower() or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        if key.strip().lower() == name.lower():
            return value.strip()
    return ""


def write_ini(path: str | pathlib.Path, name: str, value: str,
              section: str = INI_SECTION) -> None:
    """Ghi đè đúng MỘT dòng ``[section] name=value``, giữ nguyên phần còn lại.

    Giá trị luôn được bọc trong dấu nháy kép — đúng kiểu QSettings tự bọc khi
    chuỗi kết thúc bằng dấu bằng (base64 có đệm) hoặc chứa dấu phẩy. Cả
    QSettings lẫn :func:`app.core.dpapi.unprotect` đều bóc nháy khi đọc.
    """
    file = pathlib.Path(path)
    raw = _read_ini_text(file) if file.is_file() else ""
    newline = _newline(raw)
    lines = raw.splitlines()
    target = f'{name}="{value}"'

    wanted = section.lower()
    current = ""
    section_start = -1
    section_end = len(lines)
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if section_start >= 0 and current == wanted:
                section_end = index          # vừa ra khỏi mục cần sửa
            current = stripped[1:-1].strip().lower()
            if current == wanted and section_start < 0:
                section_start = index
            continue
        if current != wanted or "=" not in stripped:
            continue
        key, _, _ = stripped.partition("=")
        if key.strip().lower() == name.lower():
            lines[index] = target
            _write_ini_text(file, newline.join(lines) + newline)
            return

    if section_start < 0:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [f"[{section}]", target]
    else:
        lines.insert(section_end, target)
    _write_ini_text(file, newline.join(lines) + newline)


def read_plain_at(path: str | pathlib.Path, name: str) -> str:
    """Giá trị thường (không mã hoá), đã bóc dấu nháy của QSettings."""
    return read_ini(path, name).strip().strip('"')


def read_plain(cfg, name: str) -> str:
    return read_plain_at(settings_path(cfg), name)


def write_plain(cfg, name: str, value: str) -> None:
    write_ini(settings_path(cfg), name, str(value or "").strip())


def read_secret(cfg, name: str) -> str:
    """Khoá đã giải mã. Hỏng thì trả rỗng chứ không ném lỗi: một khoá không
    đọc được không đáng làm chết cả cửa sổ Cài đặt."""
    raw = read_ini(settings_path(cfg), name)
    if not raw:
        return ""
    try:
        return dpapi.unprotect(raw)
    except Exception as exc:  # noqa: BLE001
        log.warning("không giải mã được %s trong %s: %s", name,
                    settings_path(cfg), exc)
        return ""


def write_secret(cfg, name: str, value: str) -> None:
    """Mã hoá bằng DPAPI rồi ghi. Chuỗi rỗng = xoá khoá khỏi file."""
    text = str(value or "").strip()
    write_ini(settings_path(cfg), name, dpapi.protect(text) if text else "")


def split_keys(text: str) -> list[str]:
    """Tách chuỗi nhiều khoá — cùng luật với ``parse_api_keys`` của VOICE:
    ngăn bằng khoảng trắng, dấu phẩy hoặc chấm phẩy."""
    out: list[str] = []
    seen: set[str] = set()
    for item in re.split(r"[\s,;]+", str(text or "").strip()):
        key = item.strip().strip('"')
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


# -- thư viện giọng ----------------------------------------------------------
def _read_json_list(path: pathlib.Path) -> list:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        log.warning("không đọc được %s: %s", path, exc)
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return list(data.get("voices") or [])
    return []


def _write_json_list(path: pathlib.Path, items: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def catalog(cfg) -> list[dict]:
    """Danh mục giọng ``voices/voices.json`` — đúng file node Voice đang đọc."""
    return [v for v in _read_json_list(catalog_path(cfg)) if isinstance(v, dict)]


def clones(cfg) -> list[dict]:
    """Riêng giọng do người dùng clone. Bản cũ chưa có file này thì lọc theo
    ``local_only`` trong danh mục chung."""
    items = [v for v in _read_json_list(clones_path(cfg)) if isinstance(v, dict)]
    if items:
        return items
    return [v for v in catalog(cfg) if v.get("local_only")]


def favorites(cfg) -> list[str]:
    data = _read_json_list(favorites_path(cfg))
    return [str(x) for x in data if str(x).strip()]


def save_favorites(cfg, ids) -> None:
    """Ghi ``favorites.json``. Đây chính là thứ ``voice_cli.py`` đọc khi node
    Voice để chế độ ``auto``: giọng yêu thích đúng locale được ưu tiên trước."""
    seen: set[str] = set()
    out: list[str] = []
    for value in ids:
        key = str(value).strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    _write_json_list(favorites_path(cfg), out)


def delete_clone(cfg, voice_id: str, *, remove_files: bool = True) -> None:
    """Gỡ một giọng clone khỏi CẢ HAI danh mục, kèm ``.wav``/``.pt`` nếu muốn.

    Bỏ khỏi ``favorites.json`` luôn — một id yêu thích trỏ vào giọng không còn
    tồn tại làm chế độ ``auto`` im lặng rơi về giọng khác.
    """
    vid = str(voice_id or "").strip()
    if not vid:
        return
    entry = next((v for v in catalog(cfg) if str(v.get("id")) == vid), None)
    for path in (catalog_path(cfg), clones_path(cfg)):
        items = _read_json_list(path)
        kept = [v for v in items if str((v or {}).get("id")) != vid]
        if len(kept) != len(items):
            _write_json_list(path, kept)
    favs = favorites(cfg)
    if vid in favs:
        save_favorites(cfg, [f for f in favs if f != vid])
    if not remove_files:
        return
    folder = voices_dir(cfg)
    for name in (str((entry or {}).get("wav") or f"{vid}.wav"),
                 str((entry or {}).get("pt") or f"{vid}.pt")):
        target = folder / name
        try:
            if target.is_file():
                target.unlink()
        except Exception as exc:  # noqa: BLE001
            log.warning("không xoá được %s: %s", target, exc)


def slug(name: str) -> str:
    """Biến tên giọng thành id ``clone_...``.

    Cùng luật với ``_clone_slug`` trong app VOICE, để id sinh ở hai nơi trùng
    nhau thay vì đẻ ra hai bản của cùng một giọng.
    """
    text = str(name or "").replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_-")
    return "clone_" + (text[:72] or "giong")


def describe_keys(cfg) -> str:
    """Một dòng trạng thái cho cửa sổ Cài đặt."""
    path = settings_path(cfg)
    if not path.is_file():
        return f"Chưa có {path} — bấm Lưu là file được tạo mới."
    parts = []
    gemini = read_secret(cfg, GEMINI_KEY)
    parts.append(f"Gemini {mask(gemini)}" if gemini else "Gemini: chưa có")
    groq = split_keys(read_secret(cfg, GROQ_KEYS))
    parts.append(f"Groq: {len(groq)} khoá" if groq else "Groq: chưa có")
    return " · ".join(parts)
