"""Hộp thoại đổi tên hàng loạt trên máy: xem trước đúng, bấm là ghi xuống DB."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import datetime as dt

import pytest
from PySide6.QtWidgets import QApplication, QDialogButtonBox

import app.nodes  # noqa: F401
from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Item, ProfileRecord
from app.ui.rename_dialog import RenameItemsDialog


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


def _item(name: str, profile: str = "") -> Item:
    blocks = [Block(type=BlockType.PROMPT), Block(type=BlockType.EDIT)]
    if profile:
        blocks.append(Block(type=BlockType.YOUTUBE, params={"profile": profile}))
    return Item(name=name, blocks=blocks)


def _dialog(tmp_path, items):
    cfg = AppConfig()
    cfg.folders.base = str(tmp_path / "output")
    db = Database(tmp_path / "rename_ui.db")
    for item in items:
        db.upsert_item(item)
    profiles = [ProfileRecord(id="p1", name="YT 001")]
    dialog = RenameItemsDialog(items, profiles, db, cfg)
    dialog.date_value.setDate(dt.date(2026, 8, 31))
    dialog.refresh()
    return dialog, db


def test_preview_shows_new_names_and_blocks_ok_when_nothing_changes(qt_app, tmp_path):
    dialog, db = _dialog(tmp_path, [_item("lộn xộn", "p1"), _item("không kênh")])
    try:
        assert dialog.table.item(0, 1).text() == "YT 001_31-08"
        # Mục không có node đăng chờ tên mặc định, chưa có thì bỏ qua có lý do.
        assert dialog.table.item(1, 1).text() == "—"
        assert "tên mặc định" in dialog.table.item(1, 2).text()

        dialog.fallback.setText("nháp")
        assert dialog.table.item(1, 1).text() == "nháp_31-08"

        dialog.accept()
        assert {item.name for item in db.list_items()} == {"YT 001_31-08", "nháp_31-08"}
        assert dialog.result_summary.renamed == 2
    finally:
        db.close()


def test_ok_stays_off_when_every_name_is_already_right(qt_app, tmp_path):
    dialog, db = _dialog(tmp_path, [_item("YT 001_31-08", "p1")])
    try:
        assert not dialog.buttons.button(QDialogButtonBox.Ok).isEnabled()
        assert dialog.table.item(0, 2).text() == "Đã đúng tên"
    finally:
        db.close()


def test_date_format_choice_reaches_the_preview(qt_app, tmp_path):
    dialog, db = _dialog(tmp_path, [_item("x", "p1")])
    try:
        index = next(i for i in range(dialog.date_kind.count())
                     if dialog.date_kind.itemData(i) == "%d")
        dialog.date_kind.setCurrentIndex(index)
        assert dialog.table.item(0, 1).text() == "YT 001_31"
    finally:
        db.close()
