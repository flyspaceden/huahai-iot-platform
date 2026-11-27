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


def reading_value(row: dict | None, unit: str, now: datetime) -> tuple[float | None, str | None]:
    if not row:
        return None, None
    if row.get("unit") != unit:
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


def build_index(registry: dict, latest: list[dict], now: datetime, company_name: str | None = None) -> dict:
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
            out_ponds.append({
                "code": _code(pond.get("code"), POND_CODE, "塘代号"),
                "name": _text(pond.get("name"), 1, 60, "塘名称"),
                "area_value": _area(pond.get("area_value")),
                "area_unit": _text(pond.get("area_unit"), 0, 10, "面积单位"),
                "readings": out_readings,
            })
        out_bases.append({
            "code": _code(base.get("code"), BASE_CODE, "基地代号"),
            "name": _text(base.get("name"), 1, 60, "基地名称"),
            "province": _text(base.get("province"), 0, 30, "省份"),
            "city": _text(base.get("city"), 0, 30, "城市"),
            "district": _text(base.get("district"), 0, 30, "区县"),
            "address": _text(base.get("address"), 0, 120, "地址"),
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


def write_json(directory: Path, name: str, payload: dict) -> None:
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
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


def remove_unlisted(directory: Path, codes: set[str]) -> list[str]:
    keep = {f"pond-{code}.json" for code in codes}
    removed = []
    for path in sorted(Path(directory).iterdir()):
        if POND_FILE.fullmatch(path.name) and path.name not in keep:
            path.unlink()
            removed.append(path.name)
    return removed
