"""Headless bridge for the PHUT CHOT "Edit" node.

Runs EDIT.py's video-edit algorithm for ONE set (1 timeline + numbered
video/image folder + 1 audio) without the PyQt6 GUI. PHUT CHOT calls it as:

    python edit_cli.py <spec.json>

and reads two kinds of lines on stdout:
    @@PROGRESS {...}   incremental status / render percent
    @@RESULT   {...}   final {ok, output, error, width, height, fps, duration_ms}

The heavy lifting (timeline parse, media probe, render-plan filter graph,
ffmpeg command, output verification) is EDIT.py's own code, imported verbatim —
this file only replaces Qt signals with stdout markers and derives the
auto-format resolution the way EDIT's GUI does.
"""
from __future__ import annotations

import json
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):      # Vietnamese log lines are UTF-8
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import EDIT  # noqa: E402  (same-folder module that owns the algorithm)


def _emit(**obj) -> None:
    sys.stdout.write("@@PROGRESS " + json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _result(obj: dict) -> None:
    sys.stdout.write("@@RESULT " + json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _run_ffmpeg(
    command: list[str],
    target_ms: int,
    cwd: Path | None,
    *,
    progress_base: float = 0,
    progress_span: float = 100,
    progress_stage: str = "render",
) -> tuple[int, list[str], int]:
    """Headless twin of RenderWorker._run_process: stream ffmpeg -progress to
    @@PROGRESS and collect stderr for error reporting."""
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        cwd=str(cwd) if cwd is not None else None,
        creationflags=EDIT._creationflags(),
    )
    stderr_lines: list[str] = []

    def drain() -> None:
        assert process.stderr is not None
        for raw in iter(process.stderr.readline, ""):
            line = raw.strip()
            if not line:
                continue
            stderr_lines.append(line)
            if len(stderr_lines) > 300:
                del stderr_lines[:100]

    stderr_thread = threading.Thread(target=drain, name="ffmpeg-stderr", daemon=True)
    stderr_thread.start()

    last = 0
    assert process.stdout is not None
    try:
        for raw in iter(process.stdout.readline, ""):
            line = raw.strip()
            if not line or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key in {"out_time_us", "out_time_ms"}:
                try:
                    elapsed_us = max(0, int(value))
                except ValueError:
                    continue
                percent = min(99, int(elapsed_us * 100 / max(1, target_ms * 1000)))
                if percent > last:
                    last = percent
                    overall = min(99, int(progress_base + percent * progress_span / 100))
                    _emit(stage=progress_stage, percent=overall)
    finally:
        return_code = process.wait()
        stderr_thread.join(timeout=3)
    return return_code, stderr_lines, last


def _error_summary(lines: list[str], limit: int = 8) -> str:
    compact = [" ".join(str(line).split()) for line in lines if str(line).strip()]
    return " | ".join(compact[-limit:])[-3000:]


def _build_settings(result, spec_settings: dict, output_path: Path):
    """Resolve the canvas: auto-format (from the first video, like EDIT's GUI),
    an explicit WxH, or ``target_short_side`` — the 4K/2K/1080p presets.

    The short side is what the presets pin, not the width: a 16:9 clip becomes
    3840x2160 and a 9:16 clip becomes 2160x3840. Pinning the width instead would
    letterbox-then-crop every vertical video down to a strip of its middle.

    Each field falls back to the first clip on its own, so the caller can fix the
    resolution and still inherit the source FPS (``fps`` blank or "auto").
    """
    auto = bool(spec_settings.get("auto_format", True))
    short_side = int(spec_settings.get("target_short_side") or 0)
    raw_width = spec_settings.get("width")
    raw_height = spec_settings.get("height")
    raw_fps = str(spec_settings.get("fps") or "").strip()
    fixed_size = not auto and short_side <= 0 and raw_width and raw_height
    auto_fps = auto or not raw_fps or raw_fps.lower() == "auto"
    if not fixed_size or auto_fps:
        first = result.video_info[result.cues[0].index]

    if fixed_size:
        width = int(raw_width)
        height = int(raw_height)
    elif auto or short_side <= 0:
        width = first.display_width
        height = first.display_height
    else:
        source_width = first.display_width or 1
        source_height = first.display_height or 1
        if source_width >= source_height:
            width = round(short_side * source_width / source_height)
            height = short_side
        else:
            width = short_side
            height = round(short_side * source_height / source_width)
    # ffmpeg's yuv420p chroma needs both sides even; crop= would fail otherwise.
    width += width % 2
    height += height % 2

    if auto_fps:
        fps = first.fps if first.fps > 0 else Fraction(30, 1)
    else:
        fps = Fraction(raw_fps).limit_denominator(1001)
    return EDIT.RenderSettings(
        output_path=output_path,
        width=width,
        height=height,
        fps=fps,
        zoom_percent=Decimal(str(spec_settings.get("zoom_percent", 100))),
        fade_ms=int(round(float(spec_settings.get("fade_seconds", 0.0)) * 1000)),
        encoder_mode=str(spec_settings.get("encoder_mode", "auto")),
        quality=int(spec_settings.get("quality", 20)),
        lossless_video=bool(spec_settings.get("lossless_video", False)),
        audio_mode=str(spec_settings.get("audio_mode", "auto")),
        image_motion=bool(spec_settings.get("image_motion", True)),
        image_motion_amount=float(spec_settings.get("image_motion_amount", 0.12)),
    )


def _verify(result, settings, plan, partial: Path) -> None:
    """Same output guarantees RenderWorker.run enforces before committing."""
    verified = EDIT.probe_media(partial, result.ffprobe_path, timeout_seconds=30)
    if not verified.has_video or not verified.has_audio:
        raise EDIT.TimelineError("File đầu ra thiếu stream video hoặc audio.")
    if (verified.display_width != settings.width
            or verified.display_height != settings.height):
        raise EDIT.TimelineError(
            f"Độ phân giải sai: {verified.display_width}×{verified.display_height}, "
            f"cần {settings.width}×{settings.height}.")
    if verified.fps <= 0 or abs(float(verified.fps) - float(settings.fps)) > 0.01:
        raise EDIT.TimelineError(
            f"FPS sai: {float(verified.fps):.3f}, cần {float(settings.fps):.3f}.")
    tolerance = max(35, EDIT._ceil_fraction(Fraction(1000, 1) / settings.fps) + 5)
    video_ms = verified.video_duration_ms or verified.duration_ms
    audio_ms = verified.audio_duration_ms or verified.duration_ms
    if video_ms + tolerance < plan.target_ms:
        raise EDIT.TimelineError(
            f"Video đầu ra ngắn bất thường: {EDIT.format_duration(video_ms)}/"
            f"{EDIT.format_duration(plan.target_ms)}.")
    expected_audio = (result.audio_info.duration_ms if plan.audio_copy
                      else plan.target_ms)
    if audio_ms + 100 < expected_audio:
        raise EDIT.TimelineError(
            f"Audio đầu ra ngắn bất thường: {EDIT.format_duration(audio_ms)}/"
            f"{EDIT.format_duration(expected_audio)}.")


@dataclass(frozen=True)
class _CheckpointChunk:
    number: int
    result: EDIT.AnalysisResult
    plan: EDIT.RenderPlan
    source_start_frames: tuple[int, ...]
    first_scene: int
    last_scene: int


_CHECKPOINT_VERSION = 2


def _frame_to_ms(frame: int, fps: Fraction) -> int:
    return EDIT._round_fraction(Fraction(frame, 1) * 1000 / fps)


def _build_checkpoint_chunks(
    result: EDIT.AnalysisResult,
    settings: EDIT.RenderSettings,
    full_plan: EDIT.RenderPlan,
    scenes_per_chunk: int,
) -> list[_CheckpointChunk]:
    """Split the timeline at completed transition boundaries.

    A chunk includes the first scene of the next chunk just long enough to bake
    that boundary's xfade.  The next chunk resumes the same source clip after
    those frames.  Therefore the encoded files can be concatenated with stream
    copy: no hard cuts and no second lossy video encode.
    """
    scenes_per_chunk = max(2, int(scenes_per_chunk))
    fps = settings.fps
    starts = [EDIT._ms_to_nearest_frame(cue.start_ms, fps) for cue in result.cues]
    ends = [EDIT._ms_to_nearest_frame(cue.end_ms, fps) for cue in result.cues]
    requested_mix = max(0, EDIT._ms_to_nearest_frame(settings.fade_ms, fps))
    transition_frames = [0] * len(result.cues)
    for index in range(1, len(result.cues)):
        scene_frames = ends[index] - starts[index]
        transition_frames[index] = (
            1 if requested_mix < 2 or scene_frames < 3
            else min(requested_mix, scene_frames - 1)
        )

    chunks: list[_CheckpointChunk] = []
    scene_count = len(result.cues)
    for first in range(0, scene_count, scenes_per_chunk):
        stop = min(scene_count, first + scenes_per_chunk)
        # Cut one frame after the xfade. The overlap scene then has mix+1 frames,
        # so build_render_plan uses the exact same mix length as the full graph.
        global_start = (0 if first == 0 else
                        starts[first] + transition_frames[first] + 1)
        global_end = (full_plan.total_frames if stop == scene_count else
                      starts[stop] + transition_frames[stop] + 1)
        included_stop = stop if stop == scene_count else stop + 1
        local_cues: list[EDIT.Cue] = []
        source_offsets: list[int] = []

        for index in range(first, included_stop):
            cue = result.cues[index]
            local_start_frame = starts[index] - global_start
            local_end_frame = ends[index] - global_start
            source_offset = 0
            if index == first and first > 0:
                source_offset = global_start - starts[index]
                local_start_frame = 0
            if index == stop and stop < scene_count:
                local_end_frame = global_end - global_start
            elif index == scene_count - 1 and stop == scene_count:
                # Audio can be longer than the cue list. Keep the last image/video
                # held until the full plan target, just like the monolithic graph.
                local_end_frame = global_end - global_start
            if local_end_frame <= local_start_frame:
                raise EDIT.TimelineError(
                    f"Không thể tạo checkpoint tại cảnh {cue.index}.")
            local_cues.append(EDIT.Cue(
                index=cue.index,
                start_ms=_frame_to_ms(local_start_frame, fps),
                end_ms=_frame_to_ms(local_end_frame, fps),
                line_number=cue.line_number,
            ))
            source_offsets.append(source_offset)

        chunk_result = EDIT.AnalysisResult(
            cues=local_cues,
            video_paths={cue.index: result.video_paths[cue.index] for cue in local_cues},
            video_info={cue.index: result.video_info[cue.index] for cue in local_cues},
            audio_info=result.audio_info,
            ffmpeg_path=result.ffmpeg_path,
            ffprobe_path=result.ffprobe_path,
            nvenc_available=result.nvenc_available,
            warnings=list(result.warnings),
        )
        offsets = tuple(source_offsets)
        # Độ dài THẬT của từng cảnh, đo trên timeline đầy đủ. Cue cục bộ của
        # chunk đã bị cắt cho vừa ranh giới nên không dùng để tính chuyển động
        # được: nửa sau của một cảnh bị cắt phải chạy tiếp đúng chỗ nửa đầu
        # dừng lại, không phải bắt đầu lại từ đầu.
        motion_totals = tuple(
            ends[index] - starts[index] for index in range(first, included_stop))
        chunk_plan = EDIT.build_render_plan(
            chunk_result, settings, video_only=True,
            source_start_frames=offsets, motion_frames=motion_totals)
        expected_frames = global_end - global_start
        if chunk_plan.total_frames != expected_frames:
            raise EDIT.TimelineError(
                f"Checkpoint {len(chunks) + 1} lệch "
                f"{chunk_plan.total_frames - expected_frames} frame.")
        chunks.append(_CheckpointChunk(
            number=len(chunks) + 1,
            result=chunk_result,
            plan=chunk_plan,
            source_start_frames=offsets,
            first_scene=first + 1,
            last_scene=stop,
        ))
    return chunks


def _file_identity(path: Path) -> dict:
    stat = path.stat()
    return {
        "path": str(path.resolve(strict=False)),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _checkpoint_signature(
    timeline: Path,
    audio: Path,
    result: EDIT.AnalysisResult,
    settings: EDIT.RenderSettings,
    scenes_per_chunk: int,
) -> str:
    payload = {
        "version": _CHECKPOINT_VERSION,
        "timeline": _file_identity(timeline),
        "audio": _file_identity(audio),
        "videos": [_file_identity(result.video_paths[cue.index]) for cue in result.cues],
        "settings": {
            "width": settings.width,
            "height": settings.height,
            "fps": str(settings.fps),
            "zoom": str(settings.zoom_percent),
            "fade_ms": settings.fade_ms,
            "encoder": settings.encoder_mode,
            "quality": settings.quality,
            "lossless": settings.lossless_video,
            "audio": settings.audio_mode,
            "image_motion": bool(getattr(settings, "image_motion", False)),
            "image_motion_amount": round(
                float(getattr(settings, "image_motion_amount", 0.0)), 4),
            "scenes_per_chunk": scenes_per_chunk,
        },
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _checkpoint_is_valid(
    path: Path,
    chunk: _CheckpointChunk,
    settings: EDIT.RenderSettings,
) -> bool:
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        media = EDIT.probe_media(path, chunk.result.ffprobe_path, timeout_seconds=30)
    except Exception:  # noqa: BLE001
        return False
    tolerance = max(35, EDIT._ceil_fraction(Fraction(1000, 1) / settings.fps) + 5)
    duration = media.video_duration_ms or media.duration_ms
    return (
        media.has_video
        and media.display_width == settings.width
        and media.display_height == settings.height
        and media.fps > 0
        and abs(float(media.fps) - float(settings.fps)) <= 0.01
        and duration + tolerance >= chunk.plan.target_ms
    )


def _concat_file_line(path: Path) -> str:
    escaped = path.resolve(strict=False).as_posix().replace("'", "'\\''")
    return f"file '{escaped}'"


def _mux_audio_command(
    result: EDIT.AnalysisResult,
    plan: EDIT.RenderPlan,
    joined_video: Path,
    output: Path,
) -> list[str]:
    duration = EDIT._fraction_seconds_text(plan.output_duration)
    command = [
        result.ffmpeg_path, "-hide_banner", "-y", "-loglevel", "warning",
        "-i", str(joined_video), "-i", str(result.audio_info.path),
    ]
    if plan.audio_copy:
        command.extend(["-map", "0:v:0", "-map", "1:a:0", "-c:a", "copy"])
    else:
        command.extend([
            "-filter_complex",
            f"[1:a:0]asetpts=PTS-STARTPTS,apad,atrim=duration={duration},"
            "asetpts=PTS-STARTPTS[aout]",
            "-map", "0:v:0", "-map", "[aout]",
        ])
        if plan.audio_codec == "alac":
            command.extend(["-c:a", "alac"])
        else:
            command.extend(["-c:a", "aac", "-b:a", "320k"])
    command.extend([
        "-c:v", "copy", "-t", duration,
        "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn",
        "-movflags", "+faststart", "-progress", "pipe:1",
        "-stats_period", "0.25", "-nostats", str(output),
    ])
    return command


def _dry_placeholder(result, settings, plan, output: Path) -> dict:
    """No filter render — emit a valid mp4 at the real target format so the graph
    can be wired/tested without a full encode."""
    dur = EDIT._fraction_seconds_text(plan.output_duration)
    cmd = [
        result.ffmpeg_path, "-hide_banner", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i",
        f"color=c=black:s={settings.width}x{settings.height}:"
        f"r={EDIT._fps_text(settings.fps)}:d={dur}",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-t", dur, "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(output),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          creationflags=EDIT._creationflags())
    if proc.returncode != 0 or not output.is_file() or output.stat().st_size == 0:
        raise EDIT.TimelineError("Dry-run placeholder lỗi: " + (proc.stderr or "")[-400:])
    return {"ok": True, "output": str(output), "dry_run": True,
            "width": settings.width, "height": settings.height,
            "fps": float(settings.fps), "duration_ms": plan.target_ms}


def _render_with_checkpoints(
    timeline: Path,
    audio: Path,
    output: Path,
    result: EDIT.AnalysisResult,
    settings: EDIT.RenderSettings,
    full_plan: EDIT.RenderPlan,
    scenes_per_chunk: int,
) -> dict:
    chunks = _build_checkpoint_chunks(
        result, settings, full_plan, scenes_per_chunk)
    signature = _checkpoint_signature(
        timeline, audio, result, settings, scenes_per_chunk)
    checkpoint_parent = output.parent / ".edit_checkpoints"
    checkpoint_dir = checkpoint_parent / f"{output.stem}-{signature[:16]}"
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "version": _CHECKPOINT_VERSION,
        "signature": signature,
        "output": str(output.resolve(strict=False)),
        "chunks": len(chunks),
        "scenes_per_chunk": scenes_per_chunk,
    }
    (checkpoint_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    _emit(stage="checkpoint_plan", chunks=len(chunks), scenes=len(result.cues),
          checkpoint_dir=str(checkpoint_dir))

    temp_dir = Path(tempfile.mkdtemp(prefix=".edit_join_", dir=str(output.parent)))
    diagnostic = output.with_name(f"{output.stem}.nvenc_error.log")
    chunk_paths: list[Path] = []
    try:
        for index, chunk in enumerate(chunks):
            final_chunk = checkpoint_dir / f"chunk_{chunk.number:04d}.mp4"
            chunk_paths.append(final_chunk)
            progress_base = index * 94 / len(chunks)
            progress_span = 94 / len(chunks)
            if _checkpoint_is_valid(final_chunk, chunk, settings):
                _emit(stage="checkpoint", done=index + 1, total=len(chunks),
                      reused=True, first_scene=chunk.first_scene,
                      last_scene=chunk.last_scene,
                      percent=int(progress_base + progress_span))
                continue
            final_chunk.unlink(missing_ok=True)

            graph_path = checkpoint_dir / f"chunk_{chunk.number:04d}.graph.txt"
            graph_path.write_text(chunk.plan.graph, encoding="utf-8", newline="\n")
            partial = checkpoint_dir / (
                f".chunk_{chunk.number:04d}.part.{uuid.uuid4().hex}.mp4")
            cwd = chunk.result.video_paths[chunk.result.cues[0].index].parent
            _emit(stage="checkpoint", done=index, total=len(chunks), reused=False,
                  first_scene=chunk.first_scene, last_scene=chunk.last_scene,
                  percent=int(progress_base))

            command = EDIT.build_ffmpeg_command(
                chunk.result, settings, chunk.plan, graph_path, partial,
                use_short_video_paths=True, video_only=True)
            return_code, stderr_lines, failed_percent = _run_ffmpeg(
                command, chunk.plan.target_ms, cwd,
                progress_base=progress_base, progress_span=progress_span)

            if (return_code != 0 and chunk.plan.effective_encoder == "nvenc"
                    and settings.encoder_mode == "auto"):
                first_error = _error_summary(stderr_lines)
                with diagnostic.open("a", encoding="utf-8") as handle:
                    handle.write(
                        f"Checkpoint {chunk.number}/{len(chunks)} NVENC failed "
                        f"at {failed_percent}%\n{first_error}\n")
                _emit(stage="retry_checkpoint", chunk=chunk.number,
                      chunks=len(chunks), failed_percent=failed_percent,
                      overall_percent=int(progress_base), msg=first_error,
                      log=str(diagnostic))
                partial.unlink(missing_ok=True)
                command = EDIT.build_ffmpeg_command(
                    chunk.result, settings, chunk.plan, graph_path, partial,
                    encoder_override="nvenc", use_short_video_paths=True,
                    video_only=True)
                return_code, stderr_lines, failed_percent = _run_ffmpeg(
                    command, chunk.plan.target_ms, cwd,
                    progress_base=progress_base, progress_span=progress_span)

                if return_code != 0:
                    second_error = _error_summary(stderr_lines)
                    with diagnostic.open("a", encoding="utf-8") as handle:
                        handle.write(
                            f"Checkpoint {chunk.number}/{len(chunks)} NVENC retry "
                            f"failed at {failed_percent}%\n{second_error}\n")
                    _emit(stage="fallback_checkpoint", chunk=chunk.number,
                          chunks=len(chunks), failed_percent=failed_percent,
                          overall_percent=int(progress_base), msg=second_error,
                          log=str(diagnostic))
                    partial.unlink(missing_ok=True)
                    command = EDIT.build_ffmpeg_command(
                        chunk.result, settings, chunk.plan, graph_path, partial,
                        encoder_override="x264_fallback",
                        use_short_video_paths=True, video_only=True)
                    return_code, stderr_lines, failed_percent = _run_ffmpeg(
                        command, chunk.plan.target_ms, cwd,
                        progress_base=progress_base, progress_span=progress_span)

            if return_code != 0:
                partial.unlink(missing_ok=True)
                raise EDIT.TimelineError(
                    f"Checkpoint {chunk.number}/{len(chunks)} thất bại; "
                    f"{index} checkpoint trước đã được giữ để chạy tiếp.\n"
                    + "\n".join(stderr_lines[-14:]))
            if not partial.is_file() or partial.stat().st_size == 0:
                raise EDIT.TimelineError(
                    f"Checkpoint {chunk.number}/{len(chunks)} báo thành công nhưng file rỗng.")
            os.replace(partial, final_chunk)
            if not _checkpoint_is_valid(final_chunk, chunk, settings):
                final_chunk.unlink(missing_ok=True)
                raise EDIT.TimelineError(
                    f"Checkpoint {chunk.number}/{len(chunks)} không đạt kiểm tra đầu ra.")
            _emit(stage="checkpoint", done=index + 1, total=len(chunks),
                  reused=False, first_scene=chunk.first_scene,
                  last_scene=chunk.last_scene,
                  percent=int(progress_base + progress_span))

        _emit(stage="assemble", step="concat", percent=94,
              chunks=len(chunk_paths))
        concat_list = temp_dir / "checkpoints.ffconcat"
        concat_list.write_text(
            "ffconcat version 1.0\n"
            + "\n".join(_concat_file_line(path) for path in chunk_paths)
            + "\n",
            encoding="utf-8", newline="\n")
        joined = temp_dir / "joined-video.mp4"
        concat_command = [
            result.ffmpeg_path, "-hide_banner", "-y", "-loglevel", "warning",
            "-fflags", "+genpts", "-f", "concat", "-safe", "0",
            "-i", str(concat_list), "-map", "0:v:0", "-c:v", "copy", "-an",
            "-map_metadata", "-1", "-map_chapters", "-1",
            "-movflags", "+faststart", "-progress", "pipe:1",
            "-stats_period", "0.25", "-nostats", str(joined),
        ]
        return_code, stderr_lines, _ = _run_ffmpeg(
            concat_command, full_plan.target_ms, None,
            progress_base=94, progress_span=3, progress_stage="assemble")
        if return_code != 0 or not joined.is_file() or joined.stat().st_size == 0:
            raise EDIT.TimelineError(
                "Nối các checkpoint thất bại; checkpoint đã render vẫn được giữ.\n"
                + "\n".join(stderr_lines[-14:]))

        _emit(stage="assemble", step="audio", percent=97)
        partial_output = temp_dir / f"{output.stem}.part.{uuid.uuid4().hex}.mp4"
        mux_command = _mux_audio_command(
            result, full_plan, joined, partial_output)
        return_code, stderr_lines, _ = _run_ffmpeg(
            mux_command, full_plan.target_ms, None,
            progress_base=97, progress_span=2, progress_stage="assemble")
        if return_code != 0:
            raise EDIT.TimelineError(
                "Ghép audio thất bại; checkpoint đã render vẫn được giữ.\n"
                + "\n".join(stderr_lines[-14:]))

        _emit(stage="verify")
        _verify(result, settings, full_plan, partial_output)
        os.replace(partial_output, output)
        _emit(stage="render", percent=100)
        shutil.rmtree(checkpoint_dir, ignore_errors=True)
        try:
            checkpoint_parent.rmdir()
        except OSError:
            pass
        return {"ok": True, "output": str(output), "width": settings.width,
                "height": settings.height, "fps": float(settings.fps),
                "duration_ms": full_plan.target_ms,
                "checkpoints": len(chunks)}
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def render_one(spec: dict) -> dict:
    timeline = Path(spec["timeline_path"])
    video_folder = Path(spec["video_folder"])
    audio = Path(spec["audio_path"])
    output = Path(spec["output_path"])
    output.parent.mkdir(parents=True, exist_ok=True)

    _emit(stage="analyze")
    result = EDIT.analyze_inputs(
        timeline, video_folder, audio, log=lambda m: _emit(stage="analyze", msg=m))
    settings = _build_settings(result, spec.get("settings", {}), output)
    plan = EDIT.build_render_plan(result, settings)
    scenes_per_chunk = max(2, int(os.environ.get("EDIT_CHECKPOINT_SCENES", "24")))
    use_checkpoints = (
        len(result.cues) > scenes_per_chunk
        and os.environ.get("EDIT_DISABLE_CHECKPOINTS") != "1"
    )
    _emit(stage="plan", scenes=len(result.cues), width=settings.width,
          height=settings.height, fps=float(settings.fps),
          duration_ms=plan.target_ms, encoder=plan.effective_encoder,
          checkpoint_scenes=scenes_per_chunk if use_checkpoints else 0)

    if spec.get("dry_run"):
        return _dry_placeholder(result, settings, plan, output)

    if use_checkpoints:
        return _render_with_checkpoints(
            timeline, audio, output, result, settings, plan, scenes_per_chunk)

    temp_dir = Path(tempfile.mkdtemp(prefix=".edit_render_", dir=str(output.parent)))
    try:
        graph_path = temp_dir / "filter_graph.txt"
        graph_path.write_text(plan.graph, encoding="utf-8", newline="\n")
        partial = temp_dir / f"{output.stem}.part.{uuid.uuid4().hex}.mp4"
        cwd = result.video_paths[result.cues[0].index].parent

        command = EDIT.build_ffmpeg_command(
            result, settings, plan, graph_path, partial, use_short_video_paths=True)
        return_code, stderr_lines, failed_percent = _run_ffmpeg(
            command, plan.target_ms, cwd)

        # A transient driver/encoder hiccup must not throw away a mostly-finished
        # fast encode and immediately start a very slow CPU render. Retry NVENC
        # once first; the balanced single-pass args in EDIT are intentionally
        # conservative. Persist the original diagnostic for later inspection.
        if (return_code != 0 and plan.effective_encoder == "nvenc"
                and settings.encoder_mode == "auto"):
            first_error = _error_summary(stderr_lines)
            diagnostic = output.with_name(f"{output.stem}.nvenc_error.log")
            diagnostic.write_text(
                f"NVENC failed at {failed_percent}%\n{first_error}\n",
                encoding="utf-8")
            _emit(stage="retry_nvenc", failed_percent=failed_percent,
                  msg=first_error, log=str(diagnostic))
            partial.unlink(missing_ok=True)
            command = EDIT.build_ffmpeg_command(
                result, settings, plan, graph_path, partial,
                encoder_override="nvenc", use_short_video_paths=True)
            return_code, stderr_lines, failed_percent = _run_ffmpeg(
                command, plan.target_ms, cwd)

            if return_code != 0:
                second_error = _error_summary(stderr_lines)
                with diagnostic.open("a", encoding="utf-8") as handle:
                    handle.write(
                        f"NVENC retry failed at {failed_percent}%\n"
                        f"{second_error}\n")
                _emit(stage="fallback_x264", failed_percent=failed_percent,
                      msg=second_error, log=str(diagnostic))
                partial.unlink(missing_ok=True)
                command = EDIT.build_ffmpeg_command(
                    result, settings, plan, graph_path, partial,
                    encoder_override="x264_fallback", use_short_video_paths=True)
                return_code, stderr_lines, failed_percent = _run_ffmpeg(
                    command, plan.target_ms, cwd)

        if return_code != 0:
            raise EDIT.TimelineError(
                "FFmpeg render thất bại:\n" + "\n".join(stderr_lines[-14:]))
        if not partial.is_file() or partial.stat().st_size == 0:
            raise EDIT.TimelineError("FFmpeg báo thành công nhưng file rỗng.")

        _emit(stage="verify")
        _verify(result, settings, plan, partial)
        os.replace(partial, output)
        _emit(stage="render", percent=100)
        return {"ok": True, "output": str(output), "width": settings.width,
                "height": settings.height, "fps": float(settings.fps),
                "duration_ms": plan.target_ms}
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def main() -> int:
    if len(sys.argv) < 2:
        _result({"ok": False, "error": "Thiếu đường dẫn spec JSON."})
        return 1
    try:
        spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        _result({"ok": False, "error": f"Không đọc được spec: {exc}"})
        return 1
    try:
        outcome = render_one(spec)
    except Exception as exc:  # noqa: BLE001
        _result({"ok": False, "error": str(exc)})
        return 1
    _result(outcome)
    return 0 if outcome.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
