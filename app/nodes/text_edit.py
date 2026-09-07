"""Node Sửa văn bản — dọn và nhào lại từng dòng trước khi đưa sang bước sau.

Chỗ này trám đúng khoảng trống giữa "Chia dữ liệu" và "Lọc": cắt thì có, bỏ
dòng thì có, nhưng SỬA CHỮ trong dòng thì trước đây phải nhờ thêm một lượt GPT.
Ba việc hay phải làm nhất, giờ chạy tại chỗ, không tốn profile, không tốn quota:

* dọn rác markdown của AI (``**đậm**``, ``### tiêu đề``, ``- gạch đầu dòng``,
  dấu nháy bao quanh) trước khi thả vào Flow hay Voice;
* thay chữ hàng loạt, có thể dùng biểu thức chính quy;
* bọc khuôn: ``cinematic shot, {}, 4k`` biến mỗi dòng thành một prompt hoàn
  chỉnh mà không phải sửa lại prompt gốc của GPT.

Gói dữ liệu là FILE THẬT (ảnh/video từ Flow, Truyền tệp…) đi qua nguyên vẹn:
sửa chữ vào một đường dẫn chỉ tạo ra đường dẫn hỏng.
"""
from __future__ import annotations

import re

from app.engine.stage import StageOutput
from app.nodes.spec import Category, DataKind, NodeSpec

CASE_KEEP = "Giữ nguyên"
CASE_LOWER = "chữ thường"
CASE_UPPER = "CHỮ HOA"
CASE_TITLE = "Viết Hoa Từng Từ"
CASE_SENTENCE = "Viết hoa đầu dòng"

# Rác markdown mà GPT/Gemini/Claude hay trả về lẫn trong nội dung.
_MD_FENCE = re.compile(r"^\s*```[^\n]*\n?|\n?```\s*$")
_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_MD_BULLET = re.compile(r"^\s{0,3}(?:[-*+]|\d+[.)])\s+", re.MULTILINE)
_MD_EMPHASIS = re.compile(r"(\*{1,3}|_{1,3}|`+)(.+?)\1", re.DOTALL)
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
# Dấu nháy bao quanh cả dòng — kể cả nháy cong Word/Google Docs.
_WRAPPING_QUOTES = re.compile(r'^["\'“”‘’«»](.*)'
                              r'["\'“”‘’«»]$', re.DOTALL)


def strip_markdown(text: str) -> str:
    """Bỏ ký hiệu markdown, giữ nguyên chữ."""
    out = _MD_FENCE.sub("", text)
    out = _MD_HEADING.sub("", out)
    out = _MD_BULLET.sub("", out)
    out = _MD_LINK.sub(r"\1", out)
    # Chạy hai lượt: ``**đậm _nghiêng_**`` lồng nhau thì lượt đầu mới bóc lớp ngoài.
    for _ in range(2):
        out = _MD_EMPHASIS.sub(r"\2", out)
    return out


def apply_case(text: str, mode: str) -> str:
    if mode == CASE_LOWER:
        return text.lower()
    if mode == CASE_UPPER:
        return text.upper()
    if mode == CASE_TITLE:
        return " ".join(word[:1].upper() + word[1:] for word in text.split(" "))
    if mode == CASE_SENTENCE:
        lowered = text.lower()
        return lowered[:1].upper() + lowered[1:]
    return text


def _cut(text: str, limit: int) -> str:
    """Cắt còn *limit* ký tự, ưu tiên dừng ở khoảng trắng gần nhất."""
    if limit <= 0 or len(text) <= limit:
        return text
    head = text[:limit].rstrip()
    space = head.rfind(" ")
    # Chỉ lùi về khoảng trắng khi nó không cắt mất quá nửa đoạn.
    return (head[:space] if space > limit // 2 else head).rstrip(" ,;:-")


def transform(text: str, params: dict) -> str:
    """Áp dụng mọi ô cấu hình lên MỘT dòng, theo đúng thứ tự người dùng đọc."""
    out = str(text)
    if params.get("strip_markdown"):
        out = strip_markdown(out)

    find = str(params.get("find") or "")
    if find:
        replace = str(params.get("replace") or "")
        flags = re.IGNORECASE if params.get("ignore_case", True) else 0
        if params.get("regex"):
            try:
                out = re.sub(find, replace, out, flags=flags)
            except re.error as exc:
                raise RuntimeError(
                    f"Node Sửa văn bản: biểu thức chính quy sai — {exc}") from exc
        else:
            # Hàm thay thế chứ không phải chuỗi: người dùng gõ "\\1" hay "\\n"
            # trong ô Thay bằng thì đó là chữ thật, không phải mã regex.
            out = re.sub(re.escape(find), lambda _match: replace, out,
                         flags=flags)

    if params.get("unwrap_quotes", True):
        stripped = out.strip()
        match = _WRAPPING_QUOTES.match(stripped)
        if match:
            out = match.group(1)

    if params.get("collapse_spaces", True):
        out = re.sub(r"[ \t]+", " ", out)
        out = re.sub(r"\n{3,}", "\n\n", out)
    out = out.strip()

    out = apply_case(out, str(params.get("case") or CASE_KEEP))
    out = _cut(out, max(0, int(params.get("max_chars") or 0)))

    template = str(params.get("template") or "")
    if template:
        # "{}" là chỗ đặt nội dung. Không có "{}" thì coi như thêm vào đuôi, vì
        # đó gần như chắc chắn là ý người gõ.
        out = template.replace("{}", out) if "{}" in template else out + template
    return out


async def run(ctx) -> list[list[StageOutput]]:
    packets: list[StageOutput] = []
    for packet in ctx.inputs:
        if ctx.is_file_packet(packet):
            packets.append(packet)          # file thật: đi qua nguyên vẹn
            continue
        value = transform(packet.value, ctx.params)
        if value.strip():
            packets.append(StageOutput(value, packet.file))
    return [packets]


SPEC = NodeSpec(
    type="text_edit",
    label="Sửa văn bản",
    category=Category.TRANSFORM,
    order=145,
    hint=(
        "Chạy trên TỪNG dòng đi vào. Khuôn dùng {} làm chỗ đặt nội dung, ví dụ "
        "«cinematic shot, {}, 4k». Gói là file thật thì đi qua nguyên vẹn."
    ),
    params=(
        ("strip_markdown", "Bỏ ký hiệu markdown (**, ##, -, `)", "bool", True,
         None),
        ("find", "Tìm (trống = không thay)", "text", "", None),
        ("replace", "Thay bằng", "text", "", None),
        ("regex", "Tìm bằng biểu thức chính quy", "bool", False, None),
        ("ignore_case", "Không phân biệt hoa/thường", "bool", True, None),
        ("unwrap_quotes", "Bỏ dấu nháy bao quanh cả dòng", "bool", True, None),
        ("collapse_spaces", "Gộp khoảng trắng thừa", "bool", True, None),
        ("case", "Kiểu chữ", "choice", CASE_KEEP,
         [CASE_KEEP, CASE_LOWER, CASE_UPPER, CASE_TITLE, CASE_SENTENCE]),
        ("max_chars", "Cắt còn tối đa mấy ký tự (0 = không cắt)", "int", 0, None),
        ("template", "Khuôn ({} = nội dung)", "text", "", None),
    ),
    accepts=frozenset({DataKind.TEXT, DataKind.TEXT_LIST}),
    produces=DataKind.TEXT_LIST,
    replayable_repair=True,
    template_blank={"find": "", "replace": "", "template": ""},
    run=run,
)
