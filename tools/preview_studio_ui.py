"""Render studio UI with disposable sample data; no accounts or real database.

Run: python -m tools.preview_studio_ui
"""
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item, ItemStatus
from app.core.templates import template_from_item
from app.ui.graph_editor import GraphEditor
from app.ui.main_window import MainWindow
from app.ui.theme import build_stylesheet


def main():
    app = QApplication.instance() or QApplication([])
    # Windows' offscreen Qt plugin has no system font database by default.
    for name in ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf"):
        path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name
        if path.exists():
            QFontDatabase.addApplicationFont(str(path))
    out = Path(__file__).resolve().parents[1] / "output" / "ui_review"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["PHUTCHOT_CONFIG"] = str(Path(tmp) / "settings.json")
        class Runtime:
            cfg = AppConfig()
            db = Database(Path(tmp) / "preview.db")
            def gpm_online(self): return False
            def shutdown(self): pass
        rt = Runtime()
        names = ["Nhịp sống Sài Gòn", "Du lịch Đà Lạt", "Chuyện kể mỗi tối",
                 "Kiến thức mỗi ngày", "Khám phá vũ trụ", "Ẩm thực đường phố",
                 "Một phút lịch sử", "Sống chậm cùng bạn"]
        kinds = [BlockType.PROMPT, BlockType.GPT, BlockType.FLOW,
                 BlockType.VOICE, BlockType.EDIT, BlockType.YOUTUBE]
        for index, name in enumerate(names):
            blocks = [Block(type=kind, x=80 + i * 215, y=160) for i, kind in enumerate(kinds)]
            item = Item(name=name, blocks=blocks, edges=[
                Edge(source=a.id, target=b.id) for a, b in zip(blocks, blocks[1:])])
            item.status = [ItemStatus.DRAFT, ItemStatus.COMPLETED,
                           ItemStatus.RUNNING, ItemStatus.FAILED][index % 4]
            rt.db.upsert_item(item)
            if index < 2:
                rt.db.upsert_template(template_from_item(item, name=["Video kể chuyện", "Khám phá & du lịch"][index]))
        with patch("app.ui.git_button.GitChip.refresh"):
            window = MainWindow(rt)
            for mode in ("dark", "light"):
                rt.cfg.ui.theme = mode
                window.setStyleSheet(build_stylesheet(rt.cfg.ui))
                window._refresh_action_icons()
                for width, height in ((1600, 1000), (1366, 768)):
                    window.resize(width, height)
                    window.show()
                    for _ in range(3): app.processEvents()
                    window.grab().save(str(out / f"studio-{mode}-{width}.png"))
                graph = GraphEditor(item, rt.db, rt.cfg, window)
                graph.resize(1400, 680)
                graph.show()
                for _ in range(3): app.processEvents()
                graph.grab().save(str(out / f"graph-{mode}.png"))
                graph.close()
            window.close()
        rt.db.close()
    print(out)


if __name__ == "__main__":
    main()
