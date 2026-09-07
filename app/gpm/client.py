"""Client for the GPM Login Local API.

Thin, typed wrapper over the REST API exposed by GPMLoginGlobal on
127.0.0.1:9495. Only read + start/close are implemented here; higher-level
concerns (profile classification, locking) live in the profiles module.

The response envelope is uniform:
    {"success": bool, "data": <payload>, "message": str|None, "sender": str}
List endpoints wrap the rows in a pagination object:
    data = {"current_page", "per_page", "total", "last_page", "data": [...]}
"""
import logging
import os
import time
from typing import Any

import httpx

from app.core.config import GpmConfig

from .models import Group, Profile

log = logging.getLogger(__name__)


class GpmError(RuntimeError):
    """Raised when the GPM API is unreachable or returns success=false."""

    def __init__(self, message: str, *, status: int | None = None,
                 payload: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


class GpmProfileMissing(GpmError):
    """GPM khẳng định profile này không còn tồn tại.

    Đáng được tách riêng vì đây là lỗi KHÔNG thể thử lại: hồ sơ đã bị xoá bên
    GPM, mọi lượt ``profiles/start`` sau đó chỉ trả về NullReferenceException.
    """


class GpmNotConnected(GpmError):
    """Bản thân GPMLogin chưa nối được vào cơ sở dữ liệu của nó.

    Cũng là lỗi KHÔNG thể thử lại từ phía app: API vẫn trả lời, nhưng mọi lệnh
    đều bị chặn ở tầng dưới với "Local database not connected. Call
    ConnectAsync() first". Chỉ người dùng gỡ được, bằng cách mở cửa sổ GPMLogin
    và đăng nhập lại. Thử lại vòng vòng chỉ tạo ra hàng nghìn dòng cảnh báo mà
    không lần nào khác lần nào.
    """


# Câu này do chính GPMLogin trả về; giữ nguyên chữ để dò cho khớp.
_NOT_CONNECTED = "local database not connected"


class GPMClient:
    def __init__(self, config: GpmConfig | None = None) -> None:
        self.config = config or GpmConfig()
        self._client = httpx.Client(
            base_url=self.config.base_url,
            timeout=self.config.timeout,
            headers={"Accept": "application/json"},
        )

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "GPMClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- low level ---------------------------------------------------------
    def _request(self, method: str, path: str, **kwargs: Any) -> dict:
        last_exc: Exception | None = None
        for attempt in range(self.config.retries + 1):
            try:
                resp = self._client.request(method, path, **kwargs)
                resp.raise_for_status()
                payload = resp.json()
                if not isinstance(payload, dict) or not payload.get("success", False):
                    msg = (payload or {}).get("message") or "GPM API returned success=false"
                    if _NOT_CONNECTED in str(msg).lower():
                        raise GpmNotConnected(msg, status=resp.status_code,
                                              payload=payload)
                    # GPMLoginGlobal v5.0.8 bug: endpoint profiles/stop trả về
                    # success=false kèm message="OK" dù đã dừng profile thành công.
                    if ("profiles/stop" in path or "profiles/close" in path) and str(msg).strip().upper() == "OK":
                        return payload
                    raise GpmError(msg, status=resp.status_code, payload=payload)
                return payload
            except httpx.HTTPStatusError as exc:
                # Vài bản GPM trả lỗi "chưa nối CSDL" kèm mã 4xx/5xx thay vì
                # success=false, và câu đó chỉ nằm trong thân phản hồi.
                body = ""
                try:
                    body = exc.response.text or ""
                except Exception:  # noqa: BLE001
                    pass
                if _NOT_CONNECTED in body.lower():
                    raise GpmNotConnected(
                        body.strip()[:200] or str(exc),
                        status=exc.response.status_code) from exc
                last_exc = exc
                if attempt < self.config.retries:
                    time.sleep(self.config.retry_backoff * (attempt + 1))
                    continue
                raise GpmError(f"GPM API request failed ({method} {path}): {exc}") from exc
            except httpx.HTTPError as exc:  # transport errors: retry
                last_exc = exc
                if attempt < self.config.retries:
                    time.sleep(self.config.retry_backoff * (attempt + 1))
                    continue
                raise GpmError(f"GPM API request failed ({method} {path}): {exc}") from exc
        raise GpmError(f"GPM API request failed ({method} {path}): {last_exc}")

    # -- health ------------------------------------------------------------
    def ping(self, *, timeout: float | None = 2.0) -> bool:
        """True if the local API answers. Does not open anything.

        Cố tình KHÔNG đi qua ``_request``: đèn GPM được hỏi lại vài giây một
        lần, nên nó phải trả lời nhanh hoặc thôi. Đường ``_request`` dùng
        timeout 30s kèm 2 lần thử lại có nghỉ giữa chừng — với một GPM đang
        treo thì một lần "ping" ngốn cả phút rưỡi.
        """
        try:
            resp = self._client.request(
                "GET", "", timeout=timeout if timeout is not None else self.config.timeout)
            resp.raise_for_status()
            payload = resp.json()
            return isinstance(payload, dict) and bool(payload.get("success", False))
        except Exception:  # noqa: BLE001  (mọi lỗi đều nghĩa là "chưa online")
            return False

    # -- read --------------------------------------------------------------
    def list_profiles(
        self,
        *,
        page: int = 1,
        per_page: int = 100,
        group_id: str | None = None,
        search: str | None = None,
    ) -> tuple[list[Profile], dict]:
        params: dict[str, Any] = {"page": page, "per_page": per_page}
        if group_id:
            params["group_id"] = group_id
        if search:
            params["search"] = search
        data = self._request("GET", "profiles", params=params)["data"]
        rows = data.get("data", []) if isinstance(data, dict) else []
        return [Profile.model_validate(r) for r in rows], data

    def list_all_profiles(self, *, group_id: str | None = None) -> list[Profile]:
        out: list[Profile] = []
        page = 1
        while True:
            rows, meta = self.list_profiles(page=page, per_page=100, group_id=group_id)
            out.extend(rows)
            if page >= int(meta.get("last_page", page)):
                break
            page += 1
        return out

    def list_groups(self) -> list[Group]:
        data = self._request("GET", "groups")["data"]
        rows = data.get("data", []) if isinstance(data, dict) else data
        return [Group.model_validate(r) for r in rows]

    # -- control -----------------------------------------------------------
    def start(self, profile_id: str, **params: Any) -> dict:
        """Open a profile browser. Returns the raw `data` payload, which is
        expected to carry the remote debugging address for CDP attach.
        The exact field names are confirmed live before we rely on them."""
        return self._request("GET", f"profiles/start/{profile_id}", params=params or None)["data"]

    def close_profile(self, profile_id: str) -> dict:
        """Đóng trình duyệt của profile.

        GPM trả về ``success=true`` cho MỌI đường dẫn không tồn tại — payload
        chào mừng của trang gốc — nên một endpoint sai vẫn trông như đóng
        thành công trong khi Chrome còn nguyên. v5.0.8 đổi tên route thành
        ``profiles/stop``; ``profiles/close`` của bản cũ giờ rơi vào đúng cái
        bẫy đó. Thử lần lượt và chỉ chấp nhận phản hồi THẬT.
        """
        last: GpmError | None = None
        for path in (f"profiles/stop/{profile_id}", f"profiles/close/{profile_id}"):
            try:
                payload = self._request("GET", path)
            except GpmError as exc:
                if "PROFILE_NOT_FOUND" in str(exc).upper():
                    raise GpmProfileMissing(
                        f"GPM không còn profile {profile_id}") from exc
                if exc.payload and str(exc.payload.get("message", "")).strip().upper() == "OK":
                    payload = exc.payload
                else:
                    last = exc
                    continue
            if self._is_unknown_route(payload):
                last = GpmError(f"GPM không có endpoint {path}", payload=payload)
                continue
            self.kill_profile_processes(profile_id)
            return payload
        self.kill_profile_processes(profile_id)
        raise last or GpmError(
            f"GPM không đóng được profile {profile_id}: không có endpoint nào khớp")

    @staticmethod
    def kill_profile_processes(profile_id: str) -> int:
        """Dọn dẹp triệt để tiến trình chrome.exe/gpmdriver.exe giữ thư mục profile.

        Khi GPM mất dấu hoặc gặp lỗi, endpoint profiles/stop không tắt được Chrome
        mồ côi, làm thư mục user-data-dir bị khoá dẫn tới lỗi ProfileInUse liên tục.
        """
        if not profile_id or len(str(profile_id).strip()) < 5:
            return 0
        target_id = str(profile_id).strip().lower()
        killed = 0
        try:
            import psutil
            current_pid = os.getpid()
            for p in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    pid = p.info["pid"]
                    if pid == current_pid:
                        continue
                    name = (p.info["name"] or "").lower()
                    if not any(k in name for k in ("chrome", "chromium", "gpmdriver")):
                        continue
                    cmdline = " ".join(p.info["cmdline"] or []).lower()
                    if target_id in cmdline:
                        p.kill()
                        killed += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
                except Exception:
                    pass
        except Exception as exc:
            log.debug("kill_profile_processes error: %s", exc)
        return killed

    @staticmethod
    def _is_unknown_route(payload: dict) -> bool:
        """True khi GPM trả payload chào mừng thay vì kết quả của endpoint."""
        return str((payload or {}).get("data") or "").strip() == "GPMLogin Global API"
