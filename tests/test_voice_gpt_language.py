"""Node Voice tự chọn giọng qua GPT trình duyệt, không gọi Gemini API."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.core import voice_language
from app.core.config import AppConfig
from app.core.models import Block, BlockType, Item
from app.engine.executor import WorkflowExecutor
from app.engine.stage import StageOutput


def _executor(tmp_path) -> WorkflowExecutor:
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    return WorkflowExecutor(
        db=None, gpm=None, pm=None, cfg=cfg, store=None, hub=object())


def test_parse_gpt_jsonl_normalizes_locale_and_keeps_global_ids():
    text = (
        '{"row_id":7,"locale":"vi_vn","language":"Vietnamese",'
        '"confidence":0.99,"mixed":false}\n'
        '{"row_id":19,"locale":"EN-us","language":"English",'
        '"confidence":"0.96","mixed":"false"}'
    )

    results = voice_language.parse_results(text, {7, 19})

    assert [(row["row_id"], row["locale"], row["lang"])
            for row in results] == [(7, "vi-VN", "vi"), (19, "en-US", "en")]
    assert all(row["source"] == "GPT" for row in results)


def test_parse_gpt_language_rejects_missing_rows():
    with pytest.raises(RuntimeError, match="không trả đủ"):
        voice_language.parse_results(
            '{"row_id":1,"locale":"vi-VN","language":"Vietnamese",'
            '"confidence":1,"mixed":false}', {1, 2})


def test_voice_detector_runs_through_internal_gpt_node(tmp_path, monkeypatch):
    executor = _executor(tmp_path)
    item = Item(name="voice-gpt")
    voice = Block(type=BlockType.VOICE)
    seen = {}

    monkeypatch.setattr(
        "app.engine.executor.voice_store.catalog",
        lambda _cfg: [{"locale": "vi-VN"}, {"locale": "en-US"}],
    )

    async def fake_text_stage(_item, block, prompts, **_kwargs):
        seen["block"] = block
        seen["prompts"] = prompts
        response = "\n".join([
            json.dumps({"row_id": 2, "locale": "vi-VN",
                        "language": "Vietnamese", "confidence": 0.99,
                        "mixed": False}),
            json.dumps({"row_id": 5, "locale": "en-US",
                        "language": "English", "confidence": 0.98,
                        "mixed": False}),
        ])
        return [[StageOutput(response)]]

    monkeypatch.setattr(executor, "_run_text_stage_multi", fake_text_stage)
    result = asyncio.run(executor._detect_voice_languages_gpt(
        item, voice,
        [{"row_id": 2, "text": "Xin chào"},
         {"row_id": 5, "text": "Hello"}],
    ))

    assert seen["block"].type is BlockType.GPT
    assert seen["block"].params["outputs"] == ["voice_languages"]
    assert "AVAILABLE_LOCALES" in seen["prompts"][0]
    assert result[2]["locale"] == "vi-VN"
    assert result[5]["locale"] == "en-US"


def test_voice_cli_skips_gemini_when_caller_supplies_language(monkeypatch):
    from external.voice import voice_cli

    item = {
        "text": "Xin chào", "voice": "auto",
        "_lang": {"locale": "vi-VN", "lang": "vi", "name": "Vietnamese",
                  "confidence": 0.99, "mixed": False, "source": "GPT"},
    }
    monkeypatch.setattr(
        voice_cli, "gemini_key_from_settings",
        lambda: (_ for _ in ()).throw(AssertionError("không được đọc Gemini key")),
    )

    voice_cli.prefill_languages([item])

    assert item["_lang"]["source"] == "GPT"


def test_voice_cli_rejects_uncertain_gpt_result():
    from external.voice import voice_cli

    item = {
        "text": "OK", "voice": "auto",
        "_lang": {"locale": "en-US", "lang": "en", "name": "English",
                  "confidence": 0.4, "mixed": False, "source": "GPT"},
    }
    voices = [{"id": "en", "locale": "en-US", "lang": "en"}]

    with pytest.raises(ValueError, match="GPT không chắc"):
        voice_cli.resolve_voice(item, voices, [])
