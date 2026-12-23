"""保险公司查看接口：保险首页（第 2 期 Task 7）。经 insurer_api.Ctx 取身份、开查看事务。

GET /insurer/home：此刻能看的单元按公司、基地分组（沿用 insurer_visible_units 的顺序），每口塘给
- status：开了“预警”且有未结束的水质预警 → ALERTING；否则开了“设备状态”且离线 → OFFLINE；否则 null；
- offline：开了“设备状态”的塘口按离线口径给真假（最新一条读数超过 device_board.OFFLINE_AFTER；
  一条合格读数都没有的塘给 false，不算离线；读数口径见 insurer_monitor.qualified_reading），其余 null；
  同时预警和离线时 status 是 ALERTING、offline 仍为真；
- readings：开了“读数”的塘口给溶解氧、水温、pH 三项最新读数（没有的那项不出现），其余 null。
地块（地块底座第 2 期 Task 6）：读数给土壤四项（overview.FIELD_METRICS，同样没有的那项不出现），
开了“设备状态”时 offline 同塘口口径给真假；地块没有预警，status 不会是 ALERTING，预警数只算塘口。
只对塘口和地块查读数、设备，只对塘口查预警。不是保险人员 404；是保险人员但没有生效授权 → 空分组、全 0。
has_cameras（大屏看相机照片 Task 5）：开了“摄像头照片”（CAMERA，只有地块）且有在用视角 → true，其余 false；
每家公司一个事务、一次查完这家公司开了 CAMERA 的全部地块。"""

from __future__ import annotations

from datetime import UTC, datetime

import psycopg
from fastapi import Request

from . import alert_settings, camera_reads, device_board, market_export
from .insurer_monitor import qualified_reading
from .overview import CONVERTED_NPK_METRICS, FIELD_METRICS

MAIN_METRICS = (41206, 41201, 41202)  # 溶解氧、水温、pH，按这个顺序
UNIT_FIELDS = ("unit_id", "name", "code", "unit_type", "categories", "valid_until")


def _when(value):
    if value is None:
        return None
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _ponds(units):
    return [str(u["unit_id"]) for u in units if u.get("unit_type") == "POND"]


def _fields(units):
    return [str(u["unit_id"]) for u in units if u.get("unit_type") == "FIELD"]


def _latest_by_unit(rows):
    """{unit_id: {metric_code: 最新那条合格读数}}；首页读数和离线判断共用。
    不合格的（见 insurer_monitor.qualified_reading）一律不算。"""
    latest: dict[str, dict[int, dict]] = {}
    for row in rows:
        parsed = qualified_reading(row)
        if parsed is None:
            continue
        number = parsed[0]
        at = _when(row.get("observed_at"))
        per_unit = latest.setdefault(str(row.get("unit_id")), {})
        code = int(row["metric_code"])
        if code not in per_unit or at > per_unit[code]["_at"]:
            per_unit[code] = {**row, "_at": at, "_number": number}
    return latest


def _readings(tx, units):
    """READINGS 事务：{unit_id: 主要读数}；塘口三项水质，地块土壤四项，塘口和地块一起查。"""
    known = alert_settings._metric_lookup()
    wanted = {**dict.fromkeys(_ponds(units), MAIN_METRICS), **dict.fromkeys(_fields(units), FIELD_METRICS)}
    codes = {code for metrics in wanted.values() for code in metrics}
    found = _latest_by_unit(market_export.read_latest(tx, list(wanted), list(codes)))
    return {
        unit: [
            {
                "metric_code": code,
                "metric_name": known.get(code, {}).get("name") or str(code),
                "value_text": alert_settings._num(found[unit][code]["_number"]),
                "unit": found[unit][code].get("unit") or known.get(code, {}).get("unit"),
            }
            for code in metrics
            if code in found.get(unit, {})
        ]
        for unit, metrics in wanted.items()
    }


def _all_metrics(tx, unit_ids):
    """这些单元全部已登记指标的最新读数，一次查完。没执行过迁移 155 的库不许一次查这么多，
    会整次拒绝：退回分批查，结果一样，只是慢。"""
    codes = list(alert_settings._metric_lookup())
    try:
        with tx.connection.transaction():
            return market_export.read_latest(tx, unit_ids, codes, market_export.OVERVIEW_METRIC_LIMIT_155)
    except psycopg.errors.RaiseException:
        return market_export.read_latest(tx, unit_ids, codes)


def _last_data(tx, units):
    """DEVICES 事务：{unit_id: 最新一条读数的时间（ISO 字符串，结果要过 filter_response）| None}。
    塘口：全部已登记指标里最新的一条合格读数；地块同样，只是不计探头换算的氮磷钾。"""
    ponds, fields = _ponds(units), _fields(units)
    if not ponds and not fields:
        return {}
    found = _latest_by_unit(
        row
        for row in _all_metrics(tx, ponds + fields)
        if int(row["metric_code"]) not in CONVERTED_NPK_METRICS or str(row.get("unit_id")) not in fields
    )
    latest = {
        unit: max((r["_at"] for r in found.get(unit, {}).values()), default=None) for unit in ponds + fields
    }
    return {unit: at.isoformat() if at else None for unit, at in latest.items()}


def _open_alerts(tx, units):
    """ALERTS 事务：{unit_id: 未结束的水质类预警数}（塘口水质、地块土壤；
    基地天气预警不挂单元，不算进单元状态）。"""
    units = _ponds(units) + _fields(units)  # 塘口和地块
    if not units:
        return {}
    rows = tx.all(
        "SELECT unit_id, count(*) AS total FROM farm.alerts "
        "WHERE organization_id=%s AND kind='WATER' AND condition='ACTIVE' AND unit_id = ANY(%s::uuid[]) "
        "GROUP BY unit_id",
        (tx.org, [u for u in units if u in set(tx.insurer_units)]),
    )
    return {str(r["unit_id"]): int(r["total"]) for r in rows}


def _cameras(tx, units):
    """CAMERA 事务：{unit_id: True}，只含有在用视角的地块（camera_reads.has_cameras 一次查完）。"""
    return {unit: True for unit in camera_reads.has_cameras(tx, _fields(units))}


def _merge(parts):
    merged: dict = {}
    for part in parts:
        merged.update(part or {})
    return merged


def install(router, ctx):
    @router.get("/insurer/home")
    def insurer_home(request: Request):
        _actor, insurer, visible = ctx.who(request)
        readings = last_data = alerts = cameras = {}
        if visible:
            readings = _merge(ctx.companies(request, "READINGS", _readings))
            last_data = _merge(ctx.companies(request, "DEVICES", _last_data))
            alerts = _merge(ctx.companies(request, "ALERTS", _open_alerts))
            if any("CAMERA" in (u.get("categories") or []) for u in visible):
                cameras = _merge(ctx.companies(request, "CAMERA", _cameras))
        now = datetime.now(UTC)
        stats = {"units": len(visible), "alerting": 0, "offline": 0}
        groups, index = [], {}
        for unit in visible:
            unit_id = str(unit["unit_id"])
            opened = unit.get("categories") or []
            monitored = unit.get("unit_type") in ("POND", "FIELD")
            # 预警算塘口和地块（地块第 4 期起有土壤预警）
            alerting = monitored and "ALERTS" in opened and alerts.get(unit_id, 0) > 0
            offline = None
            if monitored and "DEVICES" in opened:
                last = _when(last_data.get(unit_id))
                offline = last is not None and now - last > device_board.OFFLINE_AFTER
            stats["alerting"] += int(bool(alerting))
            stats["offline"] += int(bool(offline))
            key = (str(unit["organization_id"]), str(unit["station_id"]))
            if key not in index:
                index[key] = {
                    "organization": {"id": unit["organization_id"], "name": unit["organization_name"]},
                    "station": {"station_id": unit["station_id"], "name": unit["station_name"]},
                    "units": [],
                }
                groups.append(index[key])
            index[key]["units"].append(
                {
                    **{name: unit[name] for name in UNIT_FIELDS},
                    "status": "ALERTING" if alerting else "OFFLINE" if offline else None,
                    "offline": offline,
                    "readings": readings.get(unit_id, []) if monitored and "READINGS" in opened else None,
                    "has_cameras": "CAMERA" in opened and cameras.get(unit_id, False),
                }
            )
        return ctx.result(
            request,
            {
                "insurer": {"insurer_id": insurer["insurer_id"], "name": insurer["name"]},
                "stats": stats,
                "groups": groups,
            },
        )
