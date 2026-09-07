"""Cài đặt → Voice: thư viện giọng, giọng yêu thích, clone, và khoá API.

Ba thứ được giữ ở đây:

1. **Ghi settings.ini không được phá file của app VOICE.** File đó do QSettings
   ghi, còn giữ vị trí cửa sổ và bảng đọc hàng loạt; sửa khoá mà mất mấy dòng
   kia thì lần sau mở VOICE là mất sạch trạng thái.
2. **Giọng yêu thích giữ nguyên thứ tự.** ``voice_cli.py`` duyệt
   ``favorites.json`` từ trên xuống, nên thứ tự CHÍNH LÀ thứ tự ưu tiên. Sắp
   xếp lại hộ là lặng lẽ đổi giọng mặc định của mọi node đang để ``auto``.
3. **Ô nhiều dòng phải sống sót một lượt bấm Lưu.** ``QTextEdit(text)`` hiểu
   chuỗi là HTML: danh sách model/khoá/vai trò gộp thành một dòng và hỏng
   hẳn. Bug này đã xảy ra thật — ``groq.models`` trong cấu hình từng chỉ còn
   đúng một chuỗi dính liền, và Groq trả 404 cho cái tên đó.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
import pathlib
import sys

import pytest
from PySide6.QtWidgets import QApplication

from app.core import voice_store
from app.core.config import AppConfig, GroqConfig


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def voice_cfg(tmp_path) -> AppConfig:
    """Một dự án VOICE giả: đủ file để mọi thao tác chạy thật trên đĩa."""
    project = tmp_path / "voice"
    (project / "voices").mkdir(parents=True)
    cfg = AppConfig()
    cfg.voice.project_dir = str(project)
    catalog = [
        {"id": "std_vi_vn_f", "name": "Việt Nam – Nữ", "locale": "vi-VN",
         "lang": "vi", "wav": "std_vi_vn_f.wav", "pt": "std_vi_vn_f.pt"},
        {"id": "std_en_us_m", "name": "US – Nam", "locale": "en-US",
         "lang": "en", "wav": "std_en_us_m.wav", "pt": "std_en_us_m.pt"},
        {"id": "clone_nhat", "name": "Nhật", "locale": "vi-VN", "lang": "vi",
         "wav": "clone_nhat.wav", "pt": "clone_nhat.pt", "local_only": True},
    ]
    voice_store.catalog_path(cfg).write_text(
        json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    voice_store.clones_path(cfg).write_text(
        json.dumps([catalog[2]], ensure_ascii=False), encoding="utf-8")
    voice_store.favorites_path(cfg).write_text(
        json.dumps(["clone_nhat", "std_vi_vn_f"]), encoding="utf-8")
    for name in ("clone_nhat.wav", "clone_nhat.pt"):
        (project / "voices" / name).write_bytes(b"x")
    return cfg


# -- settings.ini ------------------------------------------------------------
INI_SAMPLE = (
    "[window]\r\n"
    "geometry=@ByteArray(\\x1\\xd9\\xd0\\xcb\\0\\x3)\r\n"
    "\r\n"
    "[batch_tts]\r\n"
    "output_dir=C:/Users/ai/Downloads\r\n"
    "groq_model=whisper-large-v3-turbo\r\n"
    "\r\n"
    "[batch]\r\n"
    'rows_json="[{\\"source\\": \\"a.mp3\\"}]"\r\n'
)


def test_write_ini_touches_one_line_only(tmp_path):
    path = tmp_path / "settings.ini"
    path.write_text(INI_SAMPLE, encoding="utf-8")

    voice_store.write_ini(path, "groq_model", "whisper-large-v3")

    after = path.read_text(encoding="utf-8")
    assert 'groq_model="whisper-large-v3"' in after
    # Những dòng KHÔNG được đụng tới: trạng thái cửa sổ và bảng đọc của VOICE.
    assert "geometry=@ByteArray(\\x1\\xd9\\xd0\\xcb\\0\\x3)" in after
    assert 'rows_json="[{\\"source\\": \\"a.mp3\\"}]"' in after
    assert "output_dir=C:/Users/ai/Downloads" in after
    assert after.count("[batch_tts]") == 1
    # CRLF phải giữ nguyên: đổi kiểu xuống dòng cả file chỉ vì sửa một khoá thì
    # lượt sao lưu kế tiếp báo "cả file đã thay đổi".
    raw = path.read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n")


def test_write_ini_adds_key_inside_existing_section(tmp_path):
    path = tmp_path / "settings.ini"
    path.write_text(INI_SAMPLE, encoding="utf-8")

    voice_store.write_ini(path, "gemini_api_key", "dpapi:AAA=")

    body = path.read_text(encoding="utf-8")
    assert voice_store.read_ini(path, "gemini_api_key") == '"dpapi:AAA="'
    # Khoá mới phải nằm TRONG [batch_tts], không rơi xuống [batch] phía dưới.
    tts = body.split("[batch_tts]", 1)[1].split("[batch]", 1)[0]
    assert "gemini_api_key" in tts


def test_write_ini_creates_missing_section(tmp_path):
    path = tmp_path / "settings.ini"
    path.write_text("[window]\ngeometry=x\n", encoding="utf-8")

    voice_store.write_ini(path, "groq_model", "whisper")

    assert "[batch_tts]" in path.read_text(encoding="utf-8")
    assert voice_store.read_plain_at(path, "groq_model") == "whisper"


def test_read_plain_strips_qsettings_quotes(voice_cfg):
    voice_store.write_plain(voice_cfg, voice_store.GROQ_MODEL, "whisper-turbo")
    assert voice_store.read_plain(voice_cfg, voice_store.GROQ_MODEL) == "whisper-turbo"


@pytest.mark.skipif(os.name != "nt", reason="DPAPI chỉ có trên Windows")
def test_secret_round_trip_is_not_readable_in_the_file(voice_cfg):
    voice_store.write_secret(voice_cfg, voice_store.GEMINI_KEY, "AIzaSECRET123")

    body = voice_store.settings_path(voice_cfg).read_text(encoding="utf-8")
    assert "AIzaSECRET123" not in body          # cả file không chứa khoá trần
    assert voice_store.read_secret(voice_cfg, voice_store.GEMINI_KEY) == "AIzaSECRET123"


# -- thư viện giọng ----------------------------------------------------------
def test_favorites_keep_their_order(voice_cfg):
    voice_store.save_favorites(voice_cfg, ["b", "a", "b", "c"])
    assert voice_store.favorites(voice_cfg) == ["b", "a", "c"]


def test_delete_clone_cleans_every_place_it_is_listed(voice_cfg):
    voice_store.delete_clone(voice_cfg, "clone_nhat")

    assert [v["id"] for v in voice_store.catalog(voice_cfg)] == [
        "std_vi_vn_f", "std_en_us_m"]
    assert voice_store.clones(voice_cfg) == []
    # Một id yêu thích trỏ vào giọng không còn tồn tại làm chế độ auto lặng lẽ
    # rơi về giọng khác — nên nó phải biến mất cùng lúc.
    assert voice_store.favorites(voice_cfg) == ["std_vi_vn_f"]
    assert not (voice_store.voices_dir(voice_cfg) / "clone_nhat.pt").exists()
    assert not (voice_store.voices_dir(voice_cfg) / "clone_nhat.wav").exists()


def test_slug_matches_the_ids_voice_already_created():
    assert voice_store.slug("Nhật – Narrative & Compelling") == (
        "clone_nhat_narrative_compelling")
    assert voice_store.slug("") == "clone_giong"


# -- cấu hình bị dính dòng ---------------------------------------------------
def test_groq_config_splits_a_collapsed_model_list():
    """Cấu hình đã hỏng trên đĩa vẫn phải đọc ra đúng."""
    broken = GroqConfig(models=["openai/gpt-oss-120b openai/gpt-oss-20b"])
    assert broken.models == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]

    keys = GroqConfig(api_keys=["gsk_a gsk_b"])
    assert keys.api_keys == ["gsk_a", "gsk_b"]


# -- hộp thoại Cài đặt -------------------------------------------------------
def test_multiline_fields_survive_a_save(qt_app, voice_cfg, monkeypatch):
    """Model, khoá và vai trò profile phải quay lại nguyên vẹn sau khi Lưu."""
    from app.ui import settings_dialog as sd

    saved: dict = {}
    monkeypatch.setattr(sd, "save_config", lambda cfg, *a, **k: saved.update(cfg=cfg))

    voice_cfg.groq.models = ["model/a", "model/b", "model/c"]
    voice_cfg.groq.api_keys = ["gsk_one", "gsk_two"]
    voice_cfg.roles.by_profile = {"Flow 001": "flow", "Flow 002": "flow"}

    dialog = sd.SettingsDialog(voice_cfg)
    assert dialog._groq_models.toPlainText().splitlines() == [
        "model/a", "model/b", "model/c"]
    dialog.accept()

    assert voice_cfg.groq.models == ["model/a", "model/b", "model/c"]
    assert voice_cfg.groq.api_keys == ["gsk_one", "gsk_two"]
    assert voice_cfg.roles.by_profile == {"Flow 001": "flow", "Flow 002": "flow"}
    assert saved["cfg"] is voice_cfg


def test_voice_language_uses_gpt_without_gemini_key_field(qt_app, voice_cfg):
    from PySide6.QtWidgets import QGroupBox
    from app.ui.settings_dialog import SettingsDialog

    dialog = SettingsDialog(voice_cfg)
    titles = [box.title() for box in dialog.findChildren(QGroupBox)]

    assert "GPT — node Voice chọn giọng theo ngôn ngữ" in titles
    assert not hasattr(dialog, "_gemini_key")


def test_nurture_ranges_stay_integers(qt_app, voice_cfg, monkeypatch):
    """``videos_per_session`` khai là tuple[int, int]; ô nhập là spinbox thực."""
    from app.ui import settings_dialog as sd

    monkeypatch.setattr(sd, "save_config", lambda cfg, *a, **k: None)
    dialog = sd.SettingsDialog(voice_cfg)
    dialog.accept()

    assert all(isinstance(v, int) for v in voice_cfg.nurture.videos_per_session)
    assert all(isinstance(v, int) for v in voice_cfg.nurture.scroll_rounds)
    assert all(isinstance(v, float) for v in voice_cfg.nurture.watch_percent)


def test_voice_tab_shows_the_library_and_marks_favorites(qt_app, voice_cfg):
    from app.ui.voice_panel import VoiceTab

    tab = VoiceTab(voice_cfg)
    labels = [tab._list.item(i).text() for i in range(tab._list.count())]
    assert len(labels) == 3
    # Yêu thích lên đầu: đó là thứ người dùng vào tab này để xem lại.
    assert labels[0].startswith("Nhật") or labels[0].startswith("Việt Nam")
    assert tab._favorites == {"clone_nhat", "std_vi_vn_f"}
    assert tab._clone_list.count() == 1


def test_ticking_a_voice_writes_favorites_immediately(qt_app, voice_cfg):
    """Không đợi nút Lưu: file này là thứ voice_cli đọc, và người dùng vừa
    đánh dấu xong là muốn lượt chạy tiếp theo dùng ngay."""
    from PySide6.QtCore import Qt
    from app.ui.voice_panel import VoiceTab

    tab = VoiceTab(voice_cfg)
    row = next(i for i in range(tab._list.count())
               if tab._list.item(i).data(Qt.UserRole) == "std_en_us_m")
    tab._list.item(row).setCheckState(Qt.Checked)

    assert voice_store.favorites(voice_cfg) == [
        "clone_nhat", "std_vi_vn_f", "std_en_us_m"]


def test_clone_dialog_runs_the_voice_script_with_a_real_environment(
        qt_app, voice_cfg, monkeypatch):
    """Chạy thật một tiến trình con: chỗ dễ sai nhất là biến môi trường.

    ``QProcess.processEnvironment()`` của một tiến trình mới là RỖNG; gán lại
    nó là tiến trình con chạy không có ``PATH`` và không tìm nổi ffmpeg.
    Script giả ở đây in ra chính ``PATH`` nó nhận được, nên bài test bắt được
    đúng lỗi đó.
    """
    from PySide6.QtCore import QProcess
    from PySide6.QtWidgets import QMessageBox
    from app.ui.voice_panel import CloneVoiceDialog

    script = voice_store.import_script_path(voice_cfg)
    script.write_text(
        "import os, sys\n"
        "print('ARGS', len(sys.argv))\n"
        "print('PATH_LEN', len(os.environ.get('PATH', '')))\n"
        "print('ENC', os.environ.get('PYTHONIOENCODING'))\n",
        encoding="utf-8")
    voice_cfg.voice.python = sys.executable
    source = pathlib.Path(voice_cfg.voice.project_dir) / "sample.wav"
    source.write_bytes(b"RIFF----WAVE")

    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda *a, **k: QMessageBox.Ok))

    dialog = CloneVoiceDialog(voice_cfg)
    dialog._source.setText(str(source))
    dialog._name.setText("Giọng thử")
    dialog._text.setPlainText("một hai ba bốn năm")
    dialog._start.setValue(1.0)
    dialog._end.setValue(9.0)
    dialog._start_clone()

    assert dialog._proc is not None
    assert dialog._proc.waitForFinished(30_000)
    qt_app.processEvents()

    log = dialog._log.toPlainText()
    assert "PATH_LEN" in log and "PATH_LEN 0" not in log
    assert "ENC utf-8" in log
    assert dialog.created_id == "clone_giong_thu"
    assert dialog._proc is None                      # đã dọn, bấm lại được


def test_clone_dialog_refuses_a_sample_outside_3_to_15_seconds(
        qt_app, voice_cfg, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from app.ui.voice_panel import CloneVoiceDialog

    warned: list = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *a, **k: warned.append(a[2])))

    source = pathlib.Path(voice_cfg.voice.project_dir) / "sample.wav"
    source.write_bytes(b"RIFF----WAVE")
    dialog = CloneVoiceDialog(voice_cfg)
    dialog._source.setText(str(source))
    dialog._name.setText("Giọng thử")
    dialog._text.setPlainText("một hai ba")
    dialog._start.setValue(0.0)
    dialog._end.setValue(1.5)                        # quá ngắn cho OmniVoice
    # Bấm thật cái nút: ô "bắt đầu (giây)" tên là ``_start``, nên một method
    # cùng tên sẽ bị nó đè và nút Clone im lặng không làm gì.
    dialog._run_btn.click()

    assert warned and "3–15" in warned[0]
    assert dialog._proc is None


def test_voice_tab_writes_bridge_settings_back(qt_app, voice_cfg):
    from app.ui.voice_panel import VoiceTab

    tab = VoiceTab(voice_cfg)
    tab._refs["voice.words_per_cue"][0].setValue(4)
    tab._refs["voice.device"][0].setCurrentText("cpu")
    tab._dry_run.setChecked(True)
    tab.apply_to(voice_cfg)

    assert voice_cfg.voice.words_per_cue == 4
    assert voice_cfg.voice.device == "cpu"
    assert voice_cfg.voice.dry_run is True
    assert voice_cfg.voice.project_dir == str(pathlib.Path(voice_cfg.voice.project_dir))
