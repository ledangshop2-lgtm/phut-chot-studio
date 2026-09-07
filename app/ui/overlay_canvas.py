"""Khung xem trước để kéo–thả và phóng–thu lớp đè, kiểu CapCut.

Toàn bộ vị trí và kích thước ở đây được giữ dưới dạng PHẦN TRĂM của khung hình,
không phải điểm ảnh. Đó là điều kiện để cùng một lần căn chỉnh dùng được cho cả
bản 1080p lẫn 4K, ngang lẫn dọc — thứ mà kéo thả theo điểm ảnh không làm được.

Khung này chỉ biết vẽ và bắt chuột. Nó không đọc tham số node, không gọi FFmpeg,
không lưu gì cả: hộp thoại bên ngoài đưa ảnh vào và nhận lại con số.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

HANDLE = 9.0            # cạnh ô vuông ở bốn góc, tính bằng điểm ảnh màn hình
SNAP = 7.0              # kéo tới gần mốc chừng này thì tự dính vào
MIN_WIDTH_PCT = 1.0
MAX_WIDTH_PCT = 100.0

FRAME_BORDER = "#475569"
GUIDE = "#38bdf8"
OUTLINE = "#38bdf8"
HANDLE_FILL = "#f8fafc"
EMPTY_TEXT = "Chưa chọn logo/video để chèn"


class OverlayCanvas(QWidget):
    """Khung hình mẫu + lớp đè kéo được, thu phóng được."""

    changed = Signal()          # người dùng vừa đổi vị trí hoặc kích thước
    committed = Signal()        # vừa buông chuột (chốt một lần chỉnh)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(420, 260)
        self.setMouseTracking(True)
        self.frame_ratio = 16 / 9
        self.background: QPixmap | None = None
        self.logo: QPixmap | None = None
        self.logo_ratio = 2.0                  # rộng / cao của lớp đè
        self.x_pct = 3.0
        self.y_pct = 5.0
        self.w_pct = 12.0
        self.opacity = 1.0
        self._mode = ""                        # "", "move", "resize"
        self._corner = ""
        self._grab = QPointF()
        self._start = (0.0, 0.0, 0.0)
        self._guides: list[tuple[str, float]] = []

    # -- dữ liệu vào --------------------------------------------------------
    def set_frame_ratio(self, ratio: float) -> None:
        self.frame_ratio = max(0.2, float(ratio))
        self.update()

    def set_background(self, pixmap: QPixmap | None) -> None:
        self.background = pixmap
        if pixmap is not None and pixmap.height():
            self.frame_ratio = pixmap.width() / pixmap.height()
        self.update()

    def set_logo(self, pixmap: QPixmap | None) -> None:
        self.logo = pixmap
        if pixmap is not None and pixmap.height():
            self.logo_ratio = pixmap.width() / max(1, pixmap.height())
        self.update()

    def set_geometry_percent(self, x_pct: float, y_pct: float, w_pct: float) -> None:
        self.x_pct, self.y_pct = float(x_pct), float(y_pct)
        self.w_pct = max(MIN_WIDTH_PCT, min(MAX_WIDTH_PCT, float(w_pct)))
        self._clamp()
        self.update()

    def set_opacity(self, value: float) -> None:
        self.opacity = max(0.0, min(1.0, float(value)))
        self.update()

    # -- quy đổi ------------------------------------------------------------
    def frame_rect(self) -> QRectF:
        """Khung hình mẫu, đặt vừa vào ô hiện có và giữ đúng tỉ lệ."""
        area = QRectF(self.rect()).adjusted(10, 10, -10, -10)
        if area.width() <= 0 or area.height() <= 0:
            return QRectF(0, 0, 1, 1)
        width = min(area.width(), area.height() * self.frame_ratio)
        height = width / self.frame_ratio
        return QRectF(area.center().x() - width / 2,
                      area.center().y() - height / 2, width, height)

    def logo_height_percent(self) -> float:
        """Chiều cao lớp đè, tính theo % CHIỀU CAO khung.

        Bề rộng là % bề rộng khung, nên chiều cao phải đi qua cả tỉ lệ khung lẫn
        tỉ lệ logo — không phải cùng một con số.
        """
        return self.w_pct * (self.frame_ratio / max(0.01, self.logo_ratio))

    def logo_rect(self) -> QRectF:
        frame = self.frame_rect()
        width = frame.width() * self.w_pct / 100.0
        height = width / max(0.01, self.logo_ratio)
        return QRectF(frame.x() + frame.width() * self.x_pct / 100.0,
                      frame.y() + frame.height() * self.y_pct / 100.0,
                      width, height)

    def _clamp(self) -> None:
        """Giữ lớp đè nằm trọn trong khung — đúng như lúc dán thật."""
        self.w_pct = max(MIN_WIDTH_PCT, min(MAX_WIDTH_PCT, self.w_pct))
        height_pct = self.logo_height_percent()
        if height_pct > 100.0:
            self.w_pct *= 100.0 / height_pct
            height_pct = 100.0
        self.x_pct = max(0.0, min(100.0 - self.w_pct, self.x_pct))
        self.y_pct = max(0.0, min(100.0 - height_pct, self.y_pct))

    # -- chuột --------------------------------------------------------------
    def _corner_at(self, point: QPointF) -> str:
        box = self.logo_rect()
        corners = {
            "tl": box.topLeft(), "tr": box.topRight(),
            "bl": box.bottomLeft(), "br": box.bottomRight(),
        }
        for name, spot in corners.items():
            if (abs(point.x() - spot.x()) <= HANDLE
                    and abs(point.y() - spot.y()) <= HANDLE):
                return name
        return ""

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        point = QPointF(event.position())
        if not self._mode:
            corner = self._corner_at(point)
            if corner:
                self.setCursor(Qt.SizeFDiagCursor if corner in ("tl", "br")
                               else Qt.SizeBDiagCursor)
            elif self.logo_rect().contains(point):
                self.setCursor(Qt.SizeAllCursor)
            else:
                self.setCursor(Qt.ArrowCursor)
            return
        frame = self.frame_rect()
        if frame.width() <= 0:
            return
        if self._mode == "move":
            self.x_pct = (point.x() - self._grab.x() - frame.x()) / frame.width() * 100
            self.y_pct = (point.y() - self._grab.y() - frame.y()) / frame.height() * 100
            self._snap()
        else:
            self._resize_to(point, frame)
        self._clamp()
        self.update()
        self.changed.emit()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.LeftButton or self.logo is None:
            return super().mousePressEvent(event)
        point = QPointF(event.position())
        corner = self._corner_at(point)
        box = self.logo_rect()
        if corner:
            self._mode, self._corner = "resize", corner
            self._start = (self.x_pct, self.y_pct, self.w_pct)
        elif box.contains(point):
            self._mode = "move"
            self._grab = point - box.topLeft()
        else:
            return super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._mode:
            self._mode, self._corner = "", ""
            self._guides = []
            self.update()
            self.committed.emit()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        """Lăn chuột để phóng to/thu nhỏ quanh TÂM lớp đè.

        Giữ nguyên tâm là thứ khiến việc chỉnh cỡ không kéo theo việc phải chỉnh
        lại vị trí — lăn xong logo vẫn ở đúng chỗ vừa đặt.
        """
        if self.logo is None:
            return super().wheelEvent(event)
        step = 1.08 if event.angleDelta().y() > 0 else 1 / 1.08
        centre_x = self.x_pct + self.w_pct / 2
        centre_y = self.y_pct + self.logo_height_percent() / 2
        self.w_pct = max(MIN_WIDTH_PCT, min(MAX_WIDTH_PCT, self.w_pct * step))
        self.x_pct = centre_x - self.w_pct / 2
        self.y_pct = centre_y - self.logo_height_percent() / 2
        self._clamp()
        self.update()
        self.changed.emit()
        self.committed.emit()
        event.accept()

    def _resize_to(self, point: QPointF, frame: QRectF) -> None:
        """Kéo góc để đổi cỡ, giữ nguyên tỉ lệ và ghim góc đối diện."""
        x0, y0, w0 = self._start
        height0 = w0 * (self.frame_ratio / max(0.01, self.logo_ratio))
        right, bottom = x0 + w0, y0 + height0
        cursor_x = (point.x() - frame.x()) / frame.width() * 100
        cursor_y = (point.y() - frame.y()) / frame.height() * 100

        if self._corner in ("tl", "bl"):
            width = right - cursor_x
        else:
            width = cursor_x - x0
        # Cạnh dọc cũng được tính tới, rồi lấy cái nào cho lớp đè lớn hơn: kéo
        # chéo mới thấy tự nhiên, không bị dính cứng vào một trục.
        ratio = self.frame_ratio / max(0.01, self.logo_ratio)
        if self._corner in ("tl", "tr"):
            height = bottom - cursor_y
        else:
            height = cursor_y - y0
        width = max(width, height / max(0.01, ratio))
        self.w_pct = max(MIN_WIDTH_PCT, min(MAX_WIDTH_PCT, width))
        new_height = self.logo_height_percent()
        self.x_pct = right - self.w_pct if self._corner in ("tl", "bl") else x0
        self.y_pct = bottom - new_height if self._corner in ("tl", "tr") else y0

    def _snap(self) -> None:
        """Dính vào mép, vào tâm và vào lề 3% — bớt hẳn việc căn bằng mắt."""
        frame = self.frame_rect()
        if frame.width() <= 0:
            return
        span_x = 100.0 / frame.width() * SNAP        # SNAP điểm ảnh -> %
        span_y = 100.0 / frame.height() * SNAP
        height_pct = self.logo_height_percent()
        margin_x = 3.0
        margin_y = 3.0 * self.frame_ratio
        self._guides = []

        for target in (0.0, margin_x, (100 - self.w_pct) / 2,
                       100 - self.w_pct - margin_x, 100 - self.w_pct):
            if abs(self.x_pct - target) <= span_x:
                self.x_pct = target
                self._guides.append(("v", target + self.w_pct / 2))
                break
        for target in (0.0, margin_y, (100 - height_pct) / 2,
                       100 - height_pct - margin_y, 100 - height_pct):
            if abs(self.y_pct - target) <= span_y:
                self.y_pct = target
                self._guides.append(("h", target + height_pct / 2))
                break

    # -- vẽ -----------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        frame = self.frame_rect()

        if self.background is not None and not self.background.isNull():
            painter.drawPixmap(frame.toRect(), self.background)
        else:
            self._paint_placeholder_frame(painter, frame)
        painter.setPen(QPen(QColor(FRAME_BORDER), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(frame)

        if self.logo is None or self.logo.isNull():
            painter.setPen(QPen(QColor("#94a3b8")))
            painter.drawText(frame, Qt.AlignCenter, EMPTY_TEXT)
            painter.end()
            return

        box = self.logo_rect()
        painter.setOpacity(self.opacity)
        painter.drawPixmap(box.toRect(), self.logo)
        painter.setOpacity(1.0)

        for kind, position in self._guides:
            painter.setPen(QPen(QColor(GUIDE), 1, Qt.DashLine))
            if kind == "v":
                x = frame.x() + frame.width() * position / 100.0
                painter.drawLine(QPointF(x, frame.top()), QPointF(x, frame.bottom()))
            else:
                y = frame.y() + frame.height() * position / 100.0
                painter.drawLine(QPointF(frame.left(), y), QPointF(frame.right(), y))

        painter.setPen(QPen(QColor(OUTLINE), 1.5, Qt.DashLine))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(box)
        painter.setPen(QPen(QColor(OUTLINE), 1))
        painter.setBrush(QColor(HANDLE_FILL))
        for spot in (box.topLeft(), box.topRight(), box.bottomLeft(), box.bottomRight()):
            painter.drawRect(QRectF(spot.x() - HANDLE / 2, spot.y() - HANDLE / 2,
                                    HANDLE, HANDLE))
        painter.end()

    @staticmethod
    def _paint_placeholder_frame(painter: QPainter, frame: QRectF) -> None:
        """Khung mẫu khi chưa nạp được ảnh nền: nền tối kèm lưới chia ba."""
        painter.fillRect(frame, QColor("#0f172a"))
        painter.setPen(QPen(QColor("#1e293b"), 1))
        for step in (1, 2):
            x = frame.x() + frame.width() * step / 3
            y = frame.y() + frame.height() * step / 3
            painter.drawLine(QPointF(x, frame.top()), QPointF(x, frame.bottom()))
            painter.drawLine(QPointF(frame.left(), y), QPointF(frame.right(), y))
