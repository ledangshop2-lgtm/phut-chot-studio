"""Urban VPN stall recovery for Flow GPM profiles.

There is no periodic/background rotation. The current Flow profile requests an IP
change only after it still has missing assigned outputs and has produced no newly
downloaded numbered media for the configured stall timeout (300s by default).
VPN/IP checks use short-lived pages in the same BrowserContext and never navigate
the explicit Flow page itself.

Selectors/URLs below come from the verified ``urban_vpn_report.md`` supplied with
this project (Urban VPN Proxy 5.14.0, checked 2026-08-08).
"""
from __future__ import annotations

import asyncio
import json
import random
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable

from playwright.async_api import BrowserContext, Page

from app.core.config import AppConfig, DEFAULT_VPN_COUNTRIES
from app.core.logging_setup import get_logger

log = get_logger("urban_vpn")

URBAN_VPN_EXT_ID = "eppiocemhmnlbhjplcgkofciiegomcon"
URBAN_VPN_POPUP_URL = (
    f"chrome-extension://{URBAN_VPN_EXT_ID}/popup/index.html"
)
URBAN_VPN_MANIFEST_URL = f"chrome-extension://{URBAN_VPN_EXT_ID}/manifest.json"

# Verified selectors from urban_vpn_report.md.
SEL_STATUS_TEXT = ".connection-state__status-text"
SEL_COUNTRY_NAME = ".location-view__name"
SEL_LOCATION_WRAPPER = ".location-selector-wrapper"
SEL_SEARCH_INPUT = ".location-selector-input__native"
SEL_OPTION_NAME = ".selector-option__name"
SEL_INACCESSIBLE = ".location-view__inaccessible"

# Kiểm chứng 2026-08-19 bằng cách đọc thẳng popup/build.js của tiện ích trên
# profile GPM "Flow 002": nút bật/tắt là <button class="play-button">, mang thêm
# "play-button--playing" khi ĐANG kết nối và "play-button--loading" khi đang
# chuyển trạng thái (bấm lúc loading bị chính component bỏ qua). Chữ trạng thái
# trong .connection-state__status-text chỉ nhận đúng 4 giá trị dưới đây.
SEL_PLAY_BUTTON = "button.play-button"
SEL_PLAY_BUTTON_LOADING = "button.play-button.play-button--loading"
# Popup dừng ở màn hình xin đồng ý "Advanced Protection" khi profile chưa từng
# bật VPN: lúc đó không có .connection-state__status-text nào để mà đọc.
SEL_CONSENT_LAYOUT = ".consent-layout"

STATUS_CONNECTED = "Connected"
STATUS_CONNECTING = "Connecting"
STATUS_DISCONNECTING = "Disconnecting"
STATUS_NOT_CONNECTED = "Not connected"
VPN_IS_ON = {STATUS_CONNECTED, STATUS_CONNECTING}

DISCONNECT_TIMEOUT_SECONDS = 40

POPUP_LOAD_TIMEOUT_MS = 30_000
MANIFEST_TIMEOUT_MS = 5_000
CONNECT_TIMEOUT_SECONDS = 30
SEARCH_WAIT_SECONDS = 1.0
CLICK_SETTLE_SECONDS = 3.0
IP_VERIFY_TIMEOUT_MS = 15_000

COUNTRY_ISO = {
    # Nhóm ưu tiên mới (nổi tiếng trung bình).
    "Colombia": "CO",
    "Argentina": "AR",
    "Ecuador": "EC",
    "Peru": "PE",
    "Chile": "CL",
    "Romania": "RO",
    "Poland": "PL",
    "Portugal": "PT",
    "Greece": "GR",
    "Hungary": "HU",
    "South Africa": "ZA",
    "Germany": "DE",
    "United States (USA)": "US",
    "United Kingdom (UK)": "GB",
    "France": "FR",
    "Japan": "JP",
    "Canada": "CA",
    "Netherlands": "NL",
    "Australia": "AU",
    "Austria": "AT",
    "Belgium": "BE",
    "Brazil": "BR",
    "Denmark": "DK",
    "Finland": "FI",
    "Ireland": "IE",
    "Italy": "IT",
    "Korea": "KR",
    "Mexico": "MX",
    "New Zealand": "NZ",
    "Norway": "NO",
    "Spain": "ES",
}


class VpnResult(str, Enum):
    SUCCESS = "SUCCESS"
    SUCCESS_ALREADY_CONNECTED = "SUCCESS_ALREADY_CONNECTED"
    SUCCESS_ALREADY_DISCONNECTED = "SUCCESS_ALREADY_DISCONNECTED"
    SKIPPED_NO_VPN = "SKIPPED_NO_VPN"
    FAILED_COUNTRY_NOT_FOUND = "FAILED_COUNTRY_NOT_FOUND"
    FAILED_CONNECTION_TIMEOUT = "FAILED_CONNECTION_TIMEOUT"
    FAILED_IP_MISMATCH = "FAILED_IP_MISMATCH"
    FAILED_POPUP_LOAD = "FAILED_POPUP_LOAD"
    FAILED_DISCONNECT_TIMEOUT = "FAILED_DISCONNECT_TIMEOUT"
    FAILED_VERIFY_SERVICE = "FAILED_VERIFY_SERVICE"
    FAILED_UNKNOWN = "FAILED_UNKNOWN"
    NOT_DUE = "NOT_DUE"
    DISABLED = "DISABLED"


SUCCESS_RESULTS = {VpnResult.SUCCESS, VpnResult.SUCCESS_ALREADY_CONNECTED}

# Tắt VPN: chỉ đúng MỘT kết quả chứng minh VPN vẫn còn bật sau khi đã cố tắt.
# Mọi kết quả khác đều là "không còn VPN chen vào đường mạng nữa", kể cả khi
# không đọc nổi popup — xem VPN_STILL_ON bên dưới.
DISCONNECT_OK_RESULTS = {
    VpnResult.SUCCESS,
    VpnResult.SUCCESS_ALREADY_DISCONNECTED,
    VpnResult.SKIPPED_NO_VPN,
}
VPN_STILL_ON = {VpnResult.FAILED_DISCONNECT_TIMEOUT}


@dataclass
class PublicIpInfo:
    ip: str | None = None
    country: str | None = None
    service: str | None = None


@dataclass
class VpnChangeResult:
    status: VpnResult
    target_country: str | None = None
    ip_before: str | None = None
    ip_after: str | None = None
    country_before: str | None = None
    country_after: str | None = None
    connect_time_seconds: float | None = None
    attempts: int = 0
    error: str | None = None

    @property
    def success(self) -> bool:
        return self.status in SUCCESS_RESULTS


@dataclass
class VpnSafePointResult:
    status: VpnResult
    profile_name: str
    target_country: str | None = None
    should_skip_profile: bool = False
    change: VpnChangeResult | None = None


async def _safe_close(page: Page | None) -> None:
    if page is None:
        return
    try:
        if not page.is_closed():
            await page.close()
    except Exception:  # noqa: BLE001
        pass


async def has_urban_vpn(ctx: BrowserContext) -> bool:
    """Detect Urban VPN in this exact profile context.

    Primary = verified fast manifest URL.  Fallback = verified CDP target scan
    from the supplied report.  The temporary detection page is always closed.
    """
    detector_page: Page | None = None
    try:
        detector_page = await ctx.new_page()
        try:
            response = await detector_page.goto(
                URBAN_VPN_MANIFEST_URL,
                wait_until="domcontentloaded",
                timeout=MANIFEST_TIMEOUT_MS,
            )
            if response is not None and response.status == 200:
                return True
        except Exception:  # noqa: BLE001
            pass

        # Verified fallback from report: inspect CDP target URLs.  This does not
        # infer the Flow tab by index; the temporary page only anchors the CDP session.
        cdp = None
        try:
            cdp = await ctx.new_cdp_session(detector_page)
            targets = await cdp.send("Target.getTargets")
            if any(URBAN_VPN_EXT_ID in str(target.get("url", ""))
                   for target in targets.get("targetInfos", [])):
                return True
        except Exception:  # noqa: BLE001
            pass
        finally:
            if cdp is not None:
                try:
                    await cdp.detach()
                except Exception:  # noqa: BLE001
                    pass
        return False
    finally:
        await _safe_close(detector_page)



async def get_urban_vpn_ui_state(ctx: BrowserContext) -> tuple[str, str] | None:
    """Read (status, country) from the verified Urban VPN popup UI."""
    page: Page | None = None
    try:
        page = await ctx.new_page()
        await page.set_viewport_size({"width": 400, "height": 600})
        await page.goto(
            URBAN_VPN_POPUP_URL,
            wait_until="domcontentloaded",
            timeout=15_000,
        )
        await page.wait_for_selector(SEL_STATUS_TEXT, timeout=POPUP_LOAD_TIMEOUT_MS)
        status = (await page.text_content(SEL_STATUS_TEXT) or "").strip()
        country = (await page.text_content(SEL_COUNTRY_NAME) or "").strip()
        return status, country
    except Exception:  # noqa: BLE001
        return None
    finally:
        await _safe_close(page)

def _normalize_country_code(value) -> str | None:
    text = str(value or "").strip().upper()
    if len(text) == 2 and text.isalpha():
        return text
    return None


def _parse_ip_payload(payload: dict, service: str) -> PublicIpInfo:
    ip = (
        payload.get("ip")
        or payload.get("ip_addr")
        or payload.get("ip_address")
    )
    country = (
        payload.get("country")
        or payload.get("country_code")
        or payload.get("country_iso")
    )
    return PublicIpInfo(
        ip=str(ip).strip() if ip else None,
        country=_normalize_country_code(country),
        service=service,
    )


async def _read_json_page(ctx: BrowserContext, url: str, service: str) -> PublicIpInfo | None:
    ip_page: Page | None = None
    try:
        ip_page = await ctx.new_page()
        await ip_page.goto(url, wait_until="domcontentloaded", timeout=IP_VERIFY_TIMEOUT_MS)
        text = await ip_page.evaluate("() => document.body.innerText")
        payload = json.loads(str(text or "").strip())
        if not isinstance(payload, dict):
            return None
        info = _parse_ip_payload(payload, service)
        return info if info.ip else None
    except Exception:  # noqa: BLE001
        return None
    finally:
        await _safe_close(ip_page)


async def get_public_ip(ctx: BrowserContext) -> PublicIpInfo | None:
    """Get actual public IP through this profile's network path.

    Primary service is the verified ipinfo.io endpoint.  Fallback endpoints are
    exactly the ones recommended in the supplied Urban VPN report.  A fallback
    that supplies only an IP is useful diagnostically but cannot by itself prove
    the expected country; callers therefore treat missing country as verify failure.
    """
    services = (
        ("https://ipinfo.io/json", "ipinfo.io"),
        ("https://ifconfig.me/all.json", "ifconfig.me"),
        ("https://api.ipify.org?format=json", "api.ipify.org"),
    )
    best_ip_only: PublicIpInfo | None = None
    for url, service in services:
        info = await _read_json_page(ctx, url, service)
        if not info:
            continue
        if info.country:
            return info
        if best_ip_only is None:
            best_ip_only = info
    return best_ip_only


async def turn_off_urban_vpn(
    ctx: BrowserContext,
    profile_name: str = "",
    *,
    timeout_seconds: float = DISCONNECT_TIMEOUT_SECONDS,
) -> VpnChangeResult:
    """Tắt Urban VPN nếu nó ĐANG BẬT trên chính profile này.

    Dùng ngay trước một lượt đăng YouTube: video phải đi ra bằng IP thật của
    profile, không phải IP VPN mà Flow đã xoay lúc chờ render. Hàm chỉ đụng vào
    popup của tiện ích, mở/đóng trang tạm trong đúng context đó, không hề chạm
    tới tab đang làm việc.

    Đang tắt sẵn thì không bấm gì cả — bấm nút lúc đó chính là BẬT VPN lên.
    """
    who = f"[VPN] {profile_name}: " if profile_name else "[VPN] "
    if not await has_urban_vpn(ctx):
        log.info("%skhông có Urban VPN -> không cần tắt", who)
        return VpnChangeResult(status=VpnResult.SKIPPED_NO_VPN)

    page: Page | None = None
    try:
        page = await ctx.new_page()
        await page.set_viewport_size({"width": 400, "height": 600})
        await page.goto(URBAN_VPN_POPUP_URL, wait_until="domcontentloaded",
                        timeout=15_000)
        try:
            await page.wait_for_selector(SEL_STATUS_TEXT, timeout=POPUP_LOAD_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001
            # Màn hình xin đồng ý "Advanced Protection" nghĩa là profile này chưa
            # từng bật VPN, nên chẳng có gì để tắt. KHÔNG bấm Accept/Decline hộ.
            if await page.locator(SEL_CONSENT_LAYOUT).count():
                log.info("%spopup đang ở màn hình xin đồng ý -> VPN chưa từng bật", who)
                return VpnChangeResult(status=VpnResult.SUCCESS_ALREADY_DISCONNECTED)
            log.warning("%skhông mở được popup Urban VPN: %s", who, exc)
            return VpnChangeResult(status=VpnResult.FAILED_POPUP_LOAD, error=str(exc))

        status = (await page.text_content(SEL_STATUS_TEXT) or "").strip()
        country = (await page.text_content(SEL_COUNTRY_NAME) or "").strip()
        if status not in VPN_IS_ON:
            log.info("%sVPN đang tắt sẵn (%s) -> giữ nguyên", who, status or "?")
            return VpnChangeResult(status=VpnResult.SUCCESS_ALREADY_DISCONNECTED,
                                   country_before=country)

        log.info("%sVPN đang bật (%s / %s) -> tắt trước khi đăng",
                 who, status, country or "?")
        loop = asyncio.get_event_loop()
        deadline = loop.time() + float(timeout_seconds)
        clicks = 0
        while loop.time() < deadline:
            status = (await page.text_content(SEL_STATUS_TEXT) or "").strip()
            if status not in VPN_IS_ON and status != STATUS_DISCONNECTING:
                log.info("%sđã tắt VPN (%s)", who, status or "?")
                return VpnChangeResult(status=VpnResult.SUCCESS,
                                       country_before=country)
            # Component bỏ qua cú bấm khi đang quay vòng loading, nên bấm lúc đó
            # chỉ tổ mất một nhịp; đợi nó đứng yên rồi mới bấm.
            busy = bool(await page.locator(SEL_PLAY_BUTTON_LOADING).count())
            if not busy and status == STATUS_CONNECTED and clicks < 3:
                try:
                    await page.locator(SEL_PLAY_BUTTON).first.click(timeout=5_000)
                    clicks += 1
                except Exception as exc:  # noqa: BLE001
                    log.debug("%sbấm nút tắt lỗi: %s", who, exc)
            await asyncio.sleep(1.0)

        status = (await page.text_content(SEL_STATUS_TEXT) or "").strip()
        log.warning("%sbấm %d lần mà VPN vẫn ở trạng thái %s", who, clicks, status or "?")
        return VpnChangeResult(
            status=VpnResult.FAILED_DISCONNECT_TIMEOUT,
            country_before=country,
            error=f"Sau {timeout_seconds:.0f}s trạng thái vẫn là {status or '?'}",
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("%stắt VPN lỗi bất ngờ: %s", who, exc)
        return VpnChangeResult(status=VpnResult.FAILED_UNKNOWN, error=str(exc))
    finally:
        await _safe_close(page)


async def _find_and_click_country(page: Page, target_country: str) -> bool:
    await page.locator(SEL_LOCATION_WRAPPER).click()
    search = page.locator(SEL_SEARCH_INPUT)
    await search.wait_for(state="visible", timeout=5_000)
    await search.fill(target_country)
    await asyncio.sleep(SEARCH_WAIT_SECONDS)

    names = page.locator(SEL_OPTION_NAME)
    count = await names.count()
    for index in range(count):
        name = names.nth(index)
        text = (await name.inner_text()).strip()
        if text == target_country:
            # Index is derived from verified country text, never from a fixed list position.
            await name.click()
            return True
    return False


async def _wait_connected(page: Page) -> tuple[bool, float]:
    started = time.monotonic()
    deadline = started + CONNECT_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        await asyncio.sleep(1.0)
        try:
            status = (await page.text_content(SEL_STATUS_TEXT) or "").strip()
        except Exception:  # noqa: BLE001
            status = ""
        if status == "Connected":
            return True, time.monotonic() - started
        try:
            inaccessible = page.locator(SEL_INACCESSIBLE)
            if await inaccessible.count() and await inaccessible.first.is_visible():
                # Let the retry policy retry this transient server-unavailable state.
                return False, time.monotonic() - started
        except Exception:  # noqa: BLE001
            pass
    return False, time.monotonic() - started


async def _attempt_change(
    ctx: BrowserContext,
    target_country: str,
    verify_ip: bool,
    ip_before_info: PublicIpInfo | None,
) -> VpnChangeResult:
    expected_iso = COUNTRY_ISO.get(target_country)
    if verify_ip and not expected_iso:
        return VpnChangeResult(
            status=VpnResult.FAILED_COUNTRY_NOT_FOUND,
            target_country=target_country,
            error="Không có ISO mapping cho country đã chọn",
        )

    vpn_page: Page | None = None
    try:
        vpn_page = await ctx.new_page()
        await vpn_page.set_viewport_size({"width": 400, "height": 600})
        try:
            log.info("[VPN] Opening Urban VPN")
            await vpn_page.goto(
                URBAN_VPN_POPUP_URL,
                wait_until="domcontentloaded",
                timeout=15_000,
            )
            await vpn_page.wait_for_selector(SEL_STATUS_TEXT, timeout=POPUP_LOAD_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001
            return VpnChangeResult(
                status=VpnResult.FAILED_POPUP_LOAD,
                target_country=target_country,
                ip_before=ip_before_info.ip if ip_before_info else None,
                country_before=ip_before_info.country if ip_before_info else None,
                error=str(exc),
            )

        current_status = (await vpn_page.text_content(SEL_STATUS_TEXT) or "").strip()
        current_country = (await vpn_page.text_content(SEL_COUNTRY_NAME) or "").strip()
        log.info("[VPN] Current country: %s", current_country or "?")
        log.info("[VPN] Current status: %s", current_status or "?")

        # Already on the requested country: still verify the real public IP.
        if current_country == target_country and current_status == "Connected":
            if not verify_ip:
                return VpnChangeResult(
                    status=VpnResult.SUCCESS_ALREADY_CONNECTED,
                    target_country=target_country,
                )
            after = await get_public_ip(ctx)
            if not after or not after.ip or not after.country:
                return VpnChangeResult(
                    status=VpnResult.FAILED_VERIFY_SERVICE,
                    target_country=target_country,
                    ip_before=ip_before_info.ip if ip_before_info else None,
                    country_before=ip_before_info.country if ip_before_info else None,
                    error="Không lấy đủ IP/country để verify trạng thái hiện tại",
                )
            if after.country == expected_iso:
                return VpnChangeResult(
                    status=VpnResult.SUCCESS_ALREADY_CONNECTED,
                    target_country=target_country,
                    ip_before=ip_before_info.ip if ip_before_info else None,
                    ip_after=after.ip,
                    country_before=ip_before_info.country if ip_before_info else None,
                    country_after=after.country,
                )
            # UI says Connected/country is right but public route is wrong: reselect.

        log.info("[VPN] Selecting %s", target_country)
        found = await _find_and_click_country(vpn_page, target_country)
        if not found:
            return VpnChangeResult(
                status=VpnResult.FAILED_COUNTRY_NOT_FOUND,
                target_country=target_country,
                ip_before=ip_before_info.ip if ip_before_info else None,
                country_before=ip_before_info.country if ip_before_info else None,
            )

        # Verified behavior: clicking a country auto-connects; do not click Connect again.
        log.info("[VPN] Connecting...")
        connected, connect_time = await _wait_connected(vpn_page)
        if not connected:
            return VpnChangeResult(
                status=VpnResult.FAILED_CONNECTION_TIMEOUT,
                target_country=target_country,
                ip_before=ip_before_info.ip if ip_before_info else None,
                country_before=ip_before_info.country if ip_before_info else None,
                connect_time_seconds=connect_time,
            )

        log.info("[VPN] Connected")
        await asyncio.sleep(CLICK_SETTLE_SECONDS)

        if not verify_ip:
            return VpnChangeResult(
                status=VpnResult.SUCCESS,
                target_country=target_country,
                ip_before=ip_before_info.ip if ip_before_info else None,
                country_before=ip_before_info.country if ip_before_info else None,
                connect_time_seconds=connect_time,
            )

        after = await get_public_ip(ctx)
        if not after or not after.ip or not after.country:
            return VpnChangeResult(
                status=VpnResult.FAILED_VERIFY_SERVICE,
                target_country=target_country,
                ip_before=ip_before_info.ip if ip_before_info else None,
                country_before=ip_before_info.country if ip_before_info else None,
                connect_time_seconds=connect_time,
                error="Verify service không trả đủ IP/country",
            )

        before_ip = ip_before_info.ip if ip_before_info else None
        if after.country == expected_iso and before_ip and after.ip != before_ip:
            return VpnChangeResult(
                status=VpnResult.SUCCESS,
                target_country=target_country,
                ip_before=before_ip,
                ip_after=after.ip,
                country_before=ip_before_info.country if ip_before_info else None,
                country_after=after.country,
                connect_time_seconds=connect_time,
            )
        return VpnChangeResult(
            status=VpnResult.FAILED_IP_MISMATCH,
            target_country=target_country,
            ip_before=before_ip,
            ip_after=after.ip,
            country_before=ip_before_info.country if ip_before_info else None,
            country_after=after.country,
            connect_time_seconds=connect_time,
            error=f"Expected {expected_iso} and a changed IP; got {after.country}/{after.ip}",
        )
    except Exception as exc:  # noqa: BLE001
        return VpnChangeResult(
            status=VpnResult.FAILED_UNKNOWN,
            target_country=target_country,
            ip_before=ip_before_info.ip if ip_before_info else None,
            country_before=ip_before_info.country if ip_before_info else None,
            error=str(exc),
        )
    finally:
        await _safe_close(vpn_page)


async def change_urban_vpn_country(
    ctx: BrowserContext,
    target_country: str,
    verify_ip: bool = True,
    max_retries: int = 3,
) -> VpnChangeResult:
    """Change Urban VPN country with verified selectors, retry and public-IP check."""
    if not await has_urban_vpn(ctx):
        return VpnChangeResult(
            status=VpnResult.SKIPPED_NO_VPN,
            target_country=target_country,
        )

    retries = max(1, int(max_retries or 1))
    last = VpnChangeResult(status=VpnResult.FAILED_UNKNOWN, target_country=target_country)
    non_retryable = {VpnResult.FAILED_COUNTRY_NOT_FOUND, VpnResult.SKIPPED_NO_VPN}

    for attempt in range(1, retries + 1):
        before: PublicIpInfo | None = None
        if verify_ip:
            before = await get_public_ip(ctx)
            if not before or not before.ip:
                last = VpnChangeResult(
                    status=VpnResult.FAILED_VERIFY_SERVICE,
                    target_country=target_country,
                    attempts=attempt,
                    error="Không lấy được public IP trước khi đổi VPN",
                )
            else:
                last = await _attempt_change(ctx, target_country, verify_ip, before)
        else:
            last = await _attempt_change(ctx, target_country, verify_ip, before)
        last.attempts = attempt

        if last.success or last.status in non_retryable:
            return last
        if attempt < retries:
            await asyncio.sleep(5 * attempt)  # ~5s, then ~10s

    return last


class VpnRotationManager:
    """Urban VPN state for *stall-triggered* Flow recovery.

    There is no periodic/background timer and no rotation before a healthy Flow
    profile starts.  The Flow driver calls :meth:`rotate_after_stall` only when
    that profile still has missing outputs and no newly downloaded numbered
    media has arrived for the configured stall timeout (120s by default).
    """

    def __init__(
        self,
        cfg: AppConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ) -> None:
        self.cfg = cfg
        self._clock = clock
        self._rng = rng or random.Random()
        self._state_lock = threading.RLock()
        self.session_active = False
        self.current_country_index = -1
        self.last_selected_country: str | None = None
        self.rotation_count = 0

    def _settings(self):
        return self.cfg.urban_vpn_rotation

    def begin_session(self) -> None:
        """Reset the country sequence for one Run-All/manual Flow session."""
        with self._state_lock:
            self.session_active = True
            self.current_country_index = -1
            self.last_selected_country = None
            self.rotation_count = 0

    def end_session(self) -> None:
        with self._state_lock:
            self.session_active = False

    def ensure_session(self) -> None:
        with self._state_lock:
            if not self.session_active:
                self.begin_session()

    def _country_pool(self) -> list[str]:
        settings = self._settings()
        requested = list(settings.countries)
        allowed = set(DEFAULT_VPN_COUNTRIES)
        # The supported rotation pool is intentionally restricted to the
        # configured defaults. China/Singapore/Taiwan cannot enter accidentally.
        return [country for country in requested if country in allowed]

    def _peek_target(self, countries: list[str], *, avoid_country: str | None = None) -> str:
        if not countries:
            raise RuntimeError("Danh sách Urban VPN country đang trống")
        mode = str(self._settings().mode or "sequential").lower()
        if mode == "random":
            choices = list(countries)
            if len(choices) > 1 and self.last_selected_country in choices:
                choices = [c for c in choices if c != self.last_selected_country]
            if len(choices) > 1 and avoid_country in choices:
                choices = [c for c in choices if c != avoid_country]
            return self._rng.choice(choices)

        # Sequential follows the configured order, but a stall recovery must
        # actually move away from the country currently connected in this profile.
        basis = self.last_selected_country if self.last_selected_country in countries else avoid_country
        if basis in countries:
            start = countries.index(basis)
            target = countries[(start + 1) % len(countries)]
        else:
            target = countries[0]
        if len(countries) > 1 and target == avoid_country:
            target = countries[(countries.index(target) + 1) % len(countries)]
        return target

    def _commit_success(self, target: str) -> None:
        countries = self._country_pool()
        self.last_selected_country = target
        self.current_country_index = countries.index(target) if target in countries else -1
        self.rotation_count += 1

    async def rotate_after_stall(
        self,
        ctx: BrowserContext,
        profile_name: str,
    ) -> VpnSafePointResult:
        """Rotate the current profile's VPN after the Flow download watchdog stalls.

        This method does not touch the Flow page. ``change_urban_vpn_country``
        opens/closes its own temporary extension/IP pages in the same context.
        """
        settings = self._settings()
        if not settings.enabled:
            log.info("[VPN] %s: stall recovery enabled, VPN rotation disabled", profile_name)
            return VpnSafePointResult(VpnResult.DISABLED, profile_name)

        self.ensure_session()
        installed = await has_urban_vpn(ctx)
        if not installed:
            log.info("[VPN] %s: Urban VPN not installed -> reload/retry without IP rotation", profile_name)
            return VpnSafePointResult(VpnResult.SKIPPED_NO_VPN, profile_name)

        countries = self._country_pool()
        if not countries:
            result = VpnChangeResult(
                status=VpnResult.FAILED_COUNTRY_NOT_FOUND,
                error="Không còn country nào được bật trong danh sách Urban VPN",
            )
            return VpnSafePointResult(
                result.status,
                profile_name,
                should_skip_profile=(str(settings.failure_behavior) == "skip_profile"),
                change=result,
            )

        current_state = await get_urban_vpn_ui_state(ctx)
        current_country = current_state[1] if current_state else None
        with self._state_lock:
            target = self._peek_target(countries, avoid_country=current_country)

        log.info("[VPN] %s: Flow stalled -> rotate IP", profile_name)
        if current_country:
            log.info("[VPN] Current country before stall rotation: %s", current_country)
        log.info("[VPN] Mode: %s", str(settings.mode).title())
        log.info("[VPN] Target country: %s", target)
        result = await change_urban_vpn_country(
            ctx,
            target,
            verify_ip=bool(settings.verify_ip),
            max_retries=int(settings.max_retries),
        )

        if result.ip_before or result.country_before:
            log.info("[VPN] IP before: %s / %s", result.ip_before or "?", result.country_before or "?")
        if result.ip_after or result.country_after:
            log.info("[VPN] IP after: %s / %s", result.ip_after or "?", result.country_after or "?")

        if result.success:
            with self._state_lock:
                self._commit_success(target)
            log.info("[VPN] Stall rotation SUCCESS (%s)", result.status.value)
            return VpnSafePointResult(result.status, profile_name, target, False, result)

        log.warning("[VPN] Stall rotation FAILED: %s%s", result.status.value,
                    f" - {result.error}" if result.error else "")
        if result.status == VpnResult.FAILED_COUNTRY_NOT_FOUND:
            # Tên country không có trong popup Urban VPN. Nếu không ghi nhận,
            # lần stall kế tiếp sẽ tính ra đúng nước đó và kẹt mãi một chỗ.
            with self._state_lock:
                self.last_selected_country = target
                self.current_country_index = (
                    countries.index(target) if target in countries else -1)
            log.info("[VPN] Bỏ qua '%s' (không có trong danh sách), lần sau xoay sang nước kế tiếp", target)
        should_skip = str(settings.failure_behavior) == "skip_profile"
        if not should_skip:
            log.info("[VPN] Continue Flow recovery using current network")
        return VpnSafePointResult(result.status, profile_name, target, should_skip, result)

