"""Bad AI output is regenerated at its source instead of stopping the DAG."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item, ItemStatus, RetryPolicy
from app.engine.executor import GeneratedInputError, StageOutput, WorkflowExecutor


def _executor(item: Item, tmp_path: Path, events: list[dict]):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "repair.sqlite3")
    db.upsert_item(item)
    executor = WorkflowExecutor(
        db=db, gpm=None, pm=None, cfg=cfg, store=None, hub=object(),
        progress=lambda event: events.append(dict(event)),
    )
    return executor, db


def test_edit_rejects_sfx_then_only_its_gpt_is_regenerated(tmp_path: Path):
    prompt = Block(type=BlockType.PROMPT, params={"text": "Tạo TXT SFX"})
    gpt = Block(type=BlockType.GPT, params={"outputs": ["sfx"]})
    edit = Block(type=BlockType.EDIT)
    item = Item(
        name="auto-repair-sfx",
        blocks=[prompt, gpt, edit],
        edges=[
            Edge(source=prompt.id, target=gpt.id),
            Edge(source=gpt.id, target=edit.id, target_port=4),
        ],
        retry_policy=RetryPolicy(max_attempts=3),
    )
    events: list[dict] = []
    executor, db = _executor(item, tmp_path, events)
    ai_prompts: list[str] = []

    async def fake_ai(_item, _block, prompts, graph_attachments=None, **_kw):
        ai_prompts.extend(prompts)
        value = ("SFX_HIT | 00:00:01.000" if "YÊU CẦU SỬA" in prompts[0]
                 else "đây là định dạng sai")
        return [[StageOutput(value)]]

    async def fake_edit(_item, _block, _timeline, _video, _audio,
                        _music, sfx, _music_folder, _sfx_folder):
        if not sfx or not sfx[0].value.startswith("SFX_HIT"):
            raise GeneratedInputError(
                "Edit: TXT SFX không hợp lệ: thiếu mốc thời gian",
                target_ports=(4,))
        return [StageOutput("edit-ok")]

    executor._run_text_stage_multi = fake_ai  # type: ignore[method-assign]
    executor._run_edit_stage_packets = fake_edit  # type: ignore[method-assign]
    try:
        status = asyncio.run(executor._run_graph(item))
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert len(ai_prompts) == 2
    assert "Lỗi kiểm tra chính xác" in ai_prompts[1]
    assert "TXT SFX" in ai_prompts[1]
    retries = [event for event in events
               if event.get("type") == "graph_input_retry"]
    assert len(retries) == 1
    assert retries[0]["source"] == gpt.id
    assert retries[0]["node"] == edit.id


def test_real_edit_sfx_validator_marks_only_sfx_port_as_repairable(tmp_path: Path):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    cfg.edit.project_dir = str(tmp_path)
    (tmp_path / cfg.edit.script).write_text("# test stub", encoding="utf-8")
    executor = WorkflowExecutor(
        db=None, gpm=None, pm=None, cfg=cfg, store=None, hub=object())
    item = Item(name="invalid-real-sfx")
    edit = Block(type=BlockType.EDIT)

    with pytest.raises(GeneratedInputError) as caught:
        asyncio.run(executor._run_edit_stage_packets(
            item, edit, [], [], [], [], [StageOutput("không có cue hợp lệ")],
            [], []))

    assert caught.value.target_ports == (4,)
    assert "TXT SFX" in str(caught.value)


def test_manual_bad_input_does_not_retry_an_unrelated_ai_node(tmp_path: Path):
    manual = Block(type=BlockType.PROMPT, params={"text": "sai"})
    edit = Block(type=BlockType.EDIT)
    item = Item(
        name="manual-error",
        blocks=[manual, edit],
        edges=[Edge(source=manual.id, target=edit.id, target_port=4)],
    )
    events: list[dict] = []
    executor, db = _executor(item, tmp_path, events)

    async def fake_edit(*_args, **_kwargs):
        raise GeneratedInputError(
            "Edit: TXT SFX không hợp lệ", target_ports=(4,))

    executor._run_edit_stage_packets = fake_edit  # type: ignore[method-assign]
    try:
        status = asyncio.run(executor._run_graph(item))
        persisted = next(saved for saved in db.list_items() if saved.id == item.id)
    finally:
        db.close()

    assert status == ItemStatus.FAILED
    assert not any(event.get("type") == "graph_input_retry" for event in events)
    assert persisted.last_step == f"Ghép video (Edit) · node {edit.id[-6:]}"
    assert persisted.last_error == "Edit: TXT SFX không hợp lệ"
    done = next(event for event in events if event.get("type") == "item_done")
    assert done["step"] == f"Ghép video (Edit) · node {edit.id[-6:]}"
    assert done["node"] == edit.id


def test_repair_replays_safe_transform_between_gpt_and_consumer(tmp_path: Path):
    prompt = Block(type=BlockType.PROMPT, params={"text": "Tạo TXT SFX"})
    gpt = Block(type=BlockType.GPT)
    split = Block(type=BlockType.SPLIT, params={"mode": "lines"})
    edit = Block(type=BlockType.EDIT)
    item = Item(
        name="repair-through-split",
        blocks=[prompt, gpt, split, edit],
        edges=[
            Edge(source=prompt.id, target=gpt.id),
            Edge(source=gpt.id, target=split.id),
            Edge(source=split.id, target=edit.id, target_port=4),
        ],
    )
    events: list[dict] = []
    executor, db = _executor(item, tmp_path, events)
    ai_calls = 0

    async def fake_ai(_item, _block, prompts, graph_attachments=None, **_kw):
        nonlocal ai_calls
        ai_calls += 1
        value = "SFX_OK | 1s" if "YÊU CẦU SỬA" in prompts[0] else "sai"
        return [[StageOutput(value)]]

    async def fake_edit(_item, _block, _timeline, _video, _audio,
                        _music, sfx, _music_folder, _sfx_folder):
        if [packet.value for packet in sfx] != ["SFX_OK | 1s"]:
            raise GeneratedInputError("TXT SFX sai", target_ports=(4,))
        return [StageOutput("edit-ok")]

    executor._run_text_stage_multi = fake_ai  # type: ignore[method-assign]
    executor._run_edit_stage_packets = fake_edit  # type: ignore[method-assign]
    try:
        status = asyncio.run(executor._run_graph(item))
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert ai_calls == 2
    # Split ran once normally and once more after GPT was regenerated.
    assert sum(event.get("type") == "graph_node_done"
               and event.get("node") == split.id for event in events) == 2


def test_bad_generated_input_stops_after_retry_policy_limit(tmp_path: Path):
    prompt = Block(type=BlockType.PROMPT, params={"text": "Tạo TXT SFX"})
    gpt = Block(type=BlockType.GPT)
    edit = Block(type=BlockType.EDIT)
    item = Item(
        name="bounded-repair",
        blocks=[prompt, gpt, edit],
        edges=[
            Edge(source=prompt.id, target=gpt.id),
            Edge(source=gpt.id, target=edit.id, target_port=4),
        ],
        retry_policy=RetryPolicy(max_attempts=3),
    )
    events: list[dict] = []
    executor, db = _executor(item, tmp_path, events)
    ai_calls = 0

    async def always_bad(_item, _block, _prompts, graph_attachments=None, **_kw):
        nonlocal ai_calls
        ai_calls += 1
        return [[StageOutput("vẫn sai")]]

    async def reject(*_args, **_kwargs):
        raise GeneratedInputError("sai định dạng", target_ports=(4,))

    executor._run_text_stage_multi = always_bad  # type: ignore[method-assign]
    executor._run_edit_stage_packets = reject  # type: ignore[method-assign]
    try:
        status = asyncio.run(executor._run_graph(item))
    finally:
        db.close()

    assert status == ItemStatus.FAILED
    assert ai_calls == 3  # initial generation + two repairs
    assert sum(event.get("type") == "graph_input_retry" for event in events) == 2
