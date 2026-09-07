"""Quy tắc đưa file .txt vào GPT."""
from pathlib import Path

from app.engine.executor import GPT_INLINE_TXT_MAX_BYTES, WorkflowExecutor


def test_small_txt_is_appended_after_prompt_in_attachment_order(tmp_path: Path):
    first = tmp_path / "mot.txt"
    second = tmp_path / "hai.TXT"
    first.write_text("nội dung một\n", encoding="utf-8")
    second.write_text("nội dung hai", encoding="utf-16")

    prompts, uploads = WorkflowExecutor._prepare_gpt_txt_inputs(
        ["nội dung node prompt\n"], [str(first), str(second)])

    assert prompts == ["nội dung node prompt\nnội dung một\nnội dung hai"]
    assert uploads == []


def test_txt_at_3kb_or_larger_is_uploaded_instead_of_inlined(tmp_path: Path):
    just_under = tmp_path / "small.txt"
    at_limit = tmp_path / "limit.txt"
    just_under.write_bytes(b"a" * (GPT_INLINE_TXT_MAX_BYTES - 1))
    at_limit.write_bytes(b"b" * GPT_INLINE_TXT_MAX_BYTES)

    prompts, uploads = WorkflowExecutor._prepare_gpt_txt_inputs(
        ["prompt"], [str(just_under), str(at_limit)])

    assert prompts == ["prompt\n" + "a" * (GPT_INLINE_TXT_MAX_BYTES - 1)]
    assert uploads == [str(at_limit)]


def test_non_txt_file_remains_an_upload_even_when_small(tmp_path: Path):
    document = tmp_path / "notes.md"
    document.write_text("short", encoding="utf-8")

    prompts, uploads = WorkflowExecutor._prepare_gpt_txt_inputs(
        ["prompt"], [str(document)])

    assert prompts == ["prompt"]
    assert uploads == [str(document)]
