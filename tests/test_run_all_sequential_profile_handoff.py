"""Regression: 'Chạy tất cả' must be able to start item #2 right at item_done.

The UI advances its Run-All queue the moment it receives ``item_done`` for the
current item. If the graph executor emitted that event while it still held the
GPM profile locks, the next item's GPT/Flow node hit "profile đang được workflow
khác sử dụng" and failed within milliseconds — item 1 ran, everything after it
died instantly.
"""
import asyncio

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import (
    Block, BlockType, Edge, Item, ItemStatus, ProfileRecord, ProfileRole,
    ProfileState,
)
from app.engine import executor as executor_module
from app.engine.executor import WorkflowExecutor
from app.gpm.profiles import ProfileManager

from test_graph_shared_profile_integration import FakeContext, FakeGpm, FakeHub


def _chain(name: str) -> Item:
    """A branched item, so it runs through the graph executor."""
    source = Block(type=BlockType.PROMPT, params={"text": "hello"})
    first = Block(type=BlockType.GPT)
    second = Block(type=BlockType.GPT)
    return Item(name=name, blocks=[source, first, second],
                edges=[Edge(source=source.id, target=first.id),
                       Edge(source=source.id, target=second.id)])


def test_profiles_are_free_when_item_done_reaches_the_ui(tmp_path, monkeypatch):
    first, second = _chain("item-1"), _chain("item-2")
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    cfg.execution.inter_prompt_delay = 0
    cfg.gpm.auto_close_after_done = True
    db = Database(tmp_path / "handoff.sqlite3")
    db.upsert_item(first)
    db.upsert_item(second)
    db.upsert_profiles([ProfileRecord(
        id="mixed-1", name="Mixed 1", role=ProfileRole.MIXED)])
    gpm = FakeGpm()
    pm = ProfileManager(db, gpm, cfg)
    hub = FakeHub(FakeContext())

    class FakeDriver:
        def __init__(self, page) -> None:
            self.page = page

        async def open(self, url) -> None:
            return None

        async def run_prompt_outputs(self, prompt, timeout, **kwargs):
            return ["answer"]

    monkeypatch.setattr(executor_module, "make_driver",
                        lambda platform, page, store: FakeDriver(page))

    seen: dict = {}

    async def scenario():
        def progress(ev):
            if ev.get("type") != "item_done":
                return
            # Exactly what the UI sees: at this instant it starts the next item.
            seen["state"] = db.get_profile("mixed-1").state
            seen["closed"] = list(gpm.closed)

        first_status = await WorkflowExecutor(
            db, gpm, pm, cfg, store=None, hub=hub, progress=progress).run(first)
        # The queued item #2 must now be able to take the very same profile.
        second_status = await WorkflowExecutor(
            db, gpm, pm, cfg, store=None, hub=hub).run(second)
        return first_status, second_status

    try:
        first_status, second_status = asyncio.run(scenario())
    finally:
        db.close()

    assert first_status == ItemStatus.COMPLETED
    assert seen["state"] == ProfileState.FREE
    assert seen["closed"] == ["mixed-1"]
    assert second_status == ItemStatus.COMPLETED
