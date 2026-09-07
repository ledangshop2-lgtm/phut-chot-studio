from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Item, ItemStatus
from app.ui.workflow_row import WorkflowRow


def test_failed_status_hover_shows_step_and_reason_after_reload(tmp_path):
    app = QApplication.instance() or QApplication([])
    db = Database(tmp_path / "tooltip.sqlite3")
    item = Item(
        name="lỗi edit", status=ItemStatus.FAILED,
        last_step="Ghép video (Edit)",
        last_error="TXT SFX thiếu mốc thời gian ở dòng 4",
    )
    db.upsert_item(item)
    reloaded = db.list_items()[0]

    row = WorkflowRow(reloaded, db, AppConfig())
    tooltip = row.status_lbl.toolTip()

    assert "Bước thất bại:" in tooltip
    assert "Ghép video (Edit)" in tooltip
    assert "Lý do:" in tooltip
    assert "TXT SFX thiếu mốc thời gian ở dòng 4" in tooltip
    row.deleteLater()
    app.processEvents()
    db.close()


def test_running_status_clears_old_failure_tooltip(tmp_path):
    app = QApplication.instance() or QApplication([])
    db = Database(tmp_path / "tooltip-running.sqlite3")
    item = Item(
        status=ItemStatus.FAILED, last_step="Flow", last_error="Không tải được media")
    db.upsert_item(item)
    row = WorkflowRow(item, db, AppConfig())

    row.set_status(ItemStatus.RUNNING.value)

    assert row.status_lbl.toolTip() == "Đang chạy"
    assert row.wf.last_error is None
    assert row.wf.last_step is None
    row.deleteLater()
    app.processEvents()
    db.close()
