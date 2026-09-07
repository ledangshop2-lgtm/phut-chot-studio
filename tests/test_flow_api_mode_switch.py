"""Hai loại node Flow chọn hai đường chạy độc lập."""
from __future__ import annotations

import asyncio
import unittest

from app.automation.platforms.flow import FlowBatchMediaDriver
from app.automation.platforms.flow_api import FlowApiDriver
from app.core.config import AppConfig
from app.core.models import Block, BlockType
from app.engine.executor import WorkflowExecutor


def make_executor() -> WorkflowExecutor:
    """Chỉ dựng đủ phần mà ``_make_flow_driver`` đụng tới."""
    executor = WorkflowExecutor.__new__(WorkflowExecutor)
    executor.cfg = AppConfig()
    executor._cancel = asyncio.Event()
    return executor


class FlowApiModeSwitchTests(unittest.TestCase):
    def test_flag_off_keeps_the_dom_driver(self):
        driver = make_executor()._make_flow_driver(
            None, {"api_mode": False}, progress=None, stall_recovery=None)
        self.assertIsInstance(driver, FlowBatchMediaDriver)

    def test_missing_flag_defaults_to_the_dom_driver(self):
        driver = make_executor()._make_flow_driver(
            None, {}, progress=None, stall_recovery=None)
        self.assertIsInstance(driver, FlowBatchMediaDriver)

    def test_flag_on_uses_the_api_driver(self):
        driver = make_executor()._make_flow_driver(
            None, {"api_mode": True}, progress=None, stall_recovery=None)
        self.assertIsInstance(driver, FlowApiDriver)

    def test_configured_model_keys_reach_the_api_driver(self):
        options = {"api_mode": True,
                   "model_keys": {"Veo 3.1 - Fast": "veo_that"},
                   "image_model_keys": {"Omni Flash": "omni_that"}}
        driver = make_executor()._make_flow_driver(
            None, options, progress=None, stall_recovery=None)
        self.assertEqual(driver._resolve_model("Veo 3.1 - Fast"),
                         ("video", "veo_that"))
        self.assertEqual(driver._resolve_model("Omni Flash"),
                         ("image", "omni_that"))

    def test_both_drivers_share_the_run_signature(self):
        # Executor gọi ``run`` bằng đúng bộ keyword này cho cả hai đường.
        import inspect
        wanted = {"profile_id", "profile_name", "prompts", "output_folder",
                  "options", "character_images", "warm"}
        for cls in (FlowBatchMediaDriver, FlowApiDriver):
            params = set(inspect.signature(cls.run).parameters) - {"self"}
            self.assertTrue(wanted <= params, cls.__name__)

    def test_only_the_api_driver_advertises_the_shared_queue_hook(self):
        """``pull`` là phần THÊM của đường API, không phải chữ ký chung.

        Công cụ Batch Media Master nạp cả danh sách rồi mới bấm chạy, nên không
        nhận thêm prompt giữa chừng được. Executor đọc ``supports_pull`` để biết
        có được truyền móc nối hàng chờ chung hay không — driver nào không có cờ
        thì vẫn được gọi bằng đúng bộ keyword cũ.
        """
        import inspect
        self.assertTrue(FlowApiDriver.supports_pull)
        self.assertIn("pull", inspect.signature(FlowApiDriver.run).parameters)
        self.assertFalse(getattr(FlowBatchMediaDriver, "supports_pull", False))
        self.assertNotIn(
            "pull", inspect.signature(FlowBatchMediaDriver.run).parameters)

    def test_each_node_has_its_own_settings(self):
        from app.core.block_schema import SCHEMAS

        tool_names = {row[0] for row in SCHEMAS[BlockType.FLOW]}
        fast_names = {row[0] for row in SCHEMAS[BlockType.FLOW_FAST]}
        self.assertNotIn("api_mode", tool_names)
        self.assertNotIn("api_mode", fast_names)
        self.assertNotIn("aspect_ratio", tool_names)
        self.assertIn("aspect_ratio", fast_names)
        self.assertIn("reuse_tool_id", tool_names)
        self.assertNotIn("reuse_tool_id", fast_names)

    def test_node_type_selects_driver_and_stale_param_cannot_override_it(self):
        executor = make_executor()
        tool = Block(type=BlockType.FLOW, params={"api_mode": False})
        fast = Block(type=BlockType.FLOW_FAST, params={"api_mode": False})

        tool_options = executor._flow_options(tool)
        fast_options = executor._flow_options(fast)

        self.assertFalse(tool_options["api_mode"])
        self.assertTrue(fast_options["api_mode"])
        self.assertIsInstance(executor._make_flow_driver(
            None, tool_options, progress=None, stall_recovery=None),
            FlowBatchMediaDriver)
        self.assertIsInstance(executor._make_flow_driver(
            None, fast_options, progress=None, stall_recovery=None),
            FlowApiDriver)

    def test_old_checked_flow_node_is_migrated_to_flow_fast(self):
        block = Block.model_validate({
            "type": "flow",
            "params": {"api_mode": True, "aspect_ratio": "9:16"},
        })
        self.assertEqual(block.type, BlockType.FLOW_FAST)
        self.assertNotIn("api_mode", block.params)
        self.assertEqual(block.params["aspect_ratio"], "9:16")


if __name__ == "__main__":
    unittest.main()
