"""Chèn logo/video lên bản render: vị trí, kích thước, xoá phông xanh.

Lớp đè cháy vào hình nên luồng video buộc phải mã hoá lại — đó là chỗ tốn thời
gian duy nhất và không né được. Mọi thứ còn lại thì né được, và các test dưới
đây giữ đúng những chỗ đó:

* không cấu hình logo -> không có lệnh nào chạy, không có khoá nào thêm vào
  chữ ký, checkpoint cũ vẫn nguyên giá trị;
* luồng tiếng luôn được copy, không bao giờ mã hoá lại;
* logo ảnh được nướng sẵn nên lượt chính không còn scale/khoá màu từng khung;
* cấu hình sai thì hỏng NGAY, chứ không phải sau hai mươi phút render.

Nhóm cuối chạy FFmpeg thật rồi soi từng điểm ảnh: nó là thứ duy nhất chứng minh
được phông xanh đã biến mất thật.
"""
from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

from app.media import overlay as ov


@pytest.fixture()
def logo(tmp_path) -> pathlib.Path:
    path = tmp_path / "logo.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    return path


def _spec(logo, **kwargs) -> ov.OverlaySpec:
    return ov.OverlaySpec(path=logo, **kwargs).validated()


class TestDocParams:
    """Đọc tham số node."""

    def test_no_path_means_no_overlay_at_all(self):
        assert ov.OverlaySpec.from_params({}) is None
        assert ov.OverlaySpec.from_params({"overlay_path": "   "}) is None

    def test_params_are_read_into_the_spec(self, logo):
        spec = ov.OverlaySpec.from_params({
            "overlay_path": str(logo),
            "overlay_position": "Trên trái",
            "overlay_width_percent": 25,
            "overlay_chroma": True,
            "overlay_chroma_color": "#00FF00",
        })
        assert spec.position == "Trên trái"
        assert spec.width_percent == 25
        assert spec.chroma is True

    def test_blank_and_broken_numbers_fall_back_to_the_default(self, logo):
        spec = ov.OverlaySpec.from_params({
            "overlay_path": str(logo),
            "overlay_width_percent": "",
            "overlay_opacity": "một nửa",
        })
        assert spec.width_percent == 12.0
        assert spec.opacity == 1.0


class TestDoiHongSom:
    """Cấu hình sai phải chết trước khi tốn một giây mã hoá."""

    def test_a_missing_logo_file_is_caught(self, tmp_path):
        with pytest.raises(ov.OverlayError, match="Không thấy tệp"):
            ov.OverlaySpec(path=tmp_path / "khong_co.png").validated()

    def test_an_unknown_position_is_caught(self, logo):
        with pytest.raises(ov.OverlayError, match="Vị trí chèn"):
            _spec(logo, position="Đằng sau")

    @pytest.mark.parametrize("width", [0, -5, 101])
    def test_an_impossible_width_is_caught(self, logo, width):
        with pytest.raises(ov.OverlayError, match="Bề rộng"):
            _spec(logo, width_percent=width)

    def test_opacity_outside_zero_to_one_is_caught(self, logo):
        with pytest.raises(ov.OverlayError, match="Độ mờ"):
            _spec(logo, opacity=2.0)

    def test_a_colour_ffmpeg_cannot_read_is_caught(self, logo):
        with pytest.raises(ov.OverlayError, match="Màu phông"):
            _spec(logo, chroma=True, chroma_color="xanh lá cây")

    def test_an_end_before_the_start_is_caught(self, logo):
        with pytest.raises(ov.OverlayError, match="Giây kết thúc"):
            _spec(logo, start_seconds=10, end_seconds=4)

    def test_hex_and_named_colours_both_work(self, logo):
        assert ov._ffmpeg_color("#00ff00") == "0x00FF00"
        assert ov._ffmpeg_color("00ff00") == "0x00FF00"
        assert ov._ffmpeg_color("Green") == "green"


class TestViTri:
    """Vị trí tính theo khổ THẬT của bản render, không phải theo khổ giả định."""

    def test_each_corner_hugs_its_own_corner(self, logo):
        width, height = 1920, 1080
        margin = round(width * 0.03)        # 58 px

        assert ov.position_expressions(
            _spec(logo, position="Trên trái"), width, height) == (f"{margin}", f"{margin}")
        assert ov.position_expressions(
            _spec(logo, position="Dưới phải"), width, height) == (
                f"W-w-{margin}", f"H-h-{margin}")
        assert ov.position_expressions(
            _spec(logo, position="Giữa"), width, height) == ("(W-w)/2", "(H-h)/2")

    def test_a_bigger_margin_pushes_the_logo_inwards(self, logo):
        near, _ = ov.position_expressions(
            _spec(logo, position="Trên trái", margin_percent=1), 1000, 1000)
        far, _ = ov.position_expressions(
            _spec(logo, position="Trên trái", margin_percent=10), 1000, 1000)
        assert int(near) == 10 and int(far) == 100

    def test_custom_percent_becomes_pixels(self, logo):
        x, y = ov.position_expressions(
            _spec(logo, position="Tuỳ chỉnh (%)", x_percent=25, y_percent=50),
            1920, 1080)
        assert x.startswith("min(480,") and y.startswith("min(540,")

    def test_a_custom_position_can_never_push_the_logo_off_screen(self, logo):
        """Gõ 98% thì logo dán sát mép chứ không biến mất không lời giải thích."""
        x, y = ov.position_expressions(
            _spec(logo, position="Tuỳ chỉnh (%)", x_percent=98, y_percent=99),
            1920, 1080)
        assert x == "min(1882,W-w)"
        assert y == "min(1069,H-h)"


class TestChuoiBoLoc:
    """Bộ lọc chỉ chạy trên lớp đè — khung nền 4K bên dưới không bị đụng tới."""

    def test_a_baked_logo_needs_no_per_frame_work(self, logo):
        chain = ov.overlay_filters(
            _spec(logo, chroma=True), target_width=200, scale_here=False)
        assert not any(part.startswith("scale=") for part in chain)

    def test_a_video_overlay_is_scaled_in_the_graph(self, logo):
        chain = ov.overlay_filters(_spec(logo), target_width=200, scale_here=True)
        assert "scale=200:-2:flags=bicubic" in chain

    def test_chroma_key_lands_on_the_overlay_only(self, logo):
        graph = ov.build_overlay_graph(
            _spec(logo, chroma=True, chroma_color="green", similarity=0.4, blend=0.2),
            width=1920, height=1080, target_width=200, baked=True)
        head, tail = graph.split(";")
        assert "chromakey=color=green:similarity=0.4000:blend=0.2000" in head
        assert head.startswith("[1:v]")          # 1 = lớp đè
        assert "chromakey" not in tail           # 0 = khung nền, không đụng vào
        assert tail.strip().startswith("[0:v][ov]overlay=")

    def test_no_chroma_no_opacity_still_produces_a_valid_chain(self, logo):
        chain = ov.overlay_filters(_spec(logo), target_width=100, scale_here=False)
        assert chain == ["null"]

    def test_a_time_window_becomes_an_enable_expression(self, logo):
        graph = ov.build_overlay_graph(
            _spec(logo, start_seconds=2, end_seconds=8),
            width=1280, height=720, target_width=100, baked=True)
        assert "enable='between(t,2.000,8.000)'" in graph

    def test_no_time_window_means_no_enable_at_all(self, logo):
        graph = ov.build_overlay_graph(
            _spec(logo), width=1280, height=720, target_width=100, baked=True)
        assert "enable=" not in graph


class TestLenh:
    """Hình dạng lệnh FFmpeg — nơi mọi quyết định về tốc độ nằm lại."""

    def _command(self, logo, tmp_path, **kwargs):
        spec = _spec(logo, **kwargs)
        return ov.build_overlay_command(
            "ffmpeg", tmp_path / "base.mp4", spec.path, tmp_path / "out.mp4",
            graph_path=tmp_path / "g.txt", spec=spec, duration_ms=60_000,
            encoder="h264_nvenc", quality=20)

    def test_the_audio_stream_is_copied_never_re_encoded(self, logo, tmp_path):
        command = self._command(logo, tmp_path)
        assert command[command.index("-c:a") + 1] == "copy"
        assert "aac" not in command

    def test_a_video_without_audio_still_renders(self, logo, tmp_path):
        # '?' = có tiếng thì lấy, không có thì thôi; thiếu nó là FFmpeg bỏ cuộc.
        assert "0:a?" in self._command(logo, tmp_path)

    def test_a_still_image_is_not_looped(self, logo, tmp_path):
        assert "-stream_loop" not in self._command(logo, tmp_path)

    def test_a_video_overlay_loops_until_the_film_ends(self, tmp_path):
        clip = tmp_path / "logo.mp4"
        clip.write_bytes(b"0" * 32)
        command = self._command(clip, tmp_path, loop=True)
        assert command[command.index("-stream_loop") + 1] == "-1"
        # Lặp phải nằm TRƯỚC input của lớp đè mới có tác dụng.
        assert command.index("-stream_loop") < command.index(str(clip))

    def test_loop_off_leaves_the_overlay_playing_once(self, tmp_path):
        clip = tmp_path / "logo.mp4"
        clip.write_bytes(b"0" * 32)
        assert "-stream_loop" not in self._command(clip, tmp_path, loop=False)

    def test_the_baked_logo_is_the_second_input(self, logo, tmp_path):
        command = self._command(logo, tmp_path)
        inputs = [command[i + 1] for i, part in enumerate(command) if part == "-i"]
        assert inputs == [str(tmp_path / "base.mp4"), str(logo)]


class TestEncoder:
    def test_auto_prefers_the_graphics_card(self, monkeypatch):
        monkeypatch.setattr(ov, "available_encoders",
                            lambda _f: frozenset({"libx264", "h264_nvenc"}))
        assert ov.pick_encoder("ffmpeg", "auto") == "h264_nvenc"

    def test_auto_falls_back_to_the_cpu_when_there_is_no_card(self, monkeypatch):
        monkeypatch.setattr(ov, "available_encoders",
                            lambda _f: frozenset({"libx264"}))
        assert ov.pick_encoder("ffmpeg", "auto") == "libx264"

    def test_forcing_nvenc_without_nvenc_says_so_instead_of_failing_in_ffmpeg(
            self, monkeypatch):
        monkeypatch.setattr(ov, "available_encoders",
                            lambda _f: frozenset({"libx264"}))
        with pytest.raises(ov.OverlayError, match="NVENC"):
            ov.pick_encoder("ffmpeg", "nvenc")

    def test_x264_is_honoured_without_asking_ffmpeg_anything(self, monkeypatch):
        def _boom(_f):
            raise AssertionError("không được hỏi FFmpeg khi đã chọn tay")
        monkeypatch.setattr(ov, "available_encoders", _boom)
        assert ov.pick_encoder("ffmpeg", "x264") == "libx264"

    def test_quality_is_clamped_into_a_range_ffmpeg_accepts(self):
        assert "-cq" in ov.encoder_args("h264_nvenc", 20)
        assert ov.encoder_args("libx264", 999)[-3] == "51"
        assert ov.encoder_args("libx264", -5)[-3] == "1"


# ── chạy FFmpeg thật ────────────────────────────────────────────────────
FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="Máy này chưa có FFmpeg")


def _run(command):
    done = subprocess.run(command, capture_output=True, text=True, timeout=300)
    assert not done.returncode, (done.stderr or "")[-1200:]


def _frame_rgb(video, at: str):
    done = subprocess.run(
        [FFMPEG, "-v", "error", "-ss", at, "-i", str(video), "-frames:v", "1",
         "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, timeout=120)
    assert done.stdout, (done.stderr or b"").decode()[-800:]
    return done.stdout


def _pixel(raw: bytes, width: int, x: int, y: int):
    start = (y * width + x) * 3
    return tuple(raw[start:start + 3])


def _near(got, want, tolerance=45) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(got, want))


@needs_ffmpeg
class TestChayThat:
    """Dựng phim xanh dương + logo đỏ trên phông xanh lá, rồi soi điểm ảnh."""

    W, H = 640, 360

    @pytest.fixture()
    def stage(self, tmp_path):
        base = tmp_path / "base.mp4"
        _run([FFMPEG, "-hide_banner", "-y", "-loglevel", "error",
              "-f", "lavfi", "-i", f"color=c=blue:s={self.W}x{self.H}:d=3:r=24",
              "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
              "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "96k", str(base)])
        logo = tmp_path / "logo.png"
        _run([FFMPEG, "-hide_banner", "-y", "-loglevel", "error",
              "-f", "lavfi", "-i", "color=c=0x00FF00:s=400x200:d=1",
              "-vf", "drawbox=x=100:y=50:w=200:h=100:color=red@1.0:t=fill",
              "-frames:v", "1", str(logo)])
        return base, logo

    def _render(self, tmp_path, base, spec, **graph_kwargs):
        target_width = max(2, round(self.W * spec.width_percent / 100.0))
        baked = tmp_path / "baked.png"
        _run(ov.bake_image_command(FFMPEG, spec, target_width=target_width,
                                   baked_path=baked))
        graph = tmp_path / "graph.txt"
        graph.write_text(
            ov.build_overlay_graph(spec, width=self.W, height=self.H,
                                   target_width=target_width, baked=True,
                                   **graph_kwargs),
            encoding="utf-8", newline="\n")
        out = tmp_path / "out.mp4"
        _run(ov.build_overlay_command(
            FFMPEG, base, baked, out, graph_path=graph, spec=spec,
            duration_ms=3000, encoder=ov.pick_encoder(FFMPEG, "auto"), quality=22))
        return out, ov.probe_video_size(ov.ffprobe_beside(FFMPEG), baked)

    def test_the_green_screen_really_disappears(self, tmp_path, stage):
        base, logo = stage
        spec = _spec(logo, width_percent=20, position="Dưới phải",
                     margin_percent=5, chroma=True, chroma_color="#00FF00")

        out, (logo_w, logo_h) = self._render(tmp_path, base, spec)

        margin = round(self.W * 0.05)
        x0, y0 = self.W - logo_w - margin, self.H - logo_h - margin
        raw = _frame_rgb(out, "1")
        middle = _pixel(raw, self.W, x0 + logo_w // 2, y0 + logo_h // 2)
        corner = _pixel(raw, self.W, x0 + 2, y0 + 2)
        far = _pixel(raw, self.W, 40, 40)

        assert _near(middle, (255, 0, 0)), f"giữa logo phải đỏ, đang là {middle}"
        assert _near(corner, (0, 0, 255)), f"phông xanh còn sót: {corner}"
        assert _near(far, (0, 0, 255)), f"nền bị đổi màu: {far}"

    def test_the_logo_lands_where_it_was_asked_to(self, tmp_path, stage):
        """Đặt trên trái thì góc trên trái có logo, góc dưới phải thì không."""
        base, logo = stage
        spec = _spec(logo, width_percent=20, position="Trên trái",
                     margin_percent=5, chroma=True, chroma_color="#00FF00")

        out, (logo_w, logo_h) = self._render(tmp_path, base, spec)

        margin = round(self.W * 0.05)
        raw = _frame_rgb(out, "1")
        here = _pixel(raw, self.W, margin + logo_w // 2, margin + logo_h // 2)
        there = _pixel(raw, self.W, self.W - margin - logo_w // 2,
                       self.H - margin - logo_h // 2)
        assert _near(here, (255, 0, 0)), f"góc trên trái phải có logo: {here}"
        assert _near(there, (0, 0, 255)), f"góc dưới phải phải trống: {there}"

    def test_a_wider_percentage_really_makes_a_wider_logo(self, tmp_path, stage):
        base, logo = stage
        sizes = {}
        for percent, name in ((10, "nho"), (40, "to")):
            work = tmp_path / name
            work.mkdir()
            _out, (logo_w, _logo_h) = self._render(
                work, base, _spec(logo, width_percent=percent))
            sizes[percent] = logo_w

        # Bề rộng tính theo % bề rộng VIDEO, nên đổi khổ xuất là logo tự co giãn
        # theo — không phải cỡ điểm ảnh cứng nhắc.
        assert sizes[10] == round(self.W * 0.10)
        assert sizes[40] == round(self.W * 0.40)

    def test_the_time_window_hides_the_logo_outside_it(self, tmp_path, stage):
        base, logo = stage
        spec = _spec(logo, width_percent=20, position="Trên trái",
                     margin_percent=5, chroma=True, chroma_color="#00FF00",
                     start_seconds=1.5)

        out, (logo_w, logo_h) = self._render(tmp_path, base, spec)

        margin = round(self.W * 0.05)
        x, y = margin + logo_w // 2, margin + logo_h // 2
        before = _pixel(_frame_rgb(out, "0.5"), self.W, x, y)
        after = _pixel(_frame_rgb(out, "2.2"), self.W, x, y)
        assert _near(before, (0, 0, 255)), f"trước mốc phải chưa có logo: {before}"
        assert _near(after, (255, 0, 0)), f"sau mốc phải có logo: {after}"

    def test_the_audio_track_survives_untouched(self, tmp_path, stage):
        base, logo = stage
        spec = _spec(logo, width_percent=20, chroma=True, chroma_color="#00FF00")

        out, _size = self._render(tmp_path, base, spec)

        probe = subprocess.run(
            [ov.ffprobe_beside(FFMPEG), "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(out)],
            capture_output=True, text=True, timeout=60)
        assert probe.stdout.strip() == "aac"


@needs_ffmpeg
class TestGhepNoiThat:
    """Chạy thẳng ``_apply_overlay`` của executor — mối nối cuối chưa ai soi."""

    def test_the_node_glue_really_produces_an_overlaid_file(self, tmp_path):
        import asyncio
        from types import SimpleNamespace

        from app.core.config import AppConfig
        from app.engine.executor import WorkflowExecutor

        width, height = 480, 270
        base = tmp_path / "render_base.mp4"
        _run([FFMPEG, "-hide_banner", "-y", "-loglevel", "error",
              "-f", "lavfi", "-i", f"color=c=blue:s={width}x{height}:d=2:r=24",
              "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
              "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "96k", str(base)])
        logo = tmp_path / "logo.png"
        _run([FFMPEG, "-hide_banner", "-y", "-loglevel", "error",
              "-f", "lavfi", "-i", "color=c=0x00FF00:s=200x100:d=1",
              "-vf", "drawbox=x=50:y=25:w=100:h=50:color=red@1.0:t=fill",
              "-frames:v", "1", str(logo)])

        executor = WorkflowExecutor(
            db=None, gpm=None, pm=None, cfg=AppConfig(), store=None, hub=object())
        spec = ov.OverlaySpec(path=logo, width_percent=30, position="Trên trái",
                              margin_percent=5, chroma=True,
                              chroma_color="#00FF00").validated()
        output = tmp_path / "output.mp4"

        result = asyncio.run(executor._apply_overlay(
            spec, base, output, tmp_path,
            ecfg=AppConfig().edit, settings={"encoder_mode": "auto", "quality": 22},
            duration_ms=2000, item=SimpleNamespace(id="item-1"), node_id="node-1"))

        assert result == output and output.stat().st_size > 0
        # Bản gốc KHÔNG được đụng tới: đó là cả điểm của việc giữ nó lại.
        assert base.stat().st_size > 0
        assert (tmp_path / "overlay_baked.png").is_file()

        logo_w, logo_h = ov.probe_video_size(ov.ffprobe_beside(FFMPEG),
                                             tmp_path / "overlay_baked.png")
        margin = round(width * 0.05)
        raw = _frame_rgb(output, "1")
        inside = _pixel(raw, width, margin + logo_w // 2, margin + logo_h // 2)
        outside = _pixel(raw, width, width - 20, height - 20)
        assert _near(inside, (255, 0, 0)), f"chưa thấy logo: {inside}"
        assert _near(outside, (0, 0, 255)), f"nền bị đổi: {outside}"
