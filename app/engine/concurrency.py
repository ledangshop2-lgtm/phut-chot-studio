"""Trần số luồng chạy song song, tính TRÊN TOÀN APP.

Sơ đồ của MỘT mục đã chạy song song từ trước: node nào đủ đầu vào là chạy ngay.
Cái thiếu là hai chuyện khác:

1. Nhiều MỤC chạy cùng lúc — mục 1 và mục 2 đều có node GPT, cả hai chỉ cần đủ
   đầu vào là chạy được, không có lý do gì mục 2 phải đợi mục 1 xong.
2. Nhưng không phải node nào cũng nhân bản được. Voice ăn GPU, Ghép video ăn
   ffmpeg + cả ổ đĩa, Flow chiếm SẠCH mọi profile Flow của máy. Ba thứ đó chạy
   hai cái một lúc là chậm hơn chạy lần lượt, chứ không nhanh hơn.

Module này là cái van ở giữa: mỗi loại node có một "khoá trần" (mặc định là
``family`` của nó) và một con số. 0 = không giới hạn. Van đếm số node ĐANG chạy
theo từng khoá, cộng dồn qua mọi mục, và bắt node thứ N+1 xếp hàng.

Trần đọc lại ở ĐÚNG lúc một node xin chỗ, nên sửa số trong Cài đặt là lượt chờ
kế tiếp đã theo số mới — không phải khởi động lại app.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager

# 0 nghĩa là "không giới hạn" ở mọi chỗ trong module này.
UNLIMITED = 0


def node_concurrency_key(block_type) -> str:
    """Khoá trần của một loại node — cả họ dùng chung một trần.

    Flow công cụ và Flow Fast cùng ``family="flow"``, nên chúng chia nhau đúng
    một suất: hai node Flow khác loại vẫn không chạy chồng lên nhau.
    """
    from app.nodes import registry

    value = str(getattr(block_type, "value", block_type) or "")
    spec = registry.spec_for(block_type)
    if spec is None:
        return value
    return spec.concurrency_key or spec.family or spec.type


def default_node_limit(block_type) -> int:
    """Trần mặc định do chính file node khai (``NodeSpec.max_parallel``)."""
    from app.nodes import registry

    spec = registry.spec_for(block_type)
    if spec is None:
        return UNLIMITED
    return max(UNLIMITED, int(spec.max_parallel or 0))


def default_limits() -> dict[str, int]:
    """Bảng trần mặc định của mọi loại node, gom theo khoá."""
    from app.nodes import registry

    limits: dict[str, int] = {}
    for spec in registry.all_specs():
        key = spec.concurrency_key or spec.family or spec.type
        value = max(UNLIMITED, int(spec.max_parallel or 0))
        # Cả họ dùng chung khoá: lấy trần CHẶT NHẤT trong họ, vì trần lỏng hơn
        # của một thành viên không nói được gì về thành viên nặng hơn.
        old = limits.get(key)
        if old is None or old == UNLIMITED or (value and value < old):
            limits[key] = value
    return limits


def node_limit(block_type, cfg=None) -> tuple[str, int]:
    """(khoá trần, số node cùng khoá được chạy song song). 0 = không giới hạn.

    Cài đặt của người dùng (``cfg.concurrency.node_limits``) đè lên số mặc định
    trong file node. Khoá lạ trong cài đặt cũ bị bỏ qua chứ không làm hỏng gì.
    """
    key = node_concurrency_key(block_type)
    limit = default_node_limit(block_type)
    overrides = getattr(getattr(cfg, "concurrency", None), "node_limits", None)
    if isinstance(overrides, dict):
        for candidate in (key, str(getattr(block_type, "value", block_type) or "")):
            if candidate in overrides:
                try:
                    limit = max(UNLIMITED, int(overrides[candidate]))
                except (TypeError, ValueError):
                    pass
                break
    return key, limit


class NodeGate:
    """Van đếm số node đang chạy theo từng khoá trần.

    Cố ý KHÔNG dùng ``asyncio.Semaphore``: semaphore chốt cứng con số lúc tạo,
    còn ở đây trần được đọc lại mỗi lần xin chỗ nên đổi cài đặt giữa chừng vẫn
    có tác dụng ngay. Một ``Condition`` duy nhất cho mọi khoá là đủ: số node
    trong một sơ đồ đếm bằng chục, không phải bằng vạn.
    """

    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._active: dict[str, int] = {}
        self._waiting: dict[str, int] = {}

    def active(self, key: str | None = None) -> int:
        if key is None:
            return sum(self._active.values())
        return int(self._active.get(key, 0))

    def waiting(self, key: str | None = None) -> int:
        if key is None:
            return sum(self._waiting.values())
        return int(self._waiting.get(key, 0))

    def snapshot(self) -> dict[str, int]:
        return {key: count for key, count in self._active.items() if count}

    def load(self) -> dict[str, tuple[int, int]]:
        """{khoá: (đang chạy, đang xếp hàng)} — để giao diện nói được ra.

        Đọc KHÔNG cần khoá: hai bộ đếm chỉ đổi trên chính vòng lặp engine, và
        một con số lệch một nhịp trên thanh trạng thái không hại gì. Chờ khoá
        ở đây thì luồng giao diện đứng hình theo engine — đắt hơn nhiều.
        """
        keys = set(self._active) | set(self._waiting)
        return {key: (int(self._active.get(key, 0)), int(self._waiting.get(key, 0)))
                for key in keys
                if self._active.get(key) or self._waiting.get(key)}

    @asynccontextmanager
    async def hold(self, key: str, limit: int, *,
                   on_wait: Callable[[], None] | None = None):
        """Giữ một suất của *key*. ``limit <= 0`` là đi thẳng, không đếm.

        ``on_wait`` được gọi ĐÚNG MỘT LẦN, chỉ khi thật sự phải xếp hàng — để
        chỗ gọi nói cho người dùng biết node đang chờ suất chứ không phải treo.
        """
        limit = max(UNLIMITED, int(limit or 0))
        if limit <= UNLIMITED:
            yield False
            return

        waited = False
        async with self._condition:
            try:
                while self._active.get(key, 0) >= limit:
                    if not waited:
                        waited = True
                        self._waiting[key] = self._waiting.get(key, 0) + 1
                        if on_wait is not None:
                            try:
                                on_wait()
                            except Exception:  # noqa: BLE001 — báo tin không
                                pass           # được phép làm hỏng lượt chờ
                    await self._condition.wait()
            finally:
                # Kể cả khi node bị hủy giữa lúc đang xếp hàng: bộ đếm phải
                # trở lại đúng, nếu không thanh trạng thái báo "còn 3 node
                # đang chờ" mãi mãi.
                if waited:
                    remaining_wait = self._waiting.get(key, 0) - 1
                    if remaining_wait > 0:
                        self._waiting[key] = remaining_wait
                    else:
                        self._waiting.pop(key, None)
            self._active[key] = self._active.get(key, 0) + 1
        try:
            yield waited
        finally:
            async with self._condition:
                remaining = self._active.get(key, 0) - 1
                if remaining > 0:
                    self._active[key] = remaining
                else:
                    self._active.pop(key, None)
                self._condition.notify_all()


__all__ = [
    "NodeGate", "UNLIMITED", "default_limits", "default_node_limit",
    "node_concurrency_key", "node_limit",
]
