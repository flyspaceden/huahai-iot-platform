"""华海 AI 农贸市场“真实养殖环境数据”导出（数据契约 v1）。

只读：以系统任务身份按公司读取公开登记表里登记过的塘口，写成 index.json 与 pond-<塘代号>.json。
输出只含数据契约 v1 的键；内部编号（塘 / 盒子 / 通道 / 指标代码）、现场填写的探头名称、员工姓名、
预警与养殖事件一律不进入输出。读数取舍（用户已定）：不看校准状态；只要设备来源（source_type 为空或
DEVICE）；质量 BAD / MISSING 不导出，GOOD / SUSPECT / 空都导出。"""

import contextlib
import json
import logging
import math
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = 1
RANGES = {"24h": (86_400_000, 300_000), "7d": (604_800_000, 3_600_000), "30d": (2_592_000_000, 14_400_000)}
CHUNK_MS = 86_400_000  # 每次查询最多读一天
FUTURE_TOLERANCE_MS = 300_000  # 读数时间比现在晚超过这么多就丢弃
INDEX_LIMIT = 256 * 1024
POND_LIMIT = 1024 * 1024
BASE_CODE = re.compile(r"^[a-z0-9]{1,12}$")
POND_CODE = re.compile(r"^[a-z0-9]{1,12}-[a-z0-9]{1,12}$")
READING_KEY = re.compile(r"^r[0-9]{1,3}$")
POND_FILE = re.compile(r"^pond-[a-z0-9]{1,12}-[a-z0-9]{1,12}\.json$")
log = logging.getLogger(__name__)


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _moment(value) -> datetime | None:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return moment if moment.tzinfo is not None and moment.utcoffset() is not None else None


def number(text) -> float | None:
    if text is None or isinstance(text, bool):
        return None
    try:
        value = float(str(text).strip())
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def usable(source_type, quality) -> bool:
    return source_type in (None, "DEVICE") and quality not in ("BAD", "MISSING")


def _accepted(observed, value_text, source_type, quality, now_ms) -> tuple[int, float] | None:
    if not usable(source_type, quality):
        return None
    value, moment = number(value_text), _moment(observed)
    if value is None or moment is None:
        return None
    at = to_ms(moment)
    if at > now_ms + FUTURE_TOLERANCE_MS:
        return None
    return at, value


# 系统里无量纲指标（如 pH）的单位写成占位符“—”；登记时单位留空即可对上，网页上不显示单位。
UNITLESS = frozenset({"—", "-", ""})


def same_unit(system_unit, registered: str) -> bool:
    return system_unit == registered or (registered == "" and system_unit in UNITLESS)


def reading_value(row: dict | None, unit: str, now: datetime) -> tuple[float | None, str | None]:
    if not row:
        return None, None
    if not same_unit(row.get("unit"), unit):
        log.warning("系统里的单位与公开登记的单位不一致，该项读数本轮不公开，请核对登记")
        return None, None
    accepted = _accepted(row.get("observed_at"), row.get("value_text"), row.get("source_type"),
                         row.get("quality"), to_ms(now))
    if accepted is None:
        return None, None
    return accepted[1], iso_utc(datetime.fromtimestamp(accepted[0] / 1000, UTC))


def series_points(rows: list[dict] | None, now_ms: int) -> list[tuple[int, float]]:
    points = []
    for item in rows or []:
        original = item.get("original") or {}
        accepted = _accepted(item.get("observed_at"), original.get("value_text"),
                             original.get("source_type"), original.get("quality"), now_ms)
        if accepted is not None:
            points.append(accepted)
    return sorted(points)


def window(range_id: str, now_ms: int) -> tuple[int, int]:
    span, bucket = RANGES[range_id]
    until = now_ms - now_ms % bucket
    return until - span, until


def chunks(start_ms: int, until_ms: int, bucket_ms: int) -> list[tuple[int, int, int]]:
    parts, at = [], start_ms
    while at < until_ms:
        end = min(at + CHUNK_MS, until_ms)
        parts.append((at, end, (end - at) // bucket_ms))
        at = end
    return parts


def _clean(points) -> list[tuple[int, float]]:
    cleaned = []
    for point in points or []:
        if not isinstance(point, list | tuple) or len(point) != 2:
            continue
        at, value = point
        if isinstance(at, bool) or not isinstance(at, int) or isinstance(value, bool):
            continue
        if not isinstance(value, int | float) or not math.isfinite(value):
            continue
        cleaned.append((at, float(value)))
    return cleaned


def resume_from(previous: list, since_ms: int, bucket_ms: int) -> int:
    inside = [at for at, _ in _clean(previous) if at >= since_ms]
    if not inside:
        return since_ms
    return since_ms + ((max(inside) - since_ms) // bucket_ms + 1) * bucket_ms


def merge_points(previous: list, fresh: list[tuple[int, float]], since_ms: int, until_ms: int,
                 bucket_ms: int) -> list[list]:
    latest: dict[int, tuple[int, float]] = {}
    for at, value in _clean(previous) + _clean(fresh):  # 同一时间时后来的（新读的）覆盖旧的
        if since_ms <= at < until_ms:
            slot = (at - since_ms) // bucket_ms
            if slot not in latest or at >= latest[slot][0]:
                latest[slot] = (at, value)
    return [[at, value] for at, value in sorted(latest.values())]


def _text(value, low: int, high: int, what: str) -> str:
    text = "" if value is None else value
    if not isinstance(text, str) or not low <= len(text) <= high:
        raise ValueError(f"{what}长度不符合公开数据约定，本轮不导出")
    return text


def _code(value, pattern, what: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"{what}格式不符合公开数据约定，本轮不导出")
    return value


def _coordinate(value, limit: float) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and -limit <= value <= limit else None


def _area(value) -> float | int | None:
    if value is None or isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value if math.isfinite(value) and value > 0 else None


def _key(unit_id, gateway_id, channel_id, metric_code) -> tuple[str, str, str, int]:
    return str(unit_id), str(gateway_id), str(channel_id), int(metric_code)


def _latest_lookup(latest: list[dict]) -> dict[tuple, list[dict]]:
    lookup: dict[tuple, list[dict]] = {}
    for item in latest or []:
        try:
            key = _key(item["unit_id"], item["gateway_id"], item["channel_id"], item["metric_code"])
        except (KeyError, TypeError, ValueError):
            continue
        lookup.setdefault(key, []).append(item)
    return lookup


def _best_value(rows: list[dict], unit: str, now: datetime) -> tuple[float | None, str | None]:
    best = (None, None)
    for item in rows:
        value, at = reading_value(item, unit, now)
        if value is not None and (best[1] is None or at > best[1]):
            best = (value, at)
    return best


def build_index(registry: dict, latest: list[dict], now: datetime, company_name: str | None = None,
                analyses: dict | None = None) -> dict:
    """analyses：{unit_id 字符串: water_analysis_model.market_view 的结果}。某塘有非 None 的值才多一个
    "analysis" 键；没有就完全不出现这个键（官网取回脚本会整份拒收 "analysis": null）。"""
    lookup = _latest_lookup(latest)
    bases = registry.get("bases") or []
    if len(bases) > 20:
        raise ValueError("公开基地超过 20 个，本轮不导出")
    out_bases = []
    for base in bases:
        ponds = base.get("ponds") or []
        if not 1 <= len(ponds) <= 50:
            raise ValueError("每个公开基地须有 1–50 口塘，本轮不导出")
        out_ponds = []
        for pond in ponds:
            readings = pond.get("readings") or []
            if len(readings) > 24:
                raise ValueError("每口公开塘最多 24 项读数，本轮不导出")
            out_readings = []
            for reading in readings:
                unit = _text(reading.get("unit"), 0, 12, "读数单位")
                key = _key(pond.get("unit_id"), reading.get("gateway_id"), reading.get("channel_id"),
                           reading.get("metric_code"))
                value, observed_at = _best_value(lookup.get(key, []), unit, now)
                out_readings.append({
                    "key": _code(reading.get("key"), READING_KEY, "读数代号"),
                    "label": _text(reading.get("label"), 1, 40, "公开标签"),
                    "metric_name": _text(reading.get("metric_name"), 1, 20, "指标名称"),
                    "unit": unit,
                    "value": value,
                    "observed_at": observed_at,
                })
            out_pond = {
                "code": _code(pond.get("code"), POND_CODE, "塘代号"),
                "name": _text(pond.get("name"), 1, 60, "塘名称"),
                "area_value": _area(pond.get("area_value")),
                "area_unit": _text(pond.get("area_unit"), 0, 10, "面积单位"),
                "readings": out_readings,
            }
            analysis = (analyses or {}).get(str(pond.get("unit_id")))
            if analysis is not None:
                out_pond["analysis"] = analysis
            out_ponds.append(out_pond)
        out_bases.append({
            "code": _code(base.get("code"), BASE_CODE, "基地代号"),
            "name": _text(base.get("name"), 1, 60, "基地名称"),
            "province": _text(base.get("province"), 0, 30, "省份"),
            "city": _text(base.get("city"), 0, 30, "城市"),
            "district": _text(base.get("district"), 0, 30, "区县"),
            "address": ("" if base.get("address") is None else str(base.get("address")))[:120],  # 超长截断
            "lat": _coordinate(base.get("lat"), 90),
            "lng": _coordinate(base.get("lng"), 180),
            "ponds": out_ponds,
        })
    name = company_name if company_name else registry.get("company_name")
    return {
        "schema": SCHEMA,
        "generated_at": iso_utc(now),
        "company": {"name": _text(name, 1, 60, "公司名称")},
        "bases": out_bases,
    }


def build_pond(code: str, series: dict[str, list[dict]], now: datetime) -> dict:
    return {
        "schema": SCHEMA,
        "generated_at": iso_utc(now),
        "pond": _code(code, POND_CODE, "塘代号"),
        "series": {range_id: list(series.get(range_id) or []) for range_id in RANGES},
    }


def _encode(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def write_json(directory: Path, name: str, payload: dict) -> None:
    data = _encode(payload)
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix="." + name + ".", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)  # 单元里 UMask=0077，必须显式放开读权限给 nginx
        os.replace(temporary, Path(directory) / name)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def load_previous(directory: Path, code: str) -> dict | None:
    try:
        data = json.loads((Path(directory) / f"pond-{code}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("pond") != code:
        return None
    series = data.get("series")
    if not isinstance(series, dict) or set(series) != set(RANGES):
        return None
    if not all(isinstance(items, list) for items in series.values()):
        return None
    return data


def needs_full_rebuild(previous: dict | None, now: datetime) -> bool:
    if previous is None:
        return True
    moment = _moment(previous.get("generated_at"))
    return moment is None or moment.astimezone(UTC).date() != now.astimezone(UTC).date()


def remove_temporary(directory: Path) -> list[str]:
    """启动时清掉上次中断留下的临时文件（write_json 的 .<名>.<随机>.tmp）。"""
    removed = []
    for path in sorted(Path(directory).glob(".*.tmp")):
        if path.is_file() and not path.is_symlink():
            path.unlink()
            removed.append(path.name)
    return removed


def remove_unlisted(directory: Path, codes: set[str]) -> list[str]:
    keep = {f"pond-{code}.json" for code in codes}
    removed = []
    for path in sorted(Path(directory).iterdir()):
        if POND_FILE.fullmatch(path.name) and path.name not in keep:
            path.unlink()
            removed.append(path.name)
    return removed


# ---------------------------------------------------------------- 取数与一轮导出

OVERVIEW_METRIC_LIMIT = 12  # farm.overview_iot 一次最多 12 个指标
OVERVIEW_METRIC_LIMIT_155 = 100  # 执行过迁移 155 的库一次最多 100 个（保险首页用）


def read_registry(tx) -> dict:
    return tx.one("SELECT farm.market_public_registry() AS registry")["registry"]


def read_latest(
    tx, unit_ids: list[str], metric_codes: list[int], limit: int = OVERVIEW_METRIC_LIMIT
) -> list[dict]:
    units = sorted({str(unit) for unit in unit_ids})
    metrics = sorted({int(code) for code in metric_codes})
    if not units or not metrics:
        return []
    readings = []
    for start in range(0, len(metrics), limit):
        facts = tx.one(
            "SELECT farm.overview_iot(%s::uuid[], '{}'::uuid[], %s::int[]) AS facts",
            (units, metrics[start:start + limit]),
        )["facts"]
        readings.extend((facts or {}).get("readings") or [])
    return readings


def read_chunk(tx, unit_id, reading: dict, since_ms: int, until_ms: int, buckets: int) -> list[dict]:
    # 迁移 next/045 的 farm.koi_unit_telemetry：结果与 farm.iot_unit_telemetry(…, false, …) 完全相同
    # （tests/farm/test_koi_fast_series_045_postgres.py），只按“盒子 + 通道”走索引取数。
    # 2026-11-28 生产实测：原函数读一天一路要几十秒到几分钟，30 天曲线首轮要一小时以上。
    rows = tx.one(
        "SELECT farm.koi_unit_telemetry(%s,%s,%s,%s,%s,%s,%s) AS rows",
        (unit_id, reading["metric_code"], since_ms, until_ms, reading["gateway_id"], reading["channel_id"],
         buckets),
    )["rows"]
    return rows if isinstance(rows, list) else []


IDENTITY_CONFLICT = "SCREEN_SOURCE_IDENTITY_REQUIRED"


def _read_segment(run, unit_id, reading: dict, low: int, high: int, buckets: int, bucket_ms: int,
                  failures: list) -> list[dict]:
    """读一小段；失败的段跳过（只记异常类型名）。同一通道在这段有多个历史来源时对半拆开再试，最多拆到一个段宽。"""

    def one_chunk(tx):
        return read_chunk(tx, unit_id, reading, low, high, buckets)

    try:
        return run(one_chunk) or []  # 每一小段各用一个事务，不开长事务
    except Exception as error:
        if IDENTITY_CONFLICT in str(error) and buckets > 1:
            half = buckets // 2
            middle = low + half * bucket_ms
            return (_read_segment(run, unit_id, reading, low, middle, half, bucket_ms, failures)
                    + _read_segment(run, unit_id, reading, middle, high, buckets - half, bucket_ms, failures))
        failures.append(type(error).__name__)
        log.warning("读数 %s 有一小段曲线查询失败（%s），本段跳过", reading.get("key"), type(error).__name__)
        return []


def reading_series(run, unit_id, reading: dict, previous: list, range_id: str, now_ms: int,
                   full: bool, *, start_ms: int | None = None, failures: list | None = None) -> list[list]:
    """start_ms：进程内水位（上一轮已扫到的 until）；failures：收集失败段的异常类型名。"""
    since, until = window(range_id, now_ms)
    bucket = RANGES[range_id][1]
    failures = [] if failures is None else failures
    start = since if full else min(until, max(resume_from(previous, since, bucket), start_ms or since))
    fresh: list[tuple[int, float]] = []
    for low, high, buckets in chunks(start, until, bucket):
        rows = _read_segment(run, unit_id, reading, low, high, buckets, bucket, failures)
        # 系统单位与登记单位不一致（有人改了通道配置）的点不公开
        rows = [item for item in rows if same_unit(item.get("unit", reading["unit"]), reading["unit"])]
        fresh.extend(series_points(rows, now_ms))
    return merge_points([] if full else previous, fresh, since, until, bucket)


def _signature(reading: dict) -> tuple:
    return (str(reading.get("gateway_id")), str(reading.get("channel_id")), str(reading.get("metric_code")),
            reading.get("unit"))


def _previous_points(previous: dict | None, range_id: str, key: str) -> list:
    if previous is None:
        return []
    for item in previous["series"].get(range_id) or []:
        if isinstance(item, dict) and item.get("key") == key:
            return [[at, value] for at, value in _clean(item.get("points"))]
    return []


def _checked_size(payload: dict, limit: int, what: str) -> dict:
    if len(_encode(payload)) > limit:
        raise ValueError(f"{what}超过公开数据约定的大小上限，本轮不导出")
    return payload


def _read_analyses(run, registry: dict, now: datetime, stopping=None) -> dict:
    """每口登记塘各用一个短事务读 AI 分析 → {unit_id: market_view 结果}。
    读取出错（如 061 未执行）只记日志、该塘不带 analysis，绝不影响实测数据导出。
    收到停止信号就不再往下读：已读到的照用，没读的塘不带 analysis。"""
    # 延迟导入：water_analysis 在模块顶层导入本模块，放到顶层会循环导入
    from . import water_analysis, water_analysis_model

    analyses = {}
    for pond in (pond for base in registry.get("bases") or [] for pond in base.get("ponds") or []):
        if stopping is not None and stopping.is_set():
            break
        try:
            presented = run(lambda tx, unit=pond["unit_id"]: water_analysis.read_presented(tx, unit, now))
            analyses[str(pond["unit_id"])] = water_analysis_model.market_view(presented)
        except Exception as error:
            log.warning("塘 %s 的 AI 分析读取失败（%s），本轮不带分析", pond.get("code"), type(error).__name__)
    return analyses


def export_company(service, actor: dict, company_id: str, output_dir: Path, *, now: datetime | None = None,
                   company_name: str | None = None, watermarks: dict | None = None, stopping=None) -> dict:
    """stopping：收到停止信号就在两口塘之间结束本轮。
    watermarks：进程内水位 {(塘代号, 读数 key, 范围): {"until", "signature"}}，由常驻循环跨轮保留。"""
    now = now or datetime.now(UTC)
    now_ms = to_ms(now)
    output_dir = Path(output_dir)

    def run(operation):
        return service.run(actor, company_id, operation)

    def first(tx):
        registry = read_registry(tx)
        ponds = [pond for base in registry.get("bases") or [] for pond in base.get("ponds") or []]
        metrics = [reading["metric_code"] for pond in ponds for reading in pond.get("readings") or []]
        return {"registry": registry, "latest": read_latest(tx, [pond["unit_id"] for pond in ponds], metrics)}

    facts = run(first)
    registry = facts["registry"]
    analyses = _read_analyses(run, registry, now, stopping)
    index = build_index(registry, facts["latest"], now, company_name, analyses)
    if analyses and len(_encode(index)) > INDEX_LIMIT:
        log.warning("index.json 带 AI 分析后超过大小上限，本轮不带分析")
        index = build_index(registry, facts["latest"], now, company_name)
    _checked_size(index, INDEX_LIMIT, "index.json")
    write_json(output_dir, "index.json", index)

    codes = {pond["code"] for base in registry.get("bases") or [] for pond in base.get("ponds") or []}
    removed = remove_unlisted(output_dir, codes)  # 取消公开只依赖登记结果，先于写曲线文件
    readings_count, failed, failed_ponds, stopped = 0, 0, [], False
    marks = {} if watermarks is None else watermarks
    seen = set()
    for pond in (pond for base in registry.get("bases") or [] for pond in base.get("ponds") or []):
        if stopping is not None and stopping.is_set():
            stopped = True  # 收到停止信号：结束本轮，剩下的塘保留旧文件
            break
        code = pond["code"]
        try:
            previous = load_previous(output_dir, code)
            full = needs_full_rebuild(previous, now)
            series: dict[str, list[dict]] = {range_id: [] for range_id in RANGES}
            for reading in pond.get("readings") or []:
                readings_count += 1
                key, signature = reading["key"], _signature(reading)
                old = {range_id: _previous_points(previous, range_id, key) for range_id in RANGES}
                failures: list[str] = []
                points = {}
                try:
                    for range_id in RANGES:
                        mark_key = (code, key, range_id)
                        seen.add(mark_key)
                        mark = marks.pop(mark_key, None)  # 每天整体重读时也清掉
                        changed = mark is not None and mark["signature"] != signature
                        # 登记的盒子 / 通道 / 指标 / 单位变了：这一项整条重读，不沿用旧通道的点
                        reread = full or changed
                        points[range_id] = reading_series(
                            run, pond["unit_id"], reading, [] if changed else old[range_id], range_id, now_ms,
                            reread, start_ms=None if reread else mark["until"] if mark else None,
                            failures=failures)
                        marks[mark_key] = {"until": window(range_id, now_ms)[1], "signature": signature}
                except Exception as error:
                    failures.append(type(error).__name__)
                    log.warning("塘 %s 读数 %s 的曲线本轮查询失败（%s），沿用上一份", code, key,
                                type(error).__name__)
                    for range_id in RANGES:
                        marks.pop((code, key, range_id), None)
                        since, until = window(range_id, now_ms)
                        points[range_id] = merge_points(old[range_id], [], since, until, RANGES[range_id][1])
                if failures:
                    failed += 1
                for range_id in RANGES:
                    if points[range_id]:
                        series[range_id].append({"key": key, "points": points[range_id]})
            payload = _checked_size(build_pond(code, series, now), POND_LIMIT, "塘曲线文件")
            write_json(output_dir, f"pond-{code}.json", payload)
        except Exception as error:  # 一口塘出错不连累整轮
            failed_ponds.append(code)
            log.error("塘 %s 本轮导出失败（%s），旧文件原样保留", code, type(error).__name__)
            for mark_key in [k for k in marks if k[0] == code]:  # 文件没写成：水位作废，下一轮按旧文件续读
                del marks[mark_key]
    if not stopped:
        for mark_key in set(marks) - seen:  # 已不再登记的项
            del marks[mark_key]
    return {"processed": True, "ponds": len(codes), "readings": readings_count, "failed_series": failed,
            "failed_ponds": failed_ponds, "removed": removed, "stopped": stopped}


def export_once(service, company_id: str, output_dir: Path, *, now: datetime | None = None,
                company_name: str | None = None, watermarks: dict | None = None, stopping=None) -> dict:
    from . import task_scopes

    def operation(actor, company, station):
        task_actor = {"user_id": actor, "_independent_runtime_task": True}
        return export_company(service, task_actor, company, output_dir, now=now, company_name=company_name,
                              watermarks=watermarks, stopping=stopping)

    return task_scopes.execute(service, {"organization_id": company_id, "station_id": None}, operation)


# ---------------------------------------------------------------- 命令行入口与常驻循环

CANDIDATE_KEYS = ("gateway_id", "channel_id", "metric_code", "unit", "name", "value_text", "observed_at",
                  "quality", "source_type")


def candidates(service, company_id: str, unit_id: str) -> list[dict]:
    """拟登记清单用：这口塘当前所有读数（只给登记要抄的字段和现场名称，供人工重新拟公开标签）。"""
    from . import task_scopes

    def read(tx):
        catalog = tx.one("SELECT iot.runtime_metric_catalog() AS catalog")["catalog"] or []
        return read_latest(tx, [str(unit_id)], [metric["code"] for metric in catalog])

    def operation(actor, company, station):
        task_actor = {"user_id": actor, "_independent_runtime_task": True}
        return {"processed": True, "rows": service.run(task_actor, company, read)}

    result = task_scopes.execute(service, {"organization_id": str(company_id), "station_id": None}, operation)
    if not result.get("processed"):
        raise RuntimeError("系统任务身份不可用")
    rows = []
    for item in result["rows"]:
        picked = {key: item.get(key) for key in CANDIDATE_KEYS}
        picked["name"] = item.get("point_name", item.get("name"))
        rows.append(picked)
    return sorted(rows, key=lambda r: (str(r["gateway_id"]), str(r["channel_id"]), str(r["metric_code"])))


def run_forever(service, company_id: str, output_dir: Path, *, interval_seconds: int, stopping,
                company_name: str | None = None) -> None:
    watermarks: dict = {}  # 进程内水位，跨轮保留；重启后从上一份文件续读
    remove_temporary(output_dir)
    while not stopping.is_set():
        try:
            result = export_once(service, company_id, output_dir, company_name=company_name,
                                 watermarks=watermarks, stopping=stopping)
            if not result.get("processed"):
                log.warning("本轮未导出：系统任务身份不可用，旧文件原样保留")
            elif result.get("failed_ponds"):
                log.warning("本轮导出完成，%s 口塘写入失败，旧文件原样保留", len(result["failed_ponds"]))
            elif result.get("failed_series"):
                log.warning("本轮导出完成，%s 项读数的曲线沿用上一份", result["failed_series"])
        except Exception as error:  # 单轮失败只记日志（不含异常原文，可能带连接串），下一轮再试
            log.error("本轮导出失败（%s），旧文件原样保留，下一轮再试", type(error).__name__)
        stopping.wait(interval_seconds)


def _parser():
    import argparse
    from uuid import UUID

    parser = argparse.ArgumentParser(
        prog="python -m huahai_iot_farm.market_export",
        description="农贸市场公开数据导出；默认只检查，显式 --execute 才导出",
    )
    parser.add_argument("--company-id", type=UUID, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--interval-seconds", type=int, required=True, help="60–3600 秒")
    parser.add_argument("--company-name",
                        help="对外显示的公司名；不传时取 HUAI_MARKET_COMPANY_NAME，再没有用系统名")
    parser.add_argument("--execute", action="store_true", help="执行导出")
    parser.add_argument("--once", action="store_true", help="只导出一轮")
    parser.add_argument("--print", action="store_true", help="导出到临时目录并打印 index.json，不碰输出目录")
    parser.add_argument("--candidates", type=UUID, metavar="UNIT_ID",
                        help="列出这口塘当前所有读数，供拟登记清单")
    return parser


def main(argv=None, *, service_factory=None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as error:
        return error.code if isinstance(error.code, int) and error.code else 2
    if not 60 <= args.interval_seconds <= 3600:
        print("间隔须在 60–3600 秒之间")
        return 2
    output_dir = args.output_dir
    if not output_dir.is_dir() or not os.access(output_dir, os.W_OK | os.X_OK):
        print("输出目录不存在或不可写")
        return 2
    company_id = str(args.company_id)
    company_name = args.company_name or os.getenv("HUAI_MARKET_COMPANY_NAME") or None
    try:
        if service_factory is None:
            from .runtime import build_farm_service

            service_factory = build_farm_service
        # 借用 evaluate 任务的“不装任何外呼”配置；不改 runtime.py 的任务名单
        service = service_factory(load_alert_provider_from_environment=False, task="evaluate")
        if service is None:
            print("农事未启用（HUAI_FARM_ENABLED 不是 true），导出未启动")
            return 1
        from . import task_scopes

        task_scopes.check(service)
        if args.candidates is not None:
            for item in candidates(service, company_id, str(args.candidates)):
                print(json.dumps(item, ensure_ascii=False, default=str))
            return 0
        if not args.execute:
            print("运行参数、数据库身份与输出目录检查通过；没有导出或写入任何文件")
            return 0
        if args.print:
            with tempfile.TemporaryDirectory(prefix="market-export-print-") as preview:
                result = export_once(service, company_id, Path(preview), company_name=company_name)
                if not result.get("processed"):
                    print("系统任务身份不可用，未导出")
                    return 1
                print((Path(preview) / "index.json").read_text(encoding="utf-8"))
            return 0
        if args.once:
            result = export_once(service, company_id, output_dir, company_name=company_name)
            if not result.get("processed"):
                print("系统任务身份不可用，本轮未导出，旧文件原样保留")
                return 1
            print(f"本轮导出完成：{result['ponds']} 口塘，{result['readings']} 项读数，"
                  f"{result['failed_series']} 项曲线沿用上一份")
            return 0
        from .runtime_tasks import _stop_signals

        with _stop_signals() as stopping:
            run_forever(service, company_id, output_dir, interval_seconds=args.interval_seconds,
                        stopping=stopping, company_name=company_name)
    except Exception:
        print("导出未启动或本轮失败；请核对运行配置、权限与输出目录，未输出私密错误内容")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
