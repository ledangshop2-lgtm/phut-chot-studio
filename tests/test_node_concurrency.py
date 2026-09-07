"""Trần "bao nhiêu node cùng loại chạy một lúc", tính trên TOÀN APP.

Sơ đồ trong một mục vốn đã chạy song song. Cái mới ở đây là hai chuyện:

* mục 1 và mục 2 cùng có node GPT thì cả hai chạy luôn — không ai chờ ai;
* nhưng Voice/Ghép video/Flow phải xếp hàng, vì chúng ăn GPU, encoder, hoặc
  chiếm sạch profile. Chạy hai cái một lúc chậm hơn chạy lần lượt.

Van đếm nằm ở ``app.engine.concurrency``. Nó CỐ Ý không dùng Semaphore: trần
được đọc lại mỗi lần xin chỗ, nên sửa số trong Cài đặt là lượt chờ kế tiếp đã
theo số mới.
"""
from __future__ import annotations

import asyncio

import pytest

from app.core.config import AppConfig
from app.core.models import BlockType
from app.engine.concurrency import (
    NodeGate, default_limits, node_concurrency_key, node_limit,
)


def test_flow_tool_and_flow_fast_share_one_slot():
    """Hai node Flow khác loại vẫn chỉ được một suất: chúng cùng họ "flow"."""
    assert node_concurrency_key(BlockType.FLOW) == "flow"
    assert node_concurrency_key(BlockType.FLOW_FAST) == "flow"


def test_heavy_nodes_are_serialised_and_gpt_is_not():
    cfg = AppConfig()
    assert node_limit(BlockType.GPT, cfg) == ("gpt", 0)        # 0 = vô hạn
    assert node_limit(BlockType.CLAUDE, cfg) == ("claude", 5)
    assert node_limit(BlockType.VOICE, cfg) == ("voice", 1)
    assert node_limit(BlockType.EDIT, cfg) == ("edit", 1)
    assert node_limit(BlockType.FLOW, cfg) == ("flow", 1)
    assert node_limit(BlockType.FLOW_FAST, cfg) == ("flow", 1)


def test_settings_override_the_number_declared_in_the_node_file():
    cfg = AppConfig()
    cfg.concurrency.node_limits = {"claude": 2, "gpt": 3}
    assert node_limit(BlockType.CLAUDE, cfg) == ("claude", 2)
    assert node_limit(BlockType.GPT, cfg) == ("gpt", 3)
    # Khoá lạ trong cấu hình cũ không được làm hỏng gì.
    cfg.concurrency.node_limits = {"khong_ton_tai": 9}
    assert node_limit(BlockType.CLAUDE, cfg) == ("claude", 5)


def test_default_table_covers_every_node_type():
    limits = default_limits()
    assert limits["gpt"] == 0
    assert limits["claude"] == 5
    assert limits["flow"] == 1
    assert limits["voice"] == 1
    assert limits["edit"] == 1


def _peak_tracker():
    state = {"now": 0, "peak": 0}

    async def work(gate: NodeGate, key: str, limit: int, hold: float = 0.02):
        async with gate.hold(key, limit):
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
            await asyncio.sleep(hold)
            state["now"] -= 1

    return state, work


def test_limit_five_never_lets_a_sixth_claude_node_start():
    state, work = _peak_tracker()

    async def scenario():
        gate = NodeGate()
        await asyncio.gather(*(work(gate, "claude", 5) for _ in range(12)))

    asyncio.run(scenario())
    assert state["peak"] == 5


def test_zero_means_unlimited():
    state, work = _peak_tracker()

    async def scenario():
        gate = NodeGate()
        await asyncio.gather(*(work(gate, "gpt", 0) for _ in range(12)))

    asyncio.run(scenario())
    assert state["peak"] == 12


def test_one_gate_shared_by_two_items_still_serialises_the_render():
    """Hai MỤC khác nhau vẫn chung một van — đó mới là điểm của trần này."""
    state, work = _peak_tracker()

    async def scenario():
        gate = NodeGate()          # Runtime giữ đúng một cái cho cả app
        item_one = [work(gate, "edit", 1) for _ in range(3)]
        item_two = [work(gate, "edit", 1) for _ in range(3)]
        await asyncio.gather(*item_one, *item_two)

    asyncio.run(scenario())
    assert state["peak"] == 1


def test_different_keys_do_not_block_each_other():
    state, work = _peak_tracker()

    async def scenario():
        gate = NodeGate()
        await asyncio.gather(work(gate, "edit", 1), work(gate, "voice", 1),
                             work(gate, "flow", 1))

    asyncio.run(scenario())
    assert state["peak"] == 3


def test_a_failing_node_gives_its_slot_back():
    """Node lỗi mà không nhả suất thì cả sơ đồ đứng im — kể cả lượt tự sửa."""
    async def scenario():
        gate = NodeGate()
        with pytest.raises(RuntimeError):
            async with gate.hold("edit", 1):
                raise RuntimeError("render hỏng")
        assert gate.active("edit") == 0
        async with gate.hold("edit", 1):
            assert gate.active("edit") == 1
        assert gate.snapshot() == {}

    asyncio.run(scenario())


def test_cancelling_a_waiting_node_frees_the_queue():
    async def scenario():
        gate = NodeGate()
        started = asyncio.Event()
        release = asyncio.Event()

        async def holder():
            async with gate.hold("voice", 1):
                started.set()
                await release.wait()

        async def waiter():
            async with gate.hold("voice", 1):
                pass

        holding = asyncio.create_task(holder())
        await started.wait()
        blocked = asyncio.create_task(waiter())
        await asyncio.sleep(0)
        blocked.cancel()
        with pytest.raises(asyncio.CancelledError):
            await blocked
        release.set()
        await holding
        assert gate.active("voice") == 0

    asyncio.run(scenario())


def test_load_reports_running_and_queued_so_the_ui_can_say_it():
    """Không nói ra số này thì mọi lượt chờ hợp lệ đọc thành 'app treo'."""
    async def scenario():
        gate = NodeGate()
        started = asyncio.Event()
        release = asyncio.Event()
        seen: dict = {}

        async def holder():
            async with gate.hold("voice", 1):
                started.set()
                await release.wait()

        async def waiter():
            async with gate.hold("voice", 1):
                return None

        holding = asyncio.create_task(holder())
        await started.wait()
        blocked = [asyncio.create_task(waiter()) for _ in range(2)]
        await asyncio.sleep(0.01)
        seen["busy"] = gate.load()
        release.set()
        await asyncio.gather(holding, *blocked)
        seen["idle"] = gate.load()
        return seen

    seen = asyncio.run(scenario())
    assert seen["busy"] == {"voice": (1, 2)}    # 1 đang chạy, 2 xếp hàng
    assert seen["idle"] == {}


def test_cancelling_a_queued_node_does_not_leave_a_ghost_in_the_counter():
    async def scenario():
        gate = NodeGate()
        started = asyncio.Event()
        release = asyncio.Event()

        async def holder():
            async with gate.hold("edit", 1):
                started.set()
                await release.wait()

        async def waiter():
            async with gate.hold("edit", 1):
                return None

        holding = asyncio.create_task(holder())
        await started.wait()
        blocked = asyncio.create_task(waiter())
        await asyncio.sleep(0.01)
        assert gate.waiting("edit") == 1
        blocked.cancel()
        with pytest.raises(asyncio.CancelledError):
            await blocked
        release.set()
        await holding
        return gate.load()

    assert asyncio.run(scenario()) == {}


def test_waiting_is_announced_exactly_once():
    """Người dùng phải thấy 'đang chờ suất', và chỉ thấy MỘT lần cho mỗi node."""
    async def scenario():
        gate = NodeGate()
        notices: list[int] = []
        release = asyncio.Event()
        started = asyncio.Event()

        async def holder():
            async with gate.hold("voice", 1):
                started.set()
                await release.wait()

        async def waiter():
            async with gate.hold("voice", 1, on_wait=lambda: notices.append(1)):
                return None

        holding = asyncio.create_task(holder())
        await started.wait()
        blocked = [asyncio.create_task(waiter()) for _ in range(3)]
        await asyncio.sleep(0.01)
        release.set()
        await asyncio.gather(holding, *blocked)
        return notices

    notices = asyncio.run(scenario())
    # Ba node phải chờ -> ba lời báo, không phải ba lần mỗi node.
    assert notices == [1, 1, 1]
