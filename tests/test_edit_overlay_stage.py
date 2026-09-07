"""Node Ghép video với lớp đè: chạy cái gì, và quan trọng hơn — KHÔNG chạy cái gì.

Render một video mất hàng chục phút. Nếu mỗi lần nhích logo sang trái vài phần
trăm lại phải dựng lại cả phim thì tính năng này dùng không nổi. Nên node giữ
bản render CHƯA có nhạc/logo (``render_base.mp4``) và tách chữ ký làm hai:

* chữ ký gốc — đúng những gì edit_cli ăn vào (timeline, video, audio, khổ xuất);
* chữ ký đủ — thêm nhạc/SFX và lớp đè.

Đổi logo thì chỉ chữ ký đủ lệch, nên lượt dán chạy lại còn bản render giữ nguyên.

Một ràng buộc nữa cũng được kiểm ở đây: node KHÔNG chèn gì phải cho ra đúng chữ
ký như trước khi có tính năng này, nếu không mọi bản render đã xong của người
dùng đều bị coi là hết hạn ngay lần chạy kế tiếp.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
from types import SimpleNamespace

import pytest

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Item
from app.engine.executor import StageOutput, WorkflowExecutor

RENDER = b"video gia" * 4_000


class _Stage:
    """Dựng sẵn một node Ghép video chạy được mà không cần FFmpeg."""

    def __init__(self, tmp_path: pathlib.Path, **params) -> None:
        self.tmp = tmp_path
        cfg = AppConfig()
        cfg.folders.output_root = str(tmp_path / "outputs")
        cfg.edit.project_dir = str(tmp_path / "edit_project")
        pathlib.Path(cfg.edit.project_dir).mkdir(parents=True, exist_ok=True)
        (pathlib.Path(cfg.edit.project_dir) / "edit_cli.py").write_text(
            "# edit_cli giả", encoding="utf-8")
        self.cfg = cfg
        self.db = Database(tmp_path / "edit.sqlite3")
        self.executor = WorkflowExecutor(
            db=self.db, gpm=None, pm=None, cfg=cfg, store=None, hub=object())

        # Đầu vào chỉ dựng một lần: dựng lại ở lượt chạy thứ hai sẽ xoá mất
        # thay đổi mà chính test vừa cố ý tạo ra.
        self.timeline = tmp_path / "timeline.txt"
        if not self.timeline.exists():
            self.timeline.write_text("00:00 1\n00:05 2\n", encoding="utf-8")
        self.audio = tmp_path / "loi.mp3"
        if not self.audio.exists():
            self.audio.write_bytes(b"mp3" * 500)
        self.video = tmp_path / "1.mp4"
        if not self.video.exists():
            self.video.write_bytes(b"clip" * 500)

        self.item = Item(name="Muc 1", blocks=[])
        self.block = Block(type=BlockType.EDIT, params=dict(params))
        self.renders = 0
        self.overlays = 0

        async def fake_edit_cli(py, script, spec_path, cwd, item):
            self.renders += 1
            spec = json.loads(pathlib.Path(spec_path).read_text(encoding="utf-8"))
            out = pathlib.Path(spec["output_path"])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(RENDER)
            return {"ok": True, "output": str(out), "duration_ms": 12_000}

        async def fake_overlay(spec, source, output_path, node_dir, **kwargs):
            self.overlays += 1
            output_path.write_bytes(
                pathlib.Path(source).read_bytes() + b"+logo")
            return output_path

        self.executor._run_edit_cli = fake_edit_cli
        self.executor._apply_overlay = fake_overlay

    def run(self) -> list[StageOutput]:
        return asyncio.run(self.executor._run_edit_stage_packets(
            self.item, self.block,
            [StageOutput(str(self.timeline), str(self.timeline))],
            [StageOutput(str(self.video), str(self.video))],
            [StageOutput(str(self.audio), str(self.audio))],
            [], [], [], [],
        ))

    @property
    def node_dir(self) -> pathlib.Path:
        from app.blocks.base import item_output_dir
        return (item_output_dir(self.item, self.cfg, platform="graph")
                / "edit_branches" / f"edit_{self.block.id[-6:]}")

    def spec(self) -> dict:
        return json.loads(
            (self.node_dir / "edit_spec.json").read_text(encoding="utf-8"))

    def checkpoint(self) -> dict:
        return json.loads(
            (self.node_dir / ".checkpoint.json").read_text(encoding="utf-8"))


@pytest.fixture()
def logo(tmp_path) -> pathlib.Path:
    path = tmp_path / "logo.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"L" * 128)
    return path


class TestKhongChen:
    """Node không chèn gì phải giống hệt như trước khi có tính năng này."""

    def test_nothing_changes_for_a_node_without_a_logo(self, tmp_path):
        stage = _Stage(tmp_path)

        out = stage.run()

        assert stage.renders == 1
        assert stage.overlays == 0
        assert "overlay" not in stage.spec()
        assert pathlib.Path(out[0].file).read_bytes() == RENDER

    def test_no_second_copy_of_the_video_is_left_on_disk(self, tmp_path):
        """Không có hậu kỳ thì không giữ bản render gốc — khỏi tốn chỗ vô ích."""
        stage = _Stage(tmp_path)

        stage.run()

        assert not (stage.node_dir / "render_base.mp4").exists()

    def test_the_signature_does_not_gain_an_overlay_key(self, tmp_path):
        """Thêm khoá là mọi checkpoint cũ hết hạn -> ai cũng render lại một lần."""
        stage = _Stage(tmp_path)
        stage.run()
        first = stage.checkpoint()["signature"]

        again = _Stage(tmp_path)
        again.item, again.block = stage.item, stage.block
        again.run()

        assert again.checkpoint()["signature"] == first
        assert "base_signature" not in again.checkpoint()


class TestCoChen:
    def test_the_logo_pass_runs_and_the_base_render_is_kept(self, tmp_path, logo):
        stage = _Stage(tmp_path, overlay_path=str(logo), overlay_position="Giữa")

        out = stage.run()

        assert stage.renders == 1 and stage.overlays == 1
        assert (stage.node_dir / "render_base.mp4").read_bytes() == RENDER
        assert pathlib.Path(out[0].file).read_bytes().endswith(b"+logo")
        assert stage.spec()["overlay"]["position"] == "Giữa"

    def test_a_broken_logo_setting_fails_before_any_rendering(self, tmp_path):
        stage = _Stage(tmp_path, overlay_path=str(tmp_path / "khong_ton_tai.png"))

        with pytest.raises(RuntimeError, match="Không thấy tệp"):
            stage.run()

        assert stage.renders == 0        # chưa tốn một giây mã hoá nào

    def test_an_impossible_size_fails_before_any_rendering(self, tmp_path, logo):
        stage = _Stage(tmp_path, overlay_path=str(logo), overlay_width_percent=0)

        with pytest.raises(RuntimeError, match="Bề rộng"):
            stage.run()

        assert stage.renders == 0


class TestChinhLogoKhongRenderLai:
    """Trái tim của yêu cầu 'nhanh': nhích logo không được đụng tới bản render."""

    def _first_run(self, tmp_path, logo):
        stage = _Stage(tmp_path, overlay_path=str(logo),
                       overlay_position="Dưới phải", overlay_width_percent=12)
        stage.run()
        assert stage.renders == 1
        return stage

    def _rerun(self, stage, **changes):
        again = _Stage(stage.tmp)
        again.item, again.block = stage.item, stage.block
        again.block.params.update(changes)
        again.run()
        return again

    def test_moving_the_logo_reuses_the_existing_render(self, tmp_path, logo):
        stage = self._first_run(tmp_path, logo)

        again = self._rerun(stage, overlay_position="Trên trái")

        assert again.renders == 0, "đổi vị trí logo mà vẫn dựng lại cả video"
        assert again.overlays == 1, "phải dán lại logo ở vị trí mới"

    def test_resizing_the_logo_reuses_the_existing_render(self, tmp_path, logo):
        stage = self._first_run(tmp_path, logo)

        again = self._rerun(stage, overlay_width_percent=30)

        assert again.renders == 0
        assert again.overlays == 1

    def test_turning_the_green_screen_removal_on_reuses_the_render(self, tmp_path, logo):
        stage = self._first_run(tmp_path, logo)

        again = self._rerun(stage, overlay_chroma=True)

        assert again.renders == 0
        assert again.overlays == 1

    def test_running_again_with_nothing_changed_does_no_work_at_all(self, tmp_path, logo):
        stage = self._first_run(tmp_path, logo)

        again = self._rerun(stage)

        assert again.renders == 0
        assert again.overlays == 0, "không đổi gì thì không dán lại làm gì"

    def test_changing_the_timeline_does_rebuild_the_video(self, tmp_path, logo):
        """Ngược lại: đổi đầu vào THẬT thì phải dựng lại, không được dùng bản cũ."""
        stage = self._first_run(tmp_path, logo)
        # Đổi cả ĐỘ DÀI file: dấu vết đầu vào là tên + cỡ + giây sửa đổi, nên
        # sửa vài ký tự trong cùng một giây thì nó không nhận ra được.
        stage.timeline.write_text(
            "00:00 1\n00:09 2\n00:14 1\n00:21 2\n", encoding="utf-8")

        again = self._rerun(stage)

        assert again.renders == 1
        assert again.overlays == 1

    def test_swapping_the_logo_file_itself_reuses_the_render(self, tmp_path, logo):
        """Cùng đường dẫn nhưng nội dung ảnh đổi -> dán lại, vẫn không render lại."""
        stage = self._first_run(tmp_path, logo)
        logo.write_bytes(b"\x89PNG\r\n\x1a\n" + b"KHAC" * 64)

        again = self._rerun(stage)

        assert again.renders == 0
        assert again.overlays == 1

    def test_the_base_render_can_be_turned_off_to_save_disk(self, tmp_path, logo):
        stage = _Stage(tmp_path, overlay_path=str(logo))
        stage.cfg.edit.keep_render_base = False

        stage.run()

        assert not (stage.node_dir / "render_base.mp4").exists()
        assert "base_signature" not in stage.checkpoint()
