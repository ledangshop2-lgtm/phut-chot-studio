"""Sửa sơ đồ từ điện thoại: thêm node, nối dây, đổi tham số — và lưu lại."""
from __future__ import annotations

import threading

import app.nodes as nodes
from app.core.models import BlockType
from app.remote.controller import RemoteController, RemoteError
from app.remote.http_server import RemoteHttpServer
from tests.test_remote_server import FakeRuntime, request


def _new_block(block_type: str, **params) -> dict:
    return {"id": f"blk_test_{block_type}", "type": block_type, "enabled": True,
            "params": params, "x": 300.0, "y": 40.0}


def test_node_types_carry_everything_the_phone_needs(tmp_path):
    controller = RemoteController(FakeRuntime(tmp_path))
    try:
        by_type = {spec["type"]: spec for spec in controller.node_types()}
        gpt = by_type[BlockType.GPT.value]
        assert gpt["branchable"] and gpt["image_capable"]
        # Đổi loại node ngay trên sơ đồ điện thoại cần biết nhóm tương đương.
        assert set(gpt["swap"]) >= {BlockType.GEMINI.value, BlockType.CLAUDE.value}
        assert ["result_timeout", "Chờ tối đa (giây)", "int", 900, None] in gpt["params"]
        assert by_type[BlockType.PROMPT.value]["category"] == "source"
        assert by_type[BlockType.PROMPT.value]["inputs"] == []
    finally:
        controller.shutdown()


def test_phone_can_add_a_node_wire_it_and_have_it_saved(tmp_path):
    runtime = FakeRuntime(tmp_path)
    controller = RemoteController(runtime)
    server = RemoteHttpServer(controller, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.port}"
    try:
        _, created = request(base, "/api/items", {"name": "Sửa trên iPhone"})
        item = created["item"]
        gpt_id = item["blocks"][1]["id"]
        voice = _new_block(BlockType.VOICE.value)
        item["blocks"].append(voice)
        item["edges"].append({"id": "edge_test", "source": gpt_id, "target": voice["id"],
                              "source_port": 0, "target_port": 0})
        item["blocks"][0]["params"]["text"] = "Xin chào từ điện thoại"
        item["blocks"][0]["x"] = 12.0
        request(base, f"/api/items/{item['id']}/update", item)

        # Đọc lại từ máy chủ: node mới, dây nối và tham số đều còn.
        _, reloaded = request(base, f"/api/items/{item['id']}")
        saved = reloaded["item"]
        assert [b["type"] for b in saved["blocks"]][-1] == BlockType.VOICE.value
        assert saved["blocks"][0]["params"]["text"] == "Xin chào từ điện thoại"
        assert saved["blocks"][0]["x"] == 12.0
        assert [(e["source"], e["target"]) for e in saved["edges"]] == [(gpt_id, voice["id"])]

        # Bảng chi tiết của node mới mở được ngay, chưa chạy lần nào.
        _, detail = request(base, f"/api/items/{item['id']}/nodes/{voice['id']}")
        assert detail["label"] == nodes.label_of(BlockType.VOICE) and detail["status"] == "pending"

        status, served = request(base, "/graph.js")
        assert status == 200 and b"openGraph" in served
    finally:
        server.shutdown()
        controller.shutdown()


def test_library_node_added_from_phone_gets_the_app_wide_default(tmp_path):
    """Kéo node Kho nhạc trên máy là có sẵn đường dẫn; trên điện thoại cũng vậy."""
    runtime = FakeRuntime(tmp_path)
    library = tmp_path / "nhac"
    library.mkdir()
    runtime.cfg.edit.music_library = str(library)
    controller = RemoteController(runtime)
    try:
        created = controller.create_item({"name": "Kho nhạc"})["item"]
        created["blocks"].append(_new_block(BlockType.MUSIC_LIBRARY.value, path=""))
        saved = controller.update_item(created["id"], created)["item"]
        assert saved["blocks"][-1]["params"]["path"] == str(library)
    finally:
        controller.shutdown()


def test_browse_lists_folders_for_path_parameters(tmp_path):
    controller = RemoteController(FakeRuntime(tmp_path))
    try:
        (tmp_path / "kho").mkdir()
        (tmp_path / "bai.mp3").write_bytes(b"x" * 9)
        listing = controller.browse(str(tmp_path))
        names = {entry["name"]: entry for entry in listing["entries"]}
        assert names["kho"]["dir"] is True
        assert names["bai.mp3"]["dir"] is False and names["bai.mp3"]["size"] == 9
        assert listing["parent"] == str(tmp_path.parent)
        # Không đưa đường dẫn nào thì trả về các lối tắt (dự án, kết quả, ổ đĩa).
        assert controller.browse("")["places"]
        try:
            controller.browse(str(tmp_path / "khong-co" / "sau-nua"))
        except RemoteError as exc:
            assert exc.status == 404
        else:
            raise AssertionError("browse phải báo lỗi khi thư mục không tồn tại")
    finally:
        controller.shutdown()


def test_voice_catalog_survives_a_missing_voice_project(tmp_path):
    controller = RemoteController(FakeRuntime(tmp_path))
    try:
        payload = controller.voices()
        assert payload["ok"] and isinstance(payload["voices"], list)
    finally:
        controller.shutdown()
