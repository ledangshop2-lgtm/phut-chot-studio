"""Per-block parameter editor dialog (§4 edit a step)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QCompleter, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QPushButton, QSpinBox, QTextEdit, QVBoxLayout, QWidget,
)

from app.core.models import Block, profile_roles_text
from app.core.block_schema import BLOCK_LABELS, HINTS, SCHEMAS
# Lớp đè của node Ghép video có mười bốn ô nhưng không hiện thành mười bốn
# dòng: chúng nằm sau một nút, căn chỉnh bằng chuột trên khung mẫu. Danh sách
# khoá do chính file node giữ, không phải chép lại ở đây.
from app.nodes.edit import OVERLAY_KEYS


def build_profile_combo(profiles, current) -> QComboBox:
    """Ô chọn profile GPM, gõ để lọc theo TÊN hoặc NHÓM.

    Mỗi node Đăng YouTube trỏ vào một profile riêng (mỗi profile là một kênh),
    nên đây là chỗ quyết định video lên kênh nào. Giá trị lưu lại là id của
    profile để đổi tên profile không làm hỏng workflow đã lưu; giá trị cũ dạng
    tên vẫn dùng được vì hàng đợi tra cả tên lẫn id.

    Ô này dùng ở hai chỗ: bảng tham số của node, và cửa sổ hàng đợi đăng khi
    đổi kênh cho một việc ĐÃ lên lịch. Cùng một danh sách, cùng một cách gõ tìm.
    """
    combo = QComboBox()
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.NoInsert)
    combo.addItem("(chưa chọn)", "")
    current = str(current or "").strip()
    for profile in profiles:
        group = profile.group_name or "không nhóm"
        combo.addItem(
            f"{profile.name} — {group} ({profile_roles_text(profile.roles)})",
            profile.id)
    index = combo.findData(current)
    if index < 0 and current:
        # Giá trị cũ lưu theo tên, hoặc profile đã bị xoá khỏi danh sách.
        index = next((i for i in range(combo.count())
                      if combo.itemText(i).split(" — ")[0] == current), -1)
        if index < 0:
            combo.addItem(f"{current} (không thấy trong danh sách)", current)
            index = combo.count() - 1
    combo.setCurrentIndex(max(0, index))
    completer = QCompleter([combo.itemText(i) for i in range(combo.count())], combo)
    completer.setCaseSensitivity(Qt.CaseInsensitive)
    completer.setFilterMode(Qt.MatchContains)     # gõ "Flow" hoặc "Youtube"
    combo.setCompleter(completer)
    return combo


def profile_choice_of(combo: QComboBox) -> str:
    """Giá trị người dùng chọn trong ô profile: id nếu chọn trong danh sách."""
    chosen = combo.currentData()
    if not chosen:
        typed = combo.currentText().strip()
        index = combo.findText(typed)
        chosen = (combo.itemData(index) if index >= 0
                  else typed.split(" — ")[0])
    return chosen or ""


class BlockParamsDialog(QDialog):
    def __init__(self, block: Block, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.block = block
        self.setWindowTitle(f"Cấu hình: {BLOCK_LABELS.get(block.type, block.type.value)}")
        self.setMinimumWidth(460)
        self._widgets: dict[str, object] = {}

        root = QVBoxLayout(self)
        hint = HINTS.get(block.type)
        if hint:
            note = QLabel(hint)
            note.setWordWrap(True)
            note.setStyleSheet("color:#93c5fd;")
            root.addWidget(note)
        form = QFormLayout()
        root.addLayout(form)
        schema = SCHEMAS.get(block.type, [])
        if not schema:
            form.addRow(QTextEdit("Khối này chưa có tham số cấu hình."))
        has_overlay = any(key in OVERLAY_KEYS for key, *_rest in schema)
        for key, label, kind, default, options in schema:
            if key in OVERLAY_KEYS:
                continue
            val = block.params.get(key, default)
            w = self._make_widget(kind, val, options)
            self._widgets[key] = (w, kind)
            form.addRow(label, w)
        if has_overlay:
            form.addRow("Lớp đè logo/video", self._build_overlay_row())

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    # -- lớp đè ------------------------------------------------------------
    def _build_overlay_row(self) -> QWidget:
        """Một nút mở khung căn chỉnh, kèm một dòng tóm tắt đang đặt thế nào."""
        self._overlay_values: dict | None = None
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        button = QPushButton("Mở khung căn chỉnh…")
        button.setToolTip(
            "Kéo thả logo trên khung mẫu để đặt chỗ, kéo 4 góc để thu phóng, "
            "và bật xoá phông xanh — thay cho việc gõ từng con số.")
        button.clicked.connect(self._open_overlay_editor)
        self._overlay_summary = QLabel()
        self._overlay_summary.setWordWrap(True)
        self._overlay_summary.setStyleSheet("color:#94a3b8;")
        lay.addWidget(button)
        lay.addWidget(self._overlay_summary)
        self._refresh_overlay_summary(self.block.params)
        return container

    def _overlay_state(self) -> dict:
        """Giá trị đang hiệu lực: bản vừa chỉnh nếu có, không thì bản đã lưu."""
        if getattr(self, "_overlay_values", None):
            return {**self.block.params, **self._overlay_values}
        return dict(self.block.params)

    def _refresh_overlay_summary(self, values: dict) -> None:
        path = str(values.get("overlay_path") or "").strip()
        if not path:
            self._overlay_summary.setText("Chưa chèn gì — bỏ qua hẳn khi render.")
            return
        import pathlib
        parts = [pathlib.Path(path).name,
                 str(values.get("overlay_position") or "Dưới phải"),
                 f"rộng {float(values.get('overlay_width_percent') or 12):g}%"]
        if values.get("overlay_chroma"):
            parts.append(f"xoá phông {values.get('overlay_chroma_color') or 'green'}")
        opacity = float(values.get("overlay_opacity") or 1.0)
        if opacity < 1.0:
            parts.append(f"mờ {opacity:g}")
        self._overlay_summary.setText(" · ".join(parts))

    def _open_overlay_editor(self) -> None:
        from .overlay_editor import OverlayEditorDialog
        dialog = OverlayEditorDialog(self._overlay_state(), self)
        if dialog.exec() != QDialog.Accepted:
            return
        self._overlay_values = dialog.values()
        self._refresh_overlay_summary(self._overlay_values)

    def _make_widget(self, kind, val, options):
        if kind == "multiline":
            w = QTextEdit()
            w.setPlainText(str(val or ""))
            w.setMinimumHeight(120)
            return w
        if kind == "int":
            w = QSpinBox()
            w.setRange(0, 1_000_000)
            w.setValue(int(val or 0))
            return w
        if kind == "float":
            w = QDoubleSpinBox()
            w.setRange(0.0, 1000.0)
            w.setDecimals(2)
            w.setSingleStep(0.1)
            w.setValue(float(val or 0.0))
            return w
        if kind == "voice":
            return self._make_voice_widget(val)
        if kind == "profile":
            return self._make_profile_widget(val)
        if kind == "files":
            container = QWidget()
            lay = QVBoxLayout(container)
            lay.setContentsMargins(0, 0, 0, 0)
            listing = QListWidget()
            listing.setMaximumHeight(96)
            for path in (val or []):
                listing.addItem(str(path))
            row = QHBoxLayout()
            add = QPushButton("Thêm tệp…")
            remove = QPushButton("Xóa")
            add.clicked.connect(lambda: self._add_files(listing))
            remove.clicked.connect(lambda: self._remove_selected(listing))
            row.addWidget(add)
            row.addWidget(remove)
            row.addStretch(1)
            lay.addWidget(listing)
            lay.addLayout(row)
            container._list = listing  # type: ignore[attr-defined]
            return container
        if kind == "bool":
            w = QCheckBox()
            w.setChecked(bool(val))
            return w
        if kind == "choice":
            w = QComboBox()
            w.addItems(options or [])
            if val in (options or []):
                w.setCurrentText(str(val))
            return w
        if kind in ("file", "folder"):
            container = QWidget()
            lay = QHBoxLayout(container)
            lay.setContentsMargins(0, 0, 0, 0)
            edit = QLineEdit(str(val or ""))
            browse = QPushButton("...")
            browse.setFixedWidth(36)
            browse.clicked.connect(lambda: self._browse(edit, kind))
            lay.addWidget(edit)
            lay.addWidget(browse)
            container._edit = edit  # type: ignore[attr-defined]
            return container
        w = QLineEdit(str(val or ""))
        return w

    def _make_voice_widget(self, val):
        """Editable, type-to-filter voice picker fed from the VOICE manifest.

        Empty selection = rely on auto language detection. Falls back to a plain
        text id field when the manifest cannot be read."""
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.NoInsert)
        combo.setToolTip(
            "★ = giọng yêu thích. Đánh dấu ★ hay clone thêm giọng ở "
            "Cài đặt → Voice → Thư viện giọng.")
        combo.addItem("(theo ngôn ngữ — tự chọn giọng yêu thích)", "")
        voices = self._load_voice_catalog()
        favorites = set(self._voice_favorites)
        for voice in voices:
            vid = str(voice.get("id") or "")
            star = "★ " if vid in favorites else ""
            label = (f"{star}{voice.get('name') or vid} — "
                     f"{voice.get('locale') or voice.get('lang') or ''} ({vid})")
            combo.addItem(label, vid)
        index = combo.findData(str(val or ""))
        combo.setCurrentIndex(index if index >= 0 else 0)
        if voices:
            completer = QCompleter([combo.itemText(i) for i in range(combo.count())], combo)
            completer.setCaseSensitivity(Qt.CaseInsensitive)
            completer.setFilterMode(Qt.MatchContains)
            combo.setCompleter(completer)
        return combo

    def _make_profile_widget(self, val):
        return build_profile_combo(self._load_profiles(), val)

    def _load_profiles(self):
        if getattr(self, "_profile_cache", None) is not None:
            return self._profile_cache
        self._profile_cache = []
        try:
            from app.core.config import load_config
            from app.core.db import Database
            profiles = Database(load_config().db_path).list_profiles()
            self._profile_cache = sorted(
                profiles, key=lambda p: ((p.group_name or "").lower(),
                                         (p.name or "").lower()))
        except Exception:  # noqa: BLE001
            pass
        return self._profile_cache

    def _load_voice_catalog(self):
        """Read voices.json + favorites.json from the configured VOICE project."""
        if getattr(self, "_voice_catalog", None) is not None:
            return self._voice_catalog
        self._voice_catalog = []
        self._voice_favorites = []
        try:
            import json
            import pathlib
            from app.core.config import load_config
            base = pathlib.Path(load_config().voice.project_dir)
            manifest = base / "voices" / "voices.json"
            if manifest.is_file():
                data = json.loads(manifest.read_text(encoding="utf-8"))
                self._voice_catalog = data if isinstance(data, list) else list(
                    data.get("voices", []))
            fav = base / "favorites.json"
            if fav.is_file():
                favdata = json.loads(fav.read_text(encoding="utf-8"))
                self._voice_favorites = [str(x) for x in favdata] if isinstance(
                    favdata, list) else []
        except Exception:  # noqa: BLE001
            pass
        return self._voice_catalog

    def _add_files(self, listing: QListWidget) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Chọn tệp đính kèm cho GPT",
            "", "Tệp thường dùng (*.txt *.md *.pdf *.png *.jpg *.jpeg *.csv *.json "
            "*.docx *.xlsx);;Tất cả (*.*)")
        for path in files:
            listing.addItem(path)

    @staticmethod
    def _remove_selected(listing: QListWidget) -> None:
        for item in listing.selectedItems():
            listing.takeItem(listing.row(item))

    def _browse(self, edit: QLineEdit, kind: str) -> None:
        if kind == "folder":
            path = QFileDialog.getExistingDirectory(self, "Chọn thư mục")
        else:
            path, _ = QFileDialog.getOpenFileName(self, "Chọn tệp")
        if path:
            edit.setText(path)

    def accept(self) -> None:
        if getattr(self, "_overlay_values", None):
            self.block.params.update(self._overlay_values)
        for key, (w, kind) in self._widgets.items():
            if kind == "multiline":
                self.block.params[key] = w.toPlainText()
            elif kind == "int":
                self.block.params[key] = w.value()
            elif kind == "float":
                self.block.params[key] = w.value()
            elif kind == "voice":
                # store the selected voice id (or "" = auto by language)
                self.block.params[key] = w.currentData() or ""
            elif kind == "profile":
                # Chọn trong danh sách -> lưu id; gõ tay -> lưu nguyên chữ đã gõ
                # (hàng đợi tra được cả hai).
                self.block.params[key] = profile_choice_of(w)
            elif kind == "files":
                listing = w._list  # type: ignore[attr-defined]
                self.block.params[key] = [
                    listing.item(i).text() for i in range(listing.count())]
            elif kind == "bool":
                self.block.params[key] = w.isChecked()
            elif kind == "choice":
                self.block.params[key] = w.currentText()
            elif kind in ("file", "folder"):
                self.block.params[key] = w._edit.text()  # type: ignore[attr-defined]
            else:
                self.block.params[key] = w.text()
        super().accept()
