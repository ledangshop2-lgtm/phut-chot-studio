"""Luật trải lịch YouTube theo ngày và theo từng kênh."""
import datetime as dt
import random

from app.engine import youtube_plan
from app.media import shorts


def _window() -> tuple[float, float]:
    day = dt.datetime(2026, 9, 1)
    return (
        day.replace(hour=18).timestamp(),
        day.replace(hour=20).timestamp(),
    )


def _days(times: list[float]) -> list[str]:
    return [youtube_plan.day_of(value) for value in times]


def test_ten_long_videos_are_randomly_spread_one_per_day():
    """Chuẩn bị 10 video dài -> đúng 10 ngày, mỗi ngày tối đa một video."""
    times = youtube_plan.plan_publish_times(
        [shorts.KIND_LONG] * 10,
        window=_window(),
        quotas={shorts.KIND_LONG: 1, shorts.KIND_SHORT: 1},
        rng=random.Random(73),
    )

    days = _days(times)
    assert len(set(days)) == 10
    assert all(days.count(day) == 1 for day in set(days))
    assert all(18 <= dt.datetime.fromtimestamp(value).hour <= 19 for value in times)


def test_long_and_short_each_get_one_slot_on_the_same_day():
    """5 dài + 5 Short -> 5 ngày; từng ngày một suất cho từng loại."""
    kinds = [shorts.KIND_LONG] * 5 + [shorts.KIND_SHORT] * 5
    times = youtube_plan.plan_publish_times(
        kinds,
        window=_window(),
        quotas={shorts.KIND_LONG: 1, shorts.KIND_SHORT: 1},
        rng=random.Random(21),
    )

    by_day: dict[str, list[str]] = {}
    for kind, when in zip(kinds, times):
        by_day.setdefault(youtube_plan.day_of(when), []).append(kind)

    assert len(by_day) == 5
    assert all(sorted(kinds_on_day) == [shorts.KIND_LONG, shorts.KIND_SHORT]
               for kinds_on_day in by_day.values())
