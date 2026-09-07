"""Hiệu ứng chuột và thẻ nổi — phần làm app "có cảm giác" chứ không chỉ có màu.

Ba thứ ở đây:

* ``install_interaction_effects`` — một bộ lọc sự kiện gắn vào cả ứng dụng, tự
  đặt con trỏ bàn tay cho MỌI thứ bấm được, kể cả widget sinh ra sau này trong
  các hộp thoại. Không phải nhớ gọi ``setCursor`` ở từng chỗ nữa.
* ``HoverCard`` — thẻ tự vẽ thân mình và nổi lên MƯỢT khi trỏ chuột vào.
  Stylesheet của Qt chỉ đổi trạng thái tức thì, không chuyển dần được; muốn có
  chuyển động thì phải tự vẽ, nên thẻ vẽ tay.
* ``app_icon`` — biểu tượng cửa sổ vẽ bằng code, để trên thanh tác vụ hiện dấu
  của app chứ không phải logo Python.
"""
from __future__ import annotations

from contextlib import contextmanager

from PySide6.QtCore import (
    QEasingCurve, QEvent, QObject, QPropertyAnimation, QRectF, Qt, Property,
)
from PySide6.QtGui import (
    QBrush, QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen,
    QPixmap, QPolygonF,
)
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractSpinBox, QApplication, QComboBox, QFrame, QSlider,
    QTabBar,
)

from . import theme

# Widget thuộc mấy lớp này thì con trỏ thành bàn tay: chúng đều là thứ bấm được.
_HAND_TYPES = (QAbstractButton, QComboBox, QTabBar, QSlider)


class _InteractionFilter(QObject):
    """Đặt con trỏ đúng loại cho mọi widget, kể cả widget tạo ra về sau.

    Bắt ở ``Polish`` — thời điểm Qt hoàn thiện một widget, luôn xảy ra đúng một
    lần và luôn SAU khi widget tự dựng xong. Nhờ vậy widget nào cố ý đặt con trỏ
    riêng (thẻ mục dùng bàn tay mở để báo "cầm lên kéo được") vẫn giữ nguyên,
    vì lớp của chúng không nằm trong danh sách trên.
    """

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Polish and isinstance(obj, _HAND_TYPES):
            obj.setCursor(Qt.PointingHandCursor)
        elif event.type() == QEvent.Polish and isinstance(obj, QAbstractSpinBox):
            obj.setCursor(Qt.IBeamCursor)
        return False


_filter: _InteractionFilter | None = None


def install_interaction_effects(app: QApplication) -> None:
    """Bật con trỏ theo ngữ cảnh + hiệu ứng mờ dần cho menu và chú thích."""
    global _filter
    if _filter is None:
        _filter = _InteractionFilter(app)
        app.installEventFilter(_filter)
    # Menu và tooltip trượt/mờ dần thay vì bật cái độp — khác biệt nhỏ nhưng là
    # thứ phân biệt app thật với một cửa sổ dựng vội.
    for effect in (Qt.UI_AnimateMenu, Qt.UI_FadeMenu, Qt.UI_AnimateCombo,
                   Qt.UI_AnimateTooltip, Qt.UI_FadeTooltip):
        app.setEffectEnabled(effect, True)


@contextmanager
def busy_cursor():
    """Con trỏ đồng hồ cát trong lúc chạy một việc chặn giao diện.

    Đồng bộ profile hay đọc một file Excel lớn mất vài giây; không đổi con trỏ
    thì cửa sổ trông như bị treo và người dùng bấm thêm lần nữa.
    """
    QApplication.setOverrideCursor(Qt.BusyCursor)
    try:
        yield
    finally:
        QApplication.restoreOverrideCursor()


# --------------------------------------------------------------------------- #
class HoverCard(QFrame):
    """Thẻ tự vẽ nền, viền và dải màu trạng thái, có chuyển động khi trỏ vào.

    Lý do phải tự vẽ: stylesheet ``:hover`` của Qt đổi ngay lập tức, còn muốn
    thẻ *nổi dần* lên thì cần một giá trị chạy từ 0 tới 1 theo thời gian.
    ``hoverProgress`` chính là giá trị đó; mọi màu trong ``paintEvent`` đều nội
    suy theo nó.

    Lớp con có thể ghi đè:
        ``rail_color()``  màu dải dọc bên trái (mặc định: màu nhấn)
        ``card_radius``   độ bo góc
    """

    card_radius = 14

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._hover = 0.0
        self._pressed = False
        self.setAttribute(Qt.WA_Hover, True)
        self._anim = QPropertyAnimation(self, b"hoverProgress", self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)

    # -- giá trị chạy 0..1 -------------------------------------------------
    def _get_hover(self) -> float:
        return self._hover

    def _set_hover(self, value: float) -> None:
        value = max(0.0, min(1.0, float(value)))
        if abs(value - self._hover) < 0.001:
            return
        self._hover = value
        self.update()

    hoverProgress = Property(float, _get_hover, _set_hover)

    def _animate_to(self, target: float) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(target)
        self._anim.start()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._animate_to(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._animate_to(0.0)
        super().leaveEvent(event)

    # -- vẽ ----------------------------------------------------------------
    def rail_color(self) -> str:
        """Màu dải dọc mép trái — lớp con thường trả về màu trạng thái."""
        return theme.active_palette()["accent"]

    def paintEvent(self, event) -> None:  # noqa: N802
        p = theme.active_palette()
        t = self._hover
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self.card_radius, self.card_radius)

        # Nền sáng dần lên khi trỏ vào; đang bấm thì chìm lại một chút.
        fill = QColor(theme.mix(p["surface_hi"], p["surface"], t))
        if self._pressed:
            fill = QColor(theme.mix(p["surface"], p["bg"], 0.7))
        painter.fillPath(path, QBrush(fill))

        # Vệt sáng rất mảnh dọc mép trên: thẻ trông như có độ dày.
        gloss = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.top() + 26))
        gloss.setColorAt(0.0, QColor(255, 255, 255, 16 if p["is_dark"] else 0))
        gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillPath(path, QBrush(gloss))

        # Dải màu trạng thái bám mép trái, rõ dần khi trỏ vào.
        rail = QColor(self.rail_color())
        rail.setAlpha(int(70 + 150 * t))
        rail_path = QPainterPath()
        rail_path.addRoundedRect(
            QRectF(rect.left() + 1, rect.top() + 12, 3, rect.height() - 24), 2, 2)
        painter.fillPath(rail_path, QBrush(rail))

        # Viền: xám khi thường, ngả dần sang màu trạng thái khi trỏ vào — pha
        # vừa phải thôi, viền bão hoà nguyên chất trông như báo lỗi.
        border = QColor(theme.mix(self.rail_color(), p["line_hi"], t * 0.55))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(border, 1.0))
        painter.drawPath(path)
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._pressed:
            self._pressed = False
            self.update()
        super().mouseReleaseEvent(event)


# --------------------------------------------------------------------------- #
def app_icon(accent: str | None = None) -> QIcon:
    """Biểu tượng app vẽ bằng code: ô bo góc màu nhấn + tia sét trắng.

    Vẽ ở đây thay vì kèm file .ico để biểu tượng đổi theo màu nhấn người dùng
    chọn, và để bản chép sang máy khác không thiếu tài nguyên.
    """
    p = theme.active_palette()
    base = QColor(accent or p["accent"])
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)

        radius = size * 0.24
        body = QRectF(size * 0.04, size * 0.04, size * 0.92, size * 0.92)
        grad = QLinearGradient(body.topLeft(), body.bottomRight())
        grad.setColorAt(0.0, QColor(theme.mix(base.name(), "#ffffff", 0.72)))
        grad.setColorAt(1.0, QColor(theme.mix(base.name(), "#000000", 0.86)))
        path = QPainterPath()
        path.addRoundedRect(body, radius, radius)
        painter.fillPath(path, QBrush(grad))

        # Tia sét — "phút chót" là chạy nước rút, nên dấu của app là tia sét.
        w, h = size, size
        bolt = QPolygonF([
            QPointF(w * 0.56, h * 0.16), QPointF(w * 0.30, h * 0.55),
            QPointF(w * 0.46, h * 0.55), QPointF(w * 0.42, h * 0.84),
            QPointF(w * 0.70, h * 0.44), QPointF(w * 0.53, h * 0.44),
        ])
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor(255, 255, 255, 240)))
        painter.drawPolygon(bolt)
        painter.end()
        icon.addPixmap(pix)
    return icon
