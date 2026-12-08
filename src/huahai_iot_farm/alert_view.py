"""大屏/总览读取新预警（farm.alerts）的只读视图，保持旧“预警中心”行的字段形状。

旧 pond_alerts.center 读冻结的旧事件表；这里读新预警，供大屏列表、塘详情、严重预警使用。
只读、不触发评价、不发通知。
"""

from datetime import UTC, datetime

from . import alert_cases, alert_engine, alert_settings
from .repository import fail

DEVICE_TITLE = "设备离线"
TYPE_LABELS = {"WATER": "水质预警", "DEVICE": DEVICE_TITLE}
# 四期：地块的“水质类”预警是土壤预警；基地天气预警按灾害取标题（列表、提醒、报告共用 type_label）
SOIL_TITLE = "土壤预警"
HAZARD_LABELS = {"RAIN": "暴雨预警", "WIND": "大风预警", "HEAT": "高温预警", "COLD": "低温预警"}


def type_label(kind: str, unit_type: str | None, hazard: str | None) -> str:
    """预警标题：塘口“水质预警”、地块“土壤预警”、天气“暴雨 / 大风 / 高温 / 低温预警”、设备“设备离线”。"""
    if kind == "WEATHER":
        return HAZARD_LABELS.get(hazard or "", "天气预警")
    if kind == "WATER" and unit_type == "FIELD":
        return SOIL_TITLE
    return TYPE_LABELS[kind]


def shown_unit(unit) -> str:
    """提醒文字里跟在数值后面的单位：pH 这类登记为“—”的不写。"""
    unit = (unit or "").strip()
    return "" if unit in alert_engine.NO_UNIT else unit


def with_base(base, core: str, limit: int = 20) -> str:
    """天气预警提醒标题：“基地名 灾害标题”。总长超过 limit 字时先截基地名
    （末尾加“…”），灾害标题始终完整；放不下基地名就只写灾害标题。"""
    base = (base or "").strip()
    if not base:
        return core
    room = limit - len(core) - 1
    if len(base) <= room:
        return f"{base} {core}"
    if room >= 2:
        return f"{base[: room - 1]}… {core}"
    return core


def row_view(row, metrics):
    """一条 farm.alerts 行 → 旧预警中心行形状（大屏字段）+ 新字段 kind / handling。"""
    device = row["kind"] == "DEVICE"
    meta = metrics.get(row["metric_code"], {})
    name = DEVICE_TITLE if device else (meta.get("name") or str(row["metric_code"]))
    return {
        "alert_id": row["alert_id"],
        "event_id": row["alert_id"],
        "organization_id": row["organization_id"],
        "unit_id": row["unit_id"],
        "station_id": row.get("station_id") or row.get("unit_station_id"),
        "base_name": row.get("base_name"),
        "pond_code": row.get("pond_code"),
        "pond_name": row.get("pond_name"),
        # 单元类型（POND / FIELD / 天气预警为 null）：位置文字据此区分塘口和地块
        "unit_type": row.get("unit_type"),
        "alert_type": row["kind"],
        "kind": row["kind"],
        "type_label": type_label(row["kind"], row.get("unit_type"), row.get("hazard")),
        "metric_code": row["metric_code"],
        "metric_label": name,
        "severity": row["severity"],
        "status": "ACTIVE" if row["condition"] == "ACTIVE" else row["condition"],
        "handling": row["handling"],
        # 与管理端预警列表同一取值集合（OPEN/CLAIMED/HANDLED/AUTO_RECOVERED/RECOVERED/CLOSED），不含处理人与备注
        "display_state": alert_cases.display_state(row),
        "value": alert_settings._num(row["last_value"]),
        "unit": None if device else meta.get("unit"),
        "threshold_text": row["threshold_text"],
        "title": name if device else name + ("严重预警" if row["severity"] == "CRITICAL" else "预警"),
        "message": row["threshold_text"],
        "triggered_at": row["opened_at"],
        "observed_at": None,
        "recovered_at": row["recovered_at"],
        "notification_generation": 0,
        "muted": False,
        "test_only": False,
        "source_type": "ALERT_ENGINE",
        "read_only": True,
    }


STALE_FACTOR = 3  # 超过 3 倍评价间隔没有心跳即视为停摆


def evaluator_state(tx, now=None):
    """评价器是否在跑：看本公司最近一次成功评价的心跳（RUNNING / STALE / NOT_STARTED）。"""
    now = now or datetime.now(UTC)
    rows = tx.all(
        "SELECT last_evaluated_at,interval_seconds FROM farm.alert_evaluator_heartbeat "
        "WHERE organization_id=%s",
        (tx.org,),
    )
    if not rows:
        return {"state": "NOT_STARTED", "last_evaluated_at": None, "interval_seconds": None}
    beat = rows[0]
    limit = STALE_FACTOR * (beat["interval_seconds"] or 30)
    fresh = (now - beat["last_evaluated_at"]).total_seconds() <= limit
    return {
        "state": "RUNNING" if fresh else "STALE",
        "last_evaluated_at": beat["last_evaluated_at"],
        "interval_seconds": beat["interval_seconds"],
    }


def center(
    tx,
    *,
    unit_id=None,
    station_id=None,
    status="ACTIVE",
    now=None,
    limit=200,
    exclude_unit_id=None,
    severity=None,
):
    tx.require("iot.alerts.read")
    if (
        status not in {"ACTIVE", "ALL"}
        or not isinstance(limit, int)
        or isinstance(limit, bool)
        or not 1 <= limit <= 200
        or severity not in {None, "WARNING", "CRITICAL"}
    ):
        fail("VALIDATION_FAILED", "预警筛选参数无效", 422)
    if unit_id:
        tx.resource("unit", unit_id)
    scope, params = tx.scope_sql("unit", "u")
    authorized = tx.all(
        f"""SELECT u.unit_id,u.station_id,u.status,s.status AS station_status
 FROM farm.production_units u JOIN iot.stations s USING(organization_id,station_id)
 WHERE u.organization_id=%s AND ({scope}) AND (%s::uuid IS NULL OR u.unit_id=%s)
 AND (%s::uuid IS NULL OR u.station_id=%s)""",
        [tx.org, *params, unit_id, unit_id, station_id, station_id],
    )
    if station_id and not authorized:
        fail()
    ids = [r["unit_id"] for r in authorized]
    live = [r["unit_id"] for r in authorized if r["status"] == "ACTIVE" and r["station_status"] == "ACTIVE"]
    found = tx.all(
        """SELECT a.*,u.station_id AS unit_station_id,st.name AS base_name,
 u.code AS pond_code,u.name AS pond_name,u.unit_type
 FROM farm.alerts a
 JOIN farm.production_units u ON u.organization_id=a.organization_id AND u.unit_id=a.unit_id
 LEFT JOIN iot.stations st ON st.organization_id=a.organization_id AND st.station_id=u.station_id
 WHERE a.organization_id=%s AND a.unit_id=ANY(%s::uuid[]) AND (%s='ALL' OR a.condition='ACTIVE')
 AND (%s::uuid IS NULL OR a.unit_id<>%s) AND (%s::text IS NULL OR a.severity=%s)
 ORDER BY CASE a.severity WHEN 'CRITICAL' THEN 0 ELSE 1 END,a.opened_at DESC,a.alert_id DESC LIMIT %s""",
        (tx.org, ids, status, exclude_unit_id, exclude_unit_id, severity, severity, limit + 1),
    )
    metrics = alert_settings._metric_lookup()
    items = [row_view(row, metrics) for row in found[:limit]]
    now = now or datetime.now(UTC)
    enabled = tx.all(
        """SELECT unit_id,count(*)::int AS n FROM farm.alert_items
 WHERE organization_id=%s AND unit_id=ANY(%s::uuid[]) AND enabled GROUP BY unit_id""",
        (tx.org, live),
    )
    beat = evaluator_state(tx, now)
    state = "NO_SCOPE" if not authorized else beat["state"] if enabled else "NOT_STARTED"
    return {
        "items": items,
        "has_more": len(found) > limit,
        "next_cursor": None,
        "health": {
            "authorized_unit_count": len(ids),
            "evaluation_state": state,
            "last_evaluated_at": beat["last_evaluated_at"] if enabled else None,
            "monitored_units": len(enabled),
            "units_without_sensors": 0,
            "unknown_sensor_units": 0,
            "unconfigured_units": len(live) - len(enabled),
            "stale_units": 0,
            "rule_count": sum(r["n"] for r in enabled),
            "started_rule_count": sum(r["n"] for r in enabled),
            "pending_rule_count": 0,
            "unknown_rule_count": 0,
            "standard_incomplete_units": 0,
            "standard_conflict_units": 0,
        },
        "as_of": now,
        "policy": {
            "page_read_triggers_evaluation": False,
            "notification_receipt_is_user_read": False,
            "diagnosis": False,
        },
    }
