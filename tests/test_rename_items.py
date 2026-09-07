"""Đổi tên mục hàng loạt: lấy tên kênh từ node đăng, kèm ngày, dời thư mục."""
from __future__ import annotations

import datetime as dt

import app.nodes  # noqa: F401 - nạp registry trước khi dựng Block
from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Item, ProfileRecord
from app.core.rename_items import (
    DEFAULT_DATE_FORMAT, apply_renames, plan_renames, publisher_profile_name,
)

WHEN = dt.datetime(2026, 8, 31, 14, 5)


def _item(name: str, profile: str = "", *, enabled: bool = True) -> Item:
    blocks = [Block(type=BlockType.PROMPT), Block(type=BlockType.EDIT)]
    if profile is not None and profile != "":
        blocks.append(Block(type=BlockType.YOUTUBE, enabled=enabled,
                            params={"profile": profile}))
    return Item(name=name, blocks=blocks)


def _profiles() -> list[ProfileRecord]:
    return [ProfileRecord(id="p1", name="YT 001", group_name="kênh"),
            ProfileRecord(id="p2", name="YT 002")]


def test_name_follows_the_channel_the_item_posts_to():
    items = [_item("mục lộn xộn", "p1"), _item("cái này nữa", "p2")]
    plans = plan_renames(items, _profiles(), when=WHEN)
    assert [p.new_name for p in plans] == ["YT 001_31-08", "YT 002_31-08"]
    assert [p.source for p in plans] == ["profile", "profile"]


def test_item_without_a_publisher_uses_the_default_name():
    items = [_item("chỉ dựng video", "")]
    without = plan_renames(items, _profiles(), when=WHEN)
    assert without[0].skipped and "tên mặc định" in without[0].reason

    with_default = plan_renames(items, _profiles(), fallback="nháp", when=WHEN)
    assert with_default[0].new_name == "nháp_31-08"
    assert with_default[0].source == "fallback"


def test_disabled_publisher_node_does_not_name_the_item():
    plans = plan_renames([_item("x", "p1", enabled=False)], _profiles(),
                         fallback="mặc định", when=WHEN)
    assert plans[0].new_name == "mặc định_31-08"


def test_legacy_profile_name_stored_instead_of_id():
    plans = plan_renames([_item("x", "YT 009")], _profiles(), when=WHEN)
    assert plans[0].new_name == "YT 009_31-08"


def test_same_channel_same_day_never_collides():
    items = [_item("a", "p1"), _item("b", "p1"), _item("c", "p1")]
    plans = plan_renames(items, _profiles(), when=WHEN)
    assert [p.new_name for p in plans] == ["YT 001_31-08", "YT 001_31-08_2", "YT 001_31-08_3"]


def test_new_name_avoids_an_untouched_item_with_that_name():
    keep = _item("YT 001_31-08", "p2")
    target = _item("đổi cái này", "p1")
    plans = plan_renames([target], _profiles(), when=WHEN, all_items=[keep, target])
    assert plans[0].new_name == "YT 001_31-08_2"


def test_date_format_is_the_users_choice():
    plans = plan_renames([_item("x", "p1")], _profiles(), when=WHEN, date_format="%d")
    assert plans[0].new_name == "YT 001_31"
    assert DEFAULT_DATE_FORMAT == "%d-%m"


def test_publisher_lookup_ignores_items_without_the_node():
    assert publisher_profile_name(_item("x", ""), _profiles()) == ""


def test_apply_moves_the_output_folder_so_finished_work_stays_found(tmp_path):
    cfg = AppConfig()
    cfg.folders.base = str(tmp_path / "output")
    cfg.folders.output_root = str(tmp_path / "kho")
    db = Database(tmp_path / "rename.db")
    try:
        item = _item("tên cũ", "p1")
        db.upsert_item(item)
        from app.blocks.base import item_output_dir
        old_dir = item_output_dir(item, cfg, platform="graph")
        old_dir.mkdir(parents=True, exist_ok=True)
        (old_dir / "video.mp4").write_bytes(b"x")

        plans = plan_renames(db.list_items(), _profiles(), when=WHEN)
        result = apply_renames(db, cfg, plans)
        assert result.renamed == 1 and result.moved == 1 and not result.errors

        renamed = db.list_items()[0]
        assert renamed.name == "YT 001_31-08"
        new_dir = item_output_dir(renamed, cfg, platform="graph")
        assert (new_dir / "video.mp4").is_file() and not old_dir.exists()
    finally:
        db.close()


def test_apply_refuses_to_rename_a_running_item(tmp_path):
    cfg = AppConfig()
    cfg.folders.base = str(tmp_path / "output")
    db = Database(tmp_path / "rename.db")
    try:
        item = _item("đang chạy", "p1")
        db.upsert_item(item)
        plans = plan_renames(db.list_items(), _profiles(), when=WHEN)
        result = apply_renames(db, cfg, plans, running_ids=[item.id])
        assert result.renamed == 0 and result.skipped == 1
        assert "đang chạy" in result.errors[0]
        assert db.list_items()[0].name == "đang chạy"
    finally:
        db.close()


def test_windows_hostile_characters_never_reach_a_folder_name():
    profiles = [ProfileRecord(id="p1", name='YT/001: "kênh"')]
    plans = plan_renames([_item("x", "p1")], profiles, when=WHEN)
    assert plans[0].new_name == "YT 001 kênh_31-08"
