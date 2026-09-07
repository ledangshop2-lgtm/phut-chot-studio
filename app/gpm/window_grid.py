"""Xếp cửa sổ GPM theo lưới CỐ ĐỊNH 8 cột x 2 hàng, phủ kín màn hình.

16 ô cho mỗi màn, mỗi ô cao hơn là rộng (màn 1920x1050 cho ô 240x525) vì cửa sổ
trình duyệt dựng dọc đọc được nhiều nội dung hơn là dàn ngang.

Lưới không co giãn theo số cửa sổ đang mở: mở 3 profile hay 16 profile thì ô vẫn
nằm đúng một chỗ, cùng một kích thước. Nhờ vậy vị trí của từng profile đoán trước
được, và cửa sổ mở sau không bao giờ đè lên cửa sổ mở trước vì lưới vừa bị tính
lại giữa chừng.

Không có khe hở: ``GRID_GAP = 0``. Phần dư của phép chia (1445 / 8 = 180 thừa 5)
được rải cho những ô đầu, nên tổng bề rộng 8 ô luôn ĐÚNG bằng bề rộng vùng làm
việc và tổng bề cao 2 ô đúng bằng bề cao — không hở một pixel nào ở mép phải hay
mép dưới, cũng không tràn ra ngoài màn.

Vùng làm việc là ``rcWork`` (đã trừ taskbar) của chính màn đó, nên hàng cuối
không chui xuống dưới thanh tác vụ. Màn chính luôn được lấp trước; nếu bật
``tile_across_all_screens`` và có nhiều màn, mỗi màn nhận thêm một lưới 8x2 của
riêng nó.
"""
from __future__ import annotations

import ctypes
import os
import threading
from typing import Any

# Lưới cố định: 8 cột x 2 hàng = 16 ô cho mỗi màn hình, ô dọc dài hơn ngang.
GRID_COLUMNS = 8
GRID_ROWS = 2
GRID_CAPACITY = GRID_COLUMNS * GRID_ROWS
# Không khoảng cách giữa các cửa sổ: các ô dính sát nhau, lấp kín màn hình.
GRID_GAP = 0


def primary_work_area() -> tuple[int, int, int, int]:
    """Vùng làm việc của màn chính: x, y, rộng, cao (đã trừ taskbar)."""
    if os.name == "nt":
        class Rect(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long),
            ]

        rect = Rect()
        try:
            # SPI_GETWORKAREA excludes the Windows taskbar, so the bottom row
            # never hides beneath it.
            ok = ctypes.windll.user32.SystemParametersInfoW(  # type: ignore[attr-defined]
                0x0030, 0, ctypes.byref(rect), 0)
            if ok and rect.right > rect.left and rect.bottom > rect.top:
                return (
                    int(rect.left), int(rect.top),
                    int(rect.right - rect.left), int(rect.bottom - rect.top),
                )
        except (AttributeError, OSError):
            pass
    return (0, 0, 1920, 1080)


def monitor_work_areas() -> list[tuple[int, int, int, int]]:
    """Vùng làm việc của TỪNG màn hình đang cắm, màn chính đứng đầu.

    Mỗi màn có taskbar/thanh tác vụ riêng, nên phải hỏi ``rcWork`` của chính nó
    thay vì lấy khung màn chính rồi nhân lên: màn phụ dựng dọc hay đặt lệch trên
    dưới sẽ ra toạ độ sai hoàn toàn.
    """
    if os.name != "nt":
        return [primary_work_area()]

    class Rect(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long), ("top", ctypes.c_long),
            ("right", ctypes.c_long), ("bottom", ctypes.c_long),
        ]

    class MonitorInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_ulong), ("rcMonitor", Rect),
            ("rcWork", Rect), ("dwFlags", ctypes.c_ulong),
        ]

    found: list[tuple[int, int, int, int, int]] = []
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.POINTER(Rect), ctypes.c_double)

        def on_monitor(handle, _hdc, _rect, _data):
            info = MonitorInfo()
            info.cbSize = ctypes.sizeof(MonitorInfo)
            if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
                work = info.rcWork
                width = int(work.right - work.left)
                height = int(work.bottom - work.top)
                if width > 0 and height > 0:
                    # MONITORINFOF_PRIMARY = 1. Màn chính phải đứng đầu: lưới
                    # 8x2 đầu tiên luôn nằm trên màn người dùng đang nhìn.
                    primary = 0 if int(info.dwFlags) & 1 else 1
                    found.append((primary, int(work.left), int(work.top),
                                  width, height))
            return 1

        user32.EnumDisplayMonitors(None, None, callback_type(on_monitor), 0)
    except (AttributeError, OSError):
        found = []

    if not found:
        return [primary_work_area()]
    found.sort(key=lambda row: (row[0], row[1], row[2]))
    return [(left, top, width, height) for _primary, left, top, width, height in found]


def _bands(start: int, total: int, parts: int, gap: int) -> list[tuple[int, int]]:
    """Cắt một cạnh dài ``total`` thành ``parts`` đoạn, KHÔNG bỏ sót pixel nào.

    Phần dư của phép chia được rải cho mỗi đoạn đầu một pixel, nên tổng các đoạn
    (cộng khe hở) luôn đúng bằng ``total``: mép cuối chạm đúng mép màn hình thay
    vì hở một dải vài pixel.
    """
    parts = max(1, int(parts))
    total = max(parts, int(total))
    gap = max(0, int(gap))
    inner = total - gap * (parts + 1)
    if inner < parts:
        # Khe hở nuốt hết chỗ (màn quá nhỏ so với số ô): bỏ khe, giữ ô.
        gap = 0
        inner = total
    base, extra = divmod(inner, parts)
    bands: list[tuple[int, int]] = []
    position = int(start) + gap
    for index in range(parts):
        size = base + (1 if index < extra else 0)
        bands.append((position, max(1, size)))
        position += size + gap
    return bands


def grid_geometry(
        slot: int, work_area: tuple[int, int, int, int] | None = None,
        *, columns: int = GRID_COLUMNS, rows: int = GRID_ROWS,
        gap: int = GRID_GAP) -> tuple[int, int, int, int]:
    """Ô thứ ``slot`` của lưới cố định, lấp trái sang phải rồi xuống hàng dưới."""
    columns = max(1, int(columns))
    rows = max(1, int(rows))
    capacity = columns * rows
    slot = max(0, int(slot)) % capacity
    left, top, total_width, total_height = work_area or primary_work_area()
    horizontal = _bands(left, total_width, columns, gap)
    vertical = _bands(top, total_height, rows, gap)
    x, width = horizontal[slot % columns]
    y, height = vertical[slot // columns]
    return x, y, width, height


def plan_cells(count: int,
               areas: list[tuple[int, int, int, int]] | None = None,
               *, gap: int = GRID_GAP) -> list[tuple[int, int, int, int]]:
    """Vị trí + kích thước cho ``count`` cửa sổ đầu tiên của lưới 8x2.

    Ô nào cũng bằng nhau bất kể mở bao nhiêu cửa sổ; ``count`` chỉ quyết định lấy
    bao nhiêu ô. Hết 16 ô của màn đầu thì tràn sang màn kế tiếp với một lưới 8x2
    khác của riêng màn đó.
    """
    count = max(1, int(count))
    areas = [area for area in (areas or monitor_work_areas())
             if area[2] > 0 and area[3] > 0] or [primary_work_area()]
    cells: list[tuple[int, int, int, int]] = []
    for area in areas:
        for slot in range(GRID_CAPACITY):
            if len(cells) >= count:
                return cells
            cells.append(grid_geometry(slot, area, gap=gap))
    return cells


class ProfileWindowGrid:
    """Cấp ô cho từng profile, an toàn khi nhiều luồng cùng mở trình duyệt.

    Lưới cố định 8x2 nên ô của một profile không đổi khi có thêm cửa sổ mở ra:
    profile giữ đúng ô được cấp cho tới khi ``release()``.
    """

    def __init__(self, *, work_area: tuple[int, int, int, int] | None = None,
                 work_areas: list[tuple[int, int, int, int]] | None = None,
                 use_all_screens: bool = True) -> None:
        if work_areas:
            self._work_areas: list[tuple[int, int, int, int]] | None = list(work_areas)
        elif work_area:
            self._work_areas = [work_area]
        else:
            self._work_areas = None
        self.use_all_screens = bool(use_all_screens)
        self._lock = threading.Lock()
        self._slots: dict[str, int] = {}

    # -- vùng làm việc -----------------------------------------------------
    def areas(self) -> list[tuple[int, int, int, int]]:
        if self._work_areas is not None:
            return list(self._work_areas)
        if not self.use_all_screens:
            return [primary_work_area()]
        return monitor_work_areas()

    def capacity(self) -> int:
        """16 ô cho mỗi màn hình được phép dùng."""
        return GRID_CAPACITY * max(1, len(self.areas()))

    def plan(self, expected: int) -> None:
        """Giữ cho bên gọi cũ: lưới cố định nên không cần báo trước số cửa sổ."""
        return None

    # -- cấp ô -------------------------------------------------------------
    def slot(self, profile_id: str) -> int:
        key = str(profile_id)
        capacity = self.capacity()
        with self._lock:
            existing = self._slots.get(key)
            if existing is not None:
                return existing
            used = set(self._slots.values())
            selected = next(
                (slot for slot in range(capacity) if slot not in used),
                len(self._slots) % capacity,
            )
            self._slots[key] = selected
            return selected

    def geometry(self, profile_id: str) -> tuple[int, int, int, int]:
        """Ô cố định của profile này."""
        slot = self.slot(profile_id)
        areas = self.areas()
        screen = (slot // GRID_CAPACITY) % len(areas)
        return grid_geometry(slot % GRID_CAPACITY, areas[screen])

    def start_params(self, profile_id: str, params: dict[str, Any] | None = None) -> dict:
        """Thêm/thay tham số ``window_pos``/``window_size`` chính thức của GPM."""
        result = dict(params or {})
        x, y, width, height = self.geometry(profile_id)
        result["window_pos"] = f"{x},{y}"
        result["window_size"] = f"{width},{height}"

        # Giữ nội dung trang cân xứng với ô. Tôn trọng một mức thu nhỏ mà người
        # dùng cố ý đặt, nhưng không phóng quá thứ mà ô hiển thị nổi — và cũng
        # không bao giờ vượt 1.0, vì phóng to hơn 100% chỉ làm mất chỗ.
        try:
            requested = float(result.get("window_scale") or 1.0)
        except (TypeError, ValueError):
            requested = 1.0
        fitted = max(0.15, min(width / 1280.0, height / 720.0))
        result["window_scale"] = round(
            min(max(0.1, requested), fitted, 1.0), 3)
        return result

    def release(self, profile_id: str) -> None:
        with self._lock:
            self._slots.pop(str(profile_id), None)

    def assigned(self) -> dict[str, int]:
        with self._lock:
            return dict(self._slots)
