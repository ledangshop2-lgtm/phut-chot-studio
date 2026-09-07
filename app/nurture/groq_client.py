"""Gọi Groq Cloud (endpoint tương thích OpenAI) cho phần Nuôi kênh.

Ba điểm cố ý:

* **Key mượn từ dự án VOICE.** Xem ``voice_keys.py``: VOICE đã lưu sẵn key Groq
  (mã hoá DPAPI) và node SRT vẫn đang dùng chính nó. Bắt nhập lại lần nữa chỉ
  tạo ra hai bản dễ lệch nhau. Key nhập tay trong Cài đặt là phần CỘNG THÊM.
* **Model bốc ngẫu nhiên mỗi lượt.** Yêu cầu là "chọn 1 model bất kỳ", nhưng nó
  còn có tác dụng thật: cùng một model viết hàng trăm comment thì các câu bắt
  đầu giống nhau đến mức đọc là biết. Đổi model liên tục làm văn phong lệch đi.
* **Xoay key và tự lùi khi 429.** Rate-limit là chuyện thường trực; hết key mới
  chịu thua chứ không hỏng cả phiên nuôi vì một cú 429.
"""
from __future__ import annotations

import asyncio
import json
import random
import re

import httpx

from app.core.logging_setup import get_logger

from .voice_keys import keys_from_voice

log = get_logger("nurture-groq")

# Groq phục vụ cả model phân loại/kiểm duyệt/nghe-nói. Chúng KHÔNG viết được
# comment: hỏi guard model một câu thì nó trả về nhãn "safe/unsafe", còn
# whisper/orpheus thì thậm chí không nhận endpoint chat. Lọc sẵn để danh sách
# lấy về từ /models không lẫn thứ dùng sai chỗ.
# Kiểm chứng 2026-08-15 trên tài khoản thật: /models trả 15 dòng, 5 dòng dưới
# đây bị loại (2 prompt-guard, 1 gpt-oss-safeguard, 2 whisper) cộng orpheus.
_NOT_CHAT = ("guard", "whisper", "tts", "embed", "moderation", "orpheus")


# Model biết suy luận (kiểm chứng 2026-08-15: qwen/qwen3.6-27b) trả kèm nguyên
# một khối nháp trước câu trả lời. Dán thẳng khối đó lên YouTube thì không chỉ
# lộ là bot — nó lộ luôn cả prompt. Cắt ở tầng client cho mọi model, vì tham số
# tắt suy luận không phải model nào cũng nhận.
_THINK_RE = re.compile(
    r"<(think|thinking|reasoning)\b[^>]*>.*?</\1>", re.I | re.S)
_OPEN_THINK_RE = re.compile(r"<(think|thinking|reasoning)\b[^>]*>", re.I)


class GroqError(RuntimeError):
    """Không gọi được Groq sau khi đã thử mọi key."""


def strip_reasoning(raw: str) -> str:
    """Bỏ khối suy luận, chỉ giữ câu trả lời thật.

    Khối bị cắt cụt vì chạm ``max_tokens`` (mở ``<think>`` mà không có thẻ đóng)
    nghĩa là model chưa kịp trả lời gì cả — trả về rỗng để bên gọi bỏ lượt, chứ
    đừng đăng nửa đoạn nháp.
    """
    text = _THINK_RE.sub("", str(raw or ""))
    if _OPEN_THINK_RE.search(text):
        tail = _OPEN_THINK_RE.split(text)[0]
        return tail.strip()
    return text.strip()


def is_chat_model(model_id: str) -> bool:
    name = str(model_id or "").lower()
    return bool(name) and not any(word in name for word in _NOT_CHAT)


class GroqClient:
    """Nhận cả AppConfig (để với tới key của VOICE) — xem ``resolve_keys``."""

    def __init__(self, cfg) -> None:
        self.app_cfg = cfg
        self.cfg = cfg.groq
        self._key_index = random.randrange(1000)   # mỗi lần chạy vào một key khác
        self._cached_keys: list[str] = []

    # -- key ----------------------------------------------------------------
    def resolve_keys(self, *, refresh: bool = False) -> list[str]:
        """Key của VOICE + key nhập tay, bỏ trùng, giữ nguyên thứ tự.

        Có nhớ đệm: mỗi lượt gọi mà đi giải mã DPAPI + đọc file lại một lần là
        phí, trong khi key thì hàng tháng mới đổi. ``refresh=True`` khi người
        dùng vừa lưu Cài đặt.
        """
        if self._cached_keys and not refresh:
            return self._cached_keys
        keys: list[str] = []
        if self.cfg.use_voice_keys:
            keys.extend(keys_from_voice(self.app_cfg))
        keys.extend(self.cfg.manual_keys())
        self._cached_keys = list(dict.fromkeys(keys))
        return self._cached_keys

    # -- chọn ---------------------------------------------------------------
    def pick_model(self) -> str:
        models = [m.strip() for m in (self.cfg.models or []) if str(m).strip()]
        if not models:
            raise GroqError(
                "Chưa khai model Groq nào trong Cài đặt → Groq (Nuôi kênh).")
        return random.choice(models)

    def _no_key_error(self) -> GroqError:
        where = ("Bật 'Dùng key Groq của VOICE' hoặc dán key vào Cài đặt → Groq."
                 if not self.cfg.use_voice_keys else
                 "VOICE chưa lưu key Groq nào — mở VOICE lưu key, hoặc dán key "
                 "thẳng vào Cài đặt → Groq.")
        return GroqError(f"Không có API key Groq nào dùng được. {where}")

    def _next_key(self, keys: list[str]) -> str:
        self._key_index += 1
        return keys[self._key_index % len(keys)]

    # -- gọi ----------------------------------------------------------------
    async def chat(self, system: str, user: str, *, model: str = "",
                   temperature: float | None = None,
                   max_tokens: int | None = None) -> str:
        """Một lượt chat, trả về nội dung text. Ném GroqError nếu thua hẳn."""
        keys = self.resolve_keys()
        if not keys:
            raise self._no_key_error()
        chosen = model or self.pick_model()
        body = {
            "model": chosen,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": (self.cfg.temperature if temperature is None
                            else float(temperature)),
            "max_tokens": int(self.cfg.max_tokens if max_tokens is None else max_tokens),
        }

        attempts = max(1, int(self.cfg.retries)) * max(1, len(keys))
        last = ""
        async with httpx.AsyncClient(timeout=self.cfg.timeout) as client:
            for attempt in range(attempts):
                key = self._next_key(keys)
                try:
                    resp = await client.post(
                        f"{self.cfg.base_url.rstrip('/')}/chat/completions",
                        headers={"Authorization": f"Bearer {key}",
                                 "Content-Type": "application/json"},
                        json=body,
                    )
                except httpx.HTTPError as exc:
                    last = f"lỗi mạng: {exc}"
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue

                if resp.status_code == 429:
                    # Key này hết lượt: sang key khác NGAY, đừng ngồi chờ.
                    last = "429 rate limit"
                    await asyncio.sleep(random.uniform(0.5, 2.0))
                    continue
                if resp.status_code >= 400:
                    last = f"HTTP {resp.status_code}: {resp.text[:200]}"
                    # 400/404 thường là tên model sai -> đổi model rồi thử lại.
                    if resp.status_code in (400, 404) and not model:
                        body["model"] = self.pick_model()
                    await asyncio.sleep(1.0)
                    continue

                try:
                    payload = resp.json()
                    text = payload["choices"][0]["message"]["content"]
                except Exception as exc:  # noqa: BLE001
                    last = f"đọc kết quả lỗi: {exc}"
                    continue
                answer = strip_reasoning(text)
                if not answer:
                    # Model suy luận hết sạch max_tokens mà chưa kịp trả lời.
                    # Nới hạn mức rồi thử lại thay vì trả về chuỗi rỗng.
                    last = f"{body['model']} chỉ trả về khối suy luận"
                    body["max_tokens"] = min(4096, int(body["max_tokens"]) * 3)
                    continue
                log.debug("groq %s -> %d ký tự", body["model"], len(answer))
                return answer

        raise GroqError(f"Groq không trả lời được ({last}).")

    def list_models(self, *, chat_only: bool = True) -> list[str]:
        """Hỏi thẳng Groq xem tài khoản này đang dùng được model nào.

        Gõ tay tên model là chỗ sai vặt tốn thời gian nhất: sai một ký tự thì
        lượt gọi trả 404 và phần nuôi lặng lẽ bỏ comment. Đồng bộ (không async)
        để nút trong cửa sổ Cài đặt gọi thẳng được.
        """
        keys = self.resolve_keys(refresh=True)
        if not keys:
            raise self._no_key_error()
        last = ""
        for key in keys:
            try:
                resp = httpx.get(f"{self.cfg.base_url.rstrip('/')}/models",
                                 headers={"Authorization": f"Bearer {key}"},
                                 timeout=self.cfg.timeout)
            except httpx.HTTPError as exc:
                last = str(exc)
                continue
            if resp.status_code >= 400:
                last = f"HTTP {resp.status_code}: {resp.text[:160]}"
                continue
            rows = (resp.json() or {}).get("data") or []
            names = sorted(str(r.get("id") or "") for r in rows if r.get("id"))
            return [n for n in names if not chat_only or is_chat_model(n)]
        raise GroqError(f"Không lấy được danh sách model ({last}).")

    async def chat_json(self, system: str, user: str, **kw) -> dict | list:
        """Như chat() nhưng cố đọc ra JSON.

        Model hay bọc JSON trong ```json … ``` hoặc kèm một câu dẫn. Cắt lấy
        đoạn trong cặp ngoặc ngoài cùng là cách gỡ gọn nhất mà không cần model
        phải ngoan.
        """
        raw = await self.chat(system, user, **kw)
        return parse_json_blob(raw)


def parse_json_blob(raw: str) -> dict | list:
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = text.split("```")[1] if "```" in text[3:] else text.strip("`")
        if text.lstrip().lower().startswith("json"):
            text = text.lstrip()[4:]
    text = text.strip()
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        pass
    for opener, closer in (("[", "]"), ("{", "}")):
        start, end = text.find(opener), text.rfind(closer)
        if 0 <= start < end:
            try:
                return json.loads(text[start:end + 1])
            except Exception:  # noqa: BLE001
                continue
    raise GroqError(f"Groq trả về không phải JSON: {text[:160]}")
