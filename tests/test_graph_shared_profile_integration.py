import asyncio
from pathlib import Path

from app.core.config import AppConfig
from app.core.db import Database
from app.blocks.base import uses_branched_graph
from app.core.models import (
    Block, BlockType, Edge, Item, ItemStatus, ProfileRecord, ProfileRole,
    RetryPolicy,
)
from app.engine import executor as executor_module
from app.engine.executor import WorkflowExecutor
from app.gpm.profiles import ProfileManager


class FakeGpm:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.closed: list[str] = []

    def start(self, profile_id: str, **kwargs):
        self.started.append(profile_id)
        return {"remote_debugging_port": 9333}

    def close_profile(self, profile_id: str):
        self.closed.append(profile_id)
        return {}


class FakePage:
    def __init__(self, number: int) -> None:
        self.number = number
        self.closed = False

    def is_closed(self) -> bool:
        return self.closed

    async def close(self) -> None:
        self.closed = True


class FakeContext:
    def __init__(self) -> None:
        self.pages: list[FakePage] = []

    async def new_page(self) -> FakePage:
        page = FakePage(len(self.pages) + 1)
        self.pages.append(page)
        return page


class FakeBrowser:
    def __init__(self, context: FakeContext) -> None:
        self.contexts = [context]


class FakeHub:
    def __init__(self, context: FakeContext) -> None:
        self.browser = FakeBrowser(context)
        self.connected: list[str] = []

    async def connect(self, url: str):
        self.connected.append(url)
        return self.browser


def test_two_ready_gpt_nodes_use_two_tabs_on_one_profile(tmp_path, monkeypatch):
    source = Block(type=BlockType.PROMPT, params={"text": "same prompt"})
    first = Block(type=BlockType.GPT)
    second = Block(type=BlockType.GPT)
    item = Item(
        name="two-gpt-one-profile",
        blocks=[source, first, second],
        edges=[
            Edge(source=source.id, target=first.id),
            Edge(source=source.id, target=second.id),
        ],
    )
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    cfg.execution.inter_prompt_delay = 0
    cfg.gpm.auto_close_after_done = True
    db = Database(tmp_path / "profiles.sqlite3")
    db.upsert_item(item)
    db.upsert_profiles([ProfileRecord(
        id="mixed-1", name="Mixed 1", role=ProfileRole.MIXED)])
    gpm = FakeGpm()
    pm = ProfileManager(db, gpm, cfg)
    context = FakeContext()
    hub = FakeHub(context)

    async def scenario():
        both_tabs_running = asyncio.Event()
        started_pages: list[int] = []

        class FakeDriver:
            def __init__(self, page) -> None:
                self.page = page

            async def open(self, url) -> None:
                return None

            async def run_prompt_outputs(self, prompt, timeout, **kwargs):
                started_pages.append(self.page.number)
                if len(started_pages) == 2:
                    both_tabs_running.set()
                await asyncio.wait_for(both_tabs_running.wait(), timeout=0.5)
                return [f"answer from tab {self.page.number}"]

        monkeypatch.setattr(
            executor_module, "make_driver",
            lambda platform, page, store: FakeDriver(page))
        executor = WorkflowExecutor(
            db, gpm, pm, cfg, store=None, hub=hub)
        status = await executor._run_graph(item)
        return status, started_pages

    try:
        status, started_pages = asyncio.run(scenario())
        tasks = db.list_tasks(item.id)
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert sorted(started_pages) == [1, 2]
    # Hai node GPT dùng đúng hai tab. Tab thứ ba là trang tạm của bước tắt VPN
    # khi mục chạy xong — mở trong đúng context này rồi đóng ngay.
    assert len(context.pages) == 3
    assert context.pages[0] is not context.pages[1]
    assert all(page.closed for page in context.pages)
    assert gpm.started == ["mixed-1"]
    assert gpm.closed == ["mixed-1"]
    assert len(hub.connected) == 1
    assert sorted(Path(task.output_file).read_text(encoding="utf-8")
                  for task in tasks) == [
        "answer from tab 1", "answer from tab 2",
    ]


def test_gpt_retry_replaces_a_closed_shared_tab(tmp_path, monkeypatch):
    source = Block(type=BlockType.PROMPT, params={"text": "rewrite safely"})
    gpt = Block(type=BlockType.GPT)
    item = Item(
        name="closed-gpt-tab",
        blocks=[source, gpt],
        edges=[Edge(source=source.id, target=gpt.id)],
        retry_policy=RetryPolicy(max_attempts=2),
    )
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    cfg.execution.inter_prompt_delay = 0
    db = Database(tmp_path / "closed-tab.sqlite3")
    db.upsert_item(item)
    db.upsert_profiles([ProfileRecord(
        id="mixed-1", name="Mixed 1", role=ProfileRole.MIXED)])
    gpm = FakeGpm()
    pm = ProfileManager(db, gpm, cfg)
    context = FakeContext()
    hub = FakeHub(context)
    used_pages: list[int] = []

    class CloseOnceDriver:
        def __init__(self, page) -> None:
            self.page = page

        async def open(self, _url) -> None:
            return None

        async def run_prompt_outputs(self, _prompt, timeout, **_kwargs):
            used_pages.append(self.page.number)
            if len(used_pages) == 1:
                await self.page.close()
                raise RuntimeError(
                    "Target page, context or browser has been closed")
            return ["safe rewrite"]

    monkeypatch.setattr(
        executor_module, "make_driver",
        lambda platform, page, store: CloseOnceDriver(page))
    executor = WorkflowExecutor(db, gpm, pm, cfg, store=None, hub=hub)
    try:
        status = asyncio.run(executor._run_graph(item))
        tasks = db.list_tasks(item.id)
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert used_pages == [1, 2]
    assert Path(tasks[0].output_file).read_text(encoding="utf-8") == "safe rewrite"


def test_two_disconnected_prompt_gpt_chains_select_graph_executor():
    first_prompt = Block(type=BlockType.PROMPT, params={"text": "one"})
    first_gpt = Block(type=BlockType.GPT)
    second_prompt = Block(type=BlockType.PROMPT, params={"text": "two"})
    second_gpt = Block(type=BlockType.GPT)
    item = Item(
        blocks=[first_prompt, first_gpt, second_prompt, second_gpt],
        edges=[
            Edge(source=first_prompt.id, target=first_gpt.id),
            Edge(source=second_prompt.id, target=second_gpt.id),
        ],
    )

    assert uses_branched_graph(item)
