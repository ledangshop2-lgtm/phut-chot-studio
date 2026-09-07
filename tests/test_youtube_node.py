"""Node Đăng YouTube: xếp lịch rồi kết thúc ngay, hàng đợi chạy tách bạch."""
import asyncio
import datetime as dt
import json
from pathlib import Path

import pytest

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item, ItemStatus
from app.engine.executor import WorkflowExecutor
from app.engine.youtube_queue import (
    YoutubePoster, describe_when, parse_daily_publish_window, parse_publish_at,
    parse_publish_window,
)


def _executor(tmp_path: Path, events: list | None = None):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "youtube.sqlite3")
    ex = WorkflowExecutor(db=db, gpm=None, pm=None, cfg=cfg, store=None, hub=object(),
                          progress=(lambda e: events.append(dict(e))) if events is not None
                          else None)
    return ex, db


def _video(tmp_path: Path, name: str = "phim.mp4") -> Path:
    path = tmp_path / name
    path.write_bytes(b"fake-video")
    return path


# --- đọc giờ đăng ---------------------------------------------------------
def test_parse_publish_at_understands_the_formats_users_type():
    base = dt.datetime(2026, 8, 14, 10, 0).timestamp()
    assert parse_publish_at("", base=base) == base
    assert describe_when(parse_publish_at("+2h", base=base)) == "14/08/2026 12:00"
    assert describe_when(parse_publish_at("+30m", base=base)) == "14/08/2026 10:30"
    assert describe_when(parse_publish_at("21:30", base=base)) == "14/08/2026 21:30"
    assert describe_when(parse_publish_at("20/08/2026 21:30", base=base)) == \
        "20/08/2026 21:30"
    assert describe_when(parse_publish_at("2026-08-20 07:05", base=base)) == \
        "20/08/2026 07:05"


def test_clock_time_already_past_means_tomorrow():
    base = dt.datetime(2026, 8, 14, 22, 0).timestamp()
    assert describe_when(parse_publish_at("09:00", base=base)) == "15/08/2026 09:00"


def test_unreadable_time_is_rejected_with_a_helpful_message():
    with pytest.raises(ValueError, match="Không hiểu thời gian đăng"):
        parse_publish_at("chiều mai")


# --- khoảng giờ -----------------------------------------------------------
def test_vietnamese_hour_notation():
    base = dt.datetime(2026, 8, 14, 10, 0).timestamp()
    assert describe_when(parse_publish_at("18h", base=base)) == "14/08/2026 18:00"
    assert describe_when(parse_publish_at("18h30", base=base)) == "14/08/2026 18:30"
    assert describe_when(parse_publish_at("8h05", base=base)) == "15/08/2026 08:05"


def test_a_range_picks_a_random_moment_inside_it():
    base = dt.datetime(2026, 8, 14, 10, 0).timestamp()
    begin = dt.datetime(2026, 8, 14, 18, 0).timestamp()
    end = dt.datetime(2026, 8, 14, 20, 0).timestamp()

    assert parse_publish_window("18h-20h", base=base) == (begin, end)
    picks = {parse_publish_at("18h-20h", base=base) for _ in range(60)}
    assert all(begin <= p <= end for p in picks)
    assert len(picks) > 20                       # thật sự rải, không dồn một mốc
    assert all(p % 60 == 0 for p in picks)       # tròn phút


def test_range_formats_people_actually_type():
    base = dt.datetime(2026, 8, 14, 10, 0).timestamp()
    for text in ("18h-20h", "18:00-20:00", "18 - 20", "18h ~ 20h"):
        begin, end = parse_publish_window(text, base=base)
        assert describe_when(begin) == "14/08/2026 18:00"
        assert describe_when(end) == "14/08/2026 20:00"


def test_a_range_that_already_passed_moves_to_tomorrow():
    base = dt.datetime(2026, 8, 14, 22, 0).timestamp()
    begin, end = parse_publish_window("8h-10h", base=base)
    assert describe_when(begin) == "15/08/2026 08:00"
    assert describe_when(end) == "15/08/2026 10:00"


def test_a_range_crossing_midnight_ends_the_next_day():
    base = dt.datetime(2026, 8, 14, 10, 0).timestamp()
    begin, end = parse_publish_window("22h-2h", base=base)
    assert describe_when(begin) == "14/08/2026 22:00"
    assert describe_when(end) == "15/08/2026 02:00"


def test_a_date_can_be_combined_with_a_range():
    base = dt.datetime(2026, 8, 14, 10, 0).timestamp()
    begin, end = parse_publish_window("20/08/2026 18h-20h", base=base)
    assert describe_when(begin) == "20/08/2026 18:00"
    assert describe_when(end) == "20/08/2026 20:00"


# --- node xếp lịch --------------------------------------------------------
def test_node_finishes_immediately_and_leaves_a_pending_job(tmp_path: Path):
    events: list = []
    ex, db = _executor(tmp_path, events)
    video = _video(tmp_path)
    thumb = tmp_path / "thumb.png"
    thumb.write_bytes(b"png")

    src = Block(type=BlockType.PROMPT, params={"text": str(video)})
    node = Block(type=BlockType.YOUTUBE, params={
        "publish_at": "23h", "tags": "a, b", "description": "mô tả",
        "ai_use": "yes", "profile": "Flow 002"})
    item = Item(name="đăng", blocks=[src, node],
                edges=[Edge(source=src.id, target=node.id)])
    try:
        packets = ex._queue_youtube_uploads(
            item, node,
            [type("P", (), {"value": str(video), "file": str(video)})()],
            [type("P", (), {"value": str(thumb), "file": str(thumb)})()],
            [], [])
        jobs = db.list_youtube_jobs()
    finally:
        db.close()

    assert len(packets) == 1 and "bốc ngẫu nhiên" in packets[0].value
    assert len(jobs) == 1
    job = jobs[0]
    assert job["status"] == "pending"
    assert job["video_path"] == str(video)
    assert job["thumb_path"] == str(thumb)
    assert job["tags"] == "a, b"
    assert job["run_at"] > job["created_at"]          # chưa tới giờ -> chưa chạy
    params = json.loads(job["params_json"])
    assert params["ai_altered"] is True and params["profile"] == "Flow 002"
    assert params["pool_mode"] is True and params["daily_publish_at"] == "23h"
    assert any(e.get("type") == "youtube_scheduled" for e in events)


def test_missing_video_is_a_clear_error(tmp_path: Path):
    ex, db = _executor(tmp_path)
    node = Block(type=BlockType.YOUTUBE, params={"profile": "Flow 002"})
    item = Item(name="đăng", blocks=[node])
    try:
        with pytest.raises(RuntimeError, match="cổng Video"):
            ex._queue_youtube_uploads(item, node, [], [], [], [])
    finally:
        db.close()


def test_forgetting_the_profile_fails_now_not_at_publish_time(tmp_path: Path):
    """Profile quyết định đăng lên KÊNH NÀO, nên không được đoán bừa; và phải
    báo ngay lúc chạy workflow chứ không đợi tới giờ đăng mới lộ."""
    ex, db = _executor(tmp_path)
    video = _video(tmp_path)
    node = Block(type=BlockType.YOUTUBE, params={"publish_at": "+2h"})
    item = Item(name="thiếu profile", blocks=[node])
    try:
        with pytest.raises(RuntimeError, match="Profile GPM"):
            ex._queue_youtube_uploads(
                item, node,
                [type("P", (), {"value": str(video), "file": str(video)})()],
                [], [], [])
        assert db.list_youtube_jobs() == []      # không để lại việc rác
    finally:
        db.close()


def test_graph_completes_without_waiting_for_the_publish_time(tmp_path: Path):
    """Mấu chốt: mục xong ngay, không đứng chờ tới giờ đăng."""
    ex, db = _executor(tmp_path)
    video = _video(tmp_path)
    src = Block(type=BlockType.PROMPT, params={"text": str(video)})
    node = Block(type=BlockType.YOUTUBE, params={"publish_at": "23h",
                                                 "profile": "Flow 002"})
    item = Item(name="đăng sau", blocks=[src, node],
                edges=[Edge(source=src.id, target=node.id)])
    db.upsert_item(item)
    try:
        status = asyncio.run(asyncio.wait_for(ex._run_graph(item), timeout=10))
        jobs = db.list_youtube_jobs()
        due = db.due_youtube_jobs()
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert len(jobs) == 1 and jobs[0]["status"] == "pending"
    assert due == []                                  # chưa tới giờ nên chưa chạy


def test_all_videos_of_one_node_share_the_next_daily_pool_slot(tmp_path: Path):
    """Lô là kho của node: không dàn từng video thành lịch/ngày riêng."""
    ex, db = _executor(tmp_path)
    packets = [type("P", (), {"value": str(_video(tmp_path, f"v{i}.mp4")),
                              "file": str(_video(tmp_path, f"v{i}.mp4"))})()
               for i in range(4)]
    node = Block(type=BlockType.YOUTUBE, params={"publish_at": "18h-20h",
                                                 "profile": "Flow 002"})
    item = Item(name="rải trong khoảng", blocks=[node])
    try:
        ex._queue_youtube_uploads(item, node, packets, [], [], [])
        jobs = db.list_youtube_jobs()
        times = sorted(job["run_at"] for job in jobs)
    finally:
        db.close()

    begin, end = parse_daily_publish_window("18h-20h")
    assert len(times) == 4
    assert len(set(times)) == 1
    assert begin <= times[0] <= end
    assert all(json.loads(job["params_json"])["pool_mode"] for job in jobs)


def test_youtube_node_rejects_dates_and_relative_delays(tmp_path: Path):
    ex, db = _executor(tmp_path)
    video = _video(tmp_path)
    node = Block(type=BlockType.YOUTUBE, params={"publish_at": "20/08/2026 18h",
                                                 "profile": "Flow 002"})
    item = Item(name="không chọn ngày", blocks=[node])
    try:
        with pytest.raises(ValueError, match="chỉ nhận GIỜ"):
            ex._queue_youtube_uploads(
                item, node,
                [type("P", (), {"value": str(video), "file": str(video)})()],
                [], [], [])
    finally:
        db.close()


# --- mô tả / từ khoá lấy từ GPT -------------------------------------------
def _gpt_packet(tmp_path: Path, name: str, text: str):
    """Gói y như node GPT nhả ra: value = văn bản, file = .txt đã lưu."""
    from app.engine.executor import StageOutput

    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return StageOutput(text, str(path))


def test_description_and_tags_can_come_from_gpt_output(tmp_path: Path):
    ex, db = _executor(tmp_path)
    video = _video(tmp_path)
    node = Block(type=BlockType.YOUTUBE, params={"profile": "Flow 002"})
    item = Item(name="gpt mô tả", blocks=[node])
    try:
        ex._queue_youtube_uploads(
            item, node,
            [type("P", (), {"value": str(video), "file": str(video)})()],
            [],
            [_gpt_packet(tmp_path, "mota.txt", "Mô tả do GPT viết.\nDòng hai.")],
            [_gpt_packet(tmp_path, "tags.txt", "nông thôn, afghanistan\nnấu ăn")])
        job = db.list_youtube_jobs()[0]
    finally:
        db.close()

    assert job["description"] == "Mô tả do GPT viết.\nDòng hai."
    # Từ khoá tách được cả bằng dấu phẩy lẫn xuống dòng.
    assert job["tags"] == "nông thôn, afghanistan, nấu ăn"


def test_each_video_gets_its_own_gpt_description_when_counts_line_up(tmp_path):
    """Node GPT 3 nhánh -> 3 mô tả cho 3 video: video thứ i phải nhận mô tả thứ
    i, chứ gộp cả ba vào từng video thì hỏng."""
    ex, db = _executor(tmp_path)
    videos = [type("P", (), {"value": str(_video(tmp_path, f"v{i}.mp4")),
                             "file": str(_video(tmp_path, f"v{i}.mp4"))})()
              for i in range(3)]
    descs = [_gpt_packet(tmp_path, f"d{i}.txt", f"Mô tả số {i}") for i in range(3)]
    node = Block(type=BlockType.YOUTUBE, params={"profile": "Flow 002"})
    item = Item(name="ba video", blocks=[node])
    try:
        ex._queue_youtube_uploads(item, node, videos, [], descs, [])
        by_video = {Path(j["video_path"]).stem: j["description"]
                    for j in db.list_youtube_jobs()}
    finally:
        db.close()

    assert by_video == {"v0": "Mô tả số 0", "v1": "Mô tả số 1", "v2": "Mô tả số 2"}


def test_one_description_for_several_videos_is_shared(tmp_path: Path):
    ex, db = _executor(tmp_path)
    videos = [type("P", (), {"value": str(_video(tmp_path, f"w{i}.mp4")),
                             "file": str(_video(tmp_path, f"w{i}.mp4"))})()
              for i in range(2)]
    node = Block(type=BlockType.YOUTUBE, params={"profile": "Flow 002"})
    item = Item(name="chung mô tả", blocks=[node])
    try:
        ex._queue_youtube_uploads(
            item, node, videos, [],
            [_gpt_packet(tmp_path, "chung.txt", "Mô tả dùng chung")], [])
        descriptions = {j["description"] for j in db.list_youtube_jobs()}
    finally:
        db.close()

    assert descriptions == {"Mô tả dùng chung"}


def test_node_params_are_used_when_nothing_is_wired_in(tmp_path: Path):
    ex, db = _executor(tmp_path)
    video = _video(tmp_path)
    node = Block(type=BlockType.YOUTUBE, params={
        "profile": "Flow 002", "description": "mô tả mặc định",
        "tags": "mac dinh, hai"})
    item = Item(name="mặc định", blocks=[node])
    try:
        ex._queue_youtube_uploads(
            item, node,
            [type("P", (), {"value": str(video), "file": str(video)})()],
            [], [], [])
        job = db.list_youtube_jobs()[0]
    finally:
        db.close()

    assert job["description"] == "mô tả mặc định"
    assert job["tags"] == "mac dinh, hai"


# --- hàng đợi -------------------------------------------------------------
def test_poster_only_picks_up_jobs_whose_time_has_come(tmp_path: Path):
    db = Database(tmp_path / "queue.sqlite3")
    try:
        soon = db.add_youtube_job({"video_path": "a.mp4", "run_at": 0})
        db.add_youtube_job({"video_path": "b.mp4", "run_at": 4102444800})  # 2100
        due = db.due_youtube_jobs()
        assert [j["id"] for j in due] == [soon]

        db.update_youtube_job(soon, status="done", video_url="https://youtu.be/x")
        assert db.due_youtube_jobs() == []
        assert db.list_youtube_jobs("done")[0]["video_url"] == "https://youtu.be/x"
    finally:
        db.close()


def test_poster_marks_a_job_failed_when_no_profile_exists(tmp_path: Path):
    db = Database(tmp_path / "queue.sqlite3")
    poster = YoutubePoster(db, gpm=None, pm=None, cfg=AppConfig(), hub=object())
    try:
        job_id = db.add_youtube_job({"video_path": "a.mp4", "run_at": 0})
        asyncio.run(poster.run_job(db.due_youtube_jobs()[0]))
        job = db.list_youtube_jobs()[0]
        assert job["id"] == job_id
        assert job["status"] == "failed" and "profile" in job["error"].lower()
    finally:
        db.close()


def test_a_profile_that_no_longer_exists_never_falls_back_to_another_one(tmp_path):
    """Profile = kênh. Profile đã chọn biến mất thì phải DỪNG, vì lấy đại một
    profile khác nghĩa là đăng video lên nhầm kênh."""
    from app.core.models import ProfileRecord, ProfileRole

    db = Database(tmp_path / "queue.sqlite3")
    poster = YoutubePoster(db, gpm=None, pm=None, cfg=AppConfig(), hub=object())
    try:
        db.upsert_profiles([ProfileRecord(id="p-khac", name="Kênh khác",
                                          role=ProfileRole.MIXED)])
        job_id = db.add_youtube_job({
            "video_path": "a.mp4", "run_at": 0,
            "params_json": json.dumps({"profile": "p-da-bi-xoa"})})
        asyncio.run(poster.run_job(db.due_youtube_jobs()[0]))

        job = [j for j in db.list_youtube_jobs() if j["id"] == job_id][0]
        assert job["status"] == "failed"
        assert "p-da-bi-xoa" in job["error"]
        assert poster._pick_profile("p-da-bi-xoa") is None
        # tra được theo cả id lẫn tên, không phân biệt hoa thường
        assert poster._pick_profile("P-KHAC").id == "p-khac"
        assert poster._pick_profile("kênh khác").id == "p-khac"
    finally:
        db.close()
