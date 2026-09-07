"""Đổi tên mục hàng loạt theo kênh đăng.

Tên một mục vốn là thứ người dùng gõ tay, nên sau vài chục mục thì không ai
nhìn danh sách mà biết mục nào đăng lên kênh nào nữa. Chỗ này dựng lại tên theo
đúng thứ đã quyết định trong sơ đồ: **profile mà node Đăng YouTube đang trỏ
tới**, cộng ngày chạy — ``YT 001_31-08``. Mục không có node đăng (chỉ dựng
video, chưa gắn kênh) thì lấy tên mặc định người dùng đưa vào.

Đây là module logic thuần để giao diện dùng một đường xử lý nhất quán.

Tên mục còn quyết định THƯ MỤC LƯU (``blocks.base.item_output_dir`` dựng đường
dẫn từ tên), nên đổi tên mà để nguyên thư mục cũ là mục đang xong bỗng thành
chưa chạy và "Chạy tất cả" làm lại từ đầu. Vì vậy ``apply_renames`` dời luôn
thư mục kết quả theo tên mới.
"""
from __future__ import annotations

import datetime as dt
import pathlib
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from app import nodes
from app.core.models import Item

# (nhãn hiện trong ô chọn, mã strftime)
DATE_CHOICES: tuple[tuple[str, str], ...] = (
    ("31-08  (ngày-tháng)", "%d-%m"),
    ("31  (chỉ ngày)", "%d"),
    ("31-08-2026  (ngày-tháng-năm)", "%d-%m-%Y"),
    ("2026-08-31  (năm-tháng-ngày)", "%Y-%m-%d"),
    ("31-08 14h05  (kèm giờ)", "%d-%m %Hh%M"),
)
DEFAULT_DATE_FORMAT = "%d-%m"
# Ký tự không đặt được tên thư mục trên Windows; tên mục thành tên thư mục nên
# lọc ngay từ đây thay vì để ffmpeg/Windows kêu lúc đang chạy.
_BAD_CHARS = '<>:"/\\|?*'


@dataclass
class RenamePlan:
    """Một dòng trong bảng xem trước: mục này sẽ mang tên gì, và vì sao."""

    item_id: str
    old_name: str
    new_name: str = ""
    source: str = "profile"        # profile | fallback
    profile_name: str = ""
    reason: str = ""               # trống = đổi được; có chữ = bỏ qua, lý do đây

    @property
    def skipped(self) -> bool:
        return not self.new_name or bool(self.reason)

    @property
    def changed(self) -> bool:
        return not self.skipped and self.new_name != self.old_name

    def as_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id, "old_name": self.old_name,
            "new_name": self.new_name, "source": self.source,
            "profile_name": self.profile_name, "reason": self.reason,
            "skipped": self.skipped, "changed": self.changed,
        }


def clean_name(value: str) -> str:
    text = "".join(" " if ch in _BAD_CHARS else ch for ch in str(value or ""))
    return " ".join(text.split()).strip(" .")


def publisher_profile_name(item: Item, profiles: Sequence[Any] = ()) -> str:
    """Tên profile của node đăng bài đầu tiên trong mục ("" nếu mục không có).

    Node nào là node đăng do chính file node khai (``is_publisher``), nên thêm
    một nền tảng đăng khác sau này là hàm này tự nhận ra, không phải sửa ở đây.
    Giá trị lưu trong tham số là **id** profile; bản lưu cũ giữ tên, nên tra
    không thấy id thì coi chuỗi đó chính là tên.
    """
    by_id = {str(getattr(p, "id", "")): p for p in profiles}
    for block in getattr(item, "blocks", ()) or ():
        if not getattr(block, "enabled", True):
            continue
        if not nodes.attr(block.type, "is_publisher", False):
            continue
        raw = str((getattr(block, "params", {}) or {}).get("profile") or "").strip()
        if not raw:
            continue
        profile = by_id.get(raw)
        name = str(getattr(profile, "name", "") or "").strip() if profile else ""
        return name or raw
    return ""


def _unique(candidate: str, taken: set[str]) -> str:
    """Hai mục cùng kênh, cùng ngày thì thêm _2, _3 — không để trùng tên.

    Trùng tên là trùng thư mục lưu: hai mục chạy song song sẽ ghi đè kết quả
    của nhau, nên đây không phải chuyện thẩm mỹ.
    """
    key = candidate.casefold()
    if key not in taken:
        taken.add(key)
        return candidate
    for index in range(2, 1000):
        attempt = f"{candidate}_{index}"
        if attempt.casefold() not in taken:
            taken.add(attempt.casefold())
            return attempt
    taken.add(key)
    return candidate


def plan_renames(items: Iterable[Item], profiles: Sequence[Any] = (), *,
                 fallback: str = "", date_format: str = DEFAULT_DATE_FORMAT,
                 when: dt.datetime | float | None = None,
                 only_ids: Iterable[str] | None = None,
                 all_items: Iterable[Item] | None = None) -> list[RenamePlan]:
    """Dựng bảng "tên cũ → tên mới" cho các mục được chọn.

    ``all_items`` là toàn bộ mục trong app (kể cả mục không đổi) để tên mới
    không đụng tên một mục khác đang có.
    """
    if isinstance(when, (int, float)):
        moment = dt.datetime.fromtimestamp(float(when))
    else:
        moment = when or dt.datetime.now()
    stamp = moment.strftime(date_format or DEFAULT_DATE_FORMAT)
    wanted = {str(value) for value in only_ids} if only_ids is not None else None
    chosen = [item for item in items if wanted is None or item.id in wanted]
    chosen_ids = {item.id for item in chosen}
    taken = {
        clean_name(other.name).casefold()
        for other in (all_items if all_items is not None else items)
        if other.id not in chosen_ids
    }
    taken.discard("")

    fallback_name = clean_name(fallback)
    plans: list[RenamePlan] = []
    for item in chosen:
        profile_name = clean_name(publisher_profile_name(item, profiles))
        base, source = profile_name, "profile"
        if not base:
            base, source = fallback_name, "fallback"
        plan = RenamePlan(item_id=item.id, old_name=item.name, source=source,
                          profile_name=profile_name)
        if not base:
            plan.reason = ("Mục không có node Đăng YouTube đã chọn kênh — "
                           "hãy điền tên mặc định.")
            plans.append(plan)
            continue
        plan.new_name = _unique(clean_name(f"{base}_{stamp}"), taken)
        plans.append(plan)
    return plans


@dataclass
class RenameResult:
    renamed: int = 0
    moved: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"renamed": self.renamed, "moved": self.moved,
                "skipped": self.skipped, "errors": list(self.errors)}


def apply_renames(db, cfg, plans: Iterable[RenamePlan], *,
                  move_output: bool = True,
                  running_ids: Iterable[str] = ()) -> RenameResult:
    """Ghi tên mới xuống DB và dời thư mục kết quả theo.

    Mục đang chạy bị bỏ qua: executor đang cầm chính đối tượng Item đó và đang
    ghi file vào thư mục mang tên cũ.
    """
    from app.blocks.base import item_output_dir

    result = RenameResult()
    busy = {str(value) for value in running_ids}
    by_id = {item.id: item for item in db.list_items()}
    for plan in plans:
        if plan.skipped or not plan.changed:
            result.skipped += 1
            continue
        item = by_id.get(plan.item_id)
        if item is None:
            result.skipped += 1
            continue
        if plan.item_id in busy:
            result.skipped += 1
            result.errors.append(f"{item.name}: đang chạy, chưa đổi tên được.")
            continue
        old_dir: pathlib.Path | None = None
        if move_output:
            try:
                old_dir = item_output_dir(item, cfg, platform="graph")
            except Exception:  # noqa: BLE001 - không tính được thì thôi, vẫn đổi tên
                old_dir = None
        item.name = plan.new_name
        db.upsert_item(item)
        result.renamed += 1
        if old_dir is None or not old_dir.is_dir():
            continue
        try:
            new_dir = item_output_dir(item, cfg, platform="graph")
        except Exception:  # noqa: BLE001
            continue
        if new_dir == old_dir or new_dir.exists():
            continue
        try:
            new_dir.parent.mkdir(parents=True, exist_ok=True)
            old_dir.rename(new_dir)
            result.moved += 1
        except OSError as exc:
            # Đổi tên vẫn giữ; chỉ báo để người dùng biết kết quả cũ nằm đâu.
            result.errors.append(
                f"{plan.new_name}: đổi tên xong nhưng không dời được thư mục "
                f"{old_dir.name} ({exc}).")
    return result
