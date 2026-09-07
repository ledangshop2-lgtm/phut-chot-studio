"""Thả một file node mới vào ``app/nodes/`` là app tự có node đó.

Đây là bài kiểm tra của chính cái bố cục: không sửa ``core/models``, không sửa
``block_schema``, không sửa ``graph_editor``, không sửa ``executor`` — chỉ tạo
đúng một file — mà loại node mới phải có mặt trong enum, trong bảng chọn, trong
bảng tham số, trong hợp đồng vào/ra, đọc/ghi được từ file lưu, và chạy được.

Chạy trong tiến trình con vì registry quét thư mục đúng một lần lúc import.
"""
from __future__ import annotations

import pathlib
import subprocess
import sys
import textwrap
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
NODES_DIR = ROOT / "app" / "nodes"

NEW_NODE = '''
"""Node thử nghiệm chỉ tồn tại trong lúc chạy test."""
from __future__ import annotations

from app.engine.stage import StageOutput
from app.nodes.spec import Category, DataKind, NodeSpec


async def run(ctx):
    suffix = str(ctx.params.get("suffix") or "!")
    return [[StageOutput(f"{packet.value}{suffix}") for packet in ctx.inputs]]


SPEC = NodeSpec(
    type="zz_probe",
    label="Node thử",
    category=Category.TRANSFORM,
    order=999,
    params=(("suffix", "Đuôi thêm vào", "text", "!", None),),
    inputs=("Văn bản",),
    outputs=("Đã thêm đuôi",),
    accepts=frozenset({DataKind.TEXT}),
    produces=DataKind.TEXT,
    replayable_repair=True,
    template_blank={"suffix": ""},
    run=run,
)
'''

CHECK = textwrap.dedent('''
    import asyncio, json

    from app import nodes
    from app.blocks.base import BLOCK_IO
    from app.core.block_schema import BLOCK_LABELS, SCHEMAS
    from app.core.config import AppConfig
    from app.core.models import Block, BlockType, Item
    from app.core.templates import _CLEAR_BY_TYPE
    from app.engine.concurrency import NodeGate
    from app.engine import executor as EX
    from app.nodes import NodeRunContext
    from app.engine.stage import StageOutput

    # 1. Enum tự có thành viên mới, không sửa core/models.
    assert BlockType("zz_probe") is BlockType.ZZ_PROBE

    # 2. Bảng nhãn / tham số / hợp đồng vào-ra / bảng chọn đều có mặt.
    assert BLOCK_LABELS[BlockType.ZZ_PROBE] == "Node thử"
    assert SCHEMAS[BlockType.ZZ_PROBE][0][0] == "suffix"
    assert BLOCK_IO[BlockType.ZZ_PROBE][1].value == "text"
    assert BlockType.ZZ_PROBE in nodes.types()
    assert nodes.input_labels(Block(type=BlockType.ZZ_PROBE)) == ["Văn bản"]
    assert nodes.output_labels(Block(type=BlockType.ZZ_PROBE)) == ["Đã thêm đuôi"]

    # 3. Các tập hành vi trong executor tự nhận node mới.
    assert BlockType.ZZ_PROBE in EX.REPLAYABLE_REPAIR_TYPES

    # 4. Lưu mẫu biết xoá trắng nội dung của node mới.
    assert _CLEAR_BY_TYPE[BlockType.ZZ_PROBE] == {"suffix": ""}

    # 5. Đọc lại từ file lưu (JSON) không bị pydantic chê loại lạ.
    raw = json.dumps({"name": "M", "blocks": [{"type": "zz_probe",
                                               "params": {"suffix": "?"}}]})
    item = Item.model_validate_json(raw)
    assert item.blocks[0].type is BlockType.ZZ_PROBE

    # 6. Executor chạy được node mới qua đúng đường dispatch của registry —
    #    gọi thẳng ``_run_graph_node``, không gọi tắt vào hàm run của node.
    block = item.blocks[0]
    upstream = Block(type=BlockType.PROMPT)
    edge = type("E", (), {"source": upstream.id, "target": block.id,
                          "source_port": 0, "target_port": 0})()

    async def drive():
        engine = EX.WorkflowExecutor.__new__(EX.WorkflowExecutor)
        engine._cancel = asyncio.Event()
        engine._emit = lambda **kwargs: None
        # Trần luồng: node mới không khai gì nên nó là "không giới hạn", nhưng
        # đường dispatch vẫn đi qua van nên hai thứ này phải có mặt.
        engine.cfg = AppConfig()
        engine.node_gate = NodeGate()
        return await engine._run_graph_node(
            item, block, [edge], {upstream.id: [[StageOutput("xin chao")]]})

    ports = asyncio.run(drive())
    assert [p.value for p in ports[0]] == ["xin chao?"], ports

    print("PROBE-OK")
''')


class NewNodeFileIsEnoughTests(unittest.TestCase):
    def test_dropping_one_file_registers_the_node_everywhere(self) -> None:
        probe = NODES_DIR / "zz_probe.py"
        probe.write_text(NEW_NODE, encoding="utf-8")
        try:
            result = subprocess.run(
                [sys.executable, "-c", CHECK], cwd=ROOT, capture_output=True,
                text=True, encoding="utf-8", errors="replace")
        finally:
            probe.unlink(missing_ok=True)
            for cached in (NODES_DIR / "__pycache__").glob("zz_probe.*"):
                cached.unlink(missing_ok=True)
        self.assertIn("PROBE-OK", result.stdout,
                      f"stdout={result.stdout}\nstderr={result.stderr}")

    def test_removing_the_file_removes_the_node(self) -> None:
        """Không còn file thì node biến mất khỏi bảng chọn (enum giữ lại vô hại)."""
        result = subprocess.run(
            [sys.executable, "-c",
             "from app import nodes;"
             "print([s.type for s in nodes.all_specs()].count('zz_probe'))"],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
            errors="replace")
        self.assertEqual(result.stdout.strip(), "0", result.stderr)


if __name__ == "__main__":
    unittest.main()
