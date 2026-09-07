"""Excel bulk input for reusable workflow templates.

The workbook is template-specific: one data row creates one fresh workflow item.
Blank optional cells keep the value/default stored by the workflow template.
Only the Python standard library is used so the desktop app does not gain a
heavy spreadsheet dependency.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import zipfile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from app import nodes
from app.core.block_schema import BLOCK_LABELS, SCHEMAS
from app.core.xlsx_read import (
    REL_NS as _REL_NS, XLSX_NS as _XLSX_NS, col_index as _cell_col_index,
    shared_strings as _shared_strings, sheet_paths as _workbook_sheet_paths,
)
from app.core.models import BlockType, Item, WorkflowTemplate
from app.core.templates import item_from_template



class TemplateExcelError(ValueError):
    """Raised when the workbook cannot safely be applied to a template."""


@dataclass(frozen=True)
class ExcelColumn:
    key: str
    header: str
    kind: str
    required: bool = False
    default: object = ""
    options: tuple[str, ...] = ()
    note: str = ""
    block_index: int | None = None
    param_key: str | None = None


def _alpha(n: int) -> str:
    """1 -> A, 26 -> Z, 27 -> AA."""
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def _column_ref(index_zero_based: int) -> str:
    return _alpha(index_zero_based + 1)


def _required_for(block_type: BlockType, key: str, stored: object = "") -> bool:
    """Ô Excel này có bắt buộc phải điền không.

    Khoá nào là nội dung không thể để trống do chính file node khai
    (``required_content_keys``). Node đã được giữ nguyên dữ liệu lúc lưu mẫu thì
    đã có sẵn giá trị, nên ô Excel thành tuỳ chọn: để trống là dùng lại giá trị
    của mẫu.
    """
    is_content = key in (nodes.attr(block_type, "required_content_keys", ()) or ())
    return is_content and not str(stored or "").strip()


def excel_param_keys(block_type: BlockType) -> tuple[str, ...]:
    """Tham số nào của node này xứng đáng có một CỘT trong Excel.

    Luật mặc định là TỐI GIẢN: chỉ khoá nội dung bắt buộc
    (``required_content_keys``) — Prompt thì nhập prompt, Truyền tệp thì nhập
    đường dẫn tệp. Mọi thứ khác là cài đặt tái dùng của mẫu, mở sẵn trên sơ đồ
    rồi lưu lại là xong; nhét vào bảng nhập thì một mẫu hai tám node đã năm
    chục cột, không ai dò nổi cột nào là cột nào.

    Node nào cần thêm đúng một hai ô thì TỰ KHAI ``excel_keys`` trong file node
    của nó (GPT khai ``output_kind`` để chọn ảnh hay .txt, Đăng YouTube khai
    profile/giờ đăng/nhãn AI). Đó là chỗ duy nhất quyết định bảng nhập rộng
    bao nhiêu — lõi này không đoán thêm gì nữa.
    """
    declared = nodes.attr(block_type, "excel_keys", None)
    if declared is None:
        declared = nodes.attr(block_type, "required_content_keys", ()) or ()
    keys = list(dict.fromkeys(declared))
    # Node kho (nhạc nền / SFX) lấy đường dẫn từ Cài đặt → Edit, tức là một cài
    # đặt chung của cả app. Nó bắt buộc phải có giá trị, nhưng giá trị đó không
    # đổi theo từng mục nên không đáng một cột.
    if nodes.attr(block_type, "config_default_attr", ""):
        keys = [key for key in keys if key != "path"]
    return tuple(keys)


def _column_note(kind: str, options: tuple[str, ...], required: bool) -> str:
    if required:
        return "BẮT BUỘC: mỗi dòng tạo mục phải có giá trị ở cột này."
    note = "Để trống = dùng giá trị mặc định của mẫu."
    if kind == "bool":
        note += " Nhập TRUE/FALSE, 1/0 hoặc Có/Không."
    elif kind == "files":
        note += " Nhiều tệp: ngăn cách bằng dấu ; hoặc xuống dòng."
    elif kind == "branches":
        note += (" Nhập SỐ nhánh (vd 3), hoặc gõ thẳng tên từng nhánh"
                 " ngăn bằng dấu ; (vd: Kịch bản; Mô tả ảnh).")
    elif kind == "choice" and options:
        note += " Chọn đúng một giá trị trong cột Giá trị hợp lệ."
    elif kind == "profile":
        note += (" Gõ TÊN profile GPM đúng như trong Quản lý Profile (dán id"
                 " cũng được). Mỗi mục đăng một kênh khác thì điền khác nhau.")
    return note


def columns_for_template(template: WorkflowTemplate) -> list[ExcelColumn]:
    cols = [
        ExcelColumn(
            key="item.name", header="Tên mục", kind="text", required=False,
            default="Tự đặt: <tên mẫu> 1, 2, 3...",
            note="Mỗi dòng dữ liệu sẽ sinh đúng 1 mục. Để trống tên thì ứng dụng tự đánh số."),
        ExcelColumn(
            key="item.output_dir", header="Thư mục lưu riêng", kind="folder", required=False,
            default="Theo cài đặt chung",
            note="Chỉ dùng khi muốn mục này lưu vào thư mục riêng; để trống dùng cài đặt chung."),
    ]

    counters: dict[BlockType, int] = {}
    for idx, block in enumerate(template.blocks):
        counters[block.type] = counters.get(block.type, 0) + 1
        suffix = _alpha(counters[block.type])
        block_name = f"{BLOCK_LABELS.get(block.type, block.type.value)} {suffix}"
        wanted = excel_param_keys(block.type)
        for key, label, kind, schema_default, options in SCHEMAS.get(block.type, []):
            if key not in wanted:
                continue
            default = block.params.get(key, schema_default)
            required = _required_for(block.type, key, block.params.get(key, ""))
            if key and key == nodes.attr(block.type, "excel_short_header", ""):
                header = f"{BLOCK_LABELS.get(block.type, block.type.value)} {suffix}"
            else:
                header = f"{block_name} | {label}"
            if required:
                header += " [BẮT BUỘC]"
            cols.append(ExcelColumn(
                key=f"block.{idx}.{key}",
                header=header,
                kind=kind,
                required=required,
                default=default,
                options=tuple(str(x) for x in (options or [])),
                note=_column_note(kind, tuple(str(x) for x in (options or [])), required),
                block_index=idx,
                param_key=key,
            ))
        # Số nhánh không nằm trong bảng tham số của node (sơ đồ sửa nó bằng
        # danh sách tên nhánh). Nó là CẤU TRÚC của mẫu — sửa trên sơ đồ rồi lưu
        # mẫu là xong — nên mặc định không chiếm cột; node nào muốn đổi số nhánh
        # theo từng mục thì khai "outputs" trong ``excel_keys`` của file node.
        if "outputs" in wanted and nodes.attr(block.type, "branchable", False):
            cols.append(ExcelColumn(
                key=f"block.{idx}.outputs",
                header=f"{block_name} | Số nhánh ra",
                kind="branches",
                default=list(block.params.get("outputs") or []),
                note=_column_note("branches", (), False),
                block_index=idx,
                param_key="outputs",
            ))
    return cols


def schema_signature(template: WorkflowTemplate) -> str:
    cols = columns_for_template(template)
    payload = [{
        "key": c.key, "header": c.header, "kind": c.kind,
        "required": c.required, "options": list(c.options),
    } for c in cols]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def safe_excel_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" ._")
    return (name or "mau_so_do")[:90] + "_NHAP.xlsx"


def _display_default(value: object) -> str:
    if value is None or value == "":
        return "(trống)"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (list, tuple)):
        return "; ".join(str(x) for x in value) if value else "(trống)"
    return str(value)


def _xml_text(value: object) -> str:
    return escape(str(value), {'"': '&quot;'})


def _cell(ref: str, value: object, style: int = 0) -> str:
    text = "" if value is None else str(value)
    # inline strings survive Excel/LibreOffice edits and avoid a shared-string table.
    preserve = ' xml:space="preserve"' if (text.startswith(" ") or text.endswith(" ") or "\n" in text) else ""
    return f'<c r="{ref}" t="inlineStr" s="{style}"><is><t{preserve}>{_xml_text(text)}</t></is></c>'


# Dòng 1 tên cột, dòng 2 là thông số mẫu đang cài, dữ liệu thật từ dòng 3.
# Thông số nằm NGAY TRÊN bảng nhập chứ không ở sheet khác: nhìn một chỗ là biết
# ô để trống sẽ chạy bằng giá trị nào.
FIRST_DATA_ROW = 3
SETTINGS_ROW_LABEL = ("▼ THÔNG SỐ MẪU ĐANG CÀI — dòng này chỉ để XEM, không tạo "
                      "mục. Gõ dữ liệu từ dòng 3.")


def _settings_cell(col: ExcelColumn, profile_names: Mapping[str, str] | None = None) -> str:
    """Giá trị mẫu đang cài cho một cột, hiện ở dòng 2 của bảng nhập."""
    if col.key == "item.name":
        return SETTINGS_ROW_LABEL
    if col.kind == "profile" and profile_names:
        # Mẫu lưu id GPM; một dãy uuid trên dòng tham chiếu thì không ai biết
        # đó là kênh nào, nên đổi sang tên profile để đối chiếu được.
        name = profile_names.get(str(col.default or "").strip())
        if name:
            return name
    return _display_default(col.default)


def _sheet_xml_data(columns: list[ExcelColumn],
                    profile_names: Mapping[str, str] | None = None) -> str:
    header_cells = []
    settings_cells = []
    for i, col in enumerate(columns):
        style = 2 if col.required else 1
        header_cells.append(_cell(f"{_column_ref(i)}1", col.header, style))
        settings_cells.append(
            _cell(f"{_column_ref(i)}2", _settings_cell(col, profile_names), 7))
    widths = []
    for i, col in enumerate(columns, 1):
        if i == 1:
            width = 24
        elif col.kind in ("multiline", "file", "files", "folder", "text", "voice"):
            width = 34
        else:
            width = 23
        widths.append(f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>')
    validations: list[str] = []
    for i, col in enumerate(columns):
        choices: tuple[str, ...] = ()
        if col.kind == "choice" and col.options:
            choices = col.options
        elif col.kind == "bool":
            choices = ("TRUE", "FALSE")
        if not choices:
            continue
        csv = ",".join(x.replace('"', '""') for x in choices)
        # Excel inline list validation is limited to 255 chars. Longer lists are
        # still documented on HUONG_DAN and validated by the importer.
        if len(csv) > 250:
            continue
        colref = _column_ref(i)
        validations.append(
            f'<dataValidation type="list" allowBlank="1" showErrorMessage="1" '
            f'errorStyle="stop" sqref="{colref}{FIRST_DATA_ROW}:{colref}1048576">'
            f'<formula1>&quot;{_xml_text(csv)}&quot;</formula1></dataValidation>')
    dv_xml = (f'<dataValidations count="{len(validations)}">' + ''.join(validations) +
              '</dataValidations>') if validations else ""
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="{_XLSX_NS}" xmlns:r="{_REL_NS}">
  <sheetViews><sheetView workbookViewId="0"><pane ySplit="2" topLeftCell="A3" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>
  <sheetFormatPr defaultRowHeight="18"/>
  <cols>{''.join(widths)}</cols>
  <sheetData>
    <row r="1" ht="32" customHeight="1">{''.join(header_cells)}</row>
    <row r="2" ht="30" customHeight="1">{''.join(settings_cells)}</row>
  </sheetData>
  {dv_xml}
  <pageMargins left="0.3" right="0.3" top="0.5" bottom="0.5" header="0.2" footer="0.2"/>
</worksheet>'''


def _sheet_xml_guide(template: WorkflowTemplate, columns: list[ExcelColumn]) -> str:
    rows: list[str] = []
    title = f"MẪU EXCEL — {template.name}"
    rows.append(f'<row r="1" ht="30" customHeight="1">{_cell("A1", title, 3)}</row>')
    info = (
        "Cách dùng: sang sheet NHAP_DU_LIEU, DÒNG 2 ghi sẵn thông số mẫu đang cài "
        "(chỉ để xem), gõ dữ liệu từ DÒNG 3, mỗi dòng = 1 mục mới. "
        "Ô để trống sẽ giữ đúng thông số của mẫu. Các cột màu cam có [BẮT BUỘC] phải nhập. "
        "Bảng nhập chỉ giữ vài ô đổi theo từng mục; bảng bên dưới liệt kê ĐẦY ĐỦ mọi "
        "tham số của mọi node trong mẫu."
    )
    rows.append(f'<row r="2" ht="42" customHeight="1">{_cell("A2", info, 5)}</row>')
    headers = ["Cột", "Bắt buộc", "Kiểu", "Mẫu đang cài", "Giá trị hợp lệ", "Ghi chú"]
    rows.append('<row r="4" ht="26" customHeight="1">' + ''.join(
        _cell(f"{_column_ref(i)}4", h, 4) for i, h in enumerate(headers)) + '</row>')
    r = 5
    for col in columns:
        vals = [
            col.header,
            "CÓ" if col.required else "Không",
            col.kind,
            _display_default(col.default),
            " | ".join(col.options),
            col.note,
        ]
        rows.append(f'<row r="{r}" ht="34" customHeight="1">' + ''.join(
            _cell(f"{_column_ref(i)}{r}", v, 6 if col.required else 0)
            for i, v in enumerate(vals)) + '</row>')
        r += 1

    # Bảng thứ hai: TOÀN BỘ thông số đang cài, đủ mọi node — kể cả node không có
    # cột nào ở bảng nhập (Voice, Ghép video, Đổi tên…). Trước đây nó nằm ở một
    # sheet riêng; gom về đây để cả file chỉ còn hai sheet phải nhìn.
    r += 2
    settings_title_row = r
    rows.append(f'<row r="{r}" ht="30" customHeight="1">'
                f'{_cell(f"A{r}", "THÔNG SỐ ĐANG CÀI CỦA MẪU — ĐẦY ĐỦ MỌI NODE", 3)}</row>')
    r += 1
    note_row = r
    rows.append(f'<row r="{r}" ht="42" customHeight="1">{_cell(f"A{r}", "Bảng để XEM, sửa ở đây không có tác dụng. Muốn đổi thì mở mẫu trên sơ đồ rồi lưu lại mẫu. Dòng nào cột cuối ghi Có thì có cột tương ứng ở sheet NHAP_DU_LIEU để đổi riêng cho từng mục.", 5)}</row>')
    r += 2
    settings_headers = ["Node", "Tham số", "Giá trị đang cài", "Nhập riêng từng mục được?"]
    rows.append(f'<row r="{r}" ht="26" customHeight="1">' + ''.join(
        _cell(f"{_column_ref(i)}{r}", h, 4)
        for i, h in enumerate(settings_headers)) + '</row>')
    r += 1
    for values in template_settings_rows(template):
        rows.append(f'<row r="{r}" ht="22" customHeight="1">' + ''.join(
            _cell(f"{_column_ref(i)}{r}", v, 0) for i, v in enumerate(values)) + '</row>')
        r += 1
    merges = (f'<mergeCell ref="A1:F1"/><mergeCell ref="A2:F2"/>'
              f'<mergeCell ref="A{settings_title_row}:F{settings_title_row}"/>'
              f'<mergeCell ref="A{note_row}:F{note_row}"/>')
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="{_XLSX_NS}" xmlns:r="{_REL_NS}">
  <sheetViews><sheetView workbookViewId="0"><pane ySplit="4" topLeftCell="A5" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>
  <sheetFormatPr defaultRowHeight="18"/>
  <cols>
    <col min="1" max="1" width="48" customWidth="1"/><col min="2" max="2" width="12" customWidth="1"/>
    <col min="3" max="3" width="14" customWidth="1"/><col min="4" max="4" width="28" customWidth="1"/>
    <col min="5" max="5" width="44" customWidth="1"/><col min="6" max="6" width="62" customWidth="1"/>
  </cols>
  <sheetData>{''.join(rows)}</sheetData>
  <mergeCells count="4">{merges}</mergeCells>
  <pageMargins left="0.3" right="0.3" top="0.5" bottom="0.5" header="0.2" footer="0.2"/>
</worksheet>'''


def template_settings_rows(template: WorkflowTemplate) -> list[tuple[str, str, str, str]]:
    """Toàn bộ thông số ĐANG CÀI của mẫu: (node, tham số, giá trị, nhập được?).

    Bảng nhập chỉ giữ những cột đổi theo từng mục, nên phần còn lại phải xem
    được ở đâu đó — nếu không thì tải mẫu về là mất dấu mẫu đang để model nào,
    giọng nào, encoder nào.
    """
    rows: list[tuple[str, str, str, str]] = []
    counters: dict[BlockType, int] = {}
    for block in template.blocks:
        counters[block.type] = counters.get(block.type, 0) + 1
        name = (f"{BLOCK_LABELS.get(block.type, block.type.value)} "
                f"{_alpha(counters[block.type])}")
        wanted = excel_param_keys(block.type)
        branchable = nodes.attr(block.type, "branchable", False)
        if branchable:
            branches = [str(x) for x in (block.params.get("outputs") or [])]
            rows.append((name, "Số nhánh ra",
                         f"{len(branches)} nhánh: {'; '.join(branches)}" if branches
                         else "1 nhánh mặc định", "Có"))
        for key, label, _kind, schema_default, _options in SCHEMAS.get(block.type, []):
            value = block.params.get(key, schema_default)
            rows.append((name, label, _display_default(value),
                         "Có" if key in wanted else "Không"))
        if not SCHEMAS.get(block.type) and not branchable:
            rows.append((name, "(node này không có tham số)", "—", "Không"))
    return rows


def _sheet_xml_meta(template: WorkflowTemplate) -> str:
    pairs = [
        # v2: bảng nhập gọn lại, thông số mẫu nằm ngay dòng 2 của NHAP_DU_LIEU
        # và dữ liệu bắt đầu từ dòng 3. File v1 cũ phải bị chặn chứ không được
        # nhập nhầm (dòng 2 của file cũ là dữ liệu thật).
        ("format_version", "2"),
        ("template_id", template.id),
        ("template_name", template.name),
        ("schema_signature", schema_signature(template)),
    ]
    rows = []
    for r, (k, v) in enumerate(pairs, 1):
        rows.append(f'<row r="{r}">{_cell(f"A{r}", k)}{_cell(f"B{r}", v)}</row>')
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="{_XLSX_NS}" xmlns:r="{_REL_NS}"><sheetData>{''.join(rows)}</sheetData></worksheet>'''


def _styles_xml() -> str:
    # xfs: 0 default; 1 normal header; 2 required header; 3 title;
    # 4 guide header; 5 guide info; 6 required guide row;
    # 7 dòng "thông số mẫu đang cài" (xám, nghiêng — nhìn là biết không phải dữ liệu).
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="{_XLSX_NS}">
  <fonts count="4">
    <font><sz val="11"/><name val="Calibri"/><family val="2"/></font>
    <font><b/><color rgb="FFFFFFFF"/><sz val="11"/><name val="Calibri"/><family val="2"/></font>
    <font><b/><color rgb="FF1F2937"/><sz val="11"/><name val="Calibri"/><family val="2"/></font>
    <font><i/><color rgb="FF6B7280"/><sz val="10"/><name val="Calibri"/><family val="2"/></font>
  </fonts>
  <fills count="7">
    <fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF1F4E78"/><bgColor indexed="64"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFC65911"/><bgColor indexed="64"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFD9EAF7"/><bgColor indexed="64"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFFFF2CC"/><bgColor indexed="64"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFF3F4F6"/><bgColor indexed="64"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border><left style="thin"><color rgb="FFD1D5DB"/></left><right style="thin"><color rgb="FFD1D5DB"/></right><top style="thin"><color rgb="FFD1D5DB"/></top><bottom style="thin"><color rgb="FFD1D5DB"/></bottom><diagonal/></border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="8">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="0" fontId="1" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="0" fontId="2" fillId="4" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="0" fontId="0" fillId="5" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="0" fontId="0" fillId="5" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
    <xf numFmtId="0" fontId="3" fillId="6" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
  </cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>'''


def export_template_excel(template: WorkflowTemplate, path: str | os.PathLike[str],
                          profile_names: Mapping[str, str] | None = None) -> None:
    """Write the template-specific blank bulk-input workbook.

    ``profile_names`` ánh xạ id GPM -> tên profile, chỉ dùng để dòng thông số
    mẫu hiện tên kênh thay vì một dãy uuid. Không có cũng xuất được file.
    """
    path = str(path)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    cols = columns_for_template(template)
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    content_types = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/worksheets/sheet3.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
  <Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
  <Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>
</Types>'''
    root_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>
</Relationships>'''
    workbook = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="{_XLSX_NS}" xmlns:r="{_REL_NS}">
  <bookViews><workbookView xWindow="0" yWindow="0" windowWidth="24000" windowHeight="14000"/></bookViews>
  <sheets>
    <sheet name="NHAP_DU_LIEU" sheetId="1" r:id="rId1"/>
    <sheet name="HUONG_DAN" sheetId="2" r:id="rId2"/>
    <sheet name="_META" sheetId="3" state="hidden" r:id="rId3"/>
  </sheets>
</workbook>'''
    workbook_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet3.xml"/>
  <Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>'''
    core = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <dc:creator>PHUT CHOT</dc:creator><cp:lastModifiedBy>PHUT CHOT</cp:lastModifiedBy>
  <dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created><dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified>
</cp:coreProperties>'''
    app = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"><Application>PHUT CHOT</Application></Properties>'''

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("docProps/core.xml", core)
        z.writestr("docProps/app.xml", app)
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        z.writestr("xl/styles.xml", _styles_xml())
        z.writestr("xl/worksheets/sheet1.xml", _sheet_xml_data(cols, profile_names))
        z.writestr("xl/worksheets/sheet2.xml", _sheet_xml_guide(template, cols))
        z.writestr("xl/worksheets/sheet3.xml", _sheet_xml_meta(template))


def _read_sheet_rows(z: zipfile.ZipFile, path: str, shared: list[str]) -> dict[int, dict[int, object]]:
    root = ET.fromstring(z.read(path))
    rows: dict[int, dict[int, object]] = {}
    for row in root.findall(f".//{{{_XLSX_NS}}}row"):
        r = int(row.attrib.get("r", "0") or 0)
        vals: dict[int, object] = {}
        for c in row.findall(f"{{{_XLSX_NS}}}c"):
            ref = c.attrib.get("r", "A1")
            col = _cell_col_index(ref)
            typ = c.attrib.get("t", "")
            if typ == "inlineStr":
                value: object = "".join(
                    t.text or "" for t in c.findall(f".//{{{_XLSX_NS}}}t"))
            else:
                v = c.find(f"{{{_XLSX_NS}}}v")
                raw = "" if v is None or v.text is None else v.text
                if typ == "s":
                    try:
                        value = shared[int(raw)]
                    except (ValueError, IndexError):
                        value = raw
                elif typ == "b":
                    value = raw == "1"
                elif typ in ("str", "e"):
                    value = raw
                else:
                    if raw == "":
                        value = ""
                    else:
                        try:
                            num = float(raw)
                            value = int(num) if num.is_integer() else num
                        except ValueError:
                            value = raw
            vals[col] = value
        if r:
            rows[r] = vals
    return rows


def _read_workbook(path: str | os.PathLike[str]) -> tuple[dict[int, dict[int, object]], dict[str, str]]:
    try:
        with zipfile.ZipFile(path, "r") as z:
            shared = _shared_strings(z)
            sheets = _workbook_sheet_paths(z)
            if "NHAP_DU_LIEU" not in sheets or "_META" not in sheets:
                raise TemplateExcelError(
                    "File không đúng định dạng Excel mẫu của PHÚT CHÓT (thiếu sheet NHAP_DU_LIEU/_META).")
            data_rows = _read_sheet_rows(z, sheets["NHAP_DU_LIEU"], shared)
            meta_rows = _read_sheet_rows(z, sheets["_META"], shared)
    except zipfile.BadZipFile as exc:
        raise TemplateExcelError("File .xlsx bị hỏng hoặc không phải Excel hợp lệ.") from exc
    except KeyError as exc:
        raise TemplateExcelError("File .xlsx thiếu thành phần bắt buộc.") from exc

    meta: dict[str, str] = {}
    for vals in meta_rows.values():
        key = str(vals.get(0, "")).strip()
        if key:
            meta[key] = str(vals.get(1, "")).strip()
    return data_rows, meta


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _parse_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value in (0, 1):
            return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on", "có", "co", "bật", "bat"}:
        return True
    if text in {"0", "false", "no", "n", "off", "không", "khong", "tắt", "tat"}:
        return False
    raise ValueError("phải là TRUE/FALSE, 1/0 hoặc Có/Không")


# Trần số nhánh: đủ rộng cho mọi sơ đồ thật, mà gõ nhầm "1000" thì báo lỗi
# ngay thay vì dựng ra một node nghìn cổng.
MAX_BRANCHES = 50


def _parse_branches(value: object) -> list[str]:
    """Cột "Số nhánh ra" nhận một CON SỐ, hoặc tên từng nhánh ngăn bằng dấu ;.

    Gõ số là cách nhanh nhất khi chỉ cần "cho tôi 3 nhánh"; gõ tên khi muốn
    nhánh có nghĩa (Kịch bản; Mô tả ảnh) — tên đó thành tên file kết quả.
    """
    if isinstance(value, (list, tuple)):
        names = [str(x).strip() for x in value if str(x).strip()]
    else:
        text = str(value).strip()
        try:
            count = int(float(text.replace(",", ".")))
        except (TypeError, ValueError):
            names = [x.strip() for x in re.split(r"[;\n\r]+", text) if x.strip()]
        else:
            if count < 1 or count > MAX_BRANCHES:
                raise ValueError(f"số nhánh phải từ 1 đến {MAX_BRANCHES}")
            # Một nhánh = mặc định của node, không cần đặt tên riêng.
            names = [] if count == 1 else [f"Nhánh {i}" for i in range(1, count + 1)]
    if len(names) > MAX_BRANCHES:
        raise ValueError(f"tối đa {MAX_BRANCHES} nhánh")
    if len(names) != len(set(names)):
        raise ValueError("tên nhánh bị trùng; mỗi nhánh phải một tên khác nhau")
    return names


def _known_profile(value: str, profile_names: Mapping[str, str]) -> bool:
    """Ô profile khớp một id hoặc một TÊN kênh có thật.

    Đúng luật mà hàng đợi YouTube dùng lúc chạy (``_pick_profile``): id trước,
    rồi tới tên, không phân biệt hoa thường.
    """
    target = value.strip().lower()
    if not target:
        return True
    if any(str(pid).lower() == target for pid in profile_names):
        return True
    return any((name or "").strip().lower() == target
               for name in profile_names.values())


def _parse_value(col: ExcelColumn, value: object) -> object:
    kind = col.kind
    if kind == "bool":
        return _parse_bool(value)
    if kind == "int":
        if isinstance(value, bool):
            raise ValueError("phải là số nguyên")
        try:
            f = float(str(value).strip().replace(",", "."))
            if not f.is_integer():
                raise ValueError
            return int(f)
        except (TypeError, ValueError) as exc:
            raise ValueError("phải là số nguyên") from exc
    if kind == "float":
        try:
            return float(str(value).strip().replace(",", "."))
        except (TypeError, ValueError) as exc:
            raise ValueError("phải là số") from exc
    if kind == "files":
        if isinstance(value, (list, tuple)):
            return [str(x).strip() for x in value if str(x).strip()]
        return [x.strip() for x in re.split(r"[;\n\r]+", str(value)) if x.strip()]
    if kind == "branches":
        return _parse_branches(value)
    text = str(value)
    if kind == "choice" and col.options:
        wanted = text.strip().casefold()
        for option in col.options:
            if option.casefold() == wanted:
                return option
        raise ValueError("không hợp lệ; chọn một trong: " + ", ".join(col.options))
    return text.strip() if kind not in ("multiline",) else text


def items_from_template_excel(template: WorkflowTemplate, path: str | os.PathLike[str],
                              profile_names: Mapping[str, str] | None = None) -> list[Item]:
    """Validate a workbook then build all items atomically in memory.

    No database changes happen here. The caller should persist returned items only
    after this function succeeds, so one bad row never creates a half-import.

    ``profile_names`` (id GPM -> tên) có thì tên kênh gõ sai bị chặn NGAY LÚC
    NHẬP. Không có nó thì nhập vẫn chạy, nhưng gõ nhầm tên kênh phải tới lượt
    đăng mới lộ ra — lúc đó cả lô đã nằm trong hàng đợi.
    """
    rows, meta = _read_workbook(path)
    if meta.get("format_version") != "2":
        raise TemplateExcelError(
            "Phiên bản Excel mẫu không được hỗ trợ (file tải trước lần cập nhật "
            "bảng nhập). Hãy tải lại Excel mẫu mới rồi chép dữ liệu sang.")
    if meta.get("template_id") != template.id:
        got = meta.get("template_name") or "mẫu khác"
        raise TemplateExcelError(
            f"Excel này thuộc '{got}', không phải mẫu '{template.name}'. Hãy dùng đúng Excel của mẫu này.")
    expected_sig = schema_signature(template)
    if meta.get("schema_signature") != expected_sig:
        raise TemplateExcelError(
            "Cấu trúc mẫu đã thay đổi sau khi Excel được tải xuống. Hãy tải lại Excel mẫu mới rồi nhập lại.")

    columns = columns_for_template(template)
    header_row = rows.get(1, {})
    header_to_index = {str(v).strip(): i for i, v in header_row.items() if str(v).strip()}
    missing_headers = [c.header for c in columns if c.header not in header_to_index]
    if missing_headers:
        show = "\n".join(f"• {h}" for h in missing_headers[:8])
        more = f"\n… và {len(missing_headers)-8} cột khác" if len(missing_headers) > 8 else ""
        raise TemplateExcelError(
            "Excel đã bị xóa/đổi tên cột nên không thể nhập an toàn. Thiếu:\n" + show + more)

    items: list[Item] = []
    errors: list[str] = []
    data_seq = 0
    # Dòng 2 là bản in thông số mẫu đang cài, không phải dữ liệu — bỏ qua hẳn,
    # kể cả khi người dùng lỡ gõ đè lên nó.
    for excel_row in sorted(r for r in rows if r >= FIRST_DATA_ROW):
        raw = rows[excel_row]
        values = {c.key: raw.get(header_to_index[c.header], "") for c in columns}
        if all(_is_blank(v) for v in values.values()):
            continue
        data_seq += 1
        for col in columns:
            if col.required and _is_blank(values[col.key]):
                errors.append(f"Dòng {excel_row}: thiếu '{col.header}'.")

        parsed: dict[str, object] = {}
        for col in columns:
            val = values[col.key]
            if _is_blank(val):
                continue
            try:
                parsed[col.key] = _parse_value(col, val)
            except ValueError as exc:
                errors.append(f"Dòng {excel_row}, cột '{col.header}': {exc}.")
                continue
            if col.kind == "profile" and profile_names is not None:
                if not _known_profile(str(parsed[col.key]), profile_names):
                    errors.append(
                        f"Dòng {excel_row}, cột '{col.header}': không thấy profile "
                        f"{str(parsed[col.key]).strip()!r} trong Quản lý Profile. "
                        "Gõ đúng tên kênh (hoặc dán id) rồi nhập lại.")

        if errors and any(e.startswith(f"Dòng {excel_row}:") or e.startswith(f"Dòng {excel_row},") for e in errors):
            continue

        name_val = str(parsed.get("item.name", "")).strip()
        name = name_val or f"{template.name} {data_seq}"
        item = item_from_template(template, name=name)
        if "item.output_dir" in parsed:
            item.output_dir = str(parsed["item.output_dir"]).strip() or None

        for col in columns:
            if col.block_index is None or col.param_key is None or col.key not in parsed:
                continue
            if col.block_index >= len(item.blocks):
                errors.append(f"Dòng {excel_row}: cấu trúc node không còn khớp với mẫu.")
                continue
            block = item.blocks[col.block_index]
            if col.param_key == "outputs":
                names = list(parsed[col.key])
                # Rút số nhánh xuống dưới cổng đang có dây thì node dưới mất
                # đầu vào và cả mục chết giữa chừng — chặn ngay từ lúc nhập.
                needed = 1 + max((edge.source_port for edge in item.edges
                                  if edge.source == block.id), default=-1)
                fallback = len(nodes.attr(block.type, "outputs", ("",)) or ("",))
                if (len(names) or fallback) < needed:
                    errors.append(
                        f"Dòng {excel_row}, cột '{col.header}': mẫu đang nối dây từ "
                        f"{needed} nhánh, không rút xuống {len(names) or fallback} được. "
                        f"Bỏ bớt dây trong mẫu trước, hoặc để trống ô này.")
                    continue
                if names:
                    block.params["outputs"] = names
                else:
                    block.params.pop("outputs", None)
                continue
            block.params[col.param_key] = parsed[col.key]
        items.append(item)

    if errors:
        clipped = errors[:18]
        suffix = f"\n… còn {len(errors)-18} lỗi khác." if len(errors) > 18 else ""
        raise TemplateExcelError("Không tạo mục vì Excel có lỗi:\n\n" + "\n".join(clipped) + suffix)
    if not items:
        raise TemplateExcelError(
            "Excel chưa có dòng dữ liệu nào. Dòng 2 là thông số mẫu đang cài (chỉ để "
            "xem); hãy nhập dữ liệu từ DÒNG 3 của sheet NHAP_DU_LIEU.")
    return items
