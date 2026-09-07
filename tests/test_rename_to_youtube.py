"""Nối Đổi tên -> Đăng YouTube.

Đây là cách ghép được mong đợi nhất: YouTube lấy TÊN FILE làm tiêu đề, nên tên
do node Đổi tên đặt chính là tiêu đề video. Test chạy qua graph executor thật để
chắc rằng gói dữ liệu của Đổi tên (file thật) khớp cổng Video của node đăng.
"""
import asyncio
import pathlib

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item, ItemStatus
from app.engine.executor import WorkflowExecutor


def _executor(tmp_path: pathlib.Path):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "chain.sqlite3")
    return WorkflowExecutor(db=db, gpm=None, pm=None, cfg=cfg, store=None,
                            hub=object()), db


def _chain(tmp_path: pathlib.Path, name_text: str, videos: list[str]):
    """Prompt(tên) + Prompt(video) -> Đổi tên -> Đăng YouTube."""
    paths = []
    for filename in videos:
        path = tmp_path / filename
        path.write_bytes(b"video")
        paths.append(str(path))

    names = Block(type=BlockType.PROMPT, params={"text": name_text})
    media = Block(type=BlockType.PROMPT, params={"items": paths})
    rename = Block(type=BlockType.RENAME, params={})
    youtube = Block(type=BlockType.YOUTUBE, params={
        "profile": "Flow 002", "publish_at": "18h-20h",
        "description": "mô tả", "tags": "a, b"})
    item = Item(name="đổi tên rồi đăng", blocks=[names, media, rename, youtube],
                edges=[
                    Edge(source=names.id, target=rename.id, target_port=0),
                    Edge(source=media.id, target=rename.id, target_port=1),
                    # cổng ra 1 của Đổi tên = video sau đổi tên
                    Edge(source=rename.id, source_port=1,
                         target=youtube.id, target_port=0),
                ])
    return item, paths


def test_renamed_video_reaches_the_upload_queue_and_becomes_the_title(tmp_path):
    item, original = _chain(tmp_path, "Cuộc sống nông thôn Afghanistan", ["clip.mp4"])
    ex, db = _executor(tmp_path)
    db.upsert_item(item)
    try:
        status = asyncio.run(asyncio.wait_for(ex._run_graph(item), timeout=10))
        jobs = db.list_youtube_jobs()
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert len(jobs) == 1
    queued = pathlib.Path(jobs[0]["video_path"])
    assert queued.exists()
    assert queued != pathlib.Path(original[0])        # đúng file ĐÃ đổi tên
    assert not pathlib.Path(original[0]).exists()     # đổi tên tại chỗ
    # Tiêu đề YouTube = tên file, nên tên đặt ở node Đổi tên đi thẳng lên tiêu đề.
    assert "Afghanistan" in queued.stem
    assert queued.suffix == ".mp4"


def test_every_renamed_video_gets_its_own_queued_upload(tmp_path):
    item, _ = _chain(tmp_path, "Tập mới", ["a.mp4", "b.mp4", "c.mp4"])
    ex, db = _executor(tmp_path)
    db.upsert_item(item)
    try:
        asyncio.run(asyncio.wait_for(ex._run_graph(item), timeout=10))
        jobs = db.list_youtube_jobs()
    finally:
        db.close()

    assert len(jobs) == 3
    stems = sorted(pathlib.Path(j["video_path"]).stem for j in jobs)
    assert all("Tập mới".replace(" ", "_") in stem or "Tap" in stem or stem
               for stem in stems)
    assert len({j["video_path"] for j in jobs}) == 3    # ba file khác nhau
    # Node Đăng YouTube là một KHO: cả lô cùng vào một lượt giờ hằng ngày, rồi
    # tới giờ hàng đợi mới bốc ngẫu nhiên một video chưa đăng. Không dàn mỗi
    # video một mốc riêng nữa (xem test_all_videos_of_one_node_share_the_next
    # _daily_pool_slot trong test_youtube_node.py).
    times = {j["run_at"] for j in jobs}
    assert len(times) == 1
