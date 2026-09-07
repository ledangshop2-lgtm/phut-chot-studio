"""Ảnh tĩnh trong node Ghép video phải TỰ ĐỘNG, không đứng chết một chỗ.

Một tấm ảnh bất động 8 giây nằm giữa các clip Veo đọc ra ngay là "chỗ này hết
video rồi". Nên mỗi cảnh ảnh được bốc một kiểu: zoom vào, zoom ra, trôi trái,
trôi phải, hoặc đứng im — và kiểu đó phải LẶP LẠI ĐƯỢC, vì render theo
checkpoint dựng lại kế hoạch cho từng khúc và một lượt render lại phải ra đúng
video cũ.

Phần dựng thật nằm ở dự án EDIT (``cfg.edit.project_dir``). Máy nào không có nó
thì nhóm test EDIT tự bỏ qua; phần nối tham số phía PHUT CHOT vẫn được kiểm.
"""
import importlib.util
import pathlib
import sys
import unittest
from fractions import Fraction
from types import SimpleNamespace

from app.core.config import AppConfig
from app.engine.executor import WorkflowExecutor


def _load_edit_module():
    """Nạp EDIT.py từ dự án ngoài, hoặc None nếu máy này không có nó."""
    cfg = AppConfig()
    path = pathlib.Path(cfg.edit.project_dir) / "EDIT.py"
    if not path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("edit_render_module", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules.setdefault("edit_render_module", module)
        spec.loader.exec_module(module)
    except Exception:  # noqa: BLE001 — thiếu PyQt6/ffmpeg thì bỏ qua nhóm này
        return None
    return module


EDIT = _load_edit_module()


class EditSpecTests(unittest.TestCase):
    """Tham số phải đi được từ node -> spec JSON -> edit_cli."""

    def test_defaults_turn_image_motion_on(self):
        cfg = AppConfig()
        settings = WorkflowExecutor._edit_render_settings({}, cfg.edit)

        self.assertTrue(settings["image_motion"])
        self.assertAlmostEqual(settings["image_motion_amount"], 0.12)

    def test_the_node_overrides_the_global_setting(self):
        cfg = AppConfig()
        settings = WorkflowExecutor._edit_render_settings(
            {"image_motion": False, "image_motion_amount": 0.3}, cfg.edit)

        self.assertFalse(settings["image_motion"])
        self.assertAlmostEqual(settings["image_motion_amount"], 0.3)

    def test_turning_it_off_changes_the_render_signature(self):
        """Đổi tham số mà chữ ký không đổi thì lượt sau dùng lại video cũ."""
        cfg = AppConfig()
        on = WorkflowExecutor._edit_render_settings({}, cfg.edit)
        off = WorkflowExecutor._edit_render_settings({"image_motion": False},
                                                     cfg.edit)

        self.assertNotEqual(on, off)


@unittest.skipUnless(EDIT is not None, "không tìm thấy dự án EDIT trên máy này")
class ImageMotionPickTests(unittest.TestCase):
    def test_the_same_scene_always_gets_the_same_style(self):
        path = pathlib.Path("cảnh.png")
        first = EDIT.pick_image_motion(path, 7)
        second = EDIT.pick_image_motion(path, 7)

        self.assertEqual(first, second)
        self.assertIn(first, EDIT.IMAGE_MOTION_STYLES)

    def test_two_scenes_in_a_row_never_repeat_the_style(self):
        previous = ""
        for index in range(1, 40):
            style = EDIT.pick_image_motion(
                pathlib.Path(f"{index}.png"), index, previous)
            self.assertNotEqual(style, previous)
            previous = style

    def test_still_is_one_of_the_choices(self):
        seen = {EDIT.pick_image_motion(pathlib.Path(f"{i}.png"), i)
                for i in range(1, 60)}
        self.assertIn("still", seen)
        self.assertTrue({"zoom_in", "zoom_out"} & seen)
        self.assertTrue({"pan_left", "pan_right"} & seen)


@unittest.skipUnless(EDIT is not None, "không tìm thấy dự án EDIT trên máy này")
class ImageMotionFilterTests(unittest.TestCase):
    def test_still_produces_no_filter_at_all(self):
        self.assertEqual(
            EDIT.image_motion_filter(
                "still", width=1920, height=1080, fps_string="30",
                amount=0.12, offset_frames=0, total_frames=90),
            "")

    def test_zoom_in_grows_and_zoom_out_shrinks(self):
        common = dict(width=1920, height=1080, fps_string="30", amount=0.12,
                      offset_frames=0, total_frames=90)
        grow = EDIT.image_motion_filter("zoom_in", **common)
        shrink = EDIT.image_motion_filter("zoom_out", **common)

        self.assertIn("zoompan=", grow)
        self.assertIn("s=1920x1080", grow)
        self.assertIn("1+0.1200*(min(1,(on+0)/89))", grow)
        self.assertIn("1+0.1200*(1-(min(1,(on+0)/89)))", shrink)

    def test_pan_keeps_the_zoom_fixed_and_moves_the_window(self):
        common = dict(width=1920, height=1080, fps_string="30", amount=0.12,
                      offset_frames=0, total_frames=90)
        left = EDIT.image_motion_filter("pan_left", **common)
        right = EDIT.image_motion_filter("pan_right", **common)

        self.assertIn("z='1.1200'", left)
        self.assertIn("z='1.1200'", right)
        self.assertIn("(iw-iw/zoom)*(1-(min(1,(on+0)/89)))", left)
        self.assertIn("(iw-iw/zoom)*(min(1,(on+0)/89))", right)

    def test_a_scene_resumed_mid_way_continues_where_it_stopped(self):
        """Chunk sau phải chạy tiếp, không được bắt đầu lại từ đầu."""
        chain = EDIT.image_motion_filter(
            "zoom_in", width=1920, height=1080, fps_string="30",
            amount=0.12, offset_frames=45, total_frames=90)

        self.assertIn("(on+45)/89", chain)


@unittest.skipUnless(EDIT is not None, "không tìm thấy dự án EDIT trên máy này")
class RenderPlanImageTests(unittest.TestCase):
    def _result(self, name: str):
        path = pathlib.Path(name)
        info = EDIT.MediaInfo(
            path=path, duration_ms=4000, has_video=True, has_audio=False,
            width=1920, height=1080, fps=Fraction(30, 1),
            video_duration_ms=4000)
        audio = EDIT.MediaInfo(
            path=pathlib.Path("voice.mp3"), duration_ms=4000,
            has_video=False, has_audio=True, audio_duration_ms=4000)
        return EDIT.AnalysisResult(
            cues=[EDIT.Cue(index=1, start_ms=0, end_ms=4000)],
            video_paths={1: path}, video_info={1: info}, audio_info=audio,
            ffmpeg_path="ffmpeg", ffprobe_path="ffprobe", nvenc_available=False)

    def _settings(self, **kw):
        base = dict(
            output_path=pathlib.Path("out.mp4"), width=1920, height=1080,
            fps=Fraction(30, 1), zoom_percent=EDIT.Decimal("100"), fade_ms=0,
            encoder_mode="x264", quality=20, lossless_video=False,
            audio_mode="auto")
        base.update(kw)
        return EDIT.RenderSettings(**base)

    def test_a_still_image_scene_gets_a_zoompan(self):
        # "canh2.png" bốc trúng zoom_in; "canh1.png" bốc trúng still, và cảnh
        # đứng im thì đúng là không có zoompan (xem test dưới).
        plan = EDIT.build_render_plan(self._result("canh2.png"), self._settings())

        self.assertIn("zoompan=", plan.graph)
        # Ảnh phải được phóng lên TRƯỚC khi cắt cửa sổ, nếu không "zoom vào" chỉ
        # là kéo dãn bản đã vừa khít khung hình.
        self.assertNotIn("scale=w=1920:h=1080:", plan.graph)

    def test_a_video_scene_is_left_exactly_as_before(self):
        plan = EDIT.build_render_plan(self._result("canh1.mp4"), self._settings())

        self.assertNotIn("zoompan", plan.graph)
        self.assertIn("scale=w=1920:h=1080:", plan.graph)
        self.assertIn("crop=w=1920:h=1080:", plan.graph)

    def test_the_switch_turns_the_motion_off(self):
        plan = EDIT.build_render_plan(
            self._result("canh2.png"), self._settings(image_motion=False))

        self.assertNotIn("zoompan", plan.graph)
        self.assertIn("scale=w=1920:h=1080:", plan.graph)

    def test_a_scene_that_drew_still_keeps_the_plain_chain(self):
        plan = EDIT.build_render_plan(self._result("canh1.png"), self._settings())

        self.assertEqual(EDIT.pick_image_motion(pathlib.Path("canh1.png"), 1),
                         "still")
        self.assertNotIn("zoompan", plan.graph)
        self.assertIn("scale=w=1920:h=1080:", plan.graph)

    def test_an_image_split_by_a_checkpoint_still_has_frames(self):
        """Ảnh chỉ có MỘT frame nguồn: bỏ N frame đầu là cắt sạch cả cảnh.

        Khúc thứ hai của một ảnh bị chia đôi ở ranh giới checkpoint từng ra 0
        frame vì chuỗi filter dùng ``trim=start_frame=N`` như với video.
        """
        plan = EDIT.build_render_plan(
            self._result("canh2.png"), self._settings(),
            video_only=True, source_start_frames=(60,), motion_frames=(120,))

        self.assertNotIn("trim=start_frame=", plan.graph)
        # Chuyển động vẫn phải chạy TIẾP từ chỗ khúc trước dừng lại.
        self.assertIn("(on+60)/119", plan.graph)

    def test_a_video_split_by_a_checkpoint_keeps_its_source_offset(self):
        plan = EDIT.build_render_plan(
            self._result("canh1.mp4"), self._settings(),
            video_only=True, source_start_frames=(60,))

        self.assertIn("trim=start_frame=60:", plan.graph)

    def test_zero_amount_is_treated_as_off(self):
        plan = EDIT.build_render_plan(
            self._result("canh2.png"),
            self._settings(image_motion=True, image_motion_amount=0.0))

        self.assertNotIn("zoompan", plan.graph)


if __name__ == "__main__":
    unittest.main()
