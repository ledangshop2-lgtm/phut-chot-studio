"""Kho CHỈ được đẩy khi người dùng bấm nút — không có đường nào khác.

Bài này canh đúng một tính chất, và là tính chất dễ vỡ nhất khi ai đó thêm
tính năng sau này: nhịp làm mới của chip Git chạy 2 giây một lần, chạm vào
``git status`` liên tục, nên rất dễ có ngày ai đó nối thêm một lượt push vào
đó "cho tiện". Đẩy lên mạng là việc nhìn thấy được từ bên ngoài; nó phải là
một cái bấm nút, không phải một tác dụng phụ.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from app.core import git_sync
from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Item, ItemStatus
from app.ui.main_window import MainWindow


class _FakeRuntime:
    def __init__(self, cfg, db) -> None:
        self.cfg = cfg
        self.db = db

    def gpm_online(self) -> bool:
        return True

    def cancel_item(self, _item_id) -> None:
        pass

    def submit_item(self, item, progress=None, *, fresh=False):
        return None


@pytest.fixture
def window(tmp_path):
    app = QApplication.instance() or QApplication([])
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    cfg.git.remote_url = "https://example.invalid/kho.git"
    cfg.git.status_seconds = 5.0
    db = Database(tmp_path / "grid.sqlite3")
    db.upsert_item(Item(name="Muc 1", blocks=[Block(type=BlockType.PROMPT)]))
    win = MainWindow(_FakeRuntime(cfg, db))

    # Chặn hẳn đường ra git thật: bài này đếm số lượt đẩy, không chạy lệnh nào.
    win.pushes = []
    win._push_git_now = lambda: win.pushes.append("bấm nút")
    win.git_chip.push_now.disconnect()
    win.git_chip.push_now.connect(win._push_git_now)
    # Kho "có thứ chưa sao lưu" — trạng thái hấp dẫn nhất để lỡ tay tự đẩy.
    win.git_chip.status = git_sync.GitStatus(
        is_repo=True, branch="main", remote_url=cfg.git.remote_url,
        changed=("app/main.py",), ahead=3)
    yield win, cfg
    win.close()
    app.processEvents()
    db.close()


def test_the_status_timer_never_pushes_on_its_own(window):
    """Chạy 200 nhịp đồng hồ với kho đầy thay đổi — vẫn không đẩy lượt nào."""
    win, _cfg = window
    for _ in range(200):
        win._git_status_at = 0.0        # ép mỗi nhịp đều tới hạn làm mới
        win._tick()
    assert win.pushes == []


def test_it_does_not_push_while_an_item_is_running_either(window):
    win, _cfg = window
    for row in win.rows.values():
        row.wf.status = ItemStatus.RUNNING
    for _ in range(50):
        win._git_status_at = 0.0
        win._tick()
    assert win.pushes == []


def test_pressing_the_button_is_what_pushes(window):
    win, _cfg = window
    win.git_chip.push_now.emit()
    assert win.pushes == ["bấm nút"]


def test_no_scheduling_knobs_survive_in_the_config(window):
    """Không còn ô nào để bật lại chế độ tự đẩy — kể cả bằng cách sửa file."""
    win, cfg = window
    for gone in ("auto_push", "auto_push_minutes", "auto_push_only_when_idle"):
        assert not hasattr(cfg.git, gone), f"{gone} vẫn còn trong GitConfig"
    win._open_git()
    panel = win._git_panel
    for gone in ("auto_chk", "auto_min", "idle_chk"):
        assert not hasattr(panel, gone), f"bảng Git vẫn còn ô {gone}"
    panel.close()
