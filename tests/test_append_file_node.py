"""Node Điền thêm vào cuối: đọc bảng đích, đánh STT tiếp, ghi đúng dòng cuối."""
from __future__ import annotations

import asyncio
import pathlib
import zipfile
from xml.etree import ElementTree as ET

import pytest

from app import nodes
from app.blocks.base import BLOCK_IO, DataKind
from app.core.block_schema import BLOCK_LABELS, SCHEMAS
from app.core.config import AppConfig
from app.core.models import Block, BlockType, Edge, Item
from app.engine.stage import StageOutput
from app.nodes import NodeRunContext, _appender as A

APPEND = BlockType("append_file")


# --------------------------------------------------------------------------- #
# Khung chạy tối thiểu: node chỉ cần cfg + cờ chạy tiếp + kênh sự kiện.
class _Executor:
    def __init__(self, cfg, resume: bool = True) -> None:
        self.cfg = cfg
        self._resume = resume
        self.events: list[dict] = []

    def _resume_on(self) -> bool:
        return self._resume

    def _emit(self, **event) -> None:
        self.events.append(event)


def _cfg(tmp_path: pathlib.Path) -> AppConfig:
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    return cfg


def _run(block: Block, values: list[str], cfg, *, resume: bool = True):
    """Chạy node đúng đường mà executor gọi, với dữ liệu vào là văn bản."""
    source = Block(type=BlockType.PROMPT)
    item = Item(name="Muc dien them", blocks=[source, block],
                edges=[Edge(source=source.id, target=block.id)])
    packets = [StageOutput(value) for value in values]
    edge = item.edges[0]
    executor = _Executor(cfg, resume=resume)
    ctx = NodeRunContext(
        executor=executor, item=item, block=block, inputs=packets,
        incoming_edges=[edge], edge_packets=lambda _edge: packets)
    ports = asyncio.run(nodes.spec_of(block).run(ctx))
    return ports, executor


def _xlsx(path: pathlib.Path, table: list[list[str]], sheet: str = "Data") -> None:
    info = A.inspect(path)
    info.sheet = sheet
    A.create(info, table[0], table[1:])


def _read(path: pathlib.Path, sheet: str = "") -> list[list[str]]:
    with zipfile.ZipFile(path) as archive:
        sheets = A._sheet_paths(archive)
        name = sheet or next(iter(sheets))
        rows = A._sheet_rows(archive, sheets[name], A._shared_strings(archive))
    out = []
    for number in sorted(rows):
        values = rows[number]
        out.append([values.get(col, "") for col in range(max(values) + 1)])
    return out


# --------------------------------------------------------------------------- #
# Node có mặt đầy đủ trong app
def test_node_is_registered_with_its_ports_and_params():
    block = Block(type=APPEND)

    assert BLOCK_LABELS[APPEND] == "Điền thêm vào cuối"
    assert nodes.input_labels(block) == ["Nội dung"]
    assert nodes.output_labels(block) == ["Dòng đã điền"]
    assert [row[0] for row in SCHEMAS[APPEND]][:4] == [
        "path", "sheet", "separator", "index_mode"]
    assert BLOCK_IO[APPEND][1] is DataKind.TEXT_LIST


# --------------------------------------------------------------------------- #
# Đọc bảng đích
def test_inspect_reads_columns_and_next_index(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["STT", "Tiêu đề", "Ngày"],
                   ["1", "Bài một", "2026-01-01"],
                   ["2", "Bài hai", "2026-01-02"]])

    info = A.inspect(target)

    assert info.columns == 3
    assert info.headers == ["STT", "Tiêu đề", "Ngày"]
    assert info.first_col_is_index is True
    assert info.next_index == 3
    assert info.data_rows == 2


def test_first_column_of_plain_text_is_not_mistaken_for_stt(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["Tiêu đề", "Mô tả"], ["Bài một", "x"], ["Bài hai", "y"]])

    info = A.inspect(target)

    assert info.first_col_is_index is False


def test_index_is_recognised_from_a_numbered_column_without_header(tmp_path):
    target = tmp_path / "bang.txt"
    target.write_text("1|Mot\n2|Hai\n3|Ba\n", encoding="utf-8")

    info = A.inspect(target, separator="|")

    assert info.first_col_is_index is True
    assert info.next_index == 4


# --------------------------------------------------------------------------- #
# Điền thêm
def test_appends_after_the_last_row_and_continues_the_numbering(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["STT", "Tiêu đề", "Ngày"], ["1", "Bài một", "2026-01-01"]])
    block = Block(type=APPEND, params={"path": str(target)})

    ports, executor = _run(
        block, ["Bài hai|2026-01-02\nBài ba|2026-01-03"], _cfg(tmp_path))

    assert _read(target)[1:] == [
        ["1", "Bài một", "2026-01-01"],
        ["2", "Bài hai", "2026-01-02"],
        ["3", "Bài ba", "2026-01-03"],
    ]
    assert [packet.value for packet in ports[0]] == [
        "2|Bài hai|2026-01-02", "3|Bài ba|2026-01-03"]
    assert all(packet.file == str(target) for packet in ports[0])
    assert executor.events[-1]["type"] == "stage_done"


def test_row_that_already_carries_its_own_number_is_renumbered(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["STT", "Tiêu đề"], ["7", "Bài bảy"]])
    block = Block(type=APPEND, params={"path": str(target)})

    _run(block, ["1|Bài mới", "2. Bài nữa"], _cfg(tmp_path))

    assert _read(target)[2:] == [["8", "Bài mới"], ["9", "Bài nữa"]]


def test_missing_cells_are_padded_and_extra_cells_are_cut(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["STT", "A", "B", "C"], ["1", "a", "b", "c"]])
    block = Block(type=APPEND, params={"path": str(target)})

    _run(block, ["chỉ một cột", "x|y|z|thừa|thừa nữa"], _cfg(tmp_path))

    rows = _read(target)
    assert rows[2] == ["2", "chỉ một cột"]          # ô trống cuối bị bỏ khi ghi
    assert rows[3] == ["3", "x", "y", "z"]


def test_never_mode_leaves_the_first_column_alone(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["STT", "Tiêu đề"], ["1", "Bài một"]])
    block = Block(type=APPEND, params={"path": str(target),
                                       "index_mode": "Không đánh số"})

    _run(block, ["A|Bài tay"], _cfg(tmp_path))

    assert _read(target)[2] == ["A", "Bài tay"]


def test_always_mode_numbers_a_table_that_has_no_stt_column(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["Tiêu đề", "Mô tả"], ["Bài một", "x"]])
    block = Block(type=APPEND, params={"path": str(target),
                                       "index_mode": "Luôn đánh số"})

    _run(block, ["Bài hai|y"], _cfg(tmp_path))

    assert _read(target)[2] == ["2", "Bài hai", "y"]


def test_appending_keeps_the_workbook_valid_and_other_sheets_untouched(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["STT", "Tiêu đề"], ["1", "Bài một"]])
    before = {name: zipfile.ZipFile(target).read(name)
              for name in zipfile.ZipFile(target).namelist()
              if not name.startswith("xl/worksheets/")}
    block = Block(type=APPEND, params={"path": str(target)})

    _run(block, ["Bài hai"], _cfg(tmp_path))

    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None
        ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        assert {name: archive.read(name) for name in archive.namelist()
                if not name.startswith("xl/worksheets/")} == before


def test_dimension_grows_with_the_new_last_row(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["STT", "Tiêu đề"], ["1", "Bài một"]])
    block = Block(type=APPEND, params={"path": str(target)})

    _run(block, ["Bài hai"], _cfg(tmp_path))

    xml = zipfile.ZipFile(target).read("xl/worksheets/sheet1.xml").decode()
    assert 'ref="A1:B3"' in xml


def test_trailing_blank_rows_do_not_leave_a_gap(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["STT", "Tiêu đề"], ["1", "Bài một"]])
    # Excel hay để lại vài dòng trống chỉ mang định dạng ở cuối bảng.
    xml = zipfile.ZipFile(target).read("xl/worksheets/sheet1.xml").decode()
    _rewrite_sheet(target, xml.replace(
        "</sheetData>", '<row r="3" s="1"/><row r="4" s="1"/></sheetData>'))
    block = Block(type=APPEND, params={"path": str(target)})

    _run(block, ["Bài hai"], _cfg(tmp_path))

    rows = _read(target)
    assert rows[-1] == ["2", "Bài hai"]
    assert len(rows) == 3


def _rewrite_sheet(path: pathlib.Path, xml: str) -> None:
    with zipfile.ZipFile(path) as archive:
        payload = {name: archive.read(name) for name in archive.namelist()}
    payload["xl/worksheets/sheet1.xml"] = xml.encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        for name, data in payload.items():
            out.writestr(name, data)


# --------------------------------------------------------------------------- #
# csv / txt
def test_csv_keeps_its_own_delimiter_and_quotes_cells(tmp_path):
    target = tmp_path / "bang.csv"
    target.write_text("STT;Tiêu đề;Ngày\n1;Bài một;2026-01-01\n",
                      encoding="utf-8-sig", newline="")
    block = Block(type=APPEND, params={"path": str(target)})

    _run(block, ["Bài; có chấm phẩy|2026-01-02"], _cfg(tmp_path))

    text = target.read_text(encoding="utf-8-sig")
    assert text.splitlines()[-1] == '2;"Bài; có chấm phẩy";2026-01-02'


def test_txt_uses_the_configured_separator(tmp_path):
    target = tmp_path / "bang.txt"
    target.write_text("1|Mot|x\n2|Hai|y\n", encoding="utf-8")
    block = Block(type=APPEND, params={"path": str(target)})

    _run(block, ["Ba|z"], _cfg(tmp_path))

    assert target.read_text(encoding="utf-8").splitlines()[-1] == "3|Ba|z"


def test_file_without_trailing_newline_still_gets_a_new_line(tmp_path):
    target = tmp_path / "bang.txt"
    target.write_text("1|Mot", encoding="utf-8")
    block = Block(type=APPEND, params={"path": str(target)})

    _run(block, ["Hai"], _cfg(tmp_path))

    assert target.read_text(encoding="utf-8").splitlines() == ["1|Mot", "2|Hai"]


# --------------------------------------------------------------------------- #
# Tạo mới / lỗi cấu hình
def test_creates_the_target_with_headers_when_it_is_missing(tmp_path):
    target = tmp_path / "moi.xlsx"
    block = Block(type=APPEND, params={
        "path": str(target), "new_headers": "STT|Tiêu đề|Ngày"})

    _run(block, ["Bài một|2026-01-01", "Bài hai|2026-01-02"], _cfg(tmp_path))

    assert _read(target) == [
        ["STT", "Tiêu đề", "Ngày"],
        ["1", "Bài một", "2026-01-01"],
        ["2", "Bài hai", "2026-01-02"],
    ]


def test_missing_target_is_an_error_when_creating_is_off(tmp_path):
    block = Block(type=APPEND, params={"path": str(tmp_path / "khong-co.xlsx"),
                                       "create_if_missing": False})

    with pytest.raises(RuntimeError, match="không tồn tại"):
        _run(block, ["Bài một"], _cfg(tmp_path))


def test_no_target_selected_is_an_error(tmp_path):
    with pytest.raises(RuntimeError, match="chưa chọn tệp đích"):
        _run(Block(type=APPEND), ["Bài một"], _cfg(tmp_path))


def test_no_content_is_an_error(tmp_path):
    target = tmp_path / "bang.txt"
    target.write_text("1|Mot\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="không có nội dung"):
        _run(Block(type=APPEND, params={"path": str(target)}), ["   "],
             _cfg(tmp_path))


def test_typed_content_is_used_when_no_port_is_connected(tmp_path):
    target = tmp_path / "bang.txt"
    target.write_text("1|Mot\n", encoding="utf-8")
    block = Block(type=APPEND, params={"path": str(target), "content": "Hai\nBa"})

    _run(block, [], _cfg(tmp_path))

    assert target.read_text(encoding="utf-8").splitlines() == ["1|Mot", "2|Hai", "3|Ba"]


def test_unknown_sheet_names_the_sheets_that_do_exist(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["STT", "Tiêu đề"], ["1", "Bài một"]], sheet="Data")
    block = Block(type=APPEND, params={"path": str(target), "sheet": "Khong co"})

    with pytest.raises(RuntimeError, match="'Data'"):
        _run(block, ["Bài hai"], _cfg(tmp_path))


# --------------------------------------------------------------------------- #
# Chạy lại không được điền trùng
def test_rerunning_the_same_item_does_not_append_twice(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["STT", "Tiêu đề"], ["1", "Bài một"]])
    cfg = _cfg(tmp_path)
    block = Block(type=APPEND, params={"path": str(target)})

    _run(block, ["Bài hai"], cfg)
    ports, executor = _run(block, ["Bài hai"], cfg)

    assert len(_read(target)) == 3
    assert [packet.value for packet in ports[0]] == ["2|Bài hai"]
    assert executor.events[-1]["skipped"] is True


def test_new_content_still_appends_after_a_resumed_run(tmp_path):
    target = tmp_path / "bang.xlsx"
    _xlsx(target, [["STT", "Tiêu đề"], ["1", "Bài một"]])
    cfg = _cfg(tmp_path)
    block = Block(type=APPEND, params={"path": str(target)})

    _run(block, ["Bài hai"], cfg)
    _run(block, ["Bài ba"], cfg)

    assert _read(target)[1:] == [["1", "Bài một"], ["2", "Bài hai"],
                                 ["3", "Bài ba"]]


def test_fresh_run_ignores_the_checkpoint(tmp_path):
    target = tmp_path / "bang.txt"
    target.write_text("1|Mot\n", encoding="utf-8")
    cfg = _cfg(tmp_path)
    block = Block(type=APPEND, params={"path": str(target)})

    _run(block, ["Hai"], cfg)
    _run(block, ["Hai"], cfg, resume=False)

    assert target.read_text(encoding="utf-8").splitlines() == ["1|Mot", "2|Hai",
                                                               "3|Hai"]
