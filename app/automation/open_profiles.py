"""Sổ theo dõi các profile GPM đang mở và endpoint CDP của chúng.

GPM không có API hỏi "profile này đang chạy ở cổng nào", và gọi start lần hai
chỉ nhận về ProfileInUse. Nhưng chính app này mở chúng, nên chỉ cần ghi lại lúc
mở là đủ.

Nhờ sổ này, lượt đăng YouTube tới giờ vẫn đăng được ngay cả khi profile đang bận
với một mục khác: thay vì mở GPM lần nữa, nó bám vào trình duyệt đang chạy và mở
thêm MỘT TAB — đúng cách mà các node chạy song song trong cùng một sơ đồ đang
dùng. Cờ "giữ chỗ" (hold) ngăn mục kia đóng trình duyệt giữa chừng khi xong việc.
"""
from __future__ import annotations

import threading


class OpenProfiles:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._urls: dict[str, str] = {}
        self._holds: dict[str, int] = {}

    def remember(self, profile_id: str, cdp_url: str) -> None:
        if not profile_id or not cdp_url:
            return
        with self._lock:
            self._urls[str(profile_id)] = str(cdp_url)

    def forget(self, profile_id: str) -> None:
        with self._lock:
            self._urls.pop(str(profile_id), None)

    def cdp_url(self, profile_id: str) -> str:
        with self._lock:
            return self._urls.get(str(profile_id), "")

    # -- giữ chỗ ------------------------------------------------------------
    def hold(self, profile_id: str) -> None:
        """Báo rằng có việc đang bám nhờ trình duyệt này — đừng đóng nó."""
        with self._lock:
            key = str(profile_id)
            self._holds[key] = self._holds.get(key, 0) + 1

    def unhold(self, profile_id: str) -> None:
        with self._lock:
            key = str(profile_id)
            left = self._holds.get(key, 0) - 1
            if left > 0:
                self._holds[key] = left
            else:
                self._holds.pop(key, None)

    def held(self, profile_id: str) -> bool:
        with self._lock:
            return self._holds.get(str(profile_id), 0) > 0
