"""保险公司查看接口：单塘档案扩充、读数、读数曲线、设备（第 2 期 Task 2）。经 insurer_api.Ctx 取身份、开查看事务。
地块（地块底座第 2 期 Task 6）：读数和曲线只给土壤四项（overview.FIELD_METRICS），设备按全部读数行分组，
档案多一个 crop（地块档案的作物），species 放作物名。

不借用 unit_profiles.detail / device_board.devices / FarmIotReader（替身下 403 或读不到，见第 2 期计划“查实的现状”2、3），
读数和曲线在替身事务里直接调 SQL：farm.iot_unit_telemetry（当前读数）、farm.koi_unit_telemetry（曲线），入口只靠 can_read_unit。
只返回白名单字段（Profile / Reading / Device）；采集配置（485 地址、配置版本、盒子编码等）一律不出。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

import psycopg
from fastapi import Request

from . import alert_settings, field_profiles
from .device_board import STATUS_LABELS, _data_status
from .overview import CONVERTED_NPK_METRICS, FIELD_METRICS
from .repository import fail

READING_KEYS = ("channel_key", "metric_code", "metric_name", "unit", "value_text", "observed_at", "probe_name")
LATEST_LIMIT = 200
# 曲线：24 小时 48 个点、7 天 84 个点
RANGES = {"24h": (timedelta(hours=24), 48), "7d": (timedelta(days=7), 84)}
UNAVAILABLE = {"available": False, "items": []}
log = logging.getLogger(__name__)


def qualified_reading(reading):
    """读数行 → (数值, 观测时间)；只收来源为空或 DEVICE、质量为空或 GOOD、值能转成有限数字、有采样时间的
    （与 alert_cases._series 同口径，兼顾 original 里的嵌套字段），否则 None。
    单塘读数、曲线和保险首页（insurer_home）共用这一份判断。"""
    original = reading.get("original") if isinstance(reading.get("original"), dict) else {}
    source = original.get("source_type", reading.get("source_type"))
    quality = original.get("quality", reading.get("quality"))
    if source not in (None, "DEVICE") or quality not in (None, "GOOD"):
        return None
    value = original.get("value_text", reading.get("value_text", reading.get("value")))
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not reading.get("observed_at") or not number.is_finite():
        return None
    return number, str(reading["observed_at"])


def reading_rows(tx, unit_id) -> list[dict]:
    """这口塘每一路的最新一条：Reading 的形状 + 内部用的 gateway_id、gateway_name（不直接返回给前端）。"""
    rows = tx.one(
        "SELECT farm.iot_unit_telemetry(%s,NULL::int,NULL::bigint,NULL::bigint,true,NULL::uuid,NULL::text,%s) AS rows",
        (unit_id, LATEST_LIMIT),
    )["rows"]
    metrics = alert_settings._metric_lookup()
    items = []
    for reading in rows if isinstance(rows, list) else []:
        parsed = qualified_reading(reading)
        if parsed is None or not reading.get("gateway_id") or reading.get("channel_id") is None:
            continue
        number, observed_at = parsed
        code = reading.get("metric_code")
        meta = metrics.get(code, {})
        items.append(
            {
                "channel_key": f"{reading['gateway_id']}~{reading['channel_id']}",
                "metric_code": code,
                "metric_name": meta.get("name") or reading.get("metric_name") or str(code),
                "unit": meta.get("unit") or reading.get("unit"),
                "value_text": alert_settings._num(number),
                "observed_at": observed_at,
                "probe_name": reading.get("point_name"),
                "gateway_id": str(reading["gateway_id"]),
                # 盒子没起名时 gateway_name 会回落成盒子编码（采集配置，不给保险公司看），这时当作没名字
                "gateway_name": None
                if reading.get("gateway_name") in (None, "", reading.get("gateway_code"))
                else reading["gateway_name"],
            }
        )
    return items


def unit_reading_rows(tx, unit_id) -> list[dict]:
    """给读数和曲线用：塘口原样；地块只留土壤四项（FIELD_METRICS），按 FIELD_METRICS 的顺序排
    （探头换算的氮磷钾等其它指标不出）。设备列表不经过这里，用 reading_rows 的全部行。"""
    rows = reading_rows(tx, unit_id)
    if tx.insurer_unit.get("unit_type") != "FIELD":
        return rows
    return sorted(
        (row for row in rows if row["metric_code"] in FIELD_METRICS),
        key=lambda row: FIELD_METRICS.index(row["metric_code"]),
    )


def _moment(value):
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def device_items(rows, now) -> list[dict]:
    """当前读数按盒子分组成 Device；状态口径同养殖公司设备页（device_board._data_status），按最近收到数据的时间算。
    盒子的 last_data_at 取它下面探头里最新的一个。从未上报过数据的探头不在 rows 里，也就不在列表里。"""
    devices, index = [], {}
    for row in rows:
        key = str(row["gateway_id"])
        if key not in index:
            index[key] = {"id": key, "name": row.get("gateway_name"), "probes": [], "last": None}
            devices.append(index[key])
        device = index[key]
        last = _moment(row["observed_at"])
        status = _data_status(True, last, now)
        device["probes"].append(
            {
                "name": row.get("probe_name"),
                "metric_name": row.get("metric_name"),
                "status": status,
                "status_label": STATUS_LABELS[status],
                "last_data_at": row["observed_at"],
            }
        )
        if device["last"] is None or last > device["last"][0]:
            device["last"] = (last, row["observed_at"])
    # 没起名的盒子按 gateway_id 排序编号“盒子N”，刷新后编号不互换
    unnamed = sorted(d["id"] for d in devices if not d["name"])
    for device in devices:
        if not device["name"]:
            device["name"] = f"盒子{unnamed.index(device['id']) + 1}"
    result = []
    for device in devices:
        last, text = device["last"]
        status = _data_status(True, last, now)
        result.append(
            {
                "name": device["name"],
                "status": status,
                "status_label": STATUS_LABELS[status],
                "last_data_at": text,
                "probes": device["probes"],
            }
        )
    return result


def _profile(tx, unit_id):
    # 经替身、范围和行级策略真实读一次单元
    row = tx.resource("unit", unit_id)
    seen = tx.insurer_unit
    species = tx.all(
        """SELECT DISTINCT b.species FROM farm.unit_cycles c
 JOIN farm.cycle_batch_links l ON l.organization_id=c.organization_id AND l.cycle_id=c.cycle_id AND l.valid_until IS NULL
 JOIN iot.production_batches b ON b.batch_id=l.batch_id
 WHERE c.organization_id=%s AND c.unit_id=%s AND c.state='OPEN' AND b.species IS NOT NULL
 ORDER BY b.species""",
        (tx.org, unit_id),
    )
    geometry = tx.one(
        """SELECT shape,coordinate_system FROM farm.unit_geometry_versions WHERE organization_id=%s AND unit_id=%s
 ORDER BY version DESC LIMIT 1""",
        (tx.org, unit_id),
    )
    field = row["unit_type"] == "FIELD"
    # 地块：作物取地块档案（上面 tx.resource 已核对这块地可见）；养殖品种放作物名，没填为 []
    crop = field_profiles.crop_of(tx, unit_id) if field else None
    profile = {
        "unit_id": row["unit_id"],
        "name": row["name"],
        "code": row["code"],
        "unit_type": row["unit_type"],
        "area_value": row["area_value"],
        "area_unit": row["area_unit"],
        "station": {"station_id": seen["station_id"], "name": seen["station_name"]},
        "organization": {"id": seen["organization_id"], "name": seen["organization_name"]},
        "categories": seen["categories"],
        "valid_until": seen["valid_until"],
        "status": row["status"],
        "species": ([crop["name"]] if crop else []) if field else [r["species"] for r in species],
        "geometry": {"shape": geometry["shape"], "coordinate_system": geometry["coordinate_system"]}
        if geometry
        else None,
    }
    if field:  # 塘口的档案不变（不多这个键）
        profile["crop"] = crop
    return profile


def _series_rows(tx, params):
    """曲线取数（照 market_export.read_chunk）。窗口内同一“盒子+通道”有多个来源身份（换探头、迁移）会报
    SCREEN_SOURCE_IDENTITY_REQUIRED、超行数报 SCREEN_POND_CHANNEL_LIMIT：照 alert_cases._telemetry_rows 在保存点里查，
    出错回滚保存点、返回空曲线（不 500、不污染本事务）；串行化失败和死锁照常抛出交给重试。"""
    try:
        with tx.connection.transaction():
            rows = tx.one("SELECT farm.koi_unit_telemetry(%s,%s,%s,%s,%s,%s,%s) AS rows", params)["rows"]
    except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
        raise
    except psycopg.Error as error:
        log.warning("insurer series: telemetry query failed (%s)", type(error).__name__)
        return []
    return rows if isinstance(rows, list) else []


def _series(tx, unit_id, channel_key, range_id):
    if range_id not in RANGES:
        fail("VALIDATION_FAILED", "曲线范围只能是 24h 或 7d", 422)
    # channel_key 必须是这口塘（这块地）当前读数里的某一路；地块只认土壤四项
    reading = next((r for r in unit_reading_rows(tx, unit_id) if r["channel_key"] == channel_key), None)
    if reading is None:
        fail()
    window, buckets = RANGES[range_id]
    until = datetime.now(UTC)
    since = until - window
    gateway_id, _, channel_id = channel_key.partition("~")
    rows = _series_rows(
        tx, (unit_id, reading["metric_code"], int(since.timestamp() * 1000), int(until.timestamp() * 1000),
             gateway_id, channel_id, buckets)
    )
    points = []
    for item in rows if isinstance(rows, list) else []:
        if item.get("metric_code") != reading["metric_code"]:
            continue
        parsed = qualified_reading(item)
        if parsed is not None:
            points.append({"t": parsed[1], "v": alert_settings._num(parsed[0])})
    return {"range": range_id, "points": sorted(points, key=lambda p: p["t"])}


def install(router, ctx):
    @router.get("/insurer/units/{unit_id}")
    def insurer_unit(request: Request, unit_id: UUID):
        return ctx.unit(request, unit_id, "PROFILE", lambda tx: _profile(tx, unit_id))

    @router.get("/insurer/units/{unit_id}/readings")
    def insurer_readings(request: Request, unit_id: UUID):
        def get(tx):
            if not ctx.supports(tx, "READINGS"):
                return dict(UNAVAILABLE)
            items = [{key: row[key] for key in READING_KEYS} for row in unit_reading_rows(tx, unit_id)]
            return {"available": True, "items": items}

        return ctx.unit(request, unit_id, "READINGS", get)

    @router.get("/insurer/units/{unit_id}/readings/series")
    def insurer_series(request: Request, unit_id: UUID, channel_key: str = "", range: str = "24h"):  # noqa: A002
        def get(tx):
            if not ctx.supports(tx, "READINGS"):
                fail()
            return _series(tx, unit_id, channel_key, range)

        return ctx.unit(request, unit_id, "READINGS", get)

    @router.get("/insurer/units/{unit_id}/devices")
    def insurer_devices(request: Request, unit_id: UUID):
        def get(tx):
            if not ctx.supports(tx, "DEVICES"):
                return dict(UNAVAILABLE)
            # 地块用全部读数行分组（基地气象站盒子装在这块地上时也算它的设备），只去掉探头换算的氮磷钾
            rows = reading_rows(tx, unit_id)
            if tx.insurer_unit.get("unit_type") == "FIELD":
                rows = [row for row in rows if row["metric_code"] not in CONVERTED_NPK_METRICS]
            return {"available": True, "items": device_items(rows, datetime.now(UTC))}

        return ctx.unit(request, unit_id, "DEVICES", get)
