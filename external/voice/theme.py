"""Professional dark theme (high contrast, rounded panels) + inline SVG icons.

No external asset files needed — icons are drawn from inline SVG strings so the
app stays self-contained and looks consistent across machines.
"""
from PySide6.QtCore import QByteArray, Qt, QRectF
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor
from PySide6.QtSvg import QSvgRenderer

# ---------------------------------------------------------------- palette ----
BG_0       = "#0d0f13"   # window background
BG_1       = "#161a21"   # cards / panels
BG_2       = "#1e232c"   # inputs
BG_3       = "#252b36"   # hover / raised
BORDER     = "#2b3340"
BORDER_HI  = "#3a4453"
TEXT       = "#ffffff"
TEXT_DIM   = "#d7e2f0"
TEXT_FAINT = "#aebccd"
ACCENT     = "#4c8bf5"
ACCENT_HI  = "#5f9bff"
ACCENT_DN  = "#3d78db"
GOOD       = "#34c759"
WARN       = "#ff9f0a"
BAD        = "#ff453a"

# ------------------------------------------------------------------ icons ----
# 24x24 stroke icons; "CURRENT" is replaced by the requested color.
_ICONS = {
    "bolt":    '<path d="M13 2 4 14h7l-1 8 9-12h-7l1-8z" fill="CURRENT" stroke="none"/>',
    "mic":     '<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0"/><path d="M12 18v4M8 22h8"/>',
    "wand":    '<path d="M15 4V2M15 10V8M12 7h-2M20 7h-2"/><path d="M9 15 3 21"/><path d="m14 6-9 9 3 3 9-9-3-3z"/>',
    "auto":    '<path d="M12 3v2M12 19v2M3 12h2M19 12h2M6 6l1.5 1.5M16.5 16.5 18 18M18 6l-1.5 1.5M7.5 16.5 6 18"/><circle cx="12" cy="12" r="3.5"/>',
    "play":    '<path d="M8 5v14l11-7L8 5z" fill="CURRENT" stroke="none"/>',
    "stop":    '<rect x="6" y="6" width="12" height="12" rx="2.5" fill="CURRENT" stroke="none"/>',
    "save":    '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><path d="M17 21v-8H7v8M7 3v5h8"/>',
    "folder":  '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/>',
    "gear":    '<circle cx="12" cy="12" r="3.2"/><path d="M19.4 15a1.6 1.6 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.6 1.6 0 0 0-1.8-.3 1.6 1.6 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1A1.6 1.6 0 0 0 8.8 19a1.6 1.6 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.6 1.6 0 0 0 .3-1.8 1.6 1.6 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1A1.6 1.6 0 0 0 4.6 8.8a1.6 1.6 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.6 1.6 0 0 0 1.8.3H9a1.6 1.6 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.6 1.6 0 0 0 1 1.5 1.6 1.6 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.6 1.6 0 0 0-.3 1.8V9a1.6 1.6 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.6 1.6 0 0 0-1.5 1z"/>',
    "chip":    '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3"/>',
    "wave":    '<path d="M3 12h2l2-6 3 14 3-18 3 12 2-4h3"/>',
    "trash":   '<path d="M3 6h18M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6M10 11v6M14 11v6"/>',
    "info":    '<circle cx="12" cy="12" r="9"/><path d="M12 16v-4M12 8h.01"/>',
    "download":'<path d="M12 3v12M7 10l5 5 5-5M5 21h14"/>',
    "voice":   '<path d="M12 3a4 4 0 0 1 4 4v4a4 4 0 0 1-8 0V7a4 4 0 0 1 4-4z"/><path d="M4 11v1a8 8 0 0 0 16 0v-1"/>',
    "tag":     '<path d="M20.6 13.4 12 22l-9-9V3h10l7.6 7.6a2 2 0 0 1 0 2.8z"/><circle cx="7.5" cy="7.5" r="1.5" fill="CURRENT"/>',
    "reset":   '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>',
    "check":   '<path d="M20 6 9 17l-5-5"/>',
}


def svg_icon(name: str, color: str = TEXT, size: int = 22) -> QIcon:
    raw = _ICONS.get(name, "")
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'width="{size}" height="{size}" fill="none" stroke="{color}" '
        f'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">'
        f'{raw.replace("CURRENT", color)}</svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    renderer.render(p, QRectF(0, 0, size, size))
    p.end()
    return QIcon(pix)


# --------------------------------------------------------------- stylesheet --
def stylesheet() -> str:
    qss = """
    * { font-family: "Segoe UI", "Inter", sans-serif; font-size: 14px; color: TEXT; }
    QMainWindow, QDialog { background: BG_0; }
    QScrollArea#ParamsScroll, QScrollArea#ParamsScroll QWidget#qt_scrollarea_viewport,
    QWidget#ParamsContent { background: BG_0; border: none; }
    QWidget#Card {
        background: BG_1; border: 1px solid BORDER; border-radius: 12px;
    }
    QLabel#CardTitle { font-size: 12px; font-weight: 700; color: TEXT_DIM;
        letter-spacing: 1px; }
    QLabel#Hint { color: TEXT_FAINT; font-size: 12px; }
    QLabel#Section { color: TEXT_DIM; font-size: 12px; font-weight: 600;
        letter-spacing: .5px; }

    /* text inputs */
    QPlainTextEdit, QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
        background: BG_2; border: 1px solid BORDER; border-radius: 9px;
        padding: 8px 10px; selection-background-color: ACCENT;
        selection-color: #ffffff; color: #ffffff;
    }
    QPlainTextEdit:focus, QLineEdit:focus, QSpinBox:focus,
    QDoubleSpinBox:focus, QComboBox:focus { border: 1px solid ACCENT; }
    QComboBox::drop-down { border: none; width: 22px; }
    QComboBox QAbstractItemView {
        background: BG_0; color: #ffffff; border: 2px solid ACCENT;
        border-radius: 8px; selection-background-color: ACCENT_DN;
        selection-color: #ffffff; outline: none; padding: 4px;
    }
    QComboBox QAbstractItemView::item { color: #ffffff; min-height: 28px; padding: 4px 7px; }
    QListView#VoiceCompleterPopup { background: BG_0; color: #ffffff;
        border: 2px solid ACCENT; outline: none; }
    QListView#VoiceCompleterPopup::item { background: BG_0; color: #ffffff;
        min-height: 30px; padding: 5px 8px; }
    QListView#VoiceCompleterPopup::item:hover { background: BG_3; color: #ffffff; }
    QListView#VoiceCompleterPopup::item:selected { background: ACCENT_DN; color: #ffffff; }
    QTableWidget {
        background: BG_1; alternate-background-color: BG_0;
        border: 1px solid BORDER; border-radius: 9px;
        gridline-color: BORDER; selection-background-color: BG_3;
        selection-color: TEXT; outline: none;
    }
    QTableWidget::item { padding: 6px; }
    QHeaderView::section {
        background: BG_2; color: TEXT_DIM; border: none;
        border-right: 1px solid BORDER; border-bottom: 1px solid BORDER;
        padding: 8px 6px; font-weight: 700;
    }
    QTableCornerButton::section { background: BG_2; border: 1px solid BORDER; }
    QToolTip { background: BG_0; color: #ffffff; border: 1px solid ACCENT;
        padding: 6px; }
    QSpinBox::up-button, QSpinBox::down-button,
    QDoubleSpinBox::up-button, QDoubleSpinBox::down-button { width: 0; border: none; }

    /* buttons */
    QPushButton {
        background: BG_2; border: 1px solid BORDER_HI; border-radius: 9px;
        padding: 8px 14px; color: TEXT; font-weight: 600;
    }
    QPushButton:hover { background: BG_3; border-color: ACCENT; }
    QPushButton:pressed { background: BG_1; }
    QPushButton:disabled { color: TEXT_FAINT; border-color: BORDER; }
    QPushButton#Primary {
        background: ACCENT; border: 1px solid ACCENT; color: #ffffff;
        padding: 11px 18px; font-size: 15px; font-weight: 700;
    }
    QPushButton#Primary:hover { background: ACCENT_HI; border-color: ACCENT_HI; }
    QPushButton#Primary:pressed { background: ACCENT_DN; }
    QPushButton#Primary:disabled { background: BG_2; color: TEXT_FAINT;
        border-color: BORDER; }
    QPushButton#Ghost { background: transparent; border: 1px solid BORDER; }
    QPushButton#Ghost:hover { border-color: ACCENT; background: BG_2; }
    QPushButton#Chip {
        background: BG_2; border: 1px solid BORDER; border-radius: 14px;
        padding: 5px 12px; font-size: 12px; font-weight: 600; color: TEXT_DIM;
    }
    QPushButton#Chip:hover { border-color: ACCENT; color: TEXT; }

    /* mode segmented buttons */
    QPushButton#Seg {
        background: transparent; border: 1px solid transparent;
        border-radius: 8px; padding: 9px 10px; color: TEXT_DIM; font-weight: 600;
        text-align: left;
    }
    QPushButton#Seg:hover { background: BG_2; color: TEXT; }
    QPushButton#Seg:checked {
        background: BG_2; border: 1px solid ACCENT; color: TEXT;
    }

    /* sliders */
    QSlider::groove:horizontal { height: 5px; background: BG_3; border-radius: 3px; }
    QSlider::sub-page:horizontal { background: ACCENT; border-radius: 3px; }
    QSlider::handle:horizontal {
        background: #ffffff; width: 16px; height: 16px; margin: -6px 0;
        border-radius: 8px; border: 3px solid ACCENT;
    }
    QSlider::handle:horizontal:hover { border-color: ACCENT_HI; }

    /* checkbox */
    QCheckBox { spacing: 8px; }
    QCheckBox::indicator {
        width: 18px; height: 18px; border-radius: 5px;
        border: 1px solid BORDER_HI; background: BG_2;
    }
    QCheckBox::indicator:checked { background: ACCENT; border-color: ACCENT; }

    /* toolbar */
    QToolBar { background: BG_1; border-bottom: 1px solid BORDER; spacing: 4px;
        padding: 6px 8px; }
    QToolBar QToolButton {
        background: transparent; border: 1px solid transparent; border-radius: 8px;
        padding: 6px 10px; color: TEXT; font-weight: 600;
    }
    QToolBar QToolButton:hover { background: BG_2; border-color: BORDER_HI; }
    QToolBar QToolButton:pressed { background: BG_3; }

    /* status bar */
    QStatusBar { background: BG_1; border-top: 1px solid BORDER; color: TEXT_DIM; }
    QStatusBar::item { border: none; }

    /* progress */
    QProgressBar {
        background: BG_2; border: 1px solid BORDER; border-radius: 6px;
        height: 8px; text-align: center;
    }
    QProgressBar::chunk { background: ACCENT; border-radius: 5px; }

    /* tabs (pill style) */
    QTabWidget::pane { border: 1px solid BORDER; border-radius: 10px;
        background: BG_1; top: -1px; }
    QTabBar { qproperty-drawBase: 0; }
    QTabBar::tab {
        background: BG_0; color: TEXT_DIM; padding: 8px 15px; margin-right: 5px;
        margin-bottom: 7px; border: 1px solid BORDER; border-radius: 8px;
        font-weight: 600;
    }
    QTabBar::tab:selected { background: ACCENT; color: #ffffff; border-color: ACCENT; }
    QTabBar::tab:hover:!selected { background: BG_2; color: TEXT; }

    /* voice list rows */
    QWidget#VoiceRow { border: 1px solid BORDER; border-radius: 8px; background: BG_2; }
    QPushButton#Star {
        background: transparent; border: none; color: TEXT_FAINT;
        font-size: 17px; padding: 0; min-width: 26px; max-width: 26px;
    }
    QPushButton#Star:hover { color: WARN; }

    /* scrollbars */
    QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
    QScrollBar::handle:vertical { background: BORDER_HI; border-radius: 5px;
        min-height: 30px; }
    QScrollBar::handle:vertical:hover { background: TEXT_FAINT; }
    QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
    QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
    QScrollBar::handle:horizontal { background: BORDER_HI; border-radius: 5px;
        min-width: 30px; }

    QSplitter::handle { background: transparent; }
    QToolTip { background: BG_3; color: TEXT; border: 1px solid BORDER_HI;
        border-radius: 6px; padding: 5px 8px; }
    """
    for k, v in {
        "BG_0": BG_0, "BG_1": BG_1, "BG_2": BG_2, "BG_3": BG_3,
        "BORDER_HI": BORDER_HI, "BORDER": BORDER,
        "TEXT_FAINT": TEXT_FAINT, "TEXT_DIM": TEXT_DIM, "TEXT": TEXT,
        "ACCENT_HI": ACCENT_HI, "ACCENT_DN": ACCENT_DN, "ACCENT": ACCENT,
        "GOOD": GOOD, "WARN": WARN, "BAD": BAD,
    }.items():
        qss = qss.replace(k, v)
    return qss
