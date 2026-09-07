"""Phần ĐỌC gói .xlsx dùng chung — không kéo thêm thư viện nào.

Dự án cố ý không cài openpyxl/pandas (xem ``requirements.txt``): .xlsx chỉ là
một file zip chứa XML, và cả hai chỗ cần đọc nó — :mod:`app.core.template_excel`
(bảng nhập hàng loạt) và :mod:`app.nodes._appender` (node Ghi thêm vào file) —
chỉ cần đúng bốn phép: đổi ``B7`` thành số cột, đọc bảng chuỗi chung, dò xem
mỗi sheet nằm ở file XML nào, và đổi số cột thành chữ cái.

Vì sao gom về một chỗ: trước đây mỗi module giữ một bản chép tay của cả bốn
phép, và hai bản ĐÃ lệch — bản của ``template_excel`` không bắt
``ET.ParseError``, nên một file có ``sharedStrings.xml`` hỏng làm sập cả lượt
nhập Excel, trong khi bản của ``_appender`` chỉ coi như không có chuỗi chung
nào. Một luật đọc file thì chỉ nên có một bản.

Phần GHI thì không nằm ở đây: hai module ghi ra hai thứ khác hẳn nhau —
``template_excel`` dựng workbook mới có định dạng riêng, ``_appender`` chèn dòng
vào file người dùng đang có mà không được đụng tới định dạng của họ.
"""
from __future__ import annotations

import zipfile
from xml.etree import ElementTree as ET

XLSX_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def col_index(cell_ref: str) -> int:
    """``A1`` -> 0, ``B7`` -> 1, ``AA1`` -> 26."""
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def column_letter(index_zero_based: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    n = max(int(index_zero_based), 0) + 1
    out = ""
    while n:
        n, rest = divmod(n - 1, 26)
        out = chr(65 + rest) + out
    return out


def shared_strings(z: zipfile.ZipFile) -> list[str]:
    """Bảng chuỗi chung của workbook.

    File không có bảng này (hoặc bảng hỏng) thì trả [] chứ không ném lỗi: ô nào
    thật sự tham chiếu tới nó sẽ tự rơi về giá trị thô, còn hơn là hỏng cả lượt
    đọc vì một phần phụ.
    """
    try:
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
    except (KeyError, ET.ParseError):
        return []
    return ["".join(t.text or "" for t in si.findall(f".//{{{XLSX_NS}}}t"))
            for si in root.findall(f"{{{XLSX_NS}}}si")]


def sheet_paths(z: zipfile.ZipFile) -> dict[str, str]:
    """Tên sheet -> đường dẫn XML trong gói, theo đúng thứ tự của workbook.

    Quan hệ trong ``workbook.xml.rels`` thường tương đối với ``xl/``, nhưng Excel
    và vài trình soạn khác có quyền ghi thành đường dẫn tuyệt đối trong gói
    (``/xl/…``) — nên phải chuẩn hoá cả hai dạng rồi mới rút gọn ``..``.
    """
    workbook = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    rel_map = {rel.attrib.get("Id"): rel.attrib.get("Target", "")
               for rel in rels.findall(f"{{{PKG_REL_NS}}}Relationship")}
    out: dict[str, str] = {}
    for sheet in workbook.findall(f".//{{{XLSX_NS}}}sheet"):
        target = rel_map.get(sheet.attrib.get(f"{{{REL_NS}}}id"), "")
        if not target:
            continue
        normalized = target[1:] if target.startswith("/") else (
            target if target.startswith("xl/") else f"xl/{target}")
        parts: list[str] = []
        for part in normalized.split("/"):
            if part == "..":
                if parts:
                    parts.pop()
            elif part not in ("", "."):
                parts.append(part)
        out[sheet.attrib.get("name", "")] = "/".join(parts)
    return out
