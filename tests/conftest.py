"""Luật chung cho mọi bài kiểm thử.

Bài test nào chạm vào ``save_config`` mà quên monkeypatch sẽ ghi thẳng đè lên
``config/settings.json`` của máy đang chạy — mất tool_ids của Flow, mất đường
kho nhạc, mất vai trò từng profile. Đặt biến môi trường một lần ở đây là mọi
đường ghi cấu hình trong app đều rơi vào thư mục tạm của phiên test.
"""
from __future__ import annotations

import pytest

from app.core.config import CONFIG_ENV_VAR


@pytest.fixture(autouse=True)
def _config_file_is_disposable(tmp_path, monkeypatch):
    monkeypatch.setenv(CONFIG_ENV_VAR, str(tmp_path / "settings.json"))
