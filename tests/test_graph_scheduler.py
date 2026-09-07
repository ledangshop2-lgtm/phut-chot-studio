import asyncio

import pytest

from app.engine.graph_scheduler import run_ready_graph


def test_unblocked_child_starts_before_unrelated_slow_branch_finishes():
    events: list[str] = []

    async def scenario():
        async def run_node(node, dependency_results):
            events.append(f"start:{node}")
            if node == "fast":
                await asyncio.sleep(0.01)
            elif node == "slow":
                await asyncio.sleep(0.15)
            events.append(f"done:{node}")
            return f"result:{node}"

        return await run_ready_graph(
            ["fast", "slow", "fast-child"],
            {"fast-child": ["fast"]},
            run_node,
        )

    results = asyncio.run(scenario())

    assert results["fast-child"] == "result:fast-child"
    assert events.index("start:fast-child") < events.index("done:slow")


def test_fan_in_waits_for_every_parent_and_preserves_dependency_order():
    join_dependencies = []
    completed: set[str] = set()

    async def scenario():
        async def run_node(node, dependency_results):
            if node == "left":
                await asyncio.sleep(0.04)
            elif node == "right":
                await asyncio.sleep(0.01)
            elif node == "join":
                assert completed.issuperset({"left", "right"})
                join_dependencies.extend(dependency_results.items())
            completed.add(node)
            return node.upper()

        return await run_ready_graph(
            ["left", "right", "join"],
            {"join": ["right", "left"]},
            run_node,
        )

    asyncio.run(scenario())

    assert join_dependencies == [("right", "RIGHT"), ("left", "LEFT")]


def test_node_failure_cancels_and_awaits_running_siblings():
    sibling_started = asyncio.Event()
    sibling_cleaned = False

    async def scenario():
        async def run_node(node, dependency_results):
            nonlocal sibling_cleaned
            if node == "sibling":
                sibling_started.set()
                try:
                    await asyncio.sleep(10)
                finally:
                    sibling_cleaned = True
            await sibling_started.wait()
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            await run_ready_graph(["failure", "sibling"], {}, run_node)

    asyncio.run(scenario())

    assert sibling_cleaned


def test_cancel_event_interrupts_ready_nodes_and_awaits_cleanup():
    cancel_event = asyncio.Event()
    node_started = asyncio.Event()
    node_cleaned = False

    async def scenario():
        async def run_node(node, dependency_results):
            nonlocal node_cleaned
            node_started.set()
            try:
                await asyncio.sleep(10)
            finally:
                node_cleaned = True

        graph_task = asyncio.create_task(
            run_ready_graph(
                ["waiting"], {}, run_node, cancel_event=cancel_event
            )
        )
        await node_started.wait()
        cancel_event.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(graph_task, timeout=0.5)

    asyncio.run(scenario())

    assert node_cleaned
