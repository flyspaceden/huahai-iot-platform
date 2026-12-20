"""基地气象站读数的进程内缓存（2026-12-20）：farm.station_weather_rows 按小时分段记住，每次只补查新的一小段。

为什么要有：station_weather_rows 每一行都要做一遍采集归属核对（farm.resolve_collection_source），线上约每行
几到几十毫秒。气象站 30 秒报一次时，近 24 小时雨量约 2900 行、近 6 小时其余各项约 5800 行，
大屏、小程序、天气预警每次都从头查，一次要几分钟，几处同时轮询就把数据库压满。

做法：
- 按 (公司, 基地, 指标集合, 气象来源版本) 分开记，每份按整点切成 1 小时一段。
- 没查过的段整段查；正在进行的段、以及刚结束还没满 10 分钟的段，每次从“已查到的位置往前 10 分钟”补查
  （迟到 10 分钟内的读数也补上，跨整点也一样）。
- 一段结束 10 分钟后整段再查一次，此后当作已定；已定的段 30 分钟后再整段刷新一次（每次请求最多刷窗口段数的
  1/24、至少 1 段：24 小时窗口 1 段，7 天走势 8 段），
  补上更晚才到的读数和归属改动。所以迟到超过 10 分钟的读数（例如断网后盒子补传），大屏最晚约 1 小时 10 分钟、
  7 天走势（每 10 分钟取一次）最晚约 4 小时才出现在缓存结果里。
- 窗口不超过 1 小时的取数（天气预警判断“恢复”用的近 30 分钟）不走缓存，每次直接查库：行数少，
  也不受上面迟到读数的影响。
- 每次请求至少调用一次库函数，库函数开头的“能不能读这个基地”检查照常生效；缓存不按人分，因为同一公司
  能读这个基地的人拿到的行完全一样（库函数里除这条检查外不看是谁）。
- 同一份缓存一次只让一个请求去查库，其他请求排队，轮到时已查过的段直接用，只补查最新的一小段，不再叠加。
- 任何一次调用返回到了库函数的 12000 行上限，就放弃缓存、按原来的方式整窗口查一次。
- 返回的行和原来整窗口查一次的结果相同：按 (observed_at_ms, event_id) 排序，超过 12000 行只留最新的
  （走势图按天分次取、本来就不截，传 capped=False）。
- 段按“多久没人用”清理（6 小时），不按这次的窗口清：同一份缓存有长短不同的窗口（走势图 24 小时和 7 天）
  来回切换时不用重查。每份最多留 MAX_SLICES 段，多了先丢最久没用、不在这次窗口里的。

ENABLED 只给测试关：测试里每个用例自己造数据，缓存会把上一个用例的读数带过来。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

ENABLED = True

SLICE_MS = 3_600_000  # 每段 1 小时
OVERLAP_MS = 600_000  # 正在进行的段，每次往前多查 10 分钟
SETTLE_MS = 600_000  # 一段结束 10 分钟后整段再查一次，此后当作已定
REFRESH_MS = 1_800_000  # 已定的段 30 分钟后整段刷新
REFRESH_SHARE = 24  # 每次请求最多刷新窗口段数的 1/24（至少 1 段）
IDLE_MS = 21_600_000  # 6 小时没人用的缓存（整份或某一段）丢掉
MAX_ENTRIES = 64
MAX_SLICES = 400  # 每份最多留几段（7 天窗口 169 段）
ROW_CAP = 12000  # 与 farm.station_weather_rows 的上限相同
DIRECT_MS = 3_600_000  # 窗口不超过 1 小时直接查库

Fetch = Callable[[int, int], list[dict]]


class _Truncated(Exception):
    """某次调用到了 ROW_CAP，可能被截断。"""


@dataclass
class _Slice:
    rows: list[dict] = field(default_factory=list)
    covered_until: int = 0  # 这一段已查到哪一毫秒（不含）
    settled: bool = False
    fetched_wall: int = 0  # 上次整段查的墙上时间（毫秒）
    used_wall: int = 0  # 上次有请求用到这一段的墙上时间


@dataclass
class _Entry:
    lock: threading.Lock = field(default_factory=threading.Lock)
    slices: dict[int, _Slice] = field(default_factory=dict)
    used_wall: int = 0


_entries: dict[tuple, _Entry] = {}
_entries_lock = threading.Lock()


def clear() -> None:
    with _entries_lock:
        _entries.clear()


def drop(key: tuple) -> None:
    """丢掉一份缓存（调用方判定结果不能用时，不留着占内存）。"""
    with _entries_lock:
        _entries.pop(key, None)


def _wall_ms() -> int:
    return int(time.time() * 1000)


def _entry(key: tuple, wall: int) -> _Entry:
    with _entries_lock:
        for old in [k for k, e in _entries.items() if wall - e.used_wall > IDLE_MS and not e.lock.locked()]:
            del _entries[old]
        entry = _entries.get(key)
        if entry is None:
            if len(_entries) >= MAX_ENTRIES:
                idle = [k for k, e in _entries.items() if not e.lock.locked()]
                if idle:
                    del _entries[min(idle, key=lambda k: _entries[k].used_wall)]
            entry = _entries[key] = _Entry()
        entry.used_wall = wall
        return entry


def _get(fetch: Fetch, since: int, until: int) -> list[dict]:
    rows = fetch(since, until)
    if len(rows) >= ROW_CAP:
        raise _Truncated()
    return rows


def _in(rows: list[dict], start: int, end: int) -> list[dict]:
    return [r for r in rows if start <= int(r["observed_at_ms"]) < end]


def _sorted_capped(rows: list[dict], cap: int | None) -> list[dict]:
    rows = sorted(rows, key=lambda r: (int(r["observed_at_ms"]), str(r["event_id"])))
    return rows[-cap:] if cap is not None and len(rows) > cap else rows


def wanted(since: int, until: int) -> bool:
    """这次取数走不走缓存。"""
    return ENABLED and until - since > DIRECT_MS


def rows(key: tuple, since: int, until: int, fetch: Fetch, capped: bool = True) -> list[dict]:
    """[since, until) 的读数。fetch(a, b) 调库函数查 [a, b)；capped 时超过 ROW_CAP 只留最新的。"""
    if not wanted(since, until):
        return fetch(since, until)
    wall = _wall_ms()
    entry = _entry(key, wall)
    with entry.lock:
        try:
            return _rows(entry, since, until, fetch, wall, ROW_CAP if capped else None)
        except _Truncated:
            entry.slices.clear()
    return fetch(since, until)


def _rows(entry: _Entry, since: int, until: int, fetch: Fetch, wall: int, cap: int | None) -> list[dict]:
    first = since - since % SLICE_MS
    last = (until - 1) - (until - 1) % SLICE_MS
    starts = range(first, last + SLICE_MS, SLICE_MS)
    for start in [s for s, p in entry.slices.items() if wall - p.used_wall > IDLE_MS]:
        del entry.slices[start]
    called = False
    stale: list[int] = []
    for start in starts:
        end = start + SLICE_MS
        want = min(end, until)
        part = entry.slices.get(start)
        if part is None:
            part = entry.slices[start] = _Slice()
            part.used_wall = wall
            part.rows = _get(fetch, start, want)
            # 已查到哪不超过服务器当前时间：走势图的结束时间来自浏览器，浏览器钟快时会在未来
            part.covered_until, part.fetched_wall, called = min(want, wall + 1), wall, True
            part.settled = want == end and wall >= end + SETTLE_MS
            continue
        part.used_wall = wall
        if part.settled:
            if wall - part.fetched_wall > REFRESH_MS:
                stale.append(start)
            continue
        if want == end and wall >= end + SETTLE_MS:
            # 这一段已经结束 10 分钟：整段再查一次（不论之前查到哪），此后当作已定
            part.rows = _get(fetch, start, end)
            part.covered_until, part.fetched_wall, part.settled, called = end, wall, True, True
            continue
        if part.covered_until < want or start == last or want == end:
            # 正在进行的段、刚结束还没满 10 分钟的段：从已查到的位置往前 10 分钟补查（跨整点迟到的也补上）；
            # 最后一段总要查一次（让库函数做读取检查）
            begin = max(start, min(part.covered_until, want) - OVERLAP_MS)
            fresh = _get(fetch, begin, want)
            part.rows = [r for r in part.rows if not begin <= int(r["observed_at_ms"]) < want] + fresh
            part.covered_until = max(part.covered_until, min(want, wall + 1))
            called = True
    budget = max(1, -(-len(starts) // REFRESH_SHARE))
    for start in sorted(stale, key=lambda s: entry.slices[s].fetched_wall)[:budget]:
        part = entry.slices[start]
        part.rows = _get(fetch, start, start + SLICE_MS)
        part.fetched_wall, called = wall, True
    if not called:
        # 整个窗口都落在已定的段里（调用方给的 now 在过去）：仍调一次库函数，只为读取检查
        _get(fetch, max(since, until - 1), until)
    found = [r for start in starts for r in entry.slices[start].rows]
    if len(entry.slices) > MAX_SLICES:
        extra = sorted((p.used_wall, s) for s, p in entry.slices.items() if s not in starts)
        for _, start in extra[: len(entry.slices) - MAX_SLICES]:
            del entry.slices[start]
    return _sorted_capped(_in(found, since, until), cap)
