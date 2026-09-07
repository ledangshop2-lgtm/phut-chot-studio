from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from types import SimpleNamespace

import app.nodes  # dynamic BlockType values before DB reads
from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import BlockType
from app.remote.controller import RemoteController
from app.remote.http_server import RemoteHttpServer


class FakeRuntime:
    def __init__(self, tmp_path):
        self.cfg = AppConfig()
        self.cfg.folders.base = str(tmp_path / "output")
        self.cfg.nurture.enabled = False
        self.db = Database(tmp_path / "remote.db")
        self.pm = SimpleNamespace(
            sync=lambda: [],
            set_roles=lambda profile_id, roles: self.db.set_profile_roles(profile_id, roles),
        )
        self._running = []

    def start(self): pass
    def shutdown(self): self.db.close()
    def gpm_online(self): return False
    def profile_backend_ready(self): return False
    def running_items(self): return list(self._running)
    def max_parallel_items(self): return 1
    def begin_run_all_vpn_session(self): pass
    def end_run_all_vpn_session(self): pass
    def cancel_item(self, item_id): pass
    def start_nurture(self, progress=None): pass
    def stop_nurture(self): pass


def request(base, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        base + path, data=data,
        headers={"Content-Type": "application/json"} if data else {},
        method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=5) as response:
        content_type = response.headers.get("Content-Type", "")
        raw = response.read()
        return response.status, (json.loads(raw) if "json" in content_type else raw)


def test_remote_http_crud_and_pwa(tmp_path):
    runtime = FakeRuntime(tmp_path)
    controller = RemoteController(runtime)
    controller.start()
    server = RemoteHttpServer(controller, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.port}"
    try:
        status, health = request(base, "/api/health")
        assert status == 200 and health["ok"]

        status, html = request(base, "/")
        assert status == 200 and b"PH\xc3\x9aT CH\xc3\x93T" in html

        status, created = request(base, "/api/items", {"name": "Điện thoại"})
        item_id = created["item"]["id"]
        assert [b["type"] for b in created["item"]["blocks"]] == [
            BlockType.PROMPT.value, BlockType.GPT.value]

        _, state = request(base, "/api/state")
        assert state["items"][0]["name"] == "Điện thoại"

        _, detail = request(base, f"/api/items/{item_id}")
        detail["item"]["name"] = "Đã sửa trên iPhone"
        _, updated = request(base, f"/api/items/{item_id}/update", detail["item"])
        assert updated["item"]["name"] == "Đã sửa trên iPhone"

        _, duplicate = request(base, f"/api/items/{item_id}/duplicate", {})
        assert duplicate["item"]["id"] != item_id
        assert duplicate["item"]["blocks"][0]["id"] != created["item"]["blocks"][0]["id"]

        request(base, f"/api/items/{item_id}/delete", {})
        _, final = request(base, "/api/state")
        assert len(final["items"]) == 1
    finally:
        server.shutdown()
        controller.shutdown()


def test_remote_rejects_run_without_profile_backend(tmp_path):
    runtime = FakeRuntime(tmp_path)
    controller = RemoteController(runtime)
    created = controller.create_item({"name": "Không có GPM"})
    try:
        controller.run_item(created["item"]["id"])
    except Exception as exc:
        assert "profile" in str(exc).lower()
    else:
        raise AssertionError("run_item must fail closed without a profile backend")
