"""Vùng lưới thẻ mục — nhận thả thẻ để đổi vị trí.

Thứ tự thẻ không chỉ là chuyện nhìn cho thuận mắt: "Chạy tất cả" chạy đúng theo
thứ tự này, nên kéo thẻ lên trước cũng là cho nó chạy trước.

Lưới thật sự vẫn là ``QGridLayout`` do MainWindow dựng; lớp này chỉ làm ba việc
mà layout không làm được: nói cho biết con trỏ đang muốn chèn thẻ vào chỗ nào,
vẽ vạch chỉ chỗ đó, và cuộn tiếp khi kéo tới sát mép.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal, QTimer
from PySide6.QtGui import QColor, QPainter, QCursor
from PySide6.QtWidgets import QWidget

from .workflow_row import CARD_MIME

# Kéo tới sát mép này (điểm ảnh) thì vùng nhìn tự cuộn tiếp, nếu không thì
# không thể kéo một thẻ xuống chỗ đang nằm ngoài màn hình.
EDGE_SCROLL_MARGIN = 48
EDGE_SCROLL_STEP = 24

INDICATOR_COLOR = "#38bdf8"
INDICATOR_WIDTH = 3
INDICATOR_GAP = 4


class CardGrid(QWidget):
    """Khung chứa lưới thẻ, biết nhận thả và chỉ chỗ sắp chèn."""

    cardMoved = Signal(str, int)        # id mục, vị trí muốn chèn vào
    columnsChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._cards: list[QWidget] = []
        self._drop_at: int | None = None
        self._scroll = None
        self.columns = 4
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(30)
        self._scroll_timer.timeout.connect(self._scroll_drag)

    def attach_scroll(self, scroll) -> None:
        """Vùng cuộn chứa lưới này, dùng để tự cuộn khi kéo tới mép."""
        self._scroll = scroll

    def set_cards(self, cards) -> None:
        """Danh sách thẻ theo ĐÚNG thứ tự đang bày, do MainWindow cập nhật."""
        self._cards = list(cards)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        viewport_width = self._scroll.viewport().width() if self._scroll else self.width()
        columns = max(1, min(4, (viewport_width + 8) // 258))
        if columns != self.columns:
            self.columns = columns
            self.columnsChanged.emit()

    # -- tính vị trí chèn --------------------------------------------------
    def drop_index(self, point: QPoint) -> int:
        """Thẻ đang kéo sẽ được chèn vào vị trí nào nếu thả ở ``point``.

        Lấy thẻ có tâm gần con trỏ nhất rồi hỏi tiếp: con trỏ đang ở nửa trái
        hay nửa phải của nó — trái thì chèn TRƯỚC, phải thì chèn SAU. Cách này
        vẫn trả lời đúng khi thả vào khoảng trống giữa hai thẻ, vào ô trống của
        hàng cuối, hay vào vùng thừa bên dưới lưới.
        """
        if not self._cards:
            return 0
        nearest = min(
            range(len(self._cards)),
            key=lambda index: (
                point - self._cards[index].geometry().center()).manhattanLength())
        box = self._cards[nearest].geometry()
        return nearest + (1 if point.x() > box.center().x() else 0)

    # -- nhận thả ----------------------------------------------------------
    def _wants(self, event) -> bool:
        return bool(event.mimeData() and event.mimeData().hasFormat(CARD_MIME))

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if not self._wants(event):
            return event.ignore()
        event.acceptProposedAction()
        self._scroll_timer.start()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if not self._wants(event):
            return event.ignore()
        point = event.position().toPoint()
        self._auto_scroll(point)
        self._set_indicator(self.drop_index(point))
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._scroll_timer.stop()
        self._set_indicator(None)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self._scroll_timer.stop()
        if not self._wants(event):
            return event.ignore()
        target = self.drop_index(event.position().toPoint())
        item_id = bytes(event.mimeData().data(CARD_MIME)).decode("utf-8", "replace")
        self._set_indicator(None)
        event.acceptProposedAction()
        if item_id:
            self.cardMoved.emit(item_id, target)

    # -- vạch chỉ chỗ ------------------------------------------------------
    def _set_indicator(self, at: int | None) -> None:
        if at == self._drop_at:
            return
        self._drop_at = at
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._drop_at is None or not self._cards:
            return
        if self._drop_at < len(self._cards):
            box = self._cards[self._drop_at].geometry()
            x = box.left() - INDICATOR_GAP
        else:
            box = self._cards[-1].geometry()
            x = box.right() + INDICATOR_GAP
        painter = QPainter(self)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(INDICATOR_COLOR))
        painter.drawRoundedRect(
            x - INDICATOR_WIDTH // 2, box.top(), INDICATOR_WIDTH, box.height(),
            INDICATOR_WIDTH / 2, INDICATOR_WIDTH / 2)
        painter.end()

    # -- cuộn theo mép -----------------------------------------------------
    def _scroll_drag(self) -> None:
        point = self.mapFromGlobal(QCursor.pos())
        self._auto_scroll(point)
        self._set_indicator(self.drop_index(self.mapFromGlobal(QCursor.pos())))

    def hideEvent(self, event) -> None:  # noqa: N802
        self._scroll_timer.stop()
        self._set_indicator(None)
        super().hideEvent(event)

    def _auto_scroll(self, point: QPoint) -> None:
        if self._scroll is None:
            return
        bar = self._scroll.verticalScrollBar()
        if bar is None or not bar.isVisible():
            return
        viewport = self._scroll.viewport()
        local = viewport.mapFrom(self, point)
        if local.y() < EDGE_SCROLL_MARGIN:
            bar.setValue(bar.value() - EDGE_SCROLL_STEP)
        elif local.y() > viewport.height() - EDGE_SCROLL_MARGIN:
            bar.setValue(bar.value() + EDGE_SCROLL_STEP)
