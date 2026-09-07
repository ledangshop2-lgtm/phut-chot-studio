from __future__ import annotations

import asyncio
import pathlib
import random
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.automation.urban_vpn import (
    COUNTRY_ISO,
    VpnChangeResult,
    VpnResult,
    VpnRotationManager,
)
from app.automation.platforms.flow import FlowBatchMediaDriver
from app.core.config import (
    AppConfig, DEFAULT_VPN_COUNTRIES, VPN_COUNTRIES_FALLBACK,
    VPN_COUNTRIES_PRIORITY, VPN_COUNTRIES_SECONDARY,
)
from app.engine.executor import WorkflowExecutor

# Ảnh/video dưới 100 KB bị app coi là hàng lỗi và xoá, nên media giả trong test
# phải vượt ngưỡng đó.
REAL_MEDIA = b"video" * 30_000



class UrbanVpnStallRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def make_manager(self, *, mode="sequential", failure="continue_flow"):
        cfg = AppConfig()
        cfg.urban_vpn_rotation.enabled = True
        cfg.urban_vpn_rotation.stall_timeout_seconds = 120
        cfg.urban_vpn_rotation.mode = mode
        cfg.urban_vpn_rotation.failure_behavior = failure
        cfg.urban_vpn_rotation.countries = list(DEFAULT_VPN_COUNTRIES)
        mgr = VpnRotationManager(cfg, rng=random.Random(12345))
        return cfg, mgr

    def test_default_stall_is_exactly_2_minutes(self):
        cfg = AppConfig()
        self.assertEqual(cfg.urban_vpn_rotation.stall_timeout_seconds, 120)
        self.assertFalse(hasattr(cfg.urban_vpn_rotation, "interval_minutes"))
        self.assertFalse(hasattr(cfg.urban_vpn_rotation, "rotate_on_first_eligible"))

    def test_medium_fame_countries_come_before_famous_ones(self):
        self.assertEqual(
            DEFAULT_VPN_COUNTRIES[:3], ["Colombia", "Argentina", "Ecuador"])
        self.assertEqual(
            DEFAULT_VPN_COUNTRIES[-2:],
            ["United Kingdom (UK)", "United States (USA)"])
        for famous in ("United States (USA)", "United Kingdom (UK)", "Germany",
                       "Japan", "France", "Canada"):
            self.assertIn(famous, VPN_COUNTRIES_FALLBACK)
        for medium in ("Colombia", "Argentina", "Ecuador", "Peru", "Chile"):
            self.assertLess(DEFAULT_VPN_COUNTRIES.index(medium),
                            DEFAULT_VPN_COUNTRIES.index("Germany"))

    def test_default_country_pool_has_no_duplicates_and_exclusions(self):
        self.assertEqual(len(DEFAULT_VPN_COUNTRIES), len(set(DEFAULT_VPN_COUNTRIES)))
        self.assertEqual(
            DEFAULT_VPN_COUNTRIES,
            [*VPN_COUNTRIES_PRIORITY, *VPN_COUNTRIES_SECONDARY, *VPN_COUNTRIES_FALLBACK])
        self.assertNotIn("China", DEFAULT_VPN_COUNTRIES)
        self.assertNotIn("Singapore", DEFAULT_VPN_COUNTRIES)
        self.assertNotIn("Taiwan", DEFAULT_VPN_COUNTRIES)

    def test_every_pool_country_has_iso_for_ip_verification(self):
        missing = [c for c in DEFAULT_VPN_COUNTRIES if c not in COUNTRY_ISO]
        self.assertEqual(missing, [])

    def test_first_stall_avoids_country_already_connected(self):
        _cfg, mgr = self.make_manager()
        mgr.begin_session()
        self.assertEqual(
            mgr._peek_target(mgr._country_pool(), avoid_country="Colombia"),
            "Argentina",
        )

    def test_sequential_cycles_whole_pool_on_stalls(self):
        _cfg, mgr = self.make_manager()
        mgr.begin_session()
        total = len(DEFAULT_VPN_COUNTRIES)
        seen = []
        for _ in range(total + 1):
            target = mgr._peek_target(mgr._country_pool())
            seen.append(target)
            mgr._commit_success(target)
        self.assertEqual(seen[:total], DEFAULT_VPN_COUNTRIES)
        self.assertEqual(seen[total], DEFAULT_VPN_COUNTRIES[0])

    def test_random_does_not_repeat_last_country(self):
        cfg, mgr = self.make_manager(mode="random")
        cfg.urban_vpn_rotation.countries = ["Germany", "France", "Japan"]
        mgr.begin_session()
        first = mgr._peek_target(mgr._country_pool())
        mgr._commit_success(first)
        for _ in range(20):
            nxt = mgr._peek_target(mgr._country_pool())
            self.assertNotEqual(nxt, mgr.last_selected_country)
            mgr._commit_success(nxt)

    async def test_no_vpn_still_allows_reload_recovery(self):
        _cfg, mgr = self.make_manager()
        detect = AsyncMock(return_value=False)
        with patch("app.automation.urban_vpn.has_urban_vpn", new=detect):
            result = await mgr.rotate_after_stall(object(), "Flow 010")
        self.assertEqual(result.status, VpnResult.SKIPPED_NO_VPN)
        self.assertFalse(result.should_skip_profile)

    async def test_rotation_disabled_has_no_detection_overhead(self):
        cfg, mgr = self.make_manager()
        cfg.urban_vpn_rotation.enabled = False
        detect = AsyncMock(return_value=True)
        with patch("app.automation.urban_vpn.has_urban_vpn", new=detect):
            result = await mgr.rotate_after_stall(object(), "Flow 001")
        self.assertEqual(result.status, VpnResult.DISABLED)
        detect.assert_not_awaited()

    async def test_success_advances_country_only_after_verified_change(self):
        _cfg, mgr = self.make_manager()
        mgr.begin_session()
        ok = VpnChangeResult(
            status=VpnResult.SUCCESS,
            target_country="Colombia",
            ip_before="1.1.1.1",
            ip_after="2.2.2.2",
            country_before="VN",
            country_after="CO",
        )
        with patch("app.automation.urban_vpn.has_urban_vpn", new=AsyncMock(return_value=True)), \
             patch("app.automation.urban_vpn.change_urban_vpn_country", new=AsyncMock(return_value=ok)):
            result = await mgr.rotate_after_stall(object(), "Flow 003")
        self.assertEqual(result.status, VpnResult.SUCCESS)
        self.assertEqual(mgr.last_selected_country, "Colombia")
        self.assertEqual(mgr.rotation_count, 1)

    async def test_country_missing_in_popup_is_skipped_next_time(self):
        _cfg, mgr = self.make_manager()
        mgr.begin_session()
        missing = VpnChangeResult(
            status=VpnResult.FAILED_COUNTRY_NOT_FOUND,
            target_country="Colombia",
            error="không thấy trong danh sách",
        )
        with patch("app.automation.urban_vpn.has_urban_vpn", new=AsyncMock(return_value=True)), \
             patch("app.automation.urban_vpn.change_urban_vpn_country",
                   new=AsyncMock(return_value=missing)):
            await mgr.rotate_after_stall(object(), "Flow 003")
        # Không tính là rotation thành công, nhưng lần stall sau phải nhảy sang
        # nước kế tiếp thay vì thử lại đúng nước không tồn tại đó.
        self.assertEqual(mgr.rotation_count, 0)
        self.assertEqual(mgr._peek_target(mgr._country_pool()), "Argentina")

    async def test_failure_continue_flow_default(self):
        _cfg, mgr = self.make_manager()
        failed = VpnChangeResult(status=VpnResult.FAILED_IP_MISMATCH, error="mismatch")
        with patch("app.automation.urban_vpn.has_urban_vpn", new=AsyncMock(return_value=True)), \
             patch("app.automation.urban_vpn.change_urban_vpn_country", new=AsyncMock(return_value=failed)):
            result = await mgr.rotate_after_stall(object(), "Flow 003")
        self.assertFalse(result.should_skip_profile)
        self.assertEqual(mgr.rotation_count, 0)

    async def test_failure_skip_profile_setting(self):
        _cfg, mgr = self.make_manager(failure="skip_profile")
        failed = VpnChangeResult(status=VpnResult.FAILED_POPUP_LOAD, error="popup")
        with patch("app.automation.urban_vpn.has_urban_vpn", new=AsyncMock(return_value=True)), \
             patch("app.automation.urban_vpn.change_urban_vpn_country", new=AsyncMock(return_value=failed)):
            result = await mgr.rotate_after_stall(object(), "Flow 003")
        self.assertTrue(result.should_skip_profile)

    async def test_country_not_found_is_not_retried(self):
        from app.automation import urban_vpn
        no_country = VpnChangeResult(status=VpnResult.FAILED_COUNTRY_NOT_FOUND)
        attempt = AsyncMock(return_value=no_country)
        with patch.object(urban_vpn, "has_urban_vpn", new=AsyncMock(return_value=True)), \
             patch.object(urban_vpn, "get_public_ip", new=AsyncMock(return_value=urban_vpn.PublicIpInfo("1.1.1.1", "VN", "test"))), \
             patch.object(urban_vpn, "_attempt_change", new=attempt):
            result = await urban_vpn.change_urban_vpn_country(object(), "Germany", max_retries=3)
        self.assertEqual(result.status, VpnResult.FAILED_COUNTRY_NOT_FOUND)
        self.assertEqual(attempt.await_count, 1)

    async def test_ip_mismatch_retries_then_success(self):
        from app.automation import urban_vpn
        mismatch = VpnChangeResult(status=VpnResult.FAILED_IP_MISMATCH)
        ok = VpnChangeResult(status=VpnResult.SUCCESS, ip_before="1", ip_after="2", country_after="DE")
        attempt = AsyncMock(side_effect=[mismatch, ok])
        with patch.object(urban_vpn, "has_urban_vpn", new=AsyncMock(return_value=True)), \
             patch.object(urban_vpn, "get_public_ip", new=AsyncMock(return_value=urban_vpn.PublicIpInfo("1", "VN", "test"))), \
             patch.object(urban_vpn, "_attempt_change", new=attempt), \
             patch.object(urban_vpn.asyncio, "sleep", new=AsyncMock()):
            result = await urban_vpn.change_urban_vpn_country(object(), "Germany", max_retries=3)
        self.assertEqual(result.status, VpnResult.SUCCESS)
        self.assertEqual(attempt.await_count, 2)

    async def test_driver_stalls_then_restarts_only_missing_prompt(self):
        from app.automation.platforms import flow as flow_mod

        class FakePage:
            def __init__(self):
                self.url = "https://labs.google/fx/vi/tools/flow/project/p1/tool/t1"
                self.download_handler = None

            def on(self, event, handler):
                if event == "download":
                    self.download_handler = handler

        class FakeFrame:
            async def evaluate(self, _js):
                return {"active": 1, "finished": 0, "failed": 0}

        clock = {"t": 0.0}

        async def fake_sleep(seconds):
            clock["t"] += float(seconds)

        page = FakePage()
        frame = FakeFrame()
        driver = FlowBatchMediaDriver(page)
        driver._goto = AsyncMock()
        driver.open_tool = AsyncMock(return_value=frame)
        driver._configure_and_start_batch = AsyncMock()

        recovery_calls = []

        async def fake_recovery(**kwargs):
            recovery_calls.append(kwargs)
            return frame

        driver._recover_missing_until_started = fake_recovery
        drain_calls = {"n": 0}

        def deliver(output, saved, number: int) -> int:
            # File thật, đủ lớn: driver soi lại thư mục trước khi báo xong nên
            # một đường dẫn ma hay một video vài byte đều bị coi là chưa tải.
            path = pathlib.Path(output) / f"{number}.mp4"
            path.write_bytes(REAL_MEDIA)
            saved[number] = str(path)
            return 1

        async def fake_drain(_q, saved, _output, _name):
            drain_calls["n"] += 1
            # First media arrives promptly. Then no new media for >=30 seconds.
            if drain_calls["n"] == 1:
                return deliver(_output, saved, 1)
            # After recovery starts, deliver the only missing output.
            if recovery_calls and 2 not in saved:
                return deliver(_output, saved, 2)
            return 0

        driver.drain_downloads = fake_drain
        options = {
            "model": "Veo 3.1 - Lite",
            "concurrency": 5,
            "delay_seconds": 5,
            "page_delay_seconds": 0,
            "check_interval_seconds": 5,
            "download_grace_seconds": 1,
            "stall_timeout_seconds": 30,
            # Bậc reload mặc định tắt; test này đo đúng đường reload nên bật lên.
            "stall_reload_page": True,
            "stall_rotate_before_reload": False,
            "fail_streak_rotate": 0,
            "navigation_timeout_seconds": 60,
            "create_new_project": False,
            "reuse_tool_id": True,
            "flow_url": "https://labs.google/fx/vi/tools/flow",
        }
        with tempfile.TemporaryDirectory() as td, \
             patch.object(flow_mod.time, "monotonic", side_effect=lambda: clock["t"]), \
             patch.object(flow_mod.asyncio, "sleep", side_effect=fake_sleep):
            result = await driver.run(
                profile_id="p1",
                profile_name="Flow 001",
                prompts=[(1, "prompt one"), (2, "prompt two")],
                output_folder=td,
                options=options,
                character_images=None,
            )

        self.assertEqual(set(result), {1, 2})
        self.assertEqual(len(recovery_calls), 1)
        self.assertEqual(recovery_calls[0]["missing_prompts"], [(2, "prompt two")])

    async def test_watchdog_counts_only_successfully_saved_numbered_media(self):
        class Download:
            def __init__(self, name: str, payload: bytes = REAL_MEDIA):
                self.suggested_filename = name
                self.payload = payload

            async def save_as(self, path: str):
                pathlib.Path(path).write_bytes(self.payload)

        q = asyncio.Queue()
        q.put_nowait(Download("1.mp4"))
        q.put_nowait(Download("not-a-number.mp4"))
        saved = {}
        driver = FlowBatchMediaDriver(None)
        with tempfile.TemporaryDirectory() as td:
            count = await driver.drain_downloads(q, saved, pathlib.Path(td), "Flow 001")
            self.assertEqual(count, 1)
            self.assertEqual(set(saved), {1})


class FlowInitialOpenRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_gpm_start_failure_retries_until_success(self):
        gpm = SimpleNamespace(
            start=Mock(side_effect=[
                RuntimeError("start failed 1"),
                RuntimeError("start failed 2"),
                {"remote_debugging_port": 9222},
            ])
        )
        hub = SimpleNamespace(connect=AsyncMock(return_value=object()))
        executor = WorkflowExecutor(
            db=None, gpm=gpm, pm=None, cfg=AppConfig(), store=None, hub=hub)
        profile = SimpleNamespace(id="p1", name="Flow 001")
        fake_ctx, fake_page = object(), object()
        with patch("app.engine.executor.flow_page", new=AsyncMock(return_value=(fake_ctx, fake_page))), \
                patch("app.engine.executor.asyncio.sleep", new=AsyncMock()):
            _browser, ctx, page = await executor._open_flow_profile_until_ready(
                profile, start_kwargs={}, flow_url="https://labs.google/fx/vi/tools/flow")
        self.assertIs(ctx, fake_ctx)
        self.assertIs(page, fake_page)
        self.assertEqual(gpm.start.call_count, 3)
        hub.connect.assert_awaited_once_with("http://127.0.0.1:9222")

    async def test_cdp_attach_failure_keeps_retrying_same_profile(self):
        gpm = SimpleNamespace(start=Mock(return_value={"remote_debugging_port": 9333}))
        browser = object()
        hub = SimpleNamespace(connect=AsyncMock(side_effect=[
            RuntimeError("cdp not ready"),
            RuntimeError("cdp not ready"),
            browser,
        ]))
        executor = WorkflowExecutor(
            db=None, gpm=gpm, pm=None, cfg=AppConfig(), store=None, hub=hub)
        profile = SimpleNamespace(id="p2", name="Flow 002")
        fake_ctx, fake_page = object(), object()
        with patch("app.engine.executor.flow_page", new=AsyncMock(return_value=(fake_ctx, fake_page))), \
                patch("app.engine.executor.asyncio.sleep", new=AsyncMock()):
            returned_browser, ctx, page = await executor._open_flow_profile_until_ready(
                profile, start_kwargs={}, flow_url="https://labs.google/fx/vi/tools/flow")
        self.assertIs(returned_browser, browser)
        self.assertIs(ctx, fake_ctx)
        self.assertIs(page, fake_page)
        self.assertEqual(gpm.start.call_count, 1)
        self.assertEqual(hub.connect.await_count, 3)


class FlowStallIntegrationStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = pathlib.Path(__file__).resolve().parents[1]
        cls.executor = (cls.root / "app/engine/executor.py").read_text(encoding="utf-8")
        cls.flow = (cls.root / "app/automation/platforms/flow.py").read_text(encoding="utf-8")
        cls.vpn = (cls.root / "app/automation/urban_vpn.py").read_text(encoding="utf-8")
        cls.settings = (cls.root / "app/ui/settings_dialog.py").read_text(encoding="utf-8")

    def test_no_old_30_minute_rotation_call_remains(self):
        self.assertNotIn("before_flow_profile", self.executor)
        self.assertNotIn("interval_minutes", self.vpn)
        self.assertNotIn("rotate_on_first_eligible", self.vpn)

    def test_stall_threshold_is_passed_from_vpn_settings(self):
        self.assertIn('options["stall_timeout_seconds"]', self.executor)
        self.assertIn("urban_vpn_rotation.stall_timeout_seconds", self.executor)
        self.assertIn("stall_timeout_seconds", self.settings)

    def test_watchdog_uses_last_successful_download_not_status_activity(self):
        self.assertIn("last_video_download_at", self.flow)
        self.assertIn("if downloaded_now > 0", self.flow)
        self.assertIn("no_download_for = now_mono - last_video_download_at", self.flow)
        self.assertNotIn("status_changed", self.flow)

    def test_recovery_rotates_before_reload(self):
        """Đổi IP vẫn đứng trước reload — nay là hai bậc tách rời trong run().

        Trước đây việc xoay IP nằm ngay đầu ``_recover_missing_until_started``,
        nên reload luôn xảy ra kèm theo. Giờ nó là ``rotate_ip_only``, gọi ở
        vòng lặp chính, và bậc reload chỉ chạy khi IP mới không cứu được.
        """
        start = self.flow.index("async def run(")
        body = self.flow[start:]
        self.assertLess(body.index("await self.rotate_ip_only("),
                        body.index("self._recover_missing_until_started("))
        # Bậc đổi IP không được đụng vào trang.
        rotate = self.flow[self.flow.index("async def rotate_ip_only("):
                           self.flow.index("def _page_gone(")]
        # Gọi qua wait_for: một extension VPN đơ không được phép đóng băng driver.
        self.assertIn("self._stall_recovery_cb()", rotate)
        self.assertIn("asyncio.wait_for(", rotate)
        self.assertNotIn("_reload_current_page", rotate)
        self.assertNotIn("_goto", rotate)

    def test_recovery_reloads_until_it_works_but_the_caller_bounds_it(self):
        """Vòng trong vẫn thử lại tới khi được, nhưng không còn vô hạn.

        Bên gọi bọc nó trong ``setup_timeout`` và đếm số lần liên tiếp; chạm
        trần thì ném FlowSetupTimeout để executor đóng hẳn profile mở lại.
        """
        start = self.flow.index("async def _recover_missing_until_started")
        end = self.flow.index("async def run(", start)
        body = self.flow[start:end]
        self.assertIn("while True", body)
        self.assertIn("reload và thử lại", body)
        self.assertIn("verify_tool_frame", body)
        self.assertIn("open_tool", body)
        # Trần nằm ở bên gọi.
        caller = self.flow[self.flow.index("async def run("):]
        self.assertIn("timeout=setup_timeout", caller)
        self.assertIn("recovery_count >= max_recoveries", caller)

    def test_only_missing_assigned_prompts_are_reloaded(self):
        self.assertIn("missing_prompts = [", self.flow)
        self.assertIn("for number in sorted(missing_now)", self.flow)
        self.assertIn("prompts=missing_prompts", self.flow)

    def test_recovery_reapplies_character_model_and_batch_values(self):
        start = self.flow.index("async def _configure_and_start_batch")
        end = self.flow.index("async def _recover_missing_until_started", start)
        body = self.flow[start:end]
        self.assertIn("load_characters", body)
        self.assertIn("button.model-card", body)
        self.assertIn("str(concurrency)", body)
        self.assertIn('button:has-text("Bắt đầu tạo")', body)

    def test_tool_delay_field_is_never_typed_anymore(self):
        """Đường đi ngắn nhất: nhập prompt -> Nạp danh sách -> Bắt đầu tạo.

        Ô "delay trong tool" giữ nguyên giá trị sẵn có; gõ lại nó mỗi lô chỉ
        thêm thao tác chứ không đổi kết quả.
        """
        self.assertNotIn("tool_delay", self.flow)
        self.assertNotIn('options.get("delay_seconds")', self.flow)

    def test_profile_does_not_give_up_at_old_max_wait(self):
        start = self.flow.index("async def run(")
        body = self.flow[start:]
        self.assertIn("while True", body)
        self.assertNotIn("while time.monotonic() - start_time < max_wait", body)

    def test_download_listener_and_global_number_parser_preserved(self):
        # Listener chỉ được móc MỘT lần cho cả vòng đời driver: lô prompt kế
        # tiếp dùng lại đúng page đó, móc thêm lần nữa là nhân đôi sự kiện.
        self.assertIn('self.page.on(', self.flow)
        self.assertIn('"download", lambda download: self._dl_queue.put_nowait', self.flow)
        self.assertEqual(self.flow.count('self.page.on('), 1)
        self.assertIn("dl.suggested_filename", self.flow)
        self.assertIn("r'^(\\d+)\\.([A-Za-z0-9]+)$'", self.flow)
        self.assertIn("number = int(match.group(1))", self.flow)

    def test_flow_profiles_run_concurrently_inside_one_flow_stage(self):
        start = self.executor.index("async def _run_flow_stage_packets")
        end = self.executor.index("async def _run_voice_stage_packets")
        flow_stage = self.executor[start:end]
        self.assertIn(
            "asyncio.create_task(\n                    worker(profile, chunk, profile_index * stagger))",
            flow_stage)
        self.assertIn("profile_start_stagger_seconds", flow_stage)
        self.assertIn("await asyncio.gather(*tasks.keys(), return_exceptions=True)", flow_stage)
        self.assertNotIn("result = await worker(profile)", flow_stage)

    def test_flow_leftovers_are_shared_live_not_after_every_profile_stops(self):
        start = self.executor.index("async def _run_flow_stage_packets")
        end = self.executor.index("async def _run_voice_stage_packets")
        flow_stage = self.executor[start:end]
        # A shared pool, not a per-round re-cut behind a gather() barrier.
        self.assertIn("def take_share(", flow_stage)
        self.assertIn("def give_back(", flow_stage)
        self.assertIn("async def wait_for_work(", flow_stage)
        # Khong con vong "chia lai ca lo sau moi barrier". ``round_index`` cua
        # buoc GPT viet lai prompt la chuyen khac, nen chan dung cai vong cu.
        self.assertNotIn("for round_index in", flow_stage)
        self.assertNotIn("while round_index", flow_stage)
        # An idle profile releases its browser instead of sitting on RAM.
        self.assertIn("async def close_idle_profile(", flow_stage)
        self.assertIn("hết nhiệm vụ -> đóng profile cho nhẹ máy", flow_stage)
        # A profile that never finishes loses its chunk to an idle profile.
        self.assertIn("async def watch_handoff(", flow_stage)
        self.assertIn("handoff_stall_seconds", flow_stage)
        self.assertIn("handoff_stall_seconds", self.settings)

    def test_initial_profile_open_is_retry_forever_not_one_shot(self):
        start = self.executor.index("async def _open_flow_profile_until_ready")
        end = self.executor.index("async def _run_flow_stage_packets", start)
        helper = self.executor[start:end]
        self.assertIn("while True", helper)
        self.assertIn("mở profile/CDP lần %d chưa được", helper)
        self.assertIn("-> thử lại", helper)
        flow_start = self.executor.index("async def _run_flow_stage_packets")
        flow_end = self.executor.index("async def _run_voice_stage_packets", flow_start)
        flow_stage = self.executor[flow_start:flow_end]
        self.assertIn("await self._open_flow_profile_until_ready(", flow_stage)
        self.assertNotIn("Flow: không mở được profile", flow_stage)

    def test_flow_goto_retries_net_errors_without_limit(self):
        start = self.flow.index("async def _goto")
        end = self.flow.index("async def _wait_cookie_blocker_cycle", start)
        body = self.flow[start:end]
        self.assertIn("while True", body)
        self.assertIn('"net::err_" in msg.lower()', body)
        self.assertIn("-> thử lại", body)

    def test_ui_run_all_refills_a_free_slot_the_moment_an_item_finishes(self):
        """Chạy tất cả giờ chạy NHIỀU mục cùng lúc, nhưng vẫn phải có hàng đợi.

        Cái không được mất là "một mục xong thì mục kế tiếp vào ngay": không có
        nó thì trần số mục chạy cùng lúc biến thành trần theo ĐỢT — cả loạt
        phải chờ mục chậm nhất mới sang loạt sau.
        """
        main_window = (self.root / "app/ui/main_window.py").read_text(encoding="utf-8")
        self.assertIn("self._run_all_queue", main_window)
        self.assertIn("def _pump_run_all", main_window)
        self.assertIn("QTimer.singleShot(0, self._pump_run_all)", main_window)
        # Trần lấy từ cài đặt chứ không chốt cứng trong giao diện.
        self.assertIn("cfg.concurrency", main_window)

    def test_vpn_still_uses_temp_pages_not_flow_page(self):
        self.assertIn("vpn_page = await ctx.new_page()", self.vpn)
        self.assertIn("await _safe_close(vpn_page)", self.vpn)
        self.assertNotIn("flow_page", self.vpn)


if __name__ == "__main__":
    unittest.main()
