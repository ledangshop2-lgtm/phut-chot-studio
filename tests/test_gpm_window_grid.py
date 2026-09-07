"""Cửa sổ trình duyệt xếp theo lưới CỐ ĐỊNH 8 cột x 2 hàng, dính sát nhau.

Ô không đổi kích thước theo số cửa sổ đang mở, cao hơn là rộng, không có khe hở
giữa các cửa sổ, và 8 ô ngang x 2 ô dọc phải phủ ĐÚNG bằng vùng làm việc của màn
hình — không hở mép, không tràn ra ngoài.
"""
from __future__ import annotations

from app.core.config import AppConfig
from app.gpm.window_grid import (
    GRID_CAPACITY, GRID_COLUMNS, GRID_GAP, GRID_ROWS, ProfileWindowGrid,
    grid_geometry, plan_cells,
)
from app.profile_backends import ProfileBackendClient

WIDE = (0, 0, 3440, 1392)
SECOND = (-1920, 444, 1920, 1032)
# Chiều rộng lẻ: 2555 / 8 = 319 dư 3. Phần dư phải được rải chứ không bỏ đi.
ODD = (0, 0, 2555, 1050)


def _overlaps(first, second) -> bool:
    fx, fy, fw, fh = first
    sx, sy, sw, sh = second
    return not (fx + fw <= sx or sx + sw <= fx or fy + fh <= sy or sy + sh <= fy)


# ── hình dạng lưới ─────────────────────────────────────────────────────────
def test_the_grid_is_eight_columns_by_two_rows_without_gaps():
    assert (GRID_COLUMNS, GRID_ROWS) == (8, 2)
    assert GRID_CAPACITY == 16
    assert GRID_GAP == 0


def test_8_by_2_grid_fills_rows_evenly_without_overlap():
    work = (0, 0, 1920, 1080)
    cells = [grid_geometry(slot, work) for slot in range(GRID_CAPACITY)]

    assert len(set(cells)) == 16
    assert {(width, height) for _x, _y, width, height in cells} == {(240, 540)}
    assert cells[0][1] == cells[7][1]       # first eight share row 1
    assert cells[0][0] < cells[1][0] < cells[2][0] < cells[7][0]
    assert cells[8][0] == cells[0][0]       # ninth starts row 2, column 1
    assert cells[8][1] > cells[0][1]
    assert cells[15][0] == cells[7][0]
    assert cells[15][1] > cells[7][1]

    for index, first in enumerate(cells):
        fx, fy, fw, fh = first
        assert fx >= 0 and fy >= 0
        assert fx + fw <= 1920
        assert fy + fh <= 1080
        for second in cells[index + 1:]:
            assert not _overlaps(first, second)


def test_tiles_touch_each_other_and_reach_every_edge_of_the_screen():
    """Không khe hở: ô kề nhau dính sát, và lưới chạm đúng bốn mép màn hình."""
    for work in (WIDE, ODD, SECOND):
        left, top, width, height = work
        cells = [grid_geometry(slot, work) for slot in range(GRID_CAPACITY)]

        assert min(x for x, _y, _w, _h in cells) == left
        assert min(y for _x, y, _w, _h in cells) == top
        assert max(x + w for x, _y, w, _h in cells) == left + width
        assert max(y + h for _x, y, _w, h in cells) == top + height

        # Ô kế bên bắt đầu đúng chỗ ô trước kết thúc -> không hở, không đè.
        for slot in range(GRID_CAPACITY):
            x, y, w, h = cells[slot]
            if slot % GRID_COLUMNS + 1 < GRID_COLUMNS:
                assert cells[slot + 1][0] == x + w
            if slot + GRID_COLUMNS < GRID_CAPACITY:
                assert cells[slot + GRID_COLUMNS][1] == y + h


def test_leftover_pixels_are_spread_not_dropped():
    """2555 px cho 8 cột: ba cột rộng hơn 1 px, tổng vẫn đúng 2555."""
    cells = [grid_geometry(slot, ODD) for slot in range(GRID_CAPACITY)]
    column_widths = [cells[slot][2] for slot in range(GRID_COLUMNS)]

    assert sum(column_widths) == ODD[2]
    assert set(column_widths) == {319, 320}


# ── lưới không đổi theo số cửa sổ ──────────────────────────────────────────
def test_a_tile_is_the_same_size_whether_five_or_sixteen_windows_open():
    few = plan_cells(5, [WIDE])
    full = plan_cells(GRID_CAPACITY, [WIDE])

    assert len(few) == 5
    assert len(full) == 16
    assert few == full[:5]
    assert {cell[2:] for cell in full} == {(430, 696)}
    for index, first in enumerate(full):
        for second in full[index + 1:]:
            assert not _overlaps(first, second)


def test_a_single_screen_keeps_every_window_on_it():
    cells = plan_cells(6, [WIDE])

    assert all(cell[0] >= 0 for cell in cells)
    assert len(cells) == 6


def test_the_main_screen_fills_up_before_anything_lands_on_the_second():
    cells = plan_cells(24, [WIDE, SECOND])

    assert len(cells) == 24
    assert all(cell[0] >= 0 for cell in cells[:GRID_CAPACITY])
    assert all(cell[0] < 0 for cell in cells[GRID_CAPACITY:])


def test_every_tile_stays_inside_its_screen():
    cells = plan_cells(24, [WIDE, SECOND])

    for x, y, width, height in cells:
        inside_wide = (x >= WIDE[0] and y >= WIDE[1]
                       and x + width <= WIDE[0] + WIDE[2]
                       and y + height <= WIDE[1] + WIDE[3])
        inside_second = (x >= SECOND[0] and y >= SECOND[1]
                         and x + width <= SECOND[0] + SECOND[2]
                         and y + height <= SECOND[1] + SECOND[3])
        assert inside_wide or inside_second, (x, y, width, height)


# ── cấp ô cho profile ──────────────────────────────────────────────────────
def test_grid_keeps_a_profile_in_its_slot_and_reuses_released_cells():
    grid = ProfileWindowGrid(work_area=(100, 50, 1600, 800))

    first = grid.start_params("p1")
    second = grid.start_params("p2")
    again = grid.start_params("p1")

    assert first["window_pos"] == again["window_pos"]
    assert first["window_size"] == again["window_size"]
    assert first["window_pos"] != second["window_pos"]
    assert first["window_size"] == second["window_size"]

    grid.release("p1")
    replacement = grid.start_params("p3")
    assert replacement["window_pos"] == first["window_pos"]


def test_an_earlier_window_never_moves_when_more_profiles_open():
    """Lưới cố định: mở thêm cửa sổ không được đẩy cửa sổ cũ đi chỗ khác."""
    grid = ProfileWindowGrid(work_area=(0, 0, 1920, 1080))

    before = grid.start_params("p1")
    for index in range(2, 20):
        grid.start_params(f"p{index}")
    after = grid.start_params("p1")

    assert before == after


def test_scale_follows_the_tile_and_never_passes_one():
    tiny = ProfileWindowGrid(work_area=(0, 0, 800, 400))
    roomy = ProfileWindowGrid(work_area=WIDE)

    tiny_scale = float(tiny.start_params("p1")["window_scale"])
    roomy_scale = float(roomy.start_params("p1")["window_scale"])

    assert 0.0 < tiny_scale <= 1.0
    assert 0.0 < roomy_scale <= 1.0
    # Ô 8x2 luôn nhỏ hơn khổ 1280x720, nên nội dung phải được thu lại vừa ô.
    assert tiny_scale < roomy_scale < 1.0


def test_a_deliberately_smaller_scale_is_respected():
    grid = ProfileWindowGrid(work_area=WIDE)

    params = grid.start_params("p1", {"window_scale": 0.05})

    assert float(params["window_scale"]) == 0.1  # sàn 0.1, không nhỏ hơn


def test_slots_wrap_at_the_grid_ceiling():
    grid = ProfileWindowGrid(work_area=WIDE)

    cells = {grid.start_params(f"p{i}")["window_pos"] for i in range(40)}

    # 16 ô rồi quay vòng: không sinh ra ô thứ 17 nằm ngoài màn hình.
    assert len(cells) <= GRID_CAPACITY


class _FakeGpm:
    def __init__(self):
        self.started = []
        self.closed = []

    def start(self, profile_id, **params):
        self.started.append((profile_id, params))
        return {"remote_debugging_port": 9333}

    def close_profile(self, profile_id):
        self.closed.append(profile_id)
        return {"success": True}


def test_backend_applies_grid_to_every_gpm_start_and_releases_on_close():
    backend = ProfileBackendClient(AppConfig())
    fake = _FakeGpm()
    backend.gpm = fake
    backend.window_grid = ProfileWindowGrid(work_area=(0, 0, 1920, 1080))

    backend.start("p1", skip_proxy_check="true", window_size="1280,720")
    backend.start("p2")

    first = fake.started[0][1]
    second = fake.started[1][1]
    assert first["skip_proxy_check"] == "true"
    assert first["window_pos"] == "0,0"
    assert first["window_size"] == "240,540"    # 1920/8 x 1080/2, không khe hở
    assert second["window_pos"] == "240,0"      # dính sát ô đầu
    assert second["window_size"] == first["window_size"]

    old_position = first["window_pos"]
    backend.close_profile("p1")
    backend.start("p3")
    assert fake.started[-1][1]["window_pos"] == old_position


def test_single_screen_setting_keeps_windows_off_the_second_monitor():
    grid = ProfileWindowGrid(work_areas=[WIDE, SECOND], use_all_screens=False)

    # work_areas được truyền thẳng nên vẫn dùng cả hai; cờ chỉ đổi cách DÒ màn
    # hình khi không ai truyền vùng làm việc vào.
    assert grid.areas() == [WIDE, SECOND]

    detected = ProfileWindowGrid(use_all_screens=False)
    assert len(detected.areas()) == 1
    assert detected.capacity() == GRID_CAPACITY
