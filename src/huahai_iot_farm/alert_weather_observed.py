"""基地共享气象实测的窄读取；不共享其他塘水质或生产数据。"""

from datetime import timedelta

from psycopg.types.json import Jsonb

from huahai_iot.metric_catalog import current_snapshot

from .repository import fail
from .rule_engine import instant


def observed_inputs(tx, station_id, unit_id, start_at, end_at, *, source_version=None, metric_codes=None, selectors=()):
    tx.require("iot.weather.read")
    unit = tx.resource("unit", unit_id)
    if str(unit["station_id"]) != str(station_id):
        fail("SCOPE_FORBIDDEN", "气象来源不属于当前塘的基地", 403)
    try:
        start, end = instant(start_at), instant(end_at)
    except ValueError:
        fail("VALIDATION_FAILED", "气象查询时间须明确时区", 422)
    if not start <= end or end - start > timedelta(days=7):
        fail("VALIDATION_FAILED", "气象查询窗口超出范围", 422)
    if metric_codes is not None and source_version is None:
        from .alert_rule_center import live_observation_pages

        def read(size, stored_at, event_id):
            row = tx.one(
                "SELECT farm.alert_weather_live_page(%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb) AS observations",
                (station_id, unit_id, start, end, size, list(metric_codes), stored_at, event_id, Jsonb(selectors) if selectors else None),
            )
            return row.get("observations") if isinstance(row, dict) else None

        items, truncated, version = live_observation_pages(read, unit_id, metric_codes, selectors)
        result = {"items": items, "has_more": truncated, "source_version": version}
    elif source_version is not None:
        if type(source_version) is not int or source_version < 1:
            fail('VALIDATION_FAILED', '气象来源历史版本无效', 422)
        row = tx.one(
            'SELECT farm.alert_weather_history_observations(%s,%s,%s,%s,%s,%s) AS observations',
            (station_id, unit_id, source_version, start, end, 2000),
        )
    else:
        row = tx.one(
            "SELECT farm.alert_weather_observations(%s,%s,%s,%s,%s) AS observations",
            (station_id, unit_id, start, end, 2000),
        )
    if metric_codes is None or source_version is not None:
        result = row.get("observations") if isinstance(row, dict) else None
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("items"), list)
        or type(result.get("has_more")) is not bool
        or (metric_codes is None and len(result["items"]) > 2000)
    ):
        fail("DEPENDENCY_NOT_READY", "气象实测读取合同不完整", 503)
    items = []
    for item in result["items"]:
        if (
            not isinstance(item, dict)
            or type(item.get("metric_code")) is not int
            or not (current_snapshot().get(item["metric_code"])
                    and "WEATHER_OBSERVED" in current_snapshot().get(item["metric_code"]).rule_sources)
            or str(item.get("unit_id")) != str(unit_id)
            or str(item.get("station_id")) != str(station_id)
        ):
            fail("DEPENDENCY_NOT_READY", "气象实测包含不匹配的来源，不能用于预警", 503)
        original = item.get("collection_provenance")
        provenance = {
            key: original[key]
            for key in (
                "managed",
                "resolution_state",
                "organization_id",
                "business_station_id",
                "effective_from",
                "effective_until",
                "is_current",
            )
            if isinstance(original, dict) and key in original
        }
        items.append(
            {
                **item,
                "collection_provenance": provenance or None,
                "input_source": "WEATHER_OBSERVED",
                "source_version": result.get("source_version"),
            }
        )
    return {"items": items, "has_more": result["has_more"], "source_version": result.get("source_version")}
