"""Sync phải bỏ hồ sơ mà GPM đã xoá — nhưng không được bỏ nhầm khi GPM tắt.

Sự cố 26/08/2026: DB giữ lại hàng ``Flow`` id ``13201bd9…`` sau khi hồ sơ đó bị
xoá bên GPM. Nó trùng tên với hồ sơ ``Flow`` thật, được pipeline chọn trước, và
``profiles/start`` của một id không tồn tại trả về ``Arg_NullReferenceException``
— nên cả pipeline treo trong vòng thử lại thay vì chạy.
"""
from __future__ import annotations

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import ProfileRecord
from app.gpm.models import Group, Profile


def _profile(pid: str, name: str, group_id: str = "g1") -> Profile:
    return Profile.model_validate({
        "id": pid, "name": name, "group_id": group_id,
        "storage_path": pid, "raw_proxy": "",
        "browser": {"name": "chrome", "version": "151.0.0.0"},
        "os": "windows", "note": "", "tags": [],
    })


class FakeBackend:
    """Bắt chước ProfileBackendClient: nuốt lỗi GPM, có cờ báo lần đọc hỏng."""

    def __init__(self, profiles, *, sync_error: Exception | None = None) -> None:
        self.profiles = list(profiles)
        self.last_gpm_sync_error = sync_error

    def list_groups(self):
        return [Group(id="g1", name="Flow")]

    def list_all_profiles(self):
        return list(self.profiles)


def _manager(tmp_path, backend):
    from app.gpm.profiles import ProfileManager
    db = Database(tmp_path / "app.db")
    return db, ProfileManager(db, backend, AppConfig())


def test_sync_drops_a_profile_gpm_no_longer_has(tmp_path):
    live = _profile("28d0ab1f", "Flow")
    db, pm = _manager(tmp_path, FakeBackend([live]))
    db.upsert_profiles([
        ProfileRecord(id="13201bd9", name="Flow", group_id="g1"),
        ProfileRecord(id=live.id, name=live.name, group_id="g1"),
    ])

    ids = {profile.id for profile in pm.sync()}

    assert ids == {"28d0ab1f"}, "hàng chết trùng tên phải bị bỏ"


def test_sync_keeps_everything_when_gpm_listing_failed(tmp_path):
    """GPM tắt -> danh sách rỗng. Dọn theo đó là xoá sạch profile của người dùng."""
    db, pm = _manager(
        tmp_path, FakeBackend([], sync_error=RuntimeError("GPM offline")))
    db.upsert_profiles([
        ProfileRecord(id="28d0ab1f", name="Flow", group_id="g1"),
        ProfileRecord(id="d7283e92", name="Flow 001", group_id="g1"),
    ])

    ids = {profile.id for profile in pm.sync()}

    assert ids == {"28d0ab1f", "d7283e92"}


def test_sync_keeps_everything_when_gpm_returns_nothing(tmp_path):
    """Danh sách rỗng mà không kèm lỗi vẫn đáng ngờ — không dọn."""
    db, pm = _manager(tmp_path, FakeBackend([]))
    db.upsert_profiles([ProfileRecord(id="28d0ab1f", name="Flow", group_id="g1")])

    assert {p.id for p in pm.sync()} == {"28d0ab1f"}
