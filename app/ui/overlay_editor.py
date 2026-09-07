"""Hộp thoại căn chỉnh lớp đè: kéo thả trên khung mẫu thay vì gõ số.

Mười ba ô số nằm rải trong bảng tham số vừa chiếm chỗ vừa không trả lời được
câu hỏi duy nhất người dùng quan tâm: *đặt vậy trông thế nào?* Ở đây chúng gom
vào một chỗ, và cái quyết định — vị trí với kích thước — được làm bằng chuột.

Phần xem trước không tự vẽ lại phép xoá phông: nó gọi ĐÚNG lệnh FFmpeg mà lúc
render sẽ chạy (``bake_image_command``), nên cái nhìn thấy chính là cái nhận
được. Không có FFmpeg thì vẫn dùng được, chỉ là logo hiện nguyên cả phông xanh.
"""
from __future__ import annotations

import pathlib
import subprocess
import tempfile

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from app.media import overlay as ov

from .overlay_canvas import OverlayCanvas

# Tỉ lệ khung để xem trước. Chỉ ảnh hưởng tới cái nhìn thấy: mọi con số lưu lại
# đều là phần trăm, nên đổi tỉ lệ không làm hỏng lần căn chỉnh trước đó.
ASPECTS = {"16:9 (ngang)": 16 / 9, "9:16 (dọc)": 9 / 16, "1:1 (vuông)": 1.0}
DEFAULT_ASPECT = "16:9 (ngang)"

# Ô nào của lưới 3×3 ứng với tên vị trí nào trong công thức dán thật.
QUICK_GRID = [
    ["Trên trái", "Trên giữa", "Trên phải"],
    ["", "Giữa", ""],
    ["Dưới trái", "Dưới giữa", "Dưới phải"],
]

VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


class OverlayEditorDialog(QDialog):
    """Trả về đúng bộ tham số ``overlay_*`` mà node Ghép video đọc."""

    def __init__(self, params: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Lớp đè — logo / video chèn")
        self.setMinimumSize(940, 560)
        self._params = dict(params or {})
        self._temp = pathlib.Path(tempfile.mkdtemp(prefix="phutchot_overlay_"))
        self._ffmpeg = self._find_ffmpeg()
        # Đặt trước khi dựng bảng: mấy ô bên phải vừa gắn tín hiệu là đã bắn
        # ngay lúc nạp giá trị đầu, và slot nào cũng hỏi hai thứ này.
        self._position = ov.DEFAULT_POSITION
        self._quiet = False

        self.canvas = OverlayCanvas()
        self.canvas.changed.connect(self._canvas_moved)

        # Bảng bên phải cao hơn màn hình thấp là chuyện thường; không cho nó
        # cuộn thì Qt bóp mọi dòng xuống còn một điểm ảnh và các ô số biến mất.
        side = QScrollArea()
        side.setWidgetResizable(True)
        side.setFrameShape(QScrollArea.NoFrame)
        side.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        side.setWidget(self._build_side_panel())
        side.setFixedWidth(392)

        root = QHBoxLayout(self)
        root.addWidget(self.canvas, 1)
        root.addWidget(side, 0)

        self._load(self._params)
        self._refresh_preview()

    # -- dựng bảng bên phải -------------------------------------------------
    def _build_side_panel(self) -> QWidget:
        panel = QWidget()
        panel.setMinimumWidth(360)
        column = QVBoxLayout(panel)
        column.setContentsMargins(0, 0, 0, 0)

        source = QGroupBox("Tệp chèn")
        source_form = QFormLayout(source)
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("Để trống = không chèn gì")
        self.path_edit.editingFinished.connect(self._refresh_preview)
        browse = QPushButton("Chọn…")
        browse.clicked.connect(self._pick_overlay)
        clear = QPushButton("Bỏ")
        clear.clicked.connect(self._clear_overlay)
        picker = QHBoxLayout()
        picker.addWidget(self.path_edit, 1)
        picker.addWidget(browse)
        picker.addWidget(clear)
        holder = QWidget()
        holder.setLayout(picker)
        source_form.addRow(holder)
        self.aspect_combo = QComboBox()
        self.aspect_combo.addItems(list(ASPECTS))
        self.aspect_combo.currentTextChanged.connect(self._aspect_changed)
        background = QPushButton("Ảnh nền mẫu…")
        background.setToolTip(
            "Nạp một khung hình thật (ảnh, hoặc video — lấy khung đầu) để căn "
            "cho sát. Chỉ dùng để nhìn, không đi vào bản render.")
        background.clicked.connect(self._pick_background)
        aspect_row = QHBoxLayout()
        aspect_row.addWidget(self.aspect_combo, 1)
        aspect_row.addWidget(background)
        aspect_holder = QWidget()
        aspect_holder.setLayout(aspect_row)
        source_form.addRow("Khung mẫu", aspect_holder)
        column.addWidget(source)

        place = QGroupBox("Vị trí và kích thước")
        place_layout = QVBoxLayout(place)
        hint = QLabel("Kéo logo để đặt chỗ · kéo 4 góc để thu phóng · "
                      "lăn chuột để phóng to/thu nhỏ")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#93c5fd;")
        place_layout.addWidget(hint)

        grid = QGridLayout()
        grid.setSpacing(4)
        for row, names in enumerate(QUICK_GRID):
            for col, name in enumerate(names):
                if not name:
                    continue
                button = QPushButton(name)
                button.setToolTip(f"Đưa logo về {name.lower()}")
                button.clicked.connect(
                    lambda _checked=False, target=name: self._apply_named(target))
                grid.addWidget(button, row, col)
        place_layout.addLayout(grid)

        numbers = QFormLayout()
        self.width_spin = self._spin(1.0, 100.0, 12.0, " %")
        self.x_spin = self._spin(0.0, 100.0, 3.0, " %")
        self.y_spin = self._spin(0.0, 100.0, 5.0, " %")
        self.margin_spin = self._spin(0.0, 45.0, 3.0, " %")
        for widget in (self.width_spin, self.x_spin, self.y_spin):
            widget.valueChanged.connect(self._numbers_changed)
        self.margin_spin.valueChanged.connect(self._margin_changed)
        numbers.addRow("Bề rộng", self.width_spin)
        numbers.addRow("X (trái →)", self.x_spin)
        numbers.addRow("Y (trên ↓)", self.y_spin)
        numbers.addRow("Lề (khi bám góc)", self.margin_spin)
        place_layout.addLayout(numbers)
        self.mode_label = QLabel()
        self.mode_label.setStyleSheet("color:#94a3b8;")
        place_layout.addWidget(self.mode_label)
        column.addWidget(place)

        look = QGroupBox("Hiển thị")
        look_form = QFormLayout(look)
        self.opacity_spin = self._spin(0.0, 1.0, 1.0, "", step=0.05)
        self.opacity_spin.valueChanged.connect(self._opacity_changed)
        look_form.addRow("Độ mờ", self.opacity_spin)
        self.chroma_check = QCheckBox("Xoá phông xanh")
        self.chroma_check.toggled.connect(self._refresh_preview)
        look_form.addRow(self.chroma_check)
        self.color_edit = QLineEdit("green")
        self.color_edit.editingFinished.connect(self._refresh_preview)
        look_form.addRow("Màu phông", self.color_edit)
        self.similarity_spin = self._spin(0.01, 1.0, 0.30, "", step=0.02)
        self.blend_spin = self._spin(0.0, 1.0, 0.10, "", step=0.02)
        self.similarity_spin.valueChanged.connect(self._refresh_preview)
        self.blend_spin.valueChanged.connect(self._refresh_preview)
        look_form.addRow("Độ nhạy", self.similarity_spin)
        look_form.addRow("Mềm viền", self.blend_spin)
        column.addWidget(look)

        timing = QGroupBox("Thời điểm")
        timing_form = QFormLayout(timing)
        self.loop_check = QCheckBox("Lặp video chèn cho tới hết phim")
        timing_form.addRow(self.loop_check)
        self.start_spin = self._spin(0.0, 100_000.0, 0.0, " s")
        self.end_spin = self._spin(0.0, 100_000.0, 0.0, " s")
        timing_form.addRow("Hiện từ giây", self.start_spin)
        timing_form.addRow("Ẩn ở giây (0 = hết)", self.end_spin)
        column.addWidget(timing)

        column.addStretch(1)
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet("color:#fbbf24;")
        column.addWidget(self.warning)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        column.addWidget(buttons)
        return panel

    @staticmethod
    def _spin(low: float, high: float, value: float, suffix: str,
              step: float = 0.5) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setRange(low, high)
        box.setDecimals(2)
        box.setSingleStep(step)
        box.setValue(value)
        box.setSuffix(suffix)
        return box

    # -- nạp / trả về -------------------------------------------------------
    def _load(self, params: dict) -> None:
        self._quiet = True
        try:
            self.path_edit.setText(str(params.get("overlay_path") or ""))
            aspect = str(params.get("overlay_preview_aspect") or DEFAULT_ASPECT)
            self.aspect_combo.setCurrentText(
                aspect if aspect in ASPECTS else DEFAULT_ASPECT)
            self.width_spin.setValue(self._number(params, "overlay_width_percent", 12.0))
            self.margin_spin.setValue(self._number(params, "overlay_margin_percent", 3.0))
            self.opacity_spin.setValue(self._number(params, "overlay_opacity", 1.0))
            self.chroma_check.setChecked(bool(params.get("overlay_chroma", False)))
            self.color_edit.setText(str(params.get("overlay_chroma_color") or "green"))
            self.similarity_spin.setValue(self._number(params, "overlay_similarity", 0.30))
            self.blend_spin.setValue(self._number(params, "overlay_blend", 0.10))
            self.loop_check.setChecked(bool(params.get("overlay_loop", True)))
            self.start_spin.setValue(self._number(params, "overlay_start_seconds", 0.0))
            self.end_spin.setValue(self._number(params, "overlay_end_seconds", 0.0))
            self.canvas.set_frame_ratio(ASPECTS[self.aspect_combo.currentText()])
            self._position = str(params.get("overlay_position")
                                 or ov.DEFAULT_POSITION)
            if self._position == ov.CUSTOM_POSITION:
                self.x_spin.setValue(self._number(params, "overlay_x_percent", 3.0))
                self.y_spin.setValue(self._number(params, "overlay_y_percent", 5.0))
        finally:
            self._quiet = False
        if self._position == ov.CUSTOM_POSITION:
            self._push_to_canvas()
        else:
            self._apply_named(self._position)
        self._update_mode_label()

    @staticmethod
    def _number(params: dict, key: str, fallback: float) -> float:
        try:
            value = params.get(key, fallback)
            return float(fallback if value in (None, "") else value)
        except (TypeError, ValueError):
            return float(fallback)

    def values(self) -> dict:
        """Bộ tham số để ghi thẳng vào ``block.params``."""
        return {
            "overlay_path": self.path_edit.text().strip(),
            "overlay_position": self._position,
            "overlay_width_percent": round(self.width_spin.value(), 2),
            "overlay_margin_percent": round(self.margin_spin.value(), 2),
            "overlay_x_percent": round(self.x_spin.value(), 2),
            "overlay_y_percent": round(self.y_spin.value(), 2),
            "overlay_opacity": round(self.opacity_spin.value(), 3),
            "overlay_chroma": self.chroma_check.isChecked(),
            "overlay_chroma_color": self.color_edit.text().strip() or "green",
            "overlay_similarity": round(self.similarity_spin.value(), 3),
            "overlay_blend": round(self.blend_spin.value(), 3),
            "overlay_loop": self.loop_check.isChecked(),
            "overlay_start_seconds": round(self.start_spin.value(), 2),
            "overlay_end_seconds": round(self.end_spin.value(), 2),
            # Chỉ để mở lại hộp thoại đúng tỉ lệ đã xem; không đi vào bản render
            # nên đổi nó không làm video phải dựng lại.
            "overlay_preview_aspect": self.aspect_combo.currentText(),
        }

    # -- đồng bộ khung ↔ ô số ----------------------------------------------
    def _push_to_canvas(self) -> None:
        self.canvas.set_opacity(self.opacity_spin.value())
        self.canvas.set_geometry_percent(
            self.x_spin.value(), self.y_spin.value(), self.width_spin.value())

    def _canvas_moved(self) -> None:
        """Kéo bằng chuột: ô số chạy theo, và vị trí chuyển sang Tuỳ chỉnh."""
        self._quiet = True
        try:
            self.x_spin.setValue(self.canvas.x_pct)
            self.y_spin.setValue(self.canvas.y_pct)
            self.width_spin.setValue(self.canvas.w_pct)
        finally:
            self._quiet = False
        self._position = ov.CUSTOM_POSITION
        self._update_mode_label()

    def _numbers_changed(self) -> None:
        if getattr(self, "_quiet", False):
            return
        self._position = ov.CUSTOM_POSITION
        self._push_to_canvas()
        self._update_mode_label()

    def _margin_changed(self) -> None:
        if getattr(self, "_quiet", False):
            return
        if self._position != ov.CUSTOM_POSITION:
            self._apply_named(self._position)

    def _opacity_changed(self) -> None:
        self.canvas.set_opacity(self.opacity_spin.value())

    def _apply_named(self, name: str) -> None:
        """Đặt logo về một vị trí có tên, và NHỚ đúng cái tên đó.

        Tên được giữ lại chứ không quy về phần trăm, vì lúc dán thật FFmpeg tự
        tính lấy — nên logo bám đúng góc kể cả khi khổ xuất khác hẳn khung đang
        xem thử ở đây.
        """
        self._position = name
        ratio = ASPECTS.get(self.aspect_combo.currentText(), 16 / 9)
        width = self.width_spin.value()
        height = self.canvas.logo_height_percent() if self.canvas.logo else width / 2
        margin_x = self.margin_spin.value()
        margin_y = margin_x * ratio
        if "trái" in name:
            x = margin_x
        elif "phải" in name:
            x = 100 - width - margin_x
        else:
            x = (100 - width) / 2
        if "Trên" in name:
            y = margin_y
        elif "Dưới" in name:
            y = 100 - height - margin_y
        else:
            y = (100 - height) / 2
        self._quiet = True
        try:
            self.x_spin.setValue(max(0.0, x))
            self.y_spin.setValue(max(0.0, y))
        finally:
            self._quiet = False
        self._push_to_canvas()
        self._update_mode_label()

    def _update_mode_label(self) -> None:
        if self._position == ov.CUSTOM_POSITION:
            self.mode_label.setText(
                "Vị trí: tuỳ chỉnh — theo đúng X/Y ở trên.")
        else:
            self.mode_label.setText(
                f"Vị trí: {self._position} — tự bám góc theo khổ xuất thật.")

    def _aspect_changed(self, text: str) -> None:
        self.canvas.set_background(None)
        self.canvas.set_frame_ratio(ASPECTS.get(text, 16 / 9))
        if self._position != ov.CUSTOM_POSITION:
            self._apply_named(self._position)

    # -- xem trước ----------------------------------------------------------
    def _pick_overlay(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn logo hoặc video chèn", "",
            "Ảnh và video (*.png *.jpg *.jpeg *.webp *.gif *.bmp *.mp4 *.mov "
            "*.mkv *.webm *.avi);;Tất cả (*.*)")
        if path:
            self.path_edit.setText(path)
            self._refresh_preview()

    def _clear_overlay(self) -> None:
        self.path_edit.clear()
        self._refresh_preview()

    def _pick_background(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn khung hình mẫu", "",
            "Ảnh và video (*.png *.jpg *.jpeg *.webp *.mp4 *.mov *.mkv "
            "*.webm);;Tất cả (*.*)")
        if not path:
            return
        pixmap = self._pixmap_of(pathlib.Path(path))
        if pixmap is None:
            self.warning.setText(f"Không đọc được khung hình mẫu: {path}")
            return
        self.canvas.set_background(pixmap)
        if self._position != ov.CUSTOM_POSITION:
            self._apply_named(self._position)

    def _refresh_preview(self) -> None:
        """Nạp lại lớp đè đúng như lúc dán: có xoá phông thì xoá luôn ở đây."""
        self.warning.clear()
        raw = self.path_edit.text().strip()
        if not raw:
            self.canvas.set_logo(None)
            return
        path = pathlib.Path(raw)
        if not path.is_file():
            self.canvas.set_logo(None)
            self.warning.setText(f"Không thấy tệp: {path}")
            return
        pixmap = self._pixmap_of(path, keyed=True)
        if pixmap is None:
            self.canvas.set_logo(None)
            self.warning.setText(
                "Không dựng được ảnh xem trước cho tệp này. Vẫn chèn được khi "
                "render, chỉ là ở đây không xem thử được.")
            return
        self.canvas.set_logo(pixmap)
        if self._position != ov.CUSTOM_POSITION:
            self._apply_named(self._position)

    def _pixmap_of(self, path: pathlib.Path, *, keyed: bool = False) -> QPixmap | None:
        """Ảnh xem trước của một tệp: ảnh đọc thẳng, video lấy khung đầu.

        ``keyed`` chạy đúng lệnh nướng logo của bản render, nên phông xanh trong
        khung xem trước biến mất y hệt lúc xuất thật.
        """
        source = path
        if path.suffix.lower() in VIDEO_SUFFIXES:
            source = self._first_frame(path)
            if source is None:
                return None
        if keyed and self.chroma_check.isChecked() and self._ffmpeg:
            baked = self._bake(source)
            if baked is not None:
                source = baked
        pixmap = QPixmap(str(source))
        return None if pixmap.isNull() else pixmap

    def _bake(self, image: pathlib.Path) -> pathlib.Path | None:
        try:
            spec = ov.OverlaySpec(
                path=image, chroma=True,
                chroma_color=self.color_edit.text().strip() or "green",
                similarity=self.similarity_spin.value(),
                blend=self.blend_spin.value(),
            ).validated()
        except ov.OverlayError as exc:
            self.warning.setText(str(exc))
            return None
        baked = self._temp / "xem_truoc.png"
        # Cỡ xem trước cố định: khung này chỉ để nhìn, phóng to thật diễn ra lúc
        # render với đúng số điểm ảnh của khổ xuất.
        command = ov.bake_image_command(
            self._ffmpeg, spec, target_width=512, baked_path=baked)
        return baked if self._run(command) else None

    def _first_frame(self, video: pathlib.Path) -> pathlib.Path | None:
        if not self._ffmpeg:
            return None
        frame = self._temp / "khung_dau.png"
        ok = self._run([self._ffmpeg, "-hide_banner", "-y", "-loglevel", "error",
                        "-i", str(video), "-frames:v", "1", str(frame)])
        return frame if ok and frame.is_file() else None

    @staticmethod
    def _run(command: list[str]) -> bool:
        try:
            done = subprocess.run(command, capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return False
        return done.returncode == 0

    def done(self, result: int) -> None:  # noqa: D102
        # Ảnh xem trước là rác tạm của riêng lần mở này; đóng hộp thoại là dọn.
        import shutil
        shutil.rmtree(self._temp, ignore_errors=True)
        super().done(result)

    @staticmethod
    def _find_ffmpeg() -> str:
        try:
            from app.core.config import load_config
            from app.engine.executor import WorkflowExecutor
            return WorkflowExecutor._edit_ffmpeg_path(load_config().edit)
        except Exception:  # noqa: BLE001
            import shutil
            return shutil.which("ffmpeg") or ""
