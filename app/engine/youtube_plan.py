"""Hạn mức đăng mỗi ngày cho MỖI KÊNH, và cách chia lịch cho cả lô video.

Một kênh YouTube đăng dồn năm video trong một buổi chiều là chân dung của máy,
không phải của người: kênh mới làm vậy vài lần là mất đề xuất. Nên hàng đợi
nhận bao nhiêu video cũng được, nhưng **mỗi ngày mỗi kênh chỉ đăng tối đa 1
video dài và 1 Short** (số đặt ở Cài đặt → YouTube), vào **khung giờ** đã chọn
ở node.

Chuẩn bị sẵn 10 video thì chúng tự trải ra 10 ngày kế tiếp — không phải ngồi
canh giờ đăng từng cái. Trong mỗi ngày, video được bốc **ngẫu nhiên** trong số
những cái chưa đăng chứ không đi theo thứ tự xếp hàng: thứ tự cố định là thứ
hai người ngoài nhìn ra được.

Module này chỉ tính toán — không đụng DB, không mở trình duyệt — nên chỗ xếp
lịch (executor) và chỗ gác cổng lúc đăng (youtube_queue) dùng chung một luật.
"""
from __future__ import annotations

import datetime as dt
import json
import random
from typing import Any, Iterable, Sequence

from app.media import shorts

DAY = 86400.0
# Trạng thái tính là "đã dùng một suất trong ngày".
# ``YoutubePoster`` hoàn tất một lượt bằng trạng thái ``done``. Giữ ``success``
# để vẫn đọc được DB của các bản cũ, nhưng thiếu ``done`` thì video đã lên xong
# lại không chiếm suất ngày và kênh có thể bị đăng quá giới hạn.
POSTED_STATES = frozenset({"running", "done", "success"})
BOOKED_STATES = frozenset({"pending", "running", "done", "success"})


def measured_kind(video: Any, declared: Any = "auto", ffprobe: str = "ffprobe") -> str:
    """Video này chiếm suất DÀI hay suất SHORT.

    Người dùng khai "video thường"/"short" ở node thì tin theo — họ đã chọn và
    ``_reject_wrong_video_kind`` đã chặn file sai khổ. Để "tự nhận" thì đo thật:
    dọc và không quá 3 phút = Short, đúng luật YouTube tự xếp. Không đo được
    (thiếu ffprobe) thì tính là video dài, vì suất dài là suất hiếm hơn — thà
    chậm một ngày còn hơn đăng hai video dài trong cùng một ngày.
    """
    kind = shorts.normalize_kind(declared)
    if kind in (shorts.KIND_LONG, shorts.KIND_SHORT):
        return kind
    shape = shorts.probe_shape(video, ffprobe)
    if shape is None:
        return shorts.KIND_LONG
    return shorts.KIND_SHORT if shape.is_short else shorts.KIND_LONG


def job_params(job: dict) -> dict:
    try:
        value = json.loads(job.get("params_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def job_profile(job: dict) -> str:
    return str(job_params(job).get("profile") or "").strip().lower()


def job_kind(job: dict) -> str:
    """Loại đã ĐO lúc xếp lịch; việc cũ chưa có thì suy từ ô người dùng chọn."""
    params = job_params(job)
    measured = str(params.get("kind_measured") or "").strip().lower()
    if measured in (shorts.KIND_LONG, shorts.KIND_SHORT):
        return measured
    declared = shorts.normalize_kind(params.get("video_kind"))
    return declared if declared != shorts.KIND_AUTO else shorts.KIND_LONG


def job_forced(job: dict) -> bool:
    """Người dùng bấm "Đăng ngay" — lệnh tay đi trước hạn mức."""
    return bool(job_params(job).get("forced"))


def day_of(moment: float) -> str:
    return dt.datetime.fromtimestamp(float(moment or 0)).strftime("%Y-%m-%d")


def _job_day(job: dict) -> str:
    """Ngày mà việc này chiếm suất: đã đăng thì tính lúc đăng, chưa thì giờ hẹn."""
    for key in ("ended_at", "started_at", "run_at"):
        value = job.get(key)
        if value:
            return day_of(float(value))
    return day_of(0)


def usage(jobs: Iterable[dict], profile: str, *,
          states: frozenset[str] = BOOKED_STATES,
          exclude_id: str = "") -> dict[tuple[str, str], int]:
    """Đếm suất đã dùng của MỘT kênh, theo (ngày, loại video)."""
    wanted = str(profile or "").strip().lower()
    counts: dict[tuple[str, str], int] = {}
    for job in jobs:
        if exclude_id and str(job.get("id")) == exclude_id:
            continue
        if str(job.get("status") or "") not in states:
            continue
        if job_profile(job) != wanted:
            continue
        key = (_job_day(job), job_kind(job))
        counts[key] = counts.get(key, 0) + 1
    return counts


def quotas_of(cfg: Any) -> dict[str, int]:
    """Trần mỗi ngày theo cấu hình. 0 = không giới hạn loại đó."""
    section = getattr(cfg, "youtube", None)
    return {
        shorts.KIND_LONG: max(0, int(getattr(section, "max_long_per_day", 1) or 0)),
        shorts.KIND_SHORT: max(0, int(getattr(section, "max_short_per_day", 1) or 0)),
    }


def quota_enabled(cfg: Any) -> bool:
    return any(value > 0 for value in quotas_of(cfg).values())


def _slot_in_day(window: tuple[float, float], offset_days: int) -> float:
    begin, end = window
    begin += offset_days * DAY
    end += offset_days * DAY
    if end <= begin:
        return begin
    return float(int(random.uniform(begin, end) // 60) * 60)


def next_free_day(kind: str, *, used: dict[tuple[str, str], int], quota: int,
                  base_day: dt.date, start_offset: int = 0,
                  max_days: int = 365) -> int:
    """Ngày trống gần nhất (tính bằng số ngày kể từ ``base_day``)."""
    if quota <= 0:
        return start_offset
    offset = max(0, start_offset)
    while offset <= max_days:
        key = ((base_day + dt.timedelta(days=offset)).strftime("%Y-%m-%d"), kind)
        if used.get(key, 0) < quota:
            return offset
        offset += 1
    return offset


def plan_publish_times(kinds: Sequence[str], *, window: tuple[float, float],
                       quotas: dict[str, int],
                       used: dict[tuple[str, str], int] | None = None,
                       rng: random.Random | None = None) -> list[float]:
    """Giờ đăng cho từng video trong lô, đã trải ra theo hạn mức ngày.

    Trả về danh sách CÙNG THỨ TỰ với ``kinds`` (mỗi phần tử là 'long'/'short'),
    nhưng thứ tự *ngày* thì bốc ngẫu nhiên trong từng loại.
    """
    picker = rng or random
    counters = dict(used or {})
    base_day = dt.datetime.fromtimestamp(window[0]).date()
    times: list[float] = [0.0] * len(kinds)
    for kind in (shorts.KIND_LONG, shorts.KIND_SHORT):
        indexes = [index for index, value in enumerate(kinds) if value == kind]
        picker.shuffle(indexes)
        quota = int(quotas.get(kind, 0) or 0)
        offset = 0
        for position, index in enumerate(indexes):
            if quota <= 0:
                # Loại này không giới hạn: giữ nếp cũ, giãn 10 phút một video.
                times[index] = _slot_in_day(window, 0) + position * 600
                continue
            offset = next_free_day(kind, used=counters, quota=quota,
                                   base_day=base_day, start_offset=offset)
            key = ((base_day + dt.timedelta(days=offset)).strftime("%Y-%m-%d"), kind)
            counters[key] = counters.get(key, 0) + 1
            times[index] = _slot_in_day(window, offset)
    return times


def move_to_day(run_at: float, target_day: dt.date) -> float:
    """Giữ nguyên giờ trong ngày, dời sang ngày khác."""
    moment = dt.datetime.fromtimestamp(float(run_at or 0))
    return moment.replace(year=target_day.year, month=target_day.month,
                          day=target_day.day).timestamp()


def describe_plan(kinds: Sequence[str], times: Sequence[float]) -> str:
    """Một dòng tóm tắt cho log: bao nhiêu dài / short, trải mấy ngày."""
    days = {day_of(value) for value in times}
    long_count = sum(1 for kind in kinds if kind == shorts.KIND_LONG)
    short_count = len(kinds) - long_count
    return (f"{long_count} video dài + {short_count} short → "
            f"{len(days)} ngày ({min(days, default='—')} … {max(days, default='—')})")
