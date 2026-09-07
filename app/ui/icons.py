"""Local Lucide SVGs rendered in the active Qt palette, including dark/light."""
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .theme import active_palette

_ROOT = Path(__file__).resolve().parents[2] / "assets" / "icons" / "lucide"


def icon(name: str, color: str | None = None) -> QIcon:
    return _render(name, color or active_palette()["fg"])


@lru_cache(maxsize=160)
def _render(name: str, color: str) -> QIcon:
    source = (_ROOT / f"{name}.svg").read_text(encoding="utf-8")
    svg = QSvgRenderer(QByteArray(source.replace("currentColor", color).encode()))
    result = QIcon()
    for size in (16, 20, 24, 32, 48):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        svg.render(painter)
        painter.end()
        result.addPixmap(pixmap)
    return result
