"""Đường API của node Flow: gửi prompt, hỏi trạng thái, tải về theo số.

Các test này thay trang Playwright bằng một trang giả trả về đúng những phản hồi
mà labs.google trả, nên chúng kiểm được toàn bộ chuỗi mà không cần Chrome hay
tài khoản Google.
"""
import asyncio
import datetime
import json
import pathlib
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from app.automation.platforms import flow_api
from app.automation.platforms.flow_api import (
    FlowApiDriver, FlowModelKeyMissing, _media_entries, _status_kind,
)

MEDIA_BYTES = b"\0" * 200_000          # trên ngưỡng media_guard mặc định (100 KB)
TINY_BYTES = b"\0" * 1_000             # dưới ngưỡng -> phải bị xoá


class FakeResponse:
    def __init__(self, status=200, body=b"", content_type="application/json"):
        self.status = status
        self._body = body
        self.headers = {"content-type": content_type}

    async def text(self):
        return self._body.decode("utf-8", "replace")

    async def json(self):
        return json.loads(self._body.decode("utf-8"))

    async def body(self):
        return self._body


class FakeRequestContext:
    def __init__(self, page):
        self._page = page

    async def fetch(self, url, **kwargs):
        return await self._page.handle(url, kwargs)


class FakePage:
    """Trang Flow giả: trả session/recaptcha/generate/status/download."""

    def __init__(self, *, statuses=None, media_body=MEDIA_BYTES):
        self.url = "https://labs.google/fx/vi/tools/flow"
        self.request = FakeRequestContext(self)
        self.calls = []
        self.submitted = []
        # statuses[mediaId] = danh sách trạng thái trả lần lượt qua các lượt poll
        self.statuses = statuses or {}
        self.media_body = media_body
        self._counter = 0

    def is_closed(self):
        return False

    async def goto(self, url, **kwargs):
        self.url = url

    async def evaluate(self, script, arg=None):
        if "ent.execute" in script:
            return {"ok": True, "token": "recaptcha-token-gia"}
        if "data-sitekey" in script:
            return "site-key-gia"
        return True                      # thăm dò grecaptcha đã nạp chưa

    async def handle(self, url, kwargs):
        self.calls.append(url)
        body = kwargs.get("data")
        payload = json.loads(body) if body else {}

        if url.startswith(flow_api.SESSION_URL):
            return FakeResponse(body=json.dumps({"access_token": "ya29.gia"}).encode())

        if url.startswith(flow_api.CREATE_PROJECT_URL):
            return FakeResponse(body=json.dumps(
                {"result": {"data": {"json": {"result": {"projectId": "proj-1"}}}}}
            ).encode())

        if url == flow_api.CHECK_STATUS_URL:
            media = []
            for item in payload.get("media", []):
                name = item["name"]
                queue = self.statuses.get(name) or ["DONE"]
                status = queue.pop(0) if len(queue) > 1 else queue[0]
                media.append({"name": name, "projectId": "proj-1",
                              "mediaMetadata": {"mediaStatus": {
                                  "mediaGenerationStatus": status,
                                  "error": {"message": "Flow từ chối"},
                              }}})
            return FakeResponse(body=json.dumps({"media": media}).encode())

        if "batchAsyncGenerateVideo" in url or "batchGenerateImages" in url:
            self._counter += 1
            name = f"media-{self._counter}"
            self.submitted.append((name, url, payload))
            return FakeResponse(body=json.dumps(
                {"media": [{"name": name, "projectId": "proj-1"}]}).encode())

        if url.startswith(flow_api.MEDIA_URL_REDIRECT):
            return FakeResponse(body=self.media_body, content_type="video/mp4")

        return FakeResponse(status=404, body=b"{}")


def make_driver(page, logs=None, **kwargs):
    return FlowApiDriver(page, log=(logs.append if logs is not None else None),
                         **kwargs)


BASE_OPTIONS = {
    "model": "Veo 3.1 - Lite",
    "concurrency": 2,
    "check_interval_seconds": 1.0,
    "random_step_delay_min_seconds": 0.0,
    "random_step_delay_max_seconds": 0.0,
    "navigation_timeout_seconds": 5.0,
    "stall_timeout_seconds": 10_000.0,
    "fail_streak_rotate": 0,
    "media_sweep_seconds": 0.0,
}


class StatusKindTests(unittest.TestCase):
    def test_failure_words_win(self):
        self.assertEqual(_status_kind("MEDIA_GENERATION_STATUS_FAILED"), "failed")
        self.assertEqual(_status_kind("SOMETHING_ERROR"), "failed")

    def test_pending_words(self):
        for value in ("MEDIA_GENERATION_STATUS_PENDING",
                      "MEDIA_GENERATION_STATUS_IN_PROGRESS",
                      "STATUS_UNSPECIFIED", ""):
            self.assertEqual(_status_kind(value), "pending", value)

    def test_real_lifecycle_observed_on_a_live_account(self):
        # Vòng đời thật đo được ngày 22/08/2026 trên profile Flow 002.
        # ACTIVE là "đang render", KHÔNG phải "media đã sống": xếp nó vào ready
        # là đi tải một video chưa tồn tại, ăn 404, và sau vài lượt như thế job
        # bị coi là hỏng rồi gửi lại — đốt quota cho clip vẫn đang chạy.
        self.assertEqual(_status_kind("MEDIA_GENERATION_STATUS_SCHEDULED"), "pending")
        self.assertEqual(_status_kind("MEDIA_GENERATION_STATUS_ACTIVE"), "pending")
        self.assertEqual(_status_kind("MEDIA_GENERATION_STATUS_SUCCESSFUL"), "ready")

    def test_an_unknown_constant_still_gets_probed(self):
        # Google đổi tên hằng số thành công thì thà tốn một request 404 còn hơn
        # ngồi chờ hết api_job_timeout_seconds rồi gửi lại prompt.
        self.assertEqual(_status_kind("MEDIA_GENERATION_STATUS_WHATEVER_NEW"), "ready")


class MediaEntriesTests(unittest.TestCase):
    def test_v2_media_list(self):
        entries = _media_entries({"media": [{"name": "abc", "projectId": "p"}]})
        self.assertEqual(entries[0]["name"], "abc")

    def test_v1_operations_are_normalized(self):
        entries = _media_entries({"operations": [
            {"sceneId": "s1", "projectId": "p", "status": "X",
             "operation": {"name": "s1"}}]})
        self.assertEqual(entries[0]["name"], "s1")
        self.assertEqual(
            entries[0]["mediaMetadata"]["mediaStatus"]["mediaGenerationStatus"], "X")


class ModelKeyTests(unittest.TestCase):
    def test_known_video_model(self):
        driver = FlowApiDriver(None)
        self.assertEqual(driver._resolve_model("Veo 3.1 - Lite"),
                         ("video", "veo_3_1_t2v_lite_low_priority"))

    def test_image_model_routes_to_image_branch(self):
        # Danh mục model của chính Flow (flow.projectInitialData -> modelConfig,
        # đọc thật 22/08/2026) xếp "🍌 Nano Banana 2" vào họ ``narwhal_display``
        # với khoá NARWHAL. GEM_PIX_2 là khoá của họ "🍌 Nano Banana Pro".
        driver = FlowApiDriver(None)
        self.assertEqual(driver._resolve_model("Nano Banana 2"),
                         ("image", "NARWHAL"))
        self.assertEqual(driver._resolve_model("Nano Banana Pro"),
                         ("image", "GEM_PIX_2"))

    def test_omni_flash_is_a_video_model(self):
        # ``abra`` nằm trong videoModelFamilies chứ không phải imageModelFamilies:
        # xếp nhầm nó sang nhánh ảnh là gửi prompt tới sai endpoint.
        driver = FlowApiDriver(None)
        kind, key = driver._resolve_model("Omni Flash")
        self.assertEqual(kind, "video")
        self.assertTrue(key.startswith("abra_"), key)

    def test_unknown_key_refuses_instead_of_guessing(self):
        driver = FlowApiDriver(None)
        with self.assertRaises(FlowModelKeyMissing) as ctx:
            driver._resolve_model("Veo 9 - Không Có Thật")
        self.assertIn("sniff_flow_model_keys", str(ctx.exception))

    def test_configured_key_fills_the_gap(self):
        driver = FlowApiDriver(None, model_keys={"Veo 9 - Không Có Thật": "veo_x"})
        self.assertEqual(driver._resolve_model("Veo 9 - Không Có Thật"),
                         ("video", "veo_x"))

    def test_portrait_uses_the_portrait_key(self):
        # ``veo_3_1_t2v_fast_ultra`` chỉ hỗ trợ LANDSCAPE; khung dọc là khoá riêng.
        driver = FlowApiDriver(None)
        self.assertEqual(driver._resolve_model("Veo 3.1 - Fast", "16:9"),
                         ("video", "veo_3_1_t2v_fast_ultra"))
        self.assertEqual(driver._resolve_model("Veo 3.1 - Fast", "9:16"),
                         ("video", "veo_3_1_t2v_fast_portrait_ultra"))
        self.assertEqual(driver._resolve_model("Veo 3.1 - Quality", "9:16"),
                         ("video", "veo_3_1_t2v_portrait"))

    def test_portrait_never_overrides_a_hand_written_key(self):
        # Người dùng gõ tay một khoá thì đó là ý định rõ ràng, không được đổi.
        driver = FlowApiDriver(None, model_keys={"Veo 3.1 - Fast": "khoa_tay"})
        self.assertEqual(driver._resolve_model("Veo 3.1 - Fast", "9:16"),
                         ("video", "khoa_tay"))

    def test_lite_key_is_unchanged_for_both_aspects(self):
        # Khoá Lite đã chạy thật đầu-cuối; không có biến thể dọc nên giữ nguyên.
        driver = FlowApiDriver(None)
        for aspect in ("16:9", "9:16", "1:1"):
            self.assertEqual(driver._resolve_model("Veo 3.1 - Lite", aspect),
                             ("video", "veo_3_1_t2v_lite_low_priority"))


class RunTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.output = pathlib.Path(self._tmp.name)
        patcher = patch("app.automation.platforms.flow_api.asyncio.sleep",
                        new=AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    async def _count_peak_inflight(self, options, prompt_count=12):
        """Số job nhiều nhất từng bay cùng lúc trong một lần ``run``."""
        page = FakePage(statuses={f"media-{n}": ["MEDIA_GENERATION_STATUS_ACTIVE",
                                                 "MEDIA_GENERATION_STATUS_SUCCESSFUL"]
                                  for n in range(1, prompt_count + 1)})
        driver = make_driver(page)
        peak = 0
        original = driver._check_status

        async def spy(jobs):
            nonlocal peak
            peak = max(peak, len(jobs))
            return await original(jobs)

        driver._check_status = spy
        await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(n, f"prompt {n}") for n in range(1, prompt_count + 1)],
            output_folder=self.output, options=options)
        return peak

    async def test_api_concurrency_drives_how_many_run_at_once(self):
        options = dict(BASE_OPTIONS)
        options.pop("concurrency", None)
        options["api_concurrency"] = 8
        self.assertEqual(await self._count_peak_inflight(options), 8)

    async def test_api_concurrency_wins_over_the_dom_setting(self):
        # ``concurrency`` là trần cứng của công cụ Batch Media Master; đường API
        # không chịu trần đó, nên nó phải bị bỏ qua khi có api_concurrency.
        options = dict(BASE_OPTIONS)
        options["concurrency"] = 5
        options["api_concurrency"] = 10
        self.assertEqual(await self._count_peak_inflight(options), 10)

    async def test_video_status_is_polled_while_a_large_batch_is_still_submitting(self):
        """Video đầu không được nằm chờ tới lúc gửi đủ ``api_concurrency``.

        Request tạo video thật có thể mất nhiều giây. Với mức song song 30,
        vòng gửi cũ mất vài phút mới hỏi trạng thái lần đầu; dừng app trong
        khoảng đó làm mất toàn bộ media id chỉ nằm trong RAM và không tải clip
        nào dù Flow đã render xong.
        """
        page = FakePage(statuses={
            f"media-{n}": ["MEDIA_GENERATION_STATUS_SUCCESSFUL"]
            for n in range(1, 4)
        })
        driver = make_driver(page)
        events = []
        clock = [0.0]
        original_submit = driver._submit_video
        original_check = driver._check_status

        async def slow_submit(**kwargs):
            events.append(f"submit-{kwargs['number']}")
            entry = await original_submit(**kwargs)
            clock[0] += 6.0
            return entry

        async def spy_check(jobs):
            events.append("poll")
            return await original_check(jobs)

        driver._submit_video = slow_submit
        driver._check_status = spy_check
        options = dict(BASE_OPTIONS)
        options["api_concurrency"] = 30
        options["check_interval_seconds"] = 5

        with patch("app.automation.platforms.flow_api.time.monotonic",
                   new=lambda: clock[0]):
            saved = await driver.run(
                profile_id="p1", profile_name="Flow 001",
                prompts=[(n, f"prompt {n}") for n in range(1, 4)],
                output_folder=self.output, options=options)

        self.assertEqual(sorted(saved), [1, 2, 3])
        self.assertLess(events.index("poll"), events.index("submit-2"), events)

    def test_default_api_concurrency_is_thirty(self):
        from app.core.config import FlowConfig
        self.assertEqual(FlowConfig().api_concurrency, 30)
        # Đường DOM giữ nguyên trần của công cụ.
        self.assertEqual(FlowConfig().concurrency, 5)

    async def test_prompts_land_on_their_own_global_numbers(self):
        page = FakePage(statuses={
            "media-1": ["MEDIA_GENERATION_STATUS_PENDING", "DONE"],
            "media-2": ["DONE"],
        })
        logs = []
        driver = make_driver(page, logs)
        saved = await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(7, "prompt bảy"), (8, "prompt tám")],
            output_folder=self.output, options=dict(BASE_OPTIONS))

        self.assertEqual(sorted(saved), [7, 8])
        # Số thứ tự do driver đặt, không phải do công cụ -> không có bước đổi tên.
        self.assertTrue((self.output / "7.mp4").exists())
        self.assertTrue((self.output / "8.mp4").exists())
        self.assertEqual(len(page.submitted), 2)

    async def test_a_rendering_job_is_not_downloaded_early(self):
        # Đây là hồi quy của một bug đo được lúc chạy thật: ACTIVE bị xếp thành
        # "xong" nên driver tải sớm và ăn 404. Mỗi lần như thế cộng một
        # ``miss``; đủ ``api_download_attempts`` là prompt bị gửi lại dù video
        # vẫn đang render bình thường.
        page = FakePage(statuses={"media-1": [
            "MEDIA_GENERATION_STATUS_SCHEDULED",
            "MEDIA_GENERATION_STATUS_ACTIVE",
            "MEDIA_GENERATION_STATUS_SUCCESSFUL",
        ]})
        driver = make_driver(page)
        saved = await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "prompt")],
            output_folder=self.output, options=dict(BASE_OPTIONS))

        self.assertEqual(sorted(saved), [1])
        downloads = [url for url in page.calls
                     if url.startswith(flow_api.MEDIA_URL_REDIRECT)]
        self.assertEqual(len(downloads), 1, "chỉ được tải sau khi Flow báo xong")
        self.assertEqual(len(page.submitted), 1, "không được gửi lại prompt")

    async def test_prompt_text_and_model_key_reach_the_payload(self):
        page = FakePage()
        driver = make_driver(page)
        await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "một con mèo")],
            output_folder=self.output, options=dict(BASE_OPTIONS))

        _name, url, payload = page.submitted[0]
        self.assertEqual(url, flow_api.T2V_URL)
        request = payload["requests"][0]
        self.assertEqual(request["videoModelKey"], "veo_3_1_t2v_lite_low_priority")
        self.assertEqual(
            request["textInput"]["structuredPrompt"]["parts"][0]["text"],
            "một con mèo")
        self.assertEqual(request["aspectRatio"], "VIDEO_ASPECT_RATIO_LANDSCAPE")
        self.assertEqual(
            payload["clientContext"]["recaptchaContext"]["token"],
            "recaptcha-token-gia")

    async def test_failed_job_is_retried_then_given_up(self):
        page = FakePage(statuses={f"media-{n}": ["MEDIA_GENERATION_STATUS_FAILED"]
                                  for n in range(1, 6)})
        logs = []
        driver = make_driver(page, logs)
        options = dict(BASE_OPTIONS)
        options["api_max_attempts"] = 3
        saved = await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "prompt hỏng")],
            output_folder=self.output, options=options)

        self.assertEqual(saved, {})
        self.assertEqual(len(page.submitted), 3)
        self.assertTrue(any("hỏng hẳn sau 3 lần" in line for line in logs))

    async def test_undersized_media_is_deleted_and_regenerated(self):
        page = FakePage(media_body=TINY_BYTES)
        logs = []
        driver = make_driver(page, logs)
        options = dict(BASE_OPTIONS)
        options["api_max_attempts"] = 1
        saved = await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(3, "prompt")],
            output_folder=self.output, options=options)

        # File tí hon bị xoá, số 3 vẫn nằm trong danh sách thiếu.
        self.assertEqual(saved, {})
        self.assertFalse((self.output / "3.mp4").exists())
        self.assertTrue(any("HỎNG" in line for line in logs))

    async def test_files_already_on_disk_are_not_regenerated(self):
        (self.output / "5.mp4").write_bytes(MEDIA_BYTES)
        page = FakePage()
        driver = make_driver(page)
        saved = await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(5, "prompt năm")],
            output_folder=self.output, options=dict(BASE_OPTIONS))

        self.assertEqual(sorted(saved), [5])
        self.assertEqual(page.submitted, [])

    async def _peak_parallel_downloads(self, *, prompts: int, release_at: int,
                                       options: dict) -> int:
        """Số media nhiều nhất từng được tải cùng lúc trong một lượt kiểm tra.

        Không dùng đồng hồ: mỗi lượt tải giả dừng lại ở một cổng chung, và cổng
        chỉ mở khi đã đủ ``release_at`` lượt cùng đứng chờ. Tải tuần tự thì lượt
        đầu tiên đứng mãi -> ``wait_for`` bên dưới bắt được ngay.
        """
        state = {"in_flight": 0, "peak": 0}
        gate = asyncio.Event()

        async def fake_download(job, entry, output, actual_name, *, video):
            state["in_flight"] += 1
            state["peak"] = max(state["peak"], state["in_flight"])
            if state["in_flight"] >= release_at:
                gate.set()
            await gate.wait()
            state["in_flight"] -= 1
            path = pathlib.Path(output) / f"{job.number}.mp4"
            path.write_bytes(MEDIA_BYTES)
            return str(path)

        page = FakePage()
        driver = make_driver(page)
        driver._download = fake_download
        saved = await asyncio.wait_for(
            driver.run(profile_id="p1", profile_name="Flow 001",
                       prompts=[(n, f"prompt {n}") for n in range(1, prompts + 1)],
                       output_folder=self.output, options=options),
            timeout=10)
        self.assertEqual(len(saved), prompts)
        return state["peak"]

    async def test_media_ready_in_one_round_downloads_in_parallel(self):
        """Một lượt hỏi trạng thái trả về 4 clip xong -> tải cả 4 cùng lúc.

        Tải lần lượt thì suốt thời gian đó không ai hỏi trạng thái và cũng
        không prompt mới nào được gửi đi: cả profile đứng chờ đúng một file.
        """
        options = dict(BASE_OPTIONS)
        options["api_concurrency"] = 4
        self.assertEqual(
            await self._peak_parallel_downloads(prompts=4, release_at=4,
                                                options=options),
            4)

    async def test_parallel_downloads_stay_under_the_ram_ceiling(self):
        """Trần tải song song là trần RAM: cả file nằm trong bộ nhớ khi tải."""
        options = dict(BASE_OPTIONS)
        options["api_concurrency"] = 12
        peak = await self._peak_parallel_downloads(
            prompts=12, release_at=flow_api.MAX_PARALLEL_DOWNLOADS, options=options)
        self.assertEqual(peak, flow_api.MAX_PARALLEL_DOWNLOADS)
        self.assertLess(flow_api.MAX_PARALLEL_DOWNLOADS, 12)

    async def test_progress_keys_match_the_dom_driver(self):
        # Executor và giao diện đọc đúng bộ khoá này; đổi tên là gãy bảng tiến độ.
        seen = []
        page = FakePage()
        driver = FlowApiDriver(page, progress=seen.append)
        await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "prompt")],
            output_folder=self.output, options=dict(BASE_OPTIONS))

        self.assertTrue(seen)
        self.assertEqual(
            set(seen[-1]),
            {"profile_id", "profile", "active", "finished", "failed", "saved", "total"})

    def _uploading_page(self):
        """FakePage trả sẵn mediaGenerationId cho mọi lượt upload ảnh."""
        page = FakePage()
        original = page.handle

        async def handle(url, kwargs):
            if url == flow_api.UPLOAD_IMAGE_URL:
                page.calls.append(url)
                index = sum(1 for call in page.calls
                            if call == flow_api.UPLOAD_IMAGE_URL)
                return FakeResponse(body=json.dumps(
                    {"mediaGenerationId": f"img-{index}"}).encode())
            return await original(url, kwargs)

        page.handle = handle
        return page

    def _image(self, name: str) -> str:
        path = self.output / name
        path.write_bytes(b"\x89PNG" + b"\0" * 500)
        return str(path)

    async def test_one_character_image_is_a_reference_not_a_start_frame(self):
        """Cổng tên là "Nhân vật", nên một ảnh mặc định là ảnh nhân vật.

        Trước đây một ảnh LUÔN bị ép thành khung hình đầu và không có cách nào
        đổi — người dùng tưởng đang gán nhân vật, thực tế đang ép frame đầu.
        """
        page = self._uploading_page()
        driver = make_driver(page)
        await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "prompt có A")], output_folder=self.output,
            options=dict(BASE_OPTIONS),
            character_images=[(self._image("nhan_vat.png"), "A")])

        _name, url, payload = page.submitted[0]
        self.assertEqual(url, flow_api.REFERENCE_IMAGES_URL)
        self.assertEqual(payload["requests"][0]["referenceImages"],
                         [{"mediaId": "img-1"}])

    async def test_start_image_role_still_available_on_demand(self):
        page = self._uploading_page()
        driver = make_driver(page)
        await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "prompt có A")], output_folder=self.output,
            options={**BASE_OPTIONS, "image_role": "start_image"},
            character_images=[(self._image("khung_dau.png"), "A")])

        _name, url, payload = page.submitted[0]
        self.assertEqual(url, flow_api.START_IMAGE_URL)
        self.assertEqual(payload["requests"][0]["startImage"]["mediaId"], "img-1")

    async def test_images_switch_the_model_key_off_the_t2v_branch(self):
        """Khoá ``t2v`` khai ``maxImageInputs: 0`` — gửi ảnh kèm nó là sai nhánh.

        Kiểm chứng 24/08/2026 từ ``flow.projectInitialData`` của tài khoản thật:
        mỗi họ model có ba nhánh khoá riêng (t2v / i2v / r2v).
        """
        page = self._uploading_page()
        driver = make_driver(page)
        await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "prompt có A")], output_folder=self.output,
            options=dict(BASE_OPTIONS),
            character_images=[(self._image("a.png"), "A")])

        _name, _url, payload = page.submitted[0]
        self.assertEqual(payload["requests"][0]["videoModelKey"],
                         "veo_3_1_r2v_lite_low_priority")

    async def test_start_image_uses_the_i2v_branch(self):
        page = self._uploading_page()
        driver = make_driver(page)
        await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "prompt có A")], output_folder=self.output,
            options={**BASE_OPTIONS, "image_role": "start_image"},
            character_images=[(self._image("a.png"), "A")])

        _name, _url, payload = page.submitted[0]
        self.assertEqual(payload["requests"][0]["videoModelKey"],
                         "veo_3_1_i2v_lite_low_priority")

    async def test_no_image_keeps_the_plain_t2v_key(self):
        page = FakePage()
        driver = make_driver(page)
        await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "prompt")], output_folder=self.output,
            options=dict(BASE_OPTIONS))

        _name, url, payload = page.submitted[0]
        self.assertEqual(url, flow_api.T2V_URL)
        self.assertEqual(payload["requests"][0]["videoModelKey"],
                         "veo_3_1_t2v_lite_low_priority")

    async def test_three_characters_all_reach_the_payload(self):
        page = self._uploading_page()
        driver = make_driver(page)
        await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "prompt có A, B và C")], output_folder=self.output,
            options=dict(BASE_OPTIONS),
            character_images=[(self._image("a.png"), "A"),
                              (self._image("b.png"), "B"),
                              (self._image("c.png"), "C")])

        _name, url, payload = page.submitted[0]
        self.assertEqual(url, flow_api.REFERENCE_IMAGES_URL)
        self.assertEqual(
            payload["requests"][0]["referenceImages"],
            [{"mediaId": "img-1"}, {"mediaId": "img-2"}, {"mediaId": "img-3"}])

    async def test_a_model_without_a_reference_branch_says_so(self):
        """Veo 3.1 - Quality không có nhánh r2v; phải báo thẳng, không gửi liều."""
        page = self._uploading_page()
        driver = make_driver(page)
        with self.assertRaises(flow_api.FlowModelKeyMissing) as caught:
            await driver.run(
                profile_id="p1", profile_name="Flow 001",
                prompts=[(1, "prompt")], output_folder=self.output,
                options={**BASE_OPTIONS, "model": "Veo 3.1 - Quality"},
                character_images=[(self._image("a.png"), "A")])

        self.assertIn("ảnh nhân vật", str(caught.exception))

    async def test_two_character_images_use_labs_reference_image_schema(self):
        page = FakePage()
        driver = make_driver(page)

        await driver._submit_video(
            number=8,
            prompt="hai nhân vật",
            project_id="proj-1",
            model_key="veo_3_1_t2v_lite_low_priority",
            aspect="16:9",
            character_ids=["img-1", "img-2"],
        )

        _name, url, payload = page.submitted[0]
        self.assertEqual(url, flow_api.REFERENCE_IMAGES_URL)
        self.assertEqual(
            payload["requests"][0]["referenceImages"],
            [{"mediaId": "img-1"}, {"mediaId": "img-2"}],
        )


# ── nhánh ảnh: Flow trả kết quả ĐỒNG BỘ ──────────────────────────────────
#
# Ba hằng số dưới đây chép lại đúng hình dạng phản hồi thật đo được ngày
# 22/08/2026 (profile Flow 002, model NARWHAL/GEM_PIX_2), đã rút bớt cho gọn.

JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01" + b"\0" * 200_000
COMPRESSED_JPEG_BYTES = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01" + b"\0" * (61 * 1024)
)
FIFE_BASE = "https://flow-content.google/image/img-1"
FIFE_URL = FIFE_BASE + "?Expires=1787413656&KeyName=k&Signature=s"

# Phản hồi ``flowMedia:batchGenerateImages``: ảnh đã XONG, có URL đã ký, và
# KHÔNG có ``mediaStatus`` nào cả.
REAL_IMAGE_RESPONSE = {
    "media": [{
        "name": "img-1",
        "workflowId": "wf-1",
        "image": {
            "generatedImage": {
                "seed": 1888217898,
                "modelNameType": "NARWHAL",
                "workflowId": "wf-1",
                "fifeUrl": FIFE_URL,
                "aspectRatio": "IMAGE_ASPECT_RATIO_LANDSCAPE",
                "mediaId": "img-1",
            },
            "dimensions": {"width": 1376, "height": 768},
        },
    }],
    "workflows": [{"name": "wf-1", "projectId": "proj-1"}],
}

# Phản hồi ``video:batchAsyncGenerateVideoText``: clip mới XẾP LỊCH, ``video``
# có mặt nhưng không chứa URL nào.
REAL_VIDEO_SCHEDULED_ENTRY = {
    "name": "vid-1",
    "projectId": "proj-1",
    "mediaMetadata": {
        "mediaStatus": {"mediaGenerationStatus": "MEDIA_GENERATION_STATUS_SCHEDULED"},
    },
    "video": {
        "generatedVideo": {"seed": 115599142, "model": "veo_3_1_t2v_lite_low_priority",
                           "aspectRatio": "VIDEO_ASPECT_RATIO_LANDSCAPE"},
        "dimensions": {"length": "8s"},
        "operation": {"name": "vid-1"},
    },
}


class FakeImagePage(FakePage):
    """Trang giả cho nhánh ảnh, trả đúng hình dạng thật của Google."""

    def __init__(self, *, media_body=JPEG_BYTES, **kwargs):
        super().__init__(media_body=media_body, **kwargs)
        self.status_calls = 0

    async def handle(self, url, kwargs):
        if "batchGenerateImages" in url:
            self.calls.append(url)
            payload = json.loads(kwargs.get("data") or "{}")
            self.submitted.append(("img-1", url, payload))
            return FakeResponse(body=json.dumps(REAL_IMAGE_RESPONSE).encode())
        if url == flow_api.CHECK_STATUS_URL:
            # Endpoint trạng thái VIDEO không biết media ảnh. Đây là phản hồi
            # thật của nó khi bị hỏi về một tấm ảnh.
            self.status_calls += 1
            self.calls.append(url)
            return FakeResponse(body=json.dumps({"media": [{
                "name": "img-1",
                "mediaMetadata": {"mediaStatus": {
                    "mediaGenerationStatus": "MEDIA_GENERATION_STATUS_FAILED",
                    "error": {"message": "Operation data for media not found."},
                }},
            }]}).encode())
        if url.startswith(FIFE_BASE):
            self.calls.append(url)
            return FakeResponse(body=self.media_body, content_type="image/jpeg")
        return await super().handle(url, kwargs)


class DirectUrlTests(unittest.TestCase):
    def test_image_url_is_found_one_level_deeper(self):
        # Bản cũ chỉ dò ``image.fifeUrl`` nên bỏ sót URL thật.
        entry = dict(REAL_IMAGE_RESPONSE["media"][0])
        self.assertEqual(flow_api._entry_direct_url(entry), FIFE_URL)

    def test_a_scheduled_video_still_has_no_url(self):
        # Quan trọng: dò sâu hơn KHÔNG được biến clip đang render thành "đã
        # xong" — đó chính là con bug 404 của lần chạy trước.
        self.assertEqual(
            flow_api._entry_direct_url(dict(REAL_VIDEO_SCHEDULED_ENTRY)), "")

    def test_mark_ready_never_overwrites_a_real_status(self):
        entry = dict(REAL_VIDEO_SCHEDULED_ENTRY)
        self.assertFalse(flow_api._mark_ready_if_complete(entry))
        self.assertEqual(_status_kind(flow_api._entry_status(entry)), "pending")

    def test_mark_ready_stamps_a_finished_image(self):
        entry = dict(REAL_IMAGE_RESPONSE["media"][0])
        self.assertTrue(flow_api._mark_ready_if_complete(entry))
        self.assertEqual(_status_kind(flow_api._entry_status(entry)), "ready")


class ImageBranchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.output = pathlib.Path(self._tmp.name)
        patcher = patch("app.automation.platforms.flow_api.asyncio.sleep",
                        new=AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    async def _run(self, page):
        options = dict(BASE_OPTIONS)
        options["model"] = "Nano Banana 2"
        options["api_max_attempts"] = 1
        driver = make_driver(page)
        return await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "một chiếc xe đạp đỏ")],
            output_folder=self.output, options=options)

    async def test_a_finished_image_is_saved_not_declared_failed(self):
        # Hồi quy của lần chạy thật 22/08/2026: ảnh xong ngay trong phản hồi tạo,
        # nhưng driver vẫn đi hỏi endpoint trạng thái video và nhận
        # "Operation data for media not found." -> vứt một tấm ảnh dùng được.
        page = FakeImagePage()
        saved = await self._run(page)

        self.assertEqual(sorted(saved), [1])
        target = self.output / "1.jpg"
        self.assertTrue(target.exists(), "content-type image/jpeg phải ra đuôi .jpg")
        self.assertTrue(target.read_bytes().startswith(b"\xff\xd8\xff"))

    async def test_the_video_status_endpoint_is_never_asked_about_an_image(self):
        page = FakeImagePage()
        await self._run(page)
        self.assertEqual(page.status_calls, 0)

    async def test_the_signed_url_from_the_response_is_used_directly(self):
        page = FakeImagePage()
        await self._run(page)
        self.assertIn(FIFE_URL, page.calls)
        self.assertFalse([url for url in page.calls
                          if url.startswith(flow_api.MEDIA_URL_REDIRECT)])

    async def test_the_image_payload_carries_the_configured_key(self):
        page = FakeImagePage()
        await self._run(page)
        _name, url, payload = page.submitted[0]
        self.assertIn("flowMedia:batchGenerateImages", url)
        request = payload["requests"][0]
        self.assertEqual(request["imageModelName"], "NARWHAL")
        self.assertEqual(request["imageAspectRatio"], "IMAGE_ASPECT_RATIO_LANDSCAPE")
        self.assertEqual(
            request["structuredPrompt"]["parts"][0]["text"], "một chiếc xe đạp đỏ")

    async def test_a_valid_compressed_image_uses_the_image_size_threshold(self):
        """Flow có thể trả JPEG thật chỉ khoảng 61 KB; ngưỡng video là 100 KB."""
        page = FakeImagePage(media_body=COMPRESSED_JPEG_BYTES)
        options = dict(BASE_OPTIONS)
        options.update({
            "model": "Nano Banana Pro",
            "min_media_kb": 100,
            "min_image_kb": 10,
            "api_max_attempts": 1,
        })
        driver = make_driver(page)

        saved = await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "ảnh JPEG nén tốt")],
            output_folder=self.output, options=options)

        self.assertEqual(sorted(saved), [1])
        self.assertEqual((self.output / "1.jpg").stat().st_size,
                         len(COMPRESSED_JPEG_BYTES))

    async def test_one_generate_call_only(self):
        # Ảnh xong ngay thì không được có lượt gửi lại nào: mỗi lượt là quota thật.
        page = FakeImagePage()
        await self._run(page)
        self.assertEqual(len(page.submitted), 1)

    async def test_each_finished_image_is_downloaded_before_the_next_prompt(self):
        """Ảnh đồng bộ không được nằm chờ tới khi lấp đầy api_concurrency.

        Với trần mặc định 30 và mỗi lần sinh ảnh mất hàng chục giây, cách cũ gửi
        đủ 30 prompt rồi mới tải khiến ảnh đầu tiên nằm trên Flow khoảng 15 phút;
        dừng node giữa chừng thì thư mục chỉ còn checkpoint dù trang đã có nhiều
        ảnh. URL ảnh đầu phải được tải trước request tạo ảnh thứ hai.
        """
        page = FakeImagePage()
        options = dict(BASE_OPTIONS)
        options.update({
            "model": "Nano Banana Pro",
            "api_concurrency": 30,
            "api_max_attempts": 1,
        })
        driver = make_driver(page)

        saved = await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "ảnh thứ nhất"), (2, "ảnh thứ hai")],
            output_folder=self.output, options=options)

        generate_calls = [i for i, url in enumerate(page.calls)
                          if "batchGenerateImages" in url]
        first_download = page.calls.index(FIFE_URL)
        self.assertEqual(sorted(saved), [1, 2])
        self.assertLess(first_download, generate_calls[1])


UNAUTHORIZED_BODY = json.dumps({"error": {"json": {
    "message": "UNAUTHORIZED", "code": -32001,
    "data": {"code": "UNAUTHORIZED", "httpStatus": 401,
             "path": "project.createProject"},
}}}).encode()


class FakeLoggedOutPage(FakePage):
    """labs.google trả UNAUTHORIZED cho project.createProject.

    ``session_body`` tách riêng vì hai cảnh khác nhau: phiên rỗng (đăng xuất
    hẳn) phải chết ngay ở bước xin Bearer, còn phiên còn access_token mà trpc
    vẫn từ chối thì phải thử lại rồi mới báo là mất đăng nhập.
    """

    def __init__(self, *, session_body=None, fail_creates=99, **kwargs):
        super().__init__(**kwargs)
        self.session_body = (session_body if session_body is not None
                             else json.dumps({"access_token": "ya29.gia"}).encode())
        self.fail_creates = fail_creates
        self.create_calls = []

    async def handle(self, url, kwargs):
        if url.startswith(flow_api.SESSION_URL):
            self.calls.append(url)
            return FakeResponse(body=self.session_body)
        if url.startswith(flow_api.CREATE_PROJECT_URL):
            self.calls.append(url)
            self.create_calls.append(kwargs.get("headers") or {})
            if len(self.create_calls) <= self.fail_creates:
                return FakeResponse(status=401, body=UNAUTHORIZED_BODY)
        return await super().handle(url, kwargs)


class CreateProjectUnauthorizedTests(unittest.IsolatedAsyncioTestCase):
    """HTTP 401 ở project.createProject phải nói ra "profile mất đăng nhập"."""

    async def test_the_call_carries_the_bearer(self):
        page = FakeLoggedOutPage(fail_creates=0)
        driver = make_driver(page)
        self.assertEqual(await driver._create_project("Flow"), "proj-1")
        self.assertEqual(page.create_calls[0].get("authorization"), "Bearer ya29.gia")

    async def test_a_stale_session_is_retried_then_succeeds(self):
        # 401 lần đầu là phiên cũ: xin lại token rồi gọi lại, không được bỏ lô.
        page = FakeLoggedOutPage(fail_creates=1)
        logs = []
        driver = make_driver(page, logs=logs)
        with patch.object(flow_api.asyncio, "sleep", AsyncMock()):
            self.assertEqual(await driver._create_project("Flow"), "proj-1")
        self.assertEqual(len(page.create_calls), 2)
        self.assertTrue(any("xin lại phiên" in line for line in logs), logs)

    async def test_a_dead_session_names_the_real_cause(self):
        page = FakeLoggedOutPage()
        driver = make_driver(page)
        with patch.object(flow_api.asyncio, "sleep", AsyncMock()):
            with self.assertRaises(flow_api.FlowSetupTimeout) as caught:
                await driver._create_project("Flow 003")
        message = str(caught.exception)
        self.assertIn("Flow 003", message)
        self.assertIn("labs.google", message)
        self.assertEqual(len(page.create_calls), 3)

    async def test_a_logged_out_profile_stops_before_creating(self):
        # Phiên rỗng: đừng bắn trpc rồi đoán bệnh từ 401, báo ngay ở bước phiên.
        page = FakeLoggedOutPage(session_body=b"{}")
        driver = make_driver(page)
        driver._name = "Flow 004"
        with patch.object(flow_api.asyncio, "sleep", AsyncMock()):
            with self.assertRaises(flow_api.FlowSetupTimeout) as caught:
                await driver._create_project("Flow 004")
        self.assertIn("đăng xuất", str(caught.exception))
        self.assertEqual(page.create_calls, [])


def _session(*, token="ya29.gia", hours=None, error=None):
    """Thân phản hồi ``/fx/api/auth/session`` dựng theo giờ tương đối."""
    body = {}
    if token:
        body["access_token"] = token
    if hours is not None:
        when = (datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(hours=hours))
        body["expires"] = when.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    if error:
        body["error"] = error
    return json.dumps(body).encode()


class ExpiredSessionTests(unittest.IsolatedAsyncioTestCase):
    """Phiên hết hạn phải chết ngay ở bước xin Bearer, không đợi 401 của trpc.

    07/09/2026 profile "Flow" trả về access_token + ``error`` + ``expires`` đã
    qua. Driver cũ chỉ hỏi "có token không" nên đi tiếp, rồi ăn 401 ba lần ở
    ``project.createProject`` — đúng bệnh nhưng thông báo dẫn người đọc đi sai
    hướng (tưởng Google đổi API).
    """

    async def test_an_expired_session_never_reaches_create_project(self):
        page = FakeLoggedOutPage(session_body=_session(hours=-1))
        driver = make_driver(page)
        driver._name = "Flow"
        with patch.object(flow_api.asyncio, "sleep", AsyncMock()):
            with self.assertRaises(flow_api.FlowSetupTimeout) as caught:
                await driver._create_project("Flow")
        self.assertIn("hết hạn", str(caught.exception))
        self.assertEqual(page.create_calls, [])

    async def test_a_dead_session_is_not_asked_three_times(self):
        # Hỏi lại chỉ nhận đúng câu trả lời đó: một lần là đủ để kết luận.
        page = FakeLoggedOutPage(session_body=_session(hours=-1))
        driver = make_driver(page)
        with patch.object(flow_api.asyncio, "sleep", AsyncMock()):
            with self.assertRaises(flow_api.FlowSetupTimeout):
                await driver._bearer_token()
        self.assertEqual(len(page.calls), 1, page.calls)

    async def test_a_refresh_error_counts_as_dead_even_before_expiry(self):
        page = FakeLoggedOutPage(
            session_body=_session(hours=5, error="RefreshAccessTokenError"))
        driver = make_driver(page)
        with patch.object(flow_api.asyncio, "sleep", AsyncMock()):
            with self.assertRaises(flow_api.FlowSetupTimeout) as caught:
                await driver._bearer_token()
        self.assertIn("RefreshAccessTokenError", str(caught.exception))

    async def test_a_live_session_still_passes(self):
        page = FakeLoggedOutPage(session_body=_session(hours=5), fail_creates=0)
        driver = make_driver(page)
        self.assertEqual(await driver._bearer_token(), "ya29.gia")
        self.assertEqual(await driver._create_project("Flow 002"), "proj-1")

    async def test_the_cached_token_is_dropped_before_it_expires(self):
        # Phiên chỉ còn 5 phút: giữ token đủ 10 phút như mặc định là chắc chắn
        # có lúc gửi đi một token đã chết.
        page = FakeLoggedOutPage(session_body=_session(hours=5 / 60),
                                 fail_creates=0)
        driver = make_driver(page)
        self.assertEqual(await driver._bearer_token(), "ya29.gia")
        ttl = driver._bearer_until - driver._bearer_at
        self.assertLess(ttl, driver._bearer_ttl_s)
        self.assertLessEqual(ttl, 300.0 - flow_api.SESSION_SKEW_S + 1.0)

    async def test_a_long_session_keeps_the_normal_ten_minute_cache(self):
        page = FakeLoggedOutPage(session_body=_session(hours=5), fail_creates=0)
        driver = make_driver(page)
        await driver._bearer_token()
        self.assertAlmostEqual(driver._bearer_until - driver._bearer_at,
                               driver._bearer_ttl_s, places=1)


class SessionProblemTests(unittest.TestCase):
    """``session_problem`` là chỗ duy nhất đọc ra "phiên này còn dùng được không"."""

    def test_a_healthy_session_reports_nothing(self):
        self.assertEqual(flow_api.session_problem(
            {"access_token": "ya29.x", "expires": "2099-01-01T00:00:00.000Z"}), "")

    def test_a_session_without_expiry_is_left_alone(self):
        self.assertEqual(flow_api.session_problem({"access_token": "ya29.x"}), "")

    def test_an_unparsable_expiry_is_not_treated_as_expired(self):
        # Google đổi định dạng thì đừng tự khoá cả lô: cứ để lời gọi thật phán.
        self.assertEqual(flow_api.session_problem(
            {"access_token": "ya29.x", "expires": "hôm qua"}), "")

    def test_an_expiry_inside_the_skew_window_already_counts_as_dead(self):
        when = (datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(seconds=flow_api.SESSION_SKEW_S / 2))
        problem = flow_api.session_problem(
            {"access_token": "ya29.x",
             "expires": when.strftime("%Y-%m-%dT%H:%M:%S.000Z")})
        self.assertIn("hết hạn", problem)


if __name__ == "__main__":
    unittest.main()
