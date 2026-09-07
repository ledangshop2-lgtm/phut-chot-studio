"""Google Flow qua API nội bộ của labs.google — KHÔNG dùng công cụ Batch Media Master.

Đường DOM (``flow.py``) lái công cụ "Batch Media Master": mở dự án, dò iframe,
nạp danh sách prompt, bấm Bắt đầu, rồi hứng sự kiện download của Chrome. Mỗi
bước đều bám vào giao diện Flow, mà Flow đổi giao diện liên tục.

Module này làm đúng công việc đó bằng chính những lời gọi mạng mà trang Flow tự
phát ra (cơ chế học từ tiện ích AutoVeo3):

1. ``GET labs.google/fx/api/auth/session`` -> Bearer ``ya29.*``
2. ``grecaptcha.enterprise.execute(siteKey, {action})`` ngay trên trang -> token
3. ``POST aisandbox-pa.googleapis.com/v1/video:batchAsyncGenerateVideo*``
4. ``POST .../v1/video:batchCheckAsyncVideoGenerationStatus`` tới khi xong
5. ``GET labs.google/fx/api/trpc/media.getMediaUrlRedirect?name=...`` -> URL GCS

Vẫn cần một profile GPM đã đăng nhập với một tab labs.google mở sẵn: cookie
phiên và ``grecaptcha`` chỉ tồn tại trong đó. Thứ biến mất là toàn bộ thao tác
giao diện — cùng với giới hạn 5 job/công cụ và cảnh nhiều profile cùng tải về
``1.mp4`` rồi phải đổi tên.

Chữ ký ``__init__``/``run`` giữ y hệt ``FlowBatchMediaDriver`` để executor đổi
driver bằng một cờ cấu hình, còn ``flow.py`` nằm nguyên làm đường lùi cho ngày
Google đổi payload.

Vài helper nhỏ (``_flow_step_delay``, ``_normalize_url``, ``_goto``) được chép
lại thay vì import từ ``flow.py``: hai module cố ý độc lập với nhau, và các test
sẵn có vá thẳng vào ``app.automation.platforms.flow.random`` nên việc dời hàm đi
sẽ làm hỏng chúng.
"""
from __future__ import annotations

import asyncio
import base64
import datetime
import json
import mimetypes
import pathlib
import random
import re
import time
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any, Awaitable

from app.core import media_guard
from app.media import watermark
from app.automation.platforms.flow import MAX_CHARACTERS, FlowSetupTimeout

__all__ = [
    "FlowApiDriver", "FlowApiError", "FlowModelKeyMissing",
    "DEFAULT_VIDEO_MODEL_KEYS", "DEFAULT_VIDEO_MODEL_KEYS_PORTRAIT",
    "DEFAULT_IMAGE_MODEL_KEYS", "DEFAULT_VIDEO_MODEL_KEYS_I2V",
    "DEFAULT_VIDEO_MODEL_KEYS_R2V", "MAX_CHARACTERS", "MAX_REFERENCE_IMAGES",
    "is_permanent_failure",
    "is_not_found_failure",
    "is_model_access_failure",
    "error_reason",
    "characters_named_in",
]

LABS_ORIGIN = "https://labs.google"
SESSION_URL = f"{LABS_ORIGIN}/fx/api/auth/session"
CREATE_PROJECT_URL = f"{LABS_ORIGIN}/fx/api/trpc/project.createProject"
MEDIA_URL_REDIRECT = f"{LABS_ORIGIN}/fx/api/trpc/media.getMediaUrlRedirect"

SANDBOX = "https://aisandbox-pa.googleapis.com"
UPLOAD_IMAGE_URL = f"{SANDBOX}/v1/flow/uploadImage"
T2V_URL = f"{SANDBOX}/v1/video:batchAsyncGenerateVideoText"
START_IMAGE_URL = f"{SANDBOX}/v1/video:batchAsyncGenerateVideoStartImage"
REFERENCE_IMAGES_URL = f"{SANDBOX}/v1/video:batchAsyncGenerateVideoReferenceImages"
CHECK_STATUS_URL = f"{SANDBOX}/v1/video:batchCheckAsyncVideoGenerationStatus"


def banana_generate_url(project_id: str) -> str:
    return f"{SANDBOX}/v1/projects/{project_id}/flowMedia:batchGenerateImages"


# Flow gắn mọi lời gọi với "tool" đang mở. PINHOLE là tool Flow video.
FLOW_TOOL = "PINHOLE"

PAYGATE_TIER = "PAYGATE_TIER_TWO"

# Lý do hỏng mà thử lại chắc chắn vẫn hỏng: bộ lọc nội dung của Google đọc chính
# CHỮ trong prompt, nên cùng một prompt thì profile nào, IP nào cũng bị từ chối y
# hệt. ``PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED`` (prompt nhắc tên người
# thật) và ``PUBLIC_ERROR_DANGER_FILTER`` là hai cái hay gặp nhất.
#
# Phân biệt với ``PUBLIC_ERROR_UNUSUAL_ACTIVITY``: cái đó là Google nghi IP, đổi
# IP xong chạy lại được — KHÔNG được xếp vào đây, nếu không mình vứt oan cả lô
# chỉ vì một lượt bị nghi.
PERMANENT_FAILURE_RE = re.compile(
    r"(?:_FILTER(?:ED|_FAILED)?\b|PROMINENT_PEOPLE|POLICY_VIOLATION|VIOLATES_POLICY)",
    re.I)
NOT_FOUND_FAILURE_RE = re.compile(
    r"(?:\bHTTP\s*404\b|\b404\b|(?:^|_)NOT_FOUND(?:$|_))", re.I)

# Khoá model không nằm trong gói của tài khoản. KHÔNG phải lỗi nội dung prompt,
# cũng không phải lỗi IP: Google tách khoá theo ``serviceTier`` và trả về
# ``creditMapping[tier] = "UNAVAILABLE"`` cho khoá thuộc tier khác. Thử lại, đổi
# IP hay nhờ GPT viết lại prompt đều vô ích — sai nằm ở BẢNG KHOÁ, và sai y hệt
# nhau cho cả 150 prompt. Tách riêng để ``is_permanent_failure`` không gộp nó
# vào nhóm "bộ lọc nội dung" rồi báo nhầm là prompt bẩn.
MODEL_ACCESS_FAILURE_RE = re.compile(
    r"MODEL_ACCESS_DENIED|MODEL_NOT_AVAILABLE|MODEL_UNAVAILABLE", re.I)

# Mọi lời từ chối của Flow đều mang mã ``PUBLIC_ERROR_*`` — cùng bộ mã mà giao
# diện Flow hiện cho người dùng. Đa số nói về CHỮ trong prompt, trừ mấy mã dưới
# đây nói về IP/hạ tầng/quota: những cái đó thử lại được, viết lại prompt không
# chữa được gì. Danh sách chặn cụ thể an toàn hơn danh sách cho phép ở đây: mã
# lọc nội dung Google thêm mới lúc nào cũng được, và đoán sai theo hướng "gửi
# sang GPT viết lại" chỉ tốn một lượt GPT, còn đoán sai theo hướng ngược lại thì
# đốt sạch lượt thử rồi bỏ prompt.
PUBLIC_ERROR_RETRYABLE_RE = re.compile(
    r"UNUSUAL_ACTIVITY|QUOTA|RATE_LIMIT|EXHAUSTED|UNAVAILABLE|INTERNAL"
    r"|TIMEOUT|BACKEND|OVERLOAD|UNAUTH|EXPIRED|PERMISSION", re.I)
PUBLIC_ERROR_RE = re.compile(r"PUBLIC_ERROR_[A-Z0-9_]+")
ERROR_REASON_RE = re.compile(r'"reason"\s*:\s*"([A-Za-z0-9_]+)"')


def error_reason(body: str) -> str:
    """Mã lỗi thật của Google, moi từ ``error.details[].reason``.

    ``error.message`` của một lỗi 400 luôn là câu vô nghĩa "Request contains an
    invalid argument."; thứ nói được nguyên nhân nằm ở ``ErrorInfo.reason`` —
    ``PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED``, ``PUBLIC_ERROR_DANGER_FILTER``…

    Nhánh VIDEO đọc được mã này miễn phí: nó hỏi trạng thái theo vòng nên mã về
    trong ``mediaStatus.error`` và ``_entry_error`` trả ra một chuỗi ngắn. Nhánh
    ẢNH là lời gọi ĐỒNG BỘ — không có vòng hỏi trạng thái nào cả, bộ lọc trả
    thẳng HTTP 400 và mã chỉ xuất hiện đúng một lần, ở cuối body của chính lời
    gọi hỏng. Mà body đó bị cắt còn 280 ký tự khi dựng thông báo lỗi, rồi cắt
    tiếp còn 220 lúc ghi log — ``reason`` nằm sau mốc đó nên không bao giờ lọt
    vào chuỗi đem đi phân loại. Vì thế phải đọc từ ``FlowApiError.body`` (bản
    còn nguyên) chứ không phải từ ``str(exc)``.
    """
    text = str(body or "")
    if not text:
        return ""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            for detail in (error.get("details") or ()):
                if isinstance(detail, dict) and detail.get("reason"):
                    return str(detail["reason"])
    match = ERROR_REASON_RE.search(text)
    return match.group(1) if match else ""


def is_permanent_failure(reason: str) -> bool:
    """Lý do này có thử lại bao nhiêu lần cũng vô ích?"""
    text = str(reason or "")
    if PERMANENT_FAILURE_RE.search(text):
        return True
    code = PUBLIC_ERROR_RE.search(text)
    return bool(code and not PUBLIC_ERROR_RETRYABLE_RE.search(code.group(0)))


def is_not_found_failure(reason: str = "", *, status: int = 0) -> bool:
    """404 phải vào hàng lỗi ngay, không tải/gửi/chuyển profile lại."""
    return int(status or 0) == 404 or bool(
        NOT_FOUND_FAILURE_RE.search(str(reason or "")))


def is_model_access_failure(reason: str) -> bool:
    """Gói tài khoản chưa mở khoá model này -> sai cấu hình, không phải prompt."""
    return bool(MODEL_ACCESS_FAILURE_RE.search(str(reason or "")))


# ── Sức khoẻ của phiên labs.google ─────────────────────────────────────────
#
# Phản hồi của ``/fx/api/auth/session`` mang sẵn hạn dùng (``expires``) và cả
# lỗi làm mới của NextAuth (``error``). Một token ĐÃ HẾT HẠN vẫn là một chuỗi
# ``ya29.*`` trông y hệt token tốt, nên nếu chỉ hỏi "có access_token không" thì
# driver đi tiếp với token chết, rồi mới ăn 401 ở ``project.createProject``:
# ba vòng thử lại vô ích, và một thông báo khiến người đọc quay ra nghi Google
# đổi API. Thấy đúng ngày 07/09/2026 trên profile "Flow" — phiên trả về
# ``{"access_token": "ya29…", "error": …, "expires": "<đã qua>"}``.
#
# Vài giây trượt đồng hồ giữa máy này và Google là chuyện thường; ``SESSION_SKEW_S``
# coi phiên sắp hết hạn cũng là hỏng, thà báo sớm còn hơn chết giữa lô.
SESSION_SKEW_S = 60.0


def session_problem(data: Any) -> str:
    """Lý do phiên labs.google không dùng được; chuỗi rỗng nghĩa là phiên tốt.

    Cả hai dấu hiệu đều là kết luận CHẮC CHẮN, không phải phỏng đoán: hết hạn
    thì Google từ chối, còn ``error`` chỉ xuất hiện khi NextAuth đã thử làm mới
    token và thất bại. Vì thế nơi gọi được phép dừng ngay thay vì thử lại.
    """
    if not isinstance(data, dict):
        return ""
    raw = str(data.get("expires") or "").strip()
    when: datetime.datetime | None = None
    if raw:
        try:
            when = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            when = None
        else:
            if when.tzinfo is None:
                when = when.replace(tzinfo=datetime.timezone.utc)
    error = str(data.get("error") or "").strip()
    if when is not None:
        now = datetime.datetime.now(datetime.timezone.utc)
        if when <= now + datetime.timedelta(seconds=SESSION_SKEW_S):
            stamp = when.astimezone().strftime("%d/%m %H:%M")
            return (f"phiên hết hạn lúc {stamp} và labs.google không làm mới "
                    "được nữa" + (f" ({error})" if error else ""))
    if error:
        return f"labs.google báo lỗi phiên: {error}"
    return ""


def session_deadline(data: Any) -> float:
    """``expires`` đổi sang số giây còn lại; 0.0 khi phiên không nói hạn."""
    if not isinstance(data, dict):
        return 0.0
    raw = str(data.get("expires") or "").strip()
    if not raw:
        return 0.0
    try:
        when = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    now = datetime.datetime.now(datetime.timezone.utc)
    return max(0.0, (when - now).total_seconds())


# ── Lọc nhân vật theo tên có mặt trong prompt ───────────────────────────────
#
# Ảnh nhân vật được gán cho CẢ NODE, còn prompt thì mỗi câu một cảnh: câu này
# chỉ có A, câu kia có A và B. Gửi kèm cả ba ảnh cho một prompt chỉ nói về A là
# đưa cho Flow hai khuôn mặt nó không được yêu cầu vẽ — và nó vẫn nhét vào
# khung hình. Nên ngay trước lúc gửi, mỗi prompt chỉ nhận những ảnh mà prompt
# đó có GỌI TÊN.
_NAME_PATTERNS: dict[str, re.Pattern[str]] = {}


def _name_pattern(name: str) -> re.Pattern[str]:
    r"""Regex tìm tên nhân vật trong prompt, không phân biệt hoa thường.

    Chặn hai đầu bằng ``(?<!\w)`` / ``(?!\w)`` chứ không dùng ``\b`` trần:
    ``\b`` đổi nghĩa theo ký tự đứng cạnh nó, nên với tên mở đầu bằng dấu
    (``[A]``, ``"Bé Na"``) nó nằm sai phía và không khớp gì cả. Hai lookaround
    này chỉ chặn khi đầu đó thật sự là chữ-số: nhờ vậy tên ``A`` không ăn nhầm
    chữ ``Anh``, mà ``[A]`` vẫn tìm ra. ``\w`` của Python bao cả chữ có dấu nên
    ``Ánh`` cũng được chặn đúng.
    """
    pattern = _NAME_PATTERNS.get(name)
    if pattern is None:
        head = r"(?<!\w)" if name[:1].isalnum() or name[:1] == "_" else ""
        tail = r"(?!\w)" if name[-1:].isalnum() or name[-1:] == "_" else ""
        pattern = re.compile(head + re.escape(name) + tail, re.IGNORECASE)
        _NAME_PATTERNS[name] = pattern
    return pattern


def characters_named_in(prompt: str, characters: list[tuple[str, str]],
                        ) -> list[tuple[str, str]]:
    """Lọc ``[(tên, mediaId)]`` còn lại những nhân vật mà ``prompt`` gọi tên.

    Nhân vật KHÔNG có tên thì luôn được giữ: không có gì để đối chiếu, im lặng
    bỏ đi thì thành ra vứt mất ảnh người dùng đã gán mà không nói lý do.
    """
    text = str(prompt or "")
    kept: list[tuple[str, str]] = []
    for name, media_id in characters:
        label = str(name or "").strip()
        if not label or _name_pattern(label).search(text):
            kept.append((name, media_id))
    return kept

# Bao nhiêu media được tải cùng lúc trên một profile. Playwright trả cả file về
# dưới dạng bytes trong bộ nhớ, nên con số này là trần RAM chứ không phải trần
# băng thông: 6 clip Veo cùng lúc đã là cỡ trăm MB.
MAX_PARALLEL_DOWNLOADS = 6

VIDEO_ASPECT = {
    "16:9": "VIDEO_ASPECT_RATIO_LANDSCAPE",
    "9:16": "VIDEO_ASPECT_RATIO_PORTRAIT",
    "1:1": "VIDEO_ASPECT_RATIO_SQUARE",
}
IMAGE_ASPECT = {
    "16:9": "IMAGE_ASPECT_RATIO_LANDSCAPE",
    "9:16": "IMAGE_ASPECT_RATIO_PORTRAIT",
    "1:1": "IMAGE_ASPECT_RATIO_SQUARE",
    "4:3": "IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_THREE",
    "3:4": "IMAGE_ASPECT_RATIO_PORTRAIT_THREE_FOUR",
}

# ``videoModelKey`` thật của từng model trong node.
#
# Nguồn: chính trang Flow tự tải danh mục model về khi mở một dự án —
# ``GET labs.google/fx/api/trpc/flow.projectInitialData`` -> ``modelConfig``,
# gồm ``videoModelFamilies`` / ``imageModelFamilies``, mỗi họ có ``displayName``
# đúng bằng nhãn hiện trong giao diện và danh sách ``usages[].key``. Đọc ngày
# 22/08/2026 trên tài khoản thật (PAYGATE_TIER_TWO). Đó là bảng của server, KHÔNG
# phải chuỗi mò trong bundle: khoá nào đứng đây là khoá trang thật sẽ gửi.
#
# Mỗi họ có nhiều khoá theo kiểu đầu vào (t2v/i2v/r2v/extend) và theo độ dài
# clip; node chỉ gửi prompt chữ nên lấy khoá ``t2v`` 8 giây của họ đó.
DEFAULT_VIDEO_MODEL_KEYS: dict[str, str] = {
    # Khoá này còn được xác minh thêm một mức nữa: đã chạy thật đầu-cuối và ra
    # file MP4 (22/08/2026), nên giữ nguyên chứ không đổi sang ``veo_3_1_t2v_lite``
    # của họ "Veo 3.1 - Lite". Hai họ khác nhau ở mức ưu tiên hàng đợi.
    "Veo 3.1 - Lite": "veo_3_1_t2v_lite_low_priority",
    "Veo 3.1 - Fast": "veo_3_1_t2v_fast_ultra",
    "Veo 3.1 - Quality": "veo_3_1_t2v",
    # "Omni Flash" là model VIDEO (họ ``abra``), không phải model ảnh: danh mục
    # xếp nó trong ``videoModelFamilies`` và chuỗi giới thiệu trong bundle gọi nó
    # là "mô hình video mới nhất". Trước đây nó nằm nhầm ở bảng ảnh nên mọi prompt
    # chọn Omni Flash sẽ bay vào ``flowMedia:batchGenerateImages`` — sai endpoint.
    "Omni Flash": "abra_t2v_8s",
}
# ── Khoá theo KIỂU ĐẦU VÀO ──────────────────────────────────────────────────
#
# Kiểm chứng 24/08/2026 bằng chính ``flow.projectInitialData -> modelConfig`` của
# tài khoản thật (mở một dự án, đọc lưu lượng, không tốn quota). Mỗi họ model có
# ba nhánh khoá riêng, và ``maxImageInputs`` nói thẳng nhánh nào nhận được ảnh:
#
#   t2v  requirements=[TEXT]                          maxImageInputs = 0
#   i2v  requirements=[TEXT, START_IMAGE]             ảnh = KHUNG HÌNH ĐẦU
#   r2v  requirements=[TEXT, REFERENCES]              maxImageInputs = 3
#                                                      inputSpec.maxCharacters = 3
#
# Trước đây node gửi khoá ``t2v`` kèm ``startImage``/``referenceImages`` — tức là
# đưa ảnh cho một khoá khai báo KHÔNG nhận ảnh nào. Đó là lý do bảng dưới đây
# tồn tại.
DEFAULT_VIDEO_MODEL_KEYS_I2V: dict[str, str] = {
    "Veo 3.1 - Lite": "veo_3_1_i2v_lite_low_priority",
    "Veo 3.1 - Fast": "veo_3_1_i2v_s_fast_ultra",
    "Veo 3.1 - Quality": "veo_3_1_i2v_s",
    "Omni Flash": "abra_i2v_8s",
}
DEFAULT_VIDEO_MODEL_KEYS_I2V_PORTRAIT: dict[str, str] = {
    "Veo 3.1 - Fast": "veo_3_1_i2v_s_fast_portrait_ultra",
    "Veo 3.1 - Quality": "veo_3_1_i2v_s_portrait",
}
# "Veo 3.1 - Quality" KHÔNG có nhánh r2v trong danh mục: họ ``veo_3_1_quality``
# chỉ có t2v/i2v/extend. Vắng mặt ở đây là cố ý, và ``_resolve_model`` phải nói
# thẳng điều đó thay vì lặng lẽ gửi khoá sai.
DEFAULT_VIDEO_MODEL_KEYS_R2V: dict[str, str] = {
    "Veo 3.1 - Lite": "veo_3_1_r2v_lite_low_priority",
    "Veo 3.1 - Fast": "veo_3_1_r2v_fast_landscape_ultra",
    "Omni Flash": "abra_r2v_8s",
}
DEFAULT_VIDEO_MODEL_KEYS_R2V_PORTRAIT: dict[str, str] = {
    "Veo 3.1 - Fast": "veo_3_1_r2v_fast_portrait_ultra",
}

# Trần ảnh nhân vật của nhánh r2v, đọc từ ``inputSpec.maxCharacters`` và
# ``maxImageInputs`` (Veo: 3/3, Omni Flash: 3 nhân vật / 7 ảnh). Lấy con số nhỏ
# nhất dùng chung cho mọi model video.
MAX_REFERENCE_IMAGES = 3

# Veo 3.1 Fast/Quality tách khoá theo khung hình: ``supportedAspectRatios`` của
# ``veo_3_1_t2v_fast_ultra`` chỉ có LANDSCAPE, khung dọc là một khoá riêng. Gửi khoá
# landscape kèm ``VIDEO_ASPECT_RATIO_PORTRAIT`` là tự chuốc lỗi. Lite và Omni
# Flash dùng chung một khoá cho cả hai khung nên không cần mặt ở đây.
DEFAULT_VIDEO_MODEL_KEYS_PORTRAIT: dict[str, str] = {
    "Veo 3.1 - Fast": "veo_3_1_t2v_fast_portrait_ultra",
    "Veo 3.1 - Quality": "veo_3_1_t2v_portrait",
}
# ``imageModelName`` cho nhánh ảnh (flowMedia:batchGenerateImages).
#
# Cẩn thận chỗ này: ``GEM_PIX_2`` KHÔNG phải "Nano Banana 2" — danh mục ghi rõ
# ``GEM_PIX_2`` thuộc họ ``nano_banana_pro`` (displayName "🍌 Nano Banana Pro"),
# còn "🍌 Nano Banana 2" là họ ``narwhal_display`` với khoá ``NARWHAL``. Bảng cũ
# ghép nhầm hai cái, nên chọn "Nano Banana 2" trong node thì thực tế đang tiêu
# quota của Nano Banana Pro.
DEFAULT_IMAGE_MODEL_KEYS: dict[str, str] = {
    "Nano Banana 2": "NARWHAL",
    "Nano Banana Pro": "GEM_PIX_2",
}

# Site key enterprise của labs.google, dùng khi không đọc được từ trang. Giá trị
# này đọc được từ trang thật ngày 22/08/2026; khoá cũ chép từ AutoVeo3
# (``6LdyMVAq...``) đã lỗi thời. Fallback sai key thì token sinh ra vô nghĩa và
# generate hỏng với lý do rất khó đoán, nên nó phải được cập nhật cùng lúc với
# mỗi lần soi lại API.
FALLBACK_SITE_KEY = "6LdsFiUsAAAAAIjVDZcuLhaHiDn5nnHVXVRQGeMV"

# Trạng thái mình TỰ gán cho media đã hoàn tất ngay trong phản hồi tạo (ảnh).
# Dùng đúng hằng số của Google để ``_status_kind`` và log đọc lên vẫn quen mắt.
SYNTHETIC_READY_STATUS = "MEDIA_GENERATION_STATUS_SUCCESSFUL"

SITE_KEY_JS = r"""() => {
    for (const s of document.querySelectorAll('script[src*="recaptcha"]')) {
        const m = (s.src || '').match(/[?&]render=([A-Za-z0-9_-]{20,})/);
        if (m && m[1] !== 'explicit') return m[1];
    }
    const el = document.querySelector('[data-sitekey]');
    if (el) return el.getAttribute('data-sitekey') || '';
    return '';
}"""

RECAPTCHA_JS = r"""async ([siteKey, action, waitMs]) => {
    const start = Date.now();
    while (!(window.grecaptcha && window.grecaptcha.enterprise)) {
        if (Date.now() - start > waitMs) {
            return { ok: false, error: 'grecaptcha.enterprise chưa có trên trang sau ' + waitMs + 'ms' };
        }
        await new Promise(r => setTimeout(r, 250));
    }
    const ent = window.grecaptcha.enterprise;
    return await new Promise((resolve) => {
        const remaining = Math.max(1000, waitMs - (Date.now() - start));
        const timer = setTimeout(
            () => resolve({ ok: false, error: 'grecaptcha không trả token trong ' + waitMs + 'ms' }),
            remaining);
        try {
            ent.ready(() => {
                ent.execute(siteKey, { action })
                    .then((token) => { clearTimeout(timer); resolve({ ok: true, token }); })
                    .catch((err) => {
                        clearTimeout(timer);
                        resolve({ ok: false, error: String((err && err.message) || err) });
                    });
            });
        } catch (err) {
            clearTimeout(timer);
            resolve({ ok: false, error: String((err && err.message) || err) });
        }
    });
}"""


class FlowApiError(RuntimeError):
    """Google trả lỗi cho một lời gọi API của Flow."""

    def __init__(self, message: str, *, status: int = 0, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


class FlowModelKeyMissing(FlowApiError):
    """Model được chọn chưa có khoá API thật -> dừng ngay, đừng đốt prompt."""


def _new_uuid() -> str:
    return str(uuid.uuid4())


def _new_seed() -> int:
    return random.randint(1, 2_147_483_646)


def _session_id() -> str:
    # Flow gửi sessionId dạng ";<epoch ms>" — giữ nguyên cho giống trang thật.
    return f";{int(time.time() * 1000)}"


def _status_kind(raw: str) -> str:
    """Xếp một ``mediaGenerationStatus`` bất kỳ vào ba nhóm.

    Vòng đời quan sát được trên tài khoản thật (Veo 3.1 Lite, 22/08/2026)::

        MEDIA_GENERATION_STATUS_SCHEDULED   (trong phản hồi generate)
        MEDIA_GENERATION_STATUS_ACTIVE      (các lượt poll)
        MEDIA_GENERATION_STATUS_SUCCESSFUL  (xong, kèm mediaBlobSize)

    ``ACTIVE`` ở đây nghĩa là "đang render", KHÔNG phải "media đã sống" — hiểu
    nhầm chỗ này là đi tải một video chưa tồn tại, ăn 404, và sau vài lượt như
    thế job bị kết luận hỏng rồi gửi lại: đốt quota cho một clip vốn đang chạy
    bình thường.

    Chuỗi lạ hoàn toàn (Google đổi tên hằng số) vẫn rơi vào "ready" để đi thử
    tải: thà tốn một request 404 còn hơn ngồi chờ hết ``api_job_timeout_seconds``
    rồi gửi lại prompt. Nguồn sự thật cuối cùng luôn là file tải về có đủ lớn
    hay không.
    """
    text = str(raw or "").upper()
    if not text:
        return "pending"
    if "FAIL" in text or "ERROR" in text or "CANCEL" in text or "REJECT" in text:
        return "failed"
    if ("PENDING" in text or "PROGRESS" in text or "QUEUE" in text
            or "RUNNING" in text or "UNSPECIFIED" in text or "START" in text
            or "SCHEDUL" in text or "ACTIVE" in text):
        return "pending"
    return "ready"


def _media_entries(payload: Any) -> list[dict]:
    """Rút danh sách media khỏi mọi dạng phản hồi generate/checkStatus.

    V2 trả ``media[]``; V1 trả ``operations[]``. Chuẩn hoá về một danh sách dict
    có ``name``/``projectId``/``workflowId`` để phần còn lại chỉ biết một dạng.
    """
    if not isinstance(payload, dict):
        return []
    out: list[dict] = []
    for item in payload.get("media") or []:
        if isinstance(item, dict) and item.get("name"):
            out.append(dict(item))
    if out:
        return out
    for item in payload.get("operations") or []:
        if not isinstance(item, dict):
            continue
        operation = item.get("operation") or {}
        name = (item.get("mediaGenerationId") or item.get("sceneId")
                or operation.get("name"))
        if not name:
            continue
        out.append({
            "name": name,
            "projectId": item.get("projectId"),
            "workflowId": item.get("workflowId"),
            "mediaMetadata": {"mediaStatus": {
                "mediaGenerationStatus": item.get("status") or "",
            }},
        })
    return out


def _entry_status(entry: dict) -> str:
    metadata = entry.get("mediaMetadata") or {}
    status = metadata.get("mediaStatus") or {}
    return str(status.get("mediaGenerationStatus") or "")


def _entry_error(entry: dict) -> str:
    metadata = entry.get("mediaMetadata") or {}
    status = metadata.get("mediaStatus") or {}
    error = status.get("error") or {}
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "")
    return str(error or "")


def _entry_direct_url(entry: dict) -> str:
    """URL tải thẳng nếu phản hồi đã kèm sẵn (đỡ một vòng redirect).

    Hai nhánh cư xử khác hẳn nhau, cả hai đều soi thật ngày 22/08/2026:

    * VIDEO: không có URL nào, kể cả lúc đã ``SUCCESSFUL``. ``video`` chỉ chứa
      ``generatedVideo/dimensions/operation``, và ``generatedVideo`` chỉ có
      seed/prompt/model/aspectRatio. Mọi lần tải video đi qua
      ``getMediaUrlRedirect``.
    * ẢNH: ``flowMedia:batchGenerateImages`` trả URL đã ký ngay trong phản hồi
      tạo, nhưng nằm SÂU THÊM MỘT TẦNG — ``image.generatedImage.fifeUrl``. Bản
      cũ chỉ dò ``image.fifeUrl`` nên không bao giờ thấy.

    Vì thế phải dò cả tầng ``generatedImage``/``generatedVideo``. Việc này an
    toàn cho video: entry video không có trường URL nào ở tầng đó, nên hàm vẫn
    trả chuỗi rỗng và không có cách nào biến một clip đang render thành "đã
    xong".
    """
    metadata = entry.get("mediaMetadata") or {}
    holders: list[dict] = []
    for parent in (entry, metadata):
        if not isinstance(parent, dict):
            continue
        for wrapper_key in ("video", "image"):
            wrapper = parent.get(wrapper_key)
            if not isinstance(wrapper, dict):
                continue
            holders.append(wrapper)
            for inner_key in ("generatedVideo", "generatedImage"):
                inner = wrapper.get(inner_key)
                if isinstance(inner, dict):
                    holders.append(inner)
    holders.append(metadata)
    holders.append(entry)
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        for key in ("fifeUrl", "servingBaseUri", "downloadUri", "url"):
            value = holder.get(key)
            if isinstance(value, str) and value.startswith("http"):
                return value
    return ""


def _mark_ready_if_complete(entry: dict) -> bool:
    """Đóng dấu "xong" cho một entry đã kèm sẵn media tải được.

    Chỉ dùng cho nhánh ảnh, nơi Google trả kết quả đồng bộ. Điều kiện là entry
    phải có URL tải thẳng VÀ chưa mang trạng thái nào — không bao giờ được đè
    lên một trạng thái thật do Google gửi, nhất là ``SCHEDULED`` của video: đè
    nhầm chỗ đó là quay lại đúng con bug đi tải một clip chưa render xong.
    """
    if not _entry_direct_url(entry):
        return False
    if _entry_status(entry):
        return False
    metadata = entry.get("mediaMetadata")
    if not isinstance(metadata, dict):
        metadata = {}
        entry["mediaMetadata"] = metadata
    status = metadata.get("mediaStatus")
    if not isinstance(status, dict):
        status = {}
        metadata["mediaStatus"] = status
    status["mediaGenerationStatus"] = SYNTHETIC_READY_STATUS
    return True


def _ext_from_content_type(content_type: str, *, video: bool) -> str:
    value = str(content_type or "").split(";")[0].strip().lower()
    known = {
        "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm",
        "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
    }
    if value in known:
        return known[value]
    guessed = mimetypes.guess_extension(value) if value else None
    if guessed:
        return ".jpg" if guessed == ".jpe" else guessed
    return ".mp4" if video else ".png"


class _Job:
    """Một prompt đang chạy trên Flow, gắn với số thứ tự toàn cục của nó."""

    __slots__ = ("number", "prompt", "entry", "started_at", "attempts", "misses")

    def __init__(self, number: int, prompt: str, entry: dict, attempts: int) -> None:
        self.number = number
        self.prompt = prompt
        self.entry = entry
        self.started_at = time.monotonic()
        self.attempts = attempts
        # Số lần Flow đã báo "xong" mà tải về vẫn không ra file dùng được.
        self.misses = 0

    @property
    def media_id(self) -> str:
        return str(self.entry.get("name") or "")


class FlowApiDriver:
    """Chạy một lô prompt của MỘT profile Flow bằng API, không đụng giao diện."""

    # Executor đọc cờ này để biết driver có nhận ``pull`` hay không. Đường DOM
    # (Batch Media Master) nạp DANH SÁCH một lần vào công cụ nên không thể xin
    # thêm giữa chừng; đường API thì mỗi job là một request riêng, nên chỗ trống
    # nào vừa xong là lấp lại được ngay từ hàng chờ chung.
    supports_pull = True

    def __init__(
        self,
        page,
        *,
        tool_ids: dict[str, str] | None = None,
        persist_tool_ids: Callable[[dict[str, str]], None] | None = None,
        log: Callable[[str], None] | None = None,
        progress: Callable[[dict[str, Any]], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        stall_recovery: Callable[[], Awaitable[Any]] | None = None,
        model_keys: dict[str, str] | None = None,
        image_model_keys: dict[str, str] | None = None,
    ) -> None:
        self.page = page
        # ``tool_ids`` không còn ý nghĩa ở đường API (không có công cụ nào để
        # nhớ id). Vẫn nhận để executor dựng hai driver bằng cùng một lời gọi.
        self.tool_ids = tool_ids if tool_ids is not None else {}
        self.persist_tool_ids = persist_tool_ids
        self.model_keys = dict(DEFAULT_VIDEO_MODEL_KEYS)
        self.model_keys.update({k: v for k, v in (model_keys or {}).items() if v})
        self.image_model_keys = dict(DEFAULT_IMAGE_MODEL_KEYS)
        self.image_model_keys.update(
            {k: v for k, v in (image_model_keys or {}).items() if v})
        self._log_cb = log
        self._progress_cb = progress
        self._cancelled_cb = cancelled
        self._stall_recovery_cb = stall_recovery
        self._name = "Flow"
        self._step_delay_min_s = 1.0
        self._step_delay_max_s = 2.0
        self._min_media_bytes = media_guard.min_media_bytes()
        # Chỉ bật ở lô ẢNH, và chỉ khi node bảo bật (xem ``run``).
        self._clean_watermark = False
        # Bearer sống khoảng một giờ; xin lại sớm hơn nhiều cho chắc. Trần thật
        # là hạn NHỎ HƠN giữa 10 phút và ``expires`` của chính phiên, chốt vào
        # ``_bearer_until`` lúc xin token — giữ lại một token đã quá hạn thì
        # đằng nào Google cũng từ chối.
        self._bearer = ""
        self._bearer_at = 0.0
        self._bearer_ttl_s = 600.0
        self._bearer_until = 0.0
        self._site_key = ""
        # Dự án Flow đã tạo cho profile này. Lô sau dùng lại, không tạo mới.
        self._warm_project_id = ""
        self._warm_profile_id = ""
        # mediaGenerationId của ảnh nhân vật đã upload, khoá theo (đường dẫn, mtime).
        self._uploaded: dict[tuple[str, int], str] = {}
        # Số bị Google từ chối vì nội dung prompt. Executor đọc sổ này để thôi
        # chuyền số đó vòng quanh các profile — không profile nào qua được.
        self.blocked: dict[int, str] = {}
        # 404 không phải lỗi chính sách prompt. Executor dùng sổ riêng này để
        # không retry nguyên văn, rồi gom nó vào TXT cho GPT tạo prompt mới.
        self.terminal_errors: dict[int, str] = {}

    # ── tiện ích chung ────────────────────────────────────────────────

    def _log(self, text: str) -> None:
        if self._log_cb:
            self._log_cb(text)

    def _progress(self, **payload: Any) -> None:
        if self._progress_cb:
            self._progress_cb(payload)

    def _check_cancelled(self) -> None:
        if self._cancelled_cb and self._cancelled_cb():
            raise asyncio.CancelledError

    def _page_gone(self) -> bool:
        try:
            return self.page is None or bool(self.page.is_closed())
        except Exception:  # noqa: BLE001
            return True

    async def _flow_step_delay(self, actual_name: str, step: str) -> float:
        """Nghỉ ngẫu nhiên theo mili-giây trước mỗi thao tác "ra ngoài".

        Ở đường API "thao tác" là một lời gọi tạo video, không phải một cú click,
        nhưng ý nghĩa giữ nguyên: đừng bắn một loạt request đều tăm tắp. Các lời
        gọi kỹ thuật (poll trạng thái, tải file) cố ý KHÔNG đi qua đây.
        """
        low = max(0.0, float(self._step_delay_min_s))
        high = max(0.0, float(self._step_delay_max_s))
        if high < low:
            low, high = high, low
        low_ms = max(0, int(round(low * 1000)))
        high_ms = max(low_ms, int(round(high * 1000)))
        delay_ms = random.randint(low_ms, high_ms) if high_ms else 0
        delay_s = delay_ms / 1000.0
        if delay_s <= 0:
            return 0.0
        self._check_cancelled()
        self._log(f"[{actual_name}] Random delay {delay_s:.3f}s -> {step}")
        await asyncio.sleep(delay_s)
        return delay_s

    @staticmethod
    def _normalize_url(url: str) -> str:
        value = str(url or "").strip().strip('\"\'')
        md = re.fullmatch(r"\[[^\]]*\]\((https?://[^)]+)\)", value, re.I)
        if md:
            value = md.group(1).strip()
        if value.startswith("<") and value.endswith(">"):
            value = value[1:-1].strip()
        return value

    @staticmethod
    def _is_browser_error_url(url: str) -> bool:
        value = str(url or "").lower()
        return value.startswith("chrome-error://") or value.startswith("about:neterror")

    async def _goto(self, url: str, timeout_s: float) -> None:
        """Mở trang Flow, thử lại mãi khi Chrome nhảy sang trang lỗi nội bộ."""
        target = self._normalize_url(url)
        if not re.match(r"^https?://", target, re.I):
            raise RuntimeError(f"Flow URL không hợp lệ: {url!r}")
        timeout_ms = max(1_000, int(timeout_s * 1000))
        attempt = 0
        while True:
            self._check_cancelled()
            if self._page_gone():
                raise RuntimeError("Trang Flow đã bị đóng khi đang điều hướng")
            attempt += 1
            try:
                await self._flow_step_delay(self._name, f"điều hướng {target}")
                await self.page.goto(target, wait_until="domcontentloaded",
                                     timeout=timeout_ms)
                await asyncio.sleep(0.6)
                if self._is_browser_error_url(self.page.url):
                    raise RuntimeError(f"Chrome mở trang lỗi: {self.page.url}")
                if attempt > 1:
                    self._log(f"[{self._name}] Mở Flow được sau {attempt} lần: {target}")
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                msg = re.sub(r"\s+", " ", str(exc)).strip()[:220]
                self._log(f"[{self._name}] Mở Flow lần {attempt} chưa được: "
                          f"{msg or 'navigation failed'} -> thử lại")
                await asyncio.sleep(min(5.0, 0.8 + attempt * 0.25))

    # ── xác thực ──────────────────────────────────────────────────────

    async def _fetch(self, url: str, *, method: str = "GET",
                     headers: dict[str, str] | None = None,
                     body: str | None = None, timeout_s: float = 60.0,
                     max_redirects: int | None = None):
        """Một lời gọi HTTP đi qua ngăn cookie của chính profile này.

        Dùng ``page.request`` chứ không phải ``fetch`` trong trang: nó gửi đúng
        cookie phiên của profile, không bị CORS chặn, và trả thẳng bytes về
        Python nên video không phải đi vòng qua base64 của CDP.
        """
        if self._page_gone():
            raise FlowApiError("Trang Flow đã đóng nên không gọi được API")
        kwargs: dict[str, Any] = {
            "method": method,
            "headers": headers or {},
            "timeout": max(1_000.0, timeout_s * 1000.0),
            "fail_on_status_code": False,
        }
        if body is not None:
            kwargs["data"] = body
        if max_redirects is not None:
            kwargs["max_redirects"] = max_redirects
        return await self.page.request.fetch(url, **kwargs)

    async def _bearer_token(self, *, force: bool = False) -> str:
        """Bearer ``ya29.*`` lấy từ endpoint phiên NextAuth của labs.google.

        Token chỉ được nhận khi phiên CÒN SỐNG: có ``access_token``, chưa quá
        ``expires`` và NextAuth không kèm ``error`` (xem ``session_problem``).
        Nhận bừa một token hết hạn không cứu được lời gọi nào — nó chỉ dời lỗi
        sang tận ``createProject`` dưới dạng 401 khó đọc.
        """
        now = time.monotonic()
        if not force and self._bearer and now < self._bearer_until:
            return self._bearer
        last_error = ""
        for attempt in range(3):
            self._check_cancelled()
            try:
                response = await self._fetch(SESSION_URL, timeout_s=30.0)
                if response.status == 200:
                    data = await response.json()
                    token = (data.get("access_token") or data.get("accessToken")
                             or (data.get("user") or {}).get("accessToken") or "")
                    problem = session_problem(data)
                    if token and not problem:
                        self._bearer = str(token)
                        self._bearer_at = time.monotonic()
                        # Không giữ token quá hạn của chính nó: phiên nào sắp
                        # hết hạn thì lần sau phải hỏi lại labs.google.
                        left = session_deadline(data)
                        ttl = (min(self._bearer_ttl_s, max(0.0, left - SESSION_SKEW_S))
                               if left else self._bearer_ttl_s)
                        self._bearer_until = self._bearer_at + ttl
                        return self._bearer
                    # Hai cảnh dưới đây đều là kết luận chắc chắn: thử lại chỉ
                    # nhận đúng câu trả lời đó, nên dừng ngay cho nhanh và cho
                    # thông báo nói trúng bệnh.
                    self._bearer = ""
                    self._bearer_until = 0.0
                    last_error = problem or (
                        "phiên rỗng, không có access_token "
                        "-> profile đã bị đăng xuất khỏi labs.google")
                    break
                last_error = f"HTTP {response.status}"
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = re.sub(r"\s+", " ", str(exc)).strip()[:160]
            if attempt < 2:
                await asyncio.sleep(2.0)
        raise FlowSetupTimeout(
            f"[{self._name}] Không lấy được phiên labs.google: "
            f"{last_error or 'không rõ'}. Mở profile này bằng tay, đăng nhập lại "
            "Google rồi vào https://labs.google/fx/vi/tools/flow một lần.")

    async def _recaptcha_token(self, action: str) -> str:
        """Token reCAPTCHA Enterprise, sinh ngay trên trang Flow đang mở."""
        if not self._site_key:
            try:
                self._site_key = str(await self.page.evaluate(SITE_KEY_JS) or "")
            except Exception:  # noqa: BLE001
                self._site_key = ""
            if not self._site_key:
                self._site_key = FALLBACK_SITE_KEY
                self._log(f"[{self._name}] Không đọc được site key trên trang "
                          "-> dùng site key mặc định của labs.google")
        last_error = ""
        for attempt in range(3):
            self._check_cancelled()
            try:
                result = await self.page.evaluate(
                    RECAPTCHA_JS, [self._site_key, action, 15000])
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False,
                          "error": re.sub(r"\s+", " ", str(exc)).strip()[:160]}
            if isinstance(result, dict) and result.get("ok") and result.get("token"):
                return str(result["token"])
            last_error = (str(result.get("error") or "không rõ")
                          if isinstance(result, dict)
                          else f"grecaptcha trả về dữ liệu lạ: {result!r}"[:160])
            if attempt < 2:
                self._log(f"[{self._name}] grecaptcha chưa sẵn sàng ({last_error})"
                          " -> chờ rồi thử lại")
                await asyncio.sleep(3.0)
        raise FlowApiError(f"Không sinh được token reCAPTCHA: {last_error}")

    async def _api(self, url: str, payload: dict, *, action: str | None,
                   what: str, timeout_s: float = 90.0, retries: int = 2) -> dict:
        """POST một payload JSON tới API Flow, tự làm mới token khi bị từ chối.

        403 gần như luôn là token reCAPTCHA hết hiệu lực, 401 là Bearer hết hạn.
        Cả hai đều xin lại token rồi gửi lại đúng payload đó — chỉ trường token
        được thay, phần còn lại (seed, batchId) giữ nguyên để Google không tính
        thành một lần tạo mới.
        """
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            self._check_cancelled()
            token = await self._bearer_token()
            headers = {
                "authorization": f"Bearer {token}",
                "content-type": "application/json",
                "origin": LABS_ORIGIN,
                "referer": f"{LABS_ORIGIN}/",
            }
            try:
                response = await self._fetch(
                    url, method="POST", headers=headers,
                    body=json.dumps(payload), timeout_s=timeout_s)
                status = response.status
                text = await response.text()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt < retries:
                    await asyncio.sleep(1.0 * (attempt + 1))
                    continue
                raise FlowApiError(
                    f"{what}: {re.sub(r'  +', ' ', str(exc)).strip()[:220]}") from exc

            if 200 <= status < 300:
                try:
                    return json.loads(text) if text else {}
                except ValueError as exc:
                    raise FlowApiError(f"{what}: phản hồi không phải JSON",
                                       status=status, body=text[:300]) from exc

            last_error = FlowApiError(f"{what}: HTTP {status} {text[:280]}",
                                      status=status, body=text)
            if status == 401 and attempt < retries:
                self._log(f"[{self._name}] {what}: 401 -> xin lại Bearer")
                await self._bearer_token(force=True)
                continue
            if status == 403 and attempt < retries and action:
                self._log(f"[{self._name}] {what}: 403 -> xin lại token reCAPTCHA")
                fresh = await self._recaptcha_token(action)
                context = payload.get("clientContext") or {}
                if isinstance(context.get("recaptchaContext"), dict):
                    context["recaptchaContext"]["token"] = fresh
                for request in payload.get("requests") or []:
                    inner = (request or {}).get("clientContext") or {}
                    if isinstance(inner.get("recaptchaContext"), dict):
                        inner["recaptchaContext"]["token"] = fresh
                continue
            raise last_error
        raise last_error or FlowApiError(f"{what}: thất bại")

    # ── chuẩn bị ──────────────────────────────────────────────────────

    async def _ensure_flow_page(self, flow_url: str, nav_timeout: float) -> None:
        """Đảm bảo tab đang đứng trên labs.google/fx (nơi có cookie + grecaptcha)."""
        try:
            current = str(self.page.url or "")
        except Exception:  # noqa: BLE001
            current = ""
        # flow.google.com KHÔNG nạp grecaptcha.enterprise và chặn inject bằng TrustedTypes.
        # labs.google/fx/vi có cookie phiên NextAuth và grecaptcha.enterprise nạp sẵn.
        # FlowApiDriver luôn cần đứng ở labs.google/fx (tránh /tools/flow vì redirect sang flow.google.com).
        target = "https://labs.google/fx/vi" if (
            not flow_url or "/tools/flow" in flow_url or "flow.google.com" in flow_url
        ) else flow_url
        on_labs = "labs.google/fx" in current and "/tools/flow" not in current
        if not on_labs or self._is_browser_error_url(current):
            await self._goto(target, nav_timeout)
        # grecaptcha nạp sau khi trang dựng xong; chờ nó có mặt thay vì gọi mò.
        deadline = time.monotonic() + max(20.0, nav_timeout)
        while time.monotonic() < deadline:
            self._check_cancelled()
            try:
                ready = await self.page.evaluate(
                    "() => !!(window.grecaptcha && window.grecaptcha.enterprise)")
            except Exception:  # noqa: BLE001
                ready = False
            if ready:
                return
            await asyncio.sleep(1.0)
        self._log(f"[{self._name}] grecaptcha chưa xuất hiện sau khi mở Flow "
                  "-> vẫn thử tiếp, sẽ báo lỗi rõ nếu không sinh được token")

    async def _create_project(self, actual_name: str) -> str:
        """Tạo một dự án Flow mới qua trpc; trả về projectId.

        Endpoint trpc này ăn cookie phiên NextAuth của chính profile. Trước đây
        nó gửi đi trần trụi và không thử lại, nên một phiên hết hạn hiện ra dưới
        dạng ``HTTP 401 {"code":"UNAUTHORIZED"}`` ngay câu đầu tiên và cả lô
        prompt của profile đó chết theo — đúng bệnh mà chẳng ai đọc ra bệnh.

        Giờ trước khi gọi, mình xin Bearer một lượt: nếu profile đã bị đăng xuất
        khỏi labs.google thì ``_bearer_token`` báo đúng câu đó và dừng tại đây.
        Bearer cũng được gắn vào header — vô hại khi server chỉ nhìn cookie, và
        cứu được lời gọi khi phiên còn làm mới được. 401 vẫn còn sau khi ép lấy
        token mới thì đó là đăng xuất thật, và thông báo phải nói ra điều đó.
        """
        body = json.dumps({"json": {
            "projectTitle": f"PHUT CHOT {int(time.time())}",
            "toolName": FLOW_TOOL,
        }})
        last_status = 0
        last_text = ""
        for attempt in range(3):
            self._check_cancelled()
            token = await self._bearer_token(force=attempt > 0)
            headers = {
                "authorization": f"Bearer {token}",
                "content-type": "application/json",
                "origin": LABS_ORIGIN,
                "referer": f"{LABS_ORIGIN}/",
            }
            response = await self._fetch(CREATE_PROJECT_URL, method="POST",
                                         headers=headers, body=body,
                                         timeout_s=60.0)
            text = await response.text()
            if 200 <= response.status < 300:
                break
            last_status, last_text = response.status, text
            if response.status == 401 and attempt < 2:
                self._log(f"[{actual_name}] Tạo dự án Flow: 401 -> xin lại phiên "
                          f"labs.google rồi thử lại (lần {attempt + 1}/3)")
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            if response.status == 401:
                raise FlowSetupTimeout(
                    f"Tạo dự án Flow bị từ chối (HTTP 401 UNAUTHORIZED) sau 3 lần: "
                    f"profile {actual_name} không còn phiên đăng nhập hợp lệ trên "
                    "labs.google. Mở profile này bằng tay, đăng nhập lại Google "
                    "rồi vào https://labs.google/fx/vi/tools/flow một lần trước "
                    "khi chạy lại.")
            raise FlowApiError(f"Tạo dự án Flow lỗi: HTTP {response.status} "
                               f"{text[:220]}", status=response.status, body=text)
        else:
            raise FlowApiError(f"Tạo dự án Flow lỗi: HTTP {last_status} "
                               f"{last_text[:220]}", status=last_status,
                               body=last_text)
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise FlowApiError("Tạo dự án Flow: phản hồi không phải JSON",
                               body=text[:300]) from exc
        result = (((data.get("result") or {}).get("data") or {})
                  .get("json") or {}).get("result") or {}
        project_id = str(result.get("projectId") or result.get("id") or "")
        if not project_id:
            raise FlowApiError("Tạo dự án Flow: phản hồi không có projectId",
                               body=text[:300])
        self._log(f"[{actual_name}] Dự án Flow mới: {project_id}")
        return project_id

    async def _resolve_project(self, *, actual_name: str, create_new: bool,
                               warm: bool) -> str:
        if warm and self._warm_project_id:
            self._log(f"[{actual_name}] Dùng lại dự án đang mở: {self._warm_project_id}")
            return self._warm_project_id
        if not create_new:
            match = re.search(r"/project/([^/?#]+)", str(self.page.url or ""))
            if match:
                return match.group(1)
        return await self._create_project(actual_name)

    async def _upload_character(self, path: str, project_id: str,
                                actual_name: str) -> str:
        """Đẩy một ảnh nhân vật lên Flow, trả về mediaGenerationId."""
        target = pathlib.Path(path)
        try:
            key = (str(target.resolve()), int(target.stat().st_mtime))
        except OSError as exc:
            raise FlowApiError(f"Không đọc được ảnh nhân vật {path}: {exc}") from exc
        cached = self._uploaded.get(key)
        if cached:
            return cached
        raw = target.read_bytes()
        mime = mimetypes.guess_type(target.name)[0] or "image/jpeg"
        payload = {
            "clientContext": {"projectId": project_id, "tool": FLOW_TOOL},
            "imageBytes": base64.b64encode(raw).decode("ascii"),
            "isUserUploaded": True,
            "isHidden": False,
            "mimeType": mime,
            "fileName": target.name,
        }
        data = await self._api(UPLOAD_IMAGE_URL, payload, action=None,
                               what=f"tải ảnh nhân vật {target.name}",
                               timeout_s=180.0)
        media_id = data.get("mediaGenerationId")
        if isinstance(media_id, dict):
            media_id = media_id.get("mediaGenerationId")
        media_id = str(media_id or data.get("mediaId")
                       or (data.get("media") or {}).get("name")
                       or data.get("name") or "")
        if not media_id:
            raise FlowApiError(f"Tải ảnh nhân vật {target.name}: "
                               "phản hồi không có mediaGenerationId")
        self._uploaded[key] = media_id
        self._log(f"[{actual_name}] Ảnh nhân vật {target.name} -> {media_id}")
        return media_id

    # ── tạo media ─────────────────────────────────────────────────────

    def _resolve_model(self, model: str, aspect: str = "16:9", *,
                       image_count: int = 0,
                       image_role: str = "reference") -> tuple[str, str]:
        """Trả về ("video"|"image", khoá model thật) hoặc báo lỗi rõ ràng.

        ``aspect`` có mặt vì Veo 3.1 Fast/Quality tách khoá theo khung hình
        (xem ``DEFAULT_VIDEO_MODEL_KEYS_PORTRAIT``). Chỉ đổi khoá khi người dùng
        CHƯA tự đặt khoá riêng cho nhãn đó trong cấu hình: đã gõ tay một khoá thì
        đó là ý định rõ ràng, mình không được lặng lẽ gửi khoá khác.

        ``image_count``/``image_role`` quyết định NHÁNH khoá. Danh mục thật khai
        ``maxImageInputs: 0`` cho mọi khoá t2v, nên gửi ảnh kèm khoá t2v là đưa
        ảnh cho một khoá tự khai là không nhận ảnh. Có ảnh thì phải sang nhánh
        ``i2v`` (khung hình đầu) hoặc ``r2v`` (ảnh nhân vật).
        """
        label = str(model or "").strip()
        if label in self.image_model_keys:
            key = self.image_model_keys.get(label, "")
            kind = "image"
        else:
            key = self.model_keys.get(label, "")
            kind = "video"
            manual = bool(key) and key != DEFAULT_VIDEO_MODEL_KEYS.get(label)
            portrait = str(aspect).strip() == "9:16"
            if key and not manual and portrait:
                key = DEFAULT_VIDEO_MODEL_KEYS_PORTRAIT.get(label) or key
            if key and not manual and int(image_count) > 0:
                start_image = str(image_role) == "start_image"
                if start_image:
                    table = (DEFAULT_VIDEO_MODEL_KEYS_I2V_PORTRAIT if portrait
                             else DEFAULT_VIDEO_MODEL_KEYS_I2V)
                    fallback = DEFAULT_VIDEO_MODEL_KEYS_I2V
                else:
                    table = (DEFAULT_VIDEO_MODEL_KEYS_R2V_PORTRAIT if portrait
                             else DEFAULT_VIDEO_MODEL_KEYS_R2V)
                    fallback = DEFAULT_VIDEO_MODEL_KEYS_R2V
                branch_key = table.get(label) or fallback.get(label) or ""
                if not branch_key:
                    what = ("khung hình đầu" if start_image
                            else "ảnh nhân vật (reference)")
                    raise FlowModelKeyMissing(
                        f"Model {label!r} không có nhánh nhận {what} trong danh "
                        "mục của Google, nên gửi ảnh kèm model này chắc chắn "
                        "hỏng. Chọn model khác (Veo 3.1 - Lite, Veo 3.1 - Fast, "
                        "Omni Flash) hoặc bỏ ảnh nhân vật ra khỏi node.")
                key = branch_key
        if not key:
            merged = dict(self.model_keys)
            merged.update(self.image_model_keys)
            known = sorted(name for name, value in merged.items() if value)
            raise FlowModelKeyMissing(
                f"Model {label!r} chưa có khoá API. Danh mục khoá thật nằm ở "
                "flow.projectInitialData -> modelConfig (mở một dự án Flow rồi "
                "đọc lưu lượng, không tốn quota); hoặc chạy "
                "tools/sniff_flow_model_keys.py; hoặc chọn một "
                f"model đã có khoá: {', '.join(known) or 'không có'}")
        return kind, key

    def _client_context(self, project_id: str, token: str) -> dict:
        return {
            "projectId": project_id,
            "tool": FLOW_TOOL,
            "userPaygateTier": PAYGATE_TIER,
            "sessionId": _session_id(),
            "recaptchaContext": {
                "token": token,
                "applicationType": "RECAPTCHA_APPLICATION_TYPE_WEB",
            },
        }

    async def _submit_video(self, *, number: int, prompt: str, project_id: str,
                            model_key: str, aspect: str,
                            character_ids: list[str],
                            start_image: bool = False) -> dict:
        token = await self._recaptcha_token("VIDEO_GENERATION")
        aspect_value = VIDEO_ASPECT.get(aspect, VIDEO_ASPECT["16:9"])
        request: dict[str, Any] = {
            "aspectRatio": aspect_value,
            "seed": _new_seed(),
            "textInput": {"structuredPrompt": {"parts": [{"text": prompt}]}},
            "videoModelKey": model_key,
            "metadata": {},
        }
        # Vai trò của ảnh do NGƯỜI DÙNG chọn, không do số lượng quyết định. Cổng
        # trên node tên là "Nhân vật", nên một ảnh mặc định là ảnh tham chiếu
        # nhân vật (r2v) chứ không phải khung hình đầu — trước đây một ảnh luôn
        # bị ép thành khung hình đầu và không có cách nào đổi.
        if start_image and character_ids:
            url = START_IMAGE_URL
            request["startImage"] = {
                "mediaId": character_ids[0],
                "cropCoordinates": {"top": 0, "left": 0, "bottom": 1, "right": 1},
            }
        elif character_ids:
            url = REFERENCE_IMAGES_URL
            # Đây là schema của endpoint nội bộ labs.google, không phải schema
            # Vertex AI công khai. Labs chỉ nhận mediaId trong mỗi phần tử;
            # thêm referenceType khiến protobuf JSON parser trả HTTP 400:
            # "Unknown name referenceType at requests[0].reference_images[0]".
            request["referenceImages"] = [
                {"mediaId": media_id}
                for media_id in character_ids
            ]
        else:
            url = T2V_URL
        payload = {
            "mediaGenerationContext": {"batchId": _new_uuid()},
            "clientContext": self._client_context(project_id, token),
            "requests": [request],
            "useV2ModelConfig": True,
        }
        data = await self._api(url, payload, action="VIDEO_GENERATION",
                               what=f"tạo video #{number}")
        entries = _media_entries(data)
        if not entries:
            raise FlowApiError(f"tạo video #{number}: phản hồi không có media",
                               body=json.dumps(data)[:300])
        entry = entries[0]
        entry.setdefault("projectId", project_id)
        return entry

    async def _submit_image(self, *, number: int, prompt: str, project_id: str,
                            model_key: str, aspect: str,
                            character_ids: list[str]) -> dict:
        """Nhánh ảnh (Nano Banana).

        Đã chạy thật ngày 22/08/2026: payload dưới đây được Google nhận (HTTP
        200) và trả về ảnh HOÀN CHỈNH ngay trong phản hồi — khác hẳn nhánh video.
        Không có ``operation`` nào để hỏi tiếp, không có ``mediaStatus``, chỉ có
        ``media[0].image.generatedImage.fifeUrl`` là một URL đã ký tải được ngay.

        Vì thế entry được đóng dấu SUCCESSFUL tại chỗ: nếu để trạng thái rỗng thì
        ``_status_kind`` xếp nó vào "pending" và vòng chạy sẽ đi hỏi
        ``video:batchCheckAsyncVideoGenerationStatus`` — endpoint đó không biết
        media ảnh nên trả FAILED "Operation data for media not found.", giết một
        tấm ảnh vốn đã xong và tính là một lần hỏng.
        """
        token = await self._recaptcha_token("IMAGE_GENERATION")
        session = _session_id()
        context = {
            "recaptchaContext": {
                "token": token,
                "applicationType": "RECAPTCHA_APPLICATION_TYPE_WEB",
            },
            "projectId": project_id,
            "tool": FLOW_TOOL,
            "sessionId": session,
        }
        payload = {
            "clientContext": dict(context),
            "mediaGenerationContext": {"batchId": _new_uuid()},
            "useNewMedia": True,
            "requests": [{
                "clientContext": dict(context),
                "imageModelName": model_key,
                "imageAspectRatio": IMAGE_ASPECT.get(aspect, IMAGE_ASPECT["16:9"]),
                "structuredPrompt": {"parts": [{"text": prompt}]},
                "seed": _new_seed(),
                "imageInputs": [
                    {"imageInputType": "IMAGE_INPUT_TYPE_REFERENCE", "name": media_id}
                    for media_id in character_ids
                ],
            }],
        }
        data = await self._api(banana_generate_url(project_id), payload,
                               action="IMAGE_GENERATION", what=f"tạo ảnh #{number}")
        entries = _media_entries(data)
        if not entries:
            raise FlowApiError(f"tạo ảnh #{number}: phản hồi không có media",
                               body=json.dumps(data)[:300])
        entry = entries[0]
        entry.setdefault("projectId", project_id)
        _mark_ready_if_complete(entry)
        return entry

    async def _check_status(self, jobs: list[_Job]) -> dict[str, dict]:
        """Hỏi trạng thái cả loạt job một lần; trả về {mediaId: entry}.

        Job nào đã xong ngay từ phản hồi tạo (nhánh ảnh) thì KHÔNG hỏi lại.
        ``video:batchCheckAsyncVideoGenerationStatus`` chỉ biết các operation
        video; đưa tên một media ảnh vào đó, nó trả về (soi thật 22/08/2026)::

            "mediaGenerationStatus": "MEDIA_GENERATION_STATUS_FAILED",
            "error": {"message": "Operation data for media not found."}

        tức là một tấm ảnh đã tải được vẫn bị vòng chạy xếp vào "hỏng hẳn".
        """
        done = {job.media_id: job.entry for job in jobs
                if _status_kind(_entry_status(job.entry)) == "ready"}
        jobs = [job for job in jobs if job.media_id not in done]
        if not jobs:
            return done
        media = []
        for job in jobs:
            item = {"name": job.media_id}
            if job.entry.get("projectId"):
                item["projectId"] = job.entry["projectId"]
            if job.entry.get("workflowId"):
                item["workflowId"] = job.entry["workflowId"]
            media.append(item)
        data = await self._api(CHECK_STATUS_URL, {"media": media}, action=None,
                               what="hỏi trạng thái Flow", timeout_s=60.0, retries=1)
        done.update({str(entry.get("name") or ""): entry
                     for entry in _media_entries(data)})
        return done

    # ── tải về ────────────────────────────────────────────────────────

    async def _download(self, job: _Job, entry: dict, output: pathlib.Path,
                        actual_name: str, *, video: bool) -> str | None:
        """Tải media về đúng tên ``<số toàn cục>.<đuôi>``.

        Số thứ tự do mình gán chứ không phải do công cụ đặt, nên hai profile
        chạy song song không bao giờ giành nhau cái tên ``1.mp4`` — cũng không
        còn bước đổi tên nào sau đó.
        """
        url = _entry_direct_url(entry) or f"{MEDIA_URL_REDIRECT}?name={job.media_id}"
        try:
            response = await self._fetch(url, timeout_s=180.0, max_redirects=10)
        except Exception as exc:  # noqa: BLE001
            self._log(f"[{actual_name}] #{job.number} chưa tải được: "
                      f"{re.sub(r'  +', ' ', str(exc)).strip()[:150]}")
            return None
        if not (200 <= response.status < 300):
            if response.status == 404:
                raise FlowApiError(
                    f"tải media #{job.number}: HTTP 404", status=404)
            self._log(f"[{actual_name}] #{job.number} chưa tải được: "
                      f"HTTP {response.status}")
            return None
        try:
            raw = await response.body()
        except Exception as exc:  # noqa: BLE001
            self._log(f"[{actual_name}] #{job.number} đọc nội dung lỗi: "
                      f"{str(exc)[:150]}")
            return None
        try:
            content_type = str((response.headers or {}).get("content-type") or "")
        except Exception:  # noqa: BLE001
            content_type = ""
        if content_type.startswith("text/") or content_type.startswith("application/json"):
            # Chưa render xong: endpoint trả trang lỗi/JSON chứ không phải media.
            return None
        suffix = _ext_from_content_type(content_type, video=video)
        # Watermark bị xoá TRƯỚC khi có file mang tên số. Làm sau khi ghi thì
        # trong khoảnh khắc giữa hai bước, ``1.jpg`` đã tồn tại và còn nguyên
        # dấu — mà mọi bước "đã có file thì coi như xong" (checkpoint, vòng
        # quét, node kế tiếp) chỉ nhìn cái tên đó.
        unknown_size = None
        if self._clean_watermark and not video:
            result = await asyncio.to_thread(watermark.clean_bytes, raw, suffix)
            self._log(f"[{actual_name}] #{job.number} watermark: {result.note}")
            raw, suffix = result.data, result.suffix
            unknown_size = None if result.found else result.size
        path = output / f"{job.number}{suffix}"
        try:
            path.write_bytes(raw)
        except OSError as exc:
            self._log(f"[{actual_name}] #{job.number} ghi file lỗi: {exc}")
            return None
        if unknown_size is not None:
            # Chưa biết ô watermark của khổ ảnh này. Ghi tên file lại, tới lúc
            # một tấm cùng khổ dạy ra được bố cục thì quay lại xoá.
            watermark.defer(path, unknown_size)
        if media_guard.is_undersized(path, self._min_media_bytes):
            note = media_guard.describe(path, self._min_media_bytes)
            media_guard.drop_undersized([path], min_bytes=self._min_media_bytes)
            self._log(f"[{actual_name}] #{job.number} HỎNG: {note} -> đã xoá, "
                      "coi như chưa tải và sẽ chạy lại")
            return None
        self._log(f"[{actual_name}] #{job.number} -> {path.name} ({len(raw)} bytes)")
        return str(path)

    def sweep_bad_media(self, saved: dict[int, str], output_folder: pathlib.Path,
                        expected: set[int], actual_name: str) -> list[int]:
        """Quên mọi media của profile này mà giờ không dùng được nữa."""
        min_bytes = self._min_media_bytes
        if min_bytes > 0:
            media_guard.sweep_numbered_media(
                output_folder, expected, min_bytes=min_bytes,
                log=lambda message: self._log(f"[{actual_name}] {message}"))
        lost = sorted(number for number, path in saved.items()
                      if not media_guard.is_usable_media(path, min_bytes))
        for number in lost:
            saved.pop(number, None)
        if lost:
            self._log(f"[{actual_name}] {len(lost)} media hỏng/biến mất -> "
                      f"coi như chưa tải, sẽ chạy lại: {lost[:12]}")
        return lost

    # ── vòng chạy chính ───────────────────────────────────────────────

    async def run(
        self,
        *,
        profile_id: str,
        profile_name: str,
        prompts: list[tuple[int, str]],
        output_folder: str | pathlib.Path,
        options: dict[str, Any],
        character_images: list[tuple[str, str]] | None = None,
        warm: bool = True,
        pull: Callable[[int], Awaitable[list[tuple[int, str]]]] | None = None,
    ) -> dict[int, str]:
        """Chạy phần prompt được giao cho profile này; trả về {số: đường dẫn}.

        ``pull(so_cho_trong)`` là móc nối tới HÀNG CHỜ CHUNG của executor. Cứ
        mỗi lần một job xong là còn một chỗ song song trống, và driver xin ngay
        chừng đó prompt mới thay vì chạy hết lô rồi mới quay lại lấy. Nhờ vậy
        không profile nào ôm sẵn phần việc mà nó chưa chạy được: prompt nằm ở
        hàng chờ chung cho tới đúng lúc có chỗ, nên profile nhanh tự động làm
        nhiều hơn và không ai ngồi không trong khi hàng chờ vẫn còn việc.
        """
        if not prompts:
            return {}
        actual_name = profile_name or profile_id[:8]
        self._name = actual_name
        output = pathlib.Path(output_folder)
        output.mkdir(parents=True, exist_ok=True)

        model = str(options.get("model") or "Veo 3.1 - Lite")
        # Đọc khung hình TRƯỚC khi chọn khoá: Veo 3.1 Fast/Quality có khoá riêng
        # cho khung dọc, chọn nhầm là Google từ chối cả lô.
        aspect = str(options.get("aspect_ratio") or "16:9")
        # Ảnh nhân vật quyết định NHÁNH khoá (t2v/i2v/r2v), nên phải biết số ảnh
        # trước khi chốt khoá. Danh sách đã được executor cắt theo trần rồi;
        # cắt lại ở đây chỉ là lưới an toàn cho ai gọi driver trực tiếp.
        image_role = ("start_image"
                      if str(options.get("image_role") or "") == "start_image"
                      else "reference")
        pending_images = list(character_images or [])[:MAX_REFERENCE_IMAGES]
        kind, model_key = self._resolve_model(
            model, aspect, image_count=len(pending_images),
            image_role=image_role)
        # Số job chạy song song. KHÔNG dùng chung ``concurrency`` với đường DOM:
        # ở đó 5 là trần cứng do Batch Media Master ép, còn API không có trần
        # nào ngoài quota/rate-limit của tài khoản. Rơi về ``concurrency`` chỉ
        # khi options được dựng tay mà thiếu khoá này.
        concurrency = max(1, int(options.get("api_concurrency")
                                 or options.get("concurrency") or 5))
        step_min = max(0.0, float(options.get("random_step_delay_min_seconds", 1.0)))
        step_max = max(0.0, float(options.get("random_step_delay_max_seconds", 2.0)))
        if step_max < step_min:
            step_min, step_max = step_max, step_min
        self._step_delay_min_s = step_min
        self._step_delay_max_s = step_max
        check_interval = max(1.0, float(options.get("check_interval_seconds") or 5.0))
        # Ảnh Flow nén rất tốt: lần chạy thật 26/08/2026 trả JPEG 1376×768 chỉ
        # 61 KB. Dùng ngưỡng video 100 KB sẽ ghi ảnh xong rồi tự xoá. Hai loại
        # media cần ngưỡng độc lập; ``kind`` đã được quyết định từ model ở trên.
        size_key = "min_image_kb" if kind == "image" else "min_media_kb"
        self._min_media_bytes = media_guard.min_media_bytes(options.get(size_key))
        # Xoá watermark CHỈ ở nhánh ảnh. Clip Veo không mang watermark Gemini,
        # và alpha template ở đây là của logo ảnh — đem soi từng khung video vừa
        # vô nghĩa vừa tốn hàng phút mỗi clip.
        self._clean_watermark = (kind == "image"
                                 and bool(options.get("remove_watermark", True))
                                 and watermark.available())
        if kind == "image" and bool(options.get("remove_watermark", True))                 and not self._clean_watermark:
            self._log(f"[{actual_name}] KHÔNG xoá được watermark: thiếu alpha "
                      f"template trong {watermark.VENDOR_DIR}")
        sweep_every = max(0.0, float(options.get("media_sweep_seconds") or 0.0))
        stall_timeout = max(30.0, float(options.get("stall_timeout_seconds") or 120.0))
        busy_multiplier = max(1.0, float(options.get("stall_busy_multiplier") or 1.0))
        max_recoveries = max(0, int(options.get("max_stall_recoveries") or 0))
        fail_streak_trigger = max(0, int(options.get("fail_streak_rotate") or 0))
        max_attempts = max(1, int(options.get("api_max_attempts") or 2))
        # Flow báo xong nhưng URL media chưa sẵn sàng là chuyện thường: thử tải
        # lại vài lượt. Quá ngưỡng thì đó là clip hỏng thật (khung đen, file tí
        # hon), phải xếp lại hàng chứ không được ôm mãi một job không bao giờ ra.
        download_attempts = max(1, int(options.get("api_download_attempts") or 5))
        # Trần thời gian sống của MỘT job. Flow thỉnh thoảng nuốt hẳn một media:
        # checkStatus không còn nhắc tới nó, hoặc nó nằm PENDING mãi mãi. Điều
        # kiện thoát của vòng chạy là "hàng đợi rỗng VÀ không còn job nào bay",
        # nên chỉ một job như thế là cả lô không bao giờ kết thúc — kể cả khi mọi
        # prompt còn lại đã xong. Quá hạn thì coi như hỏng và xếp lại hàng.
        job_timeout = max(60.0, float(options.get("api_job_timeout_seconds") or 900.0))
        nav_timeout = max(5.0, float(options.get("navigation_timeout_seconds") or 60.0))
        flow_url = self._normalize_url(
            str(options.get("flow_url") or "https://labs.google/fx/vi/tools/flow")
        ).rstrip("/")
        create_new = bool(options.get("create_new_project", True))

        numbers = [number for number, _ in prompts]
        self._log(f"[{actual_name}] Flow API {model} ({model_key}): "
                  f"{len(prompts)} prompt #{numbers[0]}-#{numbers[-1]}")
        self._log(f"[{actual_name}] Random delay mỗi lần gửi prompt: "
                  f"{self._step_delay_min_s:.3f}-{self._step_delay_max_s:.3f}s")

        await self._ensure_flow_page(flow_url, nav_timeout)
        project_id = await self._resolve_project(
            actual_name=actual_name, create_new=create_new, warm=warm)
        self._warm_project_id = project_id
        self._warm_profile_id = profile_id

        character_ids: list[str] = []
        character_labels: list[str] = []
        for path, label in pending_images:
            character_ids.append(
                await self._upload_character(path, project_id, actual_name))
            character_labels.append(str(label or pathlib.Path(path).stem))
        if character_ids:
            # Tên nhân vật KHÔNG đi vào payload (API chỉ nhận mediaId), nên nói
            # thẳng trong log để người dùng biết phải tự mô tả nhân vật trong
            # prompt thay vì gọi tên và chờ Flow tự hiểu.
            self._log(
                f"[{actual_name}] {len(character_ids)} ảnh nhân vật "
                f"({', '.join(character_labels)}) -> "
                f"{'khung hình đầu' if image_role == 'start_image' else 'reference'}"
                f", khoá model {model_key}")

        # Ảnh nhân vật gắn cho CẢ NODE, nhưng mỗi prompt lại chỉ diễn một vài
        # nhân vật. Kèm cả ba ảnh vào một prompt chỉ nói về A là đưa cho Flow hai
        # khuôn mặt nó không được yêu cầu vẽ — và nó vẫn nhét vào khung hình. Nên
        # danh sách ảnh được chốt lại cho TỪNG prompt, ngay trước lúc gửi.
        character_slots = list(zip(character_labels, character_ids))
        match_by_name = bool(options.get("match_character_names", True))
        if character_slots and match_by_name:
            self._log(f"[{actual_name}] Chỉ gửi ảnh nhân vật cho prompt có gọi "
                      f"tên: {', '.join(character_labels)}")
        # Khoá model đi theo NHÁNH đầu vào, mà nhánh giờ đổi theo từng prompt:
        # prompt không gọi tên ai thì không kèm ảnh nào, phải quay về khoá t2v.
        # Gửi khoá r2v/i2v kèm danh sách ảnh rỗng là tự chuốc lỗi.
        model_key_t2v = self._resolve_model(
            model, aspect, image_count=0, image_role=image_role)[1]

        expected = set(numbers)
        prompt_by_number = dict(prompts)
        # Nhặt lại thứ đã có sẵn trên đĩa: một lần thử trước có thể đã tải xong
        # vài số, chạy lại chúng chỉ tốn quota.
        saved: dict[int, str] = {}
        # Một lượt quét thư mục cho cả lô. ``numbered_media_index`` cũng lọc sẵn
        # theo đuôi media thật: một lần chạy đường DOM trước đó có thể bỏ lại
        # ``7.mp4.crdownload`` (Chrome tải dở), và nếu tính nó là file của số 7
        # thì số đó bị đánh dấu xong mà chẳng có video nào.
        disk_index = media_guard.numbered_media_index(output)
        for number in numbers:
            for candidate in disk_index.get(int(number), ()):
                if media_guard.is_usable_media(candidate, self._min_media_bytes):
                    saved[number] = str(candidate)
                    break
        if saved:
            self._log(f"[{actual_name}] Đã có sẵn {len(saved)} file, bỏ qua: "
                      f"{sorted(saved)[:12]}")

        todo: deque[tuple[int, str]] = deque(
            (number, prompt) for number, prompt in prompts if number not in saved)
        # Tổng số prompt profile này đã nhận. Có ``pull`` thì con số này LỚN DẦN
        # trong lúc chạy, nên mọi báo cáo tiến độ phải đọc nó chứ không đọc
        # ``len(prompts)`` (kích thước lô đầu tiên).
        total_assigned = len(prompts)
        inflight: dict[int, _Job] = {}
        attempts: dict[int, int] = {}
        dead: dict[int, str] = {}
        finished = len(saved)
        failed_total = 0
        fail_streak = 0
        recovery_count = 0
        last_save_at = time.monotonic()
        last_sweep_at = time.monotonic()
        # Không được đợi gửi đủ ``api_concurrency`` mới hỏi trạng thái. Một
        # request video thật mất vài giây; với mặc định 30, media đầu có thể đã
        # render xong từ lâu nhưng id vẫn chỉ nằm trong RAM. Nếu app bị dừng
        # trước khi vòng gửi đầy, không có lượt poll/download nào diễn ra.
        last_status_poll_at = time.monotonic()

        submit = self._submit_video if kind == "video" else self._submit_image

        async def refill_from_pool() -> int:
            """Xin thêm prompt từ hàng chờ chung cho đúng số chỗ đang trống.

            Chỉ xin phần LẤP ĐẦY ``concurrency``: giữ lại nhiều hơn thế là quay
            về đúng cái tật cũ — prompt nằm chờ trong một profile trong khi
            profile khác đã rảnh.
            """
            nonlocal total_assigned
            if pull is None:
                return 0
            free = concurrency - len(inflight) - len(todo)
            if free <= 0:
                return 0
            try:
                extra = await pull(free)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                detail = re.sub(r"\s+", " ", str(exc)).strip()[:160]
                self._log(f"[{actual_name}] Xin thêm prompt lỗi, bỏ qua lượt "
                          f"này: {detail}")
                return 0
            added: list[int] = []
            for number, prompt in extra or ():
                number = int(number)
                if number in expected:
                    continue
                expected.add(number)
                prompt_by_number[number] = prompt
                todo.append((number, prompt))
                added.append(number)
            if added:
                total_assigned += len(added)
                self._log(f"[{actual_name}] Nhận thêm {len(added)} prompt từ hàng "
                          f"chờ chung (đang chạy {len(inflight)}/{concurrency}): "
                          f"{added[:12]}")
            return len(added)

        async def rotate_ip(reason: str) -> None:
            nonlocal recovery_count, last_save_at
            # Đếm lần can thiệp TRƯỚC khi biết có VPN hay không. Không có VPN thì
            # đường API chẳng còn bậc tự chữa nào; nếu lượt đó không tính vào
            # trần thì ``max_stall_recoveries`` vĩnh viễn không chạm được và vòng
            # lặp chỉ đặt lại đồng hồ rồi quay tiếp — profile không bao giờ được
            # trả về cho executor đóng hẳn và mở lại.
            recovery_count += 1
            if self._stall_recovery_cb is None:
                self._log(f"[{actual_name}] {reason} nhưng không có VPN để đổi IP "
                          f"(lần {recovery_count})")
                last_save_at = time.monotonic()
                return
            self._log(f"[{actual_name}] {reason} -> đổi IP (lần {recovery_count})")
            await self._stall_recovery_cb()
            # Đổi IP xong coi như vừa có tiến triển: đừng để đồng hồ kẹt cũ bắn
            # liên tiếp trước khi IP mới kịp có tác dụng.
            last_save_at = time.monotonic()

        while True:
            self._check_cancelled()

            # 1) Nạp thêm job cho tới khi đủ mức chạy song song. Hàng chờ
            # RIÊNG của lô cạn thì xin tiếp từ hàng chờ CHUNG, nên số chỗ song
            # song luôn được lấp đầy chừng nào cả node còn việc.
            if len(inflight) + len(todo) < concurrency:
                await refill_from_pool()
            while todo and len(inflight) < concurrency:
                number, prompt = todo.popleft()
                attempts[number] = attempts.get(number, 0) + 1
                job_slots = (characters_named_in(prompt, character_slots)
                             if match_by_name else character_slots)
                job_ids = [media_id for _label, media_id in job_slots]
                kept_ids = set(job_ids)
                dropped = [label for label, media_id in character_slots
                           if media_id not in kept_ids]
                if dropped:
                    kept = ", ".join(label for label, _ in job_slots)
                    self._log(f"[{actual_name}] #{number} không gọi tên "
                              f"{', '.join(dropped)} -> không gửi ảnh; còn lại: "
                              f"{kept or 'không nhân vật nào'}")
                await self._flow_step_delay(actual_name, f"gửi prompt #{number}")
                try:
                    entry = await submit(
                        number=number, prompt=prompt, project_id=project_id,
                        model_key=model_key if job_ids else model_key_t2v,
                        aspect=aspect,
                        character_ids=job_ids,
                        **({"start_image": image_role == "start_image"}
                           if kind == "video" else {}))
                except asyncio.CancelledError:
                    raise
                except FlowModelKeyMissing:
                    raise
                except FlowApiError as exc:
                    failed_total += 1
                    message = re.sub(r"\s+", " ", str(exc)).strip()[:220]
                    # Phân loại theo mã lấy từ body CÒN NGUYÊN, không theo
                    # ``message`` đã cắt: với nhánh ảnh, mã bộ lọc luôn nằm sau
                    # mốc cắt nên phân loại theo ``message`` thì lỗi nội dung bị
                    # đọc nhầm thành lỗi hạ tầng — đốt hết lượt thử với đúng
                    # prompt Google vừa từ chối, rồi rơi vào hàng lỗi thường
                    # thay vì được gửi sang GPT viết lại như nhánh video.
                    reason_code = error_reason(exc.body)
                    if reason_code and reason_code not in message:
                        message = f"{message[:200]} [{reason_code}]"
                    verdict = f"{reason_code} {message}".strip()
                    if is_not_found_failure(verdict, status=exc.status):
                        dead[number] = message
                        self.terminal_errors[number] = message
                        self._log(f"[{actual_name}] #{number} dính 404 -> đưa "
                                  "thẳng vào hàng lỗi, không thử lại")
                        continue
                    if is_model_access_failure(verdict):
                        dead[number] = message
                        self.terminal_errors[number] = message
                        self._log(
                            f"[{actual_name}] #{number} SAI KHOA MODEL: gói của "
                            f"tài khoản này không mở {reason_code or message[:120]}"
                            " -> sửa flow.model_keys trong cài đặt, thử lại vô ích")
                        continue
                    if is_permanent_failure(verdict):
                        dead[number] = message
                        self.blocked[number] = message
                        self._log(f"[{actual_name}] #{number} bị Google từ chối "
                                  f"vì nội dung prompt ({reason_code or message[:150]})"
                                  " -> bỏ hẳn, chờ GPT viết lại prompt")
                        continue
                    fail_streak += 1
                    if attempts[number] >= max_attempts:
                        dead[number] = message
                        self._log(f"[{actual_name}] #{number} bỏ sau "
                                  f"{attempts[number]} lần: {message}")
                    else:
                        todo.append((number, prompt))
                        self._log(f"[{actual_name}] #{number} gửi lỗi "
                                  f"(lần {attempts[number]}/{max_attempts}): {message}")
                    if exc.status in (401, 403, 429) or exc.status >= 500:
                        # Google đang chặn chứ không phải payload sai: nghỉ một
                        # nhịp thay vì bắn tiếp cả hàng đợi vào tường.
                        await asyncio.sleep(min(30.0, 3.0 * attempts[number]))
                    break
                job = _Job(number, prompt, entry, attempts[number])

                # ``flowMedia:batchGenerateImages`` là lời gọi đồng bộ: phản hồi
                # submit đã chứa ảnh hoàn chỉnh cùng signed URL. Nếu vẫn nhét nó
                # vào ``inflight`` như video, vòng ``while`` này sẽ tiếp tục gửi
                # cho tới khi đủ ``api_concurrency`` (mặc định 30) rồi mới xuống
                # phần download. Một request ảnh thực tế có thể mất 20-30 giây,
                # nên ảnh đầu nằm chờ trên Flow hàng chục phút; dừng node giữa
                # chừng để lại đúng cảnh "trang có nhiều ảnh, thư mục chỉ có
                # checkpoint". Tải ảnh hoàn tất ngay tại đây, trước prompt kế.
                if (kind == "image"
                        and _status_kind(_entry_status(entry)) == "ready"):
                    try:
                        path = await self._download(
                            job, entry, output, actual_name, video=False)
                    except FlowApiError as exc:
                        if not is_not_found_failure(str(exc), status=exc.status):
                            raise
                        failed_total += 1
                        reason = re.sub(r"\s+", " ", str(exc)).strip()[:220]
                        dead[number] = reason
                        self.terminal_errors[number] = reason
                        self._log(
                            f"[{actual_name}] #{number} tải dính 404 -> đưa "
                            "thẳng vào hàng lỗi, không tải/gửi lại")
                        continue
                    if path is not None:
                        saved[number] = path
                        finished += 1
                        fail_streak = 0
                        last_save_at = time.monotonic()
                        self._progress(
                            profile_id=profile_id, profile=actual_name,
                            active=len(inflight), finished=finished,
                            failed=failed_total, saved=len(saved),
                            total=total_assigned,
                        )
                        continue
                    # Lỗi tải tạm thời vẫn giữ job để nhánh retry chung bên dưới
                    # thử lại signed URL, tuyệt đối không gửi prompt/quota mới.
                    job.misses = 1

                inflight[number] = job
                # KHÔNG reset ``fail_streak`` ở đây: gửi được prompt đi không
                # chứng minh gì cả, Flow vẫn nhận request rồi trả Failed hàng
                # loạt khi nó chặn IP. Chỉ một file tải về mới cắt được chuỗi.
                # Reset ở đây thì chuỗi không bao giờ vượt quá ``concurrency``
                # (mỗi lượt gửi lại xoá sạch), tức mặc định 5 job song song với
                # ngưỡng 7 làm bậc đổi IP nhanh này chết hẳn.

                # Xen một lượt poll khi riêng thời gian submit đã dài hơn nhịp
                # kiểm tra. Ta không hạ mức song song: các job ACTIVE vẫn nằm
                # trong ``inflight`` và vòng sau tiếp tục nạp tới trần. Chỉ có
                # clip đã xong được tải ngay thay vì chờ prompt thứ 30.
                if (kind == "video"
                        and time.monotonic() - last_status_poll_at
                        >= check_interval):
                    break

            if not todo and not inflight:
                # Hết việc trong tay không có nghĩa là hết việc: hỏi hàng chờ
                # chung một lượt cuối trước khi trả profile về cho executor.
                if await refill_from_pool():
                    continue
                break

            # 2) Chờ PHẦN CÒN LẠI của một nhịp rồi hỏi trạng thái cả loạt.
            # Thời gian đã tốn cho submit cũng phải được tính; ngủ nguyên thêm
            # một ``check_interval`` vừa chậm tải vừa tái tạo lỗi ở trên.
            elapsed_since_poll = max(
                0.0, time.monotonic() - last_status_poll_at)
            remaining_to_poll = max(0.0, check_interval - elapsed_since_poll)
            if remaining_to_poll:
                await asyncio.sleep(remaining_to_poll)
            self._check_cancelled()

            if inflight:
                last_status_poll_at = time.monotonic()
                try:
                    statuses = await self._check_status(list(inflight.values()))
                except asyncio.CancelledError:
                    raise
                except FlowApiError as exc:
                    message = re.sub(r"\s+", " ", str(exc)).strip()[:220]
                    if is_not_found_failure(message, status=exc.status):
                        affected = list(inflight.items())
                        inflight.clear()
                        failed_total += len(affected)
                        for number, _job in affected:
                            reason = f"hỏi trạng thái Flow: HTTP 404 ({message})"
                            dead[number] = reason
                            self.terminal_errors[number] = reason
                        self._log(
                            f"[{actual_name}] hỏi trạng thái dính 404 -> đưa "
                            f"thẳng {len(affected)} job vào hàng lỗi, không thử lại")
                    else:
                        self._log(
                            f"[{actual_name}] Hỏi trạng thái lỗi, thử lại lượt sau: "
                            f"{message[:180]}")
                    statuses = {}

                ready: list[tuple[int, _Job, dict]] = []
                for number, job in list(inflight.items()):
                    entry = statuses.get(job.media_id)
                    if entry is None:
                        continue
                    state = _status_kind(_entry_status(entry))
                    if state == "failed":
                        inflight.pop(number, None)
                        failed_total += 1
                        reason = _entry_error(entry) or "Flow báo job hỏng"
                        if is_not_found_failure(reason):
                            dead[number] = reason
                            self.terminal_errors[number] = reason
                            self._log(f"[{actual_name}] #{number} dính 404 -> đưa "
                                      "thẳng vào hàng lỗi, không thử lại")
                            continue
                        if is_model_access_failure(reason):
                            dead[number] = reason
                            self.terminal_errors[number] = reason
                            self._log(
                                f"[{actual_name}] #{number} SAI KHOA MODEL: gói "
                                f"của tài khoản này không mở {reason[:120]}"
                                " -> sửa flow.model_keys, thử lại vô ích")
                            continue
                        if is_permanent_failure(reason):
                            # Bộ lọc nội dung đọc chính chữ trong prompt: gửi lại
                            # y hệt thì lần nào cũng trượt, ở profile nào cũng
                            # trượt. Bỏ ngay, đừng đốt hết lượt thử rồi mới bỏ.
                            #
                            # Cũng KHÔNG tính vào ``fail_streak``: chuỗi đó là để
                            # phát hiện Flow đang chặn IP, mà đây không phải lỗi
                            # IP — đếm vào là tự chuốc những lần đổi IP vô nghĩa.
                            dead[number] = reason
                            self.blocked[number] = reason
                            self._log(f"[{actual_name}] #{number} bị Google từ "
                                      f"chối vì nội dung prompt ({reason[:120]})"
                                      " -> bỏ hẳn, thử lại cũng vô ích")
                            continue
                        fail_streak += 1
                        if attempts.get(number, 1) >= max_attempts:
                            dead[number] = reason
                            self._log(f"[{actual_name}] #{number} hỏng hẳn sau "
                                      f"{attempts.get(number)} lần: {reason[:160]}")
                        else:
                            todo.append((number, job.prompt))
                            self._log(f"[{actual_name}] #{number} hỏng "
                                      f"({reason[:120]}) -> xếp lại hàng")
                        continue
                    if state != "ready":
                        continue
                    ready.append((number, job, entry))

                # Tải SONG SONG. Với 30 job chạy cùng lúc, một lượt hỏi
                # trạng thái có thể trả về cả chục clip đã xong; tải lần lượt
                # thì suốt thời gian đó không ai hỏi trạng thái và cũng không
                # prompt mới nào được gửi đi. Trần riêng cho khâu tải, không
                # dùng chung ``concurrency``: mỗi file được giữ trọn trong RAM
                # trước khi ghi ra đĩa, nên 30 video cùng lúc là hàng trăm MB.
                downloaded: dict[int, str | None] = {}
                download_404: dict[int, str] = {}
                if ready:
                    gate = asyncio.Semaphore(min(MAX_PARALLEL_DOWNLOADS, len(ready)))

                    async def fetch_one(job=None, entry=None):
                        async with gate:
                            return await self._download(
                                job, entry, output, actual_name,
                                video=(kind == "video"))

                    results = await asyncio.gather(
                        *(fetch_one(job=job, entry=entry) for _, job, entry in ready),
                        return_exceptions=True)
                    for (number, _job, _entry), result in zip(ready, results):
                        if isinstance(result, asyncio.CancelledError):
                            raise result
                        if (isinstance(result, FlowApiError)
                                and is_not_found_failure(
                                    str(result), status=result.status)):
                            download_404[number] = re.sub(
                                r"\s+", " ", str(result)).strip()[:220]
                            downloaded[number] = None
                            continue
                        if isinstance(result, BaseException):
                            self._log(
                                f"[{actual_name}] #{number} tải lỗi: "
                                f"{re.sub(r'  +', ' ', str(result)).strip()[:150]}")
                            result = None
                        downloaded[number] = result

                for number, job, _entry in ready:
                    if number in download_404:
                        inflight.pop(number, None)
                        failed_total += 1
                        reason = download_404[number]
                        dead[number] = reason
                        self.terminal_errors[number] = reason
                        self._log(f"[{actual_name}] #{number} tải dính 404 -> đưa "
                                  "thẳng vào hàng lỗi, không tải/gửi lại")
                        continue
                    path = downloaded.get(number)
                    if path is None:
                        job.misses += 1
                        if job.misses < download_attempts:
                            continue      # chưa sẵn sàng, lượt sau tải lại
                        inflight.pop(number, None)
                        failed_total += 1
                        fail_streak += 1
                        reason = (f"Flow báo xong nhưng {job.misses} lần tải đều "
                                  "không ra file dùng được")
                        if attempts.get(number, 1) >= max_attempts:
                            dead[number] = reason
                            self._log(f"[{actual_name}] #{number} bỏ: {reason}")
                        else:
                            todo.append((number, job.prompt))
                            self._log(f"[{actual_name}] #{number} {reason} "
                                      "-> xếp lại hàng")
                        continue
                    inflight.pop(number, None)
                    saved[number] = path
                    finished += 1
                    fail_streak = 0
                    last_save_at = time.monotonic()

            now_mono = time.monotonic()

            # 2b) Job quá hạn thì phải RỜI hàng. Một media Flow im lặng bỏ rơi
            # không bao giờ xuất hiện lại trong checkStatus, nên không có nhánh
            # nào ở trên đụng tới nó: nó chiếm một suất chạy song song và giữ
            # ``inflight`` khác rỗng mãi mãi. Thang phục hồi cũng không gỡ được
            # vì đổi IP không làm Flow nhớ lại job đã mất.
            for number, job in list(inflight.items()):
                if now_mono - job.started_at < job_timeout:
                    continue
                inflight.pop(number, None)
                failed_total += 1
                fail_streak += 1
                reason = f"Flow không trả kết quả sau {job_timeout:.0f}s"
                if attempts.get(number, 1) >= max_attempts:
                    dead[number] = reason
                    self._log(f"[{actual_name}] #{number} bỏ sau "
                              f"{attempts.get(number)} lần: {reason}")
                else:
                    todo.append((number, job.prompt))
                    self._log(f"[{actual_name}] #{number} {reason} -> xếp lại hàng")

            self._progress(
                profile_id=profile_id, profile=actual_name,
                active=len(inflight), finished=finished, failed=failed_total,
                saved=len(saved), total=total_assigned,
            )

            # 3) Soi lại thư mục: một file 30 KB tải lúc 3h sáng phải bị phát
            # hiện ngay lượt sau chứ không phải đợi cả node xong.
            if sweep_every > 0 and now_mono - last_sweep_at >= sweep_every:
                last_sweep_at = now_mono
                for number in self.sweep_bad_media(saved, output, expected, actual_name):
                    prompt = prompt_by_number.get(number)
                    if prompt is not None and number not in inflight:
                        todo.append((number, prompt))
                        finished = max(0, finished - 1)

            # 4) Thang phục hồi. Đường API không có gì để "reload" — job hỏng
            # hàng loạt hoặc im lặng quá lâu chỉ có một nghĩa: IP này đang bị
            # Flow từ chối.
            if fail_streak_trigger and fail_streak >= fail_streak_trigger:
                streak = fail_streak
                fail_streak = 0
                if max_recoveries and recovery_count >= max_recoveries:
                    raise FlowSetupTimeout(
                        f"{streak} job hỏng liên tiếp sau {recovery_count} lần đổi IP "
                        "-> cần đóng hẳn profile và mở lại")
                await rotate_ip(f"{streak} job hỏng liên tiếp")
                continue

            quiet_for = now_mono - last_save_at
            limit = stall_timeout * (busy_multiplier if inflight else 1.0)
            if quiet_for >= limit:
                if max_recoveries and recovery_count >= max_recoveries:
                    raise FlowSetupTimeout(
                        f"Im lặng {quiet_for:.0f}s sau {recovery_count} lần đổi IP "
                        "-> cần đóng hẳn profile và mở lại")
                await rotate_ip(f"Không có file mới trong {quiet_for:.0f}s")

        # Lượt soi cuối trước khi trả kết quả, y như đường DOM: executor lấy
        # ``saved`` làm sự thật cuối cùng (nó ``publish`` thẳng ra đầu ra của
        # node), nên không bao giờ được báo "xong" cho một số mà file thật đã
        # hỏng sau lúc tải — số đó phải nằm trong danh sách thiếu để chạy lại.
        self.sweep_bad_media(saved, output, expected, actual_name)
        if self._clean_watermark:
            await asyncio.to_thread(
                watermark.retry_deferred,
                lambda message: self._log(f"[{actual_name}] {message}"))
        finished = min(finished, len(saved))
        self._progress(
            profile_id=profile_id, profile=actual_name,
            active=0, finished=finished, failed=failed_total,
            saved=len(saved), total=total_assigned,
        )
        missing = sorted(expected - set(saved))
        if missing:
            detail = "; ".join(f"#{number}: {dead.get(number, 'chưa xong')}"
                               for number in missing[:6])
            self._log(f"[{actual_name}] Thiếu {len(missing)}/{total_assigned} file "
                      f"({detail})")
            blocked_here = sorted(n for n in missing if n in self.blocked)
            if blocked_here:
                self._log(f"[{actual_name}] {len(blocked_here)} số bị bộ lọc nội "
                          f"dung của Google chặn, phải sửa prompt mới chạy được: "
                          f"{blocked_here[:12]}")
            not_found_here = sorted(
                n for n in missing if n in self.terminal_errors)
            if not_found_here:
                self._log(f"[{actual_name}] {len(not_found_here)} số dính 404 đã "
                          f"vào hàng lỗi, không thử lại: {not_found_here[:12]}")
        else:
            self._log(f"[{actual_name}] Xong đủ {len(saved)}/{total_assigned} file")
        return saved
