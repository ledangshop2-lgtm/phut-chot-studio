"""Parse BGM/SFX allocation files and build a deterministic FFmpeg mix.

The Edit node receives allocation text from graph branches.  Asset IDs are
resolved against user-configured libraries; no absolute media paths need to be
put in prompts or generated TXT files.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus",
    ".wma", ".ac3", ".eac3", ".aiff", ".aif",
}

# Audio transition rules used by the Edit node.  SFX schedule timestamps mark
# the visual event, so the sound is intentionally pre-rolled by 100 ms.  Long
# SFX are capped to two seconds to keep effects punchy and to avoid a source
# file accidentally running under the rest of the video.
SFX_PREROLL_MS = 100
SFX_MAX_DURATION_MS = 2_000
SFX_FADE_OUT_THRESHOLD_MS = 1_000
SFX_FADE_OUT_MS = 500
MUSIC_FADE_MS = 500

_TIME_PATTERN = (
    r"(?:(?:\d+):)?\d{1,2}:\d{2}(?:[,.]\d{1,3})?"
    r"|\d+(?:\.\d+)?s"
)
_TIME_RE = re.compile(rf"(?<![\w.])({_TIME_PATTERN})(?!\w)", re.IGNORECASE)


class AudioMixError(ValueError):
    """The allocation text, library, or generated mix plan is invalid."""


@dataclass(frozen=True)
class AudioCue:
    asset_id: str
    start_ms: int
    end_ms: int | None = None
    volume: float = 1.0
    line_number: int = 0


@dataclass(frozen=True)
class ResolvedAudioCue:
    asset_id: str
    path: Path
    start_ms: int
    end_ms: int | None = None
    volume: float = 1.0
    line_number: int = 0
    kind: str = "sfx"


def parse_timestamp(value: object) -> int:
    """Convert seconds or HH:MM:SS.mmm/MM:SS.mmm into milliseconds."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
    else:
        raw = str(value or "").strip().lower().replace(",", ".")
        if raw.endswith("s"):
            raw = raw[:-1].strip()
        parts = raw.split(":")
        try:
            if len(parts) == 1:
                seconds = float(parts[0])
            elif len(parts) == 2:
                minutes, secs = int(parts[0]), float(parts[1])
                if minutes < 0 or not 0 <= secs < 60:
                    raise ValueError
                seconds = minutes * 60 + secs
            elif len(parts) == 3:
                hours, minutes, secs = int(parts[0]), int(parts[1]), float(parts[2])
                if hours < 0 or not 0 <= minutes < 60 or not 0 <= secs < 60:
                    raise ValueError
                seconds = hours * 3600 + minutes * 60 + secs
            else:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise AudioMixError(f"Mốc thời gian không hợp lệ: {value!r}") from exc
    if seconds < 0:
        raise AudioMixError(f"Mốc thời gian không được âm: {value!r}")
    return int(round(seconds * 1000))


def _parse_volume(value: object | None) -> float:
    if value is None or str(value).strip() == "":
        return 1.0
    raw = str(value).strip()
    try:
        db_match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*dB", raw, re.IGNORECASE)
        if db_match:
            # FFmpeg's volume filter uses a linear multiplier. Convert the dB
            # column used by the allocation TXT into that multiplier.
            volume = 10.0 ** (float(db_match.group(1)) / 20.0)
        else:
            volume = float(raw[:-1]) / 100.0 if raw.endswith("%") else float(raw)
    except (ValueError, OverflowError) as exc:
        raise AudioMixError(f"Âm lượng không hợp lệ: {value!r}") from exc
    if not 0 <= volume <= 10:
        raise AudioMixError("Âm lượng mỗi cue phải nằm trong khoảng 0–10.")
    return volume


def _mapping_cue(obj: dict, kind: str, line_number: int = 0) -> AudioCue:
    asset_id = next((obj.get(key) for key in (
        "music_id", "sfx_id", "audio_id", "asset_id", "id", "file"
    ) if obj.get(key) not in (None, "")), None)
    if asset_id is None:
        raise AudioMixError(f"Cue {line_number or '?'} thiếu ID nhạc/SFX.")
    start = next((obj.get(key) for key in (
        "start", "start_time", "time", "at"
    ) if obj.get(key) not in (None, "")), None)
    if start is None:
        if kind == "music":
            start_ms = 0
        else:
            raise AudioMixError(f"Cue {line_number or '?'} ({asset_id}) thiếu thời gian bắt đầu.")
    else:
        start_ms = parse_timestamp(start)
    end = next((obj.get(key) for key in ("end", "end_time", "stop")
                if obj.get(key) not in (None, "")), None)
    end_ms = parse_timestamp(end) if end is not None else None
    duration = next((obj.get(key) for key in ("duration", "length")
                     if obj.get(key) not in (None, "")), None)
    if end_ms is None and duration is not None:
        end_ms = start_ms + parse_timestamp(duration)
    if end_ms is not None and end_ms <= start_ms:
        raise AudioMixError(
            f"Cue {line_number or '?'} ({asset_id}) có thời gian kết thúc không lớn hơn bắt đầu.")
    return AudioCue(
        asset_id=str(asset_id).strip().strip('"\''),
        start_ms=start_ms,
        end_ms=end_ms,
        volume=_parse_volume(obj.get("volume", obj.get("gain"))),
        line_number=line_number,
    )


def _named_value(line: str, names: tuple[str, ...], value_pattern: str) -> str | None:
    names_re = "|".join(re.escape(name) for name in names)
    match = re.search(
        rf"(?<![\w])(?:{names_re})\s*[:=]\s*({value_pattern})",
        line, re.IGNORECASE,
    )
    return match.group(1).strip() if match else None


def _line_asset_id(line: str) -> str | None:
    named = re.search(
        r"(?<![\w])(?:music_id|sfx_id|audio_id|asset_id|id)\s*[:=]\s*"
        r'(?:"([^"]+)"|\'([^\']+)\'|([^\s|,;]+))',
        line, re.IGNORECASE,
    )
    if named:
        return next(value for value in named.groups() if value is not None).strip()

    candidates: list[str] = []
    for part in re.split(r"[|;\t]+", line):
        value = part.strip().strip("[](){}")
        if not value or _TIME_RE.search(value) or "-->" in value:
            continue
        value = re.sub(r"^\s*\d+\s*[.)-]\s*", "", value).strip()
        value = re.sub(r"^(?:bgm|music|nhạc nền|nhac nen|sfx)\s*[:=]\s*", "",
                       value, flags=re.IGNORECASE).strip()
        if (not value
                or re.fullmatch(r"[+-]?\d+(?:\.\d+)?\s*(?:%|dB)?",
                                value, re.IGNORECASE)):
            continue
        if re.match(r"^(?:start|end|time|at|duration|volume|gain)\s*[:=]",
                    value, re.IGNORECASE):
            continue
        candidates.append(value.strip('"\''))
    if candidates:
        return candidates[0]

    remainder = _TIME_RE.sub(" ", line)
    remainder = re.sub(r"-->|\b(?:start|end|time|at|duration|volume|gain)\s*[:=]",
                       " ", remainder, flags=re.IGNORECASE)
    remainder = re.sub(r"^\s*\d+\s*[.)-]\s*", "", remainder)
    remainder = re.sub(r"^(?:bgm|music|nhạc nền|nhac nen|sfx)\s*[:=]?\s*", "",
                       remainder, flags=re.IGNORECASE)
    remainder = remainder.strip(" |,;:-\t[](){}\"'")
    return remainder or None


def _parse_text_line(line: str, kind: str, line_number: int) -> AudioCue:
    time_values = [match.group(1) for match in _TIME_RE.finditer(line)]
    start = _named_value(line, ("start", "start_time", "time", "at"), _TIME_PATTERN)
    end = _named_value(line, ("end", "end_time", "stop"), _TIME_PATTERN)
    duration = _named_value(line, ("duration", "length"), _TIME_PATTERN)
    volume = _named_value(
        line, ("volume", "gain"), r"[+-]?\d+(?:\.\d+)?\s*(?:%|dB)?")
    if volume is None:
        db_value = re.search(
            r"(?<![\w.])([+-]?\d+(?:\.\d+)?\s*dB)\b", line, re.IGNORECASE)
        percent_value = re.search(r"(?<![\w.])([+-]?\d+(?:\.\d+)?%)", line)
        found_volume = db_value or percent_value
        volume = found_volume.group(1) if found_volume else None

    if start is None and time_values:
        start = time_values[0]
    if end is None and len(time_values) >= 2 and ("-->" in line or kind == "music"):
        end = time_values[1]
    asset_id = _line_asset_id(line)
    if not asset_id:
        raise AudioMixError(f"Dòng {line_number} thiếu ID nhạc/SFX: {line}")

    obj: dict[str, object] = {"id": asset_id}
    if start is not None:
        obj["start"] = start
    if end is not None:
        obj["end"] = end
    if duration is not None:
        obj["duration"] = duration
    if volume is not None:
        obj["volume"] = volume
    return _mapping_cue(obj, kind, line_number)


def parse_schedule(text: str, kind: str) -> list[AudioCue]:
    """Parse a music/SFX schedule from JSON or human-friendly TXT lines.

    Supported TXT examples::

        1 | 00:00:00,000 --> 00:00:30,000 | MUSIC_001
        00:00:05.200 | SFX_DOOR
        id=SFX_HIT | start=12.5s | volume=80%
        1 | FPD-0235 | -11.9 dB | 00:00:00.000 | 00:00:12.680
        SFX-00010 | -17.9 dB | 00:00:12.460

    JSON accepts ``id``/``music_id``/``sfx_id``, ``start``, optional ``end`` or
    ``duration``, and optional ``volume``.
    """
    if kind not in {"music", "sfx"}:
        raise ValueError(f"Unknown schedule kind: {kind}")
    raw = (text or "").lstrip("\ufeff").strip()
    if not raw:
        return []

    if raw[0] in "[{":
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None
        if data is not None:
            if isinstance(data, dict):
                for key in ("events", "items", "music", "background_music", "sfx"):
                    if isinstance(data.get(key), list):
                        data = data[key]
                        break
                else:
                    data = [data]
            if not isinstance(data, list):
                raise AudioMixError("JSON phân bổ phải là một danh sách cue.")
            cues = []
            for index, obj in enumerate(data, 1):
                if not isinstance(obj, dict):
                    raise AudioMixError(f"Cue JSON số {index} phải là object.")
                cues.append(_mapping_cue(obj, kind, index))
            return sorted(cues, key=lambda cue: (cue.start_ms, cue.line_number))

    cues: list[AudioCue] = []
    for line_number, source_line in enumerate(raw.splitlines(), 1):
        line = source_line.strip()
        if not line or line.startswith(("#", "//", "```")):
            continue
        lower = line.casefold()
        if re.fullmatch(r"\|?\s*:?-{2,}[-:|\s]*", line):
            continue  # Markdown table separator
        if not _TIME_RE.search(line) and "|" in line and "id" in lower:
            continue  # ID/volume/time column header used by both supplied formats
        if not _TIME_RE.search(line) and "id" in lower and any(
                word in lower for word in (
                    "start", "end", "time", "bắt đầu", "kết thúc", "thời gian",
                    "bat dau", "ket thuc", "thoi gian")):
            continue  # table/CSV-style header
        if not _TIME_RE.search(line) and line.startswith("**"):
            continue  # Markdown prose heading
        cues.append(_parse_text_line(line, kind, line_number))
    if not cues:
        raise AudioMixError("TXT phân bổ không có cue hợp lệ.")
    return sorted(cues, key=lambda cue: (cue.start_ms, cue.line_number))


def resolve_library(cues: list[AudioCue], library: str | Path,
                    kind: str) -> list[ResolvedAudioCue]:
    """Resolve cue IDs to audio files under ``library`` (recursively)."""
    root = Path(library).expanduser()
    if not root.is_dir():
        label = "nhạc nền" if kind == "music" else "SFX"
        raise AudioMixError(f"Chưa cấu hình đúng thư mục kho {label}: {root}")

    by_name: dict[str, list[Path]] = {}
    by_stem: dict[str, list[Path]] = {}
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.casefold() not in AUDIO_EXTENSIONS:
            continue
        by_name.setdefault(path.name.casefold(), []).append(path)
        by_stem.setdefault(path.stem.casefold(), []).append(path)

    resolved: list[ResolvedAudioCue] = []
    for cue in cues:
        key = cue.asset_id.strip().strip('"\'')
        matches = by_name.get(key.casefold(), [])
        if not matches:
            # An extension is optional. Preserve dots that are part of the ID
            # itself (e.g. ``ambient.v2``) instead of treating ``.v2`` as one.
            key_path = Path(key)
            stem_key = (key_path.stem if key_path.suffix.casefold() in AUDIO_EXTENSIONS
                        else key)
            matches = by_stem.get(stem_key.casefold(), [])
        if not matches:
            raise AudioMixError(
                f"Không tìm thấy ID {key!r} trong kho {root}. "
                "Tên ID phải trùng tên file hoặc tên file không có đuôi.")
        unique = list(dict.fromkeys(path.resolve() for path in matches))
        if len(unique) > 1:
            shown = ", ".join(str(path.relative_to(root.resolve())) for path in unique[:5])
            raise AudioMixError(
                f"ID {key!r} bị trùng trong kho ({shown}). Hãy đổi thành ID duy nhất.")
        resolved.append(ResolvedAudioCue(
            asset_id=key,
            path=unique[0],
            start_ms=cue.start_ms,
            end_ms=cue.end_ms,
            volume=cue.volume,
            line_number=cue.line_number,
            kind=kind,
        ))
    return resolved


def _seconds(milliseconds: int) -> str:
    value = milliseconds / 1000.0
    return f"{value:.3f}".rstrip("0").rstrip(".") or "0"


def build_mix_command(
    ffmpeg: str,
    input_video: str | Path,
    output_video: str | Path,
    filter_graph_path: str | Path,
    music: list[ResolvedAudioCue],
    sfx: list[ResolvedAudioCue],
    duration_ms: int,
    music_volume: float,
    sfx_volume: float,
    on_skip: Callable[[str], None] | None = None,
) -> tuple[list[str], str, list[ResolvedAudioCue]]:
    """Return the FFmpeg command, filter graph, and effective ordered cues.

    ``on_skip`` receives one message per cue dropped for falling outside the
    rendered video, so the caller can log it. An empty ``effective`` list means
    there is nothing to mix and the caller should keep the rendered video.
    """
    if duration_ms <= 0:
        raise AudioMixError("Không xác định được thời lượng video để ghép âm thanh.")
    if not 0 <= music_volume <= 10 or not 0 <= sfx_volume <= 10:
        raise AudioMixError("Âm lượng nhạc nền/SFX phải nằm trong khoảng 0–10.")

    def skip(cue: ResolvedAudioCue, why: str) -> None:
        """A cue that cannot be heard is dropped, never fatal.

        The schedule is written against an estimated timeline while the real
        video length comes from the render, so the last cue can land a few
        milliseconds past the end. Failing there threw away a finished render
        (a 25-minute encode) over an inaudible sound.
        """
        label = "Nhạc" if cue.kind == "music" else "SFX"
        message = (f"{label} {cue.asset_id!r} bị bỏ qua: {why} "
                   f"(video dài {_seconds(duration_ms)}s).")
        skipped.append(message)
        if on_skip is not None:
            on_skip(message)

    skipped: list[str] = []
    effective: list[ResolvedAudioCue] = []
    ordered_music = sorted(music, key=lambda cue: (cue.start_ms, cue.line_number))
    for index, cue in enumerate(ordered_music):
        if cue.start_ms >= duration_ms:
            skip(cue, f"bắt đầu ở {_seconds(cue.start_ms)}s, ngoài thời lượng video")
            continue
        next_start = (ordered_music[index + 1].start_ms
                      if index + 1 < len(ordered_music) else duration_ms)
        end_ms = cue.end_ms if cue.end_ms is not None else next_start
        end_ms = min(end_ms, duration_ms)
        if end_ms <= cue.start_ms:
            skip(cue, "đoạn nhạc có thời lượng bằng 0")
            continue
        effective.append(ResolvedAudioCue(**{
            **cue.__dict__, "end_ms": end_ms,
        }))
    for cue in sorted(sfx, key=lambda value: (value.start_ms, value.line_number)):
        # Play every SFX about 0.1 s before the timestamp written in the TXT.
        # Shift the whole cue (rather than extending only its beginning), then
        # cap it to at most 2 s.  A cue without an explicit end therefore gets
        # a deterministic 2 s window instead of running until EOF/video end.
        # The shift is applied BEFORE the bounds check: a cue a few ms past the
        # end is still audible once moved 0.1 s earlier.
        start_ms = max(0, cue.start_ms - SFX_PREROLL_MS)
        if start_ms >= duration_ms:
            skip(cue, f"bắt đầu ở {_seconds(cue.start_ms)}s, ngoài thời lượng video")
            continue
        requested_ms = (
            cue.end_ms - cue.start_ms
            if cue.end_ms is not None
            else SFX_MAX_DURATION_MS
        )
        cue_duration_ms = min(requested_ms, SFX_MAX_DURATION_MS)
        end_ms = min(start_ms + cue_duration_ms, duration_ms)
        if end_ms <= start_ms:
            skip(cue, "không còn thời lượng nào nằm trong video")
            continue
        effective.append(ResolvedAudioCue(**{
            **cue.__dict__, "start_ms": start_ms, "end_ms": end_ms,
        }))

    command = [
        str(ffmpeg), "-hide_banner", "-y", "-loglevel", "warning",
        "-i", str(input_video),
    ]
    for cue in effective:
        if cue.kind == "music":
            command.extend(["-stream_loop", "-1"])
        command.extend(["-i", str(cue.path)])

    audio_format = (
        "aresample=48000,"
        "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    )
    parts = [f"[0:a:0]{audio_format},volume=1[base]"]
    labels = ["[base]"]
    for input_index, cue in enumerate(effective, 1):
        filters = [audio_format]
        if cue.end_ms is not None:
            filters.append(f"atrim=duration={_seconds(cue.end_ms - cue.start_ms)}")
        filters.append("asetpts=PTS-STARTPTS")
        base_volume = music_volume if cue.kind == "music" else sfx_volume
        filters.append(f"volume={base_volume * cue.volume:.6f}")

        cue_duration_ms = (cue.end_ms - cue.start_ms) if cue.end_ms is not None else None
        if cue.kind == "music" and cue_duration_ms:
            # Every music cue starts at silence and reaches its assigned dB
            # over the first 0.5 s.  It also fades cleanly to silence at the
            # end instead of being hard-cut.  Very short cues split their
            # duration equally so the fades never overlap incorrectly.
            fade_ms = min(MUSIC_FADE_MS, cue_duration_ms // 2)
            if fade_ms > 0:
                filters.append(
                    f"afade=t=in:st=0:d={_seconds(fade_ms)}"
                )
                filters.append(
                    "afade=t=out:"
                    f"st={_seconds(cue_duration_ms - fade_ms)}:"
                    f"d={_seconds(fade_ms)}"
                )
        elif cue.kind == "sfx" and cue_duration_ms > SFX_FADE_OUT_THRESHOLD_MS:
            # Only SFX longer than 1 s need a tail fade.  Use up to the final
            # 0.5 s so a 2 s cap never ends with an audible hard cut.
            fade_ms = min(
                SFX_FADE_OUT_MS,
                cue_duration_ms - SFX_FADE_OUT_THRESHOLD_MS,
            )
            if fade_ms > 0:
                filters.append(
                    "afade=t=out:"
                    f"st={_seconds(cue_duration_ms - fade_ms)}:"
                    f"d={_seconds(fade_ms)}"
                )
        if cue.start_ms:
            filters.append(f"adelay={cue.start_ms}:all=1")
        label = f"mix{input_index}"
        parts.append(f"[{input_index}:a:0]" + ",".join(filters) + f"[{label}]")
        labels.append(f"[{label}]")

    parts.append(
        "".join(labels)
        + f"amix=inputs={len(labels)}:duration=longest:dropout_transition=0:normalize=0,"
          "alimiter=limit=0.95,"
        + f"atrim=duration={_seconds(duration_ms)},asetpts=PTS-STARTPTS[aout]"
    )
    graph = ";\n".join(parts) + "\n"
    command.extend([
        "-filter_complex_script", str(filter_graph_path),
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "320k",
        "-t", _seconds(duration_ms),
        "-map_metadata", "0", "-map_chapters", "0", "-sn", "-dn",
        "-movflags", "+faststart",
        "-progress", "pipe:1", "-stats_period", "0.25", "-nostats",
        str(output_video),
    ])
    return command, graph, effective


def cue_dict(cue: ResolvedAudioCue) -> dict[str, object]:
    """JSON-safe cue data for the Edit node's audit spec."""
    return {
        "id": cue.asset_id,
        "file": str(cue.path),
        "start_ms": cue.start_ms,
        "end_ms": cue.end_ms,
        "volume": cue.volume,
        "kind": cue.kind,
    }
