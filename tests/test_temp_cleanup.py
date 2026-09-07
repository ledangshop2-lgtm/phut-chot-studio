"""Dọn rác %TEMP%.

Đo thực tế trên máy người dùng: 270 thư mục playwright-artifacts = 17.3 GB,
toàn bộ do app bị đóng cứng/chết giữa chừng nên Playwright không kịp tự xoá.
"""
import os
import time

from app.automation import temp_cleanup


def _aged(path, hours: float):
    """Đẩy mốc thời gian của cả cây lùi lại cho ra vẻ đã cũ."""
    stamp = time.time() - hours * 3600
    if path.is_dir():
        for child in path.rglob("*"):
            os.utime(child, (stamp, stamp))
    os.utime(path, (stamp, stamp))


def _artifact(root, name: str, mb: int = 1):
    folder = root / name
    folder.mkdir()
    (folder / "video.webm").write_bytes(b"x" * (mb * 1024 * 1024))
    return folder


def test_old_playwright_leftovers_are_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(temp_cleanup.tempfile, "gettempdir", lambda: str(tmp_path))
    stale = _artifact(tmp_path, "playwright-artifacts-AAAAAA", mb=2)
    _aged(stale, 48)

    removed, freed = temp_cleanup.sweep_temp()

    assert not stale.exists()
    assert removed == 1
    assert freed >= 2 * 1024 * 1024


def test_a_session_still_running_is_left_alone(tmp_path, monkeypatch):
    """Ngưỡng tuổi là thứ giữ an toàn: xoá thư mục của phiên đang chạy sẽ phá
    ngang chính lần chạy đó."""
    monkeypatch.setattr(temp_cleanup.tempfile, "gettempdir", lambda: str(tmp_path))
    live = _artifact(tmp_path, "playwright-artifacts-LIVE01")

    removed, _ = temp_cleanup.sweep_temp()

    assert live.exists()
    assert removed == 0


def test_an_old_folder_still_being_written_into_is_left_alone(tmp_path, monkeypatch):
    """Thư mục cha có thể mang mốc rất cũ trong khi bên trong vẫn đang ghi —
    phải nhìn cả cây chứ không chỉ mtime của thư mục."""
    monkeypatch.setattr(temp_cleanup.tempfile, "gettempdir", lambda: str(tmp_path))
    folder = _artifact(tmp_path, "playwright-artifacts-BUSY01")
    _aged(folder, 48)
    (folder / "dang-tai.mp4").write_bytes(b"moi ghi")     # vừa ghi xong

    removed, _ = temp_cleanup.sweep_temp()

    assert folder.exists()
    assert removed == 0


def test_stale_gpt_images_are_removed_but_fresh_ones_survive(tmp_path, monkeypatch):
    monkeypatch.setattr(temp_cleanup.tempfile, "gettempdir", lambda: str(tmp_path))
    folder = tmp_path / temp_cleanup.GPT_IMAGE_DIR
    folder.mkdir()
    old = folder / "cu_01.png"
    old.write_bytes(b"x" * 2048)
    _aged(old, 48)
    fresh = folder / "moi_01.png"
    fresh.write_bytes(b"x" * 2048)

    removed, _ = temp_cleanup.sweep_temp()

    assert not old.exists()
    assert fresh.exists()                 # ảnh của lần chạy đang diễn ra
    assert folder.exists()
    assert removed == 1


def test_stale_gemini_images_are_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(temp_cleanup.tempfile, "gettempdir", lambda: str(tmp_path))
    folder = tmp_path / temp_cleanup.GEMINI_IMAGE_DIR
    folder.mkdir()
    old = folder / "cu_01.webp"
    old.write_bytes(b"x" * 2048)
    _aged(old, 48)

    removed, _ = temp_cleanup.sweep_temp()

    assert not old.exists()
    assert removed == 1


# --- dọn ngay sau khi chạy xong -------------------------------------------
def test_after_a_run_leftover_images_go_immediately(tmp_path, monkeypatch):
    """Không phải đợi tới lần khởi động sau: mục chạy xong là dọn luôn."""
    monkeypatch.setattr(temp_cleanup.tempfile, "gettempdir", lambda: str(tmp_path))
    folder = tmp_path / temp_cleanup.GPT_IMAGE_DIR
    folder.mkdir()
    leftover = folder / "sot_lai_01.png"
    leftover.write_bytes(b"x" * 4096)
    _aged(leftover, 0.5)                     # 30 phút trước, đã quá 5 phút

    removed, freed = temp_cleanup.sweep_after_run()

    assert not leftover.exists()
    assert removed == 1 and freed >= 4096


def test_after_a_run_it_does_not_touch_a_download_in_flight(tmp_path, monkeypatch):
    """Mục khác có thể đang tải ảnh ngay lúc này — đừng giật file của nó."""
    monkeypatch.setattr(temp_cleanup.tempfile, "gettempdir", lambda: str(tmp_path))
    folder = tmp_path / temp_cleanup.GPT_IMAGE_DIR
    folder.mkdir()
    downloading = folder / "dang_tai_01.png"
    downloading.write_bytes(b"x" * 4096)

    removed, _ = temp_cleanup.sweep_after_run()

    assert downloading.exists()
    assert removed == 0


def test_after_a_run_playwright_folders_are_left_for_later(tmp_path, monkeypatch):
    """Driver vẫn sống và còn dùng thư mục của nó cho các mục tiếp theo."""
    monkeypatch.setattr(temp_cleanup.tempfile, "gettempdir", lambda: str(tmp_path))
    folder = _artifact(tmp_path, "playwright-artifacts-KEEP01")
    _aged(folder, 48)

    removed, _ = temp_cleanup.sweep_after_run()

    assert folder.exists()
    assert removed == 0


def test_unrelated_temp_files_are_never_touched(tmp_path, monkeypatch):
    """Chỉ dọn thứ do app này sinh ra. %TEMP% là của cả máy."""
    monkeypatch.setattr(temp_cleanup.tempfile, "gettempdir", lambda: str(tmp_path))
    other = tmp_path / "MotPhanMemKhac"
    other.mkdir()
    (other / "du lieu.dat").write_bytes(b"quan trong")
    _aged(other, 24 * 365)

    removed, _ = temp_cleanup.sweep_temp()

    assert other.exists()
    assert (other / "du lieu.dat").read_bytes() == b"quan trong"
    assert removed == 0
