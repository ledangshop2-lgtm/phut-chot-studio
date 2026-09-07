"""Chạy tiếp một mục đang dở thay vì làm lại toàn bộ từ node đầu tiên."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.core.config import AppConfig
from app.core.models import Block, BlockType, Item
from app.engine.executor import StageOutput, WorkflowExecutor
from app.engine.resume import (
    CHECKPOINT_NAME, RENAME_ALIASES_NAME, NodeCheckpoint, digest, full_run,
    is_usable, record_rename_alias,
)


# --------------------------------------------------------------- helpers --
def _executor(tmp_path: Path, events: list[dict] | None = None,
              cfg: AppConfig | None = None) -> WorkflowExecutor:
    cfg = cfg or AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    return WorkflowExecutor(
        db=None, gpm=None, pm=None, cfg=cfg, store=None, hub=object(),
        progress=(lambda event: events.append(dict(event))) if events is not None else None,
    )


def _checkpoint(tmp_path: Path) -> NodeCheckpoint:
    return NodeCheckpoint(tmp_path, node_id="blk_abc", node_type="gpt")


def _locate_from(present: dict[int, str]):
    return lambda index: present.get(index)


# ------------------------------------------------------- NodeCheckpoint ---
def test_no_checkpoint_means_run_everything_and_treat_old_files_as_stale(tmp_path: Path):
    plan = _checkpoint(tmp_path).plan(
        "sig", ["a", "b", "c"], _locate_from({1: "cu.mp4"}))
    assert plan.todo == [1, 2, 3]
    assert plan.reuse == {}
    # File cũ không biết thuộc prompt nào -> phải xoá, không được nhận vơ.
    assert plan.stale == [1]
    assert not plan.complete


def test_matching_signature_and_files_reuses_everything(tmp_path: Path):
    cp = _checkpoint(tmp_path)
    hashes = [digest(value) for value in ("p1", "p2")]
    cp.write(signature="sig", prompts={1: hashes[0], 2: hashes[1]})

    plan = cp.plan("sig", hashes, _locate_from({1: "1.mp4", 2: "2.mp4"}))
    assert plan.complete
    assert plan.reuse == {1: "1.mp4", 2: "2.mp4"}
    assert plan.todo == []
    assert plan.stale == []


def test_file_deleted_by_hand_is_regenerated_and_the_rest_kept(tmp_path: Path):
    cp = _checkpoint(tmp_path)
    hashes = [digest(value) for value in ("p1", "p2", "p3")]
    cp.write(signature="sig", prompts=dict(enumerate(hashes, 1)))

    plan = cp.plan("sig", hashes, _locate_from({1: "1.mp4", 3: "3.mp4"}))
    assert plan.todo == [2]
    assert sorted(plan.reuse) == [1, 3]
    assert plan.stale == []


def test_changed_prompt_reruns_only_that_index_and_drops_its_old_file(tmp_path: Path):
    cp = _checkpoint(tmp_path)
    old = [digest(value) for value in ("p1", "p2", "p3")]
    cp.write(signature="sig", prompts=dict(enumerate(old, 1)))

    new = [old[0], digest("p2-đã sửa"), old[2]]
    plan = cp.plan("sig", new, _locate_from({1: "1.mp4", 2: "2.mp4", 3: "3.mp4"}))
    assert plan.todo == [2]
    assert plan.stale == [2]      # video cũ là của prompt cũ, không dùng lại được
    assert sorted(plan.reuse) == [1, 3]


def test_more_prompts_than_last_run_only_runs_the_new_tail(tmp_path: Path):
    cp = _checkpoint(tmp_path)
    old = [digest(value) for value in ("p1", "p2")]
    cp.write(signature="sig", prompts=dict(enumerate(old, 1)))

    new = old + [digest("p3")]
    plan = cp.plan("sig", new, _locate_from({1: "1.mp4", 2: "2.mp4"}))
    assert plan.todo == [3]
    assert plan.stale == []


def test_changed_node_settings_invalidate_the_whole_node(tmp_path: Path):
    cp = _checkpoint(tmp_path)
    hashes = [digest("p1")]
    cp.write(signature="model-cu", prompts={1: hashes[0]})

    plan = cp.plan("model-moi", hashes, _locate_from({1: "1.mp4"}))
    assert plan.todo == [1]
    assert plan.stale == [1]
    assert "tham số node" in plan.reason


def test_checkpoint_of_another_node_is_ignored(tmp_path: Path):
    NodeCheckpoint(tmp_path, node_id="blk_khac", node_type="gpt").write(
        signature="sig", prompts={1: digest("p1")})
    plan = _checkpoint(tmp_path).plan("sig", [digest("p1")], _locate_from({1: "x"}))
    assert plan.todo == [1]


def test_corrupt_checkpoint_falls_back_to_running_everything(tmp_path: Path):
    (tmp_path / CHECKPOINT_NAME).write_text("{ khong phai json", encoding="utf-8")
    plan = _checkpoint(tmp_path).plan("sig", [digest("p1")], _locate_from({}))
    assert plan.todo == [1]


def test_node_done_only_reports_a_finished_node_with_the_same_signature(tmp_path: Path):
    cp = NodeCheckpoint(tmp_path, node_id="blk_abc", node_type="edit")
    cp.write(signature="sig", done=False)
    assert cp.node_done("sig") is None          # render bắt đầu nhưng chưa xong
    cp.write(signature="sig", done=True, outputs=["video.mp4"])
    assert cp.node_done("sig")["outputs"] == ["video.mp4"]
    assert cp.node_done("sig-khac") is None


def test_full_run_helper_marks_every_index(tmp_path: Path):
    plan = full_run(3, reason="chạy lại từ đầu", stale=[3, 1])
    assert plan.todo == [1, 2, 3]
    assert plan.stale == [1, 3]
    assert "chạy lại từ đầu" in plan.describe()


def test_empty_file_never_counts_as_done(tmp_path: Path):
    empty = tmp_path / "1.mp4"
    empty.write_bytes(b"")
    assert not is_usable(empty)
    empty.write_bytes(b"x")
    assert is_usable(empty)


# ------------------------------------------------- node GPT/Gemini/Claude --
def _gpt_item(tmp_path: Path, labels=("kich ban",)):
    block = Block(type=BlockType.GPT, params={"outputs": list(labels)})
    item = Item(name="resume-gpt", blocks=[block])
    return item, block


def _write_branch(executor, item, block, index: int, port: int, text: str):
    node_dir = executor._branch_dir(item, block)
    path = node_dir / f"{index:06d}_file_{port + 1:02d}_kich_ban.txt"
    path.write_text(text, encoding="utf-8")
    return path


def test_gpt_node_with_every_file_on_disk_is_skipped_without_a_profile(tmp_path: Path):
    events: list[dict] = []
    executor = _executor(tmp_path, events)
    item, block = _gpt_item(tmp_path)
    prompts = ["viết cảnh 1", "viết cảnh 2"]

    # Lần 1: chưa có gì -> phải chạy cả hai.
    rows, plan = executor._text_resume_rows(item, block, prompts, ["kich ban"],
                                            False, [])
    assert plan.todo == [1, 2] and rows == [None, None]

    for index, text in enumerate(("cảnh 1", "cảnh 2"), 1):
        _write_branch(executor, item, block, index, 0, text)

    # Lần 2: đủ file -> node được bỏ qua hoàn toàn, pm/gpm không bị đụng tới.
    outputs = asyncio.run(executor._run_text_stage_multi(item, block, prompts))
    assert [packet.value for packet in outputs[0]] == ["cảnh 1", "cảnh 2"]
    assert [packet.file for packet in outputs[0]] == [
        str(executor._branch_dir(item, block) / f"{i:06d}_file_01_kich_ban.txt")
        for i in (1, 2)
    ]
    skipped = [ev for ev in events if ev.get("type") == "stage_done"
               and ev.get("skipped")]
    assert skipped and skipped[0]["reused"] == 2
    # Manifest vẫn được ghi cho lần chạy bỏ qua, để node sau đọc được.
    manifest = json.loads(
        (executor._branch_dir(item, block) / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest) == 2


def test_gpt_node_missing_one_file_only_reruns_that_prompt(tmp_path: Path):
    executor = _executor(tmp_path)
    item, block = _gpt_item(tmp_path)
    prompts = ["a", "b", "c"]

    executor._text_resume_rows(item, block, prompts, ["kich ban"], False, [])
    _write_branch(executor, item, block, 1, 0, "A")
    _write_branch(executor, item, block, 3, 0, "C")

    rows, plan = executor._text_resume_rows(item, block, prompts, ["kich ban"],
                                            False, [])
    assert plan.todo == [2]
    assert rows[0][0].value == "A" and rows[2][0].value == "C"
    assert rows[1] is None


def test_legacy_gpt_image_renamed_in_place_is_still_reused(tmp_path: Path):
    """The exact yt 003_22 failure: Aurochs.png must still count as GPT done."""
    executor = _executor(tmp_path)
    block = Block(type=BlockType.GPT, params={"output_kind": "image"})
    item = Item(name="resume-renamed-image", blocks=[block])
    prompt = ["vẽ con Aurochs"]

    executor._text_resume_rows(item, block, prompt, [""], True, [])
    node_dir = executor._branch_dir(item, block)
    canonical = node_dir / "000001_file_01_image.png"
    canonical.write_bytes(b"image" * 30_000)
    (node_dir / "manifest.json").write_text(json.dumps([{
        "task": 1, "file_number": 1, "purpose": "", "path": str(canonical),
    }]), encoding="utf-8")

    renamed = canonical.with_name("Aurochs.png")
    canonical.rename(renamed)  # old app version: no alias sidecar was written
    assert not (node_dir / RENAME_ALIASES_NAME).exists()

    rows, plan = executor._text_resume_rows(item, block, prompt, [""], True, [])

    assert plan.complete
    assert rows[0][0].file == str(renamed)
    assert (node_dir / RENAME_ALIASES_NAME).is_file()


def test_flow_media_renamed_in_place_is_still_reused(tmp_path: Path):
    executor = _executor(tmp_path)
    item, block = _flow_item()
    prompts = ["prompt 1"]
    output_dir = executor._flow_output_dir(item, block)
    options = executor._flow_options(block)
    executor._flow_resume(item, block, prompts, output_dir, options, [])
    canonical = _write_media(output_dir, 1)
    renamed = output_dir / "video-final.mp4"
    canonical.rename(renamed)
    record_rename_alias(canonical, renamed)

    plan = executor._flow_resume(item, block, prompts, output_dir, options, [])

    assert plan.complete
    assert plan.reuse[1] == str(renamed)


def test_gpt_node_needs_every_output_port_before_reusing_a_prompt(tmp_path: Path):
    executor = _executor(tmp_path)
    block = Block(type=BlockType.GPT, params={"outputs": ["kich ban", "kich ban"]})
    item = Item(name="resume-2-cong", blocks=[block])
    prompts = ["a"]

    executor._text_resume_rows(item, block, prompts, ["kich ban", "kich ban"],
                              False, [])
    _write_branch(executor, item, block, 1, 0, "cong 1")

    # Mới có File 1, thiếu File 2 -> prompt này chưa xong.
    _rows, plan = executor._text_resume_rows(
        item, block, prompts, ["kich ban", "kich ban"], False, [])
    assert plan.todo == [1]

    _write_branch(executor, item, block, 1, 1, "cong 2")
    _rows, plan = executor._text_resume_rows(
        item, block, prompts, ["kich ban", "kich ban"], False, [])
    assert plan.complete


def test_repair_prompt_keeps_the_original_identity_but_forces_a_real_rerun(tmp_path: Path):
    executor = _executor(tmp_path)
    item, block = _gpt_item(tmp_path)
    base = ["viết cảnh 1"]
    executor._text_resume_rows(item, block, base, ["kich ban"], False, [])
    _write_branch(executor, item, block, 1, 0, "bản hỏng")

    # Lúc tự sửa, prompt thật bị nối thêm hướng dẫn nhưng danh tính vẫn là
    # prompt gốc; allow=False bắt buộc gọi AI thật thay vì trả lại bản hỏng.
    patched = ["viết cảnh 1\n\nYÊU CẦU SỬA"]
    _rows, plan = executor._text_resume_rows(
        item, block, patched, ["kich ban"], False, [], keys=base, allow=False)
    assert plan.todo == [1]

    # Sau khi sửa xong, lần chạy sau vẫn nhận ra đây là cùng một việc.
    _write_branch(executor, item, block, 1, 0, "bản đã sửa")
    _rows, plan = executor._text_resume_rows(
        item, block, base, ["kich ban"], False, [])
    assert plan.complete


def test_fresh_run_deletes_old_results_before_running(tmp_path: Path):
    executor = _executor(tmp_path)
    item, block = _gpt_item(tmp_path)
    prompts = ["a"]
    executor._text_resume_rows(item, block, prompts, ["kich ban"], False, [])
    path = _write_branch(executor, item, block, 1, 0, "cũ")

    executor._fresh_run = True
    _rows, plan = executor._text_resume_rows(item, block, prompts, ["kich ban"],
                                             False, [])
    assert plan.todo == [1]
    assert not path.exists()


def test_resume_can_be_turned_off_in_settings(tmp_path: Path):
    cfg = AppConfig()
    cfg.execution.resume_unfinished = False
    executor = _executor(tmp_path, cfg=cfg)
    item, block = _gpt_item(tmp_path)
    executor._text_resume_rows(item, block, ["a"], ["kich ban"], False, [])
    _write_branch(executor, item, block, 1, 0, "cũ")

    _rows, plan = executor._text_resume_rows(item, block, ["a"], ["kich ban"],
                                             False, [])
    assert plan.todo == [1]


def test_default_config_resumes_unfinished_items(tmp_path: Path):
    assert AppConfig().execution.resume_unfinished is True


# ------------------------------------------------------------------ Flow --
def _flow_item():
    block = Block(type=BlockType.FLOW, params={})
    return Item(name="resume-flow", blocks=[block]), block


# Media giả phải vượt ngưỡng "media thật" (mặc định 100 KB), nếu không nó bị
# coi là hàng lỗi và bị xoá đúng như một video Veo bị đứt.
REAL_MEDIA = b"video" * 30_000


def _write_media(folder: Path, number: int, suffix: str = ".mp4") -> Path:
    path = folder / f"{number}{suffix}"
    path.write_bytes(REAL_MEDIA)
    return path


def test_flow_counts_downloaded_media_against_the_prompt_list(tmp_path: Path):
    executor = _executor(tmp_path)
    item, block = _flow_item()
    prompts = [f"prompt {n}" for n in range(1, 6)]
    output_dir = executor._flow_output_dir(item, block)
    options = executor._flow_options(block)

    executor._flow_resume(item, block, prompts, output_dir, options, [])
    for number in (1, 2, 4):
        _write_media(output_dir, number)

    plan = executor._flow_resume(item, block, prompts, output_dir, options, [])
    assert plan.todo == [3, 5]                 # chỉ chạy nốt cái thiếu
    assert sorted(plan.reuse) == [1, 2, 4]
    assert not plan.complete


def test_flow_node_with_all_media_present_returns_without_opening_profiles(tmp_path: Path):
    events: list[dict] = []
    executor = _executor(tmp_path, events)
    item, block = _flow_item()
    prompts = ["p1", "p2"]
    output_dir = executor._flow_output_dir(item, block)
    options = executor._flow_options(block)
    executor._flow_resume(item, block, prompts, output_dir, options, [])
    first, second = _write_media(output_dir, 1), _write_media(output_dir, 2)

    def boom():
        raise AssertionError("Không được mở profile Flow khi đã đủ media")

    executor._resolve_flow_pool = boom  # type: ignore[method-assign]
    packets = asyncio.run(executor._run_flow_stage_packets(
        item, block, [StageOutput("p1\np2")], []))

    assert [packet.file for packet in packets] == [str(first), str(second)]
    rows = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    assert [row["index"] for row in rows] == [1, 2]
    assert [row["prompt"] for row in rows] == ["p1", "p2"]
    assert any(ev.get("type") == "stage_done" and ev.get("skipped") for ev in events)


def test_flow_switch_adopts_orphaned_outputs_and_runs_only_the_missing_prompt(
        tmp_path: Path):
    executor = _executor(tmp_path)
    old_fast = Block(type=BlockType.FLOW_FAST, params={})
    current_tool = Block(type=BlockType.FLOW, params={})
    item = Item(name="switch-fast-to-tool", blocks=[current_tool])
    prompts = ["p1", "p2", "p3"]

    old_dir = executor._flow_output_dir(item, old_fast)
    executor._flow_resume(
        item, old_fast, prompts, old_dir,
        executor._flow_options(old_fast), [],
    )
    first, second = _write_media(old_dir, 1), _write_media(old_dir, 2)

    current_dir = executor._flow_output_dir(item, current_tool)
    plan = executor._flow_resume(
        item, current_tool, prompts, current_dir,
        executor._flow_options(current_tool), [],
    )

    assert plan.todo == [3]
    assert sorted(plan.reuse) == [1, 2]
    assert not old_dir.exists()
    assert (current_dir / first.name).is_file()
    assert (current_dir / second.name).is_file()
    assert NodeCheckpoint(
        current_dir, node_id=current_tool.id, node_type="flow",
    ).read()["node"] == current_tool.id


def test_flow_switch_never_steals_outputs_from_another_live_flow_node(tmp_path: Path):
    executor = _executor(tmp_path)
    first_flow = Block(type=BlockType.FLOW_FAST, params={})
    second_flow = Block(type=BlockType.FLOW, params={})
    item = Item(name="two-live-flow-nodes", blocks=[first_flow, second_flow])
    prompts = ["same prompt"]

    first_dir = executor._flow_output_dir(item, first_flow)
    executor._flow_resume(
        item, first_flow, prompts, first_dir,
        executor._flow_options(first_flow), [],
    )
    media = _write_media(first_dir, 1)

    second_dir = executor._flow_output_dir(item, second_flow)
    plan = executor._flow_resume(
        item, second_flow, prompts, second_dir,
        executor._flow_options(second_flow), [],
    )

    assert plan.todo == [1]
    assert plan.reuse == {}
    assert media.is_file()
    assert not (second_dir / media.name).exists()


def test_flow_switch_does_not_adopt_outputs_for_different_prompts(tmp_path: Path):
    executor = _executor(tmp_path)
    old_fast = Block(type=BlockType.FLOW_FAST, params={})
    current_tool = Block(type=BlockType.FLOW, params={})
    item = Item(name="changed-prompts", blocks=[current_tool])

    old_dir = executor._flow_output_dir(item, old_fast)
    executor._flow_resume(
        item, old_fast, ["old prompt"], old_dir,
        executor._flow_options(old_fast), [],
    )
    media = _write_media(old_dir, 1)

    current_dir = executor._flow_output_dir(item, current_tool)
    plan = executor._flow_resume(
        item, current_tool, ["new prompt"], current_dir,
        executor._flow_options(current_tool), [],
    )

    assert plan.todo == [1]
    assert plan.reuse == {}
    assert media.is_file()
    assert not (current_dir / media.name).exists()


def test_flow_zero_byte_download_is_not_counted_as_done(tmp_path: Path):
    executor = _executor(tmp_path)
    item, block = _flow_item()
    prompts = ["p1"]
    output_dir = executor._flow_output_dir(item, block)
    options = executor._flow_options(block)
    executor._flow_resume(item, block, prompts, output_dir, options, [])
    (output_dir / "1.mp4").write_bytes(b"")

    plan = executor._flow_resume(item, block, prompts, output_dir, options, [])
    assert plan.todo == [1]


def test_flow_ignores_non_media_files_left_in_the_folder(tmp_path: Path):
    executor = _executor(tmp_path)
    item, block = _flow_item()
    prompts = ["p1"]
    output_dir = executor._flow_output_dir(item, block)
    options = executor._flow_options(block)
    executor._flow_resume(item, block, prompts, output_dir, options, [])
    (output_dir / "1.txt").write_text("log", encoding="utf-8")

    plan = executor._flow_resume(item, block, prompts, output_dir, options, [])
    assert plan.todo == [1]


def test_flow_changing_the_model_reruns_every_prompt(tmp_path: Path):
    executor = _executor(tmp_path)
    item, block = _flow_item()
    prompts = ["p1", "p2"]
    output_dir = executor._flow_output_dir(item, block)

    executor._flow_resume(item, block, prompts, output_dir,
                          executor._flow_options(block), [])
    kept = [_write_media(output_dir, 1), _write_media(output_dir, 2)]

    block.params["model"] = "Veo 3.1 - Quality"
    plan = executor._flow_resume(item, block, prompts, output_dir,
                                 executor._flow_options(block), [])
    assert plan.todo == [1, 2]
    assert not any(path.exists() for path in kept)   # media của model cũ bị dọn


# ----------------------------------------------------------------- Voice --
def test_voice_reuses_sentences_that_already_have_mp3_and_srt(tmp_path: Path):
    executor = _executor(tmp_path)
    block = Block(type=BlockType.VOICE, params={})
    item = Item(name="resume-voice", blocks=[block])
    prompts = ["câu 1", "câu 2", "câu 3"]
    node_dir = tmp_path / "voice_node"

    executor._voice_resume(item, block, prompts, node_dir, "auto", True)
    for index in (1, 3):
        sub = node_dir / f"{index:06d}"
        sub.mkdir(parents=True, exist_ok=True)
        (sub / "voice.mp3").write_bytes(b"mp3")
        (sub / "voice.srt").write_text("1", encoding="utf-8")

    plan = executor._voice_resume(item, block, prompts, node_dir, "auto", True)
    assert plan.todo == [2]
    assert plan.reuse[1][0].endswith("voice.mp3")


def test_voice_missing_srt_reruns_the_sentence_when_srt_is_enabled(tmp_path: Path):
    executor = _executor(tmp_path)
    block = Block(type=BlockType.VOICE, params={})
    item = Item(name="resume-voice-srt", blocks=[block])
    node_dir = tmp_path / "voice_node"

    executor._voice_resume(item, block, ["câu 1"], node_dir, "auto", True)
    sub = node_dir / "000001"
    sub.mkdir(parents=True, exist_ok=True)
    (sub / "voice.mp3").write_bytes(b"mp3")

    with_srt = executor._voice_resume(item, block, ["câu 1"], node_dir, "auto", True)
    assert with_srt.todo == [1]

    # Tắt SRT thì chỉ mp3 là đủ — nhưng đó là cấu hình khác nên node chạy lại
    # một lần, sau đó mới ổn định.
    executor._voice_resume(item, block, ["câu 1"], node_dir, "auto", False)
    (sub / "voice.mp3").write_bytes(b"mp3")
    without_srt = executor._voice_resume(item, block, ["câu 1"], node_dir,
                                         "auto", False)
    assert without_srt.complete
