"""Profile management: sync from GPM, classify by role, and lock (spec §5, §18).

Locking enforces the safety rule that one profile runs one task at a time. All
lock transitions go through an RLock so the engine thread and UI thread cannot
race on a profile's state.
"""
from __future__ import annotations

import threading

from app.core.config import AppConfig, save_config
from app.core.db import Database
from app.core.logging_setup import get_logger
from app.core.models import (
    ProfileRecord, ProfileRole, ProfileState, legacy_profile_role,
    normalize_profile_roles,
)

from .client import GPMClient
from app.native_chrome import is_native_profile_id, stable_profile_name

log = get_logger("profiles")

def _to_role(value: str) -> ProfileRole | None:
    try:
        return ProfileRole(value)
    except ValueError:
        return None


def _to_roles(value) -> set[ProfileRole]:
    if isinstance(value, str):
        value = [part.strip() for part in value.replace("+", ",").split(",")]
    return normalize_profile_roles(value)


class ProfileManager:
    def __init__(self, db: Database, gpm: GPMClient, config: AppConfig) -> None:
        self.db = db
        self.gpm = gpm
        self.cfg = config
        self._lock = threading.RLock()

    # -- classification ----------------------------------------------------
    def classify_roles(self, prof, groups: dict[str, str]) -> set[ProfileRole]:
        m = self.cfg.roles
        for key in (prof.id, prof.name):
            if key in m.by_profile:
                # An explicit ``unclassified``/empty selection must override
                # any group mapping instead of falling through to it.
                return _to_roles(m.by_profile[key])
        gname = groups.get(prof.group_id)
        for key in (prof.group_id, gname):
            if key and key in m.by_group:
                return _to_roles(m.by_group[key])
        return _to_roles(m.default_role)

    def classify(self, prof, groups: dict[str, str]) -> ProfileRole:
        """Legacy single-role view retained for callers outside the app."""
        return legacy_profile_role(self.classify_roles(prof, groups))

    def sync(self) -> list[ProfileRecord]:
        """Pull profiles+groups from GPM into the DB. Preserves manual roles,
        lock state and counters; classifies newly-seen profiles."""
        groups = {g.id: g.name for g in self.gpm.list_groups()}
        existing = {p.id: p for p in self.db.list_profiles()}
        records: list[ProfileRecord] = []
        for p in self.gpm.list_all_profiles():
            prev = existing.get(p.id)
            # ``prev.roles`` RỖNG mang hai nghĩa trái ngược nhau: "chưa từng
            # phân loại" và "người dùng đã tự tay bỏ hết vai trò". Trước đây cả
            # hai đều rơi xuống ``classify_roles``, mà ``sync`` chạy MỖI LẦN
            # KHỞI ĐỘNG — nên cú tắt tay chỉ sống được tới lần mở app kế tiếp,
            # và profile nào có mặt trong ``roles.by_profile`` là sáng lại đủ
            # nhãn cũ. ``roles_pinned`` mới là thứ phân biệt được hai nghĩa đó.
            if prev is not None and (prev.roles or prev.roles_pinned):
                roles, pinned = set(prev.roles), prev.roles_pinned
            else:
                roles, pinned = self.classify_roles(p, groups), False
            records.append(ProfileRecord(
                id=p.id, name=p.name, group_id=p.group_id,
                group_name=groups.get(p.group_id), roles=roles,
                roles_pinned=pinned,
                state=prev.state if prev else ProfileState.FREE,
                tasks_done=prev.tasks_done if prev else 0))
        self.db.upsert_profiles(records)
        # Only one native record is valid: Chrome's current/last-used profile.
        # Remove an old native row after the user switches Chrome profiles so
        # the executor can never silently drive the wrong logged-in account.
        #
        # Hồ sơ GPM đã bị xoá cũng phải biến mất, vì đây KHÔNG phải chuyện thẩm
        # mỹ: ``profiles/start`` của một id không còn tồn tại trả về
        # ``Arg_NullReferenceException``, và một hàng cũ trùng tên với hồ sơ
        # thật (ví dụ hai dòng cùng tên "Flow") sẽ được chọn thay cho hồ sơ
        # thật rồi treo cả pipeline trong vòng thử lại.
        active_ids = {record.id for record in records}
        listing_trusted = (getattr(self.gpm, "last_gpm_sync_error", None) is None
                           and any(not is_native_profile_id(pid)
                                   for pid in active_ids))
        for old in existing.values():
            if old.id in active_ids:
                continue
            if is_native_profile_id(old.id):
                self.db.delete_profile(old.id)
            elif listing_trusted:
                # Chỉ dọn khi CHẮC CHẮN đã đọc được danh sách GPM. GPM offline
                # trả về danh sách rỗng, dọn theo đó là xoá sạch profile.
                log.info("Bỏ profile %s (%s): GPM không còn hồ sơ này",
                         old.name, old.id)
                self.db.delete_profile(old.id)
        # Ánh xạ ghi theo TÊN phải được nhận về khoá ID trước khi có ai tra
        # cứu nó lần nữa — xem ``_adopt_role_keys``.
        self._adopt_role_keys(records)
        # upsert() keeps existing role; push classification for ones that were
        # unclassified and now resolved. Profile người dùng đã tự tay đặt
        # (``roles_pinned``) thì KHÔNG đụng tới, kể cả khi họ đặt thành rỗng.
        for r in records:
            prev = existing.get(r.id)
            if (prev is None or not (prev.roles or prev.roles_pinned)) and r.roles:
                self.db.set_profile_roles(r.id, r.roles, pinned=False)
        log.info("Synced %d profiles from GPM", len(records))
        return self.db.list_profiles()

    def _adopt_role_keys(self, records: list[ProfileRecord]) -> None:
        """Chuyển ánh xạ vai trò từ khoá TÊN sang khoá ID (dọn dần, tự động).

        Tên không phải là danh tính. Profile Chrome máy đổi tên theo việc Chrome
        đang mở profile nào (đuôi " — đang dùng"), profile GPM thì đổi tên lúc
        nào cũng được. Khoá tên cũ nằm lại trong ``roles.by_profile`` là một ánh
        xạ KHÔNG TẮT ĐƯỢC từ giao diện: người dùng tắt vai trò, app ghi
        "unclassified" vào khoá tên MỚI, còn lượt đồng bộ sau lại tra trúng khoá
        tên CŨ và bật lại đủ nhãn. Đo được trên máy người dùng 2026-09-01: hai
        khoá cùng một profile Chrome máy, một "gpt, gemini, claude", một
        "unclassified".

        Hai khoá tên cùng trỏ về một profile thì lấy khoá khớp ĐÚNG tên đang
        hiển thị: đó là khoá mà giao diện sẽ ghi vào nếu bấm ngay lúc này, nên
        cũng là khoá phản ánh lần bấm gần nhất.
        """
        mapping = self.cfg.roles.by_profile
        changed = False
        for record in records:
            names = [record.name, stable_profile_name(record.name)]
            names = [n for n in names if n and n != record.id and n in mapping]
            if not names:
                continue
            if record.id not in mapping:
                mapping[record.id] = mapping[names[0]]
                log.info("Ánh xạ vai trò của %s chuyển từ khoá tên sang khoá id",
                         record.name)
            for name in names:
                mapping.pop(name, None)
            changed = True
        if changed:
            save_config(self.cfg)

    def reclassify_all(self) -> None:
        """Reapply the role mapping to every profile (after mapping changes)."""
        groups = {g.id: g.name for g in self.gpm.list_groups()}
        for p in self.db.list_profiles():
            self.db.set_profile_roles(p.id, self.classify_roles(p, groups),
                                      pinned=False)

    def set_role(self, profile_id: str, role: ProfileRole) -> None:
        self.db.set_profile_role(profile_id, role)

    def set_roles(self, profile_id: str, roles) -> None:
        self.db.set_profile_roles(profile_id, roles)

    # -- selection & locking ----------------------------------------------
    def acquire(self, profile_id: str) -> bool:
        with self._lock:
            p = self.db.get_profile(profile_id)
            if p and p.state == ProfileState.FREE:
                self.db.set_profile_state(profile_id, ProfileState.IN_USE)
                return True
            return False

    def release(self, profile_id: str, *, success: bool = False,
                error: str | None = None) -> None:
        with self._lock:
            self.db.set_profile_state(
                profile_id, ProfileState.ERROR if error else ProfileState.FREE)
            if success:
                self.db.bump_tasks_done(profile_id)
        if error:
            log.warning("Profile %s -> ERROR: %s", profile_id, error)

    def reset_transient_states(self) -> None:
        """On startup, clear stale IN_USE/ERROR states back to FREE."""
        for p in self.db.list_profiles():
            if p.state in (ProfileState.IN_USE, ProfileState.ERROR):
                self.db.set_profile_state(p.id, ProfileState.FREE)

    def unlock_all(self) -> None:
        """Force every profile back to FREE (manual recovery from the UI)."""
        for p in self.db.list_profiles():
            self.db.set_profile_state(p.id, ProfileState.FREE)
