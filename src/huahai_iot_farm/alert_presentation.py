"""位置按接收者完整塘权限决定；只读演练从不进入正式事件或发件箱。"""

from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5


def authorized_units(tx):
    tx.require("iot.alerts.read")
    scope, params = tx.scope_sql("unit", "u")
    return tx.all(
        "SELECT u.unit_id,u.station_id,u.code,u.name,u.status,s.name AS base_name "
        "FROM farm.production_units u JOIN iot.stations s USING(organization_id,station_id) "
        f"WHERE u.organization_id=%s AND ({scope}) ORDER BY u.station_id,u.code,u.unit_id",
        (tx.org, *params),
    )


def present(tx, value):
    units = authorized_units(tx)
    bases = {str(row["station_id"]): row["base_name"] for row in units}
    single = len(bases) == 1
    items = []
    for row in value.get("items", []):
        item = {**row, "show_base_name": not single, "location_label": location_label(row, not single)}
        if row.get("evidence", {}).get("history_only") is True:
            label = row.get("type_label") or "预警"
            item["type_label"] = label if label.startswith("仅历史 · ") else "仅历史 · " + label
        items.append(item)
    return {
        **value,
        "location_context": {
            "single_base": single,
            "base_count": len(bases),
            "base_name": next(iter(bases.values())) if single else None,
        },
        "items": items,
    }


def location_label(event, show_base_name):
    if event.get("unit_type") == "FIELD":
        # 地块不叫“号塘”：有编号写“编号 地块名”，否则只写地块名
        code, name = event.get("pond_code"), event.get("pond_name")
        pond = " ".join(str(part) for part in (code, name) if part) or "未命名地块"
        return (str(event.get("base_name") or "基地待核对") + " · " if show_base_name else "") + pond
    pond = str(event.get("pond_code") or event.get("pond_name") or "未编号塘")
    if event.get("pond_code"):
        pond += "号塘"
    return (str(event.get("base_name") or "基地待核对") + " · " if show_base_name else "") + pond


def demo(tx):
    units = [row for row in authorized_units(tx) if row["status"] == "ACTIVE"][:3]
    now = datetime.now(UTC)
    rows = [
        {
            "alert_id": str(uuid5(NAMESPACE_URL, f"pathogen-demo:{tx.org}:{row['unit_id']}")),
            "organization_id": str(tx.org),
            "unit_id": str(row["unit_id"]),
            "station_id": str(row["station_id"]),
            "base_name": row["base_name"],
            "pond_code": row["code"] or "",
            "pond_name": row["name"],
            "alert_type": "PATHOGEN_RISK",
            "type_label": "病毒风险演练",
            "metric_label": "病害",
            "severity": "WARNING",
            "status": "ACTIVE",
            "value": None,
            "unit": "",
            "threshold_text": "演练情景，无现场病原检测",
            "triggered_at": now,
            "observed_at": None,
            "source_type": "TEST_GENERATOR",
            "test_only": True,
            "notification_generation": 1,
            "muted": False,
            "message": "合成病害风险情景，不代表该塘检测到病毒。",
            "evidence": {"mode": "DEMO_ONLY"},
        }
        for row in units
    ]
    return present(
        tx,
        {
            "items": rows,
            "has_more": False,
            "mode": "DEMO_ONLY",
            "health": {
                "evaluation_state": "NOT_STARTED",
                "last_evaluated_at": None,
                "monitored_units": 0,
                "units_without_sensors": 0,
                "stale_units": 0,
                "rule_count": 0,
            },
            "policy": {"writes_formal_events": False, "sends_wechat": False, "diagnosis": False},
        },
    )
