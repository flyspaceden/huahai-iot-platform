"""后台采样查询沿用塘级归属投影，不从基地读数列表猜测所属塘。"""

from datetime import UTC, datetime, timedelta

import psycopg

from huahai_iot_farm import history_projection, probe_history
from huahai_iot_farm.repository import fail


def _run(service, user, station, unit_id, operation):
    linked = service.repository.linked_actor(user.user_id)
    if not linked:
        fail("SCOPE_FORBIDDEN", "当前账号尚未获得塘口数据权限", 403)
    actor = {
        "user_id": linked["user_id"],
        "organization_id": str(station.organization_id),
        "admin_user_id": user.user_id,
        "iam_stations": [str(station.station_id)],
    }

    def query(tx):
        tx.require("iot.telemetry.read")
        unit = tx.resource("unit", unit_id)
        if str(unit["station_id"]) != str(station.station_id):
            fail()
        return operation(tx)

    try:
        return service.run(actor, station.organization_id, query)
    except psycopg.Error as error:
        reason = str(error).split("HUAI_REASON:", 1)[-1].splitlines()[0].strip()
        if reason == "RESOURCE_NOT_FOUND":
            fail()
        if reason == "SCREEN_SOURCE_IDENTITY_REQUIRED":
            fail(reason, "请选择具体探头、测点和原始单位后查看趋势", 409)
        if reason in {"VALIDATION_FAILED", "SCREEN_POND_CHANNEL_LIMIT"}:
            fail(reason, "请缩短时间范围或选择具体通道", 422)
        fail("TELEMETRY_READ_UNAVAILABLE", "塘口读数暂不可用，请重试", 503)


def read(
    service,
    user,
    station,
    unit_id,
    *,
    latest,
    metric=None,
    since=None,
    until=None,
    gateway=None,
    channel=None,
    point=None,
    physical=None,
    asset=None,
    output_unit=None,
    unregistered_source=False,
    after="",
    limit=None,
):
    since_ms, until_ms = milliseconds(since), milliseconds(until)
    synthetic = station.data_truth == "TEST_ONLY" and station.source_type == "TEST_GENERATOR"

    def visible_rows(values):
        if not isinstance(values, list):
            fail("TELEMETRY_READ_UNAVAILABLE", "塘口读数暂不可用，请重试", 503)
        return [
            row for row in values
            if synthetic or (row.get("original") or {}).get("source_type") != "TEST_GENERATOR"
        ]

    asked = {
        "gateway_id": gateway, "channel_id": channel, "point_id": point, "asset_id": asset,
        "metric_code": metric, "physical_asset_id": physical, "unit": output_unit,
    }

    def query(tx):
        if latest or unregistered_source:
            return one(tx, asked)
        return probe_history.read(
            tx, unit_id, since_ms, until_ms, 500, asked, lambda source: one(tx, source),
        )

    def one(tx, source):
        gateway, channel = source["gateway_id"], source["channel_id"]
        point, asset = source["point_id"], source["asset_id"]
        if not latest and str(unit_id) == history_projection.TRIAL_UNIT_ID:
            pagination = {"page": (after, limit, synthetic)} if limit is not None else {}
            result = history_projection.read_series(
                tx, unit_id, metric, since_ms, until_ms, gateway=gateway, channel=channel,
                point=point, physical=physical, asset=asset, buckets=500, output_unit=output_unit,
                unregistered_source=unregistered_source,
                **pagination,
            )
            if result.get("reason_code") != "HISTORY_INDEX_NOT_INSTALLED":
                return result
        values = tx.one(
            "SELECT farm.screen_pond_telemetry(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,500,%s,%s) AS items",
            (
                unit_id,
                metric,
                since_ms,
                until_ms,
                latest,
                gateway,
                channel,
                point,
                physical,
                asset,
                output_unit,
                unregistered_source,
            ),
        )["items"]
        if not latest:
            return {"state": "READY", "items": visible_rows(values)}
        return visible_rows(values)

    result = _run(service, user, station, unit_id, query)
    if latest:
        return result
    return visible_rows(history_projection.complete_items(result))


def channels(service, user, station, unit_id, *, since, until):
    params = (unit_id, milliseconds(since), milliseconds(until))

    def query(tx):
        if str(unit_id) == history_projection.TRIAL_UNIT_ID:
            result = history_projection.read_catalog(tx, *params)
            if result.get("reason_code") != "HISTORY_INDEX_NOT_INSTALLED":
                return {**result, "items": probe_history.merge_catalog(tx, result["items"])}
        items = tx.one("SELECT farm.screen_pond_history_channels(%s,%s,%s) AS items", params)["items"]
        return {"state": "READY", "items": probe_history.merge_catalog(tx, items)}

    # 先提交可能排入的派生任务，再将未就绪状态反馈给页面。
    values = history_projection.complete_items(_run(service, user, station, unit_id, query))
    if not isinstance(values, list) or len(values) > 1000:
        fail("TELEMETRY_READ_UNAVAILABLE", "历史来源目录暂不可用", 503)
    synthetic = station.data_truth == "TEST_ONLY" and station.source_type == "TEST_GENERATOR"
    return [
        row for row in values
        if synthetic or any(source != "TEST_GENERATOR" for source in row.get("source_types", []))
    ]


def milliseconds(value):
    if value is None:
        return None
    return (value - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)
