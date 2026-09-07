"""Tắt hết vai trò của một profile thì lần khởi động sau phải VẪN tắt.

Sự cố 01/09/2026 trên máy người dùng: profile Chrome máy cứ mở app lên là lại
đeo đủ ba nhãn GPT + CLAUDE + GEMINI, dù đã bỏ tick từ lần trước. Hai lỗi cộng
lại, và phải chữa cả hai thì cú tắt mới dính:

1. ``sync`` (chạy MỖI LẦN KHỞI ĐỘNG) đọc ``roles`` rỗng là "chưa từng phân
   loại" rồi gán lại theo ``roles.by_profile``. Không có gì phân biệt được nó
   với "người dùng đã tự tay bỏ hết" — nay là cột ``roles_pinned``.
2. Ánh xạ ghi theo TÊN, mà tên profile Chrome máy tự thêm/bỏ đuôi
   " — đang dùng" tuỳ Chrome đang mở profile nào. Đo được trong settings.json
   thật: hai khoá cho cùng một profile, ``"Chrome máy — e (Profile 3)":
   "gpt, gemini, claude"`` và ``"… — đang dùng": "unclassified"``. Bỏ tick ghi
   vào khoá có đuôi, lượt sau tra trúng khoá không đuôi và bật lại đủ nhãn —
   một ánh xạ KHÔNG TẮT ĐƯỢC từ giao diện.
"""
from __future__ import annotations

import sqlite3

import pytest

from app.core.config import AppConfig, RoleMapping
from app.core.db import Database
from app.core.models import ProfileRecord, ProfileRole
from app.gpm.models import Group, Profile
from app.gpm.profiles import ProfileManager
from app.native_chrome import IN_USE_SUFFIX, stable_profile_name

NATIVE_ID = "native_chrome:Profile%203"
NATIVE_NAME = "Chrome máy — e (Profile 3)"


def _profile(pid: str, name: str, group_id: str = "g1") -> Profile:
    return Profile.model_validate({
        "id": pid, "name": name, "group_id": group_id,
        "storage_path": pid, "raw_proxy": "", "os": "windows",
        "note": "", "tags": [],
    })


class FakeBackend:
    def __init__(self, profiles) -> None:
        self.profiles = list(profiles)
        self.last_gpm_sync_error = None

    def list_groups(self):
        return [Group(id="g1", name="Flow")]

    def list_all_profiles(self):
        return list(self.profiles)


@pytest.fixture
def no_config_writes(monkeypatch):
    """``_adopt_role_keys`` ghi settings.json thật — chặn trong test."""
    monkeypatch.setattr("app.gpm.profiles.save_config", lambda _cfg: None)


def _manager(tmp_path, profiles, mapping=None):
    cfg = AppConfig()
    if mapping:
        cfg.roles = RoleMapping(by_profile=dict(mapping))
    db = Database(tmp_path / "app.db")
    return db, ProfileManager(db, FakeBackend(profiles), cfg), cfg


# -- lỗi 1: rỗng-do-tắt khác rỗng-do-chưa-phân-loại -------------------------

def test_turning_every_role_off_survives_the_next_sync(tmp_path, no_config_writes):
    """Đây chính là cái người dùng gặp: tắt xong, mở lại app là nó bật lại."""
    live = _profile("p1", "Flow 002")
    db, pm, _cfg = _manager(tmp_path, [live], {"p1": "gpt, gemini, claude"})
    db.upsert_profiles([ProfileRecord(id="p1", name="Flow 002", group_id="g1",
                                      roles={ProfileRole.GPT})])
    db.set_profile_roles("p1", [])          # người dùng bỏ hết tick

    pm.sync()

    assert db.get_profile("p1").roles == set()
    assert db.get_profile("p1").roles_pinned is True


def test_a_profile_never_touched_is_still_classified(tmp_path, no_config_writes):
    """Đừng chữa quá tay: chưa ai đụng vào thì bảng ánh xạ vẫn phải có tác dụng."""
    live = _profile("p1", "Flow 002")
    db, pm, _cfg = _manager(tmp_path, [live], {"p1": "gpt, claude"})

    pm.sync()

    assert db.get_profile("p1").roles == {ProfileRole.GPT, ProfileRole.CLAUDE}
    # Máy tự phân loại thì KHÔNG ghim — người dùng vẫn sửa được bảng ánh xạ.
    assert db.get_profile("p1").roles_pinned is False


def test_a_second_sync_does_not_re_pin_anything(tmp_path, no_config_writes):
    live = _profile("p1", "Flow 002")
    db, pm, _cfg = _manager(tmp_path, [live], {"p1": "flow"})

    pm.sync()
    pm.sync()

    assert db.get_profile("p1").roles == {ProfileRole.FLOW}
    assert db.get_profile("p1").roles_pinned is False


def test_manual_roles_are_still_preserved(tmp_path, no_config_writes):
    """Hành vi cũ không được mất: vai trò đặt tay không bị ánh xạ ghi đè."""
    live = _profile("p1", "Flow 002")
    db, pm, _cfg = _manager(tmp_path, [live], {"p1": "gpt"})
    db.upsert_profiles([ProfileRecord(id="p1", name="Flow 002", group_id="g1")])
    db.set_profile_roles("p1", [ProfileRole.FLOW])

    pm.sync()

    assert db.get_profile("p1").roles == {ProfileRole.FLOW}


def test_reclassify_all_clears_the_pin(tmp_path, no_config_writes):
    """Bấm "phân loại lại" là cố ý giao quyền cho bảng ánh xạ."""
    live = _profile("p1", "Flow 002")
    db, pm, _cfg = _manager(tmp_path, [live], {"p1": "claude"})
    db.upsert_profiles([ProfileRecord(id="p1", name="Flow 002", group_id="g1")])
    db.set_profile_roles("p1", [])

    pm.reclassify_all()

    assert db.get_profile("p1").roles == {ProfileRole.CLAUDE}
    assert db.get_profile("p1").roles_pinned is False


# -- lỗi 2: khoá theo tên -> khoá theo id -----------------------------------

def test_a_name_keyed_mapping_moves_onto_the_id(tmp_path, no_config_writes):
    live = _profile("p1", "Flow 002")
    db, pm, cfg = _manager(tmp_path, [live], {"Flow 002": "gpt, claude"})

    pm.sync()

    assert cfg.roles.by_profile == {"p1": "gpt, claude"}


def test_the_stale_native_chrome_name_key_is_swept_up(tmp_path, no_config_writes):
    """Đúng cặp khoá đá nhau đọc được từ settings.json thật.

    Tên đang hiển thị là tên CÓ đuôi, nên giá trị của nó thắng: đó là khoá mà
    giao diện sẽ ghi vào nếu bỏ tick ngay lúc này.
    """
    live = _profile(NATIVE_ID, NATIVE_NAME + IN_USE_SUFFIX, group_id="g1")
    db, pm, cfg = _manager(tmp_path, [live], {
        NATIVE_NAME: "gpt, gemini, claude",
        NATIVE_NAME + IN_USE_SUFFIX: "unclassified",
    })

    pm.sync()

    assert cfg.roles.by_profile == {NATIVE_ID: "unclassified"}
    assert db.get_profile(NATIVE_ID).roles == set()


def test_an_id_key_already_there_beats_any_leftover_name_key(tmp_path,
                                                             no_config_writes):
    live = _profile(NATIVE_ID, NATIVE_NAME, group_id="g1")
    db, pm, cfg = _manager(tmp_path, [live], {
        NATIVE_ID: "unclassified",
        NATIVE_NAME: "gpt, gemini, claude",
    })

    pm.sync()

    assert cfg.roles.by_profile == {NATIVE_ID: "unclassified"}
    assert db.get_profile(NATIVE_ID).roles == set()


def test_mappings_of_other_profiles_are_left_alone(tmp_path, no_config_writes):
    live = _profile("p1", "Flow 002")
    db, pm, cfg = _manager(tmp_path, [live], {
        "Flow 002": "flow", "Một profile không có ở đây": "gpt"})

    pm.sync()

    assert cfg.roles.by_profile == {
        "p1": "flow", "Một profile không có ở đây": "gpt"}


def test_assign_writes_the_id_and_drops_the_names():
    mapping = RoleMapping(by_profile={
        NATIVE_NAME: "gpt, gemini, claude",
        NATIVE_NAME + IN_USE_SUFFIX: "gpt",
    })

    changed = mapping.assign(NATIVE_ID, "unclassified",
                             NATIVE_NAME + IN_USE_SUFFIX, NATIVE_NAME)

    assert changed is True
    assert mapping.by_profile == {NATIVE_ID: "unclassified"}


def test_stable_profile_name_drops_only_the_display_suffix():
    assert stable_profile_name(NATIVE_NAME + IN_USE_SUFFIX) == NATIVE_NAME
    assert stable_profile_name(NATIVE_NAME) == NATIVE_NAME
    assert stable_profile_name("") == ""


# -- cột mới trên CSDL cũ ---------------------------------------------------

def test_an_old_database_without_the_new_column_still_loads(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE profiles (id TEXT PRIMARY KEY, name TEXT, group_id TEXT, "
        "group_name TEXT, role TEXT, state TEXT, tasks_done INTEGER, updated_at REAL)")
    conn.execute("INSERT INTO profiles VALUES (?,?,?,?,?,?,?,?)",
                 ("old", "Flow", None, None, "flow", "free", 0, 1.0))
    conn.commit()
    conn.close()

    profile = Database(path).get_profile("old")

    # Hàng cũ chưa ai ghim: bảng ánh xạ vẫn được quyền phân loại nó như trước.
    assert profile.roles == {ProfileRole.FLOW}
    assert profile.roles_pinned is False


def test_the_pin_survives_a_later_upsert(tmp_path):
    """``sync`` gọi ``upsert_profiles`` mỗi lượt — nó không được xoá dấu ghim."""
    db = Database(tmp_path / "app.db")
    db.upsert_profiles([ProfileRecord(id="p1", name="Flow 002")])
    db.set_profile_roles("p1", [])

    db.upsert_profiles([db.get_profile("p1")])

    assert db.get_profile("p1").roles_pinned is True
