"""Node Điền thêm vào cuối — ghi tiếp dữ liệu vào dòng cuối của một bảng.

Đích là file có sẵn của người dùng (.xlsx / .csv / .txt). Node đọc bảng đó để
biết nó có mấy cột, cột đầu có phải STT không, dòng dữ liệu cuối nằm đâu; rồi
lấy dữ liệu vào — thường là kết quả GPT/Claude/Gemini hoặc một node Prompt —
tách theo kiểu ``a|b|c`` và ghi tiếp xuống dưới. STT thì node tự đánh số tiếp,
không cần AI đếm hộ.

Ghi vào file NGOÀI thư mục làm việc là việc có tác dụng phụ thật, nên node ghi
checkpoint như node Đăng YouTube: chạy lại cùng một mục với cùng dữ liệu sẽ
KHÔNG điền thêm lần thứ hai.
"""
from __future__ import annotations

import pathlib

from app.engine.stage import StageOutput
from app.nodes import _appender, _dirs
from app.nodes.spec import Category, DataKind, NodeSpec

# Nhãn hiện trong hộp thoại -> chế độ thật. Chấp nhận luôn cả tên tiếng Anh để
# cột Excel nhập hàng loạt cũ/mới đều chạy.
INDEX_MODES = {
    "Tự nhận": "auto", "auto": "auto", "": "auto",
    "Luôn đánh số": "always", "always": "always",
    "Không đánh số": "never", "never": "never",
}


def _index_mode(params: dict) -> str:
    return INDEX_MODES.get(str(params.get("index_mode") or "").strip(), "auto")


def _target_path(params: dict) -> pathlib.Path:
    raw = str(params.get("path") or "").strip().strip('"')
    if not raw:
        raise RuntimeError(
            "Node Điền thêm vào cuối: chưa chọn tệp đích (.xlsx/.csv/.txt).")
    return pathlib.Path(raw).expanduser()


def _incoming_lines(ctx) -> list[str]:
    """Mọi dòng có nội dung: ưu tiên dữ liệu nối vào, không có thì lấy ô nhập tay."""
    lines = _appender.text_lines(ctx.values())
    if lines:
        return lines
    return _appender.text_lines([str(ctx.params.get("content") or "")])


def configured_rows(block) -> list[dict]:
    """Bảng chi tiết khi node chưa chạy: hiện tệp đích + nội dung gõ sẵn."""
    params = block.params or {}
    target = str(params.get("path") or "")
    values = _appender.text_lines([str(params.get("content") or "")])
    if not values:
        values = [target or "Chưa chọn tệp đích"]
    return [{
        "index": index, "status": "pending", "prompt": value, "profile": "",
        "result": "Chưa chạy",
        "paths": [target] if target and pathlib.Path(target).is_file() else [],
        "preview": value, "error": "",
    } for index, value in enumerate(values, 1)]


def result_dirs(item, block, cfg) -> list[pathlib.Path]:
    return [_dirs.branch_dir(item, block, cfg, "append_branches")]


async def run(ctx) -> list[list[StageOutput]]:
    # Import muộn: registry đang quét thư mục node lúc file này được nạp, nên
    # ``app.engine.resume`` chỉ được đụng tới khi node thật sự chạy.
    import json

    from app.engine.resume import NodeCheckpoint, digest

    params = ctx.params or {}
    target = _target_path(params)
    separator = str(params.get("separator") or "|")
    sheet = str(params.get("sheet") or "").strip()
    columns = int(params.get("columns") or 0)
    mode = _index_mode(params)

    lines = _incoming_lines(ctx)
    if not lines:
        raise RuntimeError(
            "Node Điền thêm vào cuối: không có nội dung để điền. Nối một node "
            "GPT/Prompt vào cổng Nội dung, hoặc gõ thẳng vào ô Nội dung.")

    try:
        info = _appender.inspect(target, sheet=sheet, separator=separator)
    except _appender.AppendError as exc:
        raise RuntimeError(f"Node Điền thêm vào cuối: {exc}") from exc

    header_cells = _appender.split_cells(
        str(params.get("new_headers") or ""), separator)
    header_cells = [cell for cell in header_cells if cell]
    creating = not info.exists
    if creating:
        if not params.get("create_if_missing", True):
            raise RuntimeError(
                f"Node Điền thêm vào cuối: tệp đích không tồn tại: {target}. "
                "Bật 'Chưa có tệp thì tạo mới' hoặc chọn lại tệp.")
        if header_cells:
            info.columns = len(header_cells)
            info.first_col_is_index = _appender.looks_like_index_header(
                header_cells[0])
        info.next_index = 1

    rows = _appender.build_rows(
        lines, info, separator=separator, columns=columns, index_mode=mode)
    if not rows:
        raise RuntimeError("Node Điền thêm vào cuối: không dựng được dòng nào.")

    node_dir = result_dirs(ctx.item, ctx.block, ctx.executor.cfg)[0]
    checkpoint = NodeCheckpoint(
        node_dir, node_id=ctx.block.id, node_type="append_file")
    # Chữ ký theo DỮ LIỆU VÀO chứ không theo dòng đã dựng: lần chạy đầu làm
    # bảng dài thêm nên STT của cùng một nội dung sẽ khác đi, ký theo dòng đã
    # dựng thì lần chạy lại nào cũng thấy "khác" và điền trùng.
    signature = digest({
        "type": "append_file",
        "path": str(target.resolve() if target.exists() else target),
        "sheet": info.sheet,
        "separator": separator,
        "columns": columns,
        "index_mode": mode,
        "lines": lines,
    })
    if ctx.executor._resume_on():
        cached = checkpoint.node_done(signature)
        if cached:
            values = [str(line) for line in (cached.get("outputs") or [])]
            ctx.emit(type="stage_done", item=ctx.item.id, platform="append_file",
                     node=ctx.block.id, total=len(values), reused=len(values),
                     skipped=True)
            return [[StageOutput(value, str(target)) for value in values]]

    try:
        if creating:
            numbers = _appender.create(info, header_cells, rows)
        else:
            numbers = _appender.append(rows, info)
    except _appender.AppendError as exc:
        raise RuntimeError(f"Node Điền thêm vào cuối: {exc}") from exc
    except OSError as exc:
        raise RuntimeError(
            f"Node Điền thêm vào cuối: không ghi được {target.name}: {exc}. "
            "Hãy ĐÓNG file trong Excel rồi chạy lại.") from exc

    texts = [separator.join(row) for row in rows]
    node_dir.mkdir(parents=True, exist_ok=True)
    manifest = [
        {"task": order, "prompt": text, "path": str(target),
         "purpose": f"dòng {number}"}
        for order, (number, text) in enumerate(zip(numbers, texts), 1)
    ]
    try:
        (node_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        # Mất manifest chỉ làm bảng chi tiết trống, không được phép huỷ lần ghi
        # đã thành công.
        pass
    checkpoint.write(signature=signature, done=True, outputs=texts,
                     extra={"target": str(target), "rows": numbers,
                            "sheet": info.sheet})

    ctx.emit(type="stage_done", item=ctx.item.id, platform="append_file",
             node=ctx.block.id, total=len(texts))
    return [[StageOutput(text, str(target)) for text in texts]]


SPEC = NodeSpec(
    type="append_file",
    label="Điền thêm vào cuối",
    category=Category.TRANSFORM,
    order=165,
    params=(
        ("path", "Tệp đích (.xlsx / .csv / .txt)", "file", "", None),
        ("sheet", "Sheet (trống = sheet đầu tiên)", "text", "", None),
        ("separator", "Ký tự ngăn cột trong dữ liệu vào (a|b|c)", "text", "|", None),
        ("index_mode", "Cột STT đầu dòng", "choice", "Tự nhận",
         ["Tự nhận", "Luôn đánh số", "Không đánh số"]),
        ("columns", "Số cột (0 = theo đúng bảng đang có)", "int", 0, None),
        ("content", "Nội dung điền thêm (trống nếu đã nối cổng Nội dung)",
         "multiline", "", None),
        ("create_if_missing", "Chưa có tệp thì tạo mới", "bool", True, None),
        ("new_headers", "Tiêu đề khi tạo mới (STT|Nội dung|...)", "text", "", None),
    ),
    hint=("Mỗi dòng dữ liệu vào là MỘT hàng, các cột ngăn bằng dấu | — ví dụ "
          "'Tiêu đề A|Mô tả A|2026-01-01'. Cột STT ở đầu bảng thì node tự đánh "
          "số tiếp, dòng vào không cần ghi STT. Thiếu cột thì để trống, thừa "
          "cột thì cắt bớt cho vừa bảng."),
    inputs=("Nội dung",),
    outputs=("Dòng đã điền",),
    port_ids=("appended",),
    accepts=frozenset({DataKind.TEXT, DataKind.TEXT_LIST}),
    produces=DataKind.TEXT_LIST,
    graph_only=True,
    template_blank={"content": ""},
    required_content_keys=("path",),
    run=run,
    result_dirs=result_dirs,
    configured_rows=configured_rows,
)
