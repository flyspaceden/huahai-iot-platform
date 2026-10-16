"""页面只呈现后台核验，不用展示投影重新判国标。"""

from copy import deepcopy

from huahai_iot.pond_standards import SOURCE, STANDARD, evaluate_reading, remote_changes  # noqa: F401
from huahai_iot.remote_sensing_store import timestamp


def measured_snapshot(reader, station, profile, now, background):
    channels = reader.catalog(station) if reader else []
    points = {c["point_id"]: c.get("point_name") or c["point_id"] for c in channels if c.get("point_id")}
    background = deepcopy(background)
    latest = background.get("latest")
    fresh = bool(
        latest
        and latest["profile"] == profile
        and 0 <= (now - timestamp(latest["checked_at"])).total_seconds() <= 360
    )
    readings = latest["readings"] if fresh else []
    for result in readings:
        expected = result.pop("evidence", {}).get("expected", {})
        keys = (
            "gateway_id",
            "channel_id",
            "asset_id",
            "point_id",
            "metric_code",
            "unit",
            "config_revision",
            "binding_revision",
        )
        if not any(all(c.get(k) == expected.get(k) and c.get(k) is not None for k in keys) for c in channels):
            result.update(status="INSUFFICIENT", message="测点绑定或设备配置已变化，等待后台重新核验。")
        at = result.get("observed_at")
        if not at or not 0 <= (now - timestamp(at)).total_seconds() <= 300:
            result.update(
                status="INSUFFICIENT", message="这条实测值已过期，等待后台取得有效新观测；缺测不视为恢复。"
            )
    for event in background.get("events", []):
        for result in event.get("readings", []):
            result.pop("evidence", None)
    if latest:
        latest.pop("readings", None)
    return {
        "standard": STANDARD,
        "source_url": SOURCE,
        "checked_at": now.isoformat(),
        "profile": profile,
        "points": [{"point_id": key, "name": name} for key, name in points.items()],
        "readings": readings,
        "background": background | {"fresh": fresh},
        "message": "尚未关联本塘测点，不将基地其他测点读数套给本塘。"
        if not profile.get("point_id")
        else "后台尚未完成本配置的有效核验，等待下次检查；缺测不视为正常。"
        if not fresh
        else "后台每5分钟核验最新冻结实测值；仅核对已支持的瞬时条款，不代表完整国标符合。",
    }
