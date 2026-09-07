"""Vòng chạy ``FlowApiDriver.run``: hàng đợi, thang phục hồi, điều kiện thoát.

``test_flow_api_driver.py`` kiểm phần "đường thẳng" (gửi prompt -> tải file).
Ở đây kiểm phần khó thấy hơn: cái gì làm vòng lặp KHÔNG bao giờ thoát, cái gì
làm thang phục hồi KHÔNG bao giờ bắn, và cái gì bị nhặt nhầm thành "đã xong".

Hai thứ phải giả lập mới kiểm được:

* **đồng hồ** — mọi ngưỡng của thang phục hồi tính bằng phút, mà test không được
  ngủ thật. ``install_clock`` thay ``time`` của module bằng đồng hồ giả và cho
  chính ``asyncio.sleep`` đẩy kim, nên một lượt poll "1 giây" tốn 0 giây thật.
* **trần số lượt** — vá ``asyncio.sleep`` xong thì vòng nào không có điều kiện
  thoát sẽ quay tít mà không nhường quyền cho event loop, ``wait_for`` cũng
  không cắt được. ``LoopGuard`` cắt sau N lượt ngủ để "treo" hiện ra thành một
  lỗi đọc được thay vì một test chạy mãi.
"""
from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from app.automation.platforms import flow_api
from app.automation.platforms.flow import FlowSetupTimeout
from app.automation.platforms.flow_api import FlowApiDriver

from tests.test_flow_api_driver import (
    BASE_OPTIONS, MEDIA_BYTES, FakePage, FakeResponse,
)


class LoopGuard(RuntimeError):
    """Vòng chạy đã ngủ quá số lượt cho phép -> coi như nó không bao giờ thoát."""


class FakeClock:
    """Đồng hồ giả thay cho module ``time`` bên trong ``flow_api``."""

    def __init__(self, start: float = 1_000.0) -> None:
        self.now = float(start)

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now


def install_clock(test: unittest.TestCase, *, max_sleeps: int = 400) -> FakeClock:
    clock = FakeClock()
    state = {"slept": 0}

    async def fake_sleep(delay: float = 0.0) -> None:
        state["slept"] += 1
        if state["slept"] > max_sleeps:
            raise LoopGuard(
                f"vòng chạy đã ngủ {max_sleeps} lượt mà chưa thoát")
        clock.now += max(0.0, float(delay or 0.0))

    for target, replacement in (
        ("app.automation.platforms.flow_api.time", clock),
        ("app.automation.platforms.flow_api.asyncio.sleep", fake_sleep),
    ):
        patcher = patch(target, replacement)
        patcher.start()
        test.addCleanup(patcher.stop)
    return clock


class FixedStatusPage(FakePage):
    """Mọi media đều nhận cùng một ``mediaGenerationStatus``, poll bao lần cũng thế."""

    def __init__(self, status: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self.fixed_status = status
        self.error_message = "Flow từ chối"

    async def handle(self, url, kwargs):
        if url == flow_api.CHECK_STATUS_URL:
            self.calls.append(url)
            payload = json.loads(kwargs.get("data") or "{}")
            media = [
                {"name": item["name"], "projectId": "proj-1",
                 "mediaMetadata": {"mediaStatus": {
                     "mediaGenerationStatus": self.fixed_status,
                     "error": {"message": self.error_message}}}}
                for item in payload.get("media", [])
            ]
            return FakeResponse(body=json.dumps({"media": media}).encode())
        return await super().handle(url, kwargs)


class SilentStatusPage(FakePage):
    """Flow nhận prompt rồi im: checkStatus không bao giờ nhắc tới media đó nữa."""

    async def handle(self, url, kwargs):
        if url == flow_api.CHECK_STATUS_URL:
            self.calls.append(url)
            return FakeResponse(body=json.dumps({"media": []}).encode())
        return await super().handle(url, kwargs)


class _RunLoopBase(unittest.IsolatedAsyncioTestCase):
    max_sleeps = 400

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.output = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.clock = install_clock(self, max_sleeps=self.max_sleeps)

    def options(self, **overrides) -> dict:
        merged = dict(BASE_OPTIONS)
        merged.update(overrides)
        return merged

    async def run_driver(self, driver, prompts, options):
        return await driver.run(
            profile_id="p1", profile_name="Flow 001", prompts=prompts,
            output_folder=self.output, options=options)


class FailStreakTests(_RunLoopBase):
    """``fail_streak_rotate``: bao nhiêu job hỏng liên tiếp thì đổi IP."""

    async def test_streak_survives_a_successful_submit(self):
        # Gửi được prompt đi KHÔNG phải là tiến triển — chỉ file tải về mới là.
        # Nếu mỗi lần gửi lại reset chuỗi thì chuỗi không bao giờ vượt quá
        # ``concurrency``, và với mặc định (concurrency 5, ngưỡng 7) bậc đổi IP
        # nhanh này chết hẳn: Flow chặn IP thì cứ thế đốt hết số lần thử.
        rotations = []

        async def stall_recovery():
            rotations.append(1)

        page = FixedStatusPage("MEDIA_GENERATION_STATUS_FAILED")
        driver = FlowApiDriver(page, stall_recovery=stall_recovery)
        options = self.options(concurrency=2, fail_streak_rotate=3,
                               api_max_attempts=10)
        saved = await self.run_driver(
            driver, [(1, "một"), (2, "hai")], options)

        self.assertEqual(saved, {})
        self.assertTrue(rotations,
                        "3 job hỏng liên tiếp mà không hề gọi stall_recovery")


class ContentFilterTests(_RunLoopBase):
    """Bộ lọc nội dung của Google: thử lại là đốt quota, không phải chữa lỗi.

    ``PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED`` đọc chính chữ trong prompt,
    nên profile nào, IP nào, dự án Flow nào cũng trượt y hệt. Trước đây nó vẫn
    tiêu đủ ``api_max_attempts`` lượt rồi mới bị bỏ, và mỗi lượt hỏng còn cộng
    vào chuỗi đếm để đổi IP — hai việc đều vô ích.
    """

    FILTERED = "PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED"

    def test_the_classifier_leaves_ip_problems_alone(self):
        self.assertTrue(flow_api.is_permanent_failure(self.FILTERED))
        self.assertTrue(flow_api.is_permanent_failure("PUBLIC_ERROR_DANGER_FILTER"))
        self.assertTrue(flow_api.is_permanent_failure("PUBLIC_ERROR_AUDIO_FILTERED"))
        # Bị nghi IP thì đổi IP xong chạy được -> KHÔNG phải lỗi vĩnh viễn.
        self.assertFalse(
            flow_api.is_permanent_failure("PUBLIC_ERROR_UNUSUAL_ACTIVITY"))
        self.assertFalse(flow_api.is_permanent_failure("Flow từ chối"))

    def test_a_model_the_plan_does_not_include_is_not_a_prompt_problem(self):
        """403 MODEL_ACCESS_DENIED = sai bảng khoá, không phải prompt bẩn.

        Google tách khoá model theo ``serviceTier``: ``veo_3_1_t2v_fast`` là
        khoá của tier INTERMEDIATE, tài khoản ADVANCED phải gửi
        ``veo_3_1_t2v_fast_ultra``. Gửi nhầm thì CẢ LÔ trượt y hệt nhau. Nếu mã
        này rơi vào nhánh "bộ lọc nội dung" thì mỗi prompt bị đẩy sang GPT viết
        lại — tốn một lượt GPT cho mỗi câu, và không câu nào chữa được, vì chữ
        trong prompt chưa bao giờ là vấn đề.
        """
        denied = "PUBLIC_ERROR_MODEL_ACCESS_DENIED"
        self.assertTrue(flow_api.is_model_access_failure(denied))
        # Không được lẫn với lỗi nội dung, cũng không lẫn với lỗi IP/quota.
        self.assertFalse(flow_api.is_model_access_failure(self.FILTERED))
        self.assertFalse(
            flow_api.is_model_access_failure("PUBLIC_ERROR_UNUSUAL_ACTIVITY"))
        self.assertFalse(flow_api.is_model_access_failure(""))

    async def test_a_filtered_prompt_is_dropped_on_the_first_failure(self):
        page = FixedStatusPage("MEDIA_GENERATION_STATUS_FAILED")
        page.error_message = self.FILTERED
        driver = FlowApiDriver(page)
        options = self.options(concurrency=2, api_max_attempts=5)

        saved = await self.run_driver(driver, [(1, "một"), (2, "hai")], options)

        self.assertEqual(saved, {})
        self.assertEqual(sorted(driver.blocked), [1, 2])
        # Đúng một lượt gửi cho mỗi số, không phải 5.
        self.assertEqual(len(page.submitted), 2, page.submitted)

    async def test_a_filtered_prompt_never_triggers_an_ip_rotation(self):
        rotations = []

        async def stall_recovery():
            rotations.append(1)

        page = FixedStatusPage("MEDIA_GENERATION_STATUS_FAILED")
        page.error_message = self.FILTERED
        driver = FlowApiDriver(page, stall_recovery=stall_recovery)
        options = self.options(concurrency=3, fail_streak_rotate=2,
                               api_max_attempts=5)

        await self.run_driver(
            driver, [(1, "một"), (2, "hai"), (3, "ba")], options)

        self.assertEqual(rotations, [],
                         "prompt bị lọc nội dung không phải lỗi IP, đổi IP là vô ích")


class ImageContentFilterTests(_RunLoopBase):
    """Nhánh ẢNH báo bộ lọc bằng HTTP 400, và mã lỗi nằm sau mốc cắt chuỗi.

    Video có vòng hỏi trạng thái nên mã về gọn trong ``mediaStatus.error``.
    Ảnh là lời gọi ĐỒNG BỘ: Google trả thẳng 400 ``INVALID_ARGUMENT``, còn mã
    thật nằm ở ``details[].reason`` — tức là ở CUỐI body JSON. Body bị cắt còn
    280 ký tự lúc dựng ``FlowApiError`` rồi cắt tiếp còn 220 lúc ghi log, nên
    ``reason`` không bao giờ lọt vào chuỗi đem đi phân loại. Hậu quả: một prompt
    bị bộ lọc chặn vĩnh viễn bị đọc thành lỗi hạ tầng, đốt đủ ``api_max_attempts``
    lượt, rồi rơi vào hàng lỗi thường thay vì vào ``blocked`` — mà chỉ ``blocked``
    mới được executor đẩy sang GPT viết lại.
    """

    REASON = "PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED"
    BODY = json.dumps({"error": {
        "code": 400,
        "message": "Request contains an invalid argument.",
        "status": "INVALID_ARGUMENT",
        "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                     "reason": REASON,
                     "domain": "aisandbox-pa.googleapis.com"}],
    }})

    def image_error(self, number: int = 76) -> flow_api.FlowApiError:
        """Dựng lỗi y hệt cái ``_api`` sinh ra, kể cả hai lần cắt chuỗi."""
        return flow_api.FlowApiError(
            f"tạo ảnh #{number}: HTTP 400 {self.BODY[:280]}",
            status=400, body=self.BODY)

    def test_the_reason_survives_the_truncation_that_hides_it(self):
        exc = self.image_error()
        message = str(exc)[:220]
        self.assertNotIn(self.REASON, message,
                         "test này chỉ có nghĩa khi mã lỗi THẬT SỰ bị cắt mất")
        self.assertEqual(flow_api.error_reason(exc.body), self.REASON)
        self.assertTrue(flow_api.is_permanent_failure(
            flow_api.error_reason(exc.body)))

    def test_public_error_codes_about_ip_or_quota_stay_retryable(self):
        # Viết lại prompt không chữa được lỗi IP/quota: những mã này phải ở lại
        # nhánh thử lại, nếu không mỗi lần Google nghi IP là mất cả lô prompt.
        for reason in ("PUBLIC_ERROR_UNUSUAL_ACTIVITY",
                       "PUBLIC_ERROR_QUOTA_EXCEEDED",
                       "PUBLIC_ERROR_BACKEND_UNAVAILABLE"):
            self.assertFalse(flow_api.is_permanent_failure(reason), reason)

    async def test_a_filtered_image_goes_to_blocked_after_one_submit(self):
        page = FakePage()
        driver = FlowApiDriver(page)
        calls = []

        async def fail_submit(**kwargs):
            calls.append(kwargs["number"])
            raise self.image_error(kwargs["number"])

        driver._submit_image = fail_submit
        saved = await self.run_driver(
            driver, [(76, "prompt")],
            self.options(model="Nano Banana 2", concurrency=1,
                         api_max_attempts=5))

        self.assertEqual(saved, {})
        # Một lượt gửi, không phải 5: gửi lại đúng chữ Google vừa từ chối là
        # đốt quota chứ không phải chữa lỗi.
        self.assertEqual(calls, [76])
        # Vào ``blocked`` mới có đường sang GPT; ``terminal_errors`` là ngõ cụt.
        self.assertEqual(sorted(driver.blocked), [76])
        self.assertEqual(driver.terminal_errors, {})
        self.assertIn(self.REASON, driver.blocked[76])


class NotFoundTests(_RunLoopBase):
    """HTTP 404 là lỗi cuối: không retry và không bị hiểu nhầm là chính sách."""

    def test_404_classifier_is_separate_from_content_policy(self):
        self.assertTrue(flow_api.is_not_found_failure("HTTP 404"))
        self.assertTrue(flow_api.is_not_found_failure(status=404))
        self.assertTrue(flow_api.is_not_found_failure("MEDIA_NOT_FOUND"))
        self.assertFalse(flow_api.is_permanent_failure("HTTP 404"))
        self.assertFalse(flow_api.is_not_found_failure(
            "Operation data for media not found."))

    async def test_job_404_is_dropped_after_the_first_submit(self):
        page = FixedStatusPage("MEDIA_GENERATION_STATUS_FAILED")
        page.error_message = "HTTP 404 MEDIA_NOT_FOUND"
        driver = FlowApiDriver(page)
        options = self.options(concurrency=1, api_max_attempts=9)

        saved = await self.run_driver(driver, [(7, "prompt")], options)

        self.assertEqual(saved, {})
        self.assertEqual(len(page.submitted), 1)
        self.assertEqual(sorted(driver.terminal_errors), [7])
        self.assertEqual(driver.blocked, {})

    async def test_submit_http_404_is_not_submitted_again(self):
        page = FakePage()
        driver = FlowApiDriver(page)
        calls = []

        async def fail_submit(**kwargs):
            calls.append(kwargs["number"])
            raise flow_api.FlowApiError("tạo video: HTTP 404", status=404)

        driver._submit_video = fail_submit
        saved = await self.run_driver(
            driver, [(3, "prompt")],
            self.options(concurrency=1, api_max_attempts=9))

        self.assertEqual(saved, {})
        self.assertEqual(calls, [3])
        self.assertEqual(sorted(driver.terminal_errors), [3])

    async def test_status_http_404_drops_all_inflight_jobs_once(self):
        page = FakePage()
        driver = FlowApiDriver(page)
        status_calls = []

        async def fail_status(jobs):
            status_calls.append([job.number for job in jobs])
            raise flow_api.FlowApiError("hỏi trạng thái: HTTP 404", status=404)

        driver._check_status = fail_status
        saved = await self.run_driver(
            driver, [(1, "một"), (2, "hai")],
            self.options(concurrency=2, api_max_attempts=9))

        self.assertEqual(saved, {})
        self.assertEqual(status_calls, [[1, 2]])
        self.assertEqual(len(page.submitted), 2)
        self.assertEqual(sorted(driver.terminal_errors), [1, 2])

    async def test_download_http_404_is_not_downloaded_or_submitted_again(self):
        class Media404Page(FakePage):
            async def handle(self, url, kwargs):
                if url.startswith(flow_api.MEDIA_URL_REDIRECT):
                    self.calls.append(url)
                    return FakeResponse(status=404, body=b"not found")
                return await super().handle(url, kwargs)

        page = Media404Page()
        driver = FlowApiDriver(page)
        saved = await self.run_driver(
            driver, [(5, "prompt")],
            self.options(concurrency=1, api_max_attempts=9,
                         api_download_attempts=9))

        downloads = [url for url in page.calls
                     if url.startswith(flow_api.MEDIA_URL_REDIRECT)]
        self.assertEqual(saved, {})
        self.assertEqual(len(page.submitted), 1)
        self.assertEqual(len(downloads), 1)
        self.assertEqual(sorted(driver.terminal_errors), [5])


class StallCeilingTests(_RunLoopBase):
    """Trần ``max_stall_recoveries`` phải chặn được cả khi không có VPN."""

    async def test_ceiling_applies_without_a_vpn_callback(self):
        # Không có VPN thì đường API chẳng còn bậc tự chữa nào: nếu mỗi lượt kẹt
        # chỉ đặt lại đồng hồ mà không tính vào trần, ``run`` quay mãi và cả node
        # đứng im — executor cũng không lấy lại được profile để mở lại.
        page = FixedStatusPage("MEDIA_GENERATION_STATUS_PENDING")
        driver = FlowApiDriver(page, stall_recovery=None)
        options = self.options(check_interval_seconds=1.0,
                               stall_timeout_seconds=30.0,
                               max_stall_recoveries=2,
                               api_max_attempts=1,
                               api_job_timeout_seconds=100_000.0)

        with self.assertRaises(FlowSetupTimeout):
            await self.run_driver(driver, [(1, "một")], options)


class StuckJobTests(_RunLoopBase):
    """Job Flow im lặng nuốt mất phải rời ``inflight``, không được ôm mãi."""

    async def test_job_flow_never_reports_leaves_the_queue(self):
        # checkStatus trả về danh sách rỗng = Flow không còn biết media này.
        # ``statuses.get(...) is None -> continue`` giữ job trong ``inflight``
        # vĩnh viễn, mà điều kiện thoát của vòng chạy là "todo rỗng VÀ inflight
        # rỗng" -> lô không bao giờ kết thúc dù mọi prompt khác đã xong.
        page = SilentStatusPage()
        driver = FlowApiDriver(page)
        options = self.options(check_interval_seconds=1.0,
                               stall_timeout_seconds=100_000.0,
                               api_max_attempts=2,
                               api_job_timeout_seconds=60.0)

        saved = await self.run_driver(driver, [(1, "một")], options)

        self.assertEqual(saved, {})
        # Hết hạn lần 1 -> xếp lại hàng, hết hạn lần 2 -> bỏ hẳn.
        self.assertEqual(len(page.submitted), 2)


class DiskPickupTests(_RunLoopBase):
    """Nhặt lại file có sẵn: chỉ media thật mới được coi là đã xong."""

    async def test_partial_download_leftover_is_not_counted_as_finished(self):
        # Đường DOM để lại ``7.mp4.crdownload`` khi Chrome tải dở. Nó khớp
        # ``glob("7.*")`` và không phải đuôi media nên qua được cửa kiểm cỡ file
        # -> số 7 bị đánh dấu xong, prompt không bao giờ chạy, và executor nhận
        # về một đường dẫn không mở được.
        leftover = self.output / "7.mp4.crdownload"
        leftover.write_bytes(MEDIA_BYTES)
        page = FakePage()
        driver = FlowApiDriver(page)

        saved = await self.run_driver(driver, [(7, "prompt bảy")],
                                      self.options())

        self.assertEqual(len(page.submitted), 1, "prompt #7 đã bị bỏ qua")
        self.assertTrue(str(saved.get(7, "")).endswith(".mp4"))
        self.assertTrue((self.output / "7.mp4").exists())


class CancelTests(_RunLoopBase):
    """Huỷ workflow phải cắt vòng chạy ngay, không nuốt lỗi."""

    async def test_cancelled_callback_stops_the_loop(self):
        state = {"n": 0}

        def cancelled() -> bool:
            state["n"] += 1
            return state["n"] > 8

        page = FixedStatusPage("MEDIA_GENERATION_STATUS_PENDING")
        driver = FlowApiDriver(page, cancelled=cancelled)
        options = self.options(check_interval_seconds=1.0,
                               stall_timeout_seconds=100_000.0)

        import asyncio as _asyncio
        with self.assertRaises(_asyncio.CancelledError):
            await self.run_driver(driver, [(1, "một"), (2, "hai")], options)


class TokenRefreshTests(_RunLoopBase):
    """403 = token reCAPTCHA hết hiệu lực: gửi lại ĐÚNG payload đó, token mới."""

    async def test_403_resends_the_same_payload_with_a_fresh_token(self):
        page = FakePage()
        tokens = {"n": 0}
        original_evaluate = page.evaluate

        async def evaluate(script, arg=None):
            if "ent.execute" in script:
                tokens["n"] += 1
                return {"ok": True, "token": f"token-{tokens['n']}"}
            return await original_evaluate(script, arg)

        page.evaluate = evaluate
        original_handle = page.handle
        rejected = {"done": False}

        async def handle(url, kwargs):
            if "batchAsyncGenerateVideo" in url and not rejected["done"]:
                rejected["done"] = True
                page.calls.append(url)
                page.submitted.append(("403", url, json.loads(kwargs["data"])))
                return FakeResponse(status=403, body=b"reCAPTCHA expired")
            return await original_handle(url, kwargs)

        page.handle = handle
        driver = FlowApiDriver(page)
        saved = await self.run_driver(driver, [(1, "một")], self.options())

        self.assertEqual(sorted(saved), [1])
        first = page.submitted[0][2]
        second = page.submitted[1][2]
        # Seed và batchId phải y nguyên: đổi chúng là Google tính thành một lần
        # tạo mới, tức đốt thêm một quota cho cùng một prompt.
        self.assertEqual(first["requests"][0]["seed"],
                         second["requests"][0]["seed"])
        self.assertEqual(first["mediaGenerationContext"]["batchId"],
                         second["mediaGenerationContext"]["batchId"])
        self.assertNotEqual(first["clientContext"]["recaptchaContext"]["token"],
                            second["clientContext"]["recaptchaContext"]["token"])


def truncate_first_download(driver, number: int) -> dict:
    """Cắt cụt file của ``number`` ngay sau lượt tải đầu (đĩa đầy, bị ghi đè)."""
    state = {"hit": False}
    real_download = driver._download

    async def download(job, entry, output, actual_name, *, video):
        path = await real_download(job, entry, output, actual_name, video=video)
        if path and job.number == number and not state["hit"]:
            state["hit"] = True
            pathlib.Path(path).write_bytes(b"\0" * 512)
        return path

    driver._download = download
    return state


class SweepRequeueTests(_RunLoopBase):
    """``media_sweep_seconds``: số bị quét đi phải quay lại hàng chờ."""

    async def test_media_that_goes_bad_mid_run_is_regenerated(self):
        # #1 xong ngay rồi hỏng trên đĩa, #2 còn chạy nên vòng lặp vẫn sống đủ
        # lâu để tới lượt soi thư mục. #1 phải được gửi lại và tải lại tử tế.
        page = FakePage(statuses={
            "media-1": ["DONE"],
            "media-2": ["MEDIA_GENERATION_STATUS_PENDING"] * 12 + ["DONE"],
            "media-3": ["DONE"],
        })
        driver = FlowApiDriver(page)
        truncate_first_download(driver, 1)
        options = self.options(concurrency=2, check_interval_seconds=1.0,
                               media_sweep_seconds=5.0,
                               stall_timeout_seconds=100_000.0,
                               api_max_attempts=3)

        saved = await self.run_driver(driver, [(1, "một"), (2, "hai")], options)

        self.assertEqual(sorted(saved), [1, 2])
        self.assertEqual(len(page.submitted), 3, "#1 hỏng nhưng không được gửi lại")
        self.assertGreater((self.output / "1.mp4").stat().st_size, 100_000)

    async def test_result_never_points_at_a_file_that_went_bad(self):
        # Không có vòng soi định kỳ (media_sweep_seconds = 0) thì lượt kiểm cuối
        # là lá chắn duy nhất. Trả về một đường dẫn tới file 512 byte là executor
        # ``publish`` nó như đầu ra hoàn chỉnh và số đó không bao giờ chạy lại.
        page = FakePage()
        driver = FlowApiDriver(page)
        truncate_first_download(driver, 1)
        options = self.options(concurrency=1, media_sweep_seconds=0.0)

        saved = await self.run_driver(driver, [(1, "một")], options)

        self.assertNotIn(1, saved)


if __name__ == "__main__":
    unittest.main()
