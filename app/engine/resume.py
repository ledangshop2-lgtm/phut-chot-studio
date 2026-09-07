"""Chạy tiếp một mục đang dở thay vì bắt đầu lại từ đầu.

Mỗi node tốn thời gian (GPT/Gemini/Claude, Flow, Voice, Ghép video, Đăng
YouTube) ghi một file ``.checkpoint.json`` ngay cạnh kết quả của nó.

File đó KHÔNG phải là kho kết quả. Nó chỉ trả lời đúng một câu hỏi: *những file
đang nằm trong thư mục này có phải do đúng cấu hình và đúng prompt hiện tại
sinh ra không?* Nguồn sự thật về "đã xong hay chưa" vẫn luôn là file thật trên
đĩa. Nhờ vậy:

* xoá tay một file .mp4 -> lần chạy sau sinh lại đúng file đó;
* sửa một prompt -> chỉ prompt đó chạy lại, phần còn lại giữ nguyên;
* đổi model/nhãn cổng/ảnh nhân vật -> chữ ký đổi, cả node chạy lại từ đầu.
"""
from __future__ import annotations

import hashlib
import fnmatch
import json
import os
import pathlib
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from app.core.logging_setup import get_logger

log = get_logger("resume")

CHECKPOINT_NAME = ".checkpoint.json"
CHECKPOINT_VERSION = 1
RENAME_ALIASES_NAME = ".rename_aliases.json"


def digest(payload: Any) -> str:
    """Hash ổn định cho một cấu trúc JSON bất kỳ (khoá luôn được sắp xếp)."""
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:20]


def file_stamp(path: Any) -> list:
    """Dấu vết nội dung của một file đầu vào: tên + cỡ + thời điểm sửa.

    Đủ để phát hiện "voice.mp3 đã được tạo lại" mà không phải đọc cả file.
    """
    target = pathlib.Path(str(path))
    try:
        stat = target.stat()
    except OSError:
        return [target.name, -1, -1]
    return [target.name, stat.st_size, int(stat.st_mtime)]


def is_usable(path: Any) -> bool:
    """File có tồn tại và khác rỗng không (đúng chuẩn nghiệm thu của §13)."""
    try:
        target = pathlib.Path(str(path))
        return target.is_file() and target.stat().st_size > 0
    except OSError:
        return False


# Sổ đổi tên được hỏi lại một lần cho MỖI số thứ tự khi lập kế hoạch chạy tiếp
# (500 prompt = 500 lần đọc + parse đúng một file). Nhớ lại theo dấu vết
# mtime+cỡ file: file đổi thì dấu vết đổi, nên không bao giờ đọc phải bản cũ.
_ALIAS_CACHE: dict[str, tuple[tuple[int, int], dict[str, str]]] = {}


def _rename_aliases(directory: Any) -> dict[str, str]:
    """Read the in-place rename map stored beside a producer's outputs."""
    path = pathlib.Path(directory) / RENAME_ALIASES_NAME
    key = str(path)
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        _ALIAS_CACHE.pop(key, None)
        return {}
    cached = _ALIAS_CACHE.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _ALIAS_CACHE.pop(key, None)
        return {}
    raw = data.get("aliases") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    # Rename is intentionally constrained to one directory. Refuse path
    # components here so a damaged sidecar can never redirect resume elsewhere.
    aliases = {
        str(old): str(new)
        for old, new in raw.items()
        if pathlib.Path(str(old)).name == str(old)
        and pathlib.Path(str(new)).name == str(new)
    }
    _ALIAS_CACHE[key] = (stamp, aliases)
    return aliases


def record_rename_alias(source: Any, target: Any) -> None:
    """Persist that a node output moved from ``source`` to ``target`` in place.

    Producer checkpoints still identify their canonical filename (for example
    ``000001_file_01_image.png`` or ``output.mp4``).  A downstream Rename node
    must not make that completed producer look missing on the next run.
    """
    source = pathlib.Path(source)
    target = pathlib.Path(target)
    try:
        same_parent = source.parent.resolve() == target.parent.resolve()
    except OSError:
        same_parent = source.parent == target.parent
    if not same_parent or source.name == target.name:
        return

    aliases = _rename_aliases(source.parent)
    # Flatten existing chains (A -> B, then B -> C becomes A -> C) while also
    # retaining B -> C for callers whose latest manifest already names B.
    source_key = source.name.casefold()
    for old, current in list(aliases.items()):
        if current.casefold() == source_key:
            aliases[old] = target.name
    aliases[source.name] = target.name

    path = source.parent / RENAME_ALIASES_NAME
    temp = source.parent / f"{RENAME_ALIASES_NAME}.tmp"
    payload = {"version": 1, "aliases": aliases, "updated_at": time.time()}
    try:
        temp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)
        _ALIAS_CACHE.pop(str(path), None)
    except OSError as exc:
        try:
            temp.unlink()
        except OSError:
            pass
        # Losing an alias should not turn a successful rename into a failed
        # workflow. Resume has a conservative legacy recovery path as backup.
        log.warning("Không ghi được ánh xạ đổi tên %s -> %s: %s",
                    source.name, target.name, exc)


def _follow_aliases(aliases: dict[str, str], name: str) -> str:
    """Tên hiện tại của ``name`` sau khi đi hết chuỗi đổi tên (A -> B -> C)."""
    # Sidecars written on Windows are case-insensitive even when tests run on
    # a case-sensitive filesystem.
    folded = {key.casefold(): value for key, value in aliases.items()}
    current = name
    seen: set[str] = set()
    while current.casefold() not in seen:
        seen.add(current.casefold())
        following = folded.get(current.casefold())
        if not following:
            break
        current = following
    return current


def resolve_renamed_path(path: Any) -> pathlib.Path:
    """Return the current file for a canonical producer path, if renamed."""
    original = pathlib.Path(path)
    if is_usable(original):
        return original
    candidate = original.with_name(
        _follow_aliases(_rename_aliases(original.parent), original.name))
    return candidate if is_usable(candidate) else original


def renamed_paths(directory: Any, canonical_pattern: str) -> list[pathlib.Path]:
    """Resolved alias targets whose original basename matches a glob pattern."""
    directory = pathlib.Path(directory)
    # Đọc sổ đúng MỘT lần rồi lần chuỗi trong bộ nhớ: bản cũ gọi
    # ``resolve_renamed_path`` cho từng bí danh, mà mỗi lần gọi lại mở và parse
    # lại chính file sổ đó.
    aliases = _rename_aliases(directory)
    found: list[pathlib.Path] = []
    for original in aliases:
        if not fnmatch.fnmatch(original.casefold(), canonical_pattern.casefold()):
            continue
        # Giữ nguyên luật của ``resolve_renamed_path``: tên gốc còn dùng được
        # thì nó thắng, chỉ khi mất mới đi theo chuỗi bí danh.
        origin = directory / original
        current = origin if is_usable(origin) else directory / _follow_aliases(
            aliases, original)
        if is_usable(current) and current not in found:
            found.append(current)
    return found


@dataclass
class ResumePlan:
    """Kết quả đối chiếu checkpoint với file thật trong thư mục lưu."""

    total: int
    # số thứ tự -> kết quả cũ dùng lại được (kiểu do người gọi quyết định)
    reuse: dict[int, Any] = field(default_factory=dict)
    todo: list[int] = field(default_factory=list)     # số thứ tự phải chạy
    stale: list[int] = field(default_factory=list)    # file cũ phải xoá trước khi chạy
    reason: str = ""

    @property
    def complete(self) -> bool:
        """Không còn gì phải chạy: cả node được bỏ qua."""
        return self.total > 0 and not self.todo

    def describe(self) -> str:
        text = f"đã có {len(self.reuse)}/{self.total}, chạy tiếp {len(self.todo)}"
        if self.stale:
            text += f", bỏ {len(self.stale)} file cũ không còn khớp"
        if self.reason:
            text += f" ({self.reason})"
        return text


def full_run(total: int, *, reason: str = "", stale: Iterable[int] = ()) -> ResumePlan:
    """Kế hoạch 'chạy lại tất cả', dùng khi không có gì tin cậy để tận dụng."""
    return ResumePlan(total=total, todo=list(range(1, total + 1)),
                      stale=sorted(stale), reason=reason)


class NodeCheckpoint:
    """Đọc/ghi ``.checkpoint.json`` cho đúng một node trong thư mục của nó."""

    def __init__(self, node_dir, *, node_id: str, node_type: str) -> None:
        self.dir = pathlib.Path(node_dir)
        self.node_id = str(node_id)
        self.node_type = str(node_type)
        self.path = self.dir / CHECKPOINT_NAME

    # -- io ----------------------------------------------------------------
    def read(self) -> dict:
        """Nội dung checkpoint, hoặc {} nếu thiếu/hỏng/của node khác."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        if data.get("version") != CHECKPOINT_VERSION:
            return {}
        # Cùng một thư mục có thể bị dùng lại sau khi người dùng nhân bản mục;
        # checkpoint của node khác thì coi như không có.
        if data.get("node") != self.node_id:
            return {}
        return data

    def write(self, *, signature: str, prompts: dict[int, str] | None = None,
              done: bool = False, outputs: list | None = None,
              extra: dict | None = None) -> None:
        """Ghi checkpoint. ``extra`` là chỗ cho chữ ký phụ của từng loại node.

        Node Ghép video dùng nó để nhớ chữ ký của riêng bản render gốc, tách
        khỏi chữ ký chung — nhờ vậy đổi nhạc hay đổi logo không bắt dựng lại
        video từ đầu.
        """
        payload = {
            "version": CHECKPOINT_VERSION,
            "node": self.node_id,
            "type": self.node_type,
            "signature": signature,
            "prompts": {str(key): value for key, value in (prompts or {}).items()},
            "done": bool(done),
            "updated_at": time.time(),
        }
        if outputs is not None:
            payload["outputs"] = list(outputs)
        if extra:
            # Khoá lõi không cho ghi đè: một chữ ký phụ đặt nhầm tên sẽ làm
            # checkpoint tự nhận mình là của node khác.
            reserved = set(payload)
            payload.update({key: value for key, value in extra.items()
                            if key not in reserved})
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            # Mất checkpoint chỉ khiến lần sau chạy lại từ đầu, không được phép
            # làm hỏng lần chạy đang diễn ra.
            log.warning("Không ghi được checkpoint %s: %s", self.path, exc)

    def merge_extra(self, extra: dict) -> bool:
        """Merge node-specific runtime state without replacing checkpoint core.

        Flow uses this while several async profile workers are alive to persist
        its retry phase. Keeping the signature/prompt hashes intact is crucial:
        a restart must resume the same numbered work, not manufacture a fresh
        retry budget merely because the in-memory sets disappeared.
        """
        data = self.read()
        if not data or not isinstance(extra, dict):
            return False
        reserved = {"version", "node", "type", "signature", "prompts",
                    "done", "outputs", "updated_at"}
        data.update({key: value for key, value in extra.items()
                     if key not in reserved})
        data["updated_at"] = time.time()
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except OSError as exc:
            log.warning("Không cập nhật được checkpoint %s: %s", self.path, exc)
            return False

    def clear(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass

    # -- lập kế hoạch ------------------------------------------------------
    def plan(self, signature: str, prompt_hashes: list[str],
             locate: Callable[[int], Any]) -> ResumePlan:
        """So checkpoint với đĩa và chia các số thứ tự thành dùng lại / chạy tiếp.

        ``locate(i)`` trả về kết quả cũ của số thứ tự ``i`` nếu file thật vẫn
        còn dùng được, ngược lại trả ``None``. Nó chỉ được gọi đúng một lần cho
        mỗi số thứ tự vì với node văn bản việc này có đọc file.
        """
        total = len(prompt_hashes)
        found = {index: locate(index) for index in range(1, total + 1)}
        on_disk = [index for index, value in found.items() if value is not None]

        data = self.read()
        if not data:
            return full_run(total, reason="chưa có checkpoint", stale=on_disk)
        if data.get("signature") != signature:
            return full_run(total, reason="tham số node đã đổi", stale=on_disk)

        stored = data.get("prompts") or {}
        plan = ResumePlan(total=total, reason="khớp checkpoint")
        for index in range(1, total + 1):
            if stored.get(str(index)) != prompt_hashes[index - 1]:
                # Prompt số này đã đổi: kết quả cũ (nếu có) không còn thuộc về nó.
                plan.todo.append(index)
                if found[index] is not None:
                    plan.stale.append(index)
                continue
            if found[index] is None:
                plan.todo.append(index)
                continue
            plan.reuse[index] = found[index]
        return plan

    def node_done(self, signature: str) -> dict | None:
        """Checkpoint của node chạy trọn gói (Edit/YouTube) đã hoàn tất chưa."""
        data = self.read()
        if data.get("signature") == signature and data.get("done"):
            return data
        return None
