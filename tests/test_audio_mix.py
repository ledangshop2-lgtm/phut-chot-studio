from pathlib import Path

import pytest

from app.media.audio_mix import (
    AudioCue,
    AudioMixError,
    ResolvedAudioCue,
    build_mix_command,
    parse_schedule,
    resolve_library,
)


def test_parse_pipe_schedules_and_named_volume():
    music = parse_schedule(
        "| STT | Bắt đầu | Kết thúc | ID nhạc |\n"
        "|---|---|---|---|\n"
        "1 | 00:00:00,000 --> 00:00:30,000 | MUSIC_001\n"
        "2 | 00:00:30,000 --> 00:01:00,000 | MUSIC_002 | volume=50%",
        "music",
    )
    sfx = parse_schedule(
        "00:00:05.200 | SFX_DOOR\n"
        "id=SFX_HIT | start=12.5s | volume=80%",
        "sfx",
    )

    assert [(cue.asset_id, cue.start_ms, cue.end_ms) for cue in music] == [
        ("MUSIC_001", 0, 30_000),
        ("MUSIC_002", 30_000, 60_000),
    ]
    assert music[1].volume == 0.5
    assert [(cue.asset_id, cue.start_ms) for cue in sfx] == [
        ("SFX_DOOR", 5_200),
        ("SFX_HIT", 12_500),
    ]
    assert sfx[1].volume == 0.8


def test_parse_json_schedule():
    cues = parse_schedule(
        '{"events":[{"music_id":"calm_01","start":0,"duration":8.5}]}',
        "music",
    )
    assert cues == [AudioCue("calm_01", 0, 8_500, 1.0, 1)]


def test_parse_supplied_db_music_and_sfx_formats():
    music = parse_schedule(
        "ĐOẠN | ID NHẠC | ÂM LƯỢNG | TỪ | ĐẾN\n"
        "1 | FPD-0235 | -11.9 dB | 00:00:00.000 | 00:00:12.680\n"
        "2 | FPD-0235 | -11.9 dB | 00:00:12.680 | 00:00:20.520",
        "music",
    )
    sfx = parse_schedule(
        "ID SFX | ÂM LƯỢNG | VỊ TRÍ\n"
        "SFX-00010 | -17.9 dB | 00:00:12.460\n"
        "SFX-01856 | -23.2 dB | 00:00:20.200",
        "sfx",
    )

    assert [(cue.asset_id, cue.start_ms, cue.end_ms) for cue in music] == [
        ("FPD-0235", 0, 12_680),
        ("FPD-0235", 12_680, 20_520),
    ]
    assert music[0].volume == pytest.approx(10 ** (-11.9 / 20))
    assert [(cue.asset_id, cue.start_ms, cue.end_ms) for cue in sfx] == [
        ("SFX-00010", 12_460, None),
        ("SFX-01856", 20_200, None),
    ]
    assert sfx[0].volume == pytest.approx(10 ** (-17.9 / 20))
    assert sfx[1].volume == pytest.approx(10 ** (-23.2 / 20))


def test_resolve_library_by_stem_recursively(tmp_path: Path):
    nested = tmp_path / "cinematic"
    nested.mkdir()
    asset = nested / "MUSIC_001.mp3"
    asset.write_bytes(b"audio-placeholder")

    resolved = resolve_library([AudioCue("music_001", 0)], tmp_path, "music")

    assert resolved[0].path == asset.resolve()
    assert resolved[0].kind == "music"


def test_resolve_library_preserves_dots_in_extensionless_id(tmp_path: Path):
    asset = tmp_path / "ambient.v2.mp3"
    asset.write_bytes(b"audio-placeholder")

    resolved = resolve_library([AudioCue("ambient.v2", 0)], tmp_path, "music")

    assert resolved[0].path == asset.resolve()


def test_resolve_library_rejects_duplicate_id(tmp_path: Path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "hit.wav").write_bytes(b"a")
    (tmp_path / "b" / "hit.mp3").write_bytes(b"b")

    with pytest.raises(AudioMixError, match="bị trùng"):
        resolve_library([AudioCue("hit", 1_000)], tmp_path, "sfx")


def test_build_mix_graph_loops_music_and_delays_sfx(tmp_path: Path):
    music = [ResolvedAudioCue(
        "M1", tmp_path / "M1.mp3", 0, None, 1.0, 1, "music")]
    sfx = [ResolvedAudioCue(
        "S1", tmp_path / "S1.wav", 2_500, None, 0.8, 1, "sfx")]

    command, graph, effective = build_mix_command(
        "ffmpeg", tmp_path / "base.mp4", tmp_path / "out.mp4",
        tmp_path / "graph.txt", music, sfx, 10_000, 0.2, 1.0,
    )

    assert command.count("-stream_loop") == 1
    assert "adelay=2400:all=1" in graph
    assert "volume=0.200000" in graph
    assert "volume=0.800000" in graph
    assert "amix=inputs=3" in graph
    assert effective[0].end_ms == 10_000


def test_sfx_is_prerolled_capped_and_fades_out(tmp_path: Path):
    sfx = [ResolvedAudioCue(
        "LONG", tmp_path / "LONG.wav", 2_500, None, 1.0, 1, "sfx")]

    _, graph, effective = build_mix_command(
        "ffmpeg", tmp_path / "base.mp4", tmp_path / "out.mp4",
        tmp_path / "graph.txt", [], sfx, 10_000, 1.0, 1.0,
    )

    cue = effective[0]
    assert cue.start_ms == 2_400
    assert cue.end_ms == 4_400
    assert "atrim=duration=2" in graph
    assert "afade=t=out:st=1.5:d=0.5" in graph
    assert "adelay=2400:all=1" in graph


def test_sfx_explicit_duration_is_shifted_not_extended(tmp_path: Path):
    sfx = [ResolvedAudioCue(
        "SHORT", tmp_path / "SHORT.wav", 1_000, 1_800, 1.0, 1, "sfx")]

    _, graph, effective = build_mix_command(
        "ffmpeg", tmp_path / "base.mp4", tmp_path / "out.mp4",
        tmp_path / "graph.txt", [], sfx, 5_000, 1.0, 1.0,
    )

    cue = effective[0]
    assert cue.start_ms == 900
    assert cue.end_ms == 1_700
    assert "atrim=duration=0.8" in graph
    assert "afade=t=out" not in graph


def test_sfx_explicit_duration_is_capped_to_two_seconds(tmp_path: Path):
    sfx = [ResolvedAudioCue(
        "TOO_LONG", tmp_path / "TOO_LONG.wav", 3_000, 9_000, 1.0, 1, "sfx")]

    _, graph, effective = build_mix_command(
        "ffmpeg", tmp_path / "base.mp4", tmp_path / "out.mp4",
        tmp_path / "graph.txt", [], sfx, 10_000, 1.0, 1.0,
    )

    cue = effective[0]
    assert cue.start_ms == 2_900
    assert cue.end_ms == 4_900
    assert "atrim=duration=2" in graph


def test_music_fades_in_and_out_for_each_cue(tmp_path: Path):
    music = [ResolvedAudioCue(
        "M1", tmp_path / "M1.mp3", 0, 5_000, 1.0, 1, "music")]

    _, graph, effective = build_mix_command(
        "ffmpeg", tmp_path / "base.mp4", tmp_path / "out.mp4",
        tmp_path / "graph.txt", music, [], 10_000, 1.0, 1.0,
    )

    assert effective[0].end_ms == 5_000
    assert "afade=t=in:st=0:d=0.5" in graph
    assert "afade=t=out:st=4.5:d=0.5" in graph


def test_sfx_a_few_ms_past_the_end_still_plays_after_preroll(tmp_path: Path):
    """The exact 2026-08-11 failure: an SFX 11 ms past the end killed a finished
    25-minute render. The 100 ms preroll pulls it back inside the video."""
    sfx = [ResolvedAudioCue(
        "SFX-00612", tmp_path / "SFX-00612.wav", 662_636, None, 1.0, 1, "sfx")]

    _, graph, effective = build_mix_command(
        "ffmpeg", tmp_path / "base.mp4", tmp_path / "out.mp4",
        tmp_path / "graph.txt", [], sfx, 662_625, 1.0, 1.0,
    )

    assert [cue.asset_id for cue in effective] == ["SFX-00612"]
    assert effective[0].start_ms == 662_536
    assert effective[0].end_ms == 662_625     # clamped to the video end
    assert "adelay=662536:all=1" in graph


def test_cue_fully_outside_the_video_is_skipped_not_fatal(tmp_path: Path):
    music = [ResolvedAudioCue("M_OK", tmp_path / "M_OK.mp3", 0, None, 1.0, 1, "music"),
             ResolvedAudioCue("M_LATE", tmp_path / "M_LATE.mp3", 20_000, None, 1.0, 2, "music")]
    sfx = [ResolvedAudioCue("S_LATE", tmp_path / "S_LATE.wav", 30_000, None, 1.0, 1, "sfx")]
    skipped: list[str] = []

    _, graph, effective = build_mix_command(
        "ffmpeg", tmp_path / "base.mp4", tmp_path / "out.mp4",
        tmp_path / "graph.txt", music, sfx, 10_000, 1.0, 1.0,
        on_skip=skipped.append,
    )

    assert [cue.asset_id for cue in effective] == ["M_OK"]
    assert len(skipped) == 2
    assert any("M_LATE" in message for message in skipped)
    assert any("S_LATE" in message for message in skipped)
    assert "amix=inputs=2" in graph


def test_everything_outside_the_video_returns_no_cues(tmp_path: Path):
    sfx = [ResolvedAudioCue("S_LATE", tmp_path / "S_LATE.wav", 30_000, None, 1.0, 1, "sfx")]

    _, _graph, effective = build_mix_command(
        "ffmpeg", tmp_path / "base.mp4", tmp_path / "out.mp4",
        tmp_path / "graph.txt", [], sfx, 10_000, 1.0, 1.0,
    )

    assert effective == []
