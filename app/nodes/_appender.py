"""Điền thêm dòng vào CUỐI một bảng có sẵn: .xlsx, .csv/.tsv hoặc .txt.

Chỉ dùng thư viện chuẩn — ứng dụng để bàn không gánh thêm openpyxl/pandas, và
cách đọc .xlsx ở đây đi đúng lối mà ``core/template_excel`` đã dùng (giải nén
zip, đọc XML của sheet).

Ba việc module này làm, tách hẳn khỏi file node để test được một mình:

* ``inspect``  — nhìn vào file đích: có mấy cột, tiêu đề là gì, có bao nhiêu
  dòng dữ liệu, cột đầu có phải STT không và số tiếp theo là mấy.
* ``build_rows`` — biến văn bản ``a|b|c`` (từ GPT/Prompt) thành đúng số ô của
  bảng, tự chèn STT tiếp theo vào cột đầu nếu cột đó là STT.
* ``append`` — ghi các dòng đó xuống ngay sau dòng cuối, giữ nguyên phần còn
  lại của file (với .xlsx là giữ nguyên mọi thành phần khác trong gói zip).

Ghi .xlsx bằng cách vá THẲNG chuỗi XML của sheet chứ không dựng lại bằng
ElementTree: dựng lại làm mất các khai báo namespace phụ (mc:Ignorable, x14ac…)
mà Excel đọc rồi báo "file cần sửa chữa". Vá chuỗi thì mọi byte khác giữ nguyên.
"""
from __future__ import annotations

import csv
import io
import os
import pathlib
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from typing import Iterable
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from app.core.xlsx_read import (
    REL_NS as _REL_NS, XLSX_NS as _XLSX_NS, col_index as _cell_col_index,
    column_letter, shared_strings as _shared_strings, sheet_paths as _sheet_paths,
)


XLSX_SUFFIXES = {".xlsx", ".xlsm"}
CSV_SUFFIXES = {".csv", ".tsv"}

# Tiêu đề cột đầu được coi là "số thứ tự" (đã bỏ dấu, thường hoá).
_INDEX_HEADERS = {
    "stt", "so tt", "so thu tu", "tt", "thu tu", "no", "num", "number",
    "index", "idx", "#", "so", "order", "seq", "sequence",
}

# Ký tự XML 1.0 không cho phép — Excel từ chối mở file có chúng.
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class AppendError(RuntimeError):
    """File đích không dùng được (thiếu, sai định dạng, không ghi được)."""


# --------------------------------------------------------------------------- #
# Thông tin bảng đích
@dataclass
class TableInfo:
    """Những gì đọc được từ file đích, đủ để dựng dòng mới cho khớp."""

    path: pathlib.Path
    kind: str                       # "xlsx" | "csv" | "txt"
    columns: int = 0
    headers: list[str] = field(default_factory=list)
    last_row_values: list[str] = field(default_factory=list)
    data_rows: int = 0              # số dòng dữ liệu (không tính tiêu đề)
    first_col_is_index: bool = False
    next_index: int = 1
    sheet: str = ""                 # tên sheet thật sự sẽ ghi vào (.xlsx)
    sheets: list[str] = field(default_factory=list)
    delimiter: str = ","            # .csv/.txt
    newline: str = "\r\n"
    encoding: str = "utf-8"
    exists: bool = True

    def describe(self) -> str:
        where = f"sheet '{self.sheet}'" if self.kind == "xlsx" else self.kind
        head = " | ".join(self.headers[: self.columns]) if self.headers else "(không tiêu đề)"
        stt = f", STT tiếp theo = {self.next_index}" if self.first_col_is_index else ""
        return (f"{self.path.name} [{where}]: {self.columns} cột ({head}), "
                f"{self.data_rows} dòng dữ liệu{stt}")


def _strip_accents(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", text)
                   if unicodedata.category(ch) != "Mn")


def _norm_header(text: str) -> str:
    cleaned = _strip_accents(str(text or "")).strip().lower()
    return re.sub(r"\s+", " ", cleaned).strip(" .:_-")


def _as_int(value: object) -> int | None:
    """Ô này có phải một số nguyên không (kể cả '7', '7.0', '07.')."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if float(value).is_integer() else None
    text = str(value or "").strip().rstrip(".)")
    if not text:
        return None
    try:
        number = float(text.replace(",", "."))
    except ValueError:
        return None
    return int(number) if number.is_integer() else None


def looks_like_index_header(text: str) -> bool:
    """Tiêu đề này có nghĩa là "số thứ tự" không (STT, No, #, Index...)."""
    return _norm_header(text) in _INDEX_HEADERS


def _kind_of(path: pathlib.Path) -> str:
    suffix = path.suffix.lower()
    if suffix in XLSX_SUFFIXES:
        return "xlsx"
    if suffix in CSV_SUFFIXES:
        return "csv"
    return "txt"


# --------------------------------------------------------------------------- #
# Đọc .xlsx
def _pick_sheet(sheets: dict[str, str], wanted: str) -> str:
    if not sheets:
        raise AppendError("File .xlsx không có sheet nào.")
    wanted = str(wanted or "").strip()
    if not wanted:
        return next(iter(sheets))
    for name in sheets:
        if name.strip().lower() == wanted.lower():
            return name
    raise AppendError(
        f"Không tìm thấy sheet {wanted!r}. Sheet có trong file: "
        + ", ".join(repr(name) for name in sheets))


def _sheet_rows(z: zipfile.ZipFile, path: str, shared: list[str]
                ) -> dict[int, dict[int, str]]:
    root = ET.fromstring(z.read(path))
    rows: dict[int, dict[int, str]] = {}
    for row in root.findall(f".//{{{_XLSX_NS}}}row"):
        number = int(row.attrib.get("r", "0") or 0)
        if not number:
            continue
        values: dict[int, str] = {}
        for cell in row.findall(f"{{{_XLSX_NS}}}c"):
            col = _cell_col_index(cell.attrib.get("r", "A1"))
            kind = cell.attrib.get("t", "")
            if kind == "inlineStr":
                text = "".join(node.text or "" for node
                               in cell.findall(f".//{{{_XLSX_NS}}}t"))
            else:
                node = cell.find(f"{{{_XLSX_NS}}}v")
                raw = "" if node is None or node.text is None else node.text
                if kind == "s":
                    try:
                        text = shared[int(raw)]
                    except (ValueError, IndexError):
                        text = raw
                elif kind == "b":
                    text = "TRUE" if raw == "1" else "FALSE"
                else:
                    text = raw
                    whole = _as_int(raw)
                    if whole is not None and str(raw).strip():
                        text = str(whole)
            if str(text).strip():
                values[col] = str(text)
        if values:
            rows[number] = values
    return rows


# --------------------------------------------------------------------------- #
# Nhìn vào file đích
def _looks_like_header(cells: list[str]) -> bool:
    """Dòng đầu là tiêu đề khi ô đầu của nó không phải một con số."""
    if not cells:
        return False
    first = str(cells[0]).strip()
    if not first:
        return bool(any(str(cell).strip() for cell in cells))
    return _as_int(first) is None


def _fill_shape(info: TableInfo, table: list[list[str]]) -> None:
    """Điền số cột / tiêu đề / dòng cuối / STT tiếp theo từ bảng đã đọc."""
    if not table:
        info.columns = 0
        info.next_index = 1
        return
    has_header = _looks_like_header(table[0])
    info.columns = max(len(row) for row in table)
    info.headers = list(table[0]) if has_header else []
    body = table[1:] if has_header else list(table)
    info.data_rows = len(body)
    info.last_row_values = list(body[-1]) if body else list(table[0])

    header_says_index = bool(
        info.headers and _norm_header(info.headers[0]) in _INDEX_HEADERS)
    numbers = [_as_int(row[0]) for row in body if row]
    numbers = [value for value in numbers if value is not None]
    # Cột đầu là STT khi MỌI dòng dữ liệu mở đầu bằng số nguyên và các số đó
    # tăng đều một đơn vị. Bảng chỉ có một dòng thì bản thân con số là dấu hiệu
    # duy nhất — người dùng còn ô "Không đánh số" để chặn nếu đoán sai.
    counted = (bool(numbers) and len(numbers) == len(body)
               and all(second - first == 1
                       for first, second in zip(numbers, numbers[1:])))
    info.first_col_is_index = bool(header_says_index or counted)
    info.next_index = (numbers[-1] + 1) if numbers else (len(body) + 1)


def inspect(path: str | os.PathLike[str], *, sheet: str = "",
            separator: str = "|") -> TableInfo:
    """Đọc file đích và trả về hình dạng bảng của nó."""
    return read_table(path, sheet=sheet, separator=separator)[0]


def read_table(path: str | os.PathLike[str], *, sheet: str = "",
               separator: str = "|") -> tuple[TableInfo, list[list[str]]]:
    """Đọc file và trả về ``(hình dạng bảng, TOÀN BỘ ô)``.

    Node "Điền thêm vào cuối" chỉ cần hình dạng, còn node "Đọc danh sách" cần
    chính nội dung, nên phần đọc file nằm ở đây và ``inspect`` là lát cắt mỏng
    của nó. Một đường đọc duy nhất cho cả .xlsx/.csv/.txt.
    """
    target = pathlib.Path(str(path)).expanduser()
    info = TableInfo(path=target, kind=_kind_of(target))
    if not target.exists():
        info.exists = False
        info.delimiter = (separator or "|") if info.kind == "txt" else ","
        info.sheet = sheet.strip() or "Sheet1"
        info.next_index = 1
        return info, []
    if not target.is_file():
        raise AppendError(f"Đường dẫn không phải một tệp: {target}")

    if info.kind == "xlsx":
        try:
            with zipfile.ZipFile(target, "r") as archive:
                sheets = _sheet_paths(archive)
                info.sheets = list(sheets)
                info.sheet = _pick_sheet(sheets, sheet)
                rows = _sheet_rows(archive, sheets[info.sheet],
                                   _shared_strings(archive))
        except zipfile.BadZipFile as exc:
            raise AppendError(
                f"{target.name} không phải file .xlsx hợp lệ (có thể là .xls đời "
                "cũ — mở bằng Excel rồi Save As .xlsx).") from exc
        except KeyError as exc:
            raise AppendError(
                f"{target.name} thiếu thành phần .xlsx bắt buộc.") from exc
        table: list[list[str]] = []
        for number in sorted(rows):
            values = rows[number]
            width = max(values) + 1
            table.append([values.get(col, "") for col in range(width)])
        _fill_shape(info, table)
        return info, table

    raw = target.read_bytes()
    info.encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
    text = _decode(raw)
    info.newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    if info.kind == "csv":
        info.delimiter = _sniff_delimiter(lines)
        table = [row for row in csv.reader(lines, delimiter=info.delimiter)
                 if any(str(cell).strip() for cell in row)]
    else:
        info.delimiter = separator or "|"
        table = [[cell.strip() for cell in line.split(info.delimiter)]
                 for line in lines if line.strip()]
    _fill_shape(info, table)
    return info, table


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1258", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _sniff_delimiter(lines: list[str]) -> str:
    head = next((line for line in lines if line.strip()), "")
    counts = {sep: head.count(sep) for sep in (";", ",", "\t", "|")}
    best = max(counts, key=lambda sep: counts[sep])
    return best if counts[best] else ","


# --------------------------------------------------------------------------- #
# Dựng dòng mới từ văn bản "a|b|c"
def split_cells(text: str, separator: str) -> list[str]:
    """Tách một dòng ``a|b|c``. ``\\|`` là ký tự | thật, không phải chỗ ngắt."""
    separator = separator or "|"
    token = "\x00"
    guarded = str(text).replace("\\" + separator, token)
    return [part.replace(token, separator).strip() for part in guarded.split(separator)]


def text_lines(values: Iterable[str]) -> list[str]:
    """Mọi dòng có nội dung trong các gói dữ liệu vào."""
    out: list[str] = []
    for value in values:
        for line in str(value or "").splitlines():
            if line.strip():
                out.append(line.strip())
    return out


def build_rows(lines: Iterable[str], info: TableInfo, *, separator: str = "|",
               columns: int = 0, index_mode: str = "auto",
               start_index: int | None = None) -> list[list[str]]:
    """Biến từng dòng ``a|b|c`` thành đúng số ô của bảng, tự thêm STT.

    ``index_mode``: "auto" = tự nhận theo bảng, "always" = luôn tự đánh số cột
    đầu, "never" = không đụng tới cột đầu.
    """
    width = int(columns or 0) or int(info.columns or 0)
    numbering = (bool(info.first_col_is_index) if index_mode == "auto"
                 else index_mode == "always")
    if (numbering and not columns and not info.first_col_is_index
            and index_mode == "always" and width):
        # Ép đánh số một bảng chưa có cột STT: cột STT là cột MỚI, không được
        # đẩy cột dữ liệu cuối cùng ra khỏi bảng.
        width += 1
    number = int(start_index if start_index is not None else info.next_index)
    rows: list[list[str]] = []
    for line in lines:
        cells = split_cells(line, separator)
        if numbering:
            # Dòng do AI viết hay kèm sẵn "1." ở đầu. Bỏ đi rồi đánh số lại theo
            # bảng, để STT nối tiếp dòng cuối chứ không quay về 1.
            first = cells[0] if cells else ""
            already_numbered = (
                _as_int(first) is not None
                or bool(re.fullmatch(r"\d+[.)]", first)))
            if already_numbered and (not width or len(cells) >= width):
                cells = cells[1:]
            elif cells:
                # "1. Tiêu đề|Mô tả": số thứ tự AI tự thêm nằm DÍNH vào ô đầu
                # chứ không thành một cột riêng.
                cells[0] = re.sub(r"^\d+\s*[.)]\s+", "", cells[0])
            cells = [str(number)] + cells
            number += 1
        if width:
            cells = (cells + [""] * width)[:width]
        rows.append([str(cell) for cell in cells])
    return rows


# --------------------------------------------------------------------------- #
# Ghi
def append(rows: list[list[str]], info: TableInfo) -> list[int]:
    """Ghi *rows* vào cuối file đích. Trả về số dòng (1-based) vừa ghi."""
    if not rows:
        return []
    if not info.exists:
        raise AppendError(
            f"File đích không tồn tại: {info.path}. Bật 'Chưa có thì tạo mới' "
            "hoặc chọn lại tệp.")
    if info.kind == "xlsx":
        return _append_xlsx(rows, info)
    return _append_text(rows, info)


def _append_text(rows: list[list[str]], info: TableInfo) -> list[int]:
    delimiter = info.delimiter or ("," if info.kind == "csv" else "|")
    if info.kind == "csv":
        buffer = io.StringIO()
        csv.writer(buffer, delimiter=delimiter,
                   lineterminator=info.newline).writerows(rows)
        chunk = buffer.getvalue()
    else:
        chunk = "".join(delimiter.join(row) + info.newline for row in rows)

    info.path.parent.mkdir(parents=True, exist_ok=True)
    prefix = ""
    if info.path.exists() and info.path.stat().st_size:
        if not info.path.read_bytes().endswith(b"\n"):
            prefix = info.newline
    with open(info.path, "a", encoding=info.encoding, newline="") as handle:
        handle.write(prefix + chunk)
    start = info.data_rows + (2 if info.headers else 1)
    return list(range(start, start + len(rows)))


# --- .xlsx ---------------------------------------------------------------- #
def _xml_text(value: object) -> str:
    return escape(_ILLEGAL_XML.sub("", str(value if value is not None else "")))


def _cell_xml(prefix: str, ref: str, value: str, style: str) -> str:
    style_attr = f' s="{style}"' if style else ""
    if value == "":
        # Ô trống vẫn giữ lại khi có định dạng riêng, để viền/nền của bảng
        # không đứt quãng ở dòng mới.
        return f'<{prefix}c r="{ref}"{style_attr}/>' if style_attr else ""
    if re.fullmatch(r"-?\d{1,15}(\.\d+)?", value.strip()):
        return (f'<{prefix}c r="{ref}"{style_attr}>'
                f'<{prefix}v>{value.strip()}</{prefix}v></{prefix}c>')
    return (f'<{prefix}c r="{ref}"{style_attr} t="inlineStr">'
            f'<{prefix}is><{prefix}t xml:space="preserve">{_xml_text(value)}'
            f'</{prefix}t></{prefix}is></{prefix}c>')


def _append_xlsx(rows: list[list[str]], info: TableInfo) -> list[int]:
    path = info.path
    with zipfile.ZipFile(path, "r") as archive:
        names = archive.namelist()
        payload = {name: archive.read(name) for name in names}
        stamps = {name: archive.getinfo(name) for name in names}
        sheets = _sheet_paths(archive)
    sheet_name = info.sheet or _pick_sheet(sheets, "")
    sheet_path = sheets.get(sheet_name)
    if not sheet_path or sheet_path not in payload:
        raise AppendError(f"Không đọc được sheet {sheet_name!r} trong {path.name}.")

    # Chỉ mượn định dạng khi dòng cuối là dòng DỮ LIỆU. Bảng mới chỉ có tiêu đề
    # thì dòng cuối là ô tiêu đề (nền đậm, chữ trắng) — bê xuống là dòng dữ liệu
    # mới trông như một cái tiêu đề thứ hai.
    patched, numbers = _splice_rows(
        payload[sheet_path].decode("utf-8"), rows,
        copy_style=bool(info.data_rows))
    payload[sheet_path] = patched.encode("utf-8")

    temp = path.with_name(path.name + ".phutchot.tmp")
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as out:
            for name in names:
                stamp = stamps[name]
                entry = zipfile.ZipInfo(name, date_time=stamp.date_time)
                entry.external_attr = stamp.external_attr
                out.writestr(
                    entry, payload[name],
                    compress_type=(zipfile.ZIP_STORED
                                   if stamp.compress_type == zipfile.ZIP_STORED
                                   else zipfile.ZIP_DEFLATED))
    except Exception:
        temp.unlink(missing_ok=True)
        raise
    try:
        os.replace(temp, path)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        raise AppendError(
            f"Không ghi được {path.name}: {exc}. Hãy ĐÓNG file trong Excel rồi "
            "chạy lại node.") from exc
    return numbers


def _splice_rows(xml: str, rows: list[list[str]], *, copy_style: bool = True
                 ) -> tuple[str, list[int]]:
    """Chèn các ``<row>`` mới vào ngay sau dòng có nội dung cuối cùng."""
    opening = re.search(r"<(?:(\w+):)?sheetData(\s[^>]*?)?(/?)>", xml)
    if not opening:
        raise AppendError("Sheet không có phần <sheetData> — file .xlsx lạ.")
    prefix = f"{opening.group(1)}:" if opening.group(1) else ""

    if opening.group(3) == "/":
        head = xml[: opening.start()] + f"<{prefix}sheetData>"
        body = ""
        tail = f"</{prefix}sheetData>" + xml[opening.end():]
    else:
        closing = xml.find(f"</{prefix}sheetData>", opening.end())
        if closing < 0:
            raise AppendError("Sheet thiếu thẻ đóng </sheetData>.")
        head = xml[: opening.end()]
        body = xml[opening.end(): closing]
        tail = xml[closing:]

    row_re = re.compile(
        rf"<{prefix}row\b[^>]*?/>|<{prefix}row\b[^>]*?>.*?</{prefix}row>",
        re.DOTALL)
    blocks = list(row_re.finditer(body))
    has_value = re.compile(rf"<{prefix}(?:v|is)\b|<{prefix}f\b")

    last_filled = -1
    for position, block in enumerate(blocks):
        if has_value.search(block.group(0)):
            last_filled = position
    # Dòng trống có sẵn ở cuối (chỉ mang định dạng) bị bỏ đi: dòng mới phải nằm
    # LIỀN sau dòng dữ liệu cuối, không cách một quãng trắng.
    body = body[: blocks[last_filled].end()] if last_filled >= 0 else ""

    style_row = (blocks[last_filled].group(0)
                 if copy_style and last_filled >= 0 else "")
    styles: dict[int, str] = {}
    for cell in re.finditer(rf"<{prefix}c\b([^>]*?)/?>", style_row):
        attrs = cell.group(1)
        ref = re.search(r'r="([A-Z]+\d+)"', attrs)
        style = re.search(r's="(\d+)"', attrs)
        if ref:
            styles[_cell_col_index(ref.group(1))] = style.group(1) if style else ""

    last_number = 0
    if last_filled >= 0:
        found = re.search(r'\br="(\d+)"', blocks[last_filled].group(0))
        last_number = int(found.group(1)) if found else last_filled + 1

    chunks: list[str] = []
    numbers: list[int] = []
    width = 0
    for offset, cells in enumerate(rows, 1):
        number = last_number + offset
        numbers.append(number)
        width = max(width, len(cells))
        painted = "".join(
            _cell_xml(prefix, f"{column_letter(col)}{number}", str(value or ""),
                      styles.get(col, ""))
            for col, value in enumerate(cells))
        span = f' spans="1:{len(cells)}"' if cells else ""
        chunks.append(
            f'<{prefix}row r="{number}"{span}>{painted}</{prefix}row>')

    if not numbers:
        return xml, []
    patched = head + body + "".join(chunks) + tail
    return _update_dimension(patched, prefix, numbers[-1], width), numbers


def _update_dimension(xml: str, prefix: str, last_row: int, width: int) -> str:
    """Nới ``<dimension>`` cho khớp — Excel dựa vào nó để biết vùng dữ liệu."""
    found = re.search(
        rf'<{prefix}dimension\s+ref="([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?"', xml)
    if not found:
        return xml
    start_col, start_row = found.group(1), found.group(2)
    end_col = found.group(3) or start_col
    end_row = int(found.group(4) or start_row or 1)
    wanted = column_letter(max(width - 1, 0))
    if _cell_col_index(f"{end_col}1") < _cell_col_index(f"{wanted}1"):
        end_col = wanted
    ref = f"{start_col}{start_row}:{end_col}{max(end_row, last_row)}"
    return (xml[: found.start()] + f'<{prefix}dimension ref="{ref}"'
            + xml[found.end():])


# --------------------------------------------------------------------------- #
# Tạo mới khi file chưa có
def create(info: TableInfo, headers: list[str], rows: list[list[str]]) -> list[int]:
    """Tạo file đích còn thiếu rồi ghi tiêu đề + những dòng đầu tiên vào đó."""
    info.path.parent.mkdir(parents=True, exist_ok=True)
    table = ([list(headers)] if headers else []) + rows
    if info.kind == "xlsx":
        _write_new_xlsx(info.path, info.sheet or "Sheet1", table)
    else:
        delimiter = info.delimiter or ("," if info.kind == "csv" else "|")
        if info.kind == "csv":
            buffer = io.StringIO()
            csv.writer(buffer, delimiter=delimiter,
                       lineterminator=info.newline).writerows(table)
            text = buffer.getvalue()
        else:
            text = "".join(delimiter.join(row) + info.newline for row in table)
        info.path.write_text(text, encoding="utf-8-sig", newline="")
    info.exists = True
    start = 2 if headers else 1
    return list(range(start, start + len(rows)))


def _write_new_xlsx(path: pathlib.Path, sheet: str, table: list[list[str]]) -> None:
    width = max((len(row) for row in table), default=1)
    rows_xml = [
        f'<row r="{number}" spans="1:{width}">'
        + "".join(_cell_xml("", f"{column_letter(col)}{number}", str(value or ""), "")
                  for col, value in enumerate(cells))
        + "</row>"
        for number, cells in enumerate(table, 1)
    ]
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{_XLSX_NS}">'
        f'<dimension ref="A1:{column_letter(width - 1)}{max(len(table), 1)}"/>'
        f'<sheetData>{"".join(rows_xml)}</sheetData></worksheet>')
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>')
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>')
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{_XLSX_NS}" xmlns:r="{_REL_NS}">'
        f'<sheets><sheet name="{_xml_text(sheet)}" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>')
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>')
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as out:
        out.writestr("[Content_Types].xml", content_types)
        out.writestr("_rels/.rels", root_rels)
        out.writestr("xl/workbook.xml", workbook)
        out.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        out.writestr("xl/worksheets/sheet1.xml", sheet_xml)
