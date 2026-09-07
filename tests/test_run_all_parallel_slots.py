"""«Chạy tất cả» thả nhiều mục cùng lúc và lấp lại chỗ trống ngay khi có.

Cái dễ làm sai ở đây là chạy theo ĐỢT: thả N mục, chờ cả N xong rồi mới thả N
mục kế. Làm thế thì một mục dài giữ chân cả đợt, và tổng thời gian bằng tổng
của những mục chậm nhất chứ không bằng thông lượng thật. Đúng phải là: một mục
xong thì đúng một mục kế tiếp vào thay chỗ nó.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Item, ItemStatus
from app.ui.main_window import MainWindow


class _FakeRuntime:
    def __init__(self, cfg, db) -> None:
        self.cfg = cfg
        self.db = db
        self.submitted: list[str] = []
        self.cancelled: list[str] = []
        self.vpn_sessions = 0

    def gpm_online(self) -> bool:
        return True

    def cancel_item(self, item_id) -> None:
        self.cancelled.append(item_id)

    def begin_run_all_vpn_session(self) -> None:
        self.vpn_sessions += 1

    def end_run_all_vpn_session(self) -> None:
        self.vpn_sessions -= 1

    def submit_item(self, item, progress=None, *, fresh=False):
        self.submitted.append(item.id)
        return None


def _window(tmp_path, count: int, *, max_items: int, names=None):
    app = QApplication.instance() or QApplication([])
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    cfg.concurrency.max_items = max_items
    db = Database(tmp_path / "slots.sqlite3")
    for name in (names or [f"Muc {n}" for n in range(1, count + 1)]):
        db.upsert_item(Item(name=name, blocks=[Block(type=BlockType.PROMPT)]))
    runtime = _FakeRuntime(cfg, db)
    return app, db, runtime, MainWindow(runtime)


def _names(window, ids) -> list[str]:
    return [window.rows[item_id].wf.name for item_id in ids]


def _finish(window, item_id: str) -> None:
    """Giả lập đúng sự kiện engine gửi lên khi một mục chạy xong."""
    window._on_event({"type": "item_done", "item": item_id,
                      "status": ItemStatus.COMPLETED.value, "counts": {}})
    QApplication.processEvents()
    # item_done hẹn _pump_run_all qua QTimer.singleShot(0, ...) nên phải cho
    # vòng lặp Qt chạy một nhịp nữa mới thấy mục kế tiếp được thả vào.
    window._pump_run_all()


def test_run_all_starts_exactly_max_items_and_queues_the_rest(tmp_path):
    app, db, runtime, window = _window(tmp_path, 5, max_items=3)
    try:
        window._run_all()

        assert _names(window, window._run_all_active) == ["Muc 1", "Muc 2", "Muc 3"]
        assert _names(window, window._run_all_queue) == ["Muc 4", "Muc 5"]
        assert runtime.submitted == window._run_all_active
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        db.close()
        app.processEvents()


def test_one_item_finishing_releases_exactly_one_slot(tmp_path):
    app, db, runtime, window = _window(tmp_path, 5, max_items=2)
    try:
        window._run_all()
        first, second = list(window._run_all_active)

        _finish(window, first)

        # Một suất trống -> đúng một mục mới vào, mục còn lại vẫn đang chạy.
        assert _names(window, window._run_all_active) == ["Muc 2", "Muc 3"]
        assert _names(window, window._run_all_queue) == ["Muc 4", "Muc 5"]
        assert window._run_all_finished == 1

        _finish(window, second)
        assert _names(window, window._run_all_active) == ["Muc 3", "Muc 4"]
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        db.close()
        app.processEvents()


def test_max_items_one_is_still_the_old_strictly_sequential_behaviour(tmp_path):
    app, db, runtime, window = _window(tmp_path, 3, max_items=1)
    try:
        window._run_all()
        assert _names(window, window._run_all_active) == ["Muc 1"]

        _finish(window, window._run_all_active[0])
        assert _names(window, window._run_all_active) == ["Muc 2"]
        assert runtime.submitted == [
            window.rows[item_id].wf.id
            for item_id in window.rows][:2]
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        db.close()
        app.processEvents()


def test_zero_means_run_every_item_at_once(tmp_path):
    app, db, _runtime, window = _window(tmp_path, 4, max_items=0)
    try:
        window._run_all()
        assert len(window._run_all_active) == 4
        assert window._run_all_queue == []
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        db.close()
        app.processEvents()


def test_stop_all_clears_the_queue_before_cancelling(tmp_path):
    """Không xoá hàng đợi trước thì mỗi lần hủy một mục lại thả mục mới vào."""
    app, db, runtime, window = _window(tmp_path, 5, max_items=2)
    try:
        window._run_all()
        for item_id in window._run_all_active:
            window.rows[item_id].wf.status = ItemStatus.RUNNING

        window._stop_all()

        assert window._run_all_queue == []
        assert len(runtime.cancelled) == 2
        assert runtime.submitted == runtime.cancelled
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        db.close()
        app.processEvents()


def test_two_items_with_the_same_save_folder_never_run_at_the_same_time(tmp_path):
    """Trùng tên = trùng thư mục lưu. Chạy song song là hai bên ghi đè nhau."""
    app, db, runtime, window = _window(
        tmp_path, 0, max_items=3, names=["Trùng", "Trùng", "Khác"])
    try:
        window._run_all()

        started = [window.rows[item_id].wf.name for item_id in window._run_all_active]
        assert started == ["Trùng", "Khác"]          # mục "Trùng" thứ hai bị hoãn
        assert [window.rows[i].wf.name for i in window._run_all_queue] == ["Trùng"]

        # Mục đầu xong -> thư mục rảnh -> mục bị hoãn mới được thả vào.
        _finish(window, window._run_all_active[0])
        assert [window.rows[i].wf.name for i in window._run_all_active] == [
            "Khác", "Trùng"]
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        db.close()
        app.processEvents()


def test_queued_cards_say_they_are_queued_and_get_their_label_back(tmp_path):
    """Trong lưới, thẻ đang chờ tới lượt không được nhìn y hệt thẻ chưa chạy."""
    app, db, _runtime, window = _window(tmp_path, 4, max_items=2)
    try:
        window._run_all()

        queued_rows = [window.rows[item_id] for item_id in window._run_all_queue]
        assert [row.status_lbl.text() for row in queued_rows] == [
            "Xếp hàng", "Xếp hàng"]
        # Nhãn chỉ là nhãn: trạng thái thật trong CSDL không bị đụng vào.
        assert all(row.wf.status == ItemStatus.DRAFT for row in queued_rows)

        window._stop_all()
        assert [row.status_lbl.text() for row in queued_rows] == [
            "Bản nháp", "Bản nháp"]
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        db.close()
        app.processEvents()


def test_status_bar_says_what_is_running_and_what_is_queued(tmp_path):
    """Chờ vì trần luồng phải NHÌN THẤY ĐƯỢC, nếu không nó giống hệt treo."""
    from app.engine.concurrency import NodeGate

    app, db, runtime, window = _window(tmp_path, 2, max_items=2)
    try:
        gate = NodeGate()
        gate._active = {"claude": 5, "edit": 1}
        gate._waiting = {"edit": 2}
        runtime.node_gate = gate

        window._refresh_threads_label()

        text = window._threads_lbl.text()
        assert window._threads_lbl.isVisible() or text        # offscreen: đủ chữ
        assert "Claude 5/5" in text
        assert "Ghép video (Edit) 1/1 (chờ 2)" in text

        gate._active = {}
        gate._waiting = {}
        window._refresh_threads_label()
        assert not window._threads_lbl.isVisible()
    finally:
        window.close()
        db.close()
        app.processEvents()


def test_run_selected_uses_the_same_slot_limit(tmp_path):
    """Tick 5 mục rồi bấm Chạy cũng phải qua hàng đợi, không thả hết một lượt."""
    app, db, _runtime, window = _window(tmp_path, 5, max_items=2)
    try:
        for row in window.rows.values():
            row.select.setChecked(True)
        QApplication.processEvents()

        window._run_selected()

        assert len(window._run_all_active) == 2
        assert len(window._run_all_queue) == 3
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        db.close()
        app.processEvents()
