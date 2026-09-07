"""A stuck Flow profile must stay visible in the log instead of going silent.

Two failure modes are covered:

* every navigation line carries the profile name, so a 5-profile run can be
  read (navigation used to be hard-coded to "[Flow]" for every worker);
* a page that never answers a Playwright call times out and says so instead of
  hanging that worker forever with no log line at all.
"""
import asyncio
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from app.automation.platforms.flow import FlowBatchMediaDriver, FlowSetupTimeout


class FakePage:
    def __init__(self, url="https://labs.google/fx/vi/tools/flow"):
        self.url = url
        self.goto = AsyncMock()

    def is_closed(self):
        return False


class FlowProfileVisibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_navigation_logs_use_the_running_profile_name(self):
        logs = []
        driver = FlowBatchMediaDriver(FakePage(), log=logs.append)
        driver._name = "Flow 002"
        driver._step_delay_min_s = 0.0
        driver._step_delay_max_s = 0.0

        with patch.object(driver, "_flow_step_delay", new=AsyncMock(return_value=0.0)) as delay:
            await driver._goto("https://labs.google/fx/vi/tools/flow", 5.0)

        self.assertEqual(delay.await_args.args[0], "Flow 002")

    async def test_navigation_retry_log_names_the_profile(self):
        logs = []
        page = FakePage()
        page.goto = AsyncMock(side_effect=[RuntimeError("net::ERR_INVALID_AUTH_CREDENTIALS"), None])
        driver = FlowBatchMediaDriver(page, log=logs.append)
        driver._name = "Flow 003"

        with patch.object(driver, "_flow_step_delay", new=AsyncMock(return_value=0.0)), \
             patch("app.automation.platforms.flow.asyncio.sleep", new=AsyncMock()):
            await driver._goto("https://labs.google/fx/vi/tools/flow", 5.0)

        self.assertTrue(any("[Flow 003]" in line and "goto" in line for line in logs), logs)
        self.assertTrue(any("[Flow 003]" in line and "thành công sau 2 lần" in line
                            for line in logs), logs)

    async def test_unresponsive_page_call_times_out_and_logs(self):
        logs = []
        driver = FlowBatchMediaDriver(FakePage(), log=logs.append)
        driver._name = "Flow 002"

        async def never_answers():
            await asyncio.sleep(30)
            return "unreachable"

        result = await driver._guarded(
            never_answers(), what="dò nút 'Dự án mới'", timeout_s=1.0, default="fallback")

        self.assertEqual(result, "fallback")
        self.assertTrue(any("[Flow 002]" in line and "không phản hồi" in line
                            for line in logs), logs)

    async def test_setup_that_never_finishes_raises_instead_of_hanging(self):
        """The setup steps retry forever by design, so only the deadline can tell
        'still working' from 'this Chrome/proxy is dead'."""
        logs = []
        page = FakePage(url="about:blank")

        async def never_loads(*_args, **_kwargs):
            await asyncio.sleep(3600)

        page.goto = never_loads
        driver = FlowBatchMediaDriver(page, log=logs.append)

        with patch("app.automation.platforms.flow.MIN_SETUP_TIMEOUT_S", 0.5):
            with self.assertRaises(FlowSetupTimeout) as caught:
                await driver.run(
                    profile_id="p1",
                    profile_name="Flow 002",
                    prompts=[(51, "prompt")],
                    output_folder=tempfile.mkdtemp(),
                    options={"setup_timeout_seconds": 0.5,
                             "random_step_delay_min_seconds": 0.0,
                             "random_step_delay_max_seconds": 0.0,
                             "page_delay_seconds": 0.0},
                )

        message = str(caught.exception)
        self.assertIn("điều hướng Flow", message)
        self.assertIn("đóng hẳn profile", message)

    async def test_guarded_returns_value_when_page_answers(self):
        driver = FlowBatchMediaDriver(FakePage(), log=lambda _m: None)

        async def answers():
            return ["card"]

        self.assertEqual(
            await driver._guarded(answers(), what="quét", timeout_s=5.0, default=None),
            ["card"])


if __name__ == "__main__":
    unittest.main()
