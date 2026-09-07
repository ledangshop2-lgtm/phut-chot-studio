from __future__ import annotations

import importlib
import importlib.util
import inspect
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from app.core.config import AppConfig


def _edit_module():
    project = Path(AppConfig().edit.project_dir)
    if not (project / "EDIT.py").is_file():
        pytest.skip("External Edit project is not installed")
    sys.path.insert(0, str(project))
    try:
        return importlib.import_module("EDIT")
    finally:
        sys.path.pop(0)


def _edit_cli_module():
    project = Path(AppConfig().edit.project_dir)
    path = project / "edit_cli.py"
    if not path.is_file():
        pytest.skip("External Edit project is not installed")
    sys.path.insert(0, str(project))
    try:
        spec = importlib.util.spec_from_file_location("edit_cli_checkpoint_test", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.pop(0)


def test_nvenc_uses_balanced_single_pass_instead_of_slow_p6_two_pass():
    edit = _edit_module()
    args = edit._video_encoder_args("nvenc", 20, Fraction(24, 1))

    assert args[args.index("-preset") + 1] == "p4"
    assert args[args.index("-multipass") + 1] == "disabled"


def test_cpu_emergency_fallback_is_veryfast():
    edit = _edit_module()
    args = edit._video_encoder_args("x264_fallback", 20, Fraction(24, 1))

    assert args[args.index("-preset") + 1] == "veryfast"


def test_4k_scale_uses_bicubic_not_lanczos():
    edit = _edit_module()
    source = inspect.getsource(edit.build_render_plan)

    assert "flags=bicubic" in source
    assert "flags=lanczos" not in source


def test_long_timeline_is_split_on_complete_fade_frames_without_duration_loss(tmp_path):
    edit = _edit_module()
    cli = _edit_cli_module()
    fps = Fraction(10, 1)
    cues = [edit.Cue(i + 1, i * 1000, (i + 1) * 1000) for i in range(7)]
    videos = {cue.index: tmp_path / f"{cue.index}.mp4" for cue in cues}
    info = {
        cue.index: edit.MediaInfo(videos[cue.index], 2000, True, False,
                                  width=320, height=180, fps=fps)
        for cue in cues
    }
    audio = edit.MediaInfo(tmp_path / "voice.wav", 7000, False, True,
                           audio_codec="pcm_s16le")
    result = edit.AnalysisResult(cues, videos, info, audio, "ffmpeg", "ffprobe", True)
    settings = edit.RenderSettings(
        tmp_path / "out.mp4", 320, 180, fps, cli.Decimal("100"),
        200, "auto", 20, False, "auto")
    full = edit.build_render_plan(result, settings)

    chunks = cli._build_checkpoint_chunks(result, settings, full, 3)

    assert len(chunks) == 3
    assert sum(chunk.plan.total_frames for chunk in chunks) == full.total_frames
    # 200 ms at 10 fps = two transition frames, plus one fully faded-in frame.
    assert chunks[1].source_start_frames[0] == 3
    assert chunks[0].plan.audio_codec == ""


def test_checkpoint_command_is_video_only(tmp_path):
    edit = _edit_module()
    cue = edit.Cue(1, 0, 1000)
    video = tmp_path / "1.mp4"
    audio = edit.MediaInfo(tmp_path / "voice.wav", 1000, False, True)
    result = edit.AnalysisResult(
        [cue], {1: video},
        {1: edit.MediaInfo(video, 1000, True, False, width=320, height=180,
                           fps=Fraction(10, 1))},
        audio, "ffmpeg", "ffprobe", True)
    settings = edit.RenderSettings(
        tmp_path / "out.mp4", 320, 180, Fraction(10, 1), Decimal("100"),
        0, "auto", 20, False, "auto")
    plan = edit.build_render_plan(result, settings, video_only=True)

    command = edit.build_ffmpeg_command(
        result, settings, plan, tmp_path / "graph.txt", tmp_path / "part.mp4",
        video_only=True)

    assert "-an" in command
    assert str(audio.path) not in command
