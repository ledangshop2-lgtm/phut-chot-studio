"""Những màn hình còn lại của bản điện thoại: Cài đặt, Nuôi kênh, Đổi tên.

Ba màn hình này đụng vào cấu hình thật và DB thật của máy, nên phần lớn giá trị
của nhóm test là chứng minh chúng ghi ĐÚNG chỗ: cấu hình vào file mà
``PHUTCHOT_CONFIG`` trỏ tới (xem ``tests/conftest.py``), kênh nuôi vào SQLite.
"""
from __future__ import annotations

import json
import os
import pathlib
import threading

import pytest

import app.nodes  # noqa: F401
from app.core.config import CONFIG_ENV_VAR, DEFAULT_CONFIG_PATH
from app.core.models import Block, BlockType, Item, ProfileRecord
from app.remote.controller import RemoteController, RemoteError
from app.remote.http_server import RemoteHttpServer
from tests.test_remote_server import FakeRuntime, request


@pytest.fixture
def controller(tmp_path):
    runtime = FakeRuntime(tmp_path)
    runtime.db.upsert_profiles([
        ProfileRecord(id="p1", name="YT 001", group_name="kênh"),
        ProfileRecord(id="p2", name="YT 002", group_name="kênh"),
    ])
    remote = RemoteController(runtime)
    try:
        yield remote
    finally:
        remote.shutdown()


# -- Cài đặt ---------------------------------------------------------------
def test_settings_screen_is_built_from_the_desktop_tables(controller):
    groups = {group["key"]: group for group in controller.settings()["groups"]}
    assert {"exec", "threads", "folders", "gpm", "flow", "edit", "vpn", "nurture", "ui"} <= set(groups)
    paths = {field["path"] for field in groups["exec"]["fields"]}
    assert "execution.concurrent_profiles" in paths
    # Ô đường dẫn phải mở được trình duyệt thư mục trên điện thoại.
    assert all(field["kind"] == "folder" for field in groups["folders"]["fields"])
    # Bảng trần luồng dựng từ registry: thêm file node là có thêm dòng.
    thread_paths = {field["path"] for field in groups["threads"]["fields"]}
    assert "concurrency.max_items" in thread_paths
    assert f"concurrency.node_limits.{BlockType.VOICE.value}" in thread_paths
    # Khoảng (min, max) và danh sách nhiều lựa chọn có kiểu riêng.
    kinds = {field["kind"] for group in groups.values() for field in group["fields"]}
    assert {"range", "multi", "bool", "choice", "int", "float"} <= kinds


def test_saving_settings_writes_only_the_configured_file(controller):
    before = DEFAULT_CONFIG_PATH.read_bytes() if DEFAULT_CONFIG_PATH.exists() else None
    controller.update_settings({"values": {
        "execution.concurrent_profiles": 9,
        "execution.continue_on_task_failure": False,
        "nurture.session_minutes": [30, 8],          # nhập ngược, phải tự đảo
        "concurrency.node_limits.voice": 4,
        "urban_vpn_rotation.countries": ["Colombia", "Japan"],
        "edit.music_library": "D:/kho/nhac",
    }})
    cfg = controller.cfg
    assert cfg.execution.concurrent_profiles == 9
    assert cfg.execution.continue_on_task_failure is False
    assert cfg.nurture.session_minutes == (8.0, 30.0)
    assert cfg.concurrency.node_limits["voice"] == 4
    assert cfg.urban_vpn_rotation.countries == ["Colombia", "Japan"]

    written = json.loads(pathlib.Path(os.environ[CONFIG_ENV_VAR]).read_text(encoding="utf-8"))
    assert written["execution"]["concurrent_profiles"] == 9
    # Và tuyệt đối không đụng vào cấu hình thật của máy đang chạy test.
    after = DEFAULT_CONFIG_PATH.read_bytes() if DEFAULT_CONFIG_PATH.exists() else None
    assert after == before


def test_settings_refuses_a_field_that_does_not_exist(controller):
    with pytest.raises(RemoteError):
        controller.update_settings({"values": {"execution.khong_co_o_nay": 1}})
    with pytest.raises(RemoteError):
        controller.update_settings({"values": {}})


# -- Nuôi kênh -------------------------------------------------------------
def test_nurture_screen_can_run_a_channel_end_to_end(controller):
    empty = controller.nurture_state()
    assert empty["channels"] == [] and empty["countries"]
    assert "Chưa có kênh nào được bật" in empty["missing"]

    channel_id = controller.nurture_add({"profile_id": "p2"})["id"]
    controller.nurture_update(channel_id, {
        "country": "kr", "topic": "kinh tế Hàn Quốc", "enabled": True})
    state = controller.nurture_state()
    row = state["channels"][0]
    assert row["profile_label"] == "YT 002"
    assert row["country"] == "KR" and row["topic"] == "kinh tế Hàn Quốc"
    assert row["language_hint"]                       # gợi ý tiếng theo nước
    assert row["enabled"] == 1 and not state["missing"]

    controller.nurture_run_now(channel_id)
    assert controller.db.list_nurture_channels()[0]["next_run_at"] == 0

    controller.nurture_delete(channel_id)
    assert controller.nurture_state()["channels"] == []
    with pytest.raises(RemoteError):
        controller.nurture_update(channel_id, {"topic": "x"})


def test_nurture_add_needs_a_synced_profile(tmp_path):
    remote = RemoteController(FakeRuntime(tmp_path))
    try:
        with pytest.raises(RemoteError):
            remote.nurture_add({})
    finally:
        remote.shutdown()


# -- Đổi tên hàng loạt qua HTTP -------------------------------------------
def _item(name: str, profile: str = "") -> Item:
    blocks = [Block(type=BlockType.PROMPT), Block(type=BlockType.EDIT)]
    if profile:
        blocks.append(Block(type=BlockType.YOUTUBE, params={"profile": profile}))
    return Item(name=name, blocks=blocks)


def test_rename_preview_and_apply_over_http(controller):
    controller.db.upsert_item(_item("lộn xộn 1", "p1"))
    controller.db.upsert_item(_item("không có kênh"))
    server = RemoteHttpServer(controller, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.port}"
    try:
        when = 1_787_000_000  # mốc thời gian cố định để tên không đổi theo ngày chạy
        _, preview = request(base, "/api/rename/preview",
                             {"fallback": "", "date_format": "%d-%m", "when": when})
        rows = {row["old_name"]: row for row in preview["plans"]}
        assert rows["lộn xộn 1"]["new_name"].startswith("YT 001_")
        assert rows["không có kênh"]["skipped"] and rows["không có kênh"]["reason"]
        assert preview["date_choices"] and preview["default_format"] == "%d-%m"

        _, applied = request(base, "/api/rename/apply",
                             {"fallback": "nháp", "date_format": "%d-%m", "when": when})
        assert applied["renamed"] == 2 and not applied["errors"]
        names = sorted(item.name for item in controller.db.list_items())
        assert names[0].startswith("YT 001_") and names[1].startswith("nháp_")
    finally:
        server.shutdown()


def test_polling_no_longer_floods_the_event_log(controller):
    server = RemoteHttpServer(controller, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.port}"
    try:
        for _ in range(4):
            request(base, "/api/state")
        assert not [ev for ev in controller.events(0, 500) if ev.get("type") == "http"]

        # Lượt hỏng thì vẫn phải ghi lại — đó là thứ đáng nhìn trong nhật ký.
        try:
            request(base, "/api/khong-co-that")
        except Exception:  # noqa: BLE001 - urllib ném lỗi cho 404
            pass
        assert [ev for ev in controller.events(0, 500) if ev.get("type") == "http_error"]
    finally:
        server.shutdown()
