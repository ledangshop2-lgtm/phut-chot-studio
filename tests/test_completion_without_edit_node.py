"""Sơ đồ KHÔNG có Ghép video/Đổi tên vẫn phải được coi là "đã xong".

Trước đây "đích vật liệu" chỉ có hai loại node: Ghép video và Đổi tên. Mục chỉ
chạy Flow lấy video (rồi ghi tiếp vào một file .txt) không có node nào trong hai
loại đó, nên ``item_has_completed_local_output`` luôn trả False — và **"Chạy
tất cả" chạy lại mục đó mãi mãi** dù 150 video đã nằm đủ trên đĩa. Nhóm test này
giữ đường sửa: đích của sơ đồ như vậy là node BỀN cuối cùng của mỗi nhánh.
"""
from __future__ import annotations

import app.nodes  # nạp registry trước khi dựng Block
from app.core.config import AppConfig
from app.core.models import Block, BlockType, Edge, Item, ItemStatus
from app.engine.item_completion import (
    completion_anchors, item_has_completed_local_output, mark_item_completed,
    record_anchor_completion,
)


def _put(item, cfg, block, name: str, payload: bytes = b"x" * 500):
    """Đặt một file kết quả vào ĐÚNG thư mục mà file node khai báo.

    Gọi thẳng công thức trong ``NodeSpec`` chứ không qua ``node_result_dirs``:
    hàm kia lọc bỏ thư mục chưa tồn tại, mà ở đây ta đang tạo ra nó.
    """
    folder = app.nodes.spec_of(block).result_dirs(item, block, cfg)[0]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(payload)
    return path


def _cfg(tmp_path):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    return cfg


def _flow_item(name="31"):
    """Sơ đồ giống mục '31' thật: prompt → GPT → Flow Fast, và GPT → ghi file."""
    prompt = Block(type=BlockType.PROMPT, params={"text": "kịch bản"})
    gpt = Block(type=BlockType.GPT)
    flow = Block(type=BlockType.FLOW_FAST)
    tail_gpt = Block(type=BlockType.GPT)
    append = Block(type=BlockType.APPEND_FILE, params={"target": "af.txt"})
    item = Item(name=name, blocks=[prompt, gpt, flow, tail_gpt, append], edges=[
        Edge(source=prompt.id, target=gpt.id),
        Edge(source=gpt.id, target=flow.id),
        Edge(source=prompt.id, target=tail_gpt.id),
        Edge(source=tail_gpt.id, target=append.id),
    ])
    return item, flow, gpt, tail_gpt


def test_terminal_durable_nodes_become_the_anchors():
    item, flow, gpt, tail_gpt = _flow_item()
    anchors = {block.id for block in completion_anchors(item)}
    # Flow Fast và GPT cuối nhánh là đích; GPT ở giữa (chảy vào Flow) thì không.
    assert anchors == {flow.id, tail_gpt.id}
    assert gpt.id not in anchors


def test_edit_or_rename_still_wins_when_the_graph_has_one():
    """Sơ đồ đầy đủ không được đổi hành vi: đích vẫn là Đổi tên, không phải Flow."""
    prompt = Block(type=BlockType.PROMPT)
    flow = Block(type=BlockType.FLOW_FAST)
    edit = Block(type=BlockType.EDIT)
    rename = Block(type=BlockType.RENAME)
    item = Item(name="đủ", blocks=[prompt, flow, edit, rename], edges=[
        Edge(source=prompt.id, target=flow.id),
        Edge(source=flow.id, target=edit.id),
        Edge(source=edit.id, target=rename.id, target_port=1),
    ])
    assert [block.id for block in completion_anchors(item)] == [rename.id]


def test_run_all_skips_the_item_once_the_flow_node_recorded_its_files(tmp_path):
    cfg = _cfg(tmp_path)
    item, flow, _gpt, tail_gpt = _flow_item()
    item.status = ItemStatus.CANCELLED          # nhãn thẻ vẫn bị bỏ qua
    assert not item_has_completed_local_output(item, cfg)

    videos = [_put(item, cfg, flow, f"{index}.mp4", b"video" * 400)
              for index in (1, 2, 3)]
    text = _put(item, cfg, tail_gpt, "1.txt", "nội dung".encode("utf-8"))

    # Executor ghi dấu cho từng node đích khi node đó chạy xong.
    assert record_anchor_completion(item, cfg, flow, videos)
    assert not item_has_completed_local_output(item, cfg)   # còn nhánh GPT
    assert record_anchor_completion(item, cfg, tail_gpt, [text])
    assert item_has_completed_local_output(item, cfg)

    # Mất một file kết quả là mất luôn bằng chứng — phải chạy lại.
    videos[0].unlink()
    assert not item_has_completed_local_output(item, cfg)


def test_marking_done_reads_the_files_already_on_disk(tmp_path):
    """Nút "Đánh dấu đã xong" cho thư mục có từ trước khi app biết ghi dấu."""
    cfg = _cfg(tmp_path)
    item, flow, _gpt, tail_gpt = _flow_item()

    ok, message = mark_item_completed(item, cfg)
    assert not ok and "Chưa thấy kết quả" in message

    for index in (1, 2):
        _put(item, cfg, flow, f"{index}.mp4", b"video" * 400)
    # File nội bộ của app không được tính là kết quả.
    _put(item, cfg, flow, "manifest.json", b"[]")
    _put(item, cfg, tail_gpt, "1.txt", "nội dung".encode("utf-8"))

    ok, message = mark_item_completed(item, cfg)
    assert ok and "2 node đích" in message
    assert item_has_completed_local_output(item, cfg)


def test_changing_the_graph_invalidates_the_mark(tmp_path):
    cfg = _cfg(tmp_path)
    item, flow, _gpt, tail_gpt = _flow_item()
    _put(item, cfg, flow, "1.mp4")
    _put(item, cfg, tail_gpt, "1.txt")
    assert mark_item_completed(item, cfg)[0]
    assert item_has_completed_local_output(item, cfg)

    # Sửa prompt nuôi node đích: kết quả cũ không còn thuộc sơ đồ này nữa.
    item.blocks[0].params["text"] = "kịch bản khác hẳn"
    assert not item_has_completed_local_output(item, cfg)


def test_graph_with_nothing_durable_cannot_be_marked(tmp_path):
    cfg = _cfg(tmp_path)
    prompt = Block(type=BlockType.PROMPT, params={"text": "chỉ có prompt"})
    wait = Block(type=BlockType.WAIT)
    item = Item(name="rỗng", blocks=[prompt, wait],
                edges=[Edge(source=prompt.id, target=wait.id)])
    assert completion_anchors(item) == []
    ok, message = mark_item_completed(item, cfg)
    assert not ok and "chưa có node nào" in message.lower()
    assert not item_has_completed_local_output(item, cfg)
