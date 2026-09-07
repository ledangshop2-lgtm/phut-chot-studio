"""Căn chỉnh lớp đè bằng chuột: khung xem trước và hộp thoại của nó.

Điều kiện sống còn của một khung xem trước là nó phải NÓI THẬT. Vì vậy nhóm test
quan trọng nhất ở đây đối chiếu con số mà khung sinh ra với công thức mà FFmpeg
sẽ chạy lúc dán: đặt "Dưới phải" trong hộp thoại phải cho ra đúng điểm ảnh mà
biểu thức ``W-w-lề`` cho ra. Lệch nhau là người dùng căn một đằng, video ra một nẻo.

Phần còn lại giữ những thứ dễ vỡ khi sửa layout: mười ba ô tham số phải nằm gọn
sau một nút, kéo thả phải đổi đúng ô số, và lớp đè không bao giờ được rơi ra
ngoài khung.
"""
from __future__ import annotations

import os
import pathlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QPixmap, QWheelEvent
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QLabel, QPushButton

from app.core.block_schema import SCHEMAS
from app.core.models import Block, BlockType
from app.media import overlay as ov
from app.ui.block_params import OVERLAY_KEYS, BlockParamsDialog
from app.ui.overlay_canvas import OverlayCanvas
from app.ui.overlay_editor import OverlayEditorDialog


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def logo_file(tmp_path):
    """Logo 400×200 thật (PNG hợp lệ) để QPixmap đọc được tỉ lệ 2:1."""
    pixmap = QPixmap(400, 200)
    pixmap.fill(Qt.red)
    path = tmp_path / "logo.png"
    assert pixmap.save(str(path))
    return path


@pytest.fixture()
def canvas(qt_app, logo_file):
    widget = OverlayCanvas()
    widget.resize(800, 500)
    widget.set_frame_ratio(16 / 9)
    widget.set_logo(QPixmap(str(logo_file)))
    return widget


def _press(widget, point: QPointF):
    widget.mousePressEvent(QMouseEvent(
        QEvent.MouseButtonPress, point, point, Qt.LeftButton, Qt.LeftButton,
        Qt.NoModifier))


def _move(widget, point: QPointF):
    widget.mouseMoveEvent(QMouseEvent(
        QEvent.MouseMove, point, point, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))


def _release(widget, point: QPointF):
    widget.mouseReleaseEvent(QMouseEvent(
        QEvent.MouseButtonRelease, point, point, Qt.LeftButton, Qt.NoButton,
        Qt.NoModifier))


class TestBangThamSo:
    """Mười ba ô gom vào một nút, nhưng dữ liệu thì không mất đi đâu cả."""

    def test_the_overlay_fields_are_not_thirteen_rows_any_more(self, qt_app):
        dialog = BlockParamsDialog(Block(type=BlockType.EDIT, params={}))
        assert not [key for key in dialog._widgets if key.startswith("overlay")]

    def test_there_is_a_button_and_a_summary_line_instead(self, qt_app):
        dialog = BlockParamsDialog(Block(type=BlockType.EDIT, params={}))
        labels = [w.text() for w in dialog.findChildren(QLabel) if w.text()]
        buttons = [b.text() for b in dialog.findChildren(QPushButton)]
        assert any("căn chỉnh" in text for text in buttons)
        assert any("Chưa chèn gì" in text for text in labels)

    def test_the_summary_says_what_is_currently_set(self, qt_app, logo_file):
        dialog = BlockParamsDialog(Block(type=BlockType.EDIT, params={
            "overlay_path": str(logo_file),
            "overlay_position": "Trên trái",
            "overlay_width_percent": 25,
            "overlay_chroma": True,
            "overlay_chroma_color": "#00FF00",
        }))
        summary = dialog._overlay_summary.text()
        assert "logo.png" in summary
        assert "Trên trái" in summary
        assert "25%" in summary
        assert "xoá phông" in summary

    def test_the_keys_stay_in_the_schema_so_excel_still_has_them(self):
        keys = {key for key, *_rest in SCHEMAS[BlockType.EDIT]}
        assert set(OVERLAY_KEYS) <= keys

    def test_accepting_writes_the_edited_values_into_the_block(self, qt_app, logo_file):
        block = Block(type=BlockType.EDIT, params={})
        dialog = BlockParamsDialog(block)
        dialog._overlay_values = {"overlay_path": str(logo_file),
                                  "overlay_width_percent": 33.0}

        dialog.accept()

        assert block.params["overlay_path"] == str(logo_file)
        assert block.params["overlay_width_percent"] == 33.0

    def test_never_opening_the_editor_leaves_the_values_untouched(self, qt_app, logo_file):
        block = Block(type=BlockType.EDIT,
                      params={"overlay_path": str(logo_file),
                              "overlay_width_percent": 40.0})
        BlockParamsDialog(block).accept()
        assert block.params["overlay_width_percent"] == 40.0


class TestHinhHoc:
    """Phần trăm ↔ điểm ảnh: chỗ này sai thì mọi thứ phía trên sai theo."""

    def test_height_follows_both_the_frame_and_the_logo_shape(self, canvas):
        canvas.set_geometry_percent(0, 0, 20)
        # Logo 2:1 rộng 20% khung 16:9 -> cao 20 × (16/9) / 2 = 17.78% chiều cao.
        assert canvas.logo_height_percent() == pytest.approx(17.78, abs=0.05)

    def test_a_portrait_frame_makes_the_same_logo_taller_in_percent(self, canvas):
        canvas.set_frame_ratio(9 / 16)
        canvas.set_geometry_percent(0, 0, 20)
        assert canvas.logo_height_percent() == pytest.approx(5.63, abs=0.05)

    def test_the_logo_rect_sits_where_the_percentages_say(self, canvas):
        canvas.set_geometry_percent(10, 20, 25)
        frame, box = canvas.frame_rect(), canvas.logo_rect()
        assert box.x() - frame.x() == pytest.approx(frame.width() * 0.10, abs=0.6)
        assert box.y() - frame.y() == pytest.approx(frame.height() * 0.20, abs=0.6)
        assert box.width() == pytest.approx(frame.width() * 0.25, abs=0.6)

    def test_the_logo_can_never_be_placed_outside_the_frame(self, canvas):
        canvas.set_geometry_percent(95, 98, 30)
        assert canvas.x_pct + canvas.w_pct <= 100.0 + 1e-6
        assert canvas.y_pct + canvas.logo_height_percent() <= 100.0 + 1e-6

    def test_an_oversized_logo_is_shrunk_to_fit_rather_than_cropped(self, canvas):
        canvas.set_frame_ratio(9 / 16)
        canvas.set_geometry_percent(0, 0, 100)
        assert canvas.logo_height_percent() <= 100.0 + 1e-6


class TestKeoTha:
    def test_dragging_the_body_moves_the_logo(self, canvas):
        canvas.set_geometry_percent(10, 10, 20)
        box = canvas.logo_rect()
        start = box.center()

        _press(canvas, start)
        _move(canvas, QPointF(start.x() + 120, start.y() + 60))
        _release(canvas, QPointF(start.x() + 120, start.y() + 60))

        assert canvas.x_pct > 10
        assert canvas.y_pct > 10
        assert canvas.w_pct == pytest.approx(20)      # kéo chỗ không đổi cỡ

    def test_dragging_a_corner_resizes_and_keeps_the_shape(self, canvas):
        canvas.set_geometry_percent(20, 20, 20)
        before_ratio = canvas.logo_rect().width() / canvas.logo_rect().height()
        corner = canvas.logo_rect().bottomRight()

        _press(canvas, corner)
        _move(canvas, QPointF(corner.x() + 80, corner.y() + 40))
        _release(canvas, QPointF(corner.x() + 80, corner.y() + 40))

        assert canvas.w_pct > 20
        after = canvas.logo_rect()
        assert after.width() / after.height() == pytest.approx(before_ratio, abs=0.02)
        # Góc trên trái là điểm ghim: kéo góc dưới phải không được đẩy nó đi.
        assert canvas.x_pct == pytest.approx(20, abs=0.01)
        assert canvas.y_pct == pytest.approx(20, abs=0.01)

    def test_dragging_the_top_left_corner_anchors_the_bottom_right(self, canvas):
        canvas.set_geometry_percent(30, 30, 20)
        right = canvas.x_pct + canvas.w_pct
        bottom = canvas.y_pct + canvas.logo_height_percent()
        corner = canvas.logo_rect().topLeft()

        _press(canvas, corner)
        _move(canvas, QPointF(corner.x() - 60, corner.y() - 30))
        _release(canvas, QPointF(corner.x() - 60, corner.y() - 30))

        assert canvas.w_pct > 20
        assert canvas.x_pct + canvas.w_pct == pytest.approx(right, abs=0.05)
        assert canvas.y_pct + canvas.logo_height_percent() == pytest.approx(
            bottom, abs=0.05)

    def test_the_wheel_zooms_around_the_centre_so_nothing_drifts(self, canvas):
        canvas.set_geometry_percent(40, 40, 20)
        centre_x = canvas.x_pct + canvas.w_pct / 2
        centre_y = canvas.y_pct + canvas.logo_height_percent() / 2

        canvas.wheelEvent(QWheelEvent(
            QPointF(canvas.logo_rect().center()), QPointF(canvas.logo_rect().center()),
            QPoint(0, 0), QPoint(0, 120), Qt.NoButton, Qt.NoModifier,
            Qt.ScrollUpdate, False))

        assert canvas.w_pct > 20
        assert canvas.x_pct + canvas.w_pct / 2 == pytest.approx(centre_x, abs=0.05)
        assert canvas.y_pct + canvas.logo_height_percent() / 2 == pytest.approx(
            centre_y, abs=0.05)

    def test_dragging_near_the_left_edge_snaps_flush_to_it(self, canvas):
        canvas.set_geometry_percent(20, 40, 20)
        frame = canvas.frame_rect()
        box = canvas.logo_rect()
        grab = box.center()

        _press(canvas, grab)
        # Thả cách mép trái vài điểm ảnh: đủ gần để hít vào 0%.
        target_x = frame.x() + 3 + box.width() / 2
        _move(canvas, QPointF(target_x, grab.y()))

        assert canvas.x_pct == pytest.approx(0.0, abs=0.01)

    def test_a_click_outside_the_logo_does_nothing(self, canvas):
        canvas.set_geometry_percent(70, 70, 20)
        before = (canvas.x_pct, canvas.y_pct, canvas.w_pct)

        _press(canvas, canvas.frame_rect().topLeft() + QPointF(5, 5))
        _move(canvas, canvas.frame_rect().center())

        assert (canvas.x_pct, canvas.y_pct, canvas.w_pct) == before


class TestKhungNoiThat:
    """Khung xem trước phải khớp với công thức FFmpeg sẽ chạy lúc dán."""

    W, H = 1920, 1080

    def _dialog(self, logo_file, **params):
        dialog = OverlayEditorDialog({
            "overlay_path": str(logo_file),
            "overlay_width_percent": 20,
            "overlay_margin_percent": 3,
            **params,
        })
        dialog.resize(1000, 620)
        return dialog

    def _engine_pixels(self, dialog, name: str) -> tuple[float, float]:
        """Toạ độ mà biểu thức của bộ dán thật cho ra, tính bằng điểm ảnh."""
        spec = ov.OverlaySpec(
            path=pathlib.Path(dialog.path_edit.text()),
            width_percent=dialog.width_spin.value(),
            position=name, margin_percent=dialog.margin_spin.value())
        x_expr, y_expr = ov.position_expressions(spec, self.W, self.H)
        logo_w = self.W * dialog.width_spin.value() / 100.0
        logo_h = logo_w / dialog.canvas.logo_ratio
        scope = {"W": self.W, "H": self.H, "w": logo_w, "h": logo_h, "min": min}
        return eval(x_expr, {"__builtins__": {}}, scope), \
            eval(y_expr, {"__builtins__": {}}, scope)

    @pytest.mark.parametrize("name", ["Trên trái", "Trên phải", "Giữa",
                                      "Dưới trái", "Dưới phải", "Dưới giữa"])
    def test_the_preview_lands_on_the_same_pixel_as_the_real_paste(
            self, qt_app, logo_file, name):
        dialog = self._dialog(logo_file)
        dialog.canvas.set_frame_ratio(self.W / self.H)

        dialog._apply_named(name)

        engine_x, engine_y = self._engine_pixels(dialog, name)
        preview_x = dialog.x_spin.value() / 100.0 * self.W
        preview_y = dialog.y_spin.value() / 100.0 * self.H
        assert preview_x == pytest.approx(engine_x, abs=2.0), f"{name}: lệch X"
        assert preview_y == pytest.approx(engine_y, abs=2.0), f"{name}: lệch Y"

    def test_a_named_position_is_stored_by_name_not_frozen_into_numbers(
            self, qt_app, logo_file):
        """Tên bám góc theo khổ xuất THẬT; số thì không, nên tên phải thắng."""
        dialog = self._dialog(logo_file)
        dialog._apply_named("Dưới phải")
        assert dialog.values()["overlay_position"] == "Dưới phải"

    def test_dragging_switches_the_mode_to_custom(self, qt_app, logo_file):
        dialog = self._dialog(logo_file)
        dialog._apply_named("Dưới phải")
        dialog.canvas.set_geometry_percent(11, 12, 20)
        dialog._canvas_moved()

        values = dialog.values()
        assert values["overlay_position"] == ov.CUSTOM_POSITION
        assert values["overlay_x_percent"] == pytest.approx(11, abs=0.01)
        assert values["overlay_y_percent"] == pytest.approx(12, abs=0.01)

    def test_typing_a_number_also_switches_to_custom(self, qt_app, logo_file):
        dialog = self._dialog(logo_file)
        dialog._apply_named("Trên trái")
        dialog.x_spin.setValue(42.0)
        assert dialog.values()["overlay_position"] == ov.CUSTOM_POSITION

    def test_every_key_the_node_reads_comes_back_out(self, qt_app, logo_file):
        values = self._dialog(logo_file).values()
        assert set(OVERLAY_KEYS) <= set(values)
        # Tỉ lệ khung mẫu chỉ để mở lại đúng cảnh cũ, không đi vào bản render.
        assert "overlay_preview_aspect" in values
        assert "overlay_preview_aspect" not in OVERLAY_KEYS

    def test_the_values_survive_a_round_trip_through_the_dialog(self, qt_app, logo_file):
        first = self._dialog(
            logo_file, overlay_position=ov.CUSTOM_POSITION,
            overlay_x_percent=37.5, overlay_y_percent=12.25,
            overlay_width_percent=18.5, overlay_opacity=0.6,
            overlay_chroma=True, overlay_chroma_color="#00FF00",
            overlay_start_seconds=2.5, overlay_end_seconds=9.0).values()

        second = OverlayEditorDialog(first).values()

        for key in ("overlay_x_percent", "overlay_y_percent",
                    "overlay_width_percent", "overlay_opacity",
                    "overlay_chroma", "overlay_chroma_color",
                    "overlay_start_seconds", "overlay_end_seconds",
                    "overlay_position"):
            assert second[key] == first[key], key

    def test_an_empty_path_is_allowed_and_means_no_overlay(self, qt_app):
        dialog = OverlayEditorDialog({})
        assert dialog.values()["overlay_path"] == ""
        assert dialog.canvas.logo is None
