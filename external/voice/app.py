"""OmniVoice Studio — professional PySide6 front-end for k2-fsa/OmniVoice.

Zero-shot multilingual TTS (600+ languages) with voice cloning, voice design
and auto voice, running on the local GPU. Dark, high-contrast, icon-driven UI.

Layout: left = mode + text; right = tabbed (Giọng / Tham số / Nhật ký) with a
searchable voice library + favorites; bottom = transport (generate/play/save).
"""
from __future__ import annotations

import os
import sys
import json
import re
import shutil
import subprocess
import tempfile
import unicodedata
import datetime as _dt
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
from PySide6.QtCore import Qt, QThread, Signal, QSize, QTimer, QObject, Slot, QSettings
from PySide6.QtGui import QAction, QPainter, QColor, QPen, QFont, QPalette
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPlainTextEdit, QLineEdit, QPushButton, QComboBox, QSlider,
    QCheckBox, QDoubleSpinBox, QSpinBox, QFileDialog, QToolBar, QSplitter,
    QSizePolicy, QButtonGroup, QMessageBox, QStatusBar, QScrollArea, QFrame,
    QTabWidget, QProgressBar, QDialog, QTableWidget, QTableWidgetItem,
    QHeaderView, QCompleter,
)

import theme as T
from engine import Engine, SAMPLE_RATE
from gemini_language import MAX_TEXT_CHARS as GEMINI_TEXT_CHARS
from long_text import (
    MAX_CHARS_PER_CHUNK,
    MAX_GAP_SECONDS,
    MIN_GAP_SECONDS,
    read_text_file,
    split_text_for_tts,
)

APP_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(APP_DIR, "outputs")
VOICES_DIR = os.path.join(APP_DIR, "voices")
FAV_FILE = os.path.join(APP_DIR, "favorites.json")
SETTINGS_FILE = os.path.join(APP_DIR, "settings.ini")
DEFAULT_MODEL = "k2-fsa/OmniVoice"
GROQ_MAX_RPM = 20  # hard cap: requests per minute per Groq API key
# Ngôn ngữ của từng mục do Gemini xác nhận (không đoán cục bộ nữa).
GEMINI_DETECT_DELAY_MS = 1200   # gom mọi hàng vừa sửa vào MỘT request
GEMINI_MIN_CONFIDENCE = 0.85    # dưới mức này thì để người dùng tự chọn giọng

BATCH_LANGUAGE_OPTIONS = [
    ("Tự nhận diện", "auto"),
    ("Tiếng Việt (vi-VN)", "vi-VN"),
    ("English US (en-US)", "en-US"),
    ("English UK (en-GB)", "en-GB"),
    ("한국어 (ko-KR)", "ko-KR"),
    ("日本語 (ja-JP)", "ja-JP"),
    ("Русский (ru-RU)", "ru-RU"),
    ("Português (pt-BR)", "pt-BR"),
]

LOCALE_META = {
    "vi-VN": ("Việt Nam", "Đông Nam Á"),
    "en-US": ("Hoa Kỳ", "Bắc Mỹ"),
    "en-GB": ("Vương quốc Anh", "Châu Âu"),
    "ko-KR": ("Hàn Quốc", "Đông Á"),
    "ja-JP": ("Nhật Bản", "Đông Á"),
    "ru-RU": ("Nga", "Châu Âu/Á"),
    "pt-BR": ("Brasil", "Nam Mỹ"),
    "zh-CN": ("Trung Quốc", "Đông Á"),
}

NONVERBAL_TAGS = ["[laughter]", "[sigh]", "[breath]", "[sniff]",
                  "[surprise-wa]", "[cough]", "[hmm]", "[uh]"]

_VIETNAMESE_MARKS = set(
    "ăâđêôơưáàảãạấầẩẫậắằẳẵặéèẻẽẹếềểễệ"
    "íìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ"
)
_VIETNAMESE_COMMON = {
    "ai", "ban", "cam", "chao", "cho", "co", "cua", "cac", "da", "dang",
    "den", "duoc", "gi", "khong", "khi", "la", "mot", "nay", "nhung",
    "nhu", "o", "se", "ta", "toi", "tu", "va", "ve", "voi", "xin",
}
_FOREIGN_SCRIPT_RE = re.compile(
    r"[\u0400-\u052f\u0600-\u06ff\u0900-\u097f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]"
)


def _looks_like_vietnamese(text: str) -> bool:
    """Conservative local check used only by voices explicitly locked to vi."""
    lowered = (text or "").lower()
    if _FOREIGN_SCRIPT_RE.search(lowered):
        return False
    words = re.findall(r"[^\W\d_]+", lowered, flags=re.UNICODE)
    if not words:  # numbers, punctuation and non-verbal tags are language-neutral
        return True
    if any(ch in _VIETNAMESE_MARKS for ch in lowered):
        return True
    common_hits = sum(word in _VIETNAMESE_COMMON for word in words)
    return common_hits >= (1 if len(words) <= 2 else 2)

try:
    import sounddevice as _sd
    HAVE_SD = True
except Exception:
    _sd = None
    HAVE_SD = False

try:
    import soundfile as _sf
    HAVE_SF = True
except Exception:
    _sf = None
    HAVE_SF = False


# ------------------------------------------------------------ small helpers --
def _vi_number(value) -> str:
    return f"{int(value):,}".replace(",", ".")


def card(title: str | None = None):
    frame = QWidget()
    frame.setObjectName("Card")
    outer = QVBoxLayout(frame)
    outer.setContentsMargins(16, 14, 16, 16)
    outer.setSpacing(10)
    if title:
        lbl = QLabel(title.upper())
        lbl.setObjectName("CardTitle")
        outer.addWidget(lbl)
    return frame, outer


class WaveformView(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(96)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._samples = np.zeros(0, dtype=np.float32)
        self._pos = 0.0

    def set_samples(self, arr):
        self._samples = arr if arr is not None else np.zeros(0, dtype=np.float32)
        self._pos = 0.0
        self.update()

    def set_pos(self, frac):
        self._pos = max(0.0, min(1.0, frac))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        mid = h / 2
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T.BG_2))
        p.drawRoundedRect(self.rect(), 10, 10)
        p.setPen(QPen(QColor(T.BORDER), 1))
        p.drawLine(8, int(mid), w - 8, int(mid))
        n = self._samples.size
        if n == 0:
            p.setPen(QColor(T.TEXT_FAINT))
            p.setFont(QFont("Segoe UI", 10))
            p.drawText(self.rect(), Qt.AlignCenter, "Chưa có âm thanh")
            return
        cols = max(1, w - 16)
        step = max(1, n // cols)
        played_x = 8 + int((w - 16) * self._pos)
        pen_done = QPen(QColor(T.ACCENT), 1)
        pen_todo = QPen(QColor(T.BORDER_HI), 1)
        for i in range(cols):
            seg = self._samples[i * step:(i + 1) * step]
            if seg.size == 0:
                continue
            amp = float(np.max(np.abs(seg)))
            y = amp * (mid - 8)
            x = 8 + i
            p.setPen(pen_done if x <= played_x else pen_todo)
            p.drawLine(x, int(mid - y), x, int(mid + y))
        if self._pos > 0:
            p.setPen(QPen(QColor(T.TEXT), 1))
            p.drawLine(played_x, 6, played_x, h - 6)


class GeminiLanguageWorker(QObject):
    succeeded = Signal(list)
    failed = Signal(str)

    def __init__(self, api_key, rows):
        super().__init__()
        self.api_key = api_key
        self.rows = rows

    @Slot()
    def run(self):
        key = self.api_key
        self.api_key = ""
        try:
            from gemini_language import analyze_languages
            self.succeeded.emit(analyze_languages(key, self.rows))
        except Exception as exc:
            self.failed.emit(str(exc))


class BatchCloneDialog(QDialog):
    """One voice per row; emits valid rows for sequential processing."""

    cloneRequested = Signal(list)

    def __init__(self, parent=None, gemini_key_getter=None):
        super().__init__(parent)
        self.setWindowTitle("Clone giọng hàng loạt")
        self.resize(1180, 650)
        self.setMinimumSize(920, 520)
        self.setModal(False)
        self._next_key = 1
        self._busy = False
        self._gemini_busy = False
        self._gemini_thread = None
        self._gemini_worker = None
        self._gemini_key_getter = gemini_key_getter
        self.preflight_failed = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        title = QLabel("Clone hàng loạt — mỗi giọng một hàng")
        title.setStyleSheet("font-size:16px;font-weight:700;")
        root.addWidget(title)
        hint = QLabel(
            "Mỗi file 3–15 giây (tối đa 60), một người nói. Tên/ID tạo tự động."
        )
        hint.setObjectName("Hint"); hint.setWordWrap(True)
        root.addWidget(hint)

        tools = QHBoxLayout(); tools.setSpacing(8)
        self.add_files_btn = QPushButton("Thêm nhiều MP3/WAV…")
        self.add_files_btn.setObjectName("Primary")
        self.add_files_btn.clicked.connect(self._add_files)
        self.add_row_btn = QPushButton("Thêm hàng trống")
        self.add_row_btn.setObjectName("Ghost")
        self.add_row_btn.clicked.connect(self.add_row)
        self.gemini_btn = QPushButton("Gemini nhận diện ngôn ngữ")
        self.gemini_btn.setObjectName("Ghost")
        self.gemini_btn.setToolTip("Cần Gemini API key trong «Cài đặt».")
        self.gemini_btn.clicked.connect(self._request_gemini_languages)
        tools.addWidget(self.add_files_btn); tools.addWidget(self.add_row_btn)
        tools.addWidget(self.gemini_btn)
        tools.addStretch(1)
        root.addLayout(tools)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["#", "File MP3/WAV", "Văn bản trong file", "Ngôn ngữ", "Trạng thái", ""]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        root.addWidget(self.table, 1)

        bottom = QHBoxLayout(); bottom.setSpacing(8)
        self.summary_lbl = QLabel("Chưa có hàng nào được xử lý.")
        self.summary_lbl.setObjectName("Hint")
        self.run_btn = QPushButton("Clone lần lượt")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self._emit_jobs)
        self.close_btn = QPushButton("Đóng")
        self.close_btn.setObjectName("Ghost")
        self.close_btn.clicked.connect(self.reject)
        bottom.addWidget(self.summary_lbl, 1)
        bottom.addWidget(self.run_btn); bottom.addWidget(self.close_btn)
        root.addLayout(bottom)
        self.add_row()

    @staticmethod
    def _suggest_name(path):
        name = os.path.splitext(os.path.basename(path))[0]
        name = re.sub(r"^ElevenLabs_\d{4}-\d{2}-\d{2}T\d{2}_\d{2}_\d{2}_", "", name)
        name = re.sub(r"_pvc(?:_|$).*$", "", name, flags=re.IGNORECASE)
        return name.strip(" _-") or "Giọng clone"

    def _row_for_key(self, key):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.UserRole) == key:
                return row
        return -1

    def _renumber(self):
        for row in range(self.table.rowCount()):
            self.table.item(row, 0).setText(str(row + 1))

    def add_row(self, path=""):
        row = self.table.rowCount()
        key = self._next_key; self._next_key += 1
        self.table.insertRow(row); self.table.setRowHeight(row, 48)
        number = QTableWidgetItem(str(row + 1)); number.setData(Qt.UserRole, key)
        number.setTextAlignment(Qt.AlignCenter)
        self.table.setItem(row, 0, number)

        audio_btn = QPushButton("Chọn MP3/WAV…")
        audio_btn.setObjectName("Ghost")
        audio_btn.setProperty("audio_path", "")
        audio_btn.clicked.connect(lambda _=0, k=key: self._pick_audio(k))
        self.table.setCellWidget(row, 1, audio_btn)

        transcript = QLineEdit()
        transcript.setPlaceholderText("Nhập đúng lời được nói trong file…")
        self.table.setCellWidget(row, 2, transcript)

        language = QComboBox(); language.setEditable(True)
        for label, locale in BATCH_LANGUAGE_OPTIONS:
            language.addItem(label, locale)
        language.setCurrentIndex(0)
        language.setMinimumWidth(150)
        language.activated.connect(lambda _=0, c=language: self._language_selected_manually(c))
        if language.lineEdit():
            language.lineEdit().editingFinished.connect(
                lambda c=language: self._language_selected_manually(c)
            )
        self.table.setCellWidget(row, 3, language)

        status = QLabel("Chờ"); status.setObjectName("Hint")
        self.table.setCellWidget(row, 4, status)
        remove = QPushButton("Xóa"); remove.setObjectName("Ghost")
        remove.clicked.connect(lambda _=0, k=key: self._remove_row(k))
        self.table.setCellWidget(row, 5, remove)
        if path:
            self._set_audio(key, path)
        return key

    def _add_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Chọn các file giọng mẫu", APP_DIR,
            "Audio (*.mp3 *.wav *.flac *.m4a *.ogg)"
        )
        if not files:
            return
        empty_first = (
            self.table.rowCount() == 1
            and not self.table.cellWidget(0, 1).property("audio_path")
            and not self.table.cellWidget(0, 2).text().strip()
        )
        if empty_first:
            key = self.table.item(0, 0).data(Qt.UserRole)
            self._set_audio(key, files[0]); files = files[1:]
        for path in files:
            self.add_row(path)

    def _pick_audio(self, key):
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn file giọng mẫu", APP_DIR,
            "Audio (*.mp3 *.wav *.flac *.m4a *.ogg)"
        )
        if path:
            self._set_audio(key, path)

    def _set_audio(self, key, path):
        row = self._row_for_key(key)
        if row < 0:
            return
        button = self.table.cellWidget(row, 1)
        button.setProperty("audio_path", path)
        button.setText(os.path.basename(path))
        button.setToolTip(path)
        self.set_row_status(key, "queued", "Chờ")

    def _remove_row(self, key):
        if self._busy:
            return
        row = self._row_for_key(key)
        if row >= 0:
            self.table.removeRow(row); self._renumber()
        if not self.table.rowCount():
            self.add_row()

    def _emit_jobs(self):
        jobs = []
        self.preflight_failed = 0
        for row in range(self.table.rowCount()):
            key = self.table.item(row, 0).data(Qt.UserRole)
            audio = self.table.cellWidget(row, 1).property("audio_path") or ""
            text = self.table.cellWidget(row, 2).text().strip()
            combo = self.table.cellWidget(row, 3)
            idx = combo.currentIndex()
            locale = combo.itemData(idx) if combo.currentText() == combo.itemText(idx) else combo.currentText().strip()
            if not audio and not text:
                continue
            if not audio or not os.path.exists(audio):
                self.set_row_status(key, "error", "Thiếu file")
                self.preflight_failed += 1
                continue
            if not text:
                self.set_row_status(key, "error", "Thiếu văn bản")
                self.preflight_failed += 1
                continue
            if bool(combo.property("gemini_blocked")):
                self.set_row_status(key, "error", "Chọn lại ngôn ngữ")
                self.preflight_failed += 1
                continue
            jobs.append({
                "row_key": key, "source": audio, "text": text,
                "name": self._suggest_name(audio), "locale": locale or "auto",
            })
            self.set_row_status(key, "queued", "Đã xếp hàng")
        if not jobs:
            QMessageBox.warning(self, "Chưa đủ dữ liệu", "Mỗi hàng cần có file MP3/WAV và văn bản.")
            return
        self.cloneRequested.emit(jobs)

    def set_row_status(self, key, state, message):
        row = self._row_for_key(key)
        if row < 0:
            return
        label = self.table.cellWidget(row, 4)
        color = {"running": T.ACCENT, "done": T.GOOD, "error": T.BAD}.get(state, T.TEXT_FAINT)
        shown = message if len(message) <= 38 else message[:35] + "…"
        label.setText(shown); label.setToolTip(message)
        label.setStyleSheet(f"color:{color};")

    def set_busy(self, busy):
        self._busy = busy
        self.add_files_btn.setEnabled(not busy)
        self.add_row_btn.setEnabled(not busy)
        self.run_btn.setEnabled(not busy)
        self.close_btn.setEnabled(not busy)
        self.gemini_btn.setEnabled(not busy and not self._gemini_busy)
        for row in range(self.table.rowCount()):
            for col in (1, 2, 3, 5):
                widget = self.table.cellWidget(row, col)
                if widget:
                    widget.setEnabled(not busy)
        if busy:
            self.summary_lbl.setText("Đang clone tuần tự từng hàng…")

    def _language_selected_manually(self, combo):
        combo.setProperty("gemini_blocked", False)
        combo.setProperty("gemini_analyzed", False)

    def _request_gemini_languages(self):
        api_key = (self._gemini_key_getter() if self._gemini_key_getter else "").strip()
        if not api_key:
            QMessageBox.warning(self, "Thiếu API key",
                                "Hãy nhập Gemini API key trong «Cài đặt».")
            return
        rows = []
        for row in range(self.table.rowCount()):
            text = self.table.cellWidget(row, 2).text().strip()
            if text:
                rows.append({
                    "row_id": self.table.item(row, 0).data(Qt.UserRole),
                    "text": text,
                })
        if not rows:
            QMessageBox.warning(self, "Chưa có văn bản", "Hãy nhập văn bản vào ít nhất một hàng.")
            return
        self._set_gemini_busy(True)
        self.summary_lbl.setText(
            f"Gemini đang nhận diện {len(rows)} hàng bằng một request văn bản…"
        )
        thread = QThread(self)
        worker = GeminiLanguageWorker(api_key, rows)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.succeeded.connect(self._apply_gemini_results)
        worker.failed.connect(self._gemini_failed)
        worker.succeeded.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._gemini_thread_finished)
        self._gemini_thread = thread
        self._gemini_worker = worker
        thread.start()

    def _set_gemini_busy(self, busy):
        self._gemini_busy = busy
        enabled = not busy and not self._busy
        self.gemini_btn.setEnabled(enabled)
        self.add_files_btn.setEnabled(enabled)
        self.add_row_btn.setEnabled(enabled)
        self.run_btn.setEnabled(enabled)
        self.close_btn.setEnabled(enabled)
        for row in range(self.table.rowCount()):
            for col in (1, 2, 3, 5):
                widget = self.table.cellWidget(row, col)
                if widget:
                    widget.setEnabled(enabled)

    def _apply_gemini_results(self, results):
        result_by_id = {item["row_id"]: item for item in results}
        accepted = 0; review = 0
        for row in range(self.table.rowCount()):
            key = self.table.item(row, 0).data(Qt.UserRole)
            text = self.table.cellWidget(row, 2).text().strip()
            if not text:
                continue
            combo = self.table.cellWidget(row, 3)
            item = result_by_id.get(key)
            if not item:
                combo.setProperty("gemini_blocked", True)
                self.set_row_status(key, "error", "Gemini thiếu kết quả")
                review += 1
                continue
            locale = item["locale"]
            confidence = float(item["confidence"])
            mixed = bool(item["mixed"])
            if mixed or confidence < 0.95:
                combo.setCurrentIndex(0)
                combo.setProperty("gemini_blocked", True)
                combo.setProperty("gemini_analyzed", True)
                reason = "Nhiều ngôn ngữ" if mixed else f"Không chắc {confidence:.0%}"
                self.set_row_status(key, "error", reason)
                review += 1
                continue
            found = next(
                (i for i in range(combo.count()) if combo.itemData(i) == locale), -1
            )
            if found >= 0:
                combo.setCurrentIndex(found)
            else:
                combo.setCurrentText(locale)
            combo.setProperty("gemini_blocked", False)
            combo.setProperty("gemini_analyzed", True)
            self.set_row_status(key, "done", f"{locale} · {confidence:.0%}")
            accepted += 1
        self.summary_lbl.setText(
            f"Gemini: {accepted} hàng đã nhận diện · {review} hàng cần chọn thủ công."
        )
        self._set_gemini_busy(False)

    def _gemini_failed(self, message):
        self._set_gemini_busy(False)
        self.summary_lbl.setText("Gemini nhận diện thất bại.")
        QMessageBox.critical(self, "Lỗi Gemini API", message)

    def _gemini_thread_finished(self):
        self._gemini_worker = None
        self._gemini_thread = None

    def export_state(self):
        rows = []
        for row in range(self.table.rowCount()):
            audio = self.table.cellWidget(row, 1).property("audio_path") or ""
            text = self.table.cellWidget(row, 2).text()
            combo = self.table.cellWidget(row, 3)
            idx = combo.currentIndex()
            locale = combo.itemData(idx) if combo.currentText() == combo.itemText(idx) else combo.currentText()
            if audio or text.strip():
                rows.append({
                    "source": audio,
                    "text": text,
                    "locale": locale or "auto",
                    "gemini_blocked": bool(combo.property("gemini_blocked")),
                })
        return rows

    def import_state(self, rows):
        while self.table.rowCount():
            self.table.removeRow(0)
        for saved in rows or []:
            key = self.add_row(str(saved.get("source") or ""))
            row = self._row_for_key(key)
            self.table.cellWidget(row, 2).setText(str(saved.get("text") or ""))
            combo = self.table.cellWidget(row, 3)
            locale = str(saved.get("locale") or "auto")
            found = next((i for i in range(combo.count()) if combo.itemData(i) == locale), -1)
            if found >= 0:
                combo.setCurrentIndex(found)
            else:
                combo.setCurrentText(locale)
            blocked = bool(saved.get("gemini_blocked", False))
            combo.setProperty("gemini_blocked", blocked)
            if blocked:
                self.set_row_status(key, "error", "Cần chọn lại ngôn ngữ")
        if not self.table.rowCount():
            self.add_row()
        self._renumber()

    def reject(self):
        if self._busy or self._gemini_busy:
            QMessageBox.information(self, "Đang xử lý", "Hãy chờ thao tác hiện tại hoàn tất.")
            return
        super().reject()


class VoiceSearchCombo(QComboBox):
    """Editable voice selector with contains-search and an explicit selection."""

    def __init__(self, voices=None, selected_id=None, parent=None):
        super().__init__(parent)
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)
        self.setMaxVisibleItems(18)
        self._selected_id = None
        self._voices = []
        self.activated.connect(self._on_activated)
        self.lineEdit().textEdited.connect(self._on_text_edited)
        self.lineEdit().setPlaceholderText("Gõ tên/nước/locale rồi chọn…")
        self.set_voices(voices or [], selected_id)

    @staticmethod
    def _voice_label(voice):
        details = [voice.get("locale"), voice.get("country"), voice.get("desc")]
        if voice.get("gender") == "male":
            details.append("nam")
        elif voice.get("gender") == "female":
            details.append("nữ")
        suffix = " · ".join(str(value) for value in details if value)
        return f"{voice.get('name', voice.get('id', 'Giọng'))} — {suffix}" if suffix else voice.get("name", "Giọng")

    def set_voices(self, voices, selected_id=None):
        if selected_id is None:
            selected_id = self._selected_id
        self.blockSignals(True)
        self.clear()
        self._voices = list(voices)
        for voice in self._voices:
            self.addItem(self._voice_label(voice), voice.get("id"))
        completer = self.completer()
        if completer is not None:
            completer.setCaseSensitivity(Qt.CaseInsensitive)
            completer.setFilterMode(Qt.MatchContains)
            completer.setCompletionMode(QCompleter.PopupCompletion)
            popup = completer.popup()
            popup.setObjectName("VoiceCompleterPopup")
            popup.setMinimumWidth(560)
            popup.setStyleSheet(
                "QAbstractItemView {"
                f"background-color:{T.BG_0}; color:#ffffff; "
                f"border:2px solid {T.ACCENT}; padding:6px; outline:0;"
                "}"
                "QAbstractItemView::item {background-color:transparent; color:#ffffff; "
                "min-height:30px; padding:5px 8px;}"
                f"QAbstractItemView::item:hover {{background-color:{T.BG_3}; color:#ffffff;}}"
                f"QAbstractItemView::item:selected {{background-color:{T.ACCENT_DN}; color:#ffffff;}}"
            )
            palette = popup.palette()
            palette.setColor(QPalette.Base, QColor(T.BG_0))
            palette.setColor(QPalette.Text, QColor("#ffffff"))
            palette.setColor(QPalette.Highlight, QColor(T.ACCENT_DN))
            palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
            popup.setPalette(palette)
        self.blockSignals(False)
        self.set_voice_id(selected_id)

    def set_voice_id(self, voice_id):
        index = self.findData(voice_id) if voice_id else -1
        if index >= 0:
            self.setCurrentIndex(index)
            self._selected_id = voice_id
        else:
            self.setCurrentIndex(-1)
            self.clearEditText()
            self._selected_id = None

    def selected_voice_id(self):
        return self._selected_id

    def _on_activated(self, index):
        self._selected_id = self.itemData(index) if index >= 0 else None

    def _on_text_edited(self, _text):
        self._selected_id = None


class BatchTTSPanel(QWidget):
    """Batch narration table embedded as the main input area. Each row = one
    item (its own text + voice + output folder); after all items are generated
    the SRT stage runs. Replaces the old single 'text to read' box."""

    startRequested = Signal(dict)
    previewVoiceRequested = Signal(str)   # voice_id to audition
    playResultRequested = Signal(str)     # generated voice.mp3 path to play

    def __init__(self, voices, default_voice_id=None, parent=None, favorite_ids=None,
                 gemini_key_getter=None):
        super().__init__(parent)
        self._voices = list(voices)
        self._default_voice_id = default_voice_id
        self._favorite_ids = list(favorite_ids or [])
        self._row_sequence = 0
        self._busy = False
        self._result_paths = {}   # row_key -> generated mp3 path
        # -- nhận diện ngôn ngữ bằng Gemini (không có suy đoán cục bộ) --
        self._gemini_key_getter = gemini_key_getter
        self._gemini_thread = None
        self._gemini_worker = None
        self._gemini_rescan = False    # có hàng mới sửa trong lúc đang gọi API
        self._gemini_interactive = False
        self._gemini_rows = {}         # row_id gửi đi -> row_key trong bảng
        self._gemini_texts = {}        # row_id gửi đi -> văn bản đã gửi
        self._gemini_timer = QTimer(self)
        self._gemini_timer.setSingleShot(True)
        self._gemini_timer.timeout.connect(self._run_gemini_scan)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        outer.addWidget(self._hint(
            "Mỗi mục = một văn bản + một giọng. Ngôn ngữ do Gemini xác nhận rồi tự chọn "
            "giọng phù hợp. Sinh xong tất cả rồi tạo SRT. "
            f"Tối đa {_vi_number(MAX_CHARS_PER_CHUNK)} ký tự/lượt."
        ))

        controls = QHBoxLayout(); controls.setSpacing(8)
        self.add_blank_btn = QPushButton("＋ Thêm mục")
        self.add_blank_btn.setObjectName("Ghost")
        self.add_blank_btn.clicked.connect(lambda _checked=False: self.add_row())
        self.add_files_btn = QPushButton("Nhập nhiều file TXT (mỗi file = 1 mục)…")
        self.add_files_btn.setObjectName("Primary")
        self.add_files_btn.clicked.connect(self._choose_text_files)
        self.clear_btn = QPushButton("Xóa tất cả")
        self.clear_btn.setObjectName("Ghost")
        self.clear_btn.clicked.connect(self._clear_rows)
        self.detect_btn = QPushButton("Nhận diện lại ngôn ngữ (Gemini)")
        self.detect_btn.setObjectName("Ghost")
        self.detect_btn.setToolTip(
            "Gửi tất cả văn bản trong bảng tới Gemini trong MỘT request để xác nhận "
            "ngôn ngữ, rồi tự chọn giọng. Cần Gemini API key trong «Cài đặt»."
        )
        self.detect_btn.clicked.connect(self._detect_all_now)
        controls.addWidget(self.add_blank_btn)
        controls.addWidget(self.add_files_btn)
        controls.addWidget(self.clear_btn)
        controls.addWidget(self.detect_btn)
        controls.addStretch(1)
        outer.addLayout(controls)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([
            "#", "Nguồn", "Văn bản", "Giọng — gõ để tìm rồi chọn",
            "Trạng thái", "Nghe KQ", "Xóa",
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Interactive)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        header.setSectionResizeMode(5, QHeaderView.Fixed)
        header.setSectionResizeMode(6, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 44)
        self.table.setColumnWidth(1, 150)
        self.table.setColumnWidth(5, 62)
        self.table.setColumnWidth(6, 48)
        outer.addWidget(self.table, 1)

        output_row = QHBoxLayout(); output_row.setSpacing(8)
        output_row.addWidget(QLabel("Thư mục lưu:"))
        self.output_dir = QLineEdit(os.path.join(OUT_DIR, "batch_tts"))
        self.output_dir.setReadOnly(True)
        self.output_btn = QPushButton("Chọn folder…")
        self.output_btn.setObjectName("Ghost")
        self.output_btn.clicked.connect(self._choose_output_dir)
        output_row.addWidget(self.output_dir, 1)
        output_row.addWidget(self.output_btn)
        outer.addLayout(output_row)

        bottom = QHBoxLayout(); bottom.setSpacing(10)
        self.summary_lbl = QLabel("Chưa bắt đầu.")
        self.summary_lbl.setObjectName("Hint")
        self.start_btn = QPushButton("Bắt đầu: sinh tất cả mục → tạo SRT")
        self.start_btn.setObjectName("Primary")
        self.start_btn.setMinimumHeight(42)
        self.start_btn.clicked.connect(self._request_start)
        bottom.addWidget(self.summary_lbl, 1)
        bottom.addWidget(self.start_btn)
        outer.addLayout(bottom)
        self.add_row()

    @staticmethod
    def _hint(text):
        label = QLabel(text)
        label.setObjectName("Hint")
        label.setWordWrap(True)
        return label

    def set_voices(self, voices, default_voice_id=None, favorite_ids=None):
        self._voices = list(voices)
        if default_voice_id:
            self._default_voice_id = default_voice_id
        if favorite_ids is not None:
            self._favorite_ids = list(favorite_ids)
        for row in range(self.table.rowCount()):
            combo = self._combo_for_row(row)
            if isinstance(combo, VoiceSearchCombo):
                combo.set_voices(self._voices, combo.selected_voice_id())
                item = self.table.item(row, 0)
                if item and not bool(combo.property("manual_override")):
                    QTimer.singleShot(0, lambda key=item.data(Qt.UserRole): self._auto_assign_voice(key))

    def add_row(
        self, source_path="", text="", default_voice_id=None,
        manual_voice=None, detected_lang=None,
    ):
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setRowHeight(row, 126)
        self._row_sequence += 1
        row_key = f"tts_row_{self._row_sequence}"
        number = QTableWidgetItem(str(row + 1))
        number.setData(Qt.UserRole, row_key)
        number.setTextAlignment(Qt.AlignCenter)
        self.table.setItem(row, 0, number)

        source = QPushButton(os.path.basename(source_path) if source_path else "Chọn TXT…")
        source.setObjectName("Ghost")
        source.setToolTip(source_path or "Chưa chọn file TXT")
        source.setProperty("source_path", source_path)
        source.clicked.connect(lambda _=False, key=row_key: self._pick_file_for_row(key))
        self.table.setCellWidget(row, 1, source)

        editor = QPlainTextEdit()
        editor.setPlaceholderText("Nhập/dán văn bản trực tiếp, hoặc nạp file từ cột Nguồn…")
        editor.setPlainText(text)
        self.table.setCellWidget(row, 2, editor)

        # Voice cell = searchable combo + ▶ audition button.
        voice_cell = QWidget()
        vlay = QHBoxLayout(voice_cell)
        vlay.setContentsMargins(0, 0, 0, 0); vlay.setSpacing(4)
        combo = VoiceSearchCombo(
            self._voices,
            default_voice_id,
        )
        combo.setProperty(
            "manual_override",
            bool(default_voice_id) if manual_voice is None else bool(manual_voice),
        )
        combo.setProperty("detected_lang", detected_lang or "")
        combo.activated.connect(lambda _=0, key=row_key: self._voice_selected_manually(key))
        preview = QPushButton()
        preview.setIcon(T.svg_icon("play", T.TEXT)); preview.setObjectName("Ghost")
        preview.setFixedWidth(34); preview.setToolTip("Nghe thử giọng đang chọn")
        preview.setCursor(Qt.PointingHandCursor)
        preview.clicked.connect(lambda _=False, key=row_key: self._preview_row_voice(key))
        vlay.addWidget(combo, 1); vlay.addWidget(preview)
        voice_cell._voice_combo = combo
        self.table.setCellWidget(row, 3, voice_cell)

        status = QLabel("Chờ")
        status.setObjectName("Hint")
        status.setWordWrap(True)
        self.table.setCellWidget(row, 4, status)

        listen = QPushButton()
        listen.setIcon(T.svg_icon("play", T.TEXT)); listen.setObjectName("Ghost")
        listen.setToolTip("Nghe thử kết quả (voice.mp3) sau khi sinh xong")
        listen.setEnabled(False)
        listen.setCursor(Qt.PointingHandCursor)
        listen.clicked.connect(lambda _=False, key=row_key: self._play_row_result(key))
        self.table.setCellWidget(row, 5, listen)

        remove = QPushButton("×")
        remove.setObjectName("Danger")
        remove.setToolTip("Xóa hàng")
        remove.clicked.connect(lambda _=False, key=row_key: self._remove_row(key))
        self.table.setCellWidget(row, 6, remove)
        editor.textChanged.connect(lambda key=row_key: self._schedule_row_detection(key))
        if text:
            QTimer.singleShot(0, lambda key=row_key: self._schedule_row_detection(key))
        return row_key

    def _combo_for_row(self, row):
        cell = self.table.cellWidget(row, 3)
        return getattr(cell, "_voice_combo", None)

    def _preview_row_voice(self, row_key):
        row = self.row_for_key(row_key)
        if row < 0:
            return
        combo = self._combo_for_row(row)
        voice_id = combo.selected_voice_id() if combo else None
        if voice_id:
            self.previewVoiceRequested.emit(voice_id)

    def _play_row_result(self, row_key):
        path = self._result_paths.get(row_key)
        if path:
            self.playResultRequested.emit(path)

    def set_row_result(self, row_key, mp3_path):
        """Enable the row's 'listen result' button once its voice.mp3 exists."""
        self._result_paths[row_key] = mp3_path
        row = self.row_for_key(row_key)
        if row < 0:
            return
        button = self.table.cellWidget(row, 5)
        if isinstance(button, QPushButton):
            button.setEnabled(bool(mp3_path) and os.path.isfile(mp3_path) and not self._busy)

    def _pick_file_for_row(self, row_key):
        row = self.row_for_key(row_key)
        if row < 0:
            return
        source = self.table.cellWidget(row, 1)
        current = str(source.property("source_path") or "") if source else ""
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn file TXT",
            os.path.dirname(current) if current else APP_DIR,
            "TXT (*.txt);;Văn bản hỗ trợ (*.txt *.md *.srt *.vtt *.docx)",
        )
        if filename:
            self._load_file_into_row(row_key, filename)

    def _load_file_into_row(self, row_key, filename):
        row = self.row_for_key(row_key)
        if row < 0:
            return
        try:
            text = read_text_file(filename)
        except Exception as exc:
            QMessageBox.critical(self, "Không đọc được TXT", str(exc))
            return
        source = self.table.cellWidget(row, 1)
        editor = self.table.cellWidget(row, 2)
        if isinstance(source, QPushButton):
            source.setText(os.path.basename(filename))
            source.setToolTip(filename)
            source.setProperty("source_path", filename)
        if isinstance(editor, QPlainTextEdit):
            editor.setPlainText(text)
        self._schedule_row_detection(row_key)

    # -- nhận diện ngôn ngữ: luôn hỏi Gemini, không suy đoán cục bộ ----------
    def _schedule_row_detection(self, row_key):
        """Văn bản vừa đổi → đánh dấu hàng chờ và hẹn một lượt gọi Gemini gộp."""
        row = self.row_for_key(row_key)
        if row < 0:
            return
        editor = self.table.cellWidget(row, 2)
        combo = self._combo_for_row(row)
        if not isinstance(editor, QPlainTextEdit) or not isinstance(combo, VoiceSearchCombo):
            return
        text = editor.toPlainText().strip()
        snapshot = text[:GEMINI_TEXT_CHARS]
        if (
            text
            and snapshot == str(combo.property("analyzed_text") or "")
            and str(combo.property("lang_state") or "")
        ):
            # Phần văn bản dùng để nhận diện không đổi → chỉ cập nhật số ký tự/đoạn.
            self._auto_assign_voice(row_key)
            return
        combo.setProperty("analyzed_text", "")
        combo.setProperty("lang_state", "pending" if text else "")
        self._auto_assign_voice(row_key)
        if text:
            self._gemini_timer.start(GEMINI_DETECT_DELAY_MS)

    def _detect_all_now(self):
        """Nút bấm tay: gửi lại toàn bộ bảng cho Gemini trong một request."""
        self._gemini_timer.stop()
        has_text = False
        for row in range(self.table.rowCount()):
            editor = self.table.cellWidget(row, 2)
            combo = self._combo_for_row(row)
            item = self.table.item(row, 0)
            if not (isinstance(editor, QPlainTextEdit) and isinstance(combo, VoiceSearchCombo) and item):
                continue
            if editor.toPlainText().strip():
                combo.setProperty("analyzed_text", "")
                combo.setProperty("lang_state", "pending")
                has_text = True
                self._auto_assign_voice(item.data(Qt.UserRole))
        if not has_text:
            QMessageBox.warning(self, "Chưa có văn bản",
                                "Hãy nhập văn bản hoặc nạp file cho ít nhất một mục.")
            return
        self._run_gemini_scan(interactive=True)

    def _gemini_api_key(self):
        if not self._gemini_key_getter:
            return ""
        try:
            return (self._gemini_key_getter() or "").strip()
        except Exception:
            return ""

    def _run_gemini_scan(self, interactive=False):
        if self._gemini_thread is not None:
            self._gemini_rescan = True   # xong request hiện tại sẽ quét tiếp
            return
        pending = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            editor = self.table.cellWidget(row, 2)
            combo = self._combo_for_row(row)
            if not (item and isinstance(editor, QPlainTextEdit) and isinstance(combo, VoiceSearchCombo)):
                continue
            if str(combo.property("lang_state") or "") != "pending":
                continue
            text = editor.toPlainText().strip()
            row_key = item.data(Qt.UserRole)
            if not text:
                combo.setProperty("lang_state", "")
                self._auto_assign_voice(row_key)
                continue
            pending.append((row_key, text))
        if not pending:
            return

        api_key = self._gemini_api_key()
        if not api_key:
            for row_key, _ in pending:
                self._set_row_language(row_key, "nokey",
                                       note="Chưa có Gemini API key trong «Cài đặt»")
            if interactive:
                QMessageBox.warning(
                    self, "Thiếu API key",
                    "Hãy nhập Gemini API key trong «Cài đặt» để nhận diện ngôn ngữ."
                )
            return

        self._gemini_rows = {}
        self._gemini_texts = {}
        payload = []
        for index, (row_key, text) in enumerate(pending, 1):
            self._gemini_rows[index] = row_key
            self._gemini_texts[index] = text[:GEMINI_TEXT_CHARS]
            payload.append({"row_id": index, "text": text})
            self._set_row_language(row_key, "running")
        self._gemini_interactive = bool(interactive)
        self.detect_btn.setEnabled(False)
        self.detect_btn.setText("Đang hỏi Gemini…")

        thread = QThread(self)
        worker = GeminiLanguageWorker(api_key, payload)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.succeeded.connect(self._apply_gemini_languages)
        worker.failed.connect(self._gemini_languages_failed)
        worker.succeeded.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._gemini_scan_finished)
        self._gemini_thread = thread
        self._gemini_worker = worker
        thread.start()

    def _row_text_snapshot(self, row_key):
        row = self.row_for_key(row_key)
        editor = self.table.cellWidget(row, 2) if row >= 0 else None
        if not isinstance(editor, QPlainTextEdit):
            return None
        return editor.toPlainText().strip()[:GEMINI_TEXT_CHARS]

    def _apply_gemini_languages(self, results):
        by_id = {int(item["row_id"]): item for item in results}
        for index, row_key in (self._gemini_rows or {}).items():
            item = by_id.get(index)
            sent = (self._gemini_texts or {}).get(index, "")
            if self._row_text_snapshot(row_key) != sent:
                continue   # văn bản đã đổi khi đang chờ → giữ trạng thái mới, quét lại
            if not item:
                self._set_row_language(row_key, "failed", note="Gemini thiếu kết quả cho mục này")
                continue
            confidence = float(item["confidence"])
            if bool(item["mixed"]):
                state = "mixed"
            elif confidence < GEMINI_MIN_CONFIDENCE:
                state = "low"
            else:
                state = "ok"
            self._set_row_language(
                row_key, state, lang=item["lang"], name=item["name"],
                locale=item["locale"], confidence=confidence, analyzed_text=sent,
            )

    def _gemini_languages_failed(self, message):
        for index, row_key in (self._gemini_rows or {}).items():
            if self._row_text_snapshot(row_key) != (self._gemini_texts or {}).get(index, ""):
                continue   # hàng đã sửa trong lúc chờ → để lượt quét sau xử lý
            self._set_row_language(row_key, "failed", note=message)
        if getattr(self, "_gemini_interactive", False):
            QMessageBox.critical(self, "Lỗi Gemini API", message)

    def _gemini_scan_finished(self):
        self._gemini_worker = None
        self._gemini_thread = None
        self._gemini_interactive = False
        self._gemini_rows = {}
        self._gemini_texts = {}
        self.detect_btn.setText("Nhận diện lại ngôn ngữ (Gemini)")
        self.detect_btn.setEnabled(not self._busy)
        if self._gemini_rescan:
            self._gemini_rescan = False
            self._gemini_timer.start(GEMINI_DETECT_DELAY_MS)

    def _set_row_language(self, row_key, state, lang="", name="", locale="",
                          confidence=0.0, note="", analyzed_text=""):
        row = self.row_for_key(row_key)
        if row < 0:
            return
        combo = self._combo_for_row(row)
        if not isinstance(combo, VoiceSearchCombo):
            return
        combo.setProperty("lang_state", state)
        combo.setProperty("lang_note", note)
        if state in ("ok", "low", "mixed"):
            combo.setProperty("detected_lang", lang)
            combo.setProperty("detected_locale", locale)
            combo.setProperty("lang_name", name)
            combo.setProperty("lang_conf", float(confidence))
            combo.setProperty("analyzed_text", analyzed_text)
        elif state not in ("running",):
            combo.setProperty("detected_lang", "")
            combo.setProperty("detected_locale", "")
            combo.setProperty("lang_name", "")
            combo.setProperty("lang_conf", 0.0)
        self._auto_assign_voice(row_key)

    def is_detecting(self):
        return self._gemini_thread is not None and self._gemini_thread.isRunning()

    @staticmethod
    def _voice_language(voice):
        language = str(voice.get("lang") or "").lower().strip()
        if language:
            return {"fil": "tl", "nb": "no", "cmn": "zh"}.get(language, language)
        language = str(voice.get("locale") or "").split("-")[0].lower()
        return {"fil": "tl", "nb": "no", "cmn": "zh"}.get(language, language)

    @staticmethod
    def _voice_locale(voice):
        return str(voice.get("locale") or "").strip().replace("_", "-").lower()

    def _default_voice_for_language(self, language, locale=""):
        """Ưu tiên: yêu thích đúng locale → yêu thích cùng ngôn ngữ → giọng mặc
        định → thư viện đúng locale → thư viện cùng ngôn ngữ."""
        language = str(language or "").lower()
        locale = str(locale or "").strip().replace("_", "-").lower()
        by_id = {voice.get("id"): voice for voice in self._voices}
        favorites = [by_id[key] for key in self._favorite_ids if by_id.get(key)]

        def pick(pool, exact_locale):
            for voice in pool:
                if self._voice_language(voice) != language:
                    continue
                if exact_locale and self._voice_locale(voice) != locale:
                    continue
                return voice
            return None

        if locale:
            found = pick(favorites, True)
            if found:
                return found, True
        found = pick(favorites, False)
        if found:
            return found, True
        active = by_id.get(self._default_voice_id)
        if active and self._voice_language(active) == language:
            return active, False
        if locale:
            found = pick(self._voices, True)
            if found:
                return found, False
        return pick(self._voices, False), False

    def _row_stats(self, text):
        chunks = split_text_for_tts(text, MAX_CHARS_PER_CHUNK) if text.strip() else []
        return len(text.strip()), len(chunks)

    def _auto_assign_voice(self, row_key):
        """Áp kết luận ngôn ngữ của Gemini vào hàng: chọn giọng + viết trạng thái.

        Hàm này KHÔNG tự đoán ngôn ngữ; nó chỉ đọc kết quả Gemini đã lưu trên
        combo (``lang_state``/``detected_lang``/``lang_conf``)."""
        row = self.row_for_key(row_key)
        if row < 0:
            return
        editor = self.table.cellWidget(row, 2)
        combo = self._combo_for_row(row)
        if not isinstance(editor, QPlainTextEdit) or not isinstance(combo, VoiceSearchCombo):
            return
        text = editor.toPlainText().strip()
        char_count, chunk_count = self._row_stats(text)
        if not text:
            combo.setProperty("lang_state", "")
            combo.setProperty("detected_lang", "")
            combo.setProperty("analyzed_text", "")
            self.set_row_status(row_key, "queued", "Chưa nhập văn bản hoặc nạp file")
            return
        size = (
            f"{_vi_number(char_count)} ký tự / {chunk_count} đoạn theo câu "
            f"(tối đa {_vi_number(MAX_CHARS_PER_CHUNK)})"
        )
        state = str(combo.property("lang_state") or "")
        language = str(combo.property("detected_lang") or "")
        name = str(combo.property("lang_name") or "") or language.upper()
        percent = int(round(float(combo.property("lang_conf") or 0.0) * 100))
        note = str(combo.property("lang_note") or "")
        manual = bool(combo.property("manual_override"))
        picked = self._voice_by_id_local(combo.selected_voice_id())
        picked_name = picked.get("name") or picked.get("id") or "chưa chọn giọng"

        if state in ("pending", "running"):
            self.set_row_status(row_key, "queued", f"Gemini đang xác nhận ngôn ngữ… · {size}")
            return
        if state == "nokey":
            self.set_row_status(
                row_key, "error",
                f"{note} → chọn giọng thủ công ({picked_name}) · {size}")
            return
        if state == "failed":
            self.set_row_status(
                row_key, "error",
                f"Gemini lỗi: {note} → chọn giọng thủ công ({picked_name}) · {size}")
            return
        if state == "mixed":
            self.set_row_status(
                row_key, "error",
                f"Gemini: văn bản nhiều ngôn ngữ → chọn giọng thủ công ({picked_name}) · {size}")
            return
        if state == "low":
            self.set_row_status(
                row_key, "error",
                f"Gemini không chắc ({name} {percent}%) → chọn giọng thủ công "
                f"({picked_name}) · {size}")
            return
        if state != "ok" or not language:
            self.set_row_status(row_key, "queued", f"Chưa nhận diện ngôn ngữ · {size}")
            return

        if not manual:
            voice, is_favorite = self._default_voice_for_language(
                language, str(combo.property("detected_locale") or "")
            )
            if voice:
                combo.set_voice_id(voice.get("id"))
                source = "yêu thích" if is_favorite else "thư viện"
                message = (
                    f"{name} {percent}% (Gemini) · mặc định {source}: "
                    f"{voice.get('name', voice.get('id'))} · {size}"
                )
                combo.setToolTip(message)
                self.set_row_status(row_key, "queued", message)
                return
            self.set_row_status(
                row_key, "error",
                f"{name} {percent}% (Gemini) · thư viện chưa có giọng tiếng {name} "
                f"→ chọn giọng thủ công · {size}")
            return
        self.set_row_status(
            row_key, "queued",
            f"{name} {percent}% (Gemini) · chọn tay: {picked_name} · {size}",
        )

    def _voice_by_id_local(self, voice_id):
        return next((voice for voice in self._voices if voice.get("id") == voice_id), {})

    def _voice_selected_manually(self, row_key):
        row = self.row_for_key(row_key)
        if row < 0:
            return
        combo = self._combo_for_row(row)
        if not isinstance(combo, VoiceSearchCombo):
            return
        combo.setProperty("manual_override", True)
        self._auto_assign_voice(row_key)

    def _choose_text_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Chọn nhiều file văn bản",
            APP_DIR,
            "Văn bản (*.txt *.md *.srt *.vtt *.docx);;TXT (*.txt);;Tất cả (*.*)",
        )
        errors = []
        for filename in files:
            try:
                text = read_text_file(filename)
                self.add_row(filename, text, None, manual_voice=False)
            except Exception as exc:
                errors.append(f"{os.path.basename(filename)}: {exc}")
        if errors:
            QMessageBox.warning(self, "Một số file không đọc được", "\n".join(errors[:12]))
        self._drop_initial_empty_row()

    def _drop_initial_empty_row(self):
        if self.table.rowCount() <= 1:
            return
        editor = self.table.cellWidget(0, 2)
        source = self.table.cellWidget(0, 1)
        if (
            isinstance(editor, QPlainTextEdit)
            and not editor.toPlainText().strip()
            and isinstance(source, QPushButton)
            and not source.property("source_path")
        ):
            self.table.removeRow(0)
            self._renumber()

    def _choose_output_dir(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Chọn thư mục lưu các mục 001, 002…", self.output_dir.text() or OUT_DIR
        )
        if folder:
            self.output_dir.setText(folder)

    def _remove_row(self, row_key):
        if self._busy:
            return
        row = self.row_for_key(row_key)
        if row >= 0:
            self.table.removeRow(row)
        if not self.table.rowCount():
            self.add_row()
        self._renumber()

    def _clear_rows(self):
        if self._busy:
            return
        self.table.setRowCount(0)
        self.add_row()

    def _renumber(self):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item:
                item.setText(str(row + 1))

    def row_for_key(self, row_key):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.UserRole) == row_key:
                return row
        return -1

    def collect_rows(self):
        rows = []
        invalid = 0
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            source = self.table.cellWidget(row, 1)
            editor = self.table.cellWidget(row, 2)
            voice = self._combo_for_row(row)
            row_key = item.data(Qt.UserRole) if item else f"row_{row}"
            text = editor.toPlainText().strip() if isinstance(editor, QPlainTextEdit) else ""
            source_path = str(source.property("source_path") or "") if isinstance(source, QPushButton) else ""
            voice_id = voice.selected_voice_id() if isinstance(voice, VoiceSearchCombo) else None
            if not text:
                self.set_row_status(row_key, "error", "Thiếu văn bản")
                invalid += 1
                continue
            if not voice_id:
                self.set_row_status(row_key, "error", "Hãy gõ tìm kiếm rồi chọn một giọng")
                invalid += 1
                continue
            rows.append({
                "row_key": row_key,
                "source_path": source_path,
                "source_name": os.path.basename(source_path) if source_path else f"muc_{row + 1:03d}",
                "text": text,
                "voice_id": voice_id,
                "detected_lang": str(voice.property("detected_lang") or "") if isinstance(voice, VoiceSearchCombo) else "",
                "manual_voice": bool(voice.property("manual_override")) if isinstance(voice, VoiceSearchCombo) else False,
                "table_row": row,
            })
        return rows, invalid

    def _request_start(self):
        rows, invalid = self.collect_rows()
        if invalid or not rows:
            QMessageBox.warning(
                self, "Chưa đủ dữ liệu",
                "Mỗi hàng phải có văn bản và một giọng đã chọn từ danh sách."
            )
            return
        # Groq config (keys/model/words/workers) is supplied by the main window
        # from the Settings dialog; the panel only owns the items + output dir.
        self.startRequested.emit({
            "rows": rows,
            "output_root": self.output_dir.text().strip(),
        })

    def set_row_status(self, row_key, state, message):
        row = self.row_for_key(row_key)
        if row < 0:
            return
        label = self.table.cellWidget(row, 4)
        if not isinstance(label, QLabel):
            return
        colors = {
            "queued": T.TEXT_DIM,
            "tts_running": T.ACCENT,
            "tts_done": T.GOOD,
            "srt_running": T.ACCENT,
            "done": T.GOOD,
            "error": T.BAD,
        }
        label.setText(message)
        label.setStyleSheet(f"color:{colors.get(state, T.TEXT_DIM)};")

    def set_busy(self, busy):
        self._busy = bool(busy)
        self.add_blank_btn.setEnabled(not busy)
        self.add_files_btn.setEnabled(not busy)
        self.clear_btn.setEnabled(not busy)
        self.detect_btn.setEnabled(not busy and self._gemini_thread is None)
        self.output_btn.setEnabled(not busy)
        self.start_btn.setEnabled(not busy)
        self.start_btn.setText(
            "Đang xử lý voice/SRT…" if busy else "Bắt đầu: sinh tất cả mục → tạo SRT"
        )
        for row in range(self.table.rowCount()):
            for column in (1, 2, 3, 6):
                widget = self.table.cellWidget(row, column)
                if widget:
                    widget.setEnabled(not busy)
            # Result-play buttons stay enabled only where an mp3 already exists.
            listen = self.table.cellWidget(row, 5)
            if isinstance(listen, QPushButton):
                item = self.table.item(row, 0)
                key = item.data(Qt.UserRole) if item else None
                path = self._result_paths.get(key)
                listen.setEnabled(bool(path) and os.path.isfile(path) and not busy)


class SettingsDialog(QDialog):
    """Central settings: Groq API keys, Gemini API key, SRT options."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Cài đặt")
        self.setMinimumWidth(560)
        self.setModal(True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 18)
        outer.setSpacing(10)

        title = QLabel("CÀI ĐẶT")
        title.setObjectName("CardTitle")
        outer.addWidget(title)

        # -- Groq --
        outer.addWidget(QLabel("Groq API keys — mỗi dòng một key (tạo phụ đề SRT):"))
        self.groq_keys = QPlainTextEdit()
        self.groq_keys.setPlaceholderText("gsk_xxx...\ngsk_yyy...")
        self.groq_keys.setMinimumHeight(110)
        self.groq_keys.setStyleSheet("font-family:Consolas,monospace;")
        outer.addWidget(self.groq_keys)
        outer.addWidget(self._hint(
            f"App tự xoay vòng key · tối đa {GROQ_MAX_RPM} request/phút mỗi key."
        ))

        # -- Gemini --
        outer.addWidget(QLabel(
            "Gemini API key — xác nhận ngôn ngữ để tự chọn giọng (bảng đọc + clone):"
        ))
        self.gemini_key = QLineEdit()
        self.gemini_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.gemini_key.setPlaceholderText("Dán Gemini API key…")
        outer.addWidget(self.gemini_key)

        # -- SRT options --
        grid = QGridLayout(); grid.setHorizontalSpacing(10); grid.setVerticalSpacing(10)
        grid.addWidget(QLabel("Model:"), 0, 0)
        self.groq_model = QComboBox()
        self.groq_model.addItem("Whisper Large v3 Turbo — nhanh", "whisper-large-v3-turbo")
        self.groq_model.addItem("Whisper Large v3 — chính xác hơn", "whisper-large-v3")
        grid.addWidget(self.groq_model, 0, 1)
        grid.addWidget(QLabel("Số từ/cue:"), 0, 2)
        self.words_per_cue = QSpinBox(); self.words_per_cue.setRange(1, 50); self.words_per_cue.setValue(1)
        grid.addWidget(self.words_per_cue, 0, 3)
        grid.addWidget(QLabel("Luồng SRT:"), 1, 0)
        self.srt_workers = QSpinBox(); self.srt_workers.setRange(1, 16)
        self.srt_workers.setValue(min(os.cpu_count() or 4, 4))
        grid.addWidget(self.srt_workers, 1, 1)
        grid.setColumnStretch(1, 1); grid.setColumnStretch(3, 1)
        outer.addLayout(grid)

        buttons = QHBoxLayout(); buttons.addStretch(1)
        close_btn = QPushButton("Đóng"); close_btn.setObjectName("Ghost")
        close_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Lưu"); save_btn.setObjectName("Primary")
        save_btn.clicked.connect(self.accept)
        buttons.addWidget(close_btn); buttons.addWidget(save_btn)
        outer.addLayout(buttons)

    @staticmethod
    def _hint(text):
        label = QLabel(text)
        label.setObjectName("Hint")
        label.setWordWrap(True)
        return label

    def groq_key_text(self):
        return self.groq_keys.toPlainText().strip()

    def gemini_key_text(self):
        return self.gemini_key.text().strip()

    def get_config(self):
        return {
            "groq_keys": self.groq_key_text(),
            "gemini_key": self.gemini_key_text(),
            "groq_model": self.groq_model.currentData(),
            "words_per_cue": self.words_per_cue.value(),
            "srt_workers": self.srt_workers.value(),
        }

    def apply_config(self, groq_keys=None, gemini_key=None, groq_model=None,
                     words_per_cue=None, srt_workers=None):
        if groq_keys is not None:
            self.groq_keys.setPlainText(groq_keys)
        if gemini_key is not None:
            self.gemini_key.setText(gemini_key)
        if groq_model:
            index = self.groq_model.findData(groq_model)
            if index >= 0:
                self.groq_model.setCurrentIndex(index)
        if words_per_cue is not None:
            self.words_per_cue.setValue(int(words_per_cue))
        if srt_workers is not None:
            self.srt_workers.setValue(int(srt_workers))


class GroqBatchSrtWorker(QObject):
    progress = Signal(dict)
    finished = Signal(dict)

    def __init__(self, items, api_key_text, model_id, words_per_cue, max_workers):
        super().__init__()
        self.items = list(items)
        self.api_key_text = api_key_text
        self.model_id = model_id
        self.words_per_cue = max(1, int(words_per_cue))
        self.max_workers = max(1, int(max_workers))

    @Slot()
    def run(self):
        from groq_srt import RateLimitedKeyPool, parse_api_keys, process_audio_to_srt

        keys = parse_api_keys(self.api_key_text)
        self.api_key_text = ""
        success = 0
        failures = []
        try:
            # Hard cap: 20 requests per minute per Groq key.
            pool = RateLimitedKeyPool(keys, max_per_minute=GROQ_MAX_RPM)

            def process(item):
                row_key = item.get("row_key")
                self.progress.emit({
                    "row_key": row_key,
                    "state": "srt_running",
                    "message": "Đang gửi Groq lấy timestamp từng từ…",
                })

                def log(message):
                    self.progress.emit({
                        "row_key": row_key,
                        "state": "srt_running",
                        "message": message,
                        "log": message,
                    })

                result = process_audio_to_srt(
                    item["mp3_path"],
                    item["srt_path"],
                    pool,
                    self.model_id,
                    self.words_per_cue,
                    log,
                )
                return item, result

            workers = min(self.max_workers, max(1, len(self.items)))
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {executor.submit(process, item): item for item in self.items}
                for future in as_completed(futures):
                    item = futures[future]
                    try:
                        _item, result = future.result()
                        success += 1
                        self.progress.emit({
                            "row_key": item.get("row_key"),
                            "state": "done",
                            "message": f"Hoàn tất • voice.mp3 + voice.srt ({result['cue_count']} cue)",
                            "log": f"✓ SRT: {result['srt_path']}",
                        })
                    except Exception as exc:
                        failures.append({"row_key": item.get("row_key"), "error": str(exc)})
                        self.progress.emit({
                            "row_key": item.get("row_key"),
                            "state": "error",
                            "message": f"MP3 xong, SRT lỗi: {exc}",
                            "log": f"✗ SRT {item.get('output_dir')}: {exc}",
                        })
        except Exception as exc:
            for item in self.items:
                failures.append({"row_key": item.get("row_key"), "error": str(exc)})
                self.progress.emit({
                    "row_key": item.get("row_key"),
                    "state": "error",
                    "message": f"MP3 xong, SRT lỗi: {exc}",
                    "log": f"✗ SRT: {exc}",
                })
        self.finished.emit({
            "success": success,
            "failed": len(failures),
            "failures": failures,
        })


# ------------------------------------------------------------- main window ---
class MainWindow(QMainWindow):
    loadRequested     = Signal(str, str, str)
    batchCloneRequested = Signal(list)
    batchTTSRequested = Signal(dict)

    def __init__(self):
        super().__init__()
        self.settings = QSettings(SETTINGS_FILE, QSettings.Format.IniFormat)
        self._last_saved_gemini_key = None
        self._last_saved_groq_keys = None
        self.setWindowTitle("OmniVoice Studio — GPU TTS & Voice Cloning")
        self.resize(1280, 820)
        self.setMinimumSize(1080, 700)

        self._model_ready = False
        self._active_voice_id = None
        self._voices = []
        self._voice_by_id = {}
        self._voice_rows = {}
        self._star_btns = {}
        self._favorites = self._load_favorites()
        self.batch_dialog = None
        self.batch_panel = None
        self.settings_dialog = None
        self._pending_batch_srt = None
        self._batch_tts_voice_failures = 0
        self._srt_thread = None
        self._srt_worker = None

        self._build_engine()
        self._build_toolbar()
        self._build_ui()
        self._build_statusbar()
        self._load_voice_library()
        self._restore_settings()
        self._detect_device()

        self._settings_timer = QTimer(self)
        self._settings_timer.setInterval(5000)
        self._settings_timer.timeout.connect(self._save_settings)
        self._settings_timer.start()

        # Tự động tải model ngay khi mở app — chạy trên luồng nền, không chặn UI.
        QTimer.singleShot(300, self._auto_load_model)

    # -- engine thread ------------------------------------------------------
    def _build_engine(self):
        self.thread = QThread(self)
        self.engine = Engine()
        self.engine.moveToThread(self.thread)
        self.thread.start()
        self.loadRequested.connect(self.engine.load)
        self.batchCloneRequested.connect(self.engine.clone_batch)
        self.batchTTSRequested.connect(self.engine.synthesize_batch)
        self.engine.status.connect(self._on_status)
        self.engine.log.connect(self._append_log)
        self.engine.loaded.connect(self._on_loaded)
        self.engine.batchProgress.connect(self._on_batch_progress)
        self.engine.batchFinished.connect(self._on_batch_finished)
        self.engine.batchTTSProgress.connect(self._on_batch_tts_progress)
        self.engine.batchTTSFinished.connect(self._on_batch_tts_finished)
        self.engine.failed.connect(self._on_failed)
        self.engine.busy.connect(self._on_busy)

    # -- toolbar ------------------------------------------------------------
    def _build_toolbar(self):
        tb = QToolBar()
        tb.setIconSize(QSize(20, 20))
        tb.setMovable(False)
        self.addToolBar(tb)
        title = QLabel("  OmniVoice Studio")
        f = QFont("Segoe UI", 12); f.setBold(True)
        title.setFont(f); tb.addWidget(title)
        sub = QLabel("  ·  600+ ngôn ngữ · nhân bản giọng · chạy GPU  ")
        sub.setStyleSheet(f"color:{T.TEXT_FAINT};"); tb.addWidget(sub)
        spacer = QWidget(); spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)

        self.settings_btn = QPushButton("  Cài đặt  ")
        self.settings_btn.setObjectName("Primary")
        self.settings_btn.setIcon(T.svg_icon("gear", "#ffffff"))
        self.settings_btn.setCursor(Qt.PointingHandCursor)
        self.settings_btn.setToolTip("Groq API · Gemini API · tuỳ chọn SRT")
        self.settings_btn.clicked.connect(self._show_settings)
        tb.addWidget(self.settings_btn)
        tb.addSeparator()

        self.act_load = QAction(T.svg_icon("download", T.TEXT), "Tải lại model", self)
        self.act_load.triggered.connect(self._load_model); tb.addAction(self.act_load)
        act_out = QAction(T.svg_icon("folder", T.TEXT), "Thư mục xuất", self)
        act_out.triggered.connect(self._open_out_dir); tb.addAction(act_out)
        act_info = QAction(T.svg_icon("info", T.TEXT), "Giới thiệu", self)
        act_info.triggered.connect(self._about); tb.addAction(act_info)

    # -- central UI ---------------------------------------------------------
    def _build_ui(self):
        self.main_split = QSplitter(Qt.Horizontal)
        self.main_split.setHandleWidth(10)
        self.main_split.setChildrenCollapsible(False)
        self.main_split.addWidget(self._build_left())
        self.main_split.addWidget(self._build_right_tabs())
        self.main_split.setStretchFactor(0, 1)
        self.main_split.setStretchFactor(1, 0)
        self.main_split.setSizes([720, 520])

        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(14, 14, 14, 8)
        lay.setSpacing(12)
        lay.addWidget(self.main_split, 1)
        self.setCentralWidget(container)

    def _build_left(self):
        wrap = QWidget()
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        card_wrap, card_lay = card("Danh sách cần đọc (hàng loạt)")
        self.batch_panel = BatchTTSPanel(
            self._voices,
            default_voice_id=self._active_voice_id,
            favorite_ids=self._favorites,
            gemini_key_getter=lambda: self._ensure_settings_dialog().gemini_key_text(),
        )
        self.batch_panel.startRequested.connect(self._start_batch_tts)
        self.batch_panel.previewVoiceRequested.connect(self._preview_voice_by_id)
        self.batch_panel.playResultRequested.connect(self._play_audio_file)
        card_lay.addWidget(self.batch_panel, 1)
        lay.addWidget(card_wrap, 1)
        return wrap

    # -- right tabs ---------------------------------------------------------
    def _build_right_tabs(self):
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(460)
        self.tabs.addTab(self._build_voice_tab(), "  Giọng nói  ")
        self.tabs.addTab(self._build_params_tab(), "  Tham số  ")
        self.tabs.addTab(self._build_log_tab(), "  Nhật ký  ")
        return self.tabs

    def _build_voice_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        # ---- Voice library (clone from library) ----
        self.clone_panel = QWidget()
        cl = QVBoxLayout(self.clone_panel)
        cl.setContentsMargins(0, 0, 0, 0); cl.setSpacing(10)

        self.search = QLineEdit()
        self.search.setPlaceholderText("🔎  Tìm theo nước / locale (vd: miền Bắc, Mỹ, Nhật, en-US)…")
        self.search.textChanged.connect(self._filter_voices)
        cl.addWidget(self.search)

        self.active_voice_lbl = QLabel("«Sử dụng» = đặt giọng mặc định cho mục mới.")
        self.active_voice_lbl.setObjectName("Hint"); self.active_voice_lbl.setWordWrap(True)
        cl.addWidget(self.active_voice_lbl)

        cl.addWidget(self._mini_label("⭐ Yêu thích"))
        fav_wrap = QWidget()
        self.fav_layout = QGridLayout(fav_wrap)
        self.fav_layout.setContentsMargins(0, 0, 0, 0); self.fav_layout.setSpacing(6)
        cl.addWidget(fav_wrap)

        self.all_lbl = self._mini_label("Tất cả giọng")
        cl.addWidget(self.all_lbl)
        lib_scroll = QScrollArea()
        lib_scroll.setWidgetResizable(True)
        lib_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lib_scroll.setFrameShape(QFrame.Shape.NoFrame)
        lib_inner = QWidget()
        self.lib_list = QVBoxLayout(lib_inner)
        self.lib_list.setContentsMargins(0, 0, 6, 0); self.lib_list.setSpacing(6)
        lib_scroll.setWidget(lib_inner)
        cl.addWidget(lib_scroll, 1)

        brow = QHBoxLayout(); brow.setSpacing(8)
        brefresh = QPushButton("  Làm mới"); brefresh.setObjectName("Ghost")
        brefresh.setIcon(T.svg_icon("reset", T.TEXT)); brefresh.clicked.connect(self._load_voice_library)
        brow.addWidget(brefresh); brow.addStretch(1)
        cl.addLayout(brow)
        bbatch = QPushButton("Thêm giọng vào thư viện — clone hàng loạt…")
        bbatch.setObjectName("Primary")
        bbatch.setCursor(Qt.PointingHandCursor)
        bbatch.clicked.connect(self._show_batch_clone)
        cl.addWidget(bbatch)
        lay.addWidget(self.clone_panel, 1)

        return page

    def _build_params_tab(self):
        page = QWidget()
        page.setObjectName("ParamsContent")
        page.setMinimumWidth(420)
        page.setMinimumHeight(720)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(12, 12, 12, 12); lay.setSpacing(12)

        hw_card, hw = card("Phần cứng")
        grid = QGridLayout(); grid.setHorizontalSpacing(10); grid.setVerticalSpacing(10)
        grid.addWidget(self._mini_label("Thiết bị"), 0, 0)
        self.device_box = QComboBox(); self.device_box.addItems(["cuda:0 (GPU)", "cpu"])
        grid.addWidget(self.device_box, 0, 1)
        grid.addWidget(self._mini_label("Độ chính xác"), 1, 0)
        self.dtype_box = QComboBox(); self.dtype_box.addItems(["float16 (nhanh)", "float32 (chuẩn)"])
        grid.addWidget(self.dtype_box, 1, 1)
        grid.addWidget(self._mini_label("Model"), 2, 0)
        self.model_box = QLineEdit(DEFAULT_MODEL)
        grid.addWidget(self.model_box, 2, 1)
        grid.setColumnStretch(1, 1)
        hw.addLayout(grid)
        self.gpu_lbl = QLabel("Đang dò thiết bị…"); self.gpu_lbl.setObjectName("Hint")
        hw.addWidget(self.gpu_lbl)
        lay.addWidget(hw_card)

        gp_card, gp = card("Tham số tổng hợp")
        self.step_lbl = QLabel("Số bước khuếch tán: 40"); self.step_lbl.setObjectName("Section")
        self.step_slider = QSlider(Qt.Horizontal); self.step_slider.setRange(8, 100)
        self.step_slider.setValue(40)
        self.step_slider.valueChanged.connect(lambda v: self.step_lbl.setText(f"Số bước khuếch tán: {v}"))
        gp.addWidget(self.step_lbl); gp.addWidget(self.step_slider)
        gp.addWidget(self._hint("Ít bước = nhanh hơn · Nhiều bước = mượt hơn"))

        self.cfg_lbl = QLabel("Độ bám prompt (CFG): 1.6"); self.cfg_lbl.setObjectName("Section")
        self.cfg_slider = QSlider(Qt.Horizontal); self.cfg_slider.setRange(10, 50)
        self.cfg_slider.setValue(16)
        self.cfg_slider.valueChanged.connect(lambda v: self.cfg_lbl.setText(f"Độ bám prompt (CFG): {v/10:.1f}"))
        gp.addWidget(self.cfg_lbl); gp.addWidget(self.cfg_slider)

        self.speed_lbl = QLabel("Tốc độ nói: 0.95×"); self.speed_lbl.setObjectName("Section")
        self.speed_slider = QSlider(Qt.Horizontal); self.speed_slider.setRange(50, 200)
        self.speed_slider.setValue(95)
        self.speed_slider.valueChanged.connect(lambda v: self.speed_lbl.setText(f"Tốc độ nói: {v/100:.2f}×"))
        gp.addWidget(self.speed_lbl); gp.addWidget(self.speed_slider)

        self.volume_lbl = QLabel("Âm lượng đầu ra: 50% (dịu)"); self.volume_lbl.setObjectName("Section")
        self.volume_slider = QSlider(Qt.Horizontal); self.volume_slider.setRange(20, 100)
        self.volume_slider.setValue(50)
        self.volume_slider.valueChanged.connect(
            lambda v: self.volume_lbl.setText(f"Âm lượng đầu ra: {v}%" + (" (dịu)" if v <= 60 else "")))
        gp.addWidget(self.volume_lbl); gp.addWidget(self.volume_slider)

        drow = QHBoxLayout()
        self.dur_check = QCheckBox("Cố định thời lượng (giây)")
        self.dur_spin = QDoubleSpinBox(); self.dur_spin.setRange(1.0, 60.0)
        self.dur_spin.setValue(10.0); self.dur_spin.setSingleStep(0.5); self.dur_spin.setEnabled(False)
        self.dur_check.toggled.connect(self.dur_spin.setEnabled)
        drow.addWidget(self.dur_check); drow.addStretch(1); drow.addWidget(self.dur_spin)
        gp.addLayout(drow)

        self.norm_check = QCheckBox("Chuẩn hoá văn bản (số → chữ · cần WeTextProcessing)")
        self.norm_check.setChecked(False)
        self.norm_check.setToolTip("Cần gói WeTextProcessing (khó cài trên Windows). "
                                   "Nếu thiếu, app tự bỏ qua bước này.")
        gp.addWidget(self.norm_check)
        lay.addWidget(gp_card)

        lay.addStretch(1)
        scroll = QScrollArea()
        scroll.setObjectName("ParamsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        return scroll

    def _build_log_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(12, 12, 12, 12)
        self.log_view = QPlainTextEdit(); self.log_view.setReadOnly(True)
        self.log_view.setStyleSheet(
            f"font-family:Consolas,monospace; font-size:12px; color:{T.TEXT_DIM};")
        lay.addWidget(self.log_view)
        return page

    def _build_statusbar(self):
        sb = QStatusBar(); self.setStatusBar(sb)
        self.status_lbl = QLabel("  Sẵn sàng."); sb.addWidget(self.status_lbl, 1)
        self.progress = QProgressBar(); self.progress.setRange(0, 0)
        self.progress.setFixedWidth(180); self.progress.setVisible(False)
        sb.addPermanentWidget(self.progress)

    def _mini_label(self, text):
        l = QLabel(text); l.setObjectName("Section"); return l

    def _hint(self, text):
        l = QLabel(text); l.setObjectName("Hint"); l.setWordWrap(True); return l

    # -- device detection ---------------------------------------------------
    def _detect_device(self):
        def check():
            try:
                import torch
                if torch.cuda.is_available():
                    name = torch.cuda.get_device_name(0)
                    total = torch.cuda.get_device_properties(0).total_memory / 1e9
                    self.gpu_lbl.setText(f"● GPU: {name} · {total:.1f} GB · CUDA sẵn sàng")
                    self.gpu_lbl.setStyleSheet(f"color:{T.GOOD};")
                else:
                    self.gpu_lbl.setText("● Không thấy GPU CUDA — sẽ chạy CPU (chậm).")
                    self.gpu_lbl.setStyleSheet(f"color:{T.WARN};")
                    self.device_box.setCurrentText("cpu")
            except Exception:
                self.gpu_lbl.setText("PyTorch chưa cài xong — sẽ kiểm tra khi tải model.")
                self.gpu_lbl.setStyleSheet(f"color:{T.TEXT_FAINT};")
        QTimer.singleShot(200, check)

    # -- favorites persistence ---------------------------------------------
    def _load_favorites(self):
        try:
            with open(FAV_FILE, encoding="utf-8") as f:
                data = json.load(f)
                return list(data) if isinstance(data, list) else []
        except Exception:
            return []

    def _save_favorites(self):
        try:
            with open(FAV_FILE, "w", encoding="utf-8") as f:
                json.dump(self._favorites, f, ensure_ascii=False, indent=2)
        except Exception as e:
            self._append_log(f"Không lưu được yêu thích: {e}")

    # -- voice library ------------------------------------------------------
    def _load_voice_library(self):
        while self.lib_list.count():
            w = self.lib_list.takeAt(0).widget()
            if w:
                w.deleteLater()
        self._voice_rows = {}; self._star_btns = {}
        self._voices = []; self._voice_by_id = {}
        manifest = os.path.join(VOICES_DIR, "voices.json")
        if not os.path.exists(manifest):
            msg = QLabel("Chưa có giọng mẫu.\nChạy make_voices.py để tạo thư viện.")
            msg.setObjectName("Hint"); msg.setWordWrap(True); self.lib_list.addWidget(msg)
            self._rebuild_favorites(); return
        try:
            with open(manifest, encoding="utf-8") as f:
                self._voices = json.load(f)
        except Exception as e:
            self._append_log(f"Lỗi đọc voices.json: {e}"); return
        self._voice_by_id = {v["id"]: v for v in self._voices}
        self._country_count = len({v.get("country") for v in self._voices if v.get("country")})
        # drop stale favorites (ids no longer present)
        self._favorites = [i for i in self._favorites if i in self._voice_by_id]
        for v in self._voices:
            self.lib_list.addWidget(self._voice_row(v))
        self.lib_list.addStretch(1)
        scope = f" · {self._country_count} quốc gia/vùng" if self._country_count else ""
        self.all_lbl.setText(f"Tất cả giọng ({len(self._voices)}{scope})")
        self._rebuild_favorites()
        if self._active_voice_id:
            self._highlight_voice(self._active_voice_id)
        if self.batch_panel is not None:
            self.batch_panel.set_voices(
                self._voices, self._active_voice_id, self._favorites
            )

    def _voice_row(self, v):
        row = QWidget(); row.setObjectName("VoiceRow")
        self._style_row(row, False)
        h = QHBoxLayout(row); h.setContentsMargins(10, 6, 8, 6); h.setSpacing(8)
        icon = QLabel(); icon.setPixmap(T.svg_icon("voice", T.ACCENT, 18).pixmap(18, 18))
        h.addWidget(icon)
        col = QVBoxLayout(); col.setSpacing(0)
        name = QLabel(v.get("name", v["id"])); name.setStyleSheet("font-weight:600;")
        desc = QLabel(v.get("desc", "")); desc.setObjectName("Hint")
        # Long multilingual labels must yield space to the fixed action buttons.
        # Ignored horizontal size hints keep "Sử dụng" visible at 1280px.
        name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        desc.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        col.addWidget(name); col.addWidget(desc)
        h.addLayout(col, 1)
        star = QPushButton("★" if v["id"] in self._favorites else "☆")
        star.setObjectName("Star"); star.setCursor(Qt.PointingHandCursor)
        star.setToolTip("Thêm/bỏ yêu thích")
        star.clicked.connect(lambda _=0, vv=v: self._toggle_favorite(vv))
        self._star_btns[v["id"]] = star
        bplay = QPushButton(); bplay.setIcon(T.svg_icon("play", T.TEXT)); bplay.setObjectName("Ghost")
        bplay.setFixedWidth(38); bplay.setToolTip("Nghe thử"); bplay.setCursor(Qt.PointingHandCursor)
        bplay.clicked.connect(lambda _=0, vv=v: self._preview_voice(vv))
        # Keep the primary action obvious and wide enough to remain visible when
        # the voice-library pane is narrow.  The previous small "Dùng" ghost
        # button blended into the row and looked as if it was missing.
        buse = QPushButton("Sử dụng")
        buse.setObjectName("Primary")
        buse.setFixedWidth(92)
        buse.setToolTip("Chọn giọng này để tổng hợp")
        buse.setCursor(Qt.PointingHandCursor)
        buse.clicked.connect(lambda _=0, vv=v: self._select_voice(vv))
        h.addWidget(star); h.addWidget(bplay); h.addWidget(buse)
        self._voice_rows[v["id"]] = row
        return row

    def _style_row(self, row, active):
        border = T.ACCENT if active else T.BORDER
        bg = T.BG_3 if active else T.BG_2
        row.setStyleSheet("QWidget#VoiceRow{border:1px solid %s;border-radius:8px;background:%s;}" % (border, bg))

    def _highlight_voice(self, active_id):
        for vid, row in self._voice_rows.items():
            self._style_row(row, vid == active_id)

    def _filter_voices(self, text):
        q = text.strip().lower()
        shown = 0
        for vid, row in self._voice_rows.items():
            v = self._voice_by_id.get(vid, {})
            hay = " ".join([
                v.get("id", ""), v.get("name", ""), v.get("desc", ""), v.get("country", ""),
                v.get("region", ""), v.get("locale", ""), v.get("provider_voice", ""),
            ]).lower()
            vis = (q in hay) if q else True
            row.setVisible(vis); shown += int(vis)
        scope = f" · {getattr(self, '_country_count', 0)} quốc gia/vùng"
        self.all_lbl.setText(f"Tất cả giọng ({shown}/{len(self._voices)})" if q
                             else f"Tất cả giọng ({len(self._voices)}{scope})")

    def _rebuild_favorites(self):
        while self.fav_layout.count():
            w = self.fav_layout.takeAt(0).widget()
            if w:
                w.deleteLater()
        favs = [self._voice_by_id[i] for i in self._favorites if i in self._voice_by_id]
        if not favs:
            h = QLabel("Chưa có. Bấm ☆ ở danh sách để thêm giọng vào đây.")
            h.setObjectName("Hint"); h.setWordWrap(True)
            self.fav_layout.addWidget(h, 0, 0, 1, 2); return
        for i, v in enumerate(favs):
            b = QPushButton("★ " + v.get("name", v["id"]))
            b.setObjectName("Chip"); b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=0, vv=v: self._select_voice(vv))
            self.fav_layout.addWidget(b, i // 2, i % 2)

    def _toggle_favorite(self, v):
        vid = v["id"]
        if vid in self._favorites:
            self._favorites.remove(vid)
        else:
            self._favorites.append(vid)
        self._save_favorites()
        if vid in self._star_btns:
            self._star_btns[vid].setText("★" if vid in self._favorites else "☆")
        self._rebuild_favorites()
        if self.batch_panel is not None:
            self.batch_panel.set_voices(
                self._voices, self._active_voice_id, self._favorites
            )

    def _select_voice(self, v):
        """Set the default voice used for new / unassigned rows in the table."""
        self._active_voice_id = v["id"]
        lock_note = ""
        if v.get("language_lock") == "vi":
            lock_note = " · chỉ tiếng Việt"
        if v.get("gender") == "male":
            lock_note += " · nam"
        self.active_voice_lbl.setText(
            "✓ Giọng mặc định: " + v.get("name", v["id"]) + lock_note
        )
        self.active_voice_lbl.setStyleSheet(f"color:{T.GOOD};")
        self._highlight_voice(v["id"])
        if self.batch_panel is not None:
            self.batch_panel.set_voices(self._voices, v["id"], self._favorites)

    def _preview_voice(self, v):
        wav = os.path.join(VOICES_DIR, v.get("wav", ""))
        if not os.path.exists(wav) or not HAVE_SF:
            return
        try:
            data, sr = _sf.read(wav, dtype="float32", always_2d=False)
            if data.ndim > 1:
                data = data.mean(axis=1)
            self._play_array(data, sr)
        except Exception as e:
            self._append_log(f"Không phát được giọng mẫu: {e}")

    def _preview_voice_by_id(self, voice_id):
        voice = self._voice_by_id.get(voice_id)
        if voice:
            self._preview_voice(voice)

    def _play_audio_file(self, path):
        """Play a generated result (voice.mp3) so the user can audition a row."""
        if not path or not os.path.isfile(path):
            self._append_log("Chưa có file kết quả để nghe.")
            return
        data, sr = self._decode_audio_file(path)
        if data is None:
            return
        if data.ndim > 1:
            data = data.mean(axis=1)
        self._play_array(data, sr)

    def _decode_audio_file(self, path):
        """Return (float32 samples, sr). Try soundfile, then ffmpeg for MP3."""
        if HAVE_SF:
            try:
                data, sr = _sf.read(path, dtype="float32", always_2d=False)
                return data, sr
            except Exception:
                pass
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self._append_log("Cần soundfile (hỗ trợ MP3) hoặc ffmpeg để nghe kết quả.")
            return None, None
        try:
            run_kwargs = {}
            if os.name == "nt":
                run_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            proc = subprocess.run(
                [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                 "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"],
                capture_output=True, check=False, **run_kwargs,
            )
            if proc.returncode != 0 or not proc.stdout:
                raise RuntimeError((proc.stderr or b"").decode("utf-8", "replace")[:400])
            return np.frombuffer(proc.stdout, dtype=np.float32).copy(), SAMPLE_RATE
        except Exception as exc:
            self._append_log(f"Không giải mã được audio để nghe: {exc}")
            return None, None

    # -- model / generation -------------------------------------------------
    def _device_str(self):
        return "cpu" if "cpu" in self.device_box.currentText() else "cuda:0"

    def _dtype_str(self):
        return "float16" if "float16" in self.dtype_box.currentText() else "float32"

    def _load_model(self):
        self._append_log(f"→ Tải model {self.model_box.text().strip()}")
        self.loadRequested.emit(self.model_box.text().strip() or DEFAULT_MODEL,
                                self._device_str(), self._dtype_str())

    def _auto_load_model(self):
        """Tải model tự động lúc khởi động (bỏ qua nếu đã sẵn sàng)."""
        if self._model_ready:
            return
        self._on_status("Đang tự động tải model…")
        self._load_model()

    def _show_batch_clone(self):
        self._ensure_batch_dialog()
        self.batch_dialog.show()
        self.batch_dialog.raise_()
        self.batch_dialog.activateWindow()

    def _ensure_batch_dialog(self):
        if self.batch_dialog is None:
            self.batch_dialog = BatchCloneDialog(
                self,
                gemini_key_getter=lambda: self._ensure_settings_dialog().gemini_key_text(),
            )
            self.batch_dialog.cloneRequested.connect(self._start_batch_clone)
        return self.batch_dialog

    def _ensure_settings_dialog(self):
        if self.settings_dialog is None:
            self.settings_dialog = SettingsDialog(self)
            # First run: seed Groq keys from the legacy phude config if present.
            if not self.settings.contains("batch_tts/groq_api_keys"):
                legacy = r"D:\WORK\YOUTUBE\TOOL\CODE\code\phude_config.json"
                try:
                    with open(legacy, "r", encoding="utf-8") as legacy_file:
                        data = json.load(legacy_file)
                    keys = data.get("api_keys") if isinstance(data, dict) else []
                    keys = [str(key).strip() for key in (keys or []) if str(key).strip()]
                    if keys:
                        self.settings_dialog.groq_keys.setPlainText("\n".join(keys))
                        self._last_saved_groq_keys = "\n".join(keys)
                except Exception:
                    pass
        return self.settings_dialog

    def _show_settings(self):
        dialog = self._ensure_settings_dialog()
        if dialog.exec():
            # Persist immediately so keys survive even before the autosave tick.
            self._save_settings()
            self._on_status("Đã lưu cài đặt Groq API.")

    def _restore_settings(self):
        s = self.settings
        geometry = s.value("window/geometry")
        if geometry:
            self.restoreGeometry(geometry)
        splitter = s.value("window/splitter")
        if splitter:
            self.main_split.restoreState(splitter)

        self.model_box.setText(str(s.value("engine/model", DEFAULT_MODEL)))
        self.device_box.setCurrentText(str(s.value("engine/device", "cuda:0 (GPU)")))
        self.dtype_box.setCurrentText(str(s.value("engine/dtype", "float16 (nhanh)")))
        self.step_slider.setValue(int(s.value("generation/steps", 40)))
        self.cfg_slider.setValue(int(s.value("generation/cfg_x10", 16)))
        self.speed_slider.setValue(int(s.value("generation/speed_x100", 95)))
        self.volume_slider.setValue(int(s.value("generation/volume", 50)))
        self.dur_check.setChecked(s.value("generation/duration_enabled", False, type=bool))
        self.dur_spin.setValue(float(s.value("generation/duration", 10.0)))
        self.norm_check.setChecked(s.value("generation/normalize_text", False, type=bool))

        self.search.setText(str(s.value("library/search", "")))

        active_id = str(s.value("library/active_voice_id", ""))
        if active_id in self._voice_by_id:
            self._select_voice(self._voice_by_id[active_id])

        self.tabs.setCurrentIndex(max(0, min(2, int(s.value("ui/tab", 0)))))

        # Batch clone dialog (creating library voices) — restored on demand.
        rows_json = str(s.value("batch/rows_json", ""))
        if rows_json:
            dialog = self._ensure_batch_dialog()
            try:
                rows = json.loads(rows_json)
                if isinstance(rows, list):
                    dialog.import_state(rows)
            except Exception as exc:
                self._append_log(f"Không khôi phục được bảng clone: {exc}")
        batch_geometry = s.value("batch/geometry")
        if batch_geometry and self.batch_dialog is not None:
            self.batch_dialog.restoreGeometry(batch_geometry)

        # Danh sách cần đọc KHÔNG được khôi phục — chỉ nhớ thư mục lưu.
        self.batch_panel.output_dir.setText(
            str(s.value("batch_tts/output_dir", self.batch_panel.output_dir.text()))
        )

        # Groq API keys + SRT options → Settings dialog.
        groq_encrypted = str(s.value("batch_tts/groq_api_keys", ""))
        dialog = self._ensure_settings_dialog()
        dialog.apply_config(
            groq_model=str(s.value("batch_tts/groq_model", "whisper-large-v3-turbo")),
            words_per_cue=int(s.value("batch_tts/words_per_cue", 1)),
            srt_workers=int(s.value("batch_tts/srt_workers", min(os.cpu_count() or 4, 4))),
        )
        if groq_encrypted:
            try:
                from secure_store import unprotect_secret
                restored_keys = unprotect_secret(groq_encrypted)
                dialog.apply_config(groq_keys=restored_keys)
                self._last_saved_groq_keys = restored_keys
            except Exception as exc:
                self._append_log(f"Không giải mã được Groq API key: {exc}")
        else:
            self._last_saved_groq_keys = dialog.groq_key_text()

        # Gemini API key → Settings dialog (di trú từ khoá batch/ cũ nếu còn).
        gemini_encrypted = (
            str(s.value("batch_tts/gemini_api_key", ""))
            or str(s.value("batch/gemini_api_key", ""))
        )
        if gemini_encrypted:
            try:
                from secure_store import unprotect_secret
                restored_gemini = unprotect_secret(gemini_encrypted)
                dialog.apply_config(gemini_key=restored_gemini)
                self._last_saved_gemini_key = restored_gemini
            except Exception as exc:
                self._append_log(f"Không giải mã được Gemini API key: {exc}")
        else:
            self._last_saved_gemini_key = dialog.gemini_key_text()

    def _save_settings(self):
        s = self.settings
        s.setValue("window/geometry", self.saveGeometry())
        s.setValue("window/splitter", self.main_split.saveState())
        s.setValue("ui/tab", self.tabs.currentIndex())
        s.setValue("engine/model", self.model_box.text())
        s.setValue("engine/device", self.device_box.currentText())
        s.setValue("engine/dtype", self.dtype_box.currentText())
        s.setValue("generation/steps", self.step_slider.value())
        s.setValue("generation/cfg_x10", self.cfg_slider.value())
        s.setValue("generation/speed_x100", self.speed_slider.value())
        s.setValue("generation/volume", self.volume_slider.value())
        s.setValue("generation/duration_enabled", self.dur_check.isChecked())
        s.setValue("generation/duration", self.dur_spin.value())
        s.setValue("generation/normalize_text", self.norm_check.isChecked())
        s.setValue("library/search", self.search.text())
        s.setValue("library/active_voice_id", self._active_voice_id or "")
        if self.batch_panel is not None:
            # Danh sách cần đọc KHÔNG được lưu; dọn khoá cũ nếu còn sót lại.
            s.remove("batch_tts/rows_json")
            s.setValue("batch_tts/output_dir", self.batch_panel.output_dir.text().strip())
        if self.settings_dialog is not None:
            config = self.settings_dialog.get_config()
            s.setValue("batch_tts/groq_model", config["groq_model"])
            s.setValue("batch_tts/words_per_cue", config["words_per_cue"])
            s.setValue("batch_tts/srt_workers", config["srt_workers"])
            groq_keys = config["groq_keys"]
            if groq_keys != self._last_saved_groq_keys:
                if groq_keys:
                    try:
                        from secure_store import protect_secret
                        s.setValue("batch_tts/groq_api_keys", protect_secret(groq_keys))
                        self._last_saved_groq_keys = groq_keys
                    except Exception as exc:
                        self._append_log(f"Không lưu được Groq API key an toàn: {exc}")
                else:
                    s.remove("batch_tts/groq_api_keys")
                    self._last_saved_groq_keys = ""
            gemini_key = config["gemini_key"]
            if gemini_key != self._last_saved_gemini_key:
                if gemini_key:
                    try:
                        from secure_store import protect_secret
                        s.setValue("batch_tts/gemini_api_key", protect_secret(gemini_key))
                        self._last_saved_gemini_key = gemini_key
                    except Exception as exc:
                        self._append_log(f"Không lưu được Gemini API key an toàn: {exc}")
                else:
                    s.remove("batch_tts/gemini_api_key")
                    self._last_saved_gemini_key = ""
            s.remove("batch/gemini_api_key")  # dọn khoá Gemini ở vị trí cũ
        if self.batch_dialog is not None:
            s.setValue(
                "batch/rows_json",
                json.dumps(self.batch_dialog.export_state(), ensure_ascii=False),
            )
            s.setValue("batch/geometry", self.batch_dialog.saveGeometry())
        s.sync()

    @staticmethod
    def _detect_batch_locale(text):
        if re.search(r"[\uac00-\ud7af]", text):
            return "ko-KR"
        if re.search(r"[\u3040-\u30ff]", text):
            return "ja-JP"
        if re.search(r"[\u0400-\u052f]", text):
            return "ru-RU"
        if re.search(r"[\u3400-\u9fff]", text):
            return "zh-CN"
        if _looks_like_vietnamese(text):
            return "vi-VN"
        return "en-US"

    @staticmethod
    def _clone_slug(name):
        value = name.lower().replace("đ", "d")
        value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
        value = re.sub(r"[^a-z0-9]+", "_", value).strip("_") or "voice"
        return "clone_" + value[:72]

    def _start_batch_clone(self, rows):
        if not self._model_ready:
            QMessageBox.information(
                self, "Chưa tải model",
                "Hãy bấm «Tải model» trước, sau đó bấm «Clone lần lượt» lại."
            )
            return
        used_ids = set(self._voice_by_id)
        jobs = []
        for row in rows:
            locale = row.get("locale") or "auto"
            if locale == "auto":
                locale = self._detect_batch_locale(row["text"])
            locale = locale.strip()
            base_id = self._clone_slug(row["name"])
            voice_id = base_id; suffix = 2
            while voice_id in used_ids:
                voice_id = f"{base_id}_{suffix}"; suffix += 1
            used_ids.add(voice_id)
            country, region = LOCALE_META.get(locale, (locale, ""))
            jobs.append({
                **row, "id": voice_id, "locale": locale,
                "lang": locale.split("-")[0].lower(),
                "country": country, "region": region,
            })
            self.batch_dialog.set_row_status(row["row_key"], "queued", "Đã xếp hàng")
        self.batch_dialog.set_busy(True)
        self.batchCloneRequested.emit(jobs)

    def _on_batch_progress(self, info):
        if self.batch_dialog is not None:
            self.batch_dialog.set_row_status(
                info.get("row_key"), info.get("state", "queued"), info.get("message", "")
            )
        self._append_log(info.get("log", info.get("message", "")))

    def _on_batch_finished(self, info):
        success = int(info.get("success", 0)); failed = int(info.get("failed", 0))
        if self.batch_dialog is not None:
            failed += int(self.batch_dialog.preflight_failed)
            self.batch_dialog.set_busy(False)
            self.batch_dialog.summary_lbl.setText(
                f"Hoàn tất: {success} giọng thành công · {failed} hàng lỗi."
            )
        self._load_voice_library()
        self._on_status(f"Clone hàng loạt xong: {success} thành công, {failed} lỗi.")
        if self.batch_dialog is not None:
            QMessageBox.information(
                self.batch_dialog, "Đã clone xong",
                f"Đã thêm {success} giọng vào thư viện.\nCó {failed} hàng lỗi."
            )

    def _start_batch_tts(self, request_data):
        dialog = self.batch_panel
        if not self._model_ready:
            QMessageBox.information(
                self, "Chưa tải model",
                "Hãy bấm «Tải model» trên thanh công cụ trước khi bắt đầu sinh hàng loạt."
            )
            return
        from groq_srt import parse_api_keys

        settings = self._ensure_settings_dialog()
        groq_config = settings.get_config()
        api_key_text = str(groq_config.get("groq_keys") or "").strip()
        if not parse_api_keys(api_key_text):
            QMessageBox.warning(
                self, "Thiếu Groq API",
                "Hãy mở «Cài đặt» trên thanh công cụ và nhập ít nhất một Groq API key "
                "(mỗi dòng một key)."
            )
            self._show_settings()
            return
        output_value = str(request_data.get("output_root") or "").strip()
        if not output_value:
            QMessageBox.warning(self, "Thiếu thư mục", "Hãy chọn thư mục lưu dữ liệu.")
            return
        output_root = os.path.abspath(output_value)
        try:
            os.makedirs(output_root, exist_ok=True)
        except Exception as exc:
            QMessageBox.critical(self, "Không tạo được thư mục", str(exc))
            return
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            QMessageBox.critical(self, "Thiếu FFmpeg", "Không tìm thấy ffmpeg/ffprobe trong PATH.")
            return

        existing_numbers = []
        try:
            for name in os.listdir(output_root):
                path = os.path.join(output_root, name)
                if os.path.isdir(path) and re.fullmatch(r"\d+", name):
                    existing_numbers.append(int(name))
        except OSError:
            pass
        first_folder = max(existing_numbers, default=0) + 1

        shared = {
            "num_step": self.step_slider.value(),
            "guidance_scale": self.cfg_slider.value() / 10.0,
            "speed": self.speed_slider.value() / 100.0,
            "output_gain": self.volume_slider.value() / 100.0,
            "normalize_text": self.norm_check.isChecked(),
        }
        if self.dur_check.isChecked():
            shared["duration"] = self.dur_spin.value()

        jobs = []
        preflight_failed = 0
        for position, row in enumerate(request_data.get("rows") or [], 1):
            row_key = row.get("row_key")
            voice = self._voice_by_id.get(row.get("voice_id"))
            if not voice:
                dialog.set_row_status(row_key, "error", "Giọng đã chọn không còn trong thư viện")
                preflight_failed += 1
                continue
            text = str(row.get("text") or "").strip()
            if voice.get("language_lock") == "vi" and not _looks_like_vietnamese(text):
                dialog.set_row_status(
                    row_key, "error", f"{voice.get('name', 'Giọng')} chỉ dùng tiếng Việt"
                )
                preflight_failed += 1
                continue
            params = {**shared, "mode": "clone", "text": text}
            prompt_name = voice.get("pt")
            prompt_path = os.path.join(VOICES_DIR, prompt_name or "")
            if prompt_name and os.path.isfile(prompt_path):
                params["prompt_path"] = prompt_path
            else:
                wav_path = os.path.join(VOICES_DIR, voice.get("wav", ""))
                if not os.path.isfile(wav_path):
                    dialog.set_row_status(row_key, "error", "Giọng thiếu file .pt/.wav")
                    preflight_failed += 1
                    continue
                params["ref_audio"] = wav_path
                params["ref_text"] = voice.get("text", "")

            folder_index = first_folder + position - 1
            output_dir = os.path.join(output_root, f"{folder_index:03d}")
            jobs.append({
                "row_key": row_key,
                "folder_index": folder_index,
                "output_dir": output_dir,
                "source_path": row.get("source_path", ""),
                "source_name": row.get("source_name", ""),
                "voice_id": voice.get("id"),
                "voice_name": voice.get("name", voice.get("id")),
                "detected_lang": row.get("detected_lang", ""),
                "params": params,
            })
            dialog.set_row_status(row_key, "queued", f"Đã xếp hàng → {folder_index:03d}")

        if not jobs:
            QMessageBox.warning(self, "Không có mục hợp lệ", "Không có mục nào có thể sinh voice.")
            return
        self._pending_batch_srt = {
            "api_key_text": api_key_text,
            "model_id": groq_config.get("groq_model") or "whisper-large-v3-turbo",
            "words_per_cue": max(1, int(groq_config.get("words_per_cue", 1))),
            "max_workers": max(1, int(groq_config.get("srt_workers", 4))),
            "output_root": output_root,
        }
        self._batch_tts_voice_failures = preflight_failed
        dialog.set_busy(True)
        dialog.summary_lbl.setText(
            f"TTS: 0/{len(jobs)} • sau đó SRT {self._pending_batch_srt['max_workers']} luồng "
            f"(≤ {GROQ_MAX_RPM} req/phút/API)"
        )
        self._save_settings()
        self.batchTTSRequested.emit({"jobs": jobs, "output_root": output_root})

    def _on_batch_tts_progress(self, info):
        if self.batch_panel is not None:
            self.batch_panel.set_row_status(
                info.get("row_key"), info.get("state", "queued"), info.get("message", "")
            )
            # As soon as a row's voice.mp3 exists, let the user audition it.
            if info.get("state") == "tts_done" and info.get("mp3_path"):
                self.batch_panel.set_row_result(info.get("row_key"), info["mp3_path"])
        if info.get("log"):
            self._append_log(info["log"])

    def _on_batch_tts_finished(self, info):
        dialog = self.batch_panel
        items = list(info.get("items") or [])
        # Enable result playback for every finished item (belt and suspenders).
        for item in items:
            if item.get("mp3_path"):
                dialog.set_row_result(item.get("row_key"), item["mp3_path"])
        voice_failed = self._batch_tts_voice_failures + int(info.get("failed", 0))
        self._batch_tts_voice_failures = voice_failed
        if dialog is not None:
            dialog.summary_lbl.setText(
                f"TTS xong: {len(items)} thành công · {voice_failed} lỗi • đang bắt đầu SRT…"
            )
        if not items or not self._pending_batch_srt:
            if dialog is not None:
                dialog.set_busy(False)
                dialog.summary_lbl.setText(f"Kết thúc: 0 SRT · {voice_failed} lỗi TTS")
                QMessageBox.warning(
                    self, "Không có MP3 để tạo SRT",
                    f"Không mục nào sinh voice thành công. Có {voice_failed} mục lỗi."
                )
            self._pending_batch_srt = None
            return

        config = self._pending_batch_srt
        self._srt_thread = QThread(self)
        self._srt_worker = GroqBatchSrtWorker(
            items,
            config["api_key_text"],
            config["model_id"],
            config["words_per_cue"],
            config["max_workers"],
        )
        self._srt_worker.moveToThread(self._srt_thread)
        self._srt_thread.started.connect(self._srt_worker.run)
        self._srt_worker.progress.connect(self._on_batch_tts_progress)
        self._srt_worker.finished.connect(self._on_batch_srt_finished)
        self._srt_worker.finished.connect(self._srt_thread.quit)
        self._srt_worker.finished.connect(self._srt_worker.deleteLater)
        self._srt_thread.finished.connect(self._on_srt_thread_finished)
        self._on_status(
            f"Đang tạo SRT Groq cho {len(items)} MP3 bằng {config['max_workers']} luồng…"
        )
        self._srt_thread.start()

    def _on_batch_srt_finished(self, info):
        success = int(info.get("success", 0))
        srt_failed = int(info.get("failed", 0))
        total_failed = self._batch_tts_voice_failures + srt_failed
        dialog = self.batch_panel
        if dialog is not None:
            dialog.set_busy(False)
            dialog.summary_lbl.setText(
                f"Hoàn tất: {success} mục có MP3 + SRT · {total_failed} lỗi · bấm ▶ để nghe thử"
            )
        output_root = (self._pending_batch_srt or {}).get("output_root", "")
        self._on_status(f"Batch voice + SRT xong: {success} thành công, {total_failed} lỗi.")
        self._append_log(
            f"✓ Hoàn tất batch: {success} MP3+SRT · {total_failed} lỗi · {output_root}"
        )
        self._pending_batch_srt = None
        self._save_settings()
        QMessageBox.information(
            self,
            "Đã xử lý xong",
            f"Đã tạo {success} mục đầy đủ voice.mp3 + voice.srt.\n"
            f"Có {total_failed} mục lỗi.\n\nThư mục: {output_root}",
        )

    def _on_srt_thread_finished(self):
        if self._srt_thread is not None:
            self._srt_thread.deleteLater()
        self._srt_thread = None
        self._srt_worker = None

    # -- playback -----------------------------------------------------------
    def _play_array(self, arr, sr):
        if not HAVE_SD:
            QMessageBox.information(self, "Thiếu sounddevice",
                "Cần cài 'sounddevice' để phát trực tiếp.")
            return False
        try:
            _sd.stop(); _sd.play(arr, sr); return True
        except Exception as e:
            self._append_log(f"Lỗi phát audio: {e}"); return False

    def _open_out_dir(self):
        os.makedirs(OUT_DIR, exist_ok=True); os.startfile(OUT_DIR)

    # -- engine callbacks ---------------------------------------------------
    def _on_status(self, text):
        self.status_lbl.setText("  " + text)

    def _append_log(self, text):
        stamp = _dt.datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {text}")

    def _on_busy(self, busy):
        self.progress.setVisible(busy)
        self.progress.setRange(0, 0)
        if not busy:
            self.progress.setValue(0)
        self.act_load.setEnabled(not busy)

    def _on_loaded(self, info):
        self._model_ready = True
        gpu = info.get("gpu", info["device"])
        self.gpu_lbl.setText(f"● Sẵn sàng · {gpu} · {info['dtype']}")
        self.gpu_lbl.setStyleSheet(f"color:{T.GOOD};")
        self._append_log(f"✓ Model đã tải: {info['model']} ({info['device']}, {info['dtype']})")

    def _on_failed(self, msg):
        first_line = msg.splitlines()[0] if msg else "Lỗi không xác định"
        self._append_log("✗ " + first_line)
        self._on_status("✗ " + first_line)
        QMessageBox.critical(self, "Lỗi", msg)

    def _about(self):
        QMessageBox.information(self, "OmniVoice Studio",
            "OmniVoice Studio\n\n"
            "Giao diện PySide6 cho k2-fsa/OmniVoice — TTS đa ngôn ngữ (600+), "
            "nhân bản giọng, chạy trên GPU.\n\n"
            "• Giao diện chính: bảng «Danh sách cần đọc» — mỗi mục một giọng, "
            "sinh hàng loạt rồi lấy SRT bằng Groq.\n"
            "• «Cài đặt»: Groq API keys + Gemini API key + tuỳ chọn SRT.\n"
            "• Tab «Giọng nói»: tìm/chọn giọng mặc định, ⭐ yêu thích, nghe thử.\n"
            "• Tab «Tham số»: thiết bị, số bước, CFG, tốc độ…\n"
            "• Kết quả lưu theo thư mục 001, 002… Model: Apache-2.0.")

    def closeEvent(self, e):
        if (
            (self.batch_panel is not None and self.batch_panel._busy)
            or (self._srt_thread is not None and self._srt_thread.isRunning())
        ):
            QMessageBox.information(
                self, "Batch đang chạy",
                "Hãy chờ sinh voice và tạo SRT hoàn tất rồi đóng ứng dụng."
            )
            e.ignore()
            return
        gemini_thread = (
            getattr(self.batch_dialog, "_gemini_thread", None)
            if self.batch_dialog is not None else None
        )
        panel_detecting = (
            self.batch_panel is not None and self.batch_panel.is_detecting()
        )
        if panel_detecting or (gemini_thread is not None and gemini_thread.isRunning()):
            QMessageBox.information(
                self, "Gemini đang phân tích",
                "Hãy chờ nhận diện ngôn ngữ hoàn tất rồi đóng ứng dụng."
            )
            e.ignore()
            return
        try:
            self._save_settings()
            if HAVE_SD:
                _sd.stop()
            self.thread.quit(); self.thread.wait(2000)
        except Exception:
            pass
        super().closeEvent(e)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    app = QApplication(sys.argv)
    app.setStyleSheet(T.stylesheet())
    app.setApplicationName("OmniVoice Studio")
    win = MainWindow(); win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
