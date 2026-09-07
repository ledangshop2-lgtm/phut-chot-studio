"""Ảnh nhân vật của node Flow có thể kéo vào từ node khác, không chỉ gán tay.

Yêu cầu: ngoài hai ô "Ảnh nhân vật 1/2" trong cài đặt node, người dùng còn kéo
được ảnh từ GPT (node vẽ ảnh), Truyền tệp, Đổi tên… vào cổng "Ảnh nhân vật".
Tên nhân vật CHÍNH LÀ tên ảnh: ``A.png`` -> nhân vật ``A``.
"""
import asyncio
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.core.config import AppConfig
from app.core.models import Block, BlockType, Edge
from app.engine import executor as executor_module
from app.engine.executor import StageOutput, WorkflowExecutor


class FakeProfileManager:
    def acquire(self, profile_id: str) -> bool:
        return True

    def release(self, profile_id: str, **kwargs) -> None:
        return None


class FakeGpm:
    def start(self, profile_id: str, **kwargs) -> dict:
        return {"remote_debugging_port": 9222}

    def close_profile(self, profile_id: str) -> dict:
        return {}


class FakePage:
    def is_closed(self):
        return False

    async def close(self):
        return None


class FakeContext:
    def __init__(self) -> None:
        self.pages: list[FakePage] = []

    async def new_page(self) -> FakePage:
        page = FakePage()
        self.pages.append(page)
        return page


class FakeHub:
    def __init__(self) -> None:
        self.browser = SimpleNamespace(contexts=[FakeContext()])

    async def connect(self, cdp_url: str):
        return self.browser


class CaptureDriver:
    """Stands in for FlowBatchMediaDriver, recording the characters it got."""

    characters: list = []

    def __init__(self, page, **kwargs):
        self.page = page

    async def run(self, *, profile_id, profile_name, prompts, output_folder,
                  options, character_images=None, warm=False):
        type(self).characters.append(list(character_images or []))
        saved = {}
        for number, _prompt in prompts:
            path = pathlib.Path(output_folder) / f"{number}.mp4"
            path.write_bytes(b"video" * 30_000)   # vượt ngưỡng media thật
            saved[number] = str(path)
        return saved


def make_executor(tmp: pathlib.Path) -> WorkflowExecutor:
    cfg = AppConfig()
    cfg.flow.profile_start_stagger_seconds = 0.0
    cfg.flow.profile_reopen_delay_seconds = 0.0
    cfg.flow.close_profile_after_done = False
    cfg.gpm.auto_close_after_done = False
    ex = WorkflowExecutor(SimpleNamespace(), FakeGpm(), FakeProfileManager(),
                          cfg, SimpleNamespace(), FakeHub())
    ex._flow_output_dir = lambda item, block: tmp        # type: ignore[assignment]
    ex._resolve_flow_pool = lambda: [                    # type: ignore[assignment]
        SimpleNamespace(id="p1", name="Flow")]
    return ex


def run_flow(ex, params: dict, prompts: list[str],
             character_inputs: list[StageOutput] | None = None,
             *, block_type=None):
    item = SimpleNamespace(id="item-1", name="Item 1", output_dir=None)
    block = SimpleNamespace(id="blk-1", params={"create_new_project": True, **params},
                            type=block_type)
    return asyncio.run(ex._run_flow_stage_packets(
        item, block, [StageOutput("\n".join(prompts))], character_inputs))


class FlowCharacterInputTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        CaptureDriver.characters = []
        self.addCleanup(self._tmp.cleanup)

    def image(self, name: str) -> str:
        path = self.tmp / name
        path.write_bytes(b"png")
        return str(path)

    # -- kéo ảnh vào cổng "Ảnh nhân vật" ----------------------------------
    def test_wired_image_becomes_a_character_named_after_the_file(self):
        ex = make_executor(self.tmp)
        image = self.image("A.png")

        with patch.object(executor_module, "FlowBatchMediaDriver", CaptureDriver):
            packets = run_flow(ex, {}, ["p1", "p2"],
                               [StageOutput(image, image)])

        self.assertEqual(len(packets), 2)
        self.assertEqual(CaptureDriver.characters[0], [(image, "A")])

    def test_image_drawn_by_gpt_keeps_only_its_branch_label_as_the_name(self):
        """Ảnh GPT vẽ được app lưu là ``000001_file_01_<nhãn>.png``; phần đánh
        số là của app, tên nhân vật phải là nhãn nhánh người dùng đặt."""
        ex = make_executor(self.tmp)
        image = self.image("000001_file_01_Lan.png")

        with patch.object(executor_module, "FlowBatchMediaDriver", CaptureDriver):
            run_flow(ex, {}, ["p1"], [StageOutput(image, image)])

        self.assertEqual(CaptureDriver.characters[0], [(image, "Lan")])

    def test_image_arriving_on_the_prompt_port_is_used_as_a_character(self):
        """Ảnh không thể làm prompt, nên đừng bỏ lặng lẽ như trước."""
        ex = make_executor(self.tmp)
        image = self.image("B.jpg")
        item = SimpleNamespace(id="item-1", name="Item 1", output_dir=None)
        block = SimpleNamespace(id="blk-1", params={})

        with patch.object(executor_module, "FlowBatchMediaDriver", CaptureDriver):
            asyncio.run(ex._run_flow_stage_packets(
                item, block, [StageOutput("p1"), StageOutput(image, image)]))

        self.assertEqual(CaptureDriver.characters[0], [(image, "B")])

    def test_wired_image_wins_over_the_settings_and_fills_the_free_slot(self):
        ex = make_executor(self.tmp)
        wired = self.image("A.png")
        configured = self.image("B.png")

        with patch.object(executor_module, "FlowBatchMediaDriver", CaptureDriver):
            run_flow(ex, {"character_1_image": configured}, ["p1"],
                     [StageOutput(wired, wired)])

        self.assertEqual(CaptureDriver.characters[0],
                         [(wired, "A"), (configured, "B")])

    def test_settings_name_still_overrides_the_file_name(self):
        ex = make_executor(self.tmp)
        configured = self.image("B.png")

        with patch.object(executor_module, "FlowBatchMediaDriver", CaptureDriver):
            run_flow(ex, {"character_1_image": configured,
                          "character_1_name": "Bảo"}, ["p1"])

        self.assertEqual(CaptureDriver.characters[0], [(configured, "Bảo")])

    def test_the_same_image_is_never_loaded_twice(self):
        ex = make_executor(self.tmp)
        image = self.image("A.png")

        with patch.object(executor_module, "FlowBatchMediaDriver", CaptureDriver):
            run_flow(ex, {"character_1_image": image}, ["p1"],
                     [StageOutput(image, image)])

        self.assertEqual(CaptureDriver.characters[0], [(image, "A")])

    def test_flow_fast_loads_three_characters(self):
        """Nhánh ``r2v`` của API khai ``maxCharacters: 3``, không phải 2.

        Trần 2 là của công cụ Batch Media Master (nó chỉ có hai ô nhân vật);
        áp nó cho đường API là tự bỏ đi một nhân vật mà Google vẫn nhận.
        """
        ex = make_executor(self.tmp)
        images = [self.image(f"{name}.png") for name in ("A", "B", "C")]

        with patch.object(executor_module, "FlowApiDriver", CaptureDriver):
            run_flow(ex, {}, ["p1"],
                     [StageOutput(path, path) for path in images],
                     block_type=BlockType.FLOW_FAST)

        self.assertEqual([name for _, name in CaptureDriver.characters[0]],
                         ["A", "B", "C"])

    def test_flow_fast_still_stops_at_three(self):
        ex = make_executor(self.tmp)
        images = [self.image(f"{name}.png") for name in ("A", "B", "C", "D")]

        with patch.object(executor_module, "FlowApiDriver", CaptureDriver):
            run_flow(ex, {}, ["p1"],
                     [StageOutput(path, path) for path in images],
                     block_type=BlockType.FLOW_FAST)

        self.assertEqual([name for _, name in CaptureDriver.characters[0]],
                         ["A", "B", "C"])

    def test_flow_loads_at_most_two_characters(self):
        ex = make_executor(self.tmp)
        images = [self.image(f"{name}.png") for name in ("A", "B", "C")]

        with patch.object(executor_module, "FlowBatchMediaDriver", CaptureDriver):
            run_flow(ex, {}, ["p1"],
                     [StageOutput(path, path) for path in images])

        self.assertEqual([name for _, name in CaptureDriver.characters[0]],
                         ["A", "B"])

    # -- lỗi cấu hình rõ ràng ---------------------------------------------
    def test_non_image_on_the_character_port_fails_loudly(self):
        ex = make_executor(self.tmp)
        with patch.object(executor_module, "FlowBatchMediaDriver", CaptureDriver):
            with self.assertRaises(RuntimeError) as caught:
                run_flow(ex, {}, ["p1"], [StageOutput("chỉ là chữ")])
        self.assertIn("Ảnh nhân vật", str(caught.exception))

    def test_missing_wired_image_file_fails_loudly(self):
        ex = make_executor(self.tmp)
        ghost = str(self.tmp / "khong-ton-tai.png")
        with patch.object(executor_module, "FlowBatchMediaDriver", CaptureDriver):
            with self.assertRaises(RuntimeError) as caught:
                run_flow(ex, {}, ["p1"], [StageOutput(ghost, ghost)])
        self.assertIn("không thấy ảnh nhân vật", str(caught.exception))


class FlowCharacterPortRoutingTests(unittest.TestCase):
    """Mỗi nhân vật một cổng riêng trên sơ đồ (cổng 2 và cổng 3)."""

    def route(self, edges: list[Edge], results: dict, flow_node: Block) -> dict:
        ex = WorkflowExecutor(SimpleNamespace(), FakeGpm(), FakeProfileManager(),
                              AppConfig(), SimpleNamespace(), FakeHub())
        seen: dict = {}

        async def capture(item, block, inputs, character_inputs=None):
            seen["prompts"] = [p.value for p in inputs]
            seen["characters"] = [p.value for p in (character_inputs or [])]
            return []

        ex._run_flow_stage_packets = capture       # type: ignore[assignment]
        asyncio.run(ex._run_graph_node(
            SimpleNamespace(id="item-1"), flow_node, edges, results))
        return seen

    def test_prompt_port_and_character_ports_are_kept_apart(self):
        prompt_node = Block(type=BlockType.PROMPT)
        image_node = Block(type=BlockType.GPT)
        flow_node = Block(type=BlockType.FLOW)
        edges = [
            Edge(source=prompt_node.id, target=flow_node.id, target_port=0),
            Edge(source=image_node.id, target=flow_node.id, target_port=1),
        ]
        results = {
            prompt_node.id: [[StageOutput("một prompt")]],
            image_node.id: [[StageOutput("A.png", "A.png")]],
        }

        seen = self.route(edges, results, flow_node)

        self.assertEqual(seen["prompts"], ["một prompt"])
        self.assertEqual(seen["characters"], ["A.png"])

    def test_character_order_follows_the_port_not_the_wiring_order(self):
        """Nối 'Nhân vật 2' trước rồi mới nối 'Nhân vật 1' vẫn ra đúng thứ tự."""
        gpt = Block(type=BlockType.GPT)
        flow_node = Block(type=BlockType.FLOW)
        edges = [
            Edge(source=gpt.id, target=flow_node.id, source_port=1, target_port=2),
            Edge(source=gpt.id, target=flow_node.id, source_port=0, target_port=1),
        ]
        results = {gpt.id: [[StageOutput("A.png", "A.png")],
                            [StageOutput("B.png", "B.png")]]}

        seen = self.route(edges, results, flow_node)

        self.assertEqual(seen["characters"], ["A.png", "B.png"])
        self.assertEqual(seen["prompts"], [])


if __name__ == "__main__":
    unittest.main()
