"""Một luật đọc .xlsx, một bản — và bản đó không sập vì phần phụ hỏng.

Trước đây ``app/core/template_excel.py`` (bảng nhập hàng loạt) và
``app/nodes/_appender.py`` (node Ghi thêm vào file) mỗi bên giữ một bản chép tay
của cùng bốn phép đọc gói .xlsx. Hai bản ĐÃ lệch nhau: bản của
``template_excel`` không bắt ``ET.ParseError``, nên một file có
``sharedStrings.xml`` hỏng làm sập cả lượt nhập Excel, trong khi bản của
``_appender`` chỉ coi như không có chuỗi chung nào rồi đọc tiếp.

Nhóm test này khoá hai điều:

* hai module dùng CHUNG một hàm, không phải hai bản giống nhau (giống nhau hôm
  nay không ngăn được ai sửa một bên vào ngày mai),
* ``sharedStrings.xml`` hỏng thì trả bảng rỗng chứ không ném lỗi — ô nào thật sự
  trỏ vào bảng chuỗi sẽ tự rơi về giá trị thô, còn hơn hỏng cả lượt đọc.
"""
from __future__ import annotations

import io
import zipfile

import pytest

from app.core import template_excel as tx, xlsx_read
from app.nodes import _appender


def _zip(files: dict[str, str]) -> zipfile.ZipFile:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return zipfile.ZipFile(buffer)


def test_both_readers_are_the_same_object_not_two_copies():
    assert tx._shared_strings is xlsx_read.shared_strings
    assert _appender._shared_strings is xlsx_read.shared_strings
    assert tx._cell_col_index is xlsx_read.col_index
    assert _appender._cell_col_index is xlsx_read.col_index
    assert tx._workbook_sheet_paths is xlsx_read.sheet_paths
    assert _appender._sheet_paths is xlsx_read.sheet_paths


@pytest.mark.parametrize("content", [
    "<xong>chưa đóng thẻ",                     # XML vỡ giữa chừng
    "",                                        # file rỗng
    "không phải XML gì cả",
])
def test_a_broken_shared_string_table_reads_as_empty_not_as_a_crash(content):
    assert xlsx_read.shared_strings(_zip({"xl/sharedStrings.xml": content})) == []


def test_a_workbook_with_no_shared_string_table_at_all_is_fine():
    assert xlsx_read.shared_strings(_zip({"xl/workbook.xml": "<workbook/>"})) == []


def test_column_letters_and_indexes_are_inverses():
    for index in (0, 1, 25, 26, 27, 51, 52, 701, 702):
        assert xlsx_read.col_index(f"{xlsx_read.column_letter(index)}1") == index


def test_sheet_paths_accept_both_relative_and_package_absolute_targets():
    """Excel ghi ``worksheets/sheet1.xml``; vài trình soạn khác ghi ``/xl/…``."""
    workbook = (
        f'<workbook xmlns="{xlsx_read.XLSX_NS}" '
        f'xmlns:r="{xlsx_read.REL_NS}"><sheets>'
        '<sheet name="Tương đối" r:id="r1"/>'
        '<sheet name="Tuyệt đối" r:id="r2"/>'
        '<sheet name="Có chấm chấm" r:id="r3"/>'
        "</sheets></workbook>")
    rels = (
        f'<Relationships xmlns="{xlsx_read.PKG_REL_NS}">'
        '<Relationship Id="r1" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="r2" Target="/xl/worksheets/sheet2.xml"/>'
        '<Relationship Id="r3" Target="../xl/worksheets/sheet3.xml"/>'
        "</Relationships>")
    paths = xlsx_read.sheet_paths(
        _zip({"xl/workbook.xml": workbook, "xl/_rels/workbook.xml.rels": rels}))
    assert paths == {
        "Tương đối": "xl/worksheets/sheet1.xml",
        "Tuyệt đối": "xl/worksheets/sheet2.xml",
        "Có chấm chấm": "xl/worksheets/sheet3.xml",
    }
