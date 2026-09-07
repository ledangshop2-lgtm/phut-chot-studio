"""
Gemini Watermark Remover - PyQt6 desktop GUI

A thin desktop front-end around the official Node.js CLI from
https://github.com/GargantuaX/gemini-watermark-remover

The heavy lifting (reverse alpha blending, watermark detection, video export)
is done by the upstream package installed under ./backend/node_modules.
This file only handles: picking files, running the CLI, showing before/after.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSize
from PyQt6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QComboBox,
    QSlider,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

import numpy as np
from PIL import Image

import fallback
import forced

APP_DIR = Path(__file__).resolve().parent
BACKEND_DIR = APP_DIR / "backend"
CLI_PATH = (
    BACKEND_DIR
    / "node_modules"
    / "@pilio"
    / "gemini-watermark-remover"
    / "bin"
    / "gwr.mjs"
)

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".tif", ".tiff", ".bmp"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v"}
ALL_EXTS = IMAGE_EXTS | VIDEO_EXTS

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def find_node() -> str | None:
    node = shutil.which("node")
    if node:
        return node
    for guess in (
        r"C:\Program Files\nodejs\node.exe",
        r"C:\Program Files (x86)\nodejs\node.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\nodejs\node.exe"),
    ):
        if Path(guess).exists():
            return guess
    return None


# --------------------------------------------------------------------------
# Job model + worker thread
# --------------------------------------------------------------------------

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_SKIPPED = "skipped"
STATUS_ERROR = "error"

STATUS_LABEL = {
    STATUS_PENDING: "Chờ",
    STATUS_RUNNING: "Đang xử lý…",
    STATUS_DONE: "Xong",
    STATUS_SKIPPED: "Bỏ qua",
    STATUS_ERROR: "Lỗi",
}

STATUS_COLOR = {
    STATUS_PENDING: "#9aa0a6",
    STATUS_RUNNING: "#4c8dff",
    STATUS_DONE: "#34a853",
    STATUS_SKIPPED: "#f0a53a",
    STATUS_ERROR: "#e2564a",
}


@dataclass
class Job:
    src: Path
    status: str = STATUS_PENDING
    detail: str = ""
    hint: str = ""
    out: Path | None = None
    meta: dict = field(default_factory=dict)


class Worker(QThread):
    # index, status, short detail, out_path, long explanation
    progress = pyqtSignal(int, str, str, str, str)
    finished_all = pyqtSignal()

    def __init__(self, node: str, tasks: list[tuple[int, Path]], out_dir: Path | None,
                 allow_low_confidence: bool, suffix: str, deep_scan: bool = True,
                 force: dict | None = None):
        super().__init__()
        self.node = node
        self.tasks = tasks
        self.out_dir = out_dir
        self.allow_low_confidence = allow_low_confidence
        self.suffix = suffix
        self.deep_scan = deep_scan
        self.force = force
        self._stop = False

    def stop(self) -> None:
        self._stop = True

    def target_for(self, src: Path) -> Path:
        folder = self.out_dir if self.out_dir else src.parent
        return folder / f"{src.stem}{self.suffix}{src.suffix}"

    def probe(self, src: Path) -> dict:
        """Read the file's own fingerprints (size, format, catalogued positions)."""
        script = BACKEND_DIR / "inspect.mjs"
        if not script.exists():
            return {}
        try:
            proc = subprocess.run(
                [self.node, str(script), str(src.resolve())],
                cwd=str(BACKEND_DIR), capture_output=True, text=True,
                encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
                timeout=30,
            )
            return json.loads((proc.stdout or "").strip() or "{}")
        except (OSError, ValueError, subprocess.SubprocessError):
            return {}

    def explain_skip(self, src: Path, skip_reason: str | None) -> str:
        """Turn a bare 'no-watermark-detected' into an actionable explanation.

        The removal is exact arithmetic against Gemini's own logo template, so it
        only works on an untouched render. Screenshots, crops, resizes and
        re-encodes all break it — and so does an image that is simply clean
        already. Reading the file's own fingerprints tells them apart.
        """
        if src.suffix.lower() in VIDEO_EXTS:
            return (f"Không thấy watermark Gemini/Veo trong video này "
                    f"({skip_reason or 'no match'}).")

        info = self.probe(src)
        if not info.get("ok"):
            return (f"Không tìm thấy watermark ({skip_reason or 'no match'}). "
                    f"Hãy thử lại với file gốc tải thẳng từ Gemini.")

        w, h = info.get("width"), info.get("height")
        lines = [f"Ảnh {w}×{h}, định dạng {info.get('format')}."]

        if not info.get("official"):
            lines.append(
                "❗ Khổ ảnh này KHÔNG nằm trong danh sách khổ chuẩn mà Gemini xuất ra. "
                "Ảnh gần như chắc chắn đã bị cắt, đổi kích thước, hoặc là ảnh chụp "
                "màn hình. Watermark chỉ xoá được trên file gốc tải thẳng từ Gemini "
                "(nút tải xuống), vì thuật toán phải khớp từng pixel với logo gốc."
            )
            return " ".join(lines)

        off = info["official"]
        exp = info.get("expected") or {}
        lines.append(
            f"✔ Đúng khổ chuẩn Gemini ({off.get('aspectRatio')}, "
            f"{off.get('resolutionTier')}, {off.get('modelFamily')})."
        )
        if exp:
            lines.append(
                f"Đã dò ô {exp.get('logoSize')}×{exp.get('logoSize')} tại "
                f"({exp.get('x')},{exp.get('y')}) nhưng vùng đó sạch."
            )

        reencoded = []
        if info.get("format") in ("jpeg", "jpg"):
            reencoded.append("đã lưu lại thành JPG")
        if info.get("density") not in (None, 72):
            reencoded.append(f"DPI {info['density']} (ảnh Gemini gốc là 72)")
        if reencoded:
            lines.append(
                "⚠ Dấu hiệu file đã bị phần mềm khác lưu lại: "
                + ", ".join(reencoded)
                + ". Rất có thể ảnh này đã được xoá watermark từ trước, "
                "hoặc đã qua chỉnh sửa làm hỏng phép tính."
            )
        else:
            lines.append(
                "Nhiều khả năng ảnh vốn không có watermark (Gemini không đóng dấu "
                "mọi ảnh), hoặc watermark đã được xoá trước đó."
            )
        return " ".join(lines)

    def run(self) -> None:
        for i, src in self.tasks:
            if self._stop:
                break

            self.progress.emit(i, STATUS_RUNNING, "", "", "")
            out = self.target_for(src)
            try:
                out.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                self.progress.emit(i, STATUS_ERROR, f"Không tạo được thư mục: {exc}", "", "")
                continue

            if self.force and src.suffix.lower() in IMAGE_EXTS:
                alt = out.with_suffix(".png")
                try:
                    info = forced.remove_forced(
                        src, alt,
                        self.force["margin_right"], self.force["margin_bottom"],
                        self.force["size"], self.force.get("gain"),
                    )
                except (ValueError, OSError) as exc:
                    self.progress.emit(i, STATUS_ERROR, str(exc), "", "")
                    continue
                pos = info["position"]
                self.progress.emit(
                    i, STATUS_DONE,
                    f"{info['size'] if 'size' in info else pos['width']}×"
                    f"{pos['height']} @ ({pos['x']},{pos['y']}) · ép xoá",
                    str(alt),
                    f"Ép xoá tại lề {info['marginRight']}/{info['marginBottom']}px, "
                    f"logo {pos['width']}px — không dò, không kiểm định. "
                    f"Độ đậm α {info['alphaGain']}"
                    + (" (tự chọn)" if self.force.get("gain") is None else " (bạn đặt)")
                    + f", tương quan còn lại {info['residual']}. "
                    f"Đổi {info['changedPixels']} pixel, phần còn lại giữ nguyên. "
                    f"Lưu dạng PNG."
                )
                continue

            cmd = [
                self.node,
                str(CLI_PATH),
                "remove",
                str(src.resolve()),
                "--output",
                str(out),
                "--overwrite",
                "--json",
            ]
            if self.allow_low_confidence:
                cmd.append("--allow-low-confidence")

            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(BACKEND_DIR),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=NO_WINDOW,
                )
            except Exception as exc:  # noqa: BLE001
                self.progress.emit(i, STATUS_ERROR, str(exc), "", "")
                continue

            payload = None
            for line in reversed((proc.stdout or "").splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        payload = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        pass

            if proc.returncode != 0 and payload is None:
                err = (proc.stderr or proc.stdout or "").strip().splitlines()
                msg = err[-1] if err else f"CLI thoát với mã {proc.returncode}"
                self.progress.emit(i, STATUS_ERROR, msg, "", "")
                continue

            meta = (payload or {}).get("meta") or {}
            applied = meta.get("applied")
            skip = meta.get("skipReason")

            # The engine reports a false hit on pale, flat artwork with exactly
            # the same metadata as a true one, so check what it actually
            # repainted before believing it.
            bogus = None
            if applied and not skip and src.suffix.lower() in IMAGE_EXTS:
                pos = meta.get("position") or {}
                if not fallback.looks_like_real_removal(src, out, pos):
                    bogus = pos

            if applied is False or skip or bogus:
                # The CLI still writes a pass-through copy; drop it so the
                # output folder only contains files that actually changed.
                try:
                    out.unlink(missing_ok=True)
                except OSError:
                    pass
                rescued, alt = None, out.with_suffix(".png")
                if self.deep_scan and src.suffix.lower() in IMAGE_EXTS:
                    self.progress.emit(i, STATUS_RUNNING, "Quét sâu…", "", "")
                    try:
                        rescued = fallback.try_shifted_removal(
                            self.node, CLI_PATH, BACKEND_DIR, src, alt,
                            self.probe(src).get("searched") or [],
                        )
                    except Exception:  # noqa: BLE001 — fall through to the skip
                        rescued = None

                if rescued:
                    at = rescued.get("foundAt") or {}
                    patch = rescued.get("patchedRegion") or {}
                    shift = rescued.get("shiftedBy") or {}
                    self.progress.emit(
                        i,
                        STATUS_DONE,
                        f"{at.get('size')}×{at.get('size')} @ "
                        f"({at.get('x')},{at.get('y')}) · quét sâu",
                        str(alt),
                        f"Engine gốc không dò vị trí này: logo {at.get('size')}px ở lề "
                        f"{at.get('marginRight')}/{at.get('marginBottom')}px, không có "
                        f"trong danh mục khổ chuẩn. Tìm ra bằng {at.get('how')}"
                        + (f" (độ khớp {at['score']})" if at.get("score") else "")
                        + f", dịch ảnh {abs(shift.get('dx', 0))}/"
                        f"{abs(shift.get('dy', 0))}px để engine nhận ra, rồi dịch ngược "
                        f"kết quả về. Chỉ vùng {patch.get('w')}×{patch.get('h')}px chứa "
                        f"logo bị thay đổi; phần còn lại giữ nguyên từng pixel. "
                        f"Lưu dạng PNG."
                    )
                    continue

                note = self.explain_skip(src, skip)
                if bogus:
                    note = (f"⚠ Engine gốc báo có watermark ở ({bogus.get('x')},"
                            f"{bogus.get('y')}) nhưng chỉ sửa một mẩu nhỏ không "
                            f"đúng hình logo — đây là báo nhầm, đã loại bỏ kết quả "
                            f"đó để không làm hỏng ảnh. ") + note
                self.progress.emit(
                    i, STATUS_SKIPPED,
                    "Không tìm thấy watermark — giữ nguyên ảnh gốc", "", note,
                )
                continue

            quality = meta.get("qualityStatus") or ""
            pos = meta.get("position") or {}
            bits = []
            if pos:
                bits.append(f"{pos.get('width')}×{pos.get('height')} @ "
                            f"({pos.get('x')},{pos.get('y')})")
            if quality:
                bits.append(quality)
            if meta.get("retryRecommended"):
                bits.append("nên thử lại")
            self.progress.emit(i, STATUS_DONE, " · ".join(bits), str(out), "")

        self.finished_all.emit()


# --------------------------------------------------------------------------
# Widgets
# --------------------------------------------------------------------------


class FileList(QListWidget):
    """List of queued files; accepts drag & drop of files and folders."""

    filesDropped = pyqtSignal(list)

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)
        self.setAlternatingRowColors(True)
        self.setIconSize(QSize(56, 56))
        self.setUniformItemSizes(False)
        self.setWordWrap(True)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def dragEnterEvent(self, event):  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event):  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):  # noqa: N802
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.filesDropped.emit(paths)
            event.acceptProposedAction()


class ImagePane(QLabel):
    """Scales a pixmap to fit, optionally cropping to the bottom-right corner.

    Also draws the box that forced removal will act on, and lets you click to
    move it — guessing margins in a spinbox is no way to aim at something you
    can see.
    """

    picked = pyqtSignal(int, int)   # image coordinates of the clicked point

    def __init__(self, placeholder: str, clickable: bool = False) -> None:
        super().__init__()
        self.placeholder = placeholder
        self._pix: QPixmap | None = None
        self._zoom_corner = False
        self._box: tuple[int, int, int] | None = None   # x, y, size
        self._src: tuple[int, int, int, int] | None = None  # displayed crop
        self._dst: tuple[int, int, int, int] | None = None  # where it landed
        self.clickable = clickable
        if clickable:
            self.setCursor(Qt.CursorShape.CrossCursor)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(220, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setStyleSheet(
            "background:#14161a; border:1px solid #2a2e35; border-radius:8px;"
            "color:#6b7280; font-size:12px;"
        )
        self.setText(placeholder)

    def set_path(self, path: Path | None) -> None:
        if path and path.exists() and path.suffix.lower() in IMAGE_EXTS:
            pix = QPixmap(str(path))
            self._pix = pix if not pix.isNull() else None
        else:
            self._pix = None
        self._render()

    def set_pixmap(self, pix: QPixmap | None) -> None:
        self._pix = pix if pix is not None and not pix.isNull() else None
        self._render()

    def set_zoom_corner(self, on: bool) -> None:
        self._zoom_corner = on
        self._render()

    def set_box(self, box: tuple[int, int, int] | None) -> None:
        self._box = box
        self._render()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._render()

    def mousePressEvent(self, event):  # noqa: N802
        if not self.clickable or self._src is None or self._dst is None:
            return
        sx, sy, sw, sh = self._src
        dx, dy, dw, dh = self._dst
        px, py = event.position().x() - dx, event.position().y() - dy
        if not (0 <= px < dw and 0 <= py < dh) or dw <= 0 or dh <= 0:
            return
        self.picked.emit(int(sx + px * sw / dw), int(sy + py * sh / dh))

    def _render(self) -> None:
        if self._pix is None:
            self.setText(self.placeholder)
            self.setPixmap(QPixmap())
            self._src = self._dst = None
            return

        pix, w, h = self._pix, self._pix.width(), self._pix.height()
        if self._zoom_corner:
            side = max(64, int(min(w, h) * 0.28))
            sx, sy, sw, sh = w - side, h - side, side, side
            pix = pix.copy(sx, sy, sw, sh)
        else:
            sx, sy, sw, sh = 0, 0, w, h
        self._src = (sx, sy, sw, sh)

        scaled = pix.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        if self._box and sw > 0 and sh > 0:
            bx, by, bs = self._box
            k = scaled.width() / sw
            rx, ry = (bx - sx) * k, (by - sy) * k
            painter = QPainter(scaled)
            pen = QPen(QColor("#ff5a4f"))
            pen.setWidth(max(1, round(k * 1.5)) if k < 1 else 2)
            painter.setPen(pen)
            painter.drawRect(round(rx), round(ry), round(bs * k), round(bs * k))
            painter.end()

        self.setText("")
        self.setPixmap(scaled)
        self._dst = ((self.width() - scaled.width()) / 2,
                     (self.height() - scaled.height()) / 2,
                     scaled.width(), scaled.height())


class MainWindow(QMainWindow):
    def __init__(self, node: str) -> None:
        super().__init__()
        self.node = node
        self.jobs: list[Job] = []
        self.worker: Worker | None = None
        self.out_dir: Path | None = None
        self._arr: np.ndarray | None = None
        self._arr_path: Path | None = None

        self.setWindowTitle("Gemini Watermark Remover")
        self.resize(1180, 720)
        self._build_ui()
        self._apply_style()
        self._refresh_buttons()

    # -- UI -----------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)

        # top bar
        top = QHBoxLayout()
        title = QLabel("Gemini Watermark Remover")
        title.setObjectName("title")
        top.addWidget(title)
        top.addStretch(1)

        self.btn_pick = QPushButton("📂  Chọn ảnh…")
        self.btn_pick.clicked.connect(self.pick_files)
        self.btn_folder = QPushButton("🗂  Chọn thư mục…")
        self.btn_folder.clicked.connect(self.pick_folder)
        self.btn_clear = QPushButton("✕  Xóa danh sách")
        self.btn_clear.clicked.connect(self.clear_list)
        for b in (self.btn_pick, self.btn_folder, self.btn_clear):
            top.addWidget(b)
        outer.addLayout(top)

        hint = QLabel("Kéo–thả ảnh hoặc video Gemini vào danh sách bên trái, "
                      "hoặc bấm “Chọn ảnh…”.")
        hint.setObjectName("hint")
        outer.addWidget(hint)

        # main split
        split = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(6)
        self.list = FileList()
        self.list.filesDropped.connect(self.add_paths)
        self.list.currentRowChanged.connect(self.on_select)
        lv.addWidget(self.list, 1)
        self.count_label = QLabel("0 tệp")
        self.count_label.setObjectName("hint")
        lv.addWidget(self.count_label)
        split.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(6)

        panes = QHBoxLayout()
        panes.setSpacing(8)
        before_box = QVBoxLayout()
        before_box.setSpacing(4)
        lbl_b = QLabel("TRƯỚC")
        lbl_b.setObjectName("panelLabel")
        self.pane_before = ImagePane("Chọn một tệp để xem", clickable=True)
        self.pane_before.picked.connect(self.on_pick)
        before_box.addWidget(lbl_b)
        before_box.addWidget(self.pane_before, 1)

        after_box = QVBoxLayout()
        after_box.setSpacing(4)
        lbl_a = QLabel("SAU")
        lbl_a.setObjectName("panelLabel")
        self.pane_after = ImagePane("Chưa xử lý")
        after_box.addWidget(lbl_a)
        after_box.addWidget(self.pane_after, 1)

        panes.addLayout(before_box, 1)
        panes.addLayout(after_box, 1)
        rv.addLayout(panes, 1)

        self.chk_zoom = QCheckBox("Phóng to góc dưới–phải (nơi có watermark)")
        self.chk_zoom.toggled.connect(self.pane_before.set_zoom_corner)
        self.chk_zoom.toggled.connect(self.pane_after.set_zoom_corner)
        self.chk_zoom.setChecked(True)
        rv.addWidget(self.chk_zoom)

        self.detail_label = QLabel("")
        self.detail_label.setObjectName("hint")
        self.detail_label.setWordWrap(True)
        self.detail_label.setMinimumHeight(72)
        self.detail_label.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.detail_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        rv.addWidget(self.detail_label)

        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 5)
        outer.addWidget(split, 1)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setObjectName("sep")
        outer.addWidget(line)

        # output row
        outrow = QHBoxLayout()
        self.chk_same_dir = QCheckBox("Lưu cùng thư mục ảnh gốc")
        self.chk_same_dir.setChecked(True)
        self.chk_same_dir.toggled.connect(self._refresh_buttons)
        outrow.addWidget(self.chk_same_dir)
        self.btn_out = QPushButton("Thư mục lưu…")
        self.btn_out.clicked.connect(self.pick_out_dir)
        outrow.addWidget(self.btn_out)
        self.out_label = QLabel("")
        self.out_label.setObjectName("hint")
        outrow.addWidget(self.out_label, 1)
        self.chk_force = QCheckBox("XOÁ LUÔN tại lề")
        self.chk_force.setChecked(True)   # default: never hunt for the logo
        self.chk_force.setToolTip(
            "Bỏ qua mọi bước dò và kiểm định — xoá thẳng ở vị trí bạn chỉ định. "
            "Dùng khi biết chắc watermark nằm ở đâu và bộ dò cứ báo không thấy."
        )
        self.chk_force.toggled.connect(self._refresh_buttons)
        self.chk_force.toggled.connect(self._sync_box)
        outrow.addWidget(self.chk_force)

        self.spin_margin = QSpinBox()
        self.spin_margin.setRange(0, 512)
        self.spin_margin.setValue(73)
        self.spin_margin.setSuffix(" px")
        self.spin_margin.setToolTip("Khoảng cách từ logo tới mép PHẢI")
        self.spin_margin.valueChanged.connect(self._sync_box)
        outrow.addWidget(self.spin_margin)

        self.spin_margin_b = QSpinBox()
        self.spin_margin_b.setRange(0, 512)
        self.spin_margin_b.setValue(73)
        self.spin_margin_b.setSuffix(" px")
        self.spin_margin_b.setToolTip("Khoảng cách từ logo tới mép DƯỚI")
        self.spin_margin_b.valueChanged.connect(self._sync_box)
        outrow.addWidget(self.spin_margin_b)

        self.combo_size = QComboBox()
        for s_ in (36, 48, 96):
            self.combo_size.addItem(f"logo {s_}px", s_)
        self.combo_size.setCurrentIndex(1)
        self.combo_size.currentIndexChanged.connect(self._sync_box)
        outrow.addWidget(self.combo_size)

        self.lbl_gain = QLabel("α 0.60")
        self.lbl_gain.setMinimumWidth(52)
        outrow.addWidget(self.lbl_gain)

        self.slider_gain = QSlider(Qt.Orientation.Horizontal)
        self.slider_gain.setRange(5, 120)          # α 0.05 … 1.20
        self.slider_gain.setValue(60)
        self.slider_gain.setMinimumWidth(130)
        self.slider_gain.setToolTip("Độ đậm watermark — kéo và xem khung SAU đổi theo")
        self.slider_gain.valueChanged.connect(self._on_gain_changed)
        outrow.addWidget(self.slider_gain)

        self.btn_auto_gain = QPushButton("α tự chọn")
        self.btn_auto_gain.setToolTip("Tính mức α làm mất dấu viền logo rõ nhất")
        self.btn_auto_gain.clicked.connect(self.auto_gain)
        outrow.addWidget(self.btn_auto_gain)

        self.chk_deep = QCheckBox("Quét sâu khi không tìm thấy")
        self.chk_deep.setChecked(True)
        self.chk_deep.setToolTip(
            "Nếu engine gốc không thấy watermark, tự dò logo bằng đối sánh mẫu và "
            "xử lý cả những vị trí không có trong danh mục khổ chuẩn. Chậm hơn vài giây."
        )
        outrow.addWidget(self.chk_deep)
        self.chk_low_conf = QCheckBox("Cho phép khớp độ tin cậy thấp")
        self.chk_low_conf.setToolTip(
            "Vẫn xóa khi bộ dò không chắc chắn — dễ để lại vết hơn."
        )
        outrow.addWidget(self.chk_low_conf)
        outer.addLayout(outrow)

        # action row
        actions = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.setFormat("%v / %m")
        self.progress.setValue(0)
        actions.addWidget(self.progress, 1)

        self.btn_open = QPushButton("Mở thư mục kết quả")
        self.btn_open.clicked.connect(self.open_result_dir)
        actions.addWidget(self.btn_open)

        self.btn_run = QPushButton("▶  Xóa watermark")
        self.btn_run.setObjectName("primary")
        self.btn_run.clicked.connect(self.start)
        actions.addWidget(self.btn_run)
        outer.addLayout(actions)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget { background:#0f1115; color:#e6e8eb;
                font-family:'Segoe UI', sans-serif; font-size:13px; }
            #title { font-size:18px; font-weight:600; }
            #hint { color:#8b919b; font-size:12px; }
            #panelLabel { color:#8b919b; font-size:11px; letter-spacing:1px; }
            #sep { color:#22262d; }
            QPushButton { background:#1b1f27; border:1px solid #2a2e35;
                padding:7px 14px; border-radius:7px; }
            QPushButton:hover { background:#232833; }
            QPushButton:disabled { color:#585f6b; border-color:#20242b; }
            QPushButton#primary { background:#2f6bff; border-color:#2f6bff;
                font-weight:600; }
            QPushButton#primary:hover { background:#4079ff; }
            QPushButton#primary:disabled { background:#232833; border-color:#2a2e35; }
            QListWidget { background:#14161a; border:1px solid #2a2e35;
                border-radius:8px; padding:4px; }
            QListWidget::item { padding:6px; border-radius:6px; }
            QListWidget::item:selected { background:#232d45; }
            QProgressBar { background:#14161a; border:1px solid #2a2e35;
                border-radius:7px; height:30px; }
            QProgressBar::chunk { background:#2f6bff; border-radius:6px; }
            QCheckBox { color:#c6cad1; }
            QSplitter::handle { background:#0f1115; }
            """
        )

    # -- file management ----------------------------------------------------

    def pick_files(self) -> None:
        pattern = " ".join(f"*{e}" for e in sorted(ALL_EXTS))
        files, _ = QFileDialog.getOpenFileNames(
            self, "Chọn ảnh / video Gemini", "", f"Ảnh & video ({pattern});;Tất cả (*.*)"
        )
        if files:
            self.add_paths([Path(f) for f in files])

    def pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục chứa ảnh")
        if folder:
            self.add_paths([Path(folder)])

    def add_paths(self, paths: list[Path]) -> None:
        existing = {j.src.resolve() for j in self.jobs}
        added = 0
        for p in paths:
            candidates: list[Path]
            if p.is_dir():
                candidates = sorted(
                    c for c in p.iterdir()
                    if c.is_file() and c.suffix.lower() in ALL_EXTS
                )
            else:
                candidates = [p] if p.suffix.lower() in ALL_EXTS else []
            for c in candidates:
                if c.resolve() in existing:
                    continue
                existing.add(c.resolve())
                self.jobs.append(Job(src=c))
                added += 1
        if added:
            self.rebuild_list()
            if self.list.currentRow() < 0:
                self.list.setCurrentRow(0)
        self._refresh_buttons()

    def clear_list(self) -> None:
        self.jobs.clear()
        self.list.clear()
        self.pane_before.set_path(None)
        self.pane_after.set_path(None)
        self.detail_label.setText("")
        self.progress.setValue(0)
        self.progress.setMaximum(1)
        self._refresh_buttons()

    def rebuild_list(self) -> None:
        row = self.list.currentRow()
        self.list.blockSignals(True)
        self.list.clear()
        for job in self.jobs:
            item = QListWidgetItem(f"{job.src.name}\n{STATUS_LABEL[job.status]}"
                                   + (f" — {job.detail}" if job.detail else ""))
            item.setForeground(QColor(STATUS_COLOR[job.status]))
            if job.src.suffix.lower() in IMAGE_EXTS:
                thumb = QPixmap(str(job.src))
                if not thumb.isNull():
                    item.setIcon(QIcon(thumb.scaled(
                        56, 56,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)))
            item.setToolTip(job.hint or str(job.src))
            self.list.addItem(item)
        self.list.blockSignals(False)
        if 0 <= row < self.list.count():
            self.list.setCurrentRow(row)
        self.count_label.setText(f"{len(self.jobs)} tệp")

    def update_row(self, index: int) -> None:
        job = self.jobs[index]
        item = self.list.item(index)
        if item is None:
            return
        item.setText(f"{job.src.name}\n{STATUS_LABEL[job.status]}"
                     + (f" — {job.detail}" if job.detail else ""))
        item.setForeground(QColor(STATUS_COLOR[job.status]))

    def on_select(self, row: int) -> None:
        if not (0 <= row < len(self.jobs)):
            return
        job = self.jobs[row]
        self.pane_before.set_path(job.src)
        self.pane_after.set_path(job.out)
        parts = [str(job.src)]
        if job.src.suffix.lower() in VIDEO_EXTS:
            parts.append("video, xem trước không khả dụng")
        if job.detail:
            parts.append(job.detail)
        text = "  —  ".join(parts)
        if job.hint:
            text += f"\n\n{job.hint}"
        self.detail_label.setText(text)
        self._sync_box()

    # -- forced box ---------------------------------------------------------

    def current_image_size(self) -> tuple[int, int] | None:
        row = self.list.currentRow()
        if not (0 <= row < len(self.jobs)):
            return None
        pix = QPixmap(str(self.jobs[row].src))
        return None if pix.isNull() else (pix.width(), pix.height())

    def _on_gain_changed(self, value: int) -> None:
        self.lbl_gain.setText(f"α {value / 100.0:.2f}")
        self._sync_box()

    def source_array(self) -> np.ndarray | None:
        """Pixels of the selected file, cached so the slider stays responsive."""
        row = self.list.currentRow()
        if not (0 <= row < len(self.jobs)):
            return None
        src = self.jobs[row].src
        if src.suffix.lower() not in IMAGE_EXTS:
            return None
        if self._arr_path != src:
            try:
                self._arr = np.asarray(Image.open(src).convert("RGB"), dtype=np.float64)
                self._arr_path = src
            except (OSError, ValueError):
                self._arr, self._arr_path = None, None
        return self._arr

    def auto_gain(self) -> None:
        arr = self.source_array()
        if arr is None:
            return
        size = self.combo_size.currentData() or 48
        try:
            _, gain, residual = forced.apply_to_array(
                arr, self.spin_margin.value(), self.spin_margin_b.value(), size, None)
        except ValueError as exc:
            self.detail_label.setText(str(exc))
            return
        self.slider_gain.setValue(int(round(gain * 100)))
        self.detail_label.setText(
            f"α tự chọn = {gain:.2f} (tương quan viền còn lại {residual:.4f}). "
            f"Kéo thanh trượt để tinh chỉnh — khung SAU đổi theo ngay."
        )

    def _sync_box(self) -> None:
        """Draw the target box and render the result live in the SAU pane."""
        size = self.combo_size.currentData() or 48
        dims = self.current_image_size()
        if not self.chk_force.isChecked() or dims is None:
            self.pane_before.set_box(None)
            self.pane_after.set_box(None)
            return
        width, height = dims
        box = (width - self.spin_margin.value() - size,
               height - self.spin_margin_b.value() - size, size)
        self.pane_before.set_box(box)
        self.pane_after.set_box(None)   # keep the result clean to judge

        row = self.list.currentRow()
        if 0 <= row < len(self.jobs) and self.jobs[row].out:
            return                      # a real result exists; show that instead
        arr = self.source_array()
        if arr is None:
            return
        try:
            out, _, _ = forced.apply_to_array(
                arr, self.spin_margin.value(), self.spin_margin_b.value(),
                size, self.slider_gain.value() / 100.0)
        except ValueError:
            return
        buf = np.ascontiguousarray(np.rint(out).astype(np.uint8))
        h, w, _ = buf.shape
        image = QImage(buf.data, w, h, 3 * w, QImage.Format.Format_RGB888)
        self.pane_after.set_pixmap(QPixmap.fromImage(image.copy()))

    def on_pick(self, ix: int, iy: int) -> None:
        """Clicked point becomes the centre of the removal box."""
        dims = self.current_image_size()
        if dims is None:
            return
        width, height = dims
        size = self.combo_size.currentData() or 48
        x = min(max(ix - size // 2, 0), width - size)
        y = min(max(iy - size // 2, 0), height - size)
        for spin, value in ((self.spin_margin, width - x - size),
                            (self.spin_margin_b, height - y - size)):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)
        self._sync_box()
        self.detail_label.setText(
            f"Đã đặt ô xoá tại ({x},{y}) cỡ {size}px — lề phải "
            f"{width - x - size}px, lề dưới {height - y - size}px. "
            f"Bấm tiếp lên ảnh để chỉnh, rồi bấm “Xoá watermark”."
        )

    # -- output -------------------------------------------------------------

    def pick_out_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục lưu kết quả")
        if folder:
            self.out_dir = Path(folder)
            self.chk_same_dir.setChecked(False)
            self._refresh_buttons()

    def open_result_dir(self) -> None:
        target = self.out_dir
        if target is None:
            done = [j for j in self.jobs if j.out]
            target = done[-1].out.parent if done else (
                self.jobs[0].src.parent if self.jobs else None
            )
        if target and Path(target).exists():
            os.startfile(str(target))  # noqa: S606  (Windows only)

    def _refresh_buttons(self) -> None:
        same = self.chk_same_dir.isChecked()
        self.btn_out.setEnabled(not same)
        if same:
            self.out_label.setText("→ lưu cạnh ảnh gốc, thêm hậu tố “_clean”")
        else:
            self.out_label.setText(
                f"→ {self.out_dir}" if self.out_dir else "→ chưa chọn thư mục"
            )
        forcing = self.chk_force.isChecked()
        for wdg in (self.spin_margin, self.spin_margin_b, self.combo_size,
                    self.slider_gain, self.btn_auto_gain, self.lbl_gain):
            wdg.setEnabled(forcing)
        self.chk_deep.setEnabled(not forcing)
        self.chk_low_conf.setEnabled(not forcing)
        running = self.worker is not None and self.worker.isRunning()
        can_run = bool(self.jobs) and not running and (same or self.out_dir is not None)
        self.btn_run.setEnabled(can_run)
        for b in (self.btn_pick, self.btn_folder, self.btn_clear):
            b.setEnabled(not running)

    # -- processing ---------------------------------------------------------

    def start(self) -> None:
        if not CLI_PATH.exists():
            QMessageBox.critical(
                self, "Thiếu backend",
                f"Không tìm thấy CLI tại:\n{CLI_PATH}\n\n"
                f"Chạy lại: npm install --prefix \"{BACKEND_DIR}\"",
            )
            return

        tasks: list[tuple[int, Path]] = []
        for i, j in enumerate(self.jobs):
            if j.status == STATUS_DONE:
                continue
            j.status = STATUS_PENDING
            j.detail = ""
            j.hint = ""
            j.out = None
            tasks.append((i, j.src))
        if not tasks:
            self.detail_label.setText("Tất cả tệp đã được xử lý.")
            return
        self.rebuild_list()

        self.progress.setMaximum(len(self.jobs))
        self.progress.setValue(sum(1 for j in self.jobs if j.status == STATUS_DONE))

        self.worker = Worker(
            node=self.node,
            tasks=tasks,
            out_dir=None if self.chk_same_dir.isChecked() else self.out_dir,
            allow_low_confidence=self.chk_low_conf.isChecked(),
            suffix="_clean",
            deep_scan=self.chk_deep.isChecked(),
            force={
                "margin_right": self.spin_margin.value(),
                "margin_bottom": self.spin_margin_b.value(),
                "size": self.combo_size.currentData(),
                "gain": self.slider_gain.value() / 100.0,
            } if self.chk_force.isChecked() else None,
        )
        self.worker.progress.connect(self.on_progress)
        self.worker.finished_all.connect(self.on_finished)
        self.worker.start()
        self._refresh_buttons()

    def on_progress(self, index: int, status: str, detail: str, out_path: str,
                    hint: str) -> None:
        job = self.jobs[index]
        job.status = status
        job.detail = detail
        job.hint = hint
        job.out = Path(out_path) if out_path else None
        self.update_row(index)
        if status != STATUS_RUNNING:
            self.progress.setValue(
                sum(1 for j in self.jobs
                    if j.status in (STATUS_DONE, STATUS_SKIPPED, STATUS_ERROR))
            )
        if index == self.list.currentRow():
            self.on_select(index)

    def on_finished(self) -> None:
        self.worker = None
        self._refresh_buttons()
        ok = sum(1 for j in self.jobs if j.status == STATUS_DONE)
        skipped = sum(1 for j in self.jobs if j.status == STATUS_SKIPPED)
        bad = sum(1 for j in self.jobs if j.status == STATUS_ERROR)
        self.detail_label.setText(
            f"Hoàn tất — {ok} xong, {skipped} bỏ qua, {bad} lỗi."
        )

    def closeEvent(self, event):  # noqa: N802
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(3000)
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Gemini Watermark Remover")

    node = find_node()
    if node is None:
        QMessageBox.critical(
            None, "Thiếu Node.js",
            "Không tìm thấy Node.js. Cài từ https://nodejs.org rồi mở lại ứng dụng.",
        )
        return 1
    if not CLI_PATH.exists():
        QMessageBox.critical(
            None, "Thiếu backend",
            f"Chưa cài gói xử lý.\nChạy:\n  npm install --prefix \"{BACKEND_DIR}\"",
        )
        return 1

    win = MainWindow(node)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
