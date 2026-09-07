"""Bảng Git: nhập một lần, nhớ mãi, và tự đẩy theo nhịp nếu muốn.

Từ lúc VOICE và EDIT được gom vào ``external/``, cả luồng chạy nằm trong đúng
một thư mục. Bảng này là bước cuối: đưa thư mục đó lên một nơi khác, đều đặn,
không cần mở terminal.

Mọi ô ở đây ghi thẳng vào ``cfg.git`` rồi lưu xuống ``config/settings.json``,
nên lần mở app sau không phải gõ lại. Riêng token được DPAPI mã hoá trước khi
ghi (:mod:`app.core.dpapi`) — file cấu hình không bao giờ chứa token đọc được.

Việc nặng (``git add/commit/push``) chạy ở luồng riêng vì ``push`` qua mạng có
thể mất vài chục giây; cửa sổ chính đang chạy workflow không được đứng hình vì
một lượt sao lưu. Mọi quyết định nguy hiểm nằm ở :mod:`app.core.git_sync`.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QPushButton,
    QVBoxLayout,
)

from app.core import dpapi, git_sync
from app.core.config import save_config
from app.core.git_sync import GitError
from .git_button import GitWorker

# Danh sách file thay đổi chỉ để liếc qua trước khi đẩy; dài hơn thế thì cuộn
# cũng không ai đọc, mà dựng widget cho vài nghìn dòng lại chậm.
MAX_FILES_SHOWN = 400

TOKEN_HELP = (
    "Personal Access Token (GitHub: Settings → Developer settings → Tokens, "
    "quyền 'repo'). Lưu xong sẽ được mã hoá bằng Windows DPAPI, chép file cấu "
    "hình sang máy khác không đọc ra. Để trống thì dùng Git Credential Manager "
    "của Windows như bình thường."
)


class GitPanel(QDialog):
    """Cấu hình kho, xem thay đổi, đẩy lên remote."""

    pushed = Signal()          # để cửa sổ chính vẽ lại chip ngay sau khi đẩy

    def __init__(self, cfg, parent=None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.setWindowTitle("Đẩy lên Git")
        self.setModal(False)
        self.resize(760, 780)
        self._worker: GitWorker | None = None
        self._status = git_sync.GitStatus(is_repo=False)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        intro = QLabel(
            "Sao lưu cả thư mục dự án (app + external/voice + external/edit + "
            "mẫu workflow) lên Git. Phần nặng — <code>.venv</code> của VOICE và "
            "<code>assets/audio</code> — bị <code>.gitignore</code> bỏ qua."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.RichText)
        intro.setObjectName("Dim")
        root.addWidget(intro)

        self.status_lbl = QLabel("…")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setTextFormat(Qt.RichText)
        root.addWidget(self.status_lbl)

        self.last_lbl = QLabel("")
        self.last_lbl.setObjectName("Dim")
        self.last_lbl.setWordWrap(True)
        root.addWidget(self.last_lbl)

        root.addWidget(self._build_connection_box())
        root.addWidget(self._build_auto_box())

        # --- danh sách thay đổi --------------------------------------------
        self.files_lbl = QLabel("Thay đổi:")
        root.addWidget(self.files_lbl)
        self.files = QListWidget()
        self.files.setMinimumHeight(120)
        root.addWidget(self.files, 1)

        msg_row = QHBoxLayout()
        msg_row.addWidget(QLabel("Lời commit:"))
        self.msg_edit = QLineEdit()
        self.msg_edit.setPlaceholderText("để trống = dùng mẫu ở trên")
        msg_row.addWidget(self.msg_edit, 1)
        root.addLayout(msg_row)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(100)
        self.log.setPlaceholderText("Kết quả của lượt đẩy hiện ở đây.")
        root.addWidget(self.log)

        # --- nút ------------------------------------------------------------
        buttons = QHBoxLayout()
        self.init_btn = QPushButton("Tạo kho Git")
        self.init_btn.setToolTip(
            "Chạy 'git init' ngay trong thư mục dự án. Chỉ cần một lần.")
        self.init_btn.clicked.connect(self._init_repo)
        buttons.addWidget(self.init_btn)

        self.refresh_btn = QPushButton("⟳ Xem lại")
        self.refresh_btn.clicked.connect(self.refresh)
        buttons.addWidget(self.refresh_btn)

        self.commit_only_btn = QPushButton("Chỉ commit")
        self.commit_only_btn.setToolTip(
            "Lưu một mốc ở máy, chưa đưa lên mạng.")
        self.commit_only_btn.clicked.connect(lambda: self._start(push=False))
        buttons.addWidget(self.commit_only_btn)

        buttons.addStretch(1)
        self.push_btn = QPushButton("⬆  Đẩy lên Git")
        self.push_btn.setObjectName("ToolbarPrimary")
        self.push_btn.setDefault(True)
        self.push_btn.clicked.connect(lambda: self._start(push=True))
        buttons.addWidget(self.push_btn)
        root.addLayout(buttons)

        self._load_fields()
        self.refresh()

    # ------------------------------------------------------------- dựng form
    def _build_connection_box(self) -> QGroupBox:
        box = QGroupBox("Kho — nhập một lần, lần sau tự nhớ")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignRight)

        self.remote_edit = QLineEdit()
        self.remote_edit.setPlaceholderText(
            "https://github.com/<tài-khoản>/<tên-kho>.git")
        self.remote_edit.setToolTip(
            "Kho phải được tạo sẵn trên GitHub/GitLab — app không tự tạo giúp. "
            "Nên để kho ở chế độ private.")
        form.addRow("Địa chỉ kho:", self.remote_edit)

        self.branch_edit = QLineEdit()
        self.branch_edit.setPlaceholderText("main")
        form.addRow("Nhánh:", self.branch_edit)

        who = QHBoxLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Tên hiện trong lịch sử commit")
        who.addWidget(self.name_edit, 1)
        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("email@example.com")
        who.addWidget(self.email_edit, 1)
        form.addRow("Tên / Email:", who)

        token_row = QHBoxLayout()
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.Password)
        self.token_edit.setToolTip(TOKEN_HELP)
        token_row.addWidget(self.token_edit, 1)
        self.token_show = QPushButton("Hiện")
        self.token_show.setCheckable(True)
        self.token_show.setFixedWidth(52)
        self.token_show.setToolTip("Hiện/ẩn token đang gõ")
        self.token_show.toggled.connect(self._toggle_token_echo)
        token_row.addWidget(self.token_show)
        self.token_clear = QPushButton("Xoá")
        self.token_clear.setToolTip("Quên token đã lưu.")
        self.token_clear.clicked.connect(self._clear_token)
        token_row.addWidget(self.token_clear)
        form.addRow("Token:", token_row)

        self.token_lbl = QLabel()
        self.token_lbl.setObjectName("Dim")
        self.token_lbl.setWordWrap(True)
        form.addRow("", self.token_lbl)

        save_row = QHBoxLayout()
        save_row.addStretch(1)
        self.save_btn = QPushButton("💾 Lưu thông tin")
        self.save_btn.setToolTip(
            "Ghi xuống config/settings.json và áp luôn vào kho "
            "(git config user.name/user.email + remote origin).")
        self.save_btn.clicked.connect(self._save_fields)
        save_row.addWidget(self.save_btn)
        form.addRow("", save_row)
        return box

    def _build_auto_box(self) -> QGroupBox:
        box = QGroupBox("Hiển thị")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignRight)

        self.template_edit = QLineEdit()
        self.template_edit.setToolTip(
            "Dùng khi ô 'Lời commit' để trống. Thay được {ngay}, {gio}, {so_file}.")
        form.addRow("Mẫu lời commit:", self.template_edit)

        self.status_sec = QDoubleSpinBox()
        self.status_sec.setRange(5.0, 600.0)
        self.status_sec.setDecimals(0)
        self.status_sec.setSuffix(" giây")
        self.status_sec.setToolTip(
            "Nhịp chip Git trên thanh công cụ đọc lại trạng thái kho. Chỉ đọc "
            "— không có lượt đẩy nào tự chạy.")
        form.addRow("Làm mới trạng thái:", self.status_sec)

        note = QLabel(
            "Không có tự đẩy: kho chỉ được cập nhật khi bạn bấm "
            "<b>⬆ Đẩy lên Git</b> (ở đây hoặc trên thanh công cụ).")
        note.setObjectName("Dim")
        note.setWordWrap(True)
        note.setTextFormat(Qt.RichText)
        form.addRow("", note)
        return box

    # ------------------------------------------------------------- nạp / lưu
    def _load_fields(self) -> None:
        git = self.cfg.git
        self.remote_edit.setText(git.remote_url)
        self.branch_edit.setText(git.branch)
        self.name_edit.setText(git.user_name)
        self.email_edit.setText(git.user_email)
        self.template_edit.setText(git.commit_template)
        self.status_sec.setValue(git.status_seconds)
        self.token_edit.clear()
        self._render_token_state()

    def _toggle_token_echo(self, on: bool) -> None:
        self.token_edit.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password)
        self.token_show.setText("Ẩn" if on else "Hiện")

    def _render_token_state(self) -> None:
        if not self.cfg.git.token:
            self.token_lbl.setText("Chưa lưu token — sẽ nhờ Git Credential "
                                   "Manager của Windows.")
            self.token_edit.setPlaceholderText("ghp_… (dán vào rồi bấm Lưu)")
            self.token_clear.setEnabled(False)
            return
        try:
            shown = dpapi.mask(self.cfg.git.token_plain()) or "(không giải mã được)"
        except Exception:  # noqa: BLE001
            shown = "(không giải mã được)"
        self.token_lbl.setText(f"Đã lưu token {shown}, mã hoá bằng Windows DPAPI.")
        self.token_edit.setPlaceholderText("để trống nếu không đổi token")
        self.token_clear.setEnabled(True)

    def _save_fields(self) -> None:
        git = self.cfg.git
        git.remote_url = self.remote_edit.text().strip()
        git.branch = self.branch_edit.text().strip() or "main"
        git.user_name = self.name_edit.text().strip()
        git.user_email = self.email_edit.text().strip()
        git.commit_template = self.template_edit.text().strip() or "Sao lưu {ngay} {gio}"
        git.status_seconds = float(self.status_sec.value())

        typed = self.token_edit.text().strip()
        if typed:
            # Ô trống nghĩa là "giữ nguyên", không phải "xoá" — người dùng mở
            # bảng để sửa nhịp tự đẩy mà mất token thì lần đẩy sau hỏng.
            try:
                git.token = dpapi.protect(typed)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.critical(self, "Không mã hoá được token", str(exc))
                return
            self.token_edit.clear()

        try:
            save_config(self.cfg)
        except OSError as exc:
            QMessageBox.critical(self, "Không lưu được cài đặt", str(exc))
            return

        self.log.appendPlainText("✓ Đã lưu thông tin Git vào config/settings.json")
        if git_sync.is_repo():
            try:
                for line in git_sync.apply_settings(self.cfg):
                    self.log.appendPlainText(line)
            except (GitError, OSError) as exc:
                QMessageBox.warning(self, "Lưu rồi nhưng chưa áp được vào kho",
                                    str(exc))
        self._render_token_state()
        self.refresh()

    def _clear_token(self) -> None:
        self.cfg.git.token = ""
        self.token_edit.clear()
        try:
            save_config(self.cfg)
        except OSError as exc:
            QMessageBox.critical(self, "Không lưu được cài đặt", str(exc))
            return
        self.log.appendPlainText("✓ Đã xoá token đã lưu.")
        self._render_token_state()

    # ------------------------------------------------------------- trạng thái
    def refresh(self) -> None:
        """Đọc lại trạng thái kho và vẽ lại bảng."""
        st = git_sync.status()
        self._status = st

        self.files.clear()
        if st.error:
            self.status_lbl.setText(f"⚠ {st.error}")
        elif not st.is_repo:
            self.status_lbl.setText(
                "Thư mục này chưa phải kho Git. Bấm <b>Tạo kho Git</b> một lần, "
                "rồi điền địa chỉ kho ở trên và bấm <b>Lưu thông tin</b>.")
        else:
            self.status_lbl.setText(
                f"Nhánh <b>{st.branch or '(chưa có commit)'}</b> — {st.summary()}")
            if st.remote_url and not self.remote_edit.text().strip():
                self.remote_edit.setText(st.remote_url)
            for path in st.changed[:MAX_FILES_SHOWN]:
                self.files.addItem(f"~  {path}")
            remaining = MAX_FILES_SHOWN - self.files.count()
            for path in st.untracked[:max(0, remaining)]:
                self.files.addItem(f"+  {path}")
            hidden = st.total_changes - self.files.count()
            if hidden > 0:
                self.files.addItem(f"… và {hidden} file nữa")

        self.last_lbl.setText(
            f"Commit gần nhất: {st.last_commit}" if st.last_commit else "")
        self.files_lbl.setText(f"Thay đổi ({st.total_changes} file):")

        running = self._worker is not None and self._worker.isRunning()
        self.init_btn.setVisible(not st.is_repo)
        for button in (self.push_btn, self.commit_only_btn):
            button.setEnabled(st.is_repo and not running)

    def _init_repo(self) -> None:
        try:
            self.log.appendPlainText(
                git_sync.init_repo(default_branch=self.branch_edit.text().strip()))
        except (GitError, OSError) as exc:
            QMessageBox.critical(self, "Không tạo được kho", str(exc))
            return
        self._save_fields()

    # ------------------------------------------------------------------ đẩy
    def _start(self, *, push: bool) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        if push and not self._status.remote_url and not self.cfg.git.remote_url.strip():
            QMessageBox.information(
                self, "Chưa có kho để đẩy",
                "Chưa có địa chỉ kho nào. Điền ô 'Địa chỉ kho' rồi bấm "
                "'Lưu thông tin' — hoặc bấm 'Chỉ commit' để lưu mốc ở máy.")
            return

        self.log.clear()
        self.push_btn.setEnabled(False)
        self.commit_only_btn.setEnabled(False)
        self.refresh_btn.setEnabled(False)
        self._worker = GitWorker(self.msg_edit.text().strip(), push=push,
                                 cfg=self.cfg, parent=self)
        self._worker.progress.connect(self.log.appendPlainText)
        self._worker.finished_ok.connect(self._done)
        self._worker.failed.connect(self._failed)
        self._worker.start()

    def _done(self, log: str) -> None:
        self.log.appendPlainText(log)
        self.msg_edit.clear()
        self._settle()

    def _failed(self, message: str) -> None:
        self.log.appendPlainText("✗ " + message)
        QMessageBox.critical(self, "Đẩy lên Git thất bại", message)
        self._settle()

    def _settle(self) -> None:
        self._worker = None
        self.refresh_btn.setEnabled(True)
        self.refresh()
        self.pushed.emit()

    def closeEvent(self, event) -> None:  # noqa: N802
        """Không đóng giữa chừng: nửa chừng commit rồi tắt là để kho lỡ dở."""
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(
                self, "Đang đẩy", "Lượt đẩy đang chạy, chờ nó xong đã.")
            event.ignore()
            return
        event.accept()
