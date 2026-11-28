"""AI 水质分析进程（方法版本 1）：以系统任务身份按公司每 10 分钟分析一轮，每口塘只存最新一份结果。

每轮：取本公司在用的塘和六个指标的最新读数 → 按塘决定分析哪几项（plan_unit）→ 读最近 144 小时溶氧 / 水温 / pH
曲线（farm.koi_unit_telemetry，10 分钟一桶）→ water_analysis_model.analyse → farm.pond_water_analysis_store；
不适用的塘调用 farm.pond_water_analysis_clear。
AI 分析值只写这张表：不写遥测、不占用指标码、不进入预警或通知。
读数取舍同 market_export.usable（来源为空或 DEVICE；质量 BAD / MISSING 不用）。本进程不写文件。
设计：docs/AI_WATER_ANALYSIS_DESIGN_20261128.md 第 6.4 节；
部署：docs/AI_WATER_ANALYSIS_DEPLOYMENT_20261128.md。"""

import json
import logging
from datetime import UTC, datetime

from psycopg.types.json import Jsonb

from .market_export import (
    FUTURE_TOLERANCE_MS,
    IDENTITY_CONFLICT,
    chunks,
    number,
    read_chunk,
    read_latest,
    series_points,
    to_ms,
    usable,
)
from .water_analysis_model import BUCKET_MS, FRESH_MS, HISTORY_MS, METHOD_VERSION, analyse, present

METRICS = {"temp": 41201, "ph": 41202, "do": 41206, "tan": 41207, "no2": 41208, "sal": 41210}
REQUIRED = ("temp", "ph", "do")
SERIES_METRICS = ("do", "temp", "ph")
ALL_KEYS = ("tan", "no2", "nh3", "tan_limit")
TAIL_MS = 3_600_000  # 增量读取：从缓存里最后一个点往前 1 小时读起
log = logging.getLogger(__name__)


def _at_ms(value) -> int | None:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is None or moment.utcoffset() is None:
        return None
    return to_ms(moment)


def _utc_moment(value) -> datetime | None:
    """SQL 返回的 UTC 文本（YYYY-MM-DDTHH:MM:SSZ）或 datetime → 带时区时间；无法识别返回 None。"""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        return None
    return value


def read_presented(tx, unit_id, now: datetime) -> dict | None:
    """读一口塘的最新 AI 分析并转成接口结果（过期按“暂无分析”）；无分析行或时间无法识别返回 None。
    不做权限检查：调用方自己负责（小程序先核读权限；农贸市场导出以系统任务身份运行）。"""
    row = tx.one("SELECT farm.pond_water_analysis_read(%s::uuid) AS analysis", (str(unit_id),))["analysis"]
    if row is None:
        return None
    moment = _utc_moment(row.get("computed_at"))
    if moment is None:
        return None
    return present({**row, "computed_at": moment}, to_ms(now))


def read_unit(tx, unit_id, *, now: datetime | None = None) -> dict:
    """小程序读一口塘的最新 AI 分析（只读）。权限顺序同 koi_board.board：先遥测读权限，再核生产单元可见。"""
    tx.require("iot.telemetry.read")
    tx.resource("unit", unit_id)
    return {"water_analysis": read_presented(tx, unit_id, now or datetime.now(UTC))}


def _code(row: dict) -> int | None:
    try:
        return int(row.get("metric_code"))
    except (TypeError, ValueError):
        return None


def plan_unit(readings: list[dict]) -> dict | None:
    """一口塘的全部读数行 → 分析哪几项、用哪一路通道；不适用返回 None。"""
    by_metric: dict[int, list[dict]] = {}
    for item in readings or []:
        code = _code(item)
        if code is not None:
            by_metric.setdefault(code, []).append(item)
    if any(METRICS[name] not in by_metric for name in REQUIRED):
        return None
    has_tan, has_no2 = METRICS["tan"] in by_metric, METRICS["no2"] in by_metric
    if has_tan and has_no2:
        return None
    dropped = ({"tan", "nh3"} if has_tan else set()) | ({"no2"} if has_no2 else set())
    keys = tuple(key for key in ALL_KEYS if key not in dropped)

    def pick(code):
        rows = by_metric.get(code)
        if not rows:
            return None
        timed = [(at, index) for index, item in enumerate(rows)
                 if (at := _at_ms(item.get("observed_at"))) is not None]
        if not timed:
            return rows[0]
        return rows[max(timed, key=lambda pair: (pair[0], -pair[1]))[1]]  # 同一时间取先出现的一路

    channels = {name: pick(METRICS[name]) for name in (*REQUIRED, "sal")}
    return {"keys": keys, "channels": channels}


def current_value(item: dict | None, now_ms: int) -> tuple[float, int] | None:
    """所选通道的当前读数 → (值, 观测毫秒)；不可用、非数值、超前太多都记为 None。"""
    if not item or not usable(item.get("source_type"), item.get("quality")):
        return None
    value, at = number(item.get("value_text")), _at_ms(item.get("observed_at"))
    if value is None or at is None or at > now_ms + FUTURE_TOLERANCE_MS:
        return None
    return value, at


SALINITY_PPM_FACTOR = {"ppm": 1, "mg/L": 1, "‰": 1000, "PSU": 1000, "g/L": 1000}


def salinity_ppm(entry: tuple[float, int] | None, channel: dict | None,
                 now_ms: int) -> tuple[float, int] | None:
    """盐度当前值按通道单位换算成 ppm；过期、单位为空或不认识都记为 None（模型按 0 处理）。"""
    if entry is None or now_ms - entry[1] > FRESH_MS:
        return None
    factor = SALINITY_PPM_FACTOR.get(str((channel or {}).get("unit") or "").strip())
    return None if factor is None else (entry[0] * factor, entry[1])


def _read_segment(run, unit_id, reading: dict, low: int, high: int, buckets: int) -> list[dict]:
    """读一小段（各用一个短事务）。同一通道在这段有多个历史来源时对半拆开再试；拆到一个桶仍冲突就跳过这一桶（记一行日志，只含塘与指标）。
    其他异常向上抛，由整口塘记失败（缓存不更新，下一轮重读）。"""

    def one_chunk(tx):
        return read_chunk(tx, unit_id, reading, low, high, buckets)

    try:
        return run(one_chunk) or []
    except Exception as error:
        if IDENTITY_CONFLICT not in str(error):
            raise
        if buckets <= 1:
            log.warning("塘 %s 指标 %s 拆到一个桶仍有多个历史来源，跳过这一桶", unit_id, reading.get("metric_code"))
            return []
        half = buckets // 2
        middle = low + half * BUCKET_MS
        return (_read_segment(run, unit_id, reading, low, middle, half)
                + _read_segment(run, unit_id, reading, middle, high, buckets - half))


def _read_points(run, unit_id, reading: dict, start: int, until: int, now_ms: int) -> list[tuple[int, float]]:
    points: list[tuple[int, float]] = []
    for low, high, buckets in chunks(start, until, BUCKET_MS):
        points.extend(series_points(_read_segment(run, unit_id, reading, low, high, buckets), now_ms))
    return points


def _series(run, cache: dict, unit_id: str, name: str, channel: dict, now: datetime, now_ms: int) -> list:
    """最近 HISTORY_MS 的 10 分钟桶曲线。进程内缓存：通道和 UTC 日期都没变时只补读尾部。"""
    since = (now_ms - HISTORY_MS) - (now_ms - HISTORY_MS) % BUCKET_MS
    until = now_ms - now_ms % BUCKET_MS + BUCKET_MS
    reading = {"metric_code": METRICS[name], "gateway_id": channel.get("gateway_id"),
               "channel_id": channel.get("channel_id")}
    signature = (str(channel.get("gateway_id")), str(channel.get("channel_id")))
    day = now.astimezone(UTC).date().isoformat()
    entry = cache.get((unit_id, name))
    if entry and entry["signature"] == signature and entry["day"] == day and entry["points"]:
        tail = entry["points"][-1][0] - TAIL_MS
        start = min(until - BUCKET_MS, max(since, tail - tail % BUCKET_MS))
        kept = [point for point in entry["points"] if since <= point[0] < start]
    else:
        start, kept = since, []  # 首轮、换了通道或过了 UTC 零点：整段重读（把补传的旧数据补进来）
    read = _read_points(run, unit_id, reading, start, until, now_ms)
    fresh = [point for point in read if point[0] >= start]
    points = sorted(kept + fresh)
    cache[(unit_id, name)] = {"signature": signature, "day": day, "points": points}
    return points


def _units(tx) -> list[str]:
    units = tx.one("SELECT farm.pond_water_analysis_units() AS units")["units"] or []
    return [str(item["unit_id"]) for item in units]


def analyse_company(service, actor: dict, company_id: str, *, now: datetime | None = None,
                    cache: dict | None = None, stopping=None, preview=None) -> dict:
    """一轮分析。preview：给了就只计算，不写表，每口塘调用 preview(unit_id, 结果或 None)。
    stopping：收到停止信号就在两口塘之间结束本轮。cache：进程内曲线缓存，由常驻循环跨轮保留。"""
    now = now or datetime.now(UTC)
    now_ms = to_ms(now)
    cache = {} if cache is None else cache

    def run(operation):
        return service.run(actor, company_id, operation)

    def first(tx):
        units = _units(tx)
        return {"units": units, "latest": read_latest(tx, units, list(METRICS.values()))}

    facts = run(first)
    by_unit: dict[str, list[dict]] = {}
    for item in facts["latest"]:
        by_unit.setdefault(str(item.get("unit_id")), []).append(item)
    counts = {"units": len(facts["units"]), "stored": 0, "cleared": 0, "failed": 0}
    live = set(facts["units"])
    for key in [key for key in cache if key[0] not in live]:
        del cache[key]  # 塘停用或删除：丢掉它的曲线缓存
    for unit_id in facts["units"]:
        if stopping is not None and stopping.is_set():
            log.warning("收到停止信号，本轮在两口塘之间结束")
            break
        try:
            plan = plan_unit(by_unit.get(unit_id, []))
            if plan is None:
                if preview is not None:
                    preview(unit_id, None)
                else:
                    run(lambda tx, unit=unit_id: tx.one(
                        "SELECT farm.pond_water_analysis_clear(%s::uuid) AS ok", (unit,)))
                counts["cleared"] += 1
                continue
            channels = plan["channels"]
            current = {name: current_value(channels[name], now_ms) for name in (*REQUIRED, "sal")}
            current["sal"] = salinity_ppm(current["sal"], channels["sal"], now_ms)
            series = {name: _series(run, cache, unit_id, name, channels[name], now, now_ms)
                      for name in SERIES_METRICS}
            result = analyse(now_ms, current, series, plan["keys"])
            if preview is not None:
                preview(unit_id, result)
            else:
                run(lambda tx, unit=unit_id, res=result: tx.one(
                    "SELECT farm.pond_water_analysis_store(%s::uuid, %s, %s, %s::jsonb) AS ok",
                    (unit, res["status"], METHOD_VERSION, Jsonb(res))))
            counts["stored"] += 1
        except Exception as error:
            counts["failed"] += 1
            log.warning("塘 %s 本轮分析失败（%s），旧结果原样保留", unit_id, type(error).__name__)
    return counts


def run_once(service, company_id: str, *, now: datetime | None = None, cache: dict | None = None,
             stopping=None, preview=None) -> dict:
    from . import task_scopes

    def operation(actor, company, station):
        task_actor = {"user_id": actor, "_independent_runtime_task": True}
        counts = analyse_company(service, task_actor, company, now=now, cache=cache, stopping=stopping,
                                 preview=preview)
        return {"processed": True, **counts}

    return task_scopes.execute(service, {"organization_id": company_id, "station_id": None}, operation)


def run_forever(service, company_id: str, *, interval_seconds: int, stopping,
                cache: dict | None = None) -> None:
    cache = {} if cache is None else cache  # 进程内曲线缓存，跨轮保留；重启后首轮整段重读
    while not stopping.is_set():
        try:
            result = run_once(service, company_id, cache=cache, stopping=stopping)
            if not result.get("processed"):
                log.warning("本轮未分析：系统任务身份不可用，旧结果原样保留")
            elif result.get("failed"):
                log.warning("本轮分析完成，%s 口塘失败，旧结果原样保留", result["failed"])
        except Exception as error:  # 单轮失败只记日志（不含异常原文，可能带连接串），下一轮再试
            log.error("本轮分析失败（%s），旧结果原样保留，下一轮再试", type(error).__name__)
        stopping.wait(interval_seconds)


def _parser():
    import argparse
    from uuid import UUID

    parser = argparse.ArgumentParser(
        prog="python -m huahai_iot_farm.water_analysis",
        description="AI 水质分析；默认只检查，显式 --execute 才分析",
    )
    parser.add_argument("--company-id", type=UUID, required=True)
    parser.add_argument("--interval-seconds", type=int, required=True, help="60–3600 秒")
    parser.add_argument("--execute", action="store_true", help="执行分析并写入结果")
    parser.add_argument("--once", action="store_true", help="只分析一轮")
    parser.add_argument("--print", action="store_true", help="只计算一轮并打印每口塘的结果，不写表")
    return parser


def main(argv=None, *, service_factory=None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as error:
        return error.code if isinstance(error.code, int) and error.code else 2
    if not 60 <= args.interval_seconds <= 3600:
        print("间隔须在 60–3600 秒之间")
        return 2
    company_id = str(args.company_id)
    try:
        if service_factory is None:
            from .runtime import build_farm_service

            service_factory = build_farm_service
        # 借用 evaluate 任务的“不装任何外呼”配置；不改 runtime.py 的任务名单
        service = service_factory(load_alert_provider_from_environment=False, task="evaluate")
        if service is None:
            print("农事未启用（HUAI_FARM_ENABLED 不是 true），分析未启动")
            return 1
        from . import task_scopes

        task_scopes.check(service)
        if not args.execute:
            print("运行参数与数据库身份检查通过；没有分析或写入任何结果")
            return 0
        if args.print:
            def show(unit_id, result):
                print(json.dumps({"unit_id": unit_id, "analysis": result}, ensure_ascii=False))

            result = run_once(service, company_id, preview=show)
            if not result.get("processed"):
                print("系统任务身份不可用，未分析")
                return 1
            print(f"只计算未写入：{result['units']} 口塘，{result['stored']} 口可分析，"
                  f"{result['cleared']} 口不适用，{result['failed']} 口失败")
            return 0
        if args.once:
            result = run_once(service, company_id)
            if not result.get("processed"):
                print("系统任务身份不可用，本轮未分析，旧结果原样保留")
                return 1
            print(f"本轮分析完成：{result['units']} 口塘，写入 {result['stored']} 口，"
                  f"清除 {result['cleared']} 口，失败 {result['failed']} 口")
            return 0
        from .runtime_tasks import _stop_signals

        with _stop_signals() as stopping:
            run_forever(service, company_id, interval_seconds=args.interval_seconds, stopping=stopping)
    except Exception:
        print("分析未启动或本轮失败；请核对运行配置与权限，未输出私密错误内容")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
