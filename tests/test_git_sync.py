"""Nút "Đẩy lên Git" phải đúng ở ba điểm mà bấm nhầm là mất mát thật.

Cả ba đều dựng kho Git thật trong ``tmp_path`` (kể cả remote — một kho bare
trên đĩa), vì thứ đang kiểm là hành vi của chính lệnh git chứ không phải một
lớp giả nào.
"""
from __future__ import annotations

import os
import subprocess

import pytest

from app.core import git_sync
from app.core.git_sync import GitError


def _git(repo, *args) -> None:
    subprocess.run(["git", *args], cwd=str(repo), check=True,
                   capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Một kho làm việc trống, đã trỏ git_sync vào đó."""
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(git_sync, "PROJECT_ROOT", work)
    monkeypatch.setattr(git_sync, "SANITIZED_SETTINGS",
                        work / "config" / "settings.example.json")
    git_sync.init_repo()
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "Test")
    return work


def _bare_remote(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)],
                   check=True, capture_output=True, text=True)
    return remote


def test_commit_and_push_lands_files_on_the_remote(repo, tmp_path):
    remote = _bare_remote(tmp_path)
    git_sync.set_remote(str(remote))
    (repo / "kich_ban.txt").write_text("nội dung", encoding="utf-8")

    log = git_sync.commit_and_push("Sao lưu thử")

    assert "Đã đẩy lên origin/main" in log
    listing = subprocess.run(["git", "ls-tree", "-r", "--name-only", "main"],
                             cwd=str(remote), capture_output=True, text=True, check=True)
    assert "kich_ban.txt" in listing.stdout


def test_api_key_in_a_staged_file_aborts_the_whole_push(repo, tmp_path):
    """Khoá lọt lên kho công khai là phải thu hồi khoá — chặn trước, không sửa sau."""
    remote = _bare_remote(tmp_path)
    git_sync.set_remote(str(remote))
    (repo / "ghi_chu.txt").write_text(
        "khoá groq: gsk_abcdefghijklmnopqrstuvwxyz0123", encoding="utf-8")

    with pytest.raises(GitError, match="DỪNG LẠI"):
        git_sync.commit_and_push("Sao lưu thử")

    # Phải bỏ gom lại, nếu không lần bấm sau commit thẳng cái khoá đó.
    staged = subprocess.run(["git", "diff", "--cached", "--name-only"],
                            cwd=str(repo), capture_output=True, text=True, check=True)
    assert staged.stdout.strip() == ""
    assert subprocess.run(["git", "log", "-1"], cwd=str(repo),
                          capture_output=True, text=True).returncode != 0


def test_push_rejected_by_remote_never_becomes_a_force_push(repo, tmp_path):
    """Máy chủ có commit lạ thì phải báo lỗi, tuyệt đối không đè lịch sử."""
    remote = _bare_remote(tmp_path)
    git_sync.set_remote(str(remote))
    (repo / "a.txt").write_text("một", encoding="utf-8")
    git_sync.commit_and_push("Lần một")

    # Một người khác đẩy lên trước; kho này chưa kéo về.
    other = tmp_path / "other"
    subprocess.run(["git", "clone", str(remote), str(other)],
                   check=True, capture_output=True, text=True)
    _git(other, "config", "user.email", "other@example.com")
    _git(other, "config", "user.name", "Other")
    (other / "b.txt").write_text("hai", encoding="utf-8")
    _git(other, "add", "-A")
    _git(other, "commit", "-m", "Từ máy khác")
    _git(other, "push", "origin", "main")
    theirs = subprocess.run(["git", "rev-parse", "main"], cwd=str(remote),
                            capture_output=True, text=True, check=True).stdout.strip()

    (repo / "c.txt").write_text("ba", encoding="utf-8")
    with pytest.raises(GitError, match="từ chối nhận"):
        git_sync.commit_and_push("Lần hai")

    after = subprocess.run(["git", "rev-parse", "main"], cwd=str(remote),
                           capture_output=True, text=True, check=True).stdout.strip()
    assert after == theirs, "commit của người khác trên máy chủ bị đè mất"


def test_sanitized_settings_keeps_tuning_but_drops_keys(repo, monkeypatch, tmp_path):
    from app.core import config as config_mod, dpapi

    cfg = config_mod.AppConfig()
    cfg.groq.api_keys = ["gsk_thatlaakhoathat0123456789"]
    cfg.flow.tool_ids = {"profile-1": "tool-1"}
    cfg.voice.project_dir = str(git_sync.PROJECT_ROOT / "external" / "voice")
    cfg.git.token = dpapi.protect("ghp_bimatkhongduocrangit123456")
    cfg.git.remote_url = "https://ai-do:ghp_trongurl123456@github.com/u/kho.git"
    cfg.git.commit_template = "Moc {ngay}"
    monkeypatch.setattr(git_sync, "load_config", lambda: cfg)

    written = git_sync.write_sanitized_settings()

    text = written.read_text(encoding="utf-8")
    assert "gsk_thatlaakhoathat" not in text
    assert "ghp_trongurl" not in text, "token nhét trong URL cũng là token"
    assert cfg.git.token not in text, "chuỗi dpapi không cần lên git"
    assert "github.com/u/kho.git" in text, "vẫn phải biết kho nằm ở đâu"
    assert '"tool-1"' in text, "thông số đã dò ra phải được sao lưu"
    assert "Moc {ngay}" in text, "mẫu lời commit cũng là thông số đáng nhớ"
    assert "<PROJECT_ROOT>" in text, "đường dẫn trong kho phải rút gọn được"


def test_saved_identity_and_remote_are_applied_to_the_repo(repo, tmp_path):
    """Nhập một lần ở bảng là kho tự có tác giả + remote, khỏi mở terminal."""
    from app.core.config import AppConfig

    remote = _bare_remote(tmp_path)
    cfg = AppConfig()
    cfg.git.user_name = "Nguoi Dung"
    cfg.git.user_email = "nguoidung@example.com"
    cfg.git.remote_url = str(remote)

    notes = git_sync.apply_settings(cfg)

    def config(key):
        return subprocess.run(["git", "config", key], cwd=str(repo),
                              capture_output=True, text=True).stdout.strip()

    assert config("user.name") == "Nguoi Dung"
    assert config("user.email") == "nguoidung@example.com"
    assert config("remote.origin.url") == str(remote)
    assert len(notes) == 3
    # Gọi lại không được nói dối là "đã đặt" lần nữa.
    assert git_sync.apply_settings(cfg) == []


def test_a_broken_commit_template_still_produces_a_message(repo):
    from app.core.config import AppConfig

    cfg = AppConfig()
    cfg.git.commit_template = "Sao lưu {khong_ton_tai}"
    assert "Sao lưu" in git_sync.commit_message(cfg, 3)

    cfg.git.commit_template = "Mốc {ngay} — {so_file} file"
    assert git_sync.commit_message(cfg, 3).endswith("3 file")


def test_the_token_never_reaches_the_command_line(repo):
    """Dòng lệnh đọc được từ Task Manager; token phải đi qua biến môi trường."""
    args = git_sync._credential_args("ghp_bimat123456")

    joined = " ".join(args)
    assert "ghp_bimat123456" not in joined
    assert git_sync._TOKEN_ENV in joined
    # Helper rỗng ở đầu để Credential Manager cũ không thắng token vừa nhập.
    assert args[:2] == ["-c", "credential.helper="]
    assert git_sync._credential_args("") == []


def test_a_corrupt_saved_token_does_not_break_the_push(repo):
    from app.core.config import AppConfig

    cfg = AppConfig()
    cfg.git.token = "dpapi:khong-phai-base64-hop-le"
    assert cfg.git.token_plain() == ""      # lùi về Credential Manager, không nổ


@pytest.mark.skipif(os.name != "nt", reason="DPAPI chỉ có trên Windows")
def test_dpapi_round_trip_and_double_protect():
    from app.core import dpapi

    secret = "ghp_mot_token_that_dai_0123456789"
    sealed = dpapi.protect(secret)

    assert sealed.startswith("dpapi:")
    assert secret not in sealed
    assert dpapi.unprotect(sealed) == secret
    # Lưu lại cả ô nhập mà người dùng không đụng tới thì không được mã hoá
    # thêm một lớp nữa — lớp thứ hai làm token cũ không giải ra được.
    assert dpapi.protect(sealed) == sealed
    assert dpapi.protect("") == "" and dpapi.unprotect("") == ""
    # Chuỗi không có tiền tố là khoá trần từ bản cũ, trả nguyên.
    assert dpapi.unprotect("khoa-tran") == "khoa-tran"


def test_status_on_a_plain_folder_reports_not_a_repo(tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setattr(git_sync, "PROJECT_ROOT", plain)

    st = git_sync.status()

    assert not st.is_repo
    assert "chưa phải kho Git" in st.summary()


def test_commit_without_a_repo_explains_instead_of_crashing(tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setattr(git_sync, "PROJECT_ROOT", plain)

    with pytest.raises(GitError, match="chưa phải kho Git"):
        git_sync.commit_and_push("bất kỳ")
