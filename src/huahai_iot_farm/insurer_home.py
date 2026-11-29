"""保险公司查看接口：保险首页（第 2 期 Task 7）。经 insurer_api.Ctx 取身份、开查看事务。

GET /insurer/home：此刻能看的单元按公司、基地分组（沿用 insurer_visible_units 的顺序），每口塘给
- status：开了“预警”且有未结束的水质预警 → ALERTING；否则开了“设备状态”且离线 → OFFLINE；否则 null；
- offline：开了“设备状态”的塘口按离线口径给真假（最新一条读数超过 device_board.OFFLINE_AFTER；
  一条合格读数都没有的塘给 false，不算离线；读数口径见 _number），其余 null；
  同时预警和离线时 status 是 ALERTING、offline 仍为真；
- readings：开了“读数”的塘口给溶解氧、水温、pH 三项最新读数（没有的那项不出现），其余 null。
只对塘口查读数、设备、预警。不是保险人员 404；是保险人员但没有生效授权 → 空分组、全 0。"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from fastapi import Request

from . import alert_settings, device_board, market_export

MAIN_METRICS = (41206, 41201, 41202)  # 溶解氧、水温、pH，按这个顺序
UNIT_FIELDS = ("unit_id", "name", "code", "unit_type", "categories", "valid_until")


def _when(value):
    if value is None:
        return None
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _ponds(units):
    return [str(u["unit_id"]) for u in units if u.get("unit_type") == "POND"]


def _number(row):
    """读数行 → 数值；只收来源为空或 DEVICE、质量为空或 GOOD、值能转成有限数字、有采样时间的
    （与单塘读数接口 insurer_monitor._number 同口径，兼顾 original 里的嵌套字段），否则 None。"""
    original = row.get("original") if isinstance(row.get("original"), dict) else {}
    source = original.get("source_type", row.get("source_type"))
    quality = original.get("quality", row.get("quality"))
    if source not in (None, "DEVICE") or quality not in (None, "GOOD"):
        return None
    value = original.get("value_text", row.get("value_text", row.get("value")))
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not row.get("observed_at") or not number.is_finite():
        return None
    return number


def _latest_by_unit(rows):
    """{unit_id: {metric_code: 最新那条合格读数}}；不合格的（见 _number）一律不算，首页读数和离线判断共用。"""
    latest: dict[str, dict[int, dict]] = {}
    for row in rows:
        number = _number(row)
        if number is None:
            continue
        at = _when(row.get("observed_at"))
        per_unit = latest.setdefault(str(row.get("unit_id")), {})
        code = int(row["metric_code"])
        if code not in per_unit or at > per_unit[code]["_at"]:
            per_unit[code] = {**row, "_at": at, "_number": number}
    return latest


def _readings(tx, units):
    """READINGS 事务：{unit_id: 三项主要读数}。"""
    ponds = _ponds(units)
    if not ponds:
        return {}
    known = alert_settings._metric_lookup()
    found = _latest_by_unit(market_export.read_latest(tx, ponds, list(MAIN_METRICS)))
    return {
        unit: [
            {
                "metric_code": code,
                "metric_name": known.get(code, {}).get("name") or str(code),
                "value_text": alert_settings._num(found[unit][code]["_number"]),
                "unit": found[unit][code].get("unit") or known.get(code, {}).get("unit"),
            }
            for code in MAIN_METRICS
            if code in found.get(unit, {})
        ]
        for unit in ponds
    }


def _last_data(tx, units):
    """DEVICES 事务：{unit_id: 最新一条读数的时间（ISO 字符串，结果要过 filter_response）| None}。"""
    ponds = _ponds(units)
    if not ponds:
        return {}
    found = _latest_by_unit(market_export.read_latest(tx, ponds, list(alert_settings._metric_lookup())))
    latest = {unit: max((r["_at"] for r in found.get(unit, {}).values()), default=None) for unit in ponds}
    return {unit: at.isoformat() if at else None for unit, at in latest.items()}


def _open_alerts(tx, units):
    """ALERTS 事务：{unit_id: 未结束的水质预警数}。"""
    ponds = _ponds(units)
    if not ponds:
        return {}
    rows = tx.all(
        "SELECT unit_id, count(*) AS total FROM farm.alerts "
        "WHERE organization_id=%s AND kind='WATER' AND condition='ACTIVE' AND unit_id = ANY(%s::uuid[]) "
        "GROUP BY unit_id",
        (tx.org, [u for u in ponds if u in set(tx.insurer_units)]),
    )
    return {str(r["unit_id"]): int(r["total"]) for r in rows}


def _merge(parts):
    merged: dict = {}
    for part in parts:
        merged.update(part or {})
    return merged


def install(router, ctx):
    @router.get("/insurer/home")
    def insurer_home(request: Request):
        _actor, insurer, visible = ctx.who(request)
        readings = last_data = alerts = {}
        if visible:
            readings = _merge(ctx.companies(request, "READINGS", _readings))
            last_data = _merge(ctx.companies(request, "DEVICES", _last_data))
            alerts = _merge(ctx.companies(request, "ALERTS", _open_alerts))
        now = datetime.now(UTC)
        stats = {"units": len(visible), "alerting": 0, "offline": 0}
        groups, index = [], {}
        for unit in visible:
            unit_id = str(unit["unit_id"])
            opened = unit.get("categories") or []
            pond = unit.get("unit_type") == "POND"
            alerting = pond and "ALERTS" in opened and alerts.get(unit_id, 0) > 0
            offline = None
            if pond and "DEVICES" in opened:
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
                    "readings": readings.get(unit_id, []) if pond and "READINGS" in opened else None,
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
