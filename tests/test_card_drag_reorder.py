"""Kéo thẻ mục để đổi vị trí trên lưới.

Thứ tự thẻ không phải chuyện trang trí: "Chạy tất cả" xếp hàng đúng theo thứ tự
đang bày, nên kéo một mục lên trước cũng là cho nó chạy trước. Vì vậy thứ tự
phải sống sót qua lần đóng/mở ứng dụng.

Hai chỗ dễ sai nhất, cả hai đều có test riêng ở đây:

* kéo thẻ XUỐNG dưới: vị trí đích đếm trên danh sách còn nguyên, nhưng lúc chèn
  thì thẻ đã được nhấc ra rồi — không trừ đi một là luôn rơi quá đích một ô;
* mục mới tạo sau khi đã sắp tay: nó chưa có số thứ tự nào, và phải nằm cuối
  lưới chứ không nhảy lên đầu.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDragLeaveEvent, QDragMoveEvent, QDropEvent, QMouseEvent
from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig
from app.core.db import Database
from app.blocks.base import item_output_dir
from app.core.models import Block, BlockType, Item, ItemStatus
from app.engine.item_completion import record_anchor_completion
from app.ui.main_window import MainWindow
from app.ui.workflow_row import CARD_MIME


class _FakeRuntime:
    def __init__(self, cfg, db) -> None:
        self.cfg = cfg
        self.db = db

    def gpm_online(self) -> bool:
        return True

    def cancel_item(self, _item_id) -> None:
        pass

    def begin_run_all_vpn_session(self) -> None:
        pass

    def submit_item(self, item, progress=None, *, fresh=False):
        return None


def _batch_order(window) -> list[str]:
    """Tên mục theo THỨ TỰ chạy: đang chạy trước, rồi tới hàng đợi.

    "Chạy tất cả" thả nhiều mục vào chạy một lúc, nên thứ tự phải đọc từ cả hai
    danh sách chứ không còn từ một "mục đang chạy" duy nhất như bản tuần tự.
    """
    return [window.rows[item_id].wf.name
            for item_id in [*window._run_all_active, *window._run_all_queue]]


def _window(tmp_path, count: int, *, db=None):
    app = QApplication.instance() or QApplication([])
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    if db is None:
        db = Database(tmp_path / "order.sqlite3")
        for number in range(1, count + 1):
            db.upsert_item(Item(name=f"Muc {number}",
                                blocks=[Block(type=BlockType.PROMPT)]))
    return app, db, MainWindow(_FakeRuntime(cfg, db))


def _names(window):
    return [row.wf.name for row in window.rows.values()]


def _numbers(window):
    return [row.index_lbl.text() for row in window.rows.values()]


def _give_completed_edit_output(window, db, row):
    """Give a card real current-folder evidence, independent of its label."""
    edit = Block(type=BlockType.EDIT)
    row.wf.blocks.append(edit)
    db.upsert_item(row.wf)
    root = item_output_dir(row.wf, window.cfg, platform="graph")
    output = root / "edit_branches" / f"edit_{edit.id[-6:]}" / "output.mp4"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"finished video")
    assert record_anchor_completion(row.wf, window.cfg, edit, [output])
    return edit


def test_dragging_the_first_card_onto_the_second_swaps_them(tmp_path):
    app, _db, window = _window(tmp_path, 4)
    try:
        first = window.rows[next(iter(window.rows))].wf.id

        window._move_card(first, 2)          # thả vào nửa phải của thẻ số 2

        assert _names(window) == ["Muc 2", "Muc 1", "Muc 3", "Muc 4"]
        assert _numbers(window) == ["1", "2", "3", "4"]
    finally:
        window.close()
        app.processEvents()


def test_dragging_down_lands_exactly_where_it_was_dropped(tmp_path):
    """Mục 1 kéo tới cuối phải thành mục cuối, không phải "quá tay" hay hụt."""
    app, _db, window = _window(tmp_path, 4)
    try:
        first = window.rows[next(iter(window.rows))].wf.id

        window._move_card(first, 4)          # thả sau thẻ cuối cùng

        assert _names(window) == ["Muc 2", "Muc 3", "Muc 4", "Muc 1"]
    finally:
        window.close()
        app.processEvents()


def test_dragging_up_puts_the_card_before_the_target(tmp_path):
    app, _db, window = _window(tmp_path, 4)
    try:
        last = list(window.rows)[-1]

        window._move_card(last, 0)

        assert _names(window) == ["Muc 4", "Muc 1", "Muc 2", "Muc 3"]
    finally:
        window.close()
        app.processEvents()


def test_dropping_a_card_back_where_it_started_changes_nothing(tmp_path):
    app, _db, window = _window(tmp_path, 4)
    try:
        second = list(window.rows)[1]

        window._move_card(second, 1)         # nửa trái của chính nó
        window._move_card(second, 2)         # nửa phải của chính nó

        assert _names(window) == ["Muc 1", "Muc 2", "Muc 3", "Muc 4"]
    finally:
        window.close()
        app.processEvents()


def test_the_new_order_survives_closing_and_opening_the_app(tmp_path):
    app, db, window = _window(tmp_path, 4)
    try:
        first = next(iter(window.rows))
        window._move_card(first, 4)
        assert _names(window) == ["Muc 2", "Muc 3", "Muc 4", "Muc 1"]
    finally:
        window.close()
        app.processEvents()

    app, _db, again = _window(tmp_path, 4, db=db)
    try:
        assert _names(again) == ["Muc 2", "Muc 3", "Muc 4", "Muc 1"]
    finally:
        again.close()
        app.processEvents()


def test_a_brand_new_item_goes_to_the_end_not_the_front(tmp_path):
    """Mục mới chưa có số thứ tự; nó phải xếp cuối, không chen lên đầu."""
    app, db, window = _window(tmp_path, 3)
    try:
        first = next(iter(window.rows))
        window._move_card(first, 3)          # sắp tay một lần
        assert _names(window) == ["Muc 2", "Muc 3", "Muc 1"]
        db.upsert_item(Item(name="Muc moi", blocks=[Block(type=BlockType.PROMPT)]))
    finally:
        window.close()
        app.processEvents()

    app, _db, again = _window(tmp_path, 4, db=db)
    try:
        assert _names(again) == ["Muc 2", "Muc 3", "Muc 1", "Muc moi"]
    finally:
        again.close()
        app.processEvents()


def test_run_all_follows_the_order_shown_on_screen(tmp_path):
    """Kéo thẻ cũng là đổi thứ tự chạy — đó mới là lý do tính năng này đáng làm."""
    app, _db, window = _window(tmp_path, 3)
    try:
        last = list(window.rows)[-1]
        window._move_card(last, 0)

        window._run_all()

        assert _batch_order(window) == ["Muc 3", "Muc 1", "Muc 2"]
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        app.processEvents()


def test_run_all_does_not_trust_a_completed_card_label(tmp_path):
    """Nhãn completed cũ, không có output cuối thật, vẫn phải chạy lại."""
    app, _db, window = _window(tmp_path, 3)
    try:
        first = list(window.rows.values())[0]
        first.set_status(ItemStatus.COMPLETED.value)

        window._run_all()

        assert _batch_order(window) == ["Muc 1", "Muc 2", "Muc 3"]
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        app.processEvents()


def test_run_all_does_not_trust_completed_status_in_database(tmp_path):
    """DB completed cũng không thay thế được checkpoint/file sản phẩm cuối."""
    app, db, window = _window(tmp_path, 3)
    try:
        first = list(window.rows.values())[0]
        db.set_item_status(first.wf.id, ItemStatus.COMPLETED)
        assert first.wf.status != ItemStatus.COMPLETED  # cố ý giữ card cũ

        window._run_all()

        assert _batch_order(window) == ["Muc 1", "Muc 2", "Muc 3"]
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        app.processEvents()


def test_run_all_skips_real_final_output_even_if_card_status_is_stale(tmp_path):
    """Đúng folder + output Edit cuối thì bỏ qua, nhãn trên card không quan trọng."""
    app, db, window = _window(tmp_path, 3)
    try:
        first = list(window.rows.values())[0]
        _give_completed_edit_output(window, db, first)
        first.set_status(ItemStatus.FAILED.value)

        window._run_all()

        assert _batch_order(window) == ["Muc 2", "Muc 3"]
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        app.processEvents()


def test_run_all_rechecks_real_output_before_each_submission(tmp_path):
    """ID trong queue vừa có output cuối thật vẫn phải được bỏ qua."""
    app, db, window = _window(tmp_path, 2)
    try:
        first, second = list(window.rows.values())
        window._run_all_queue = [first.wf.id, second.wf.id]
        window._run_all_total = 2
        _give_completed_edit_output(window, db, first)

        window._pump_run_all()

        assert window._run_all_active == [second.wf.id]
        assert first.wf.status == ItemStatus.COMPLETED
        assert window._run_all_finished == 1
    finally:
        window._run_all_queue.clear()
        window._run_all_active = []
        window.close()
        app.processEvents()


def test_a_real_drop_moves_the_card_end_to_end(tmp_path):
    """Đi qua đúng đường thật: sự kiện thả -> tính vị trí -> đổi chỗ -> ghi DB."""
    app, db, window = _window(tmp_path, 4)
    try:
        window.resize(1400, 900)
        window.show()
        app.processEvents()
        first_id = next(iter(window.rows))
        third = list(window.rows.values())[2].geometry()

        payload = QMimeData()
        payload.setData(CARD_MIME, first_id.encode("utf-8"))
        drop = QDropEvent(
            QPointF(third.right() - 5, third.center().y()),
            Qt.MoveAction, payload, Qt.LeftButton, Qt.NoModifier)
        window.container.dropEvent(drop)

        assert _names(window) == ["Muc 2", "Muc 3", "Muc 1", "Muc 4"]
        assert [item.name for item in db.list_items()] == [
            "Muc 2", "Muc 3", "Muc 1", "Muc 4"]
    finally:
        window.close()
        app.processEvents()


def test_the_grid_ignores_anything_that_is_not_one_of_its_cards(tmp_path):
    """Kéo chữ hay file từ ngoài vào thì lưới không được nhận."""
    app, _db, window = _window(tmp_path, 3)
    try:
        payload = QMimeData()
        payload.setText("một đoạn chữ kéo từ trình duyệt")
        drop = QDropEvent(QPointF(10, 10), Qt.MoveAction, payload,
                          Qt.LeftButton, Qt.NoModifier)
        window.container.dropEvent(drop)

        assert drop.isAccepted() is False
        assert _names(window) == ["Muc 1", "Muc 2", "Muc 3"]
    finally:
        window.close()
        app.processEvents()


def test_drop_index_reads_the_half_of_the_card_under_the_cursor(tmp_path):
    app, _db, window = _window(tmp_path, 4)
    try:
        window.resize(1400, 900)
        window.show()
        app.processEvents()
        grid = window.container
        cards = list(window.rows.values())
        second = cards[1].geometry()

        left_half = QPoint(second.left() + 5, second.center().y())
        right_half = QPoint(second.right() - 5, second.center().y())

        assert grid.drop_index(left_half) == 1      # chèn TRƯỚC thẻ số 2
        assert grid.drop_index(right_half) == 2     # chèn SAU thẻ số 2
    finally:
        window.close()
        app.processEvents()


def test_dropping_far_below_the_last_row_appends(tmp_path):
    app, _db, window = _window(tmp_path, 4)
    try:
        window.resize(1400, 900)
        window.show()
        app.processEvents()
        grid = window.container
        last = list(window.rows.values())[-1].geometry()

        deep_below = QPoint(last.right() + 200, last.bottom() + 400)

        assert grid.drop_index(deep_below) == 4
    finally:
        window.close()
        app.processEvents()


def test_the_grid_only_accepts_cards_from_this_app(tmp_path):
    app, _db, window = _window(tmp_path, 2)
    try:
        assert window.container.acceptDrops() is True
        assert CARD_MIME.startswith("application/x-")
    finally:
        window.close()
        app.processEvents()


class _FakeDrag:
    """Thay QDrag thật: ``exec`` của nó mở vòng lặp kéo thả, test không chờ được."""

    captured: dict = {}

    def __init__(self, source) -> None:
        type(self).captured = {"source": source}

    def setMimeData(self, data) -> None:      # noqa: N802
        type(self).captured["data"] = data

    def setPixmap(self, pixmap) -> None:      # noqa: N802
        type(self).captured["pixmap"] = pixmap

    def setHotSpot(self, point) -> None:      # noqa: N802
        type(self).captured["hot_spot"] = point

    def exec(self, action):
        type(self).captured["action"] = action
        return action


def _press(row, x):
    row.mousePressEvent(QMouseEvent(
        QEvent.MouseButtonPress, QPointF(x, 20), QPointF(x, 20),
        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))


def _move(row, x):
    row.mouseMoveEvent(QMouseEvent(
        QEvent.MouseMove, QPointF(x, 20), QPointF(x, 20),
        Qt.NoButton, Qt.LeftButton, Qt.NoModifier))


def test_dragging_a_card_hands_over_its_own_id(tmp_path, monkeypatch):
    app, _db, window = _window(tmp_path, 3)
    monkeypatch.setattr("app.ui.workflow_row.QDrag", _FakeDrag)
    _FakeDrag.captured = {}
    try:
        row = list(window.rows.values())[1]
        _press(row, 20)
        _move(row, 220)

        payload = _FakeDrag.captured["data"]
        assert bytes(payload.data(CARD_MIME)).decode("utf-8") == row.wf.id
        assert _FakeDrag.captured["action"] == Qt.MoveAction
    finally:
        window.close()
        app.processEvents()


def test_a_small_wobble_is_a_click_not_a_drag(tmp_path, monkeypatch):
    """Rê vài điểm ảnh khi bấm là chuyện thường; đừng biến nó thành kéo thẻ."""
    app, _db, window = _window(tmp_path, 3)
    monkeypatch.setattr("app.ui.workflow_row.QDrag", _FakeDrag)
    _FakeDrag.captured = {}
    try:
        row = list(window.rows.values())[0]
        _press(row, 20)
        _move(row, 22)

        assert _FakeDrag.captured == {}
    finally:
        window.close()
        app.processEvents()


def test_moving_over_the_grid_shows_where_the_card_will_land(tmp_path):
    """Đường chạy liên tục suốt lúc kéo: hỏng ở đây là hỏng ngay trước mắt."""
    app, _db, window = _window(tmp_path, 4)
    try:
        window.resize(1400, 900)
        window.show()
        app.processEvents()
        grid = window.container
        third = list(window.rows.values())[2].geometry()

        payload = QMimeData()
        payload.setData(CARD_MIME, next(iter(window.rows)).encode("utf-8"))
        over = QDragMoveEvent(
            QPoint(third.left() + 5, third.center().y()), Qt.MoveAction, payload,
            Qt.LeftButton, Qt.NoModifier)
        grid.dragMoveEvent(over)

        assert over.isAccepted() is True
        assert grid._drop_at == 2          # vạch nằm TRƯỚC thẻ số 3

        grid.dragLeaveEvent(QDragLeaveEvent())
        assert grid._drop_at is None
    finally:
        window.close()
        app.processEvents()
