"""Hệ thiết kế của app: bảng màu, thang chữ, và stylesheet đầy đủ trạng thái.

Nguyên tắc ở đây:

* **Bề mặt xếp lớp.** Nền cửa sổ tối nhất, thẻ nổi lên một bậc, thẻ được trỏ vào
  nổi thêm một bậc nữa. Nhờ vậy mắt biết ngay cái gì bấm được.
* **Mọi thứ bấm được đều có đủ bốn trạng thái**: thường / trỏ vào / đang bấm /
  bị khoá — cộng thêm vòng sáng khi bàn phím focus vào. Thiếu một trạng thái là
  người dùng bấm mà không biết đã bấm trúng chưa.
* **Ba bậc nút.** Chính (nền accent) → phụ (viền) → mờ (không viền, chỉ hiện khi
  trỏ vào). Một màn hình chỉ nên có một nút bậc chính.
* **Màu nhấn do người dùng chọn** (``cfg.ui.accent``); mọi sắc độ phái sinh
  (nền mờ, viền, vòng focus) đều tự pha ra từ đó nên đổi màu nhấn là cả app đổi
  theo, không chỗ nào bị kẹt màu cũ.
"""
from __future__ import annotations

import pathlib
import tempfile

from app.core.config import UiConfig

# --- bảng màu nền -----------------------------------------------------------
# Tên gọi theo VAI TRÒ chứ không theo màu, nên bản sáng và bản tối dùng chung
# đúng một bộ khoá.
_DARK = {
    "bg": "#0c0f17",          # nền cửa sổ
    "surface": "#151a26",     # thẻ, hộp thoại
    "surface_hi": "#1d2535",  # thẻ khi trỏ vào
    "surface2": "#10141e",    # thanh bên, thanh tiêu đề
    "input": "#1a202b",       # ô nhập, nút phụ
    "input_hi": "#232b39",
    "line": "#262e3d",        # viền thường
    "line_hi": "#3a4557",     # viền khi trỏ vào
    "fg": "#e6eaf2",
    "muted": "#8b95a8",
    "dim": "#606b81",
    "soft": "#1a202b",        # nền chìm (badge, empty state)
    "shadow": "rgba(0, 0, 0, 0.45)",
    "danger": "#f87171",
    "danger_soft": "#2a1a1f",
    "danger_line": "#7f3038",
    "scrim": "rgba(255, 255, 255, 0.04)",
}
_LIGHT = {
    "bg": "#eef1f6",
    "surface": "#ffffff",
    "surface_hi": "#ffffff",
    "surface2": "#f7f9fc",
    "input": "#ffffff",
    "input_hi": "#f2f5fa",
    "line": "#dde3ec",
    "line_hi": "#b9c4d4",
    "fg": "#121823",
    "muted": "#5f6b80",
    "dim": "#8792a5",
    "soft": "#f1f4f9",
    "shadow": "rgba(15, 23, 42, 0.14)",
    "danger": "#dc2626",
    "danger_soft": "#fff1f2",
    "danger_line": "#fca5a5",
    "scrim": "rgba(15, 23, 42, 0.03)",
}

STATUS_COLORS = {
    "draft": "#6b7280", "pending": "#6b7280", "running": "#3b82f6",
    "paused": "#a855f7", "partial": "#f59e0b", "completed": "#22c55e",
    "completed_with_errors": "#f59e0b", "failed": "#ef4444",
    "cancelled": "#6b7280", "success": "#22c55e", "retry": "#f59e0b",
    # Xếp hàng trong lượt Chạy tất cả — cùng tông xanh với "đang chạy" nhưng
    # nhạt hơn, để phân biệt được "sắp tới lượt" với "đang làm".
    "queued": "#64748b",
}


# --- pha màu ----------------------------------------------------------------
def _rgb(value: str) -> tuple[int, int, int]:
    value = value.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    try:
        return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
    except (ValueError, IndexError):
        return 59, 130, 246


def mix(color: str, other: str, weight: float) -> str:
    """Pha *color* vào *other*; weight 0 = toàn *other*, 1 = toàn *color*."""
    weight = max(0.0, min(1.0, weight))
    a, b = _rgb(color), _rgb(other)
    return "#%02x%02x%02x" % tuple(
        round(a[i] * weight + b[i] * (1 - weight)) for i in range(3))


def rgba(color: str, alpha: float) -> str:
    r, g, b = _rgb(color)
    return f"rgba({r}, {g}, {b}, {max(0.0, min(1.0, alpha)):.3f})"


def readable_on(color: str) -> str:
    """Chữ trắng hay chữ đen thì đọc rõ hơn khi đặt trên *color*."""
    r, g, b = _rgb(color)
    return "#0b1017" if (r * 299 + g * 587 + b * 114) / 1000 > 150 else "#ffffff"


def palette(ui: UiConfig) -> dict:
    """Bảng màu đầy đủ, đã pha sẵn mọi sắc độ phái sinh từ màu nhấn."""
    dark = ui.theme == "dark"
    p = dict(_DARK if dark else _LIGHT)
    if ui.background:
        p["bg"] = ui.background
    if ui.foreground:
        p["fg"] = ui.foreground
    accent = ui.accent or "#3b82f6"
    p["accent"] = accent
    p["on_accent"] = readable_on(accent)
    # Sáng lên khi trỏ vào, tối đi khi bấm — cùng một quy tắc cho cả hai bản.
    p["accent_hi"] = mix(accent, "#ffffff", 0.82)
    p["accent_lo"] = mix(accent, "#000000", 0.86)
    p["accent_soft"] = mix(accent, p["bg"], 0.16 if dark else 0.12)
    p["accent_soft_hi"] = mix(accent, p["bg"], 0.28 if dark else 0.20)
    p["accent_line"] = mix(accent, p["bg"], 0.55)
    p["focus"] = rgba(accent, 0.45)
    p["is_dark"] = dark
    return p


def status_pill(color: str, p: dict) -> str:
    """Kiểu cho một viên trạng thái: nền mờ + viền + chữ cùng tông, không chói."""
    tint = mix(color, p["bg"], 0.20 if p["is_dark"] else 0.14)
    line = mix(color, p["bg"], 0.55)
    text = mix(color, p["fg"], 0.80 if p["is_dark"] else 0.72)
    return (f"background:{tint}; color:{text}; border:1px solid {line};"
            "border-radius:9px; padding:2px 10px; font-weight:700;")


# --- mũi tên cho ô chọn / ô số ---------------------------------------------
# Qt bỏ luôn mũi tên mặc định của hệ điều hành ngay khi widget có stylesheet, mà
# stylesheet lại chỉ nhận mũi tên dưới dạng ẢNH. Nên vẽ sẵn ra PNG rồi trỏ vào:
# vẫn đúng màu chủ đề, và bản chép sang máy khác không thiếu tài nguyên nào.
def glyph_icon(kind: str, color: str, size: int = 12) -> str:
    """Vẽ một dấu nhỏ (tick / chấm tròn) ra PNG cho ô tick và nút chọn."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen, QPolygonF

    cache = pathlib.Path(tempfile.gettempdir()) / "phutchot_ui"
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{kind}_{color.lstrip('#')}_{size}.png"
    if not path.exists():
        image = QImage(size, size, QImage.Format_ARGB32)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing)
        if kind == "check":
            pen = QPen(QColor(color), max(1.6, size * 0.16))
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            painter.setPen(pen)
            painter.drawPolyline(QPolygonF([
                QPointF(size * 0.22, size * 0.52),
                QPointF(size * 0.42, size * 0.72),
                QPointF(size * 0.78, size * 0.28),
            ]))
        else:                                   # chấm tròn của nút chọn
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor(color)))
            painter.drawEllipse(QPointF(size / 2, size / 2), size * 0.26, size * 0.26)
        painter.end()
        image.save(str(path))
    return path.as_posix()


def chevron_icon(color: str, direction: str = "down", size: int = 12) -> str:
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF

    cache = pathlib.Path(tempfile.gettempdir()) / "phutchot_ui"
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"chevron_{direction}_{color.lstrip('#')}_{size}.png"
    if not path.exists():
        image = QImage(size, size, QImage.Format_ARGB32)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(color), 1.7)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        mid = size / 2
        drop = 1.9 if direction == "down" else -1.9
        painter.drawPolyline(QPolygonF([
            QPointF(mid - 3.1, mid - drop / 1.6),
            QPointF(mid, mid + drop),
            QPointF(mid + 3.1, mid - drop / 1.6),
        ]))
        painter.end()
        image.save(str(path))
    return path.as_posix()


# Bảng màu đang dùng, để những widget TỰ VẼ thân mình (thẻ có hiệu ứng trỏ
# vào) lấy đúng màu mà không phải chuyền ``cfg`` qua năm tầng constructor.
# ``build_stylesheet`` cập nhật nó, nên hai đường luôn cùng một bảng màu.
_ACTIVE: dict = palette(UiConfig())


def active_palette() -> dict:
    return dict(_ACTIVE)


def build_stylesheet(ui: UiConfig) -> str:
    global _ACTIVE
    p = palette(ui)
    _ACTIVE = p
    a = p["accent"]
    fs = ui.font_size
    small = max(9, fs - 2)
    arrow = chevron_icon(p["muted"])
    arrow_up = chevron_icon(p["muted"], "up")
    check = glyph_icon("check", p["on_accent"], 14)
    dot = glyph_icon("dot", p["on_accent"], 14)
    return f"""
/* ---------- nền chung ---------- */
QWidget {{
    background: {p['bg']}; color: {p['fg']};
    font-size: {fs}px;
    font-family: 'Segoe UI Variable Text', 'Segoe UI', system-ui, sans-serif;
}}
QMainWindow, QDialog {{ background: {p['bg']}; }}
QWidget:disabled {{ color: {p['dim']}; }}

/* ---------- thanh cuộn: mảnh, dày lên khi trỏ vào ---------- */
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{
    background: transparent; width: 12px; margin: 2px 2px 2px 0;
}}
QScrollBar:horizontal {{
    background: transparent; height: 12px; margin: 0 2px 2px 2px;
}}
QScrollBar::handle:vertical {{
    background: {p['line']}; border-radius: 5px; min-height: 36px;
    border: 3px solid transparent; background-clip: padding;
}}
QScrollBar::handle:horizontal {{
    background: {p['line']}; border-radius: 5px; min-width: 36px;
    border: 3px solid transparent; background-clip: padding;
}}
QScrollBar::handle:hover {{ background: {p['line_hi']}; }}
QScrollBar::handle:pressed {{ background: {p['accent_line']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ---------- khung, thẻ, vách ---------- */
QFrame#WorkflowCard, QFrame#TemplateCard {{
    /* Thân thẻ do chính widget tự vẽ (có hiệu ứng trỏ vào mượt), nên ở đây
       chỉ để trong suốt cho khỏi đè lên nét vẽ. */
    background: transparent; border: none;
}}
QFrame#WorkspaceHeader {{
    background: {p['surface2']}; border: 1px solid {p['line']};
    border-radius: 14px;
}}
QFrame#Sidebar {{
    background: {p['surface2']}; border: none;
    border-left: 1px solid {p['line']};
}}
QFrame#Divider {{
    color: {p['line']}; background: {p['line']}; border: none; max-height: 1px;
}}
QFrame#BrandMark {{ background: transparent; border: none; }}

/* ---------- chữ ---------- */
QLabel {{ background: transparent; }}
QLabel#Muted {{ color: {p['muted']}; }}
QLabel#Dim {{ color: {p['dim']}; font-size: {small}px; }}
QLabel#WarningText {{ color: #f59e0b; }}
QLabel#Kicker {{
    color: {p['dim']}; font-size: {small}px; font-weight: 800;
    letter-spacing: 1.4px;
}}
QLabel#SectionTitle {{ font-size: {fs + 6}px; font-weight: 800; letter-spacing: -0.2px; }}
QLabel#BrandName {{ font-size: {fs + 2}px; font-weight: 800; letter-spacing: 0.3px; }}
QLabel#StudioTitle {{ font-size: {fs + 13}px; font-weight: 700; letter-spacing: -0.6px; }}
QFrame#OverviewCard {{
    background: {p['surface']}; border: 1px solid {p['line']}; border-radius: 12px;
}}
QLabel#MetricCaption {{ color: {p['muted']}; font-size: {small}px; letter-spacing: 0.7px; }}
QLabel#MetricValue {{ color: {p['fg']}; font-size: {fs + 15}px; font-weight: 700; }}
QFrame#PrivacyBar {{
    background: {p['accent_soft']}; border: 1px solid {p['accent_line']}; border-radius: 10px;
}}
QFrame#PrivacyBar QCheckBox {{ background: transparent; font-weight: 600; }}
QLabel#SubTitle {{ font-weight: 700; }}
QLabel#TemplateName {{ font-weight: 700; font-size: {fs + 1}px; }}
QLabel#EmptyState {{
    color: {p['muted']}; background: {p['soft']};
    border: 1px dashed {p['line_hi']}; border-radius: 12px; padding: 18px;
}}
QLabel#CountBadge {{
    color: {p['fg']}; background: {p['soft']}; border: 1px solid {p['line']};
    border-radius: 9px; padding: 1px 8px; font-weight: 800;
    font-size: {small}px;
}}
QLabel#IndexBadge {{
    color: {p['muted']}; background: {p['soft']}; border: 1px solid {p['line']};
    border-radius: 13px; font-weight: 800; font-size: {small}px;
}}
QLabel#StatusChip {{
    color: {p['muted']}; background: {p['soft']}; border: 1px solid {p['line']};
    border-radius: 9px; padding: 2px 10px;
}}

/* ---------- ô nhập ---------- */
QLineEdit, QComboBox, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox {{
    background: {p['input']}; border: 1px solid {p['line']};
    border-radius: 8px; padding: 6px 9px;
    selection-background-color: {a}; selection-color: {p['on_accent']};
}}
QLineEdit:hover, QComboBox:hover, QTextEdit:hover, QPlainTextEdit:hover,
QSpinBox:hover, QDoubleSpinBox:hover {{ border-color: {p['line_hi']}; }}
QLineEdit:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus,
QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {a}; background: {p['surface_hi']};
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled,
QDoubleSpinBox:disabled {{ background: {p['soft']}; color: {p['dim']}; }}
QLineEdit#Title {{
    font-weight: 700; font-size: {fs + 2}px;
    border: 1px solid transparent; background: transparent; padding: 4px 6px;
}}
QLineEdit#Title:hover {{ background: {p['scrim']}; border-color: {p['line']}; }}
QLineEdit#Title:focus {{ border-color: {a}; background: {p['input']}; }}

QComboBox::drop-down {{
    subcontrol-origin: padding; subcontrol-position: center right;
    border: none; width: 24px;
}}
/* CHỈ MỘT luật cho ``::down-arrow``. Thêm biến thể ``:hover``/``:focus`` là Qt
   vẽ mũi tên hai lần — một cái đúng chỗ, một cái nằm chính giữa ô. */
QComboBox::down-arrow {{
    image: url({arrow}); width: 12px; height: 12px;
}}
QComboBox QAbstractItemView {{
    background: {p['surface']}; border: 1px solid {p['line_hi']};
    border-radius: 10px; padding: 4px;
    selection-background-color: {p['accent_soft_hi']};
    selection-color: {p['fg']}; outline: none;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    background: transparent; border: none; width: 18px;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {p['input_hi']}; border-radius: 4px;
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url({arrow_up}); width: 11px; height: 11px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url({arrow}); width: 11px; height: 11px;
}}

/* ---------- nút: ba bậc, đủ bốn trạng thái ---------- */
QPushButton, QToolButton {{
    background: {p['input']}; border: 1px solid {p['line']};
    border-radius: 8px; padding: 6px 12px; min-height: 20px; font-weight: 600;
}}
QPushButton:hover, QToolButton:hover {{
    background: {p['input_hi']}; border-color: {p['line_hi']};
}}
QPushButton:pressed, QToolButton:pressed {{
    background: {p['soft']}; border-color: {p['accent_line']};
    padding-top: 7px; padding-bottom: 5px;     /* cảm giác lún xuống khi bấm */
}}
QPushButton:focus, QToolButton:focus {{ border-color: {a}; outline: none; }}
QPushButton:disabled, QToolButton:disabled {{
    color: {p['dim']}; background: {p['soft']}; border-color: {p['line']};
}}

QPushButton#Primary, QPushButton#RunButton {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                stop:0 {p['accent_hi']}, stop:1 {a});
    color: {p['on_accent']}; border: 1px solid {p['accent_line']};
    font-weight: 800;
}}
QPushButton#Primary:hover, QPushButton#RunButton:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                stop:0 {mix(p['accent_hi'], '#ffffff', 0.88)},
                                stop:1 {p['accent_hi']});
    border-color: {p['accent_hi']};
}}
QPushButton#Primary:pressed, QPushButton#RunButton:pressed {{
    background: {p['accent_lo']}; border-color: {p['accent_lo']};
}}
QPushButton#Primary:disabled, QPushButton#RunButton:disabled {{
    background: {p['soft']}; color: {p['dim']}; border-color: {p['line']};
}}

QPushButton#AccentButton {{
    background: {p['accent_soft']}; border: 1px solid {p['accent_line']};
    color: {p['fg']};
}}
QPushButton#AccentButton:hover {{
    background: {p['accent_soft_hi']}; border-color: {a};
}}
QPushButton#AccentButton:pressed {{ background: {p['accent_soft']}; }}

QPushButton#MiniButton {{
    background: transparent; border: 1px solid {p['line']};
    color: {p['muted']}; padding: 5px 10px; font-weight: 600;
}}
QPushButton#MiniButton:hover {{
    background: {p['input_hi']}; border-color: {p['line']}; color: {p['fg']};
}}
QPushButton#MiniButton:pressed {{ background: {p['soft']}; }}
QPushButton#MiniButton:disabled {{ background: transparent; color: {p['dim']}; }}

QPushButton#DangerButton {{
    background: transparent; border: 1px solid {p['line']};
    color: {p['muted']}; padding: 5px 10px;
}}
QPushButton#DangerButton:hover {{
    background: {p['danger_soft']}; border-color: {p['danger_line']};
    color: {p['danger']};
}}
QPushButton#DangerButton:pressed {{ background: {p['danger_soft']}; }}
QPushButton#DangerButton:disabled {{
    border-color: transparent; color: {p['dim']}; background: transparent;
}}

/* ---------- tiến trình ---------- */
QProgressBar {{
    border: none; border-radius: 4px; background: {p['soft']};
    text-align: center; color: {p['muted']};
}}
QProgressBar#SlimProgress {{
    border-radius: 4px; background: {p['soft']};
    min-height: 8px; max-height: 8px;
}}
QProgressBar#SlimProgress::chunk {{ border-radius: 4px; }}

/* ---------- ô tick, nút chọn ---------- */
QCheckBox, QRadioButton {{ background: transparent; spacing: 8px; }}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 17px; height: 17px;
    background: {p['input']}; border: 1px solid {p['line_hi']};
}}
QCheckBox::indicator {{ border-radius: 5px; }}
QRadioButton::indicator {{ border-radius: 9px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{
    border-color: {a}; background: {p['accent_soft']};
}}
QCheckBox::indicator:checked {{
    background: {a}; border-color: {a}; image: url({check});
}}
QRadioButton::indicator:checked {{
    background: {a}; border-color: {a}; image: url({dot});
}}
QCheckBox::indicator:checked:hover, QRadioButton::indicator:checked:hover {{
    background: {p['accent_hi']}; border-color: {p['accent_hi']};
}}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{
    background: {p['soft']}; border-color: {p['line']};
}}

/* ---------- danh sách, bảng ---------- */
QListWidget {{ background: transparent; border: none; outline: none; }}
QListWidget::item {{
    background: {p['input']}; border: 1px solid {p['line']};
    border-radius: 9px; padding: 7px 11px; margin: 2px;
}}
QListWidget::item:hover {{ background: {p['input_hi']}; border-color: {p['line_hi']}; }}
QListWidget::item:selected {{
    background: {p['accent_soft']}; border-color: {a}; color: {p['fg']};
}}

QTableWidget#NodeTable {{
    background: {p['surface']}; border: 1px solid {p['line']};
    border-radius: 12px; gridline-color: {p['line']}; outline: none;
}}
QTableWidget#NodeTable::item {{ padding: 7px 9px; border-bottom: 1px solid {p['line']}; }}
QTableWidget#NodeTable::item:hover {{ background: {p['scrim']}; }}
QTableWidget#NodeTable::item:selected {{
    background: {p['accent_soft']}; color: {p['fg']};
}}
QHeaderView::section {{
    background: {p['surface2']}; color: {p['dim']}; border: none;
    border-bottom: 1px solid {p['line']}; padding: 8px 9px;
    font-weight: 800; font-size: {small}px; letter-spacing: 0.4px;
}}
QHeaderView::section:hover {{ color: {p['fg']}; }}
QTableWidget#NodeTable QWidget {{ background: transparent; }}
QTableCornerButton::section {{ background: {p['surface2']}; border: none; }}

/* ---------- thanh công cụ ---------- */
QToolBar#NavigationRail {{
    background: {p['surface2']}; border: none; border-right: 1px solid {p['line']};
    padding: 12px 6px; spacing: 8px;
}}
QToolBar#NavigationRail QToolButton {{
    color: {p['muted']}; background: transparent; border: 1px solid transparent;
    border-radius: 10px; padding: 10px 4px; min-width: 64px; font-size: {small}px;
}}
QToolBar#NavigationRail QToolButton:hover {{
    color: {p['fg']}; background: {p['accent_soft']}; border-color: {p['accent_line']};
}}
QToolBar#NavigationRail QToolButton:pressed {{ background: {p['accent_soft_hi']}; }}
QToolBar#NavigationRail::separator {{ background: {p['line']}; height: 1px; margin: 8px; }}
QToolBar#MainToolbar {{
    background: {p['surface2']}; border: none;
    border-bottom: 1px solid {p['line']}; spacing: 4px; padding: 7px 10px;
}}
QToolBar#MainToolbar QToolButton {{
    background: transparent; border: 1px solid transparent;
    padding: 6px 11px; color: {p['muted']};
}}
QToolBar#MainToolbar QToolButton:hover {{
    background: {p['input_hi']}; border-color: {p['line']}; color: {p['fg']};
}}
QToolBar#MainToolbar QToolButton:pressed {{
    background: {p['accent_soft']}; border-color: {p['accent_line']};
}}
QToolBar#MainToolbar QToolButton#ToolbarPrimary {{
    background: {a}; color: {p['on_accent']};
    border-color: {p['accent_line']}; font-weight: 800;
}}
QToolBar#MainToolbar QToolButton#ToolbarPrimary:hover {{
    background: {p['accent_hi']}; border-color: {p['accent_hi']};
}}
QToolBar#MainToolbar::separator {{
    background: {p['line']}; width: 1px; margin: 5px 8px;
}}

/* ---------- thanh trạng thái ---------- */
QStatusBar {{
    background: {p['surface2']}; border-top: 1px solid {p['line']};
    color: {p['muted']};
}}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ padding: 0 4px; }}

/* ---------- vách chia ---------- */
QSplitter#WorkspaceSplitter::handle {{ background: {p['line']}; }}
QSplitter#WorkspaceSplitter::handle:hover {{ background: {p['accent_line']}; }}
QSplitter#WorkspaceSplitter::handle:pressed {{ background: {a}; }}

/* ---------- thẻ tab ---------- */
QTabWidget::pane {{
    border: 1px solid {p['line']}; border-radius: 12px; top: -1px;
    background: {p['surface']};
}}
QTabBar {{ qproperty-drawBase: 0; }}
QTabBar::tab {{
    background: transparent; border: 1px solid transparent;
    padding: 7px 14px; margin-right: 3px; border-radius: 9px;
    color: {p['muted']}; font-weight: 600;
}}
QTabBar::tab:hover {{ background: {p['input_hi']}; color: {p['fg']}; }}
QTabBar::tab:selected {{
    background: {p['accent_soft']}; border-color: {p['accent_line']};
    color: {p['fg']}; font-weight: 800;
}}

/* ---------- menu ---------- */
QMenuBar {{ background: {p['surface2']}; }}
QMenuBar::item {{ padding: 5px 10px; border-radius: 7px; background: transparent; }}
QMenuBar::item:selected {{ background: {p['input_hi']}; }}
QMenu {{
    background: {p['surface']}; border: 1px solid {p['line_hi']};
    border-radius: 11px; padding: 6px;
}}
QMenu::item {{
    padding: 7px 26px 7px 14px; border-radius: 7px; color: {p['fg']};
}}
QMenu::item:selected {{ background: {p['accent_soft_hi']}; }}
QMenu::item:disabled {{ color: {p['dim']}; }}
QMenu::separator {{ height: 1px; background: {p['line']}; margin: 5px 8px; }}

/* ---------- chú thích khi trỏ vào ---------- */
QToolTip {{
    background: {p['surface']}; color: {p['fg']};
    border: 1px solid {p['line_hi']}; border-radius: 8px;
    padding: 6px 9px; font-size: {small + 1}px;
}}

/* ---------- hộp nhóm ---------- */
QGroupBox {{
    border: 1px solid {p['line']}; border-radius: 12px;
    margin-top: 12px; padding-top: 10px; font-weight: 700;
}}
QGroupBox::title {{
    subcontrol-origin: margin; left: 12px; padding: 0 6px;
    color: {p['dim']}; font-size: {small}px; letter-spacing: 0.8px;
}}
"""
