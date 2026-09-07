"""Node Đọc danh sách — nạp một cột trong .xlsx/.csv/.txt thành danh sách.

Đây là chiều NGƯỢC LẠI của node "Điền thêm vào cuối": chỗ kia ghi kết quả
xuống bảng, chỗ này lấy sẵn việc từ bảng ra. Nhờ vậy một file Excel duy nhất
làm được cả hai đầu — cột "Tiêu đề" nuôi sơ đồ, cột kết quả nhận lại đường dẫn
video — mà không phải dán tay vào node Prompt nữa.

Phần đọc file dùng chung với node ghi (``_appender.read_table``): stdlib thuần,
không thêm openpyxl/pandas, và .xlsx/.csv/.txt đi qua đúng một đường.
"""
from __future__ import annotations

import pathlib

from app.engine.stage import StageOutput
from app.nodes import _appender
from app.nodes.spec import Category, DataKind, NodeSpec

# Ô "Dòng tiêu đề" — để người dùng ép khi đoán sai.
HEADER_AUTO = "Tự nhận"
HEADER_YES = "Có"
HEADER_NO = "Không"


def _column_from_letters(text: str) -> int | None:
    """"A" -> 0, "B" -> 1, "AA" -> 26. None nếu không phải chữ cái cột Excel."""
    letters = text.strip().upper()
    if not letters or not letters.isalpha():
        return None
    index = 0
    for char in letters:
        index = index * 26 + (ord(char) - ord("A") + 1)
    return index - 1


def _pick_column(wanted: str, headers: list[str]) -> int | None:
    """Số thứ tự cột người dùng chỉ định. None = lấy cả dòng.

    Nhận ba cách viết, theo đúng thứ tự ưu tiên đó: tên tiêu đề ("Tiêu đề"),
    số đếm từ 1 ("2"), chữ cái cột Excel ("B").
    """
    wanted = str(wanted or "").strip()
    if not wanted:
        return None
    if headers:
        target = _appender._norm_header(wanted)
        for index, header in enumerate(headers):
            if _appender._norm_header(header) == target:
                return index
    if wanted.isdigit():
        index = int(wanted) - 1
        if index < 0:
            raise RuntimeError("Node Đọc danh sách: số cột phải từ 1 trở lên.")
        return index
    letters = _column_from_letters(wanted)
    if letters is not None:
        return letters
    raise RuntimeError(
        f"Node Đọc danh sách: không thấy cột {wanted!r}. "
        f"Cột đang có: {', '.join(headers) if headers else '(bảng không có tiêu đề)'}. "
        "Có thể gõ tên tiêu đề, số thứ tự (1, 2…) hoặc chữ cái cột (A, B…).")


def read_values(params: dict) -> list[str]:
    """Danh sách giá trị đọc được từ file, đã áp dụng mọi ô cấu hình."""
    raw_path = str(params.get("path") or "").strip()
    if not raw_path:
        raise RuntimeError("Node Đọc danh sách chưa chọn tệp nguồn.")
    path = pathlib.Path(raw_path).expanduser()
    if not path.is_file():
        raise RuntimeError(f"Node Đọc danh sách: tệp không tồn tại: {path}")

    separator = str(params.get("separator") or "|")
    info, table = _appender.read_table(
        path, sheet=str(params.get("sheet") or ""), separator=separator)
    if not table:
        raise RuntimeError(f"Node Đọc danh sách: {path.name} không có dữ liệu.")

    header_mode = str(params.get("has_header") or HEADER_AUTO)
    if header_mode == HEADER_YES:
        headers, body = list(table[0]), table[1:]
    elif header_mode == HEADER_NO:
        headers, body = [], list(table)
    else:
        # Chỉ bảng có cột (.xlsx/.csv) mới đoán tiêu đề. Một file .txt là danh
        # sách prompt thuần: đoán bừa ở đó là NUỐT MẤT dòng đầu tiên, và người
        # dùng không có cách nào biết.
        headers = list(info.headers) if info.kind != "txt" else []
        body = table[1:] if headers else list(table)

    if not body:
        raise RuntimeError(
            f"Node Đọc danh sách: {path.name} mới chỉ có dòng tiêu đề, "
            "chưa có dòng dữ liệu nào.")

    column = _pick_column(params.get("column", ""), headers)
    # Bỏ cột STT khi lấy cả dòng: người dùng muốn nội dung, không muốn số đếm.
    skip_index_col = column is None and info.first_col_is_index

    values: list[str] = []
    for row in body:
        if column is None:
            cells = list(row[1:] if skip_index_col else row)
            value = separator.join(
                str(cell).strip() for cell in cells if str(cell).strip())
        else:
            value = str(row[column]).strip() if column < len(row) else ""
        if value:
            values.append(value)

    skip = max(0, int(params.get("skip") or 0))
    if skip:
        values = values[skip:]
    limit = max(0, int(params.get("limit") or 0))
    if limit:
        values = values[:limit]
    if not values:
        raise RuntimeError(
            f"Node Đọc danh sách: {path.name} không còn dòng nào sau khi lọc "
            f"(bỏ {skip} dòng đầu, giới hạn {limit or 'không'}).")
    return values


def source_values(block) -> list[str]:
    """Đường tuyến tính cũ đọc node nguồn qua đây."""
    return read_values(block.params)


def configured_rows(block) -> list[dict]:
    """Bảng chi tiết khi node chưa chạy: hiện luôn những gì đọc được."""
    try:
        values = read_values(block.params)
        error = ""
    except Exception as exc:  # noqa: BLE001 - bảng chi tiết không được làm chết app
        values, error = [], str(exc)
    if error:
        return [{"index": 1, "status": "error", "prompt": "", "profile": "",
                 "result": "Chưa đọc được", "paths": [], "preview": "",
                 "error": error}]
    return [{"index": index, "status": "pending", "prompt": value,
             "profile": "", "result": "Chưa chạy", "paths": [],
             "preview": value, "error": ""}
            for index, value in enumerate(values, 1)]


async def run(ctx) -> list[list[StageOutput]]:
    values = read_values(ctx.params)
    return [[StageOutput(value) for value in values]]


SPEC = NodeSpec(
    type="read_list",
    label="Đọc danh sách",
    category=Category.SOURCE,
    order=25,
    hint=(
        "Lấy sẵn việc từ .xlsx/.csv/.txt. Cột: gõ TÊN TIÊU ĐỀ (Tiêu đề, Prompt…), "
        "số thứ tự (1, 2…) hay chữ cái cột Excel (A, B…); để trống là ghép cả "
        "dòng. Mỗi dòng thành một mục — nối thẳng sang GPT/Flow, không cần node "
        "Chia dữ liệu."
    ),
    params=(
        ("path", "Tệp nguồn (.xlsx / .csv / .txt)", "file", "", None),
        ("sheet", "Sheet (trống = sheet đầu tiên)", "text", "", None),
        ("column", "Cột lấy dữ liệu (trống = cả dòng)", "text", "", None),
        ("has_header", "Dòng đầu là tiêu đề", "choice", HEADER_AUTO,
         [HEADER_AUTO, HEADER_YES, HEADER_NO]),
        ("skip", "Bỏ qua mấy dòng đầu", "int", 0, None),
        ("limit", "Lấy tối đa mấy dòng (0 = tất cả)", "int", 0, None),
        ("separator", "Ký tự ngăn cột (.txt, và khi ghép cả dòng)", "text", "|",
         None),
    ),
    inputs=(),
    outputs=("Danh sách",),
    port_ids=("list",),
    accepts=frozenset({DataKind.NONE}),
    produces=DataKind.TEXT_LIST,
    swap_group="text_source",
    template_blank={"path": "", "column": ""},
    required_content_keys=("path",),
    run=run,
    configured_rows=configured_rows,
    source_values=source_values,
)
