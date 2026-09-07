"""A long EDIT render must prove it is alive, in the log and on the node.

Before this, rendering could run for many minutes while the log printed nothing
and the graph showed only a status dot, so a slow render was indistinguishable
from a hung one.
"""
import asyncio
import time
import unittest
from types import SimpleNamespace

from app.core.config import AppConfig
from app.engine.executor import WorkflowExecutor
from app.ui.graph_editor import _progress_badge


def make_executor():
    return WorkflowExecutor(
        SimpleNamespace(), SimpleNamespace(), SimpleNamespace(),
        AppConfig(), SimpleNamespace(), SimpleNamespace(),
    )


class EditHeartbeatTests(unittest.IsolatedAsyncioTestCase):
    async def test_heartbeat_keeps_logging_while_a_step_runs(self):
        ex = make_executor()
        state = {"detail": "frame 120/3000"}
        with self.assertLogs("phutchot.executor", level="INFO") as captured:
            beat = ex._start_heartbeat("EDIT", state, every=0.05)
            await asyncio.sleep(0.13)
            state["detail"] = "frame 900/3000"
            await asyncio.sleep(0.12)
            await ex._stop_heartbeat(beat)

        lines = [record.getMessage() for record in captured.records]
        self.assertGreaterEqual(len(lines), 3)
        self.assertTrue(any("EDIT đang chạy" in line for line in lines), lines)
        self.assertTrue(any("frame 120/3000" in line for line in lines), lines)
        self.assertTrue(any("frame 900/3000" in line for line in lines), lines)

    async def test_heartbeat_stops_and_does_not_leak_a_task(self):
        ex = make_executor()
        beat = ex._start_heartbeat("EDIT", {"detail": "x"}, every=0.05)
        await ex._stop_heartbeat(beat)
        self.assertTrue(beat.cancelled() or beat.done())

    def test_progress_payload_becomes_a_readable_line(self):
        ex = make_executor()
        self.assertEqual(ex._edit_progress_text({"stage": "render", "percent": 42.6}),
                         "render 42%")
        self.assertEqual(ex._edit_progress_text({"stage": "ghép", "done": 3, "total": 9}),
                         "ghép 3/9")
        self.assertEqual(ex._edit_progress_text({}), "render")

    def test_encoder_plan_and_fallback_are_visible(self):
        ex = make_executor()
        self.assertEqual(
            ex._edit_progress_text({
                "stage": "plan", "width": 3840, "height": 2160,
                "fps": 24, "encoder": "nvenc",
            }),
            "kế hoạch 3840×2160 · 24 FPS · encoder NVENC",
        )
        retry = ex._edit_progress_text({
            "stage": "retry_nvenc", "failed_percent": 81,
            "msg": "EncodePicture failed",
        })
        self.assertIn("NVENC lỗi ở 81%", retry)
        self.assertIn("thử lại NVENC", retry)
        fallback = ex._edit_progress_text({
            "stage": "fallback_x264", "failed_percent": 30,
        })
        self.assertIn("CPU veryfast", fallback)

    def test_elapsed_text_switches_to_minutes(self):
        ex = make_executor()
        now = time.monotonic()
        self.assertEqual(ex._elapsed_text(now - 9), "9s")
        self.assertEqual(ex._elapsed_text(now - 125), "2m05s")

    def test_checkpoint_retry_explicitly_says_only_failed_segment_restarts(self):
        ex = make_executor()
        line = ex._edit_progress_text({
            "stage": "retry_checkpoint", "chunk": 8, "chunks": 14,
            "failed_percent": 94,
        })
        self.assertIn("checkpoint 8/14", line)
        self.assertIn("chỉ thử lại đoạn này", line)

        reused = ex._edit_progress_text({
            "stage": "checkpoint", "done": 7, "total": 14,
            "reused": True, "percent": 47,
        })
        self.assertIn("đã dùng lại", reused)


class ProgressBadgeTests(unittest.TestCase):
    def test_badge_prefers_counts_then_percent(self):
        self.assertEqual(_progress_badge({"completed": 37, "total": 124}), "37/124")
        self.assertEqual(_progress_badge({"stage": "render", "percent": 8}), "8%")
        self.assertEqual(_progress_badge({"stage": "render"}), "…")


if __name__ == "__main__":
    unittest.main()
