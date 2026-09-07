"""Hai việc nhờ Groq làm: nghĩ từ khoá tìm kiếm, và viết comment.

Cả hai prompt đều viết theo hướng "chặn cái sai" chứ không chỉ "mô tả cái đúng",
vì model để tự do sẽ luôn trôi về giọng trợ lý: đủ câu, đủ chủ ngữ vị ngữ, mở
đầu bằng lời khen chung chung. Đó đúng là thứ đọc phát biết là bot.
"""
from __future__ import annotations

import random
import re

from .groq_client import GroqClient, GroqError
from .languages import country_name, language_of

# --- từ khoá ---------------------------------------------------------------

KEYWORDS_SYSTEM = (
    "Bạn giả làm MỘT NGƯỜI XEM YouTube bình thường đang gõ vào ô tìm kiếm. "
    "Bạn KHÔNG phải chuyên gia SEO. Trả về đúng một mảng JSON các chuỗi, "
    "không giải thích, không đánh số, không markdown."
)

KEYWORDS_USER = """Kênh YouTube này ở {country}, chủ đề: "{topic}".
Ngôn ngữ tìm kiếm BẮT BUỘC: {language}.

Hãy nghĩ ra {count} cụm từ mà một người xem thật ở nước đó sẽ gõ để tìm video
thuộc chủ đề trên. Yêu cầu:
- Viết HOÀN TOÀN bằng {language} (trừ tên riêng, thương hiệu, mã cổ phiếu).
- Trộn lẫn: cụm ngắn 2-3 chữ, câu hỏi đời thường, và cụm dài kiểu tò mò.
- Có cả cụm chung chung lẫn cụm cụ thể; đừng cụm nào cũng cùng một khuôn.
- KHÔNG thêm "youtube", "video", "2026", "mới nhất" vào mọi cụm.
- KHÔNG dùng dấu ngoặc kép hay ký tự đặc biệt bên trong mỗi cụm.

Chỉ trả mảng JSON, ví dụ: ["...", "...", "..."]"""


def clean_keyword_rows(rows) -> list[str]:
    """Lọc danh sách thô của model thành từ khoá dùng được, giữ nguyên thứ tự."""
    out: list[str] = []
    seen: set[str] = set()
    for row in rows or ():
        text = re.sub(r"\s+", " ", str(row or "")).strip(" \"'“”·-")
        if len(text) < 2 or len(text) > 90:
            continue
        if text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append(text)
    return out


async def generate_keywords(groq: GroqClient, *, topic: str, country: str,
                            language: str = "", count: int = 12) -> list[str]:
    """Danh sách cụm từ tìm kiếm, viết bằng đúng tiếng của nước được gán."""
    payload = await groq.chat_json(
        KEYWORDS_SYSTEM,
        KEYWORDS_USER.format(
            country=country_name(country), topic=str(topic or "").strip() or "chủ đề chung",
            language=language.strip() or language_of(country), count=int(count)),
        temperature=1.0,
    )
    rows = payload if isinstance(payload, list) else payload.get("keywords", [])
    out = clean_keyword_rows(rows)
    if not out:
        raise GroqError("Groq không sinh được từ khoá nào dùng được.")
    random.shuffle(out)
    return out


# --- từ khoá cho NHIỀU kênh trong MỘT lượt gọi -----------------------------
#
# Năm kênh nuôi song song từng là năm lượt gọi Groq gần như cùng lúc, mỗi lượt
# một prompt gần giống nhau. Đó là năm lần ăn rate-limit và năm lần chờ, đổi lại
# đúng thứ mà một lượt gọi làm được. Gộp lại thì phải giữ được điều kiện quan
# trọng nhất: MỖI kênh có nước/chủ đề/ngôn ngữ riêng, và từ khoá của kênh này
# tuyệt đối không được viết bằng tiếng của kênh kia.

KEYWORDS_BATCH_SYSTEM = (
    "Bạn giả làm NHIỀU NGƯỜI XEM YouTube khác nhau, mỗi người ở một nước và chỉ "
    "gõ bằng tiếng của nước mình. Bạn KHÔNG phải chuyên gia SEO. Trả về đúng "
    "MỘT JSON object, không giải thích, không markdown."
)

KEYWORDS_BATCH_USER = """Dưới đây là {n} kênh YouTube KHÁC NHAU. Mỗi kênh có
người xem riêng, nước riêng và ngôn ngữ riêng.

{blocks}
Với MỖI kênh, nghĩ ra {count} cụm từ mà một người xem thật ở nước đó sẽ gõ vào ô
tìm kiếm để tìm video thuộc chủ đề của KÊNH ĐÓ. Yêu cầu cho từng cụm:
- Viết HOÀN TOÀN bằng đúng ngôn ngữ ghi ở kênh đó (trừ tên riêng, thương hiệu,
  mã cổ phiếu). Không được dùng ngôn ngữ của kênh khác trong danh sách.
- Trộn lẫn: cụm ngắn 2-3 chữ, câu hỏi đời thường, và cụm dài kiểu tò mò.
- Có cả cụm chung chung lẫn cụm cụ thể; đừng cụm nào cũng cùng một khuôn.
- KHÔNG thêm "youtube", "video", "2026", "mới nhất" vào mọi cụm.
- KHÔNG dùng dấu ngoặc kép hay ký tự đặc biệt bên trong mỗi cụm.
- Các kênh khác nhau thì danh sách phải khác nhau, kể cả khi trùng chủ đề.

Chỉ trả một JSON object, khoá là SỐ THỨ TỰ kênh ở trên dạng chuỗi, giá trị là
mảng các cụm từ. Ví dụ đúng khuôn: {{"1": ["...", "..."], "2": ["...", "..."]}}
Phải có đủ cả {n} khoá."""


async def generate_keywords_batch(
        groq: GroqClient, channels: list[dict], *, count: int = 12,
        ) -> dict[str, list[str]]:
    """Sinh từ khoá cho nhiều kênh bằng MỘT lời gọi Groq.

    ``channels``: mỗi phần tử là ``{"id", "topic", "country", "language"}``.
    Trả về ``{channel_id: [từ khoá...]}`` và chỉ chứa những kênh model thực sự
    trả lời được — kênh vắng mặt là chuyện bình thường, bên gọi cứ để nó dùng
    đường sinh lẻ như cũ chứ đừng bịa từ khoá của kênh khác cho nó.

    ``max_tokens`` phải nới theo số kênh: mặc định 512 chỉ đủ cho một kênh, và
    một câu trả lời bị cắt giữa chừng thì hỏng JSON của cả lô.
    """
    rows = list(channels or ())
    if not rows:
        return {}
    lines = []
    for index, channel in enumerate(rows, 1):
        country = str(channel.get("country") or "US")
        language = str(channel.get("language") or "").strip() or language_of(country)
        topic = str(channel.get("topic") or "").strip() or "chủ đề chung"
        lines.append(
            f"[KÊNH {index}]\n"
            f"- Nước: {country_name(country)}\n"
            f"- Chủ đề: {topic}\n"
            f"- Ngôn ngữ BẮT BUỘC của từ khoá kênh này: {language}\n")

    payload = await groq.chat_json(
        KEYWORDS_BATCH_SYSTEM,
        KEYWORDS_BATCH_USER.format(
            n=len(rows), count=int(count), blocks="\n".join(lines)),
        temperature=1.0,
        max_tokens=min(8000, max(768, 220 + 45 * int(count) * len(rows))),
    )
    if not isinstance(payload, dict):
        raise GroqError("Groq trả về sai khuôn cho lô từ khoá nhiều kênh.")

    out: dict[str, list[str]] = {}
    for index, channel in enumerate(rows, 1):
        raw = payload.get(str(index))
        if raw is None:
            raw = payload.get(index)
        if not isinstance(raw, list):
            continue
        words = clean_keyword_rows(raw)
        if not words:
            continue
        random.shuffle(words)
        out[str(channel.get("id") or index)] = words
    if not out:
        raise GroqError("Groq không sinh được từ khoá nào dùng được cho cả lô.")
    return out


# --- comment ---------------------------------------------------------------
#
# Neo vào TIÊU ĐỀ, không phải phụ đề. Xem lịch sử: đường phụ đề đã bị YouTube
# khoá (timedtext trả 200 + body rỗng vì thiếu pot token), nên mọi cơ chế bám
# mốc thời gian đã bỏ hẳn — bịa "11:02 nói khá đúng" khi không biết phút đó nói
# gì là lộ ngay, mà cũng chẳng còn cách nào biết.

COMMENT_SYSTEM = (
    "Bạn là một người xem YouTube thật, tuổi khoảng 18-27, vừa xem xong và thả "
    "một comment nhanh trên điện thoại. Bạn KHÔNG phải trợ lý AI và không bao "
    "giờ nghe như một bài đánh giá. Chỉ trả về ĐÚNG nội dung comment, không "
    "ngoặc kép, không giải thích, không đưa nhiều phương án."
)

COMMENT_USER = """Video vừa xem:
- Tiêu đề: {title}
- Kênh: {channel}
{context_block}
NGÔN NGỮ BẮT BUỘC CỦA COMMENT: {language}.
Chỉ dẫn phía trên viết bằng tiếng Việt, nhưng comment TUYỆT ĐỐI KHÔNG được viết
bằng tiếng Việt trừ khi {language} chính là tiếng Việt.

Viết ĐÚNG 1 câu khen dựa trên TIÊU ĐỀ ở trên, bằng {language}, theo các luật:
- Bám vào một ý CỤ THỂ trong tiêu đề, đừng khen chung chung kiểu "hay quá".
- NGẮN: {length}. Một câu thôi.
- Giọng đời thường, vui, thân thiện, kiểu Gen Z: {slang}. Thiếu chủ ngữ, nói
  lửng, thiếu dấu chấm cuối đều được — viết như người đang gõ vội.
- KHÔNG dùng emoji, icon, kaomoji hay bất kỳ ký hiệu mặt cười nào.
- CẤM: "Video rất hay", "Cảm ơn bạn đã chia sẻ", "Rất hữu ích", "Chúc kênh phát
  triển", hashtag, link, chào hỏi mở đầu, xưng "mình là AI", chấm than dồn dập.
- Không viết hoa toàn bộ, không xuống dòng.

Chỉ in ra đúng câu comment đó, bằng {language}."""

_LENGTHS = [
    "dưới 8 chữ", "khoảng 8-14 chữ", "khoảng 10-18 chữ", "khoảng 12-20 chữ",
]
# Xoay vòng mức viết tắt: comment nào cũng đầy tiếng lóng thì lại thành một
# khuôn khác, y như comment nào cũng đủ chủ ngữ vị ngữ.
_SLANG = [
    "có thể viết tắt một hai chữ",
    "dùng vài từ lóng đời thường",
    "viết bình thường, chỉ hơi thoải mái một chút",
    "viết tắt thoải mái như nhắn tin",
]


def _context_block(context: dict | None) -> str:
    """Mô tả video + vài comment top — chỉ để BẮT TONE, không phải chỗ bám chính.

    Câu khen neo vào tiêu đề. Mấy dòng này thêm vào cho model biết kênh đó đang
    nói chuyện kiểu gì; thiếu chúng cũng không sao.
    """
    data = context or {}
    parts = []
    description = str(data.get("description") or "").strip()
    if description:
        parts.append(f"- Mô tả (tham khảo thêm): {description[:400]}")
    comments = [str(c).strip() for c in (data.get("comments") or []) if str(c).strip()]
    if comments:
        joined = " // ".join(c[:100] for c in comments[:4])
        parts.append(f"- Vài comment người khác đã để lại (chỉ để bắt tone, "
                     f"ĐỪNG chép lại): {joined[:500]}")
    return ("\n".join(parts) + "\n") if parts else ""


async def generate_comment(groq: GroqClient, *, title: str, channel: str,
                           language: str, hl: str = "",
                           context: dict | None = None) -> str:
    """Một câu khen ngắn dựa trên tiêu đề video.

    ``hl`` là mã ngôn ngữ để SOI LẠI kết quả (xem ``check_language``). Bỏ trống
    thì không soi — dùng khi ngôn ngữ do người dùng gõ tay và không đoán ra mã.
    """
    if not str(title or "").strip():
        raise GroqError("Không đọc được tiêu đề video -> bỏ lượt comment.")
    text = await groq.chat(
        COMMENT_SYSTEM,
        COMMENT_USER.format(
            title=str(title)[:200],
            channel=str(channel or "")[:80] or "(không rõ)",
            context_block=_context_block(context),
            language=language,
            length=random.choice(_LENGTHS),
            slang=random.choice(_SLANG),
        ),
        temperature=1.05,
        max_tokens=160,
    )
    comment = clean_comment(text)
    check_language(comment, hl)
    return comment


# --- soi ngôn ngữ ----------------------------------------------------------
# Quan sát thật 2026-08-15 (5 model mặc định, kênh Đan Mạch): model nhỏ thỉnh
# thoảng bỏ qua luật ngôn ngữ và trả lời bằng TIẾNG VIỆT — tức tiếng của prompt.
# Một comment tiếng Việt dưới video Đan Mạch chính là kiểu lệch mà cả tính năng
# này sinh ra để tránh, nên phải soi lại trước khi đăng chứ không tin lời dặn.
_SCRIPT_RANGES = {
    "hangul": ((0x1100, 0x11FF), (0x3130, 0x318F), (0xAC00, 0xD7AF)),
    "kana": ((0x3040, 0x30FF),),
    "han": ((0x3400, 0x4DBF), (0x4E00, 0x9FFF)),
    "cyrillic": ((0x0400, 0x04FF),),
    "greek": ((0x0370, 0x03FF),),
    "thai": ((0x0E00, 0x0E7F),),
    "arabic": ((0x0600, 0x06FF),),
    "hebrew": ((0x0590, 0x05FF),),
    "devanagari": ((0x0900, 0x097F),),
}
_HL_SCRIPTS = {
    "ko": ("hangul",), "ja": ("kana", "han"),
    "zh-Hans": ("han",), "zh-Hant": ("han",),
    "ru": ("cyrillic",), "uk": ("cyrillic",), "el": ("greek",),
    "th": ("thai",), "ar": ("arabic",), "he": ("hebrew",), "hi": ("devanagari",),
}
# Ký tự CHỈ tiếng Việt mới có (ơ ư đ ă + toàn bộ khối dấu U+1EA0–U+1EF9).
_VIETNAMESE_ONLY = re.compile(r"[ăâđêôơưĂÂĐÊÔƠƯẠ-ỹ]")


def _script_of(char: str) -> str:
    point = ord(char)
    for name, ranges in _SCRIPT_RANGES.items():
        if any(low <= point <= high for low, high in ranges):
            return name
    return "latin" if char.isalpha() else ""


def check_language(text: str, hl: str) -> None:
    """Ném GroqError nếu comment rõ ràng KHÔNG viết bằng thứ tiếng đã yêu cầu.

    ``hl`` rỗng = không biết chuẩn nào mà soi (người dùng gõ tay một tên ngôn
    ngữ lạ) -> cho qua. Thà lọt một comment còn hơn vứt sạch comment đúng vì
    soi nhầm chuẩn.
    """
    code = str(hl or "").strip()
    if not code:
        return
    letters = [c for c in str(text or "") if _script_of(c)]
    if not letters:
        return

    wanted = _HL_SCRIPTS.get(code)
    if wanted:
        share = sum(1 for c in letters if _script_of(c) in wanted) / len(letters)
        if share < 0.3:
            raise GroqError(
                f"Comment không viết bằng chữ {'/'.join(wanted)} như yêu cầu "
                f"({share:.0%}): {text[:60]}")
        return

    # Đích là chữ Latin: chặn cả chữ ngoài Latin lẫn rò rỉ sang tiếng Việt.
    foreign = sum(1 for c in letters if _script_of(c) != "latin") / len(letters)
    if foreign > 0.2:
        raise GroqError(f"Comment lẫn chữ ngoài Latin: {text[:60]}")
    if code != "vi" and _VIETNAMESE_ONLY.search(text):
        raise GroqError(
            f"Model trả lời bằng tiếng Việt thay vì thứ tiếng của kênh: {text[:60]}")


_BANNED = re.compile(
    r"video (rất|khá) hay|cảm ơn bạn đã chia sẻ|rất hữu ích|chúc kênh|"
    r"thanks for sharing|great video|as an ai|với tư cách",
    re.I)

# Emoji bị CẤM hẳn theo yêu cầu. Dặn trong prompt là chưa đủ: model vẫn thả
# emoji ở một phần đáng kể số lượt (quan sát thật khi luật cũ cho phép 1 cái),
# nên phải cắt ở khâu dọn. Cắt chứ không bỏ lượt: câu chữ vẫn dùng tốt, chỉ
# thừa cái icon ở cuối.
_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF"
    "\U0000FE00-\U0000FE0F\U00002190-\U000021FF\U00002B00-\U00002BFF"
    "\U0000200D\U0000FE0F\U00002122\U000000A9\U000000AE]")
# Kaomoji kiểu (^_^) / (T_T) — không nằm trong dải emoji nhưng vẫn là mặt cười.
_KAOMOJI_RE = re.compile(r"[（(][^()（）]{0,12}[_^;ω´`ﾟTvVoO°][^()（）]{0,12}[)）]")


def clean_comment(raw: str) -> str:
    """Dọn phần thừa của model: ngoặc kép bao ngoài, nhãn, xuống dòng, hashtag.

    Nhiều model trả về ``Comment: "…"`` hoặc kèm một câu dẫn. Dán nguyên si lên
    YouTube thì lộ ngay, nên khâu dọn này không phải làm cho đẹp.
    """
    text = str(raw or "").strip()
    text = re.sub(r"^(comment|bình luận|câu trả lời)\s*[:\-]\s*", "", text, flags=re.I)
    text = text.split("\n")[0].strip()
    text = re.sub(r"#\w+", "", text)                       # bỏ hashtag
    text = re.sub(r"https?://\S+", "", text)               # bỏ link
    # Emoji phải cắt TRƯỚC khi gỡ ngoặc kép: model hay trả `"…câu…" 🔥`, mà lúc
    # đó ký tự cuối là emoji nên phép gỡ ngoặc không nhận ra cặp ngoặc bao ngoài
    # và để nguyên dấu " lên comment.
    text = _KAOMOJI_RE.sub("", text)
    text = _EMOJI_RE.sub("", text).strip()
    if len(text) >= 2 and text[0] in "\"'“‘" and text[-1] in "\"'”’":
        text = text[1:-1].strip()
    text = re.sub(r"[ \t]+", " ", text).strip(" -–—")
    if _BANNED.search(text):
        raise GroqError(f"Comment rơi vào khuôn máy móc, bỏ lượt này: {text[:60]}")
    if not 2 <= len(text) <= 220:
        raise GroqError(f"Comment dài/ngắn bất thường ({len(text)} ký tự), bỏ lượt.")
    return text
