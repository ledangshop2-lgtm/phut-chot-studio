import unittest
from unittest.mock import AsyncMock, patch

from app.automation.platforms.flow import FlowBatchMediaDriver


class FlowRandomStepDelayTests(unittest.IsolatedAsyncioTestCase):
    async def test_random_step_delay_uses_millisecond_granularity(self):
        logs = []
        driver = FlowBatchMediaDriver(None, log=logs.append)
        driver._step_delay_min_s = 5.0
        driver._step_delay_max_s = 10.0

        with patch("app.automation.platforms.flow.random.randint", return_value=7384) as randint_mock, \
             patch("app.automation.platforms.flow.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            result = await driver._flow_step_delay("Flow 001", "bấm Bắt đầu tạo")

        self.assertEqual(result, 7.384)
        randint_mock.assert_called_once_with(5000, 10000)
        sleep_mock.assert_awaited_once_with(7.384)
        self.assertTrue(any("7.384s" in line for line in logs))

    async def test_zero_delay_disables_random_wait(self):
        driver = FlowBatchMediaDriver(None)
        driver._step_delay_min_s = 0.0
        driver._step_delay_max_s = 0.0
        with patch("app.automation.platforms.flow.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            result = await driver._flow_step_delay("Flow", "test")
        self.assertEqual(result, 0.0)
        sleep_mock.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
