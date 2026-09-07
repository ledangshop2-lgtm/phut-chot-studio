"""Danh sách mục xếp lưới 4 cột, và hai lệnh chạy trên mỗi thẻ."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Item
from app.ui.main_window import GRID_COLUMNS, MainWindow
from app.ui.workflow_row import WorkflowRow


class _FakeRuntime:
    """Đủ để dựng MainWindow mà không đụng tới GPM hay engine thật."""

    def __init__(self, cfg, db) -> None:
        self.cfg = cfg
        self.db = db
        self.submitted: list[tuple[str, bool]] = []

    def gpm_online(self) -> bool:
        return True

    def cancel_item(self, _item_id) -> None:
        pass

    def submit_item(self, item, progress=None, *, fresh=False):
        self.submitted.append((item.name, fresh))
        return None


def _window(tmp_path, count: int):
    app = QApplication.instance() or QApplication([])
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "grid.sqlite3")
    for number in range(1, count + 1):
        db.upsert_item(Item(name=f"Muc {number}",
                            blocks=[Block(type=BlockType.PROMPT),
                                    Block(type=BlockType.GPT)]))
    runtime = _FakeRuntime(cfg, db)
    return app, runtime, db, MainWindow(runtime)


def _positions(window):
    places = []
    for row in window.rows.values():
        index = window.grid.indexOf(row)
        grid_row, grid_col, _rowspan, _colspan = window.grid.getItemPosition(index)
        places.append((grid_row, grid_col))
    return places


def test_items_fill_four_per_row_left_to_right(tmp_path):
    app, _rt, db, window = _window(tmp_path, 10)
    assert GRID_COLUMNS == 4
    assert _positions(window) == [
        (index // 4, index % 4) for index in range(10)]
    assert [row.index_lbl.text() for row in window.rows.values()] == [
        str(number) for number in range(1, 11)]
    window.close()
    app.processEvents()
    db.close()


def test_deleting_an_item_reflows_the_grid_without_a_hole(tmp_path):
    app, _rt, db, window = _window(tmp_path, 6)
    victim = list(window.rows.values())[1]
    db.delete_item(victim.wf.id)
    window._remove_row_widget(victim)

    assert _positions(window) == [(0, 0), (0, 1), (0, 2), (0, 3), (1, 0)]
    assert [row.index_lbl.text() for row in window.rows.values()] == [
        "1", "2", "3", "4", "5"]
    window.close()
    app.processEvents()
    db.close()


def test_run_button_resumes_and_the_menu_offers_a_full_rerun(tmp_path):
    app, runtime, db, window = _window(tmp_path, 2)
    first, second = list(window.rows.values())

    first.run_btn.click()
    assert runtime.submitted == [("Muc 1", False)]     # bấm Chạy = chạy tiếp

    menu = second.run_menu()
    labels = [action.text() for action in menu.actions() if action.text()]
    assert len(labels) == 3
    assert "Chạy tiếp" in labels[0] and "Chạy lại từ đầu" in labels[1]
    # Mục chạy xong từ bản cũ (chưa có dấu hoàn tất) đánh dấu tay được ở đây,
    # nếu không "Chạy tất cả" sẽ chạy lại nó mãi.
    assert "Đánh dấu đã xong" in labels[2]

    menu.actions()[1].trigger()
    assert runtime.submitted[-1] == ("Muc 2", True)

    menu.actions()[0].trigger()
    assert runtime.submitted[-1] == ("Muc 2", False)

    window.close()
    app.processEvents()
    db.close()


def test_run_button_tooltip_explains_that_finished_work_is_kept(tmp_path):
    app = QApplication.instance() or QApplication([])
    db = Database(tmp_path / "tip.sqlite3")
    item = Item(name="mục dở")
    db.upsert_item(item)
    row = WorkflowRow(item, db, AppConfig())

    tip = row.run_btn.toolTip()
    assert "chạy tiếp phần còn thiếu" in tip
    assert "Chạy lại từ đầu" in tip

    row.deleteLater()
    app.processEvents()
    db.close()
