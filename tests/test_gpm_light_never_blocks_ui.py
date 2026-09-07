"""Đèn "GPM online" không được phép làm đơ cửa sổ.

Nó được hỏi lại hai giây một lần. Hỏi thẳng trên luồng giao diện thì mỗi lượt
tick là một lần cửa sổ ngồi chờ mạng — và khi GPM treo thật (đường ``_request``
cũ: timeout 30 giây, thử lại 2 lần, có nghỉ giữa chừng) thì cả ứng dụng đứng im
hàng phút, đúng lúc người dùng đang cần bấm Dừng.

Hai nửa của cách chữa, cả hai đều được kiểm ở đây:

* ``GPMClient.ping`` trả lời nhanh hoặc thôi — một request, timeout ngắn;
* ``MainWindow`` đẩy lượt hỏi sang luồng khác và chỉ ĐỌC kết quả ở lượt sau.
"""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import httpx
from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig, GpmConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Item
from app.gpm.client import GPMClient
from app.ui.main_window import MainWindow


class _RecordingTransport(httpx.BaseTransport):
    """Đếm số request và ghi lại timeout của từng lượt."""

    def __init__(self, *, fail: bool) -> None:
        self.fail = fail
        self.requests: list[float | None] = []

    def handle_request(self, request):
        timeout = request.extensions.get("timeout") or {}
        self.requests.append(timeout.get("connect"))
        if self.fail:
            raise httpx.ConnectError("GPM chưa bật", request=request)
        return httpx.Response(200, json={"success": True, "data": {}})


def _client(*, fail: bool) -> tuple[GPMClient, _RecordingTransport]:
    config = GpmConfig()
    client = GPMClient(config)
    transport = _RecordingTransport(fail=fail)
    client._client = httpx.Client(base_url=config.base_url, transport=transport)
    return client, transport


def test_ping_asks_once_and_gives_up_instead_of_retrying():
    client, transport = _client(fail=True)
    started = time.monotonic()

    assert client.ping() is False

    # Đường ``_request`` chung thử lại 2 lần kèm nghỉ; ping thì không.
    assert len(transport.requests) == 1
    assert time.monotonic() - started < 1.0


def test_ping_uses_a_short_timeout_not_the_thirty_second_one():
    client, transport = _client(fail=False)

    assert client.ping() is True

    assert transport.requests == [2.0]
    assert GpmConfig().timeout == 30.0        # cài đặt chung giữ nguyên


def test_a_hung_gpm_does_not_freeze_the_window(tmp_path):
    """Tick với một ``gpm_online`` chậm 3 giây vẫn phải trả về ngay lập tức."""
    app = QApplication.instance() or QApplication([])
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "ping.sqlite3")
    db.upsert_item(Item(name="Muc 1", blocks=[Block(type=BlockType.PROMPT)]))

    class _HungRuntime:
        cfg = None
        db = None

        def gpm_online(self):
            time.sleep(3.0)               # GPM treo
            return True

        def cancel_item(self, _item_id):
            pass

        def submit_item(self, item, progress=None, *, fresh=False):
            return None

    runtime = _HungRuntime()
    runtime.cfg, runtime.db = cfg, db
    window = MainWindow(runtime)
    try:
        started = time.monotonic()
        for _ in range(5):
            window._tick()
        assert time.monotonic() - started < 1.0
        # Đúng MỘT lượt hỏi đang bay: các tick sau thấy chưa xong thì bỏ qua
        # chứ không xếp thêm hàng.
        assert window._gpm_probe is not None
    finally:
        window.close()
        app.processEvents()


def test_the_light_shows_the_answer_on_a_later_tick(tmp_path):
    app = QApplication.instance() or QApplication([])
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "ping2.sqlite3")

    class _OnlineRuntime:
        def __init__(self) -> None:
            self.cfg, self.db = cfg, db

        def gpm_online(self):
            return True

        def cancel_item(self, _item_id):
            pass

        def submit_item(self, item, progress=None, *, fresh=False):
            return None

    window = MainWindow(_OnlineRuntime())
    try:
        window._gpm_probe.result(timeout=5)
        window._refresh_gpm()
        assert "online" in window._gpm_lbl.text()
    finally:
        window.close()
        app.processEvents()
