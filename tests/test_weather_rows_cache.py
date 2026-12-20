"""气象读数分段缓存（weather_rows_cache，2026-12-20）：结果与整窗口查一次相同，只补查新的一段。"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from huahai_iot_farm import weather_observed
from huahai_iot_farm import weather_rows_cache as cache

H = cache.SLICE_MS
M = 60_000
BASE = 1_797_000_000_000 - 1_797_000_000_000 % H  # 某个整点


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setattr(cache, "ENABLED", True)
    cache.clear()
    yield
    cache.clear()


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


class Source:
    """库里的读数（按 observed_at_ms），fetch 记下每次查的区间；visible_until 之后的读数“还没到”。"""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.calls: list[tuple[int, int]] = []
        self.fail = None

    def add(self, at, event=None):
        self.rows.append({"event_id": event or f"e{at}", "observed_at_ms": at})

    def fetch(self, since, until):
        self.calls.append((since, until))
        if self.fail:
            raise self.fail
        found = [r for r in self.rows if since <= r["observed_at_ms"] < until]
        found.sort(key=lambda r: (r["observed_at_ms"], r["event_id"]))
        return found[-cache.ROW_CAP :]


def every(start, end, step=30_000):
    return list(range(start, end, step))


def ids(rows):
    return [r["event_id"] for r in rows]


def test_first_call_equals_full_window_and_later_calls_only_fetch_the_tail(monkeypatch):
    clock = Clock(BASE + 5 * H + 20 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE - 2 * H, clock.at):
        src.add(at)
    since, until = clock.at - 4 * H, clock.at + 1
    assert ids(cache.rows("k", since, until, src.fetch)) == ids(src.fetch(since, until))

    # 过 1 分钟再取：只查最后一段从“已查到的位置往前 10 分钟”开始
    src.calls.clear()
    clock.at += M
    for at in every(until, clock.at + 1):
        src.add(at)
    since, until = clock.at - 4 * H, clock.at + 1
    got = cache.rows("k", since, until, src.fetch)
    assert len(src.calls) == 1
    assert src.calls[0][1] == until and until - src.calls[0][0] <= cache.OVERLAP_MS + 2 * M
    src_calls = list(src.calls)
    assert ids(got) == ids(src.fetch(since, until))
    assert src_calls  # 每次请求都调过库函数（读取检查）


def test_late_reading_inside_overlap_and_after_slice_end_are_picked_up(monkeypatch):
    clock = Clock(BASE + 30 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE, clock.at):
        src.add(at)
    cache.rows("k", BASE - 2 * H, clock.at + 1, src.fetch)

    # 5 分钟前的读数迟到（在往前 10 分钟的补查范围内）
    clock.at += M
    src.add(clock.at - 5 * M + 7, "late-5min")
    got = cache.rows("k", BASE - 2 * H, clock.at + 1, src.fetch)
    assert "late-5min" in ids(got)

    # 25 分钟前的读数迟到：这一段结束 10 分钟后整段再查一次时补上
    src.add(BASE + 5 * M + 7, "late-25min")
    clock.at = BASE + H + cache.SETTLE_MS + M
    got = cache.rows("k", clock.at - 3 * H, clock.at + 1, src.fetch)
    assert "late-25min" in ids(got)
    assert ids(got) == ids(src.fetch(clock.at - 3 * H, clock.at + 1))


def test_late_reading_across_the_hour_is_picked_up(monkeypatch):
    clock = Clock(BASE + 50 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE - H, clock.at):
        src.add(at)
    window = lambda: (clock.at - 3 * H, clock.at + 1)  # noqa: E731
    cache.rows("k", *window(), src.fetch)
    clock.at = BASE + H + 30_000  # 刚过整点又取了一次
    cache.rows("k", *window(), src.fetch)
    src.add(BASE + H - 10_000, "late-before-hour")  # 上一小时最后 10 秒的读数，过了整点才到
    clock.at = BASE + H + 2 * M
    got = cache.rows("k", *window(), src.fetch)
    assert "late-before-hour" in ids(got)
    assert ids(got) == ids(src.fetch(*window()))


def test_window_up_to_one_hour_goes_straight_to_the_database(monkeypatch):
    clock = Clock(BASE + 2 * H)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE, clock.at):
        src.add(at)
    since, until = clock.at - 30 * M, clock.at + 1
    cache.rows("k", since, until, src.fetch)
    cache.rows("k", since, until, src.fetch)
    assert src.calls == [(since, until), (since, until)]
    assert not cache._entries


def test_settled_slice_is_refreshed_after_refresh_period_one_per_call(monkeypatch):
    clock = Clock(BASE + 6 * H + 30 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE, clock.at):
        src.add(at)
    since = lambda: clock.at - 6 * H  # noqa: E731
    cache.rows("k", since(), clock.at + 1, src.fetch)

    src.add(BASE + 2 * H + 7 * M + 3, "very-late")  # 已定的段里补进来一条（一直在窗口内）
    clock.at += cache.REFRESH_MS + M
    src.calls.clear()
    cache.rows("k", since(), clock.at + 1, src.fetch)
    full = [c for c in src.calls if c[1] - c[0] == H]
    assert len(full) <= 1 + 1  # 最多刷新 1 段已定的段，外加刚结束的一段整段再查
    for _ in range(8):
        clock.at += M
        got = cache.rows("k", since(), clock.at + 1, src.fetch)
    assert "very-late" in ids(got)
    assert ids(got) == ids(src.fetch(since(), clock.at + 1))


def test_every_call_reaches_the_database_even_when_window_is_settled(monkeypatch):
    clock = Clock(BASE + 10 * H)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE, BASE + 3 * H):
        src.add(at)
    cache.rows("k", BASE, BASE + 3 * H, src.fetch)  # 调用方给的 now 在过去
    src.calls.clear()
    got = cache.rows("k", BASE, BASE + 3 * H, src.fetch)
    assert len(src.calls) == 1
    assert ids(got) == ids(src.fetch(BASE, BASE + 3 * H))


def test_permission_error_propagates_and_cache_heals(monkeypatch):
    clock = Clock(BASE + 2 * H + 10 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE, clock.at):
        src.add(at)
    cache.rows("k", BASE, clock.at + 1, src.fetch)
    src.fail = PermissionError("RESOURCE_NOT_FOUND")
    clock.at += M
    with pytest.raises(PermissionError):
        cache.rows("k", BASE, clock.at + 1, src.fetch)
    src.fail = None
    clock.at += M
    assert ids(cache.rows("k", BASE, clock.at + 1, src.fetch)) == ids(src.fetch(BASE, clock.at + 1))


def test_cold_start_failure_leaves_no_half_filled_slices(monkeypatch):
    clock = Clock(BASE + 3 * H + 10 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE, clock.at):
        src.add(at)
    real = src.fetch
    count = {"n": 0}

    def flaky(a, b):
        count["n"] += 1
        if count["n"] == 2:
            raise TimeoutError()
        return real(a, b)

    with pytest.raises(TimeoutError):
        cache.rows("k", BASE, clock.at + 1, flaky)
    assert ids(cache.rows("k", BASE, clock.at + 1, src.fetch)) == ids(src.fetch(BASE, clock.at + 1))


def test_truncated_fetch_falls_back_to_one_full_window_call(monkeypatch):
    monkeypatch.setattr(cache, "ROW_CAP", 50)
    clock = Clock(BASE + 2 * H)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE - H, clock.at, 10_000):  # 每段 360 行，超过上限
        src.add(at)
    got = cache.rows("k", BASE - H, clock.at + 1, src.fetch)
    assert src.calls[-1] == (BASE - H, clock.at + 1)
    assert ids(got) == ids(src.fetch(BASE - H, clock.at + 1))


def test_more_rows_than_cap_keeps_the_latest_like_the_database(monkeypatch):
    monkeypatch.setattr(cache, "ROW_CAP", 200)
    clock = Clock(BASE + 4 * H + 30 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE, clock.at, 60_000):  # 每段 60 行，窗口共约 270 行
        src.add(at)
    got = cache.rows("k", BASE, clock.at + 1, src.fetch)
    assert len(got) == 200
    assert ids(got) == ids(src.fetch(BASE, clock.at + 1))


def test_keys_are_separate(monkeypatch):
    clock = Clock(BASE + H + 20 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    a, b = Source(), Source()
    for at in every(BASE, clock.at):
        a.add(at, f"a{at}")
        b.add(at, f"b{at}")
    assert ids(cache.rows("a", BASE, clock.at + 1, a.fetch)) == ids(a.fetch(BASE, clock.at + 1))
    assert ids(cache.rows("b", BASE, clock.at + 1, b.fetch)) == ids(b.fetch(BASE, clock.at + 1))


def test_concurrent_callers_share_one_cold_fetch(monkeypatch):
    clock = Clock(BASE + 3 * H + 10 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE, clock.at):
        src.add(at)
    lock = threading.Lock()

    def slow(a, b):
        time.sleep(0.02)
        with lock:
            return src.fetch(a, b)

    results = []
    threads = [
        threading.Thread(target=lambda: results.append(cache.rows("k", BASE, clock.at + 1, slow)))
        for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    whole = [c for c in src.calls if c[0] == BASE]
    assert len(whole) == 1  # 第一段只查了一次，其他人等它查完直接用
    assert all(ids(r) == ids(results[0]) for r in results)


def test_disabled_is_one_plain_call():
    cache.ENABLED = False
    src = Source()
    src.add(BASE + 1)
    cache.rows("k", BASE, BASE + H, src.fetch)
    cache.rows("k", BASE, BASE + H, src.fetch)
    assert src.calls == [(BASE, BASE + H), (BASE, BASE + H)]


class FakeTx:
    org = "o1"

    def __init__(self, rows, version=3):
        self.rows, self.version, self.points, self.sql = rows, version, ["p1"], []

    def one(self, sql, params=()):
        self.sql.append(sql)
        assert "farm.alert_weather_sources" in sql and params == ("o1", "s1")
        return {"version": self.version, "observed_point_ids": self.points}

    def all(self, sql, params=()):
        self.sql.append(sql)
        assert "farm.station_weather_rows" in sql
        _, since, until, codes = params
        found = [r for r in self.rows if since <= r["observed_at_ms"] < until and r["code"] in codes]
        return sorted(found, key=lambda r: (r["observed_at_ms"], r["event_id"]))


def test_station_rows_uses_cache_keyed_by_source_version(monkeypatch):
    now = datetime.fromtimestamp((BASE + 5 * H + 12 * M) / 1000, UTC)
    monkeypatch.setattr(cache, "_wall_ms", lambda: int(now.timestamp() * 1000))
    rows = [{"event_id": f"r{at}", "observed_at_ms": at, "code": 41117} for at in every(BASE, BASE + 5 * H)]
    tx = FakeTx(rows)
    first = weather_observed.station_rows(tx, "s1", now, timedelta(hours=24), [41117])
    assert ids(first) == [r["event_id"] for r in rows]
    tx.sql.clear()
    again = weather_observed.station_rows(tx, "s1", now, timedelta(hours=24), [41117])
    assert ids(again) == ids(first)
    assert sum("station_weather_rows" in s for s in tx.sql) == 1  # 只补查了最后一段
    # 改了测点（来源版本变了）就是另一份缓存，从头查
    tx.version, tx.sql = 4, []
    weather_observed.station_rows(tx, "s1", now, timedelta(hours=24), [41117])
    assert sum("station_weather_rows" in s for s in tx.sql) > 1
    # 测点不同也是另一份
    tx.points, tx.sql = ["p1", "p2"], []
    weather_observed.station_rows(tx, "s1", now, timedelta(hours=24), [41117])
    assert sum("station_weather_rows" in s for s in tx.sql) > 1
    # 近 30 分钟直接查库，不读气象来源
    tx.sql = []
    weather_observed.station_rows(tx, "s1", now, timedelta(minutes=30), [41117])
    assert len(tx.sql) == 1 and "station_weather_rows" in tx.sql[0]


def _rows(src_rows, code):
    return [r for r in src_rows if r["code"] == code]


def test_trend_rows_cached_matches_daily_fetch_and_only_fetches_the_tail(monkeypatch):
    wall = BASE + 7 * 24 * H + 25 * M
    monkeypatch.setattr(cache, "_wall_ms", lambda: wall)
    now = datetime.fromtimestamp(wall / 1000, UTC)
    rows = [{"event_id": f"r{at}", "observed_at_ms": at, "code": 41101} for at in every(BASE, wall, 600_000)]
    tx = FakeTx(rows)
    start = now - timedelta(days=7)
    first = weather_observed.trend_rows(tx, "s1", 41101, start, now)
    assert ids(first) == [r["event_id"] for r in rows if r["observed_at_ms"] >= int(start.timestamp() * 1000)]
    tx.sql = []
    weather_observed.trend_rows(tx, "s1", 41101, start, now)
    assert sum("station_weather_rows" in s for s in tx.sql) == 1  # 只补查了最后一段
    # 换成 24 小时再换回 7 天：已查过的段都还在，不重查
    tx.sql = []
    weather_observed.trend_rows(tx, "s1", 41101, now - timedelta(hours=24), now)
    weather_observed.trend_rows(tx, "s1", 41101, start, now)
    assert sum("station_weather_rows" in s for s in tx.sql) == 2


def test_trend_rows_is_not_capped_and_is_separate_from_the_screen_copy(monkeypatch):
    monkeypatch.setattr(cache, "ROW_CAP", 500)
    monkeypatch.setattr(weather_observed, "ROW_CAP", 500)
    wall = BASE + 3 * 24 * H + 25 * M
    monkeypatch.setattr(cache, "_wall_ms", lambda: wall)
    now = datetime.fromtimestamp(wall / 1000, UTC)
    rows = [{"event_id": f"r{at}", "observed_at_ms": at, "code": 41117} for at in every(BASE, wall, 600_000)]
    tx = FakeTx(rows)
    got = weather_observed.trend_rows(tx, "s1", 41117, now - timedelta(days=3), now)
    assert len(got) > 300  # 3 天约 432 条，单天不到上限，整体也不截
    # 大屏取近 24 小时雨量：另一份缓存，从头查
    tx.sql = []
    weather_observed.station_rows(tx, "s1", now, timedelta(hours=24), [41117])
    assert sum("station_weather_rows" in s for s in tx.sql) > 20


def test_trend_rows_full_day_still_refuses_and_frees_the_copy(monkeypatch):
    monkeypatch.setattr(weather_observed, "ROW_CAP", 2000)  # 每小时 120 条不到上限，一天 2880 条到了
    wall = BASE + 2 * 24 * H
    monkeypatch.setattr(cache, "_wall_ms", lambda: wall)
    now = datetime.fromtimestamp(wall / 1000, UTC)
    rows = [{"event_id": f"r{at}", "observed_at_ms": at, "code": 41101} for at in every(BASE, wall, 30_000)]
    with pytest.raises(weather_observed.TrendTooLarge):
        weather_observed.trend_rows(FakeTx(rows), "s1", 41101, now - timedelta(days=2), now)
    assert not cache._entries


def test_trend_rows_keep_only_the_fields_the_chart_uses(monkeypatch):
    wall = BASE + 3 * H
    monkeypatch.setattr(cache, "_wall_ms", lambda: wall)
    now = datetime.fromtimestamp(wall / 1000, UTC)
    frozen = {"metric_code": 41101, "unit": "℃", "point_id": "p", "value": "20.1", "quality": "GOOD",
              "calibration_state": "NOT_REQUIRED", "source_type": "DEVICE", "raw": "x" * 3000}
    rows = [{"event_id": f"r{at}", "observed_at_ms": at, "code": 41101, "frozen": frozen,
             "provenance": {"resolution_state": "RESOLVED", "chain": "y" * 400}, "source_context": {"z": 1}}
            for at in every(BASE, wall, 600_000)]
    got = weather_observed.trend_rows(FakeTx(rows), "s1", 41101, now - timedelta(hours=2), now)
    assert got and set(got[0]) == {"event_id", "observed_at_ms", "frozen", "provenance"}
    assert "raw" not in got[0]["frozen"] and got[0]["frozen"]["value"] == "20.1"
    assert got[0]["provenance"] == {"resolution_state": "RESOLVED"}


def test_seven_day_window_refreshes_settled_slices_within_hours(monkeypatch):
    clock = Clock(BASE + 7 * 24 * H + 5 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE, clock.at, 600_000):
        src.add(at)
    window = lambda: (clock.at - 7 * 24 * H, clock.at + 1)  # noqa: E731
    cache.rows("k", *window(), src.fetch, capped=False)
    src.add(BASE + 3 * 24 * H + 7 * M + 1, "backfilled")  # 三天前的读数，断网后补传
    calls = 0
    while "backfilled" not in ids(cache.rows("k", *window(), src.fetch, capped=False)):
        clock.at += 10 * M  # 7 天走势每 10 分钟取一次
        calls += 1
        assert calls <= 30  # 约 4 小时内补上


def test_each_copy_keeps_at_most_max_slices(monkeypatch):
    monkeypatch.setattr(cache, "MAX_SLICES", 30)
    clock = Clock(BASE + 40 * 24 * H)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for back in range(6):  # 往前一页一页翻 24 小时
        until = clock.at - back * 24 * H
        cache.rows("k", until - 24 * H, until, src.fetch, capped=False)
        clock.at += M
    assert len(cache._entries["k"].slices) <= 30


def test_slices_nobody_uses_are_dropped_after_idle(monkeypatch):
    clock = Clock(BASE + 30 * H + 10 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE, clock.at + 10 * H, 600_000):
        src.add(at)
    cache.rows("k", clock.at - 24 * H, clock.at + 1, src.fetch)
    old = min(cache._entries["k"].slices)
    for _ in range(4):  # 之后只取近 2 小时
        clock.at += 2 * H
        cache.rows("k", clock.at - 2 * H - 10 * M, clock.at + 1, src.fetch)
    assert old not in cache._entries["k"].slices
    assert len(cache._entries["k"].slices) <= 6 + 4  # 只剩 6 小时内用过的


def test_window_ending_in_the_future_does_not_skip_readings(monkeypatch):
    clock = Clock(BASE + 5 * H + 10 * M)
    monkeypatch.setattr(cache, "_wall_ms", clock)
    src = Source()
    for at in every(BASE, clock.at, 600_000):
        src.add(at)
    future = clock.at + 40 * M  # 浏览器钟快 40 分钟
    cache.rows("k", future - 24 * H, future, src.fetch)
    clock.at += 30 * M
    src.add(clock.at - 15 * M, "arrived-later")  # 服务器时间前一次之后才到的读数
    got = cache.rows("k", clock.at - 24 * H, clock.at + 1, src.fetch)
    assert "arrived-later" in ids(got)
    assert ids(got) == ids(src.fetch(clock.at - 24 * H, clock.at + 1))
