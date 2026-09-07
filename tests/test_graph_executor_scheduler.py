import asyncio
import time
from pathlib import Path

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item, ItemStatus
from app.engine.executor import WorkflowExecutor


def _executor_for(item: Item, tmp_path: Path, events: list[tuple[float, dict]]):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "scheduler.sqlite3")
    db.upsert_item(item)
    executor = WorkflowExecutor(
        db=db,
        gpm=None,
        pm=None,
        cfg=cfg,
        store=None,
        hub=object(),
        progress=lambda event: events.append((time.perf_counter(), dict(event))),
    )
    return executor, db


def _event_time(events, event_type: str, node_id: str) -> float:
    return next(
        timestamp
        for timestamp, event in events
        if event.get("type") == event_type and event.get("node") == node_id
    )


def test_graph_starts_newly_ready_child_while_unrelated_branch_is_running(tmp_path: Path):
    fast_source = Block(type=BlockType.PROMPT, params={"text": "fast"})
    slow_source = Block(type=BlockType.PROMPT, params={"text": "slow"})
    fast_wait = Block(type=BlockType.WAIT, params={"seconds": 0.02})
    slow_wait = Block(type=BlockType.WAIT, params={"seconds": 0.18})
    fast_child = Block(type=BlockType.FILTER, params={})
    item = Item(
        name="parallel-ready",
        blocks=[fast_source, slow_source, fast_wait, slow_wait, fast_child],
        edges=[
            Edge(source=fast_source.id, target=fast_wait.id),
            Edge(source=slow_source.id, target=slow_wait.id),
            Edge(source=fast_wait.id, target=fast_child.id),
        ],
    )
    events: list[tuple[float, dict]] = []
    executor, db = _executor_for(item, tmp_path, events)
    try:
        status = asyncio.run(executor._run_graph(item))
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert _event_time(events, "graph_node_start", fast_child.id) < _event_time(
        events, "graph_node_done", slow_wait.id
    )


def test_graph_fan_in_waits_for_both_branches_and_keeps_edge_order(tmp_path: Path):
    left_source = Block(type=BlockType.PROMPT, params={"text": "left"})
    right_source = Block(type=BlockType.PROMPT, params={"text": "right"})
    left_wait = Block(type=BlockType.WAIT, params={"seconds": 0.08})
    right_wait = Block(type=BlockType.WAIT, params={"seconds": 0.01})
    merge = Block(type=BlockType.MERGE)
    item = Item(
        name="ordered-fan-in",
        blocks=[left_source, right_source, left_wait, right_wait, merge],
        # Route left before right even though the right branch completes first.
        # Packet order must come from these edges, never from whichever
        # scheduler callback happens to publish first.
        edges=[
            Edge(source=left_source.id, target=left_wait.id),
            Edge(source=right_source.id, target=right_wait.id),
            Edge(source=left_wait.id, target=merge.id),
            Edge(source=right_wait.id, target=merge.id),
        ],
    )
    events: list[tuple[float, dict]] = []
    executor, db = _executor_for(item, tmp_path, events)
    try:
        status = asyncio.run(executor._run_graph(item))
        tasks = db.list_tasks(item.id)
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert [task.prompt for task in tasks] == ["left", "right"]
    merge_started = _event_time(events, "graph_node_start", merge.id)
    assert merge_started >= _event_time(events, "graph_node_done", left_wait.id)
    assert merge_started >= _event_time(events, "graph_node_done", right_wait.id)


def test_graph_cancellation_interrupts_long_wait_node(tmp_path: Path):
    source = Block(type=BlockType.PROMPT, params={"text": "wait"})
    wait = Block(type=BlockType.WAIT, params={"seconds": 10})
    item = Item(
        name="cancel-wait",
        blocks=[source, wait],
        edges=[Edge(source=source.id, target=wait.id)],
    )
    events: list[tuple[float, dict]] = []
    executor, db = _executor_for(item, tmp_path, events)

    async def scenario():
        graph_task = asyncio.create_task(executor._run_graph(item))
        while not any(
            event.get("type") == "graph_node_start"
            and event.get("node") == wait.id
            for _, event in events
        ):
            await asyncio.sleep(0)
        executor.cancel()
        return await asyncio.wait_for(graph_task, timeout=0.5)

    try:
        status = asyncio.run(scenario())
    finally:
        db.close()

    assert status == ItemStatus.CANCELLED
    assert any(
        event.get("type") == "item_done"
        and event.get("status") == ItemStatus.CANCELLED.value
        for _, event in events
    )
