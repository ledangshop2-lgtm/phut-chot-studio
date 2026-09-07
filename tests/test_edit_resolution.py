"""Node Edit xuất 4K theo mặc định, và vẫn đổi được ngay trên node.

Clip Veo chỉ 720p, nhưng YouTube xếp bậc theo độ phân giải lúc upload: bản 4K
được cấp bitrate cao hơn và mã hoá VP9/AV1, nên bản 1080p người xem nhận được
lại nét hơn so với upload đúng 720p. Phóng to là lanczos trong EDIT.py, không
phải AI — không có chi tiết thật nào được thêm vào.

Preset ghim CẠNH NGẮN chứ không ghim chiều rộng, nếu không thì mọi video dọc sẽ
bị crop mất hai bên khi ép vào khung 3840×2160.
"""
import unittest
from types import SimpleNamespace

from app.core.block_schema import SCHEMAS
from app.core.models import BlockType
from app.engine.executor import WorkflowExecutor


def ecfg():
    return SimpleNamespace(zoom_percent=100.0, transition_enabled=True,
                           fade_seconds=0.0,
                           encoder_mode="auto", quality=20, audio_mode="auto")


def node_defaults() -> dict:
    """Đúng những gì một node Edit mới có, lấy thẳng từ schema."""
    return {key: default for key, _label, _kind, default, _options
            in SCHEMAS[BlockType.EDIT]}


class EditResolutionTests(unittest.TestCase):
    def test_node_moi_render_4k_ma_khong_can_chinh_gi(self):
        settings = WorkflowExecutor._edit_render_settings(node_defaults(), ecfg())
        self.assertFalse(settings["auto_format"])
        self.assertEqual(settings["target_short_side"], 2160)
        # W×H do edit_cli suy ra từ tỉ lệ video đầu, nên node không ghim sẵn.
        self.assertNotIn("width", settings)
        self.assertNotIn("height", settings)

    def test_node_khong_mo_bang_tham_so_van_ra_4k(self):
        """Bảng tham số chỉ ghi params khi bấm OK, nên node để nguyên mặc định
        lưu xuống DB là ``{}`` — nó phải render đúng 4K như node đang hiển thị,
        không được tụt về độ phân giải của clip nguồn."""
        settings = WorkflowExecutor._edit_render_settings({}, ecfg())
        self.assertFalse(settings["auto_format"])
        self.assertEqual(settings["target_short_side"], 2160)

    def test_fps_theo_video_goc_tru_khi_go_so(self):
        settings = WorkflowExecutor._edit_render_settings(node_defaults(), ecfg())
        self.assertEqual(settings["fps"], "auto")
        typed = WorkflowExecutor._edit_render_settings(
            node_defaults() | {"fps": "24"}, ecfg())
        self.assertEqual(typed["fps"], "24")

    def test_moi_preset_ra_dung_canh_ngan_cua_no(self):
        for choice, expected in (("4K (2160p)", 2160), ("2K (1440p)", 1440),
                                 ("1080p", 1080)):
            settings = WorkflowExecutor._edit_render_settings(
                node_defaults() | {"resolution": choice}, ecfg())
            self.assertEqual(settings["target_short_side"], expected, choice)

    def test_theo_video_goc_tat_han_viec_phong_to(self):
        settings = WorkflowExecutor._edit_render_settings(
            node_defaults() | {"resolution": "Theo video gốc"}, ecfg())
        self.assertTrue(settings["auto_format"])
        self.assertNotIn("target_short_side", settings)

    def test_tuy_chinh_dung_dung_o_rong_cao(self):
        settings = WorkflowExecutor._edit_render_settings(
            node_defaults() | {"resolution": "Tuỳ chỉnh", "width": 2560,
                               "height": 1080}, ecfg())
        self.assertEqual((settings["width"], settings["height"]), (2560, 1080))
        self.assertNotIn("target_short_side", settings)

    def test_mau_cu_giu_nguyen_do_phan_giai_cua_no(self):
        """Mẫu lưu trước khi có tham số này không được lặng lẽ nhảy lên 4K."""
        auto = WorkflowExecutor._edit_render_settings({"auto_format": True}, ecfg())
        self.assertTrue(auto["auto_format"])
        self.assertNotIn("target_short_side", auto)

        fixed = WorkflowExecutor._edit_render_settings(
            {"auto_format": False, "width": 1920, "height": 1080, "fps": "30"},
            ecfg())
        self.assertEqual((fixed["width"], fixed["height"], fixed["fps"]),
                         (1920, 1080, "30"))
        self.assertNotIn("target_short_side", fixed)

    def test_tat_chuyen_canh_mo_ep_renderer_ve_cat_thang(self):
        settings = WorkflowExecutor._edit_render_settings(
            node_defaults() | {
                "transition_enabled": False,
                "fade_seconds": 0.5,
            }, ecfg())

        self.assertFalse(settings["transition_enabled"])
        self.assertEqual(settings["fade_seconds"], 0.0)

    def test_bat_chuyen_canh_mo_dung_dung_so_giay_da_chon(self):
        settings = WorkflowExecutor._edit_render_settings(
            node_defaults() | {
                "transition_enabled": True,
                "fade_seconds": 0.5,
            }, ecfg())

        self.assertTrue(settings["transition_enabled"])
        self.assertEqual(settings["fade_seconds"], 0.5)

    def test_node_cu_chua_co_cong_tac_van_giu_hanh_vi_hien_tai(self):
        legacy_config = SimpleNamespace(
            zoom_percent=100.0, transition_enabled=True, fade_seconds=0.5,
            encoder_mode="auto", quality=20, audio_mode="auto")

        settings = WorkflowExecutor._edit_render_settings({}, legacy_config)

        self.assertTrue(settings["transition_enabled"])
        self.assertEqual(settings["fade_seconds"], 0.5)


if __name__ == "__main__":
    unittest.main()
