"""Đẩy cả kho lên Git bằng một nút, không cần mở terminal.

Vì sao có file này: toàn bộ dự án — app, VOICE, EDIT, mẫu workflow trong
``phutchot.db`` — giờ nằm chung một thư mục. Thứ duy nhất còn thiếu để nó thật
sự an toàn là một bản ở nơi khác. Gõ ``git add/commit/push`` mỗi lần thì sớm
muộn cũng quên, nên phần đó nằm luôn trên thanh công cụ.

Ba điều file này CỐ Ý làm khác lệnh git gõ tay:

* **Không bao giờ ``push --force``.** Nút bấm nhầm không được phép xoá lịch sử
  trên máy chủ. Đẩy bị từ chối thì báo lỗi và bảo người dùng kéo về trước.
* **Lọc khoá trước khi commit.** ``config/settings.json`` bị .gitignore bỏ qua
  vì chứa khoá Groq nhập tay; nhưng mọi thông số đã tinh chỉnh (tool_ids, vai
  profile, ngưỡng Flow…) thì đáng sao lưu. Nên trước mỗi lần đẩy, hàm
  :func:`write_sanitized_settings` ghi ra ``config/settings.example.json`` —
  cùng nội dung, phần khoá để trống.
* **Chạy trong luồng nền.** ``git push`` qua mạng có thể treo vài chục giây;
  cửa sổ chính không được đứng hình vì nó.

Mọi thứ người dùng nhập (địa chỉ kho, nhánh, tên/email tác giả, token, nhịp tự
đẩy) nằm ở ``cfg.git`` trong ``config/settings.json`` — file đã bị .gitignore
bỏ qua, và riêng token còn được DPAPI mã hoá. Nhập một lần, dùng mãi.

Không có phần nào ở đây tự tạo kho trên GitHub. Kho phải tồn tại sẵn; app chỉ
gắn remote và đẩy.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import pathlib
import re
import subprocess

from app.core.config import PROJECT_ROOT, load_config

# Không có kết nối mạng nào đáng để cửa sổ chính chờ quá lâu.
NETWORK_TIMEOUT = 180.0
LOCAL_TIMEOUT = 120.0

SANITIZED_SETTINGS = PROJECT_ROOT / "config" / "settings.example.json"

# Chỉ những đường dẫn tuyệt đối THUỘC kho mới được rút gọn. Đường dẫn ra ngoài
# (ổ E: chứa video chẳng hạn) giữ nguyên — đó là thông tin thật của máy này và
# xoá đi thì bản sao lưu vô dụng.
_ROOT_TOKEN = "<PROJECT_ROOT>"


class GitError(RuntimeError):
    """Một lệnh git trả về mã lỗi; thông điệp đã gồm stderr rút gọn."""


@dataclasses.dataclass(frozen=True)
class GitStatus:
    """Ảnh chụp trạng thái kho, đủ để vẽ bảng mà không gọi thêm lệnh nào."""

    is_repo: bool
    branch: str = ""
    remote_url: str = ""
    changed: tuple[str, ...] = ()
    untracked: tuple[str, ...] = ()
    ahead: int = 0
    behind: int = 0
    last_commit: str = ""
    error: str = ""

    @property
    def dirty(self) -> bool:
        return bool(self.changed or self.untracked)

    @property
    def total_changes(self) -> int:
        return len(self.changed) + len(self.untracked)

    def summary(self) -> str:
        """Một dòng tiếng Việt cho nhãn trạng thái."""
        if not self.is_repo:
            return "Thư mục này chưa phải kho Git."
        bits = []
        if self.total_changes:
            bits.append(f"{self.total_changes} file thay đổi")
        else:
            bits.append("không có thay đổi")
        if self.ahead:
            bits.append(f"{self.ahead} commit chưa đẩy")
        if self.behind:
            bits.append(f"{self.behind} commit trên máy chủ chưa kéo về")
        if not self.remote_url:
            bits.append("chưa gắn remote")
        return " · ".join(bits)


def _run(args: list[str], *, timeout: float = LOCAL_TIMEOUT,
         check: bool = True, token: str = "") -> subprocess.CompletedProcess[str]:
    """Chạy một lệnh git trong gốc kho, luôn UTF-8, không bật cửa sổ console."""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["git", *_credential_args(token), *args],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=creationflags,
        # Git hỏi mật khẩu trong terminal thì tiến trình này treo vĩnh viễn.
        # Ép nó im lặng thất bại để người dùng thấy lỗi thay vì thấy app đơ.
        env=_env_without_prompts(token),
    )
    if check and proc.returncode != 0:
        detail = _scrub(proc.stderr or proc.stdout or "", token)
        raise GitError(f"git {' '.join(args)} → {detail or 'lỗi không rõ'}")
    return proc


# Tên đăng nhập không quan trọng với Personal Access Token của GitHub/GitLab —
# token nằm ở ô mật khẩu. Dùng một tên cố định để khỏi phải hỏi thêm.
TOKEN_USERNAME = "x-access-token"
_TOKEN_ENV = "PHUTCHOT_GIT_TOKEN"


def _credential_args(token: str) -> list[str]:
    """Đưa token cho git mà KHÔNG viết nó ra đâu cả.

    Ba chỗ token hay bị rò và cách tránh ở đây:

    * **Dòng lệnh** (ai cũng đọc được qua Task Manager) — helper chỉ nhắc tên
      biến môi trường, giá trị thật nằm trong ``env`` của tiến trình con.
    * **``.git/config``** — không chạm tới, nên token không nằm trên đĩa.
    * **URL remote** dạng ``https://user:token@…`` — không dùng, vì
      ``git remote -v`` in nguyên token ra màn hình.

    ``credential.helper=`` rỗng ở đầu là để **xoá danh sách helper** đang có:
    không có nó thì Credential Manager của Windows được hỏi trước và một
    thông tin đăng nhập cũ đã hỏng sẽ thắng token vừa nhập.
    """
    if not token:
        return []
    helper = f'!f() {{ echo username={TOKEN_USERNAME}; echo "password=${_TOKEN_ENV}"; }}; f'
    return ["-c", "credential.helper=", "-c", f"credential.helper={helper}"]


def _env_without_prompts(token: str = "") -> dict[str, str]:
    import os

    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if token:
        env[_TOKEN_ENV] = token
    else:
        # Không có token thì để Credential Manager của Windows tự lo; chỉ chặn
        # đúng hộp thoại dòng lệnh.
        env.setdefault("GIT_ASKPASS", "")
    return env


def _scrub(text: str, token: str) -> str:
    """Đừng để token lọt vào thông báo lỗi rồi ra tới nhật ký trên giao diện."""
    return text.strip().replace(token, "***") if token else text.strip()


def git_available() -> bool:
    try:
        _run(["--version"], timeout=20)
        return True
    except (OSError, GitError, subprocess.SubprocessError):
        return False


def is_repo() -> bool:
    try:
        proc = _run(["rev-parse", "--is-inside-work-tree"], timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def status() -> GitStatus:
    """Đọc trạng thái kho. Không ném lỗi: bảng luôn phải vẽ được."""
    if not git_available():
        return GitStatus(is_repo=False, error="Máy chưa cài Git (git --version không chạy).")
    if not is_repo():
        return GitStatus(is_repo=False)
    try:
        branch = _run(["rev-parse", "--abbrev-ref", "HEAD"], check=False).stdout.strip()
        remote = _run(["remote", "get-url", "origin"], check=False)
        remote_url = remote.stdout.strip() if remote.returncode == 0 else ""

        changed: list[str] = []
        untracked: list[str] = []
        for line in _run(["status", "--porcelain=v1"]).stdout.splitlines():
            if not line.strip():
                continue
            code, path = line[:2], line[3:].strip()
            (untracked if code == "??" else changed).append(path)

        ahead = behind = 0
        counts = _run(
            ["rev-list", "--left-right", "--count", "@{upstream}...HEAD"], check=False
        )
        if counts.returncode == 0:
            parts = counts.stdout.split()
            if len(parts) == 2:
                behind, ahead = int(parts[0]), int(parts[1])
        elif remote_url:
            # Nhánh chưa có upstream: mọi commit đều là "chưa đẩy".
            unpushed = _run(["rev-list", "--count", "HEAD"], check=False)
            if unpushed.returncode == 0 and unpushed.stdout.strip().isdigit():
                ahead = int(unpushed.stdout.strip())

        last = _run(["log", "-1", "--pretty=%h %s (%cr)"], check=False)
        return GitStatus(
            is_repo=True,
            branch=branch,
            remote_url=remote_url,
            changed=tuple(changed),
            untracked=tuple(untracked),
            ahead=ahead,
            behind=behind,
            last_commit=last.stdout.strip() if last.returncode == 0 else "",
        )
    except (GitError, OSError, subprocess.SubprocessError, ValueError) as exc:
        return GitStatus(is_repo=True, error=str(exc))


def init_repo(*, default_branch: str = "main") -> str:
    """``git init`` + đặt tên nhánh. An toàn khi gọi lại trên kho đã có."""
    if is_repo():
        return "Thư mục đã là kho Git rồi."
    _run(["init", "-b", default_branch or "main"])
    return f"Đã tạo kho Git mới, nhánh '{default_branch or 'main'}'."


def set_remote(url: str, *, name: str = "origin") -> str:
    url = url.strip()
    if not url:
        raise GitError("Chưa nhập địa chỉ remote.")
    existing = _run(["remote", "get-url", name], check=False)
    if existing.returncode == 0:
        _run(["remote", "set-url", name, url])
        return f"Đã đổi remote '{name}' thành {url}"
    _run(["remote", "add", name, url])
    return f"Đã gắn remote '{name}' = {url}"


def strip_credentials(url: str) -> str:
    """Bỏ phần ``user:pass@`` khỏi URL để in ra màn hình / ghi vào bản mẫu."""
    return re.sub(r"(https?://)[^/@\s]+@", r"\1", str(url or "").strip())


def apply_settings(cfg) -> list[str]:
    """Đưa những gì người dùng đã nhập ở bảng vào kho: tác giả + remote.

    Chạy trước mỗi lượt đẩy chứ không chỉ lúc bấm Lưu — người dùng có thể sửa
    ``settings.json`` bằng tay, và ``git commit`` mà thiếu ``user.email`` thì
    thất bại với một thông báo dài không ai đọc.
    """
    notes: list[str] = []
    name = (cfg.git.user_name or "").strip()
    email = (cfg.git.user_email or "").strip()
    if name and _run(["config", "user.name"], check=False).stdout.strip() != name:
        _run(["config", "user.name", name])
        notes.append(f"✓ Đặt user.name = {name}")
    if email and _run(["config", "user.email"], check=False).stdout.strip() != email:
        _run(["config", "user.email", email])
        notes.append(f"✓ Đặt user.email = {email}")

    wanted = (cfg.git.remote_url or "").strip()
    if wanted:
        current = _run(["remote", "get-url", "origin"], check=False)
        if current.returncode != 0 or current.stdout.strip() != wanted:
            notes.append("✓ " + set_remote(wanted))
    return notes


def commit_message(cfg, file_count: int) -> str:
    """Dựng lời commit từ mẫu người dùng đặt. Mẫu hỏng thì dùng mặc định."""
    now = dt.datetime.now()
    fields = {"ngay": now.strftime("%d/%m/%Y"),
              "gio": now.strftime("%H:%M"),
              "so_file": file_count}
    template = (cfg.git.commit_template or "").strip() or "Sao lưu {ngay} {gio}"
    try:
        return template.format(**fields) or "Sao lưu"
    except (KeyError, IndexError, ValueError):
        return f"Sao lưu {fields['ngay']} {fields['gio']}"


def write_sanitized_settings() -> pathlib.Path | None:
    """Ghi ``config/settings.example.json`` — settings.json đã lọc sạch khoá.

    settings.json thật bị .gitignore bỏ qua. Nhưng phần lớn nội dung của nó là
    thông số đã dò ra bằng nhiều lần chạy hỏng (``tool_ids`` của Flow, ngưỡng
    stall, vai từng profile) — mất là dò lại từ đầu. Bản này giữ hết những thứ
    đó và chỉ để trống đúng phần khoá.
    """
    try:
        cfg = load_config()
    except Exception:  # noqa: BLE001 — settings.json hỏng thì bỏ qua, đừng chặn đẩy
        return None

    data = json.loads(cfg.model_dump_json())
    data.get("groq", {})["api_keys"] = []
    data.get("groq", {})["voice_settings_path"] = ""
    git = data.get("git", {})
    git["token"] = ""
    # URL dạng ``https://ai-đó:token@github.com/…`` cũng là một chỗ rò khoá.
    git["remote_url"] = strip_credentials(git.get("remote_url", ""))

    root = str(PROJECT_ROOT)
    blob = json.dumps(data, ensure_ascii=False, indent=2)
    # Rút gọn cả hai kiểu dấu gạch để bản mẫu clone về máy khác vẫn đọc được.
    for variant in (root.replace("\\", "\\\\"), root.replace("\\", "/")):
        blob = blob.replace(variant, _ROOT_TOKEN)

    SANITIZED_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SANITIZED_SETTINGS.write_text(blob + "\n", encoding="utf-8")
    return SANITIZED_SETTINGS


_SECRET_HINT = re.compile(
    r"(sk-[A-Za-z0-9]{16,}|gsk_[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AIza[A-Za-z0-9_\-]{20,})"
)


def scan_staged_for_secrets() -> list[str]:
    """Tìm chuỗi trông như khoá API trong phần đã ``git add``.

    Đây là lưới an toàn cuối, không phải bộ quét bảo mật: nó chỉ bắt bốn dạng
    tiền tố hay gặp (OpenAI, Groq, GitHub, Google). Bắt được thì dừng hẳn lượt
    đẩy — đẩy nhầm một khoá lên kho công khai là phải thu hồi khoá, không sửa
    được bằng commit sau.
    """
    diff = _run(["diff", "--cached", "--unified=0"], check=False)
    if diff.returncode != 0:
        return []
    hits: list[str] = []
    current = ""
    for line in diff.stdout.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
        elif line.startswith("+") and _SECRET_HINT.search(line):
            hits.append(f"{current}: {_SECRET_HINT.search(line).group(0)[:12]}…")
    return hits


def commit_and_push(message: str = "", *, push: bool = True,
                    progress=None, cfg=None) -> str:
    """add → commit → push, trả về nhật ký nhiều dòng cho bảng hiển thị.

    ``progress(str)`` được gọi trước mỗi bước để bảng cập nhật dòng trạng thái.
    ``message`` để trống thì dựng từ mẫu trong Cài đặt (``cfg.git``).
    """
    def step(text: str) -> None:
        if progress is not None:
            progress(text)

    if not is_repo():
        raise GitError("Thư mục này chưa phải kho Git — bấm 'Tạo kho Git' trước.")

    if cfg is None:
        cfg = load_config()
    token = cfg.git.token_plain()

    log: list[str] = []
    log.extend(apply_settings(cfg))

    step("Đang ghi bản cấu hình đã lọc khoá…")
    sanitized = write_sanitized_settings()
    if sanitized is not None:
        log.append(f"✓ Đã cập nhật {sanitized.name} (bản cấu hình không khoá)")

    step("Đang gom thay đổi…")
    _run(["add", "-A"])

    staged = _run(["diff", "--cached", "--name-only"], check=False).stdout.split()
    if not staged:
        log.append("• Không có gì để commit.")
        if not push:
            return "\n".join(log)
    else:
        step("Đang dò khoá API lọt vào commit…")
        leaks = scan_staged_for_secrets()
        if leaks:
            _run(["reset"], check=False)
            raise GitError(
                "DỪNG LẠI — có chuỗi trông như khoá API trong thay đổi:\n  "
                + "\n  ".join(leaks[:5])
                + "\n\nĐã bỏ gom (git reset). Xoá khoá khỏi file hoặc thêm file "
                  "đó vào .gitignore rồi đẩy lại."
            )

        step(f"Đang commit {len(staged)} file…")
        _run(["commit", "-m", message.strip() or commit_message(cfg, len(staged))])
        head = _run(["log", "-1", "--pretty=%h %s"], check=False).stdout.strip()
        log.append(f"✓ Đã commit {len(staged)} file — {head}")

    if not push:
        return "\n".join(log)

    remote = _run(["remote", "get-url", "origin"], check=False)
    if remote.returncode != 0:
        log.append("• Chưa gắn remote nên chỉ commit ở máy. Dán URL vào ô "
                   "'Địa chỉ kho' rồi bấm Lưu để đẩy lên.")
        return "\n".join(log)

    branch = _run(["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
    step(f"Đang đẩy nhánh {branch} lên origin…")
    has_upstream = _run(["rev-parse", "--abbrev-ref", "@{upstream}"],
                        check=False).returncode == 0
    args = ["push", "origin", branch] if has_upstream else ["push", "-u", "origin", branch]
    proc = _run(args, timeout=NETWORK_TIMEOUT, check=False, token=token)
    if proc.returncode != 0:
        detail = _scrub(proc.stderr or proc.stdout or "", token)
        if "Authentication failed" in detail or "could not read Username" in detail:
            raise GitError(
                "Máy chủ không nhận thông tin đăng nhập.\n"
                + ("Token đã lưu có thể hết hạn hoặc thiếu quyền 'repo' — dán "
                   "token mới vào bảng rồi bấm Lưu.\n\n" if token else
                   "Chưa lưu token nào; dán Personal Access Token vào bảng rồi "
                   "bấm Lưu.\n\n")
                + detail
            )
        # Cố ý KHÔNG tự --force: mất lịch sử trên máy chủ là mất thật.
        if "non-fast-forward" in detail or "fetch first" in detail or "rejected" in detail:
            raise GitError(
                "Máy chủ có commit mà máy này chưa có nên từ chối nhận.\n"
                "Chạy 'git pull --rebase origin " + branch + "' trong terminal "
                "rồi đẩy lại. (Nút này cố ý không bao giờ dùng --force.)\n\n" + detail
            )
        raise GitError("Đẩy thất bại:\n" + detail)

    log.append(f"✓ Đã đẩy lên origin/{branch}")
    return "\n".join(log)
