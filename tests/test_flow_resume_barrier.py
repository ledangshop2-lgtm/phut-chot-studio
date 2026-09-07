"""A completed Flow node must stop resume from rebuilding consumed GPT TXT."""
import asyncio
from pathlib import Path

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item, ItemStatus
from app.engine.executor import StageOutput, WorkflowExecutor
from app.engine.resume import NodeCheckpoint, digest


def _executor(tmp_path: Path, events: list[dict] | None = None):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "barrier.sqlite3")
    executor = WorkflowExecutor(
        db=db, gpm=None, pm=None, cfg=cfg, store=None, hub=object(),
        progress=(lambda event: events.append(dict(event))) if events is not None else None,
    )
    return executor, db


def _complete_flow(executor, item, flow, prompts: list[str], *, modern=True):
    output_dir = executor._flow_output_dir(item, flow)
    min_bytes = executor._min_media_bytes(executor._flow_options(flow))
    for index in range(1, len(prompts) + 1):
        (output_dir / f"{index}.mp4").write_bytes(b"v" * max(min_bytes + 1, 1024))
    extra = ({"barrier_signature": executor._flow_barrier_signature(flow)}
             if modern else None)
    NodeCheckpoint(output_dir, node_id=flow.id, node_type="flow").write(
        signature="legacy-input-signature",
        prompts={index: digest(prompt) for index, prompt in enumerate(prompts, 1)},
        extra=extra,
    )
    return output_dir


def test_complete_flow_prunes_prompt_and_gpt_even_when_gpt_txt_is_missing(tmp_path: Path):
    events: list[dict] = []
    executor, db = _executor(tmp_path, events)
    prompt = Block(type=BlockType.PROMPT, params={"text": "tạo prompt video"})
    gpt = Block(type=BlockType.GPT)
    flow = Block(type=BlockType.FLOW)
    item = Item(name="Flow đã xong", blocks=[prompt, gpt, flow], edges=[
        Edge(source=prompt.id, target=gpt.id),
        Edge(source=gpt.id, target=flow.id),
    ])
    db.upsert_item(item)
    output_dir = _complete_flow(
        executor, item, flow, ["prompt cũ đã được Flow sử dụng"], modern=False)

    try:
        status = asyncio.run(executor._run_graph(item))
        tasks = db.list_tasks(item.id)
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert [Path(task.output_file) for task in tasks] == [output_dir / "1.mp4"]
    skipped = {event.get("node") for event in events
               if event.get("type") == "graph_node_skipped"}
    assert skipped == {prompt.id, gpt.id}
    assert not any(event.get("type") == "stage_start"
                   and event.get("node") == gpt.id for event in events)
    assert any(event.get("type") == "graph_node_done"
               and event.get("node") == flow.id
               and event.get("reason") == "resume_barrier" for event in events)


def test_shared_upstream_still_runs_for_an_unfinished_sibling_branch(tmp_path: Path):
    events: list[dict] = []
    executor, db = _executor(tmp_path, events)
    prompt = Block(type=BlockType.PROMPT, params={"text": "một\nhai"})
    flow = Block(type=BlockType.FLOW)
    split = Block(type=BlockType.SPLIT, params={"mode": "lines"})
    item = Item(name="Hai nhánh", blocks=[prompt, flow, split], edges=[
        Edge(source=prompt.id, target=flow.id),
        Edge(source=prompt.id, target=split.id),
    ])
    db.upsert_item(item)
    _complete_flow(executor, item, flow, ["prompt Flow đã dùng"])

    try:
        status = asyncio.run(executor._run_graph(item))
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert any(event.get("type") == "graph_node_start"
               and event.get("node") == prompt.id for event in events)
    assert not any(event.get("type") == "graph_node_skipped"
                   and event.get("node") == prompt.id for event in events)


def test_partial_flow_is_not_a_barrier_and_changed_flow_settings_invalidate_it(
        tmp_path: Path):
    executor, db = _executor(tmp_path)
    flow = Block(type=BlockType.FLOW)
    item = Item(name="Flow thiếu", blocks=[flow])
    output_dir = executor._flow_output_dir(item, flow)
    min_bytes = executor._min_media_bytes(executor._flow_options(flow))
    (output_dir / "1.mp4").write_bytes(b"v" * max(min_bytes + 1, 1024))
    NodeCheckpoint(output_dir, node_id=flow.id, node_type="flow").write(
        signature="x", prompts={1: digest("p1"), 2: digest("p2")},
        extra={"barrier_signature": executor._flow_barrier_signature(flow)},
    )
    try:
        assert executor._flow_resume_barrier(item, flow) is None

        (output_dir / "2.mp4").write_bytes(b"v" * max(min_bytes + 1, 1024))
        assert executor._flow_resume_barrier(item, flow) is not None
        flow.params["model"] = "một model khác"
        assert executor._flow_resume_barrier(item, flow) is None
        executor._fresh_run = True
        assert executor._flow_resume_barrier(item, flow) is None
    finally:
        db.close()


def test_partial_modern_barrier_resumes_flow_without_rebuilding_gpt(tmp_path: Path):
    events: list[dict] = []
    executor, db = _executor(tmp_path, events)
    source = Block(type=BlockType.PROMPT, params={"text": "nguồn đã dùng"})
    gpt = Block(type=BlockType.GPT)
    flow = Block(type=BlockType.FLOW)
    item = Item(name="Flow chạy tiếp", blocks=[source, gpt, flow], edges=[
        Edge(source=source.id, target=gpt.id),
        Edge(source=gpt.id, target=flow.id),
    ])
    db.upsert_item(item)

    prompts = ["prompt cũ số một", "prompt cũ số hai"]
    output_dir = executor._flow_output_dir(item, flow)
    min_bytes = executor._min_media_bytes(executor._flow_options(flow))
    first = output_dir / "1.mp4"
    first.write_bytes(b"v" * max(min_bytes + 1, 1024))
    NodeCheckpoint(output_dir, node_id=flow.id, node_type="flow").write(
        signature="old-upstream",
        prompts={index: digest(prompt) for index, prompt in enumerate(prompts, 1)},
        extra={
            "barrier_signature": executor._flow_barrier_signature(flow),
            "raw_prompts": prompts,
        },
    )
    resumed: list[tuple[list[str], list[tuple[str, str]] | None]] = []

    async def fake_flow(_item, _block, inputs, _characters,
                        *, resume_characters=None):
        resumed.append(([packet.value for packet in inputs], resume_characters))
        second = output_dir / "2.mp4"
        second.write_bytes(b"v" * max(min_bytes + 1, 1024))
        return [StageOutput(str(first), str(first)),
                StageOutput(str(second), str(second))]

    executor._run_flow_stage_packets = fake_flow  # type: ignore[method-assign]
    try:
        status = asyncio.run(executor._run_graph(item))
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert resumed == [(["\n".join(prompts)], [])]
    assert not any(event.get("type") == "stage_start"
                   and event.get("node") == gpt.id for event in events)
