"""A completed Voice node must act as a resume barrier and prune upstream script nodes."""
import asyncio
from pathlib import Path

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item, ItemStatus
from app.engine.executor import StageOutput, VoiceResumeBarrier, WorkflowExecutor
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


def _complete_voice(executor, item, voice, prompts: list[str], *, srt=True):
    node_dir = executor._voice_output_dir(item, voice)
    voice_ref, srt_enabled = executor._voice_params(voice)
    if not srt:
        srt_enabled = False
    for index in range(1, len(prompts) + 1):
        sub = node_dir / f"{index:06d}"
        sub.mkdir(parents=True, exist_ok=True)
        (sub / "voice.mp3").write_bytes(b"audio-data" * 100)
        if srt_enabled:
            (sub / "voice.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
    sig = executor._voice_signature(voice, voice_ref, srt_enabled)
    NodeCheckpoint(node_dir, node_id=voice.id, node_type="voice").write(
        signature=sig,
        prompts={index: digest(prompt) for index, prompt in enumerate(prompts, 1)},
    )
    return node_dir


def test_complete_voice_prunes_prompt_and_claude(tmp_path: Path):
    events: list[dict] = []
    executor, db = _executor(tmp_path, events)
    prompt = Block(type=BlockType.PROMPT, params={"text": "viết kịch bản video"})
    claude = Block(type=BlockType.CLAUDE)
    voice = Block(type=BlockType.VOICE)
    item = Item(name="Voice đã xong", blocks=[prompt, claude, voice], edges=[
        Edge(source=prompt.id, target=claude.id),
        Edge(source=claude.id, target=voice.id),
    ])
    db.upsert_item(item)
    node_dir = _complete_voice(
        executor, item, voice, ["kịch bản cũ đã đọc xong voice"])

    try:
        status = asyncio.run(executor._run_graph(item))
        tasks = db.list_tasks(item.id)
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert [Path(task.output_file) for task in tasks] == [
        node_dir / "000001" / "voice.mp3",
        node_dir / "000001" / "voice.srt",
    ]
    skipped = {event.get("node") for event in events
               if event.get("type") == "graph_node_skipped"}
    assert skipped == {prompt.id, claude.id}
    assert not any(event.get("type") == "stage_start"
                   and event.get("node") == claude.id for event in events)
    assert any(event.get("type") == "graph_node_done"
               and event.get("node") == voice.id
               and event.get("reason") == "resume_barrier" for event in events)


def test_voice_barrier_feeds_downstream_nodes(tmp_path: Path):
    events: list[dict] = []
    executor, db = _executor(tmp_path, events)
    prompt = Block(type=BlockType.PROMPT, params={"text": "kịch bản"})
    claude = Block(type=BlockType.CLAUDE)
    voice = Block(type=BlockType.VOICE)
    split = Block(type=BlockType.SPLIT, params={"mode": "lines"})
    item = Item(name="Voice cấp tiếp", blocks=[prompt, claude, voice, split], edges=[
        Edge(source=prompt.id, target=claude.id),
        Edge(source=claude.id, target=voice.id),
        Edge(source=voice.id, source_port=0, target=split.id),
    ])
    db.upsert_item(item)
    node_dir = _complete_voice(
        executor, item, voice, ["đoạn văn bản 1"])

    try:
        status = asyncio.run(executor._run_graph(item))
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    skipped = {event.get("node") for event in events
               if event.get("type") == "graph_node_skipped"}
    assert skipped == {prompt.id, claude.id}
    assert any(event.get("type") == "graph_node_done"
               and event.get("node") == split.id for event in events)


def test_incomplete_voice_is_not_a_barrier_and_changed_settings_invalidate_it(
        tmp_path: Path):
    executor, db = _executor(tmp_path)
    voice = Block(type=BlockType.VOICE)
    item = Item(name="Voice thiếu", blocks=[voice])
    node_dir = executor._voice_output_dir(item, voice)
    voice_ref, srt_enabled = executor._voice_params(voice)
    sig = executor._voice_signature(voice, voice_ref, srt_enabled)

    sub1 = node_dir / "000001"
    sub1.mkdir(parents=True, exist_ok=True)
    (sub1 / "voice.mp3").write_bytes(b"audio-data" * 100)
    (sub1 / "voice.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")

    NodeCheckpoint(node_dir, node_id=voice.id, node_type="voice").write(
        signature=sig,
        prompts={1: digest("p1"), 2: digest("p2")},
    )
    try:
        # Thiếu câu 2 -> chưa phải barrier
        assert executor._voice_resume_barrier(item, voice) is None

        # Đủ câu 2 -> trở thành barrier
        sub2 = node_dir / "000002"
        sub2.mkdir(parents=True, exist_ok=True)
        (sub2 / "voice.mp3").write_bytes(b"audio-data" * 100)
        (sub2 / "voice.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhi 2\n", encoding="utf-8")
        assert executor._voice_resume_barrier(item, voice) is not None

        # Đổi tham số voice -> barrier mất hiệu lực
        voice.params["speed"] = 1.5
        assert executor._voice_resume_barrier(item, voice) is None

        # Chạy lại từ đầu (fresh) -> barrier mất hiệu lực
        voice.params["speed"] = 1.0
        executor._fresh_run = True
        assert executor._voice_resume_barrier(item, voice) is None
    finally:
        db.close()


def test_shared_claude_still_runs_for_an_unfinished_sibling_branch(tmp_path: Path):
    events: list[dict] = []
    executor, db = _executor(tmp_path, events)
    prompt = Block(type=BlockType.PROMPT, params={"text": "nội dung chung"})
    claude = Block(type=BlockType.CLAUDE)
    voice = Block(type=BlockType.VOICE)
    split = Block(type=BlockType.SPLIT, params={"mode": "lines"})
    item = Item(name="Hai nhánh từ Claude", blocks=[prompt, claude, voice, split], edges=[
        Edge(source=prompt.id, target=claude.id),
        Edge(source=claude.id, target=voice.id),
        Edge(source=claude.id, target=split.id),
    ])
    db.upsert_item(item)
    _complete_voice(executor, item, voice, ["nội dung Voice đã dùng"])

    async def fake_claude(_item, _block, _prompts, **_kwargs):
        return [[StageOutput("kịch bản cho split", "script.txt")]]

    executor._run_text_stage_multi = fake_claude  # type: ignore[method-assign]
    try:
        status = asyncio.run(executor._run_graph(item))
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert any(event.get("type") == "graph_node_start"
               and event.get("node") == claude.id for event in events)
    assert not any(event.get("type") == "graph_node_skipped"
                   and event.get("node") == claude.id for event in events)
