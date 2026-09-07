# Thư mục node

Mỗi loại node trên sơ đồ là **một file** trong thư mục này. Registry
(`registry.py`) tự quét thư mục lúc khởi động, tự thêm thành viên vào
`BlockType`, rồi dựng lại mọi bảng tra cứu của app từ những gì các file khai.

## Thêm một node mới

Tạo `app/nodes/<tên>.py`:

```python
from app.engine.stage import StageOutput
from app.nodes.spec import Category, DataKind, NodeSpec


async def run(ctx):
    """ctx.inputs = gói dữ liệu vào; trả về danh sách CỔNG RA, mỗi cổng là một
    danh sách gói."""
    return [[StageOutput(packet.value.upper()) for packet in ctx.inputs]]


SPEC = NodeSpec(
    type="viet_hoa",              # khoá lưu xuống file/DB, không đổi về sau
    label="Viết hoa",             # tên hiện trên sơ đồ
    category=Category.TRANSFORM,  # quyết định màu node
    order=145,                    # vị trí trong ô chọn "thêm node"
    params=(("mode", "Kiểu", "choice", "all", ["all", "first"]),),
    inputs=("Văn bản",),          # () = node nguồn, không có cổng vào
    outputs=("Đã viết hoa",),
    accepts=frozenset({DataKind.TEXT}),
    produces=DataKind.TEXT,
    run=run,
)
```

Xong. Không phải sửa file nào khác. Node mới lập tức có:

- mặt trong ô chọn "thêm node", đúng màu, đúng thứ tự;
- bảng tham số trong hộp thoại cấu hình, và cột tương ứng trong file Excel nhập
  hàng loạt;
- cổng vào/ra trên sơ đồ, kèm cảnh báo nối sai kiểu dữ liệu;
- một nhánh chạy thật trong executor;
- lưu/đọc lại được từ file workflow đã lưu (kể cả file lưu trước khi có node);
- một dòng riêng trong **Cài đặt → Số luồng** để chỉnh trần chạy song song.

`tests/test_node_registry.py` kiểm tra đúng chuỗi việc trên, bằng cách tạo một
file node tạm rồi kiểm tra lại từ tiến trình khác.

## Các trường của `NodeSpec`

Đọc `spec.py` — mỗi trường có một dòng giải thích. Những trường hay dùng:

| Trường | Ý nghĩa |
| --- | --- |
| `family` | Gom nhiều loại node dùng chung thư mục kết quả + tên checkpoint (vd `flow` gom Flow công cụ và Flow Fast). |
| `max_parallel` | Bao nhiêu node loại này chạy **cùng lúc trên toàn app**, cộng dồn qua mọi mục. `0` = không giới hạn (mặc định). Đặt `1` cho thứ ăn hết GPU/encoder/toàn bộ profile. |
| `concurrency_key` | Các loại node chia nhau một trần. Trống = dùng `family`, nên Flow công cụ + Flow Fast tự động chung suất. |
| `branchable` | Số cổng ra do người dùng tự đặt, mỗi cổng một file. |
| `swap_group` | Các node đổi qua lại được ngay trên sơ đồ mà giữ nguyên dây nối. |
| `graph_only` | Có mặt node này là bắt buộc chạy bằng engine sơ đồ. |
| `template_blank` | Tham số nào bị xoá trắng khi lưu thành mẫu. |
| `result_dirs` | Thư mục chứa kết quả bền — dùng chung cho executor, bảng chi tiết và bộ kiểm tra "mục đã xong chưa". |
| `extra` | Khai báo riêng của một họ node, phần còn lại của app không cần hiểu. |

## Luật import (quan trọng)

Registry import các file node trong lúc chính nó đang được nạp, nên ở **đầu
file node** chỉ được import:

- thư viện chuẩn
- `app.nodes.spec`, `app.nodes._*` (các helper dùng chung)
- `app.core.models`, `app.engine.stage`, `app.core.media_guard`

Cần `app.engine.executor`, `app.blocks.*`, `app.core.block_schema`,
`app.core.templates` hay `app.ui.*` thì import **bên trong hàm** — lúc hàm chạy
thì registry đã nạp xong, không còn vòng import nào.

## Các file không phải node

Tên bắt đầu bằng `_` (và `spec.py`, `registry.py`) được registry bỏ qua, dùng
cho phần dùng chung: `_ai_text.py` (GPT/Gemini/Claude), `_flow_common.py`
(Flow/Flow Fast), `_library.py` (kho nhạc nền/SFX), `_dirs.py` (công thức thư
mục), `_context.py` (gói dữ liệu trao cho `run`).
