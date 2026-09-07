import asyncio
from types import SimpleNamespace

from app.core.config import AppConfig
from app.engine.executor import WorkflowExecutor


class FakeProfileManager:
    def __init__(self) -> None:
        self.acquired: list[str] = []
        self.released: list[tuple[str, dict]] = []

    def acquire(self, profile_id: str) -> bool:
        self.acquired.append(profile_id)
        return True

    def release(self, profile_id: str, **kwargs) -> None:
        self.released.append((profile_id, kwargs))


class FakeGpm:
    def __init__(self) -> None:
        self.started: list[tuple[str, dict]] = []
        self.closed: list[str] = []

    def start(self, profile_id: str, **kwargs) -> dict:
        self.started.append((profile_id, kwargs))
        return {"remote_debugging_port": 9222}

    def close_profile(self, profile_id: str) -> dict:
        self.closed.append(profile_id)
        return {}


class FakePage:
    pass


class FakeContext:
    def __init__(self) -> None:
        self.pages: list[FakePage] = []

    async def new_page(self) -> FakePage:
        page = FakePage()
        self.pages.append(page)
        return page


class FakeBrowser:
    def __init__(self, context: FakeContext) -> None:
        self.contexts = [context]


class FakeBrowserHub:
    def __init__(self, browser: FakeBrowser) -> None:
        self.browser = browser
        self.connections: list[str] = []

    async def connect(self, cdp_url: str) -> FakeBrowser:
        self.connections.append(cdp_url)
        return self.browser


def test_concurrent_graph_nodes_share_profile_but_receive_distinct_pages():
    async def scenario():
        profile_manager = FakeProfileManager()
        gpm = FakeGpm()
        context = FakeContext()
        hub = FakeBrowserHub(FakeBrowser(context))
        cfg = AppConfig()
        cfg.gpm.auto_close_after_done = True
        executor = WorkflowExecutor(
            SimpleNamespace(), gpm, profile_manager, cfg,
            SimpleNamespace(), hub,
        )
        profile = SimpleNamespace(id="profile-1", name="Profile 1")

        executor._begin_graph_profiles()
        first, second = await asyncio.gather(
            executor._new_graph_page(profile),
            executor._new_graph_page(profile),
        )

        assert first[2] is not second[2]
        assert context.pages == [first[2], second[2]]
        assert profile_manager.acquired == [profile.id]
        assert gpm.started == [(profile.id, {})]
        assert hub.connections == ["http://127.0.0.1:9222"]

        await executor._end_graph_profiles()

        assert gpm.closed == [profile.id]
        assert profile_manager.released == [
            (profile.id, {"success": True}),
        ]

    asyncio.run(scenario())


class FlakyBrowserHub(FakeBrowserHub):
    def __init__(self, browser: FakeBrowser, failures: int) -> None:
        super().__init__(browser)
        self.failures = failures

    async def connect(self, cdp_url: str) -> FakeBrowser:
        self.connections.append(cdp_url)
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError(
                "BrowserType.connect_over_cdp: connect ECONNREFUSED 127.0.0.1:9222")
        return self.browser


def test_graph_profile_cdp_refused_retries_instead_of_failing_graph():
    async def scenario():
        profile_manager = FakeProfileManager()
        gpm = FakeGpm()
        context = FakeContext()
        hub = FlakyBrowserHub(FakeBrowser(context), failures=2)
        executor = WorkflowExecutor(
            SimpleNamespace(), gpm, profile_manager, AppConfig(),
            SimpleNamespace(), hub,
        )
        profile = SimpleNamespace(id="profile-retry", name="Profile Retry")

        executor._begin_graph_profiles()
        original_sleep = asyncio.sleep

        async def no_wait(_seconds):
            await original_sleep(0)

        import app.engine.executor as executor_module
        saved_sleep = executor_module.asyncio.sleep
        executor_module.asyncio.sleep = no_wait
        try:
            browser, ctx, page = await executor._new_graph_page(profile)
        finally:
            executor_module.asyncio.sleep = saved_sleep

        assert browser is hub.browser
        assert ctx is context
        assert page in context.pages
        assert len(hub.connections) == 3
        assert gpm.started == [(profile.id, {})]
        assert profile_manager.released == []

        await executor._end_graph_profiles()
        assert profile_manager.released == [
            (profile.id, {"success": True}),
        ]

    asyncio.run(scenario())


def test_graph_profile_recycles_stale_cdp_after_repeated_refusals():
    async def scenario():
        profile_manager = FakeProfileManager()
        gpm = FakeGpm()
        context = FakeContext()
        cfg = AppConfig()
        cfg.flow.cdp_recycle_failures = 3
        cfg.flow.profile_reopen_delay_seconds = 0
        hub = FlakyBrowserHub(FakeBrowser(context), failures=3)
        executor = WorkflowExecutor(
            SimpleNamespace(), gpm, profile_manager, cfg,
            SimpleNamespace(), hub,
        )
        profile = SimpleNamespace(id="profile-recycle", name="Profile Recycle")

        executor._begin_graph_profiles()
        original_sleep = asyncio.sleep

        async def no_wait(_seconds):
            await original_sleep(0)

        import app.engine.executor as executor_module
        saved_sleep = executor_module.asyncio.sleep
        executor_module.asyncio.sleep = no_wait
        try:
            browser, ctx, page = await executor._new_graph_page(profile)
        finally:
            executor_module.asyncio.sleep = saved_sleep

        assert browser is hub.browser
        assert ctx is context
        assert page in context.pages
        # First endpoint refused 3 times, then the profile was closed and a
        # fresh GPM start was requested instead of retrying the stale port forever.
        assert len(gpm.started) == 2
        assert gpm.closed == [profile.id]
        assert len(hub.connections) == 4

        await executor._end_graph_profiles()

    asyncio.run(scenario())


class ProfileInUseOnceGpm(FakeGpm):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def start(self, profile_id: str, **kwargs) -> dict:
        self.calls += 1
        self.started.append((profile_id, kwargs))
        if self.calls == 1:
            raise RuntimeError("ProfileInUse")
        return {"remote_debugging_port": 9333}


def test_graph_profile_in_use_is_closed_then_started_again():
    async def scenario():
        profile_manager = FakeProfileManager()
        gpm = ProfileInUseOnceGpm()
        context = FakeContext()
        cfg = AppConfig()
        cfg.flow.profile_reopen_delay_seconds = 0
        hub = FakeBrowserHub(FakeBrowser(context))
        executor = WorkflowExecutor(
            SimpleNamespace(), gpm, profile_manager, cfg,
            SimpleNamespace(), hub,
        )
        profile = SimpleNamespace(id="profile-in-use", name="Profile In Use")

        executor._begin_graph_profiles()
        browser, ctx, page = await executor._new_graph_page(profile)

        assert browser is hub.browser
        assert ctx is context
        assert page in context.pages
        assert len(gpm.started) == 2
        assert gpm.closed == [profile.id]
        assert hub.connections == ["http://127.0.0.1:9333"]

        await executor._end_graph_profiles()

    asyncio.run(scenario())
