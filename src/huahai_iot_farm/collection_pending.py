"""待核对采样只读入口；不把来源矛盾的数值猜归某口塘。"""

from datetime import UTC, datetime, timedelta

from . import collection_repository as repo
from .iot_history import instant
from .repository import fail, items

FIELDS = (
    "event_id",
    "observed_at",
    "received_at",
    "gateway_id",
    "physical_asset_id",
    "channel_id",
    "metric_code",
    "metric_name",
    "unit",
    "value_text",
    "source_type",
    "data_truth",
    "resolution_state",
    "collection_reason",
    "related_change_ids",
)


def read(tx, sensor_id, time_from=None, time_to=None):
    repo.authorize(tx, "read")
    tx.require("iot.telemetry.read")
    repo.pending_scope(tx, sensor_id)
    try:
        until = instant(time_to) if time_to is not None else datetime.now(UTC)
        since = instant(time_from) if time_from is not None else until - timedelta(days=7)
        since, until = since.astimezone(UTC), until.astimezone(UTC)
    except (OverflowError, ValueError):
        fail("VALIDATION_FAILED", "采样查询时间超出允许范围", 422)
    if since >= until or until - since > timedelta(days=31):
        fail("VALIDATION_FAILED", "请选择31天以内的有效采样时间范围", 422)
    if since < datetime(1970, 1, 1, tzinfo=UTC) or until > datetime(2100, 1, 1, tzinfo=UTC):
        fail("VALIDATION_FAILED", "采样查询时间超出允许范围", 422)
    pagination = getattr(tx, "pagination", None)
    if pagination is None:
        fail("DEPENDENCY_NOT_READY", "待核对读数分页尚未就绪", 503)
    key, cursor, limit, binding = pagination
    revision = tx.one("SELECT farm.collection_attribution_revision() AS revision")["revision"]
    tx.pagination = (
        key,
        cursor,
        limit,
        {
            **binding,
            "physical_asset_id": str(sensor_id),
            "time_from": since.isoformat(),
            "time_to": until.isoformat(),
            "collection_attribution_revision": revision,
        },
    )
    rows = tx.rpc_page(
        "SELECT * FROM farm.collection_pending_readings_page(%s,%s,%s,%s,%s,%s)",
        [sensor_id, since, until],
    )
    result = items(rows)
    safe = []
    for row in rows:
        value = row["item"]
        if (
            not isinstance(value, dict)
            or str(value.get("physical_asset_id")) != str(sensor_id)
            or value.get("resolution_state") not in {"UNPROVEN", "CONFLICT"}
            or not isinstance(value.get("related_change_ids"), list)
            or not value["related_change_ids"]
            or not isinstance(value.get("quality_flags"), dict)
        ):
            fail("DEPENDENCY_NOT_READY", "待核对读数来源证据不完整", 503)
        if not repo.can_scope(
            lambda value=value: repo.pending_scope(tx, sensor_id, value["related_change_ids"])
        ):
            continue
        flags = value["quality_flags"]
        safe.append(
            {
                **{field: value.get(field) for field in FIELDS},
                "quality_flags": {
                    "quality": flags.get("quality"),
                    "calibration_state": flags.get("calibration_state"),
                    "control_eligible": False,
                },
                "read_only": True,
            }
        )
    return {
        **result,
        "items": safe,
        "time_from": since.isoformat(),
        "time_to": until.isoformat(),
    }
