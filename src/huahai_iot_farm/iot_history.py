"""既有IoT事实的稳定历史游标，复用农事鉴权、范围与签名游标。"""

from datetime import datetime

import psycopg

from .repository import PostgresFarmRepository, fail, items


def instant(value):
    if value is None:
        return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError()
        return result
    except (ValueError, TypeError):
        fail("VALIDATION_FAILED", "查询时间必须包含时区", 422)


def read_history(connect_factory, signing_key, actor, organization_id, unit, kind, params):
    station_id = unit["station_id"] if unit else params.get("station_id")
    unit_id = unit["unit_id"] if unit else None
    since, until = instant(params.get("time_from")), instant(params.get("time_to"))
    status = params.get("status")
    if since and until and since > until:
        fail("VALIDATION_FAILED", "起始时间不能晚于结束时间", 422)
    if status is not None and (
        kind == "advice" or status not in {"OPEN", "ACKNOWLEDGED", "RESOLVED", "SUPPRESSED"}
    ):
        fail("VALIDATION_FAILED", "预警状态无效", 422)

    def get(tx):
        tx.require("iot.advice.read" if kind == "advice" else "iot.alerts.read")
        tx.resource("unit", unit_id) if unit_id else tx.resource("station", station_id)
        revision = tx.one("SELECT farm.collection_attribution_revision() AS revision")["revision"]
        tx.pagination = (
            signing_key,
            params.get("cursor"),
            params.get("limit"),
            {
                **{key: value for key, value in params.items() if key not in {"cursor", "limit"}},
                "collection_attribution_revision": revision,
            },
        )
        rows = tx.rpc_page(
            "SELECT * FROM farm.iot_history_page(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            [kind, unit_id, station_id, status, since, until],
        )
        response = items(rows)
        response["items"] = [{**row["item"], "read_only": True} for row in rows]
        return response

    try:
        return PostgresFarmRepository(connect_factory).run(
            actor["user_id"],
            organization_id,
            get,
            iam_stations=actor.get("iam_stations"),
            admin_id=actor.get("admin_user_id"),
        )
    except psycopg.errors.RaiseException as exc:
        if "HUAI_REASON:RESOURCE_NOT_FOUND" in str(exc):
            fail()
        if "HUAI_REASON:VALIDATION_FAILED" in str(exc):
            fail("VALIDATION_FAILED", "物联网历史查询参数无效", 422)
        raise
