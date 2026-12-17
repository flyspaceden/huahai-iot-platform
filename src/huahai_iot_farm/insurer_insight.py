"""保险公司查看接口：AI 分析与增氧建议、天气（第 2 期 Task 4）。经 insurer_api.Ctx 取身份、开查看事务。

只返回计划“接口”一节列出的字段（Analysis / Advice / Weather），不转发内部读取的原始结果。"""

import logging
from datetime import UTC, datetime
from uuid import UUID

import psycopg
from fastapi import Request

from . import alert_weather, water_analysis, weather, weather_observed
from .repository import FarmError

ANALYSIS_KEYS = ("status", "level", "analyzed_at", "conclusion", "advice", "limitation", "items")
INPUT_KEYS = ("label", "value_text", "observed_at")
ADVICE_KEYS = ("title", "content", "severity", "generated_at", "valid_until")
ADVICE_LIMIT = 20
CURRENT_KEYS = ("state", "reason_code", "location_basis", "provider", "current", "received_at")
FORECAST_KEYS = ("state", "issued_at", "valid_from", "valid_until", "items")
LOCATION_BASES = {"BASE_LOCATION", "REGIONAL_REFERENCE"}
# 气象站实测读出错：照样算配了气象站，给空列表和 error，天气预报不受影响
OBSERVED_ERROR = {"configured": True, "items": [], "error": True}
log = logging.getLogger(__name__)


def _moment(value):
    """advice 的时间来自 jsonb（字符串）；无法识别返回 None。"""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _analysis(found, with_inputs):
    if not found:
        return None
    result = {key: found.get(key) for key in ANALYSIS_KEYS}
    result["items"] = found.get("items") or []
    result["inputs"] = (
        [{key: item.get(key) for key in INPUT_KEYS} for item in found.get("inputs") or []]
        if with_inputs else None
    )
    return result


def _advice(tx, unit_id):
    rows = tx.one("SELECT farm.iot_unit_advice(%s::uuid) AS advice", (unit_id,))["advice"] or []
    now = datetime.now(UTC)
    live = []
    for row in rows:
        until = row.get("valid_until")
        if until is not None and ((moment := _moment(until)) is None or moment <= now):
            continue
        live.append(row)
    oldest = datetime.min.replace(tzinfo=UTC)
    live.sort(key=lambda row: _moment(row.get("generated_at")) or oldest, reverse=True)
    return [{key: row.get(key) for key in ADVICE_KEYS} for row in live[:ADVICE_LIMIT]]


def ai(ctx, tx):
    if not ctx.supports(tx, "AI"):
        return {"available": False, "analysis": None, "advice": []}
    unit_id = str(tx.insurer_unit["unit_id"])
    with_inputs = "READINGS" in (tx.insurer_unit.get("categories") or [])
    found = water_analysis.read_unit(tx, unit_id)["water_analysis"]
    return {"available": True, "analysis": _analysis(found, with_inputs), "advice": _advice(tx, unit_id)}


def _current(value, proof):
    current = {key: value.get(key) for key in CURRENT_KEYS}
    if current["location_basis"] not in LOCATION_BASES:
        # 小程序 weatherView 要求一定有位置依据；weather.current 各状态都会给，这里只是兜底
        current["location_basis"] = weather.position_metadata(proof)["location_basis"]
    return current


def _forecast(tx, station_id):
    try:
        found = alert_weather.forecast(tx, station_id, 24)
    except FarmError:
        return None
    return {key: found.get(key) for key in FORECAST_KEYS}


def _observed(tx, station_id):
    """基地气象站实测固定七项（weather_observed.read，不带公司侧多出的二氧化碳）。
    在保存点里读，出错回滚保存点、返回 OBSERVED_ERROR，不污染本事务；串行化失败和死锁照常抛出交给重试。"""
    try:
        with tx.connection.transaction():
            return weather_observed.read(tx, station_id)
    except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
        raise
    except (FarmError, psycopg.Error) as error:
        log.warning("insurer weather: observed read failed (%s)", type(error).__name__)
        return dict(OBSERVED_ERROR)


def install(router, ctx):
    @router.get("/insurer/units/{unit_id}/ai")
    def insurer_unit_ai(request: Request, unit_id: UUID):
        return ctx.unit(request, unit_id, "AI", lambda tx: ai(ctx, tx), also=("READINGS",))

    @router.get("/insurer/units/{unit_id}/weather")
    def insurer_unit_weather(request: Request, unit_id: UUID):
        seen = {}

        def first(tx):
            station_id = tx.insurer_unit["station_id"]
            seen["station"] = weather.target(tx, station_id)
            seen["forecast"] = _forecast(tx, station_id)
            seen["observed"] = _observed(tx, station_id)
            return {}

        ctx.unit(request, unit_id, "WEATHER", first)
        # 事务外调腾讯天气（同 api.py 基地天气路由）
        station = seen["station"]
        service = ctx.service
        proof = service.weather_coordinate_proof(station) if service.weather_coordinate_proof else None
        value = weather.current(station, service.weather_provider, proof)
        payload = {
            "station_name": station["name"],
            "current": _current(value, proof),
            "forecast": seen["forecast"],
            "observed": seen["observed"],
        }
        # 再开一次查看事务确认授权仍在；不在就 404，不返回已取到的天气
        return ctx.unit(request, unit_id, "WEATHER", lambda tx: payload)
