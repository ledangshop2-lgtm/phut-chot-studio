"""Nhịp thao tác giống người: nghỉ ngẫu nhiên, vuốt, chần chừ, gõ có lỗi.

Khác với node đăng video (ở đó dán cả cụm là ĐÚNG, vì không ai gõ tay 3000 ký tự
mô tả), phần nuôi kênh phải GÕ THẬT vào ô tìm kiếm: người ta gõ từ khoá bằng tay,
và YouTube còn theo dõi cả nhịp gõ để bung gợi ý. Dán một phát 25 ký tự vào ô
search là hành vi không người dùng nào có.
"""
from __future__ import annotations

import random

from app.core.logging_setup import get_logger

log = get_logger("nurture-human")

# Phím kề nhau trên QWERTY — dùng để gõ nhầm cho giống người rồi xoá đi.
_NEIGHBOURS = {
    "a": "sq", "b": "vn", "c": "xv", "d": "sf", "e": "wr", "f": "dg", "g": "fh",
    "h": "gj", "i": "uo", "j": "hk", "k": "jl", "l": "k", "m": "n", "n": "bm",
    "o": "ip", "p": "o", "q": "wa", "r": "et", "s": "ad", "t": "ry", "u": "yi",
    "v": "cb", "w": "qe", "x": "zc", "y": "tu", "z": "x",
}


class Human:
    """Bộ đếm nhịp dùng chung cho mọi thao tác trong một phiên nuôi."""

    def __init__(self, page, *, step_delay: tuple[float, float] = (0.7, 2.6),
                 enabled: bool = True) -> None:
        self.page = page
        low, high = float(step_delay[0]), float(step_delay[1])
        self.delay_min, self.delay_max = min(low, high), max(low, high)
        self.enabled = bool(enabled)

    # -- nghỉ ---------------------------------------------------------------
    async def pause(self, what: str = "", *, scale: float = 1.0) -> float:
        """Nghỉ ngẫu nhiên tới mili-giây trước một thao tác thật."""
        if not self.enabled:
            return 0.0
        low_ms = max(0, int(self.delay_min * 1000 * scale))
        high_ms = max(low_ms, int(self.delay_max * 1000 * scale))
        delay = random.randint(low_ms, high_ms) / 1000.0
        if delay <= 0:
            return 0.0
        if what:
            log.debug("nghỉ %.3fs -> %s", delay, what)
        await self.page.wait_for_timeout(int(delay * 1000))
        return delay

    async def hesitate(self, chance: float = 0.28) -> float:
        """Thỉnh thoảng khựng lâu hơn hẳn — đọc lại, phân vân, ngó chỗ khác.

        Một chuỗi delay lúc nào cũng nằm gọn trong [0.7s, 2.6s] là phân phối
        quá đều so với người thật; những cú dừng 4-9 giây rải rác mới là thứ
        làm biểu đồ thời gian trông có hồn.
        """
        if not self.enabled or random.random() > chance:
            return 0.0
        delay = random.uniform(3.5, 9.0)
        log.debug("chần chừ %.1fs", delay)
        await self.page.wait_for_timeout(int(delay * 1000))
        return delay

    # -- vuốt ---------------------------------------------------------------
    async def scroll(self, amount: int | None = None) -> int:
        """Một cú vuốt. Số âm = kéo ngược lên."""
        step = (random.randint(240, 900) if amount is None else int(amount))
        try:
            # Chia nhỏ thành vài nấc: bánh xe thật quay nhiều nấc liên tiếp chứ
            # không nhảy một phát đúng 700px.
            notches = random.randint(2, 5)
            for _ in range(notches):
                await self.page.mouse.wheel(0, int(step / notches))
                await self.page.wait_for_timeout(random.randint(40, 190))
        except Exception as exc:  # noqa: BLE001
            log.debug("vuốt bỏ qua: %s", exc)
        return step

    async def browse_scroll(self, rounds: tuple[int, int] = (2, 7)) -> int:
        """Vuốt lướt qua trang: xuống là chính, thỉnh thoảng kéo ngược lên."""
        total = random.randint(int(rounds[0]), int(rounds[1]))
        for index in range(total):
            if index and random.random() < 0.22:
                await self.scroll(-random.randint(150, 520))   # lỡ tay kéo lại
            else:
                await self.scroll()
            await self.pause(scale=random.uniform(0.4, 1.3))
            await self.hesitate(0.15)
        return total

    async def wiggle(self) -> None:
        """Rê chuột lòng vòng vài điểm — con trỏ đứng yên tuyệt đối là bất thường."""
        if not self.enabled or random.random() > 0.5:
            return
        try:
            for _ in range(random.randint(1, 3)):
                await self.page.mouse.move(random.randint(120, 1100),
                                           random.randint(120, 700),
                                           steps=random.randint(6, 20))
                await self.page.wait_for_timeout(random.randint(80, 400))
        except Exception as exc:  # noqa: BLE001
            log.debug("rê chuột bỏ qua: %s", exc)

    # -- gõ -----------------------------------------------------------------
    async def type_text(self, text: str, *, typo_chance: float = 0.06) -> None:
        """Gõ từng ký tự với nhịp lệch nhau, thỉnh thoảng gõ nhầm rồi xoá.

        Nhịp gõ đều tăm tắp là dấu hiệu máy dễ đo nhất trên một ô input, nên
        mỗi ký tự có delay riêng, và sau dấu cách thì nghỉ dài hơn một chút —
        đúng chỗ người thật ngập ngừng nghĩ chữ tiếp theo.
        """
        keyboard = self.page.keyboard
        for char in str(text):
            if self.enabled and char.isalpha() and random.random() < typo_chance:
                wrong = _NEIGHBOURS.get(char.lower())
                if wrong:
                    await keyboard.type(random.choice(wrong))
                    await self.page.wait_for_timeout(random.randint(120, 420))
                    await keyboard.press("Backspace")
                    await self.page.wait_for_timeout(random.randint(90, 260))
            await keyboard.type(char)
            if not self.enabled:
                continue
            gap = random.uniform(0.05, 0.19)
            if char == " ":
                gap += random.uniform(0.0, 0.28)
            if random.random() < 0.05:              # thỉnh thoảng khựng giữa chừng
                gap += random.uniform(0.4, 1.4)
            await self.page.wait_for_timeout(int(gap * 1000))

    # -- bấm ----------------------------------------------------------------
    async def click(self, locator, *, what: str = "") -> bool:
        """Rê tới, khựng một nhịp, rồi mới bấm."""
        try:
            await locator.scroll_into_view_if_needed(timeout=6000)
            try:
                await locator.hover(timeout=4000)
            except Exception:  # noqa: BLE001
                pass
            await self.pause(what or "bấm", scale=0.6)
            await locator.click(timeout=15000)
            return True
        except Exception as exc:  # noqa: BLE001
            log.debug("bấm %s lỗi: %s", what or "?", exc)
            return False


def roll(chance: float) -> bool:
    """True với xác suất ``chance`` (0..1). Đặt riêng để test khoá được."""
    return random.random() < max(0.0, min(1.0, float(chance)))


def pick_watch_seconds(duration: float, percent: tuple[float, float],
                       cap: tuple[float, float],
                       fixed: tuple[float, float] | None = None) -> float:
    """Xem bao lâu: theo số giây cố định, hoặc theo % độ dài video.

    ``fixed`` khác 0 thì đó là luật: xem đúng ngần ấy giây đầu rồi nhảy sang
    video khác (video ngắn hơn thì xem hết). Để 0 thì quay về cách cũ — bám theo
    % độ dài, vì xem đúng 300 giây ở cả video 2 phút lẫn video 3 tiếng là hành vi
    không ai có. Không đo được độ dài thì rơi về chính khoảng chặn.
    """
    if fixed:
        low, high = float(fixed[0]), float(fixed[1])
        if max(low, high) > 0:
            seconds = random.uniform(min(low, high), max(low, high))
            # Video ngắn hơn cửa sổ xem thì xem hết, không chờ quá phần cuối.
            return float(min(seconds, duration) if duration and duration > 0 else seconds)
    low_cap, high_cap = float(cap[0]), float(cap[1])
    if duration and duration > 0:
        share = random.uniform(float(percent[0]), float(percent[1]))
        seconds = duration * share
    else:
        seconds = random.uniform(low_cap, high_cap)
    return float(max(min(low_cap, high_cap), min(seconds, max(low_cap, high_cap))))
