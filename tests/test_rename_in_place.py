from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.engine.executor import StageOutput, WorkflowExecutor
from app.engine.resume import RENAME_ALIASES_NAME, resolve_renamed_path


def _executor():
    return WorkflowExecutor(None, None, None, None, None, hub=object())


def _run(tmp_path, name: str, *paths):
    ex = _executor()
    item = SimpleNamespace(id="item_test")
    block = SimpleNamespace(id="blk_rename")
    name_pkts = [StageOutput(name)]
    media_pkts = [StageOutput(str(p), str(p)) for p in paths]
    return asyncio.run(ex._run_rename_stage_packets(item, block, name_pkts, media_pkts))


def test_rename_changes_original_files_in_place_without_copy_folder(tmp_path):
    video = tmp_path / "old-video.mp4"
    image = tmp_path / "old-image.jpg"
    video.write_bytes(b"video")
    image.write_bytes(b"image")

    images, videos = _run(tmp_path, "Ten moi", video, image)

    new_video = tmp_path / "Ten moi.mp4"
    new_image = tmp_path / "Ten moi.jpg"
    assert not video.exists()
    assert not image.exists()
    assert new_video.read_bytes() == b"video"
    assert new_image.read_bytes() == b"image"
    assert videos[0].file == str(new_video)
    assert images[0].file == str(new_image)
    assert not (tmp_path / "rename_branches").exists()
    assert (tmp_path / RENAME_ALIASES_NAME).is_file()
    assert resolve_renamed_path(video) == new_video
    assert resolve_renamed_path(image) == new_image


def test_same_extension_in_same_folder_gets_collision_suffix_without_overwrite(tmp_path):
    first = tmp_path / "a.mp4"
    second = tmp_path / "b.mp4"
    first.write_bytes(b"first")
    second.write_bytes(b"second")

    _images, videos = _run(tmp_path, "clip", first, second)

    assert (tmp_path / "clip.mp4").read_bytes() == b"first"
    assert (tmp_path / "clip_2.mp4").read_bytes() == b"second"
    assert [p.file for p in videos] == [
        str(tmp_path / "clip.mp4"),
        str(tmp_path / "clip_2.mp4"),
    ]


def test_existing_unselected_target_is_never_overwritten(tmp_path):
    existing = tmp_path / "clip.mp4"
    source = tmp_path / "source.mp4"
    existing.write_bytes(b"keep-me")
    source.write_bytes(b"rename-me")

    _images, videos = _run(tmp_path, "clip", source)

    assert existing.read_bytes() == b"keep-me"
    assert (tmp_path / "clip_2.mp4").read_bytes() == b"rename-me"
    assert not source.exists()
    assert videos[0].file == str(tmp_path / "clip_2.mp4")


def test_same_name_is_allowed_in_different_source_folders(tmp_path):
    d1 = tmp_path / "one"
    d2 = tmp_path / "two"
    d1.mkdir()
    d2.mkdir()
    a = d1 / "a.mp4"
    b = d2 / "b.mp4"
    a.write_bytes(b"a")
    b.write_bytes(b"b")

    _images, videos = _run(tmp_path, "same", a, b)

    assert (d1 / "same.mp4").read_bytes() == b"a"
    assert (d2 / "same.mp4").read_bytes() == b"b"
    assert [p.file for p in videos] == [str(d1 / "same.mp4"), str(d2 / "same.mp4")]
