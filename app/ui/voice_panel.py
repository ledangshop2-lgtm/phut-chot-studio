"""Tab "Voice" trong cửa sổ Cài đặt: cầu nối VOICE, thư viện giọng, clone.

Trước đây node Voice có đủ tham số trên chính nó (số bước, tốc độ, giọng cố
định…) nhưng **hai thứ quyết định nhất lại không có chỗ nào để sửa trong PHÚT
CHÓT**:

* ⭐ **Giọng yêu thích** — chế độ ``auto`` của node Voice chọn giọng theo
  ``favorites.json``: yêu thích đúng locale trước, rồi yêu thích cùng ngôn ngữ,
  cuối cùng mới tới thư viện. Ô chọn giọng trong node đã vẽ dấu ★ từ file đó
  nhưng chỉ ĐỌC — muốn đổi thì phải mở app VOICE riêng.
* 🎙️ **Clone giọng** — ``import_user_voice_clone.py`` nằm sẵn trong dự án
  VOICE, chạy được bằng dòng lệnh, nhưng không có nút nào gọi nó.

Tab này đưa cả hai vào đúng chỗ người dùng đang tìm, và ghi thẳng vào file của
VOICE qua :mod:`app.core.voice_store` để hai bên không bao giờ lệch nhau.
"""
from __future__ import annotations

import pathlib

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
    QPushButton, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from app.core import voice_store

# Locale hay dùng nhất khi clone. Ô vẫn gõ tay được — danh sách chỉ để đỡ phải
# nhớ mã, vì gõ sai locale là giọng không bao giờ được chế độ auto chọn tới.
COMMON_LOCALES = [
    "vi-VN", "en-US", "en-GB", "ja-JP", "ko-KR", "zh-CN", "th-TH", "id-ID",
    "fr-FR", "de-DE", "es-ES", "pt-BR", "ru-RU", "hi-IN", "ar-SA",
]

CLONE_HELP = (
    "Cắt 3–15 giây giọng mẫu từ một file âm thanh, chuẩn hoá âm lượng rồi tạo "
    "hồ sơ giọng <code>.pt</code> bằng chính GPU của VOICE. Cần "
    "<b>ffmpeg</b> trên PATH và <code>.venv</code> của VOICE đã cài xong.<br>"
    "<b>Văn bản mẫu phải khớp từng chữ</b> với đoạn vừa cắt — sai lời là giọng "
    "clone ra méo."
)


def _voice_label(voice: dict) -> str:
    vid = str(voice.get("id") or "")
    locale = str(voice.get("locale") or voice.get("lang") or "")
    return f"{voice.get('name') or vid} — {locale} ({vid})"


class VoiceTab(QWidget):
    """Toàn bộ phần Voice: cầu nối, phụ đề, thư viện giọng, clone.

    Cửa sổ Cài đặt chỉ cần gọi :meth:`apply_to` lúc bấm Lưu; mọi thứ ghi vào
    file của VOICE (yêu thích) đã ghi ngay tại chỗ khi người dùng bấm.
    """

    # (đường dẫn cấu hình, nhãn, kiểu, lựa chọn)
    BRIDGE = [
        ("voice.python", "Python của VOICE", "text", None),
        ("voice.script", "Script CLI", "text", None),
        ("voice.model", "Model TTS", "text", None),
        ("voice.device", "Thiết bị", "choice", ["cuda:0", "cuda:1", "cpu"]),
        ("voice.dtype", "Kiểu số", "choice", ["float16", "float32", "bfloat16"]),
    ]
    SRT = [
        ("voice.srt_enabled", "Tạo phụ đề SRT mặc định", "bool", None),
        ("voice.srt_model", "Model Whisper (Groq)", "text", None),
        ("voice.words_per_cue", "Số từ mỗi cue", "int", None),
        ("voice.srt_workers", "Số luồng gọi Groq", "int", None),
    ]

    def __init__(self, cfg, parent=None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self._refs: dict[str, tuple] = {}
        self._favorites: set[str] = set(voice_store.favorites(cfg))

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        inner = QTabWidget()
        inner.addTab(self._bridge_tab(), "Kết nối VOICE")
        inner.addTab(self._library_tab(), "Thư viện giọng ⭐")
        inner.addTab(self._clone_tab(), "Giọng clone 🎙️")
        root.addWidget(inner)

    # -- tab 1: cầu nối ------------------------------------------------------
    def _bridge_tab(self) -> QWidget:
        w = QWidget()
        root = QVBoxLayout(w)

        note = QLabel(
            "Node Voice không tự chạy TTS: nó gọi <code>voice_cli.py</code> "
            "trong dự án VOICE bằng <code>.venv</code> riêng của dự án đó, nên "
            "PHÚT CHÓT không phải kéo theo torch/CUDA.")
        note.setWordWrap(True)
        note.setTextFormat(Qt.RichText)
        note.setObjectName("Dim")
        root.addWidget(note)

        box = QGroupBox("Dự án VOICE")
        form = QFormLayout(box)
        # Nhãn dài rơi xuống dòng riêng thay vì đẩy cột ô nhập ra ngoài.
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self._project_dir = QLineEdit(self.cfg.voice.project_dir)
        browse = QPushButton("…")
        browse.setFixedWidth(36)
        browse.clicked.connect(self._pick_project_dir)
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(self._project_dir)
        line.addWidget(browse)
        form.addRow("Thư mục dự án", row)
        for path, label, kind, options in self.BRIDGE:
            widget = self._make(kind, self._get(path), options)
            self._refs[path] = (widget, kind)
            form.addRow(label, widget)
        self._dry_run = QCheckBox("Chạy thử — không đụng GPU")
        self._dry_run.setToolTip(
            "Ghi ra mp3/srt giả để kiểm tra sơ đồ node chạy đúng thứ tự chưa, "
            "không nạp model và không tốn GPU.")
        self._dry_run.setChecked(bool(self.cfg.voice.dry_run))
        form.addRow("", self._dry_run)
        root.addWidget(box)

        srt_box = QGroupBox("Phụ đề SRT — mặc định cho node Voice")
        srt_box.setToolTip(
            "Node Voice có ô riêng cho 'Tạo phụ đề SRT' và 'Số từ mỗi cue'; "
            "những giá trị ở đây là mặc định khi node chưa đặt gì.")
        srt_form = QFormLayout(srt_box)
        srt_form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        for path, label, kind, options in self.SRT:
            widget = self._make(kind, self._get(path), options)
            self._refs[path] = (widget, kind)
            srt_form.addRow(label, widget)
        root.addWidget(srt_box)

        self._bridge_status = QLabel()
        self._bridge_status.setWordWrap(True)
        root.addWidget(self._bridge_status)
        check = QPushButton("⟳ Kiểm tra dự án VOICE")
        check.clicked.connect(self._check_bridge)
        root.addWidget(check, 0, Qt.AlignLeft)
        root.addStretch(1)

        self._check_bridge()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(w)
        return scroll

    def _pick_project_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Chọn thư mục dự án VOICE", self._project_dir.text())
        if path:
            self._project_dir.setText(path)
            self._check_bridge()

    def _probe(self):
        """Bản sao cấu hình mang đường dẫn ĐANG GÕ, để mọi nút kiểm tra nói về
        thứ người dùng vừa sửa chứ không phải thứ đã lưu lần trước."""
        probe = self.cfg.model_copy(deep=True)
        probe.voice.project_dir = self._project_dir.text().strip() or probe.voice.project_dir
        widget, _ = self._refs["voice.python"]
        probe.voice.python = widget.text().strip()
        return probe

    def _check_bridge(self) -> None:
        probe = self._probe()
        rows = []
        ok = True
        for label, target in (
                ("voice_cli.py", pathlib.Path(probe.voice.script_path())),
                ("Python (.venv)", pathlib.Path(probe.voice.python_exe())),
                ("voices/voices.json", voice_store.catalog_path(probe)),
                ("settings.ini", voice_store.settings_path(probe)),
                ("import_user_voice_clone.py",
                 voice_store.import_script_path(probe))):
            exists = target.exists()
            ok = ok and (exists or label == "settings.ini")
            rows.append(f"{'✔' if exists else '✘'} {label}")
        rows.append(f"{len(voice_store.catalog(probe))} giọng trong thư viện")
        self._bridge_status.setText(" · ".join(rows))
        self._bridge_status.setStyleSheet(
            "color:#22c55e" if ok else "color:#ef4444")

    # -- tab 2: thư viện + yêu thích ----------------------------------------
    def _library_tab(self) -> QWidget:
        w = QWidget()
        root = QVBoxLayout(w)

        note = QLabel(
            "Node Voice để <b>Chế độ giọng = auto</b> thì giọng được chọn theo "
            "thứ tự: ⭐ yêu thích đúng locale → ⭐ yêu thích cùng ngôn ngữ → "
            "giọng bất kỳ trong thư viện. Tích vào ô dưới đây là đánh dấu yêu "
            "thích; file <code>favorites.json</code> được ghi ngay, không cần "
            "bấm Lưu.")
        note.setWordWrap(True)
        note.setTextFormat(Qt.RichText)
        note.setObjectName("Dim")
        root.addWidget(note)

        bar = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText("Gõ để lọc theo tên / nước / locale / id…")
        self._search.textChanged.connect(self._rebuild_list)
        bar.addWidget(self._search, 1)
        self._filter = QComboBox()
        self._filter.addItems(["Tất cả", "⭐ Chỉ yêu thích", "🎙️ Chỉ giọng clone"])
        self._filter.currentIndexChanged.connect(self._rebuild_list)
        bar.addWidget(self._filter)
        root.addLayout(bar)

        self._list = QListWidget()
        self._list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._list.itemChanged.connect(self._on_item_changed)
        root.addWidget(self._list, 1)

        actions = QHBoxLayout()
        self._fav_status = QLabel()
        self._fav_status.setWordWrap(True)
        actions.addWidget(self._fav_status, 1)
        clear = QPushButton("Bỏ toàn bộ yêu thích")
        clear.setToolTip(
            "Không còn giọng yêu thích nào thì chế độ auto rơi về giọng bất kỳ "
            "hợp ngôn ngữ — chạy được, nhưng mỗi lần một giọng khác.")
        clear.clicked.connect(self._clear_favorites)
        actions.addWidget(clear)
        reload_btn = QPushButton("⟳ Nạp lại thư viện")
        reload_btn.clicked.connect(self._reload_library)
        actions.addWidget(reload_btn)
        root.addLayout(actions)

        self._reload_library()
        return w

    def _reload_library(self) -> None:
        # Đọc theo đường dẫn ĐANG GÕ ở tab "Kết nối VOICE": trỏ sang một dự án
        # khác rồi bấm "Nạp lại" mà vẫn ra thư viện cũ thì không ai hiểu nổi.
        live = self._probe()
        self._catalog = voice_store.catalog(live)
        self._favorites = set(voice_store.favorites(live))
        self._rebuild_list()
        if hasattr(self, "_clone_list"):
            self._reload_clones()

    def _rebuild_list(self) -> None:
        needle = self._search.text().strip().lower()
        mode = self._filter.currentIndex()
        self._list.blockSignals(True)
        self._list.clear()
        shown = 0
        # Yêu thích lên đầu: đó là thứ người dùng vào đây để xem lại.
        ordered = sorted(
            self._catalog,
            key=lambda v: (str(v.get("id")) not in self._favorites,
                           str(v.get("name") or v.get("id") or "").lower()))
        for voice in ordered:
            vid = str(voice.get("id") or "")
            if not vid:
                continue
            if mode == 1 and vid not in self._favorites:
                continue
            if mode == 2 and not (vid.startswith("clone_") or voice.get("local_only")):
                continue
            haystack = " ".join(str(voice.get(k) or "") for k in (
                "id", "name", "desc", "country", "region", "locale", "lang",
                "gender", "delivery_style")).lower()
            if needle and needle not in haystack:
                continue
            item = QListWidgetItem(_voice_label(voice))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if vid in self._favorites else Qt.Unchecked)
            item.setData(Qt.UserRole, vid)
            item.setToolTip(str(voice.get("desc") or ""))
            self._list.addItem(item)
            shown += 1
        self._list.blockSignals(False)
        self._fav_status.setText(
            f"{len(self._favorites)} giọng yêu thích · hiện {shown}/"
            f"{len(self._catalog)} giọng")

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        vid = str(item.data(Qt.UserRole) or "")
        if not vid:
            return
        if item.checkState() == Qt.Checked:
            self._favorites.add(vid)
        else:
            self._favorites.discard(vid)
        self._save_favorites()
        self._fav_status.setText(
            f"{len(self._favorites)} giọng yêu thích · hiện "
            f"{self._list.count()}/{len(self._catalog)} giọng")

    def _clear_favorites(self) -> None:
        if not self._favorites:
            return
        if QMessageBox.question(
                self, "Bỏ hết yêu thích",
                f"Bỏ dấu ⭐ của {len(self._favorites)} giọng?") != QMessageBox.Yes:
            return
        self._favorites.clear()
        self._save_favorites()
        self._rebuild_list()

    def _save_favorites(self) -> None:
        """Giữ nguyên THỨ TỰ cũ rồi mới nối phần mới thêm.

        ``voice_cli.py`` duyệt danh sách yêu thích từ trên xuống, nên thứ tự
        chính là thứ tự ưu tiên. Ghi lại theo thứ tự bảng chữ cái là lặng lẽ
        đổi giọng mặc định của mọi node đang để auto.
        """
        live = self._probe()
        previous = [v for v in voice_store.favorites(live) if v in self._favorites]
        added = [v for v in self._favorites if v not in previous]
        try:
            voice_store.save_favorites(live, previous + sorted(added))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Không lưu được yêu thích", str(exc))

    # -- tab 3: giọng clone --------------------------------------------------
    def _clone_tab(self) -> QWidget:
        w = QWidget()
        root = QVBoxLayout(w)

        note = QLabel(CLONE_HELP)
        note.setWordWrap(True)
        note.setTextFormat(Qt.RichText)
        note.setObjectName("Dim")
        root.addWidget(note)

        self._clone_list = QListWidget()
        root.addWidget(self._clone_list, 1)

        actions = QHBoxLayout()
        add = QPushButton("➕ Clone giọng mới…")
        add.clicked.connect(self._open_clone_dialog)
        actions.addWidget(add)
        remove = QPushButton("🗑 Xoá giọng đã chọn")
        remove.setToolTip(
            "Gỡ khỏi voices.json + user_cloned_voices.json + favorites.json và "
            "xoá cả .wav/.pt. Không lấy lại được.")
        remove.clicked.connect(self._delete_clone)
        actions.addWidget(remove)
        actions.addStretch(1)
        root.addLayout(actions)

        self._reload_clones()
        return w

    def _reload_clones(self) -> None:
        self._clone_list.clear()
        for voice in voice_store.clones(self._probe()):
            vid = str(voice.get("id") or "")
            star = "⭐ " if vid in self._favorites else ""
            seconds = voice.get("seconds")
            suffix = f" · {seconds}s" if seconds else ""
            item = QListWidgetItem(f"{star}{_voice_label(voice)}{suffix}")
            item.setData(Qt.UserRole, vid)
            item.setToolTip(str(voice.get("text") or ""))
            self._clone_list.addItem(item)
        if not self._clone_list.count():
            empty = QListWidgetItem("(chưa có giọng clone nào)")
            empty.setFlags(Qt.NoItemFlags)
            self._clone_list.addItem(empty)

    def _open_clone_dialog(self) -> None:
        dialog = CloneVoiceDialog(self._probe(), self)
        dialog.exec()
        if dialog.created_id:
            if dialog.add_to_favorites():
                self._favorites.add(dialog.created_id)
                self._save_favorites()
            self._reload_library()

    def _delete_clone(self) -> None:
        item = self._clone_list.currentItem()
        vid = str(item.data(Qt.UserRole) or "") if item else ""
        if not vid:
            return
        if QMessageBox.question(
                self, "Xoá giọng clone",
                f"Xoá hẳn '{vid}' khỏi thư viện và xoá file .wav/.pt?\n"
                "Không lấy lại được.") != QMessageBox.Yes:
            return
        try:
            voice_store.delete_clone(self._probe(), vid)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Không xoá được", str(exc))
            return
        self._reload_library()

    # -- widget nhỏ ----------------------------------------------------------
    def _get(self, path: str):
        obj = self.cfg
        for part in path.split("."):
            obj = getattr(obj, part)
        return obj

    def _make(self, kind, value, options):
        if kind == "int":
            w = QSpinBox()
            w.setRange(0, 1_000_000)
            w.setValue(int(value or 0))
            return w
        if kind == "float":
            w = QDoubleSpinBox()
            w.setRange(0.0, 100_000.0)
            w.setDecimals(2)
            w.setValue(float(value or 0.0))
            return w
        if kind == "bool":
            w = QCheckBox()
            w.setChecked(bool(value))
            return w
        if kind == "choice":
            w = QComboBox()
            w.setEditable(True)
            w.addItems(options or [])
            w.setCurrentText(str(value or ""))
            return w
        return QLineEdit(str(value or ""))

    def apply_to(self, cfg) -> None:
        """Ghi giá trị trên form vào cấu hình. Yêu thích đã lưu ngay lúc bấm."""
        cfg.voice.project_dir = (self._project_dir.text().strip()
                                 or cfg.voice.project_dir)
        cfg.voice.dry_run = self._dry_run.isChecked()
        for path, (widget, kind) in self._refs.items():
            parts = path.split(".")
            target = cfg
            for part in parts[:-1]:
                target = getattr(target, part)
            if kind == "int":
                value = widget.value()
            elif kind == "float":
                value = widget.value()
            elif kind == "bool":
                value = widget.isChecked()
            elif kind == "choice":
                value = widget.currentText().strip()
            else:
                value = widget.text().strip()
            setattr(target, parts[-1], value)


class CloneVoiceDialog(QDialog):
    """Cắt một đoạn mẫu rồi tạo hồ sơ giọng ``.pt`` bằng GPU của VOICE.

    Chạy đúng ``import_user_voice_clone.py`` của dự án VOICE bằng QProcess —
    không nhân bản thuật toán sang đây: chuẩn hoá âm lượng, ngưỡng 3–15 giây và
    cấu trúc bản ghi trong ``voices.json`` phải giống hệt giọng do app VOICE
    tạo, nếu không thì cùng một giọng đọc ra hai chất khác nhau.
    """

    def __init__(self, cfg, parent=None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.created_id = ""
        self._proc = None
        self.setWindowTitle("Clone giọng mới")
        self.setMinimumSize(680, 620)

        root = QVBoxLayout(self)
        note = QLabel(CLONE_HELP)
        note.setWordWrap(True)
        note.setTextFormat(Qt.RichText)
        note.setObjectName("Dim")
        root.addWidget(note)

        form = QFormLayout()
        source_row = QWidget()
        source_line = QHBoxLayout(source_row)
        source_line.setContentsMargins(0, 0, 0, 0)
        self._source = QLineEdit()
        self._source.setPlaceholderText("mp3 / wav / m4a … chứa giọng mẫu")
        browse = QPushButton("…")
        browse.setFixedWidth(36)
        browse.clicked.connect(self._pick_source)
        source_line.addWidget(self._source)
        source_line.addWidget(browse)
        form.addRow("Tệp âm thanh gốc", source_row)

        self._name = QLineEdit()
        self._name.setPlaceholderText("Nhật – Narrative & Compelling")
        self._name.textChanged.connect(self._sync_id)
        form.addRow("Tên giọng", self._name)

        self._id = QLineEdit()
        self._id.setPlaceholderText("clone_...")
        self._id.setToolTip(
            "Id dùng làm tên file .wav/.pt và là thứ node Voice lưu lại. Trùng "
            "id là ghi đè giọng cũ.")
        form.addRow("Id", self._id)

        self._text = QPlainTextEdit()
        self._text.setPlaceholderText(
            "Chép lại ĐÚNG TỪNG CHỮ những gì được nói trong đoạn đã cắt")
        self._text.setMaximumHeight(90)
        form.addRow("Văn bản mẫu", self._text)

        span = QWidget()
        span_line = QHBoxLayout(span)
        span_line.setContentsMargins(0, 0, 0, 0)
        self._start = QDoubleSpinBox()
        self._start.setRange(0.0, 100_000.0)
        self._start.setDecimals(2)
        self._start.setSuffix(" s")
        self._end = QDoubleSpinBox()
        self._end.setRange(0.0, 100_000.0)
        self._end.setDecimals(2)
        self._end.setSuffix(" s")
        self._end.setValue(8.0)
        span_line.addWidget(self._start)
        span_line.addWidget(QLabel("→"))
        span_line.addWidget(self._end)
        self._span_note = QLabel()
        self._span_note.setObjectName("Dim")
        span_line.addWidget(self._span_note, 1)
        self._start.valueChanged.connect(self._sync_span)
        self._end.valueChanged.connect(self._sync_span)
        form.addRow("Đoạn lấy mẫu (3–15 giây)", span)

        self._locale = QComboBox()
        self._locale.setEditable(True)
        self._locale.addItems(COMMON_LOCALES)
        self._locale.setCurrentText("vi-VN")
        form.addRow("Locale", self._locale)

        self._gender = QComboBox()
        self._gender.addItems(["female", "male", "unknown"])
        form.addRow("Giới tính", self._gender)

        self._country = QLineEdit("Việt Nam")
        form.addRow("Quốc gia", self._country)
        self._region = QLineEdit("Đông Nam Á")
        form.addRow("Khu vực", self._region)
        self._style = QLineEdit("narrative, compelling")
        form.addRow("Phong cách", self._style)

        self._favorite = QCheckBox("Đánh dấu ⭐ yêu thích sau khi clone xong")
        self._favorite.setChecked(True)
        form.addRow("", self._favorite)
        root.addLayout(form)

        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setPlaceholderText("Nhật ký lượt clone hiện ở đây…")
        root.addWidget(self._log, 1)

        buttons = QDialogButtonBox()
        # ActionRole chứ không phải AcceptRole: nút này CHẠY một việc dài và
        # phải để nhật ký ở lại trước mắt, không đóng hộp thoại.
        self._run_btn = buttons.addButton("🎙️ Clone", QDialogButtonBox.ActionRole)
        # KHÔNG đặt tên method là _start: ô "bắt đầu (giây)" đã chiếm chỗ đó,
        # và cái gán sau đè lên cái trước một cách hoàn toàn im lặng.
        self._run_btn.clicked.connect(self._start_clone)
        close = buttons.addButton("Đóng", QDialogButtonBox.RejectRole)
        close.clicked.connect(self.reject)
        root.addWidget(buttons)

        self._sync_span()

    def add_to_favorites(self) -> bool:
        return self._favorite.isChecked()

    def _pick_source(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn tệp âm thanh có giọng mẫu", self._source.text(),
            "Âm thanh (*.mp3 *.wav *.m4a *.flac *.ogg *.aac *.mp4);;Tất cả (*.*)")
        if path:
            self._source.setText(path)
            if not self._name.text().strip():
                self._name.setText(pathlib.Path(path).stem[:60])

    def _sync_id(self, text: str) -> None:
        self._id.setPlaceholderText(voice_store.slug(text))

    def _sync_span(self) -> None:
        seconds = self._end.value() - self._start.value()
        ok = 3.0 <= seconds <= 15.0
        self._span_note.setText(f"= {seconds:.2f} giây")
        self._span_note.setStyleSheet("color:#22c55e" if ok else "color:#f59e0b")

    def _fail(self, message: str) -> None:
        QMessageBox.warning(self, "Chưa clone được", message)

    def _start_clone(self) -> None:
        if self._proc is not None:
            return
        source = self._source.text().strip()
        if not source or not pathlib.Path(source).is_file():
            return self._fail("Chọn tệp âm thanh có chứa giọng mẫu.")
        name = self._name.text().strip()
        if not name:
            return self._fail("Đặt tên cho giọng.")
        text = self._text.toPlainText().strip()
        if not text:
            return self._fail(
                "Nhập văn bản mẫu — đúng từng chữ những gì nói trong đoạn đã "
                "cắt. Sai lời là giọng clone ra méo.")
        seconds = self._end.value() - self._start.value()
        if not 3.0 <= seconds <= 15.0:
            return self._fail(
                f"Đoạn mẫu dài {seconds:.2f} giây. OmniVoice cần 3–15 giây.")

        script = voice_store.import_script_path(self.cfg)
        python = pathlib.Path(self.cfg.voice.python_exe())
        if not script.is_file():
            return self._fail(f"Không thấy {script}. Kiểm tra Cài đặt → Voice.")
        if not python.exists():
            return self._fail(
                f"Không thấy Python của VOICE: {python}. Dựng .venv theo "
                "external/voice/README.md rồi thử lại.")

        voice_id = self._id.text().strip() or voice_store.slug(name)
        existing = {str(v.get("id")) for v in voice_store.catalog(self.cfg)}
        if voice_id in existing and QMessageBox.question(
                self, "Id đã tồn tại",
                f"'{voice_id}' đã có trong thư viện. Ghi đè giọng cũ?"
        ) != QMessageBox.Yes:
            return

        args = [
            str(script),
            "--source", source, "--id", voice_id, "--name", name,
            "--text", text,
            "--start", f"{self._start.value():.3f}",
            "--end", f"{self._end.value():.3f}",
            "--locale", self._locale.currentText().strip() or "vi-VN",
            "--gender", self._gender.currentText(),
            "--country", self._country.text().strip() or "Việt Nam",
            "--region", self._region.text().strip() or "Đông Nam Á",
            "--style", self._style.text().strip() or "narrative, compelling",
        ]
        self._pending_id = voice_id
        self._log.clear()
        self._log.appendPlainText(f"$ {python} {' '.join(args)}\n")
        self._log.appendPlainText(
            "Lần đầu chạy có thể mất vài phút vì OmniVoice nạp model lên GPU…\n")
        self._run_btn.setEnabled(False)
        self._spawn(python, args)

    def _spawn(self, python: pathlib.Path, args: list[str]) -> None:
        from PySide6.QtCore import QProcess, QProcessEnvironment

        proc = QProcess(self)
        proc.setWorkingDirectory(str(voice_store.project_dir(self.cfg)))
        # PHẢI xuất phát từ systemEnvironment(): processEnvironment() của một
        # QProcess mới là RỖNG, gán lại nó là tiến trình con chạy không có PATH
        # — không tìm nổi ffmpeg, mà lỗi thì mơ hồ.
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")     # tên giọng có dấu
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(self._drain)
        proc.finished.connect(self._finished)
        self._proc = proc
        proc.start(str(python), args)

    def _drain(self) -> None:
        if self._proc is None:
            return
        chunk = bytes(self._proc.readAllStandardOutput()).decode(
            "utf-8", errors="replace")
        if chunk.strip():
            self._log.appendPlainText(chunk.rstrip())

    def _finished(self, code: int, _status) -> None:
        self._drain()
        self._proc = None
        self._run_btn.setEnabled(True)
        if code == 0:
            self.created_id = self._pending_id
            self._log.appendPlainText(
                f"\n✔ Xong. '{self.created_id}' đã vào thư viện giọng.")
            QMessageBox.information(
                self, "Clone xong",
                f"Đã thêm '{self.created_id}' vào thư viện giọng của VOICE.")
        else:
            self._log.appendPlainText(f"\n✘ Thất bại (mã {code}).")


def voice_settings_summary(cfg) -> str:
    """Dòng gợi ý ngắn cho nơi khác muốn nhắc tới trạng thái Voice."""
    return (f"{len(voice_store.catalog(cfg))} giọng · "
            f"{len(voice_store.favorites(cfg))} yêu thích · "
            f"{len(voice_store.clones(cfg))} giọng clone")
