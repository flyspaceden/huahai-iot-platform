"""大屏只读塘口预警：已发布基地范围与当前农事塘权限求交，不创建账号/切公司。"""

from datetime import UTC, datetime

from huahai_iot_farm import alert_presentation, alert_view
from huahai_iot_farm.repository import FarmError, fail, serializable


def read(service, user, stations, *, unit_id=None):
    empty_health = {
        "evaluation_state": "NOT_STARTED",
        "last_evaluated_at": None,
        "monitored_units": 0,
        "units_without_sensors": 0,
        "stale_units": 0,
        "rule_count": 0,
        "unknown_sensor_units": None,
        "unconfigured_units": None,
        "standard_incomplete_units": None,
        "standard_conflict_units": None,
    }
    linked = service.repository.linked_actor(user.user_id)
    by_company = {}
    for station in stations:
        by_company.setdefault(str(station.organization_id), []).append(str(station.station_id))
    values, health, contexts, more = [], [], [], False
    for organization_id, station_ids in by_company.items():
        # 大屏读取事务；没有业务身份的（办公室大屏幕账号）由库按电脑会话核对，不是大屏幕账号就拒绝
        actor = {
            "user_id": linked["user_id"] if linked else None,
            "organization_id": organization_id,
            "admin_user_id": user.user_id,
            "iam_stations": station_ids,
            **({"screen_surface": True} if linked else {"screen_account": True}),
        }
        try:
            result = service.run(
                actor,
                organization_id,
                lambda tx: alert_presentation.present(tx, alert_view.center(tx, unit_id=unit_id, status="ACTIVE")),
            )
        except FarmError as exc:
            if exc.status in {401, 403, 404}:
                continue
            raise
        values.extend(result.get("items", []))
        contexts.append(result["location_context"])
        health.append({"organization_id": organization_id, **result.get("health", {})})
        more = more or result.get("has_more", False)
    if unit_id is not None and not health:
        fail()
    if not linked and not health:
        return {"items": [], "health": {**empty_health, "label": "未关联塘口预警权限"}, "has_more": False}
    values.sort(key=lambda row: str(row.get("triggered_at", "")), reverse=True)
    values.sort(key=lambda row: row.get("severity") != "CRITICAL")
    if sum(row.get("base_count", 0) for row in contexts) > 1:
        values = [
            {**row, "show_base_name": True, "location_label": alert_presentation.location_label(row, True)}
            for row in values
        ]
    result_health = dict(empty_health)
    if health:
        result_health["evaluation_state"] = (
            "RUNNING"
            if all(row.get("evaluation_state") == "RUNNING" for row in health)
            else "STALE"
            if any(row.get("evaluation_state") != "NOT_STARTED" for row in health)
            else "NOT_STARTED"
        )
        times = [row["last_evaluated_at"] for row in health if row.get("last_evaluated_at")]
        result_health["last_evaluated_at"] = min(times) if times else None
        for key in (
            "monitored_units",
            "units_without_sensors",
            "stale_units",
            "rule_count",
        ):
            result_health[key] = sum(row.get(key, 0) for row in health)
        for key in (
            "unknown_sensor_units",
            "unconfigured_units",
            "standard_incomplete_units",
            "standard_conflict_units",
        ):
            counts = [row.get(key) for row in health]
            if all(type(count) is int and count >= 0 for count in counts):
                result_health[key] = sum(counts)
    return serializable(
        {
            "items": values[:200],
            "health": result_health,
            "location_context": next(
                (row for row in contexts if row.get("single_base")), {"single_base": False, "base_name": None}
            )
            if sum(row.get("base_count", 0) for row in contexts) == 1
            else {"single_base": False, "base_name": None},
            "has_more": more or len(values) > 200,
            "generated_at": datetime.now(UTC),
            "read_only": True,
        }
    )
