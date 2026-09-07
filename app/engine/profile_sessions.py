"""Sổ trình duyệt GPM dùng chung cho MỌI mục đang chạy.

Trước đây sổ này nằm trong từng ``WorkflowExecutor``, tức là mỗi mục một sổ.
Trong một mục thì nó đã làm đúng việc cần làm: hai node GPT sẵn sàng cùng lúc
dùng CHUNG một trình duyệt, mỗi node một tab. Nhưng khoá profile lại nằm ở
CSDL và mang tính toàn app, nên hai MỤC chạy song song tranh nhau đúng một
profile: mục thứ hai chờ 45 giây rồi chết với "profile đang được workflow khác
sử dụng".

Chuyển sổ lên Runtime là gỡ đúng chỗ đó. Mỗi mục mở một "lượt thuê"
(:class:`SessionLease`); cùng một profile vẫn chỉ mở MỘT trình duyệt và khoá
CSDL vẫn chỉ lấy MỘT lần, còn số mục đang dùng nó thì đếm bằng số lượt thuê.
Trình duyệt chỉ được tắt khi lượt thuê CUỐI CÙNG buông ra — nên mục 1 xong
không kéo sập tab GPT mà mục 2 đang chạy.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field


@dataclass
class _Entry:
    """Một profile đang mở + danh sách lượt thuê đang bám vào nó."""

    task: asyncio.Task
    leases: set[int] = field(default_factory=set)
    # Bất kỳ mục nào yêu cầu "đóng hẳn profile này khi xong" đều bật cờ; nó
    # được tôn trọng lúc lượt thuê cuối cùng buông ra.
    force_close: bool = False


class _OrderedIds:
    """Tập id giữ nguyên THỨ TỰ dùng lần đầu.

    Thứ tự này đi thẳng vào những việc người dùng nhìn thấy — tắt VPN và đóng
    trình duyệt chạy theo đúng nó — nên một ``set`` thường là sai: nó cho ra
    thứ tự khác nhau giữa hai lần chạy y hệt.
    """

    __slots__ = ("_order",)

    def __init__(self) -> None:
        self._order: dict[str, None] = {}

    def add(self, value: str) -> None:
        self._order.setdefault(str(value), None)

    def discard(self, value: str) -> None:
        self._order.pop(str(value), None)

    def clear(self) -> None:
        self._order.clear()

    def __contains__(self, value: object) -> bool:
        return str(value) in self._order

    def __iter__(self):
        return iter(list(self._order))

    def __len__(self) -> int:
        return len(self._order)

    def __repr__(self) -> str:  # pragma: no cover — chỉ để đọc log
        return repr(list(self._order))


class SessionLease:
    """Một mục đang chạy. Giữ nó để sau này biết phải nhả những profile nào."""

    __slots__ = ("name", "profiles")

    def __init__(self, name: str = "") -> None:
        self.name = name
        self.profiles = _OrderedIds()

    def __repr__(self) -> str:  # pragma: no cover — chỉ để đọc log
        return f"<SessionLease {self.name or id(self)} profiles={self.profiles!r}>"


class SharedProfileSessions:
    """Mở/đóng trình duyệt GPM theo số mục thật sự còn cần nó."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._entries: dict[str, _Entry] = {}

    # -- vòng đời một mục --------------------------------------------------
    def lease(self, name: str = "") -> SessionLease:
        return SessionLease(name)

    def users(self, profile_id: str) -> int:
        """Số mục đang dùng chung profile này (0 = chưa mở)."""
        entry = self._entries.get(str(profile_id))
        return len(entry.leases) if entry is not None else 0

    def is_open(self, profile_id: str) -> bool:
        return str(profile_id) in self._entries

    def request_close(self, profile_id: str) -> None:
        """Đánh dấu profile phải đóng hẳn khi lượt thuê cuối cùng buông ra."""
        entry = self._entries.get(str(profile_id))
        if entry is not None:
            entry.force_close = True

    # -- lấy phiên ---------------------------------------------------------
    async def session(self, lease: SessionLease, profile,
                      opener: Callable[..., Awaitable]):
        """Phiên trình duyệt của *profile*, mở mới nếu chưa ai mở.

        ``opener`` chỉ được gọi MỘT lần cho mỗi profile đang mở: mục thứ hai
        chờ đúng cái task ấy thay vì gọi GPM lần nữa.

        Mở hỏng thì bỏ luôn bản ghi. Giữ lại một task đã lỗi nghĩa là mọi mục
        sau đều nhận lại y nguyên lỗi cũ mà không hề thử lại — trong khi lý do
        hỏng (GPM đang bận khởi động) thường đã tự hết sau vài giây.
        """
        profile_id = str(profile.id)
        async with self._lock:
            entry = self._entries.get(profile_id)
            if entry is None:
                entry = _Entry(task=asyncio.create_task(
                    opener(profile), name=f"graph-profile:{profile_id}"))
                self._entries[profile_id] = entry
            entry.leases.add(id(lease))
            lease.profiles.add(profile_id)
            task = entry.task
        try:
            # Một node bị hủy không được phép hủy lượt mở mà node khác đang đợi.
            return await asyncio.shield(task)
        except BaseException:
            await self._forget_failed(profile_id, task)
            raise

    async def _forget_failed(self, profile_id: str, task: asyncio.Task) -> None:
        # Node gọi bị hủy giữa chừng KHÔNG phải là lượt mở hỏng: ``shield`` để
        # lượt mở chạy tiếp cho những mục khác đang đợi cùng profile.
        if not task.done() or task.cancelled() or task.exception() is None:
            return
        async with self._lock:
            entry = self._entries.get(profile_id)
            if entry is not None and entry.task is task:
                self._entries.pop(profile_id, None)

    # -- bỏ một phiên (mở lại từ đầu) --------------------------------------
    async def drop(self, profile_id: str) -> asyncio.Task | None:
        """Quên phiên hiện tại của profile; lần gọi sau sẽ mở GPM lại từ đầu.

        Dùng cho đường phục hồi: đóng hẳn Chrome rồi lấy CDP mới. Bản ghi bị bỏ
        cho MỌI mục, vì cái endpoint cũ đã chết với tất cả.
        """
        async with self._lock:
            entry = self._entries.pop(str(profile_id), None)
        return entry.task if entry is not None else None

    # -- nhả ---------------------------------------------------------------
    async def release(self, lease: SessionLease) -> list[tuple[object, bool]]:
        """Nhả mọi profile của *lease*.

        Trả về danh sách ``(phiên, có_đóng_hẳn_không)`` của những profile vừa
        hết người dùng — chỉ chừng đó mới được tắt VPN + đóng trình duyệt +
        nhả khoá CSDL. Profile còn mục khác đang dùng KHÔNG xuất hiện ở đây.
        """
        async with self._lock:
            dying: list[tuple[asyncio.Task, bool]] = []
            # Theo đúng thứ tự profile được dùng lần đầu: tắt VPN và đóng
            # trình duyệt là việc người dùng nhìn thấy, không nên đảo lung tung.
            for profile_id in lease.profiles:
                entry = self._entries.get(profile_id)
                if entry is None:
                    continue
                entry.leases.discard(id(lease))
                if not entry.leases:
                    self._entries.pop(profile_id, None)
                    dying.append((entry.task, entry.force_close))
            lease.profiles.clear()

        if not dying:
            return []
        results = await asyncio.gather(*(task for task, _ in dying),
                                       return_exceptions=True)
        return [(session, force)
                for session, (_task, force) in zip(results, dying)
                # Lượt mở hỏng đã tự nhả/đánh dấu profile rồi, không nhả lần nữa.
                if not isinstance(session, BaseException)]


__all__ = ["SessionLease", "SharedProfileSessions"]
