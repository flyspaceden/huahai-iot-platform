"""已发布大屏的塘级只读适配；身份、当前塘权限和历史归属仍由 Farm 核验。"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from huahai_iot_farm import (
    alert_presentation,
    alert_settings,
    alert_view,
    camera_reads,
    history_projection,
    point_profiles,
    probe_history,
)
from huahai_iot_farm import water_analysis
from huahai_iot_farm.models import measure_labels
from huahai_iot_farm.repository import FarmError, digest, fail

from . import screen_legacy_alerts, screen_pond_legacy

MAX_CHANNELS = 256
MAX_DEVICES = 2000
MAX_HISTORY_CHANNELS = 1000
CHANNEL_FIELDS = (
    "gateway_code",
    "bus_id",
    "modbus_address",
    "gateway_id",
    "channel_id",
    "point_id",
    "asset_id",
    "metric_code",
    "unit",
    "name",
    "config_revision",
    "binding_revision",
)
READING_FIELDS = (
    "gateway_id",
    "channel_id",
    "point_id",
    "point_name",
    "asset_id",
    "metric_code",
    "unit",
    "observed_at",
    "received_at",
    "config_revision",
    "binding_revision",
)
ALERT_FIELDS = (
    "alert_id",
    "organization_id",
    "unit_id",
    "station_id",
    "base_name",
    "pond_code",
    "pond_name",
    "location_label",
    "show_base_name",
    "alert_type",
    "kind",
    "handling",
    "display_state",
    "type_label",
    "metric_code",
    "metric_label",
    "severity",
    "status",
    "value",
    "unit",
    "threshold_text",
    "title",
    "message",
    "triggered_at",
    "observed_at",
    "recovered_at",
    "notification_generation",
    "muted",
    "test_only",
    "source_type",
)


def _actor(service, user, station):
    linked = service.repository.linked_actor(user.user_id)
    if not linked:
        # 办公室大屏幕账号不是人、没有业务身份：走只读的大屏幕账号事务，
        # 库按当前电脑会话核对它在用并推出能看的基地，不是大屏幕账号仍拒绝（403）。
        return {
            "user_id": None,
            "organization_id": str(station.organization_id),
            "admin_user_id": user.user_id,
            "iam_stations": [str(station.station_id)],
            "screen_account": True,
        }
    return {
        "user_id": linked["user_id"],
        "organization_id": str(station.organization_id),
        "admin_user_id": user.user_id,
        "iam_stations": [str(station.station_id)],
        # 大屏读取事务：只看大屏的人在这里能看读数、预警、设备（其他职责不受影响）
        "screen_surface": True,
    }


def published_refs(tx, unit_id, config) -> set[tuple[str, str]]:
    """大屏发布了哪几条通道；空的就是全部。探头在这口塘里换了盒子的，连它现在的通道一起算。"""
    refs = config["channel_refs"]
    if not refs:
        return set()
    followed = tx.all(
        "SELECT gateway_id,channel_id FROM farm.screen_followed_channels(%s,%s)", (unit_id, Jsonb(refs))
    )
    return {(str(row["gateway_id"]), row["channel_id"]) for row in [*refs, *followed]}


# 历史来源和历史趋势：塘口和地块都能查（地块画面点读数看走势，2026-12-19）
HISTORY_UNIT_TYPES = ("POND", "FIELD")


def _context(tx, user, station, revision_id, unit_id=None, unit_types: tuple[str, ...] = ("POND",)):
    """大屏目录与当前单元。目录（塘口在前、地块在后，各按 code,unit_id）和 scope_fingerprint
    总按塘口 + 地块算，各接口的指纹因此与目录一致；unit_types 只限定能选中的单元和返回的 rows（塘口专用接口默认只认塘口）。"""
    member, permissions = tx.membership(), tx.permissions()
    scope, params = tx.scope_sql("unit", "u")
    every = tx.all(
        "SELECT u.unit_id,u.station_id,u.code,u.name,u.unit_type,u.status,u.area_value,u.area_unit "
        "FROM farm.production_units u JOIN iot.stations s USING(organization_id,station_id) "
        f"WHERE u.organization_id=%s AND u.station_id=%s AND ({scope}) "
        "AND u.unit_type IN ('POND','FIELD') AND s.status='ACTIVE' "
        "ORDER BY u.unit_type<>'POND',u.code,u.unit_id LIMIT 10001",
        [tx.org, station.station_id, *params],
    )
    if len(every) > 10000:
        fail("SCREEN_POND_DIRECTORY_TOO_LARGE", "授权塘口目录过大，请缩小范围", 422)
    rows = [row for row in every if row["unit_type"] in unit_types]
    chosen = None
    if unit_id is not None:
        chosen = next((row for row in rows if str(row["unit_id"]) == str(unit_id)), None)
        if chosen is None:
            fail()
        current = tx.resource("unit", unit_id)
        if str(current["station_id"]) != str(station.station_id):
            fail()
        chosen = {**chosen, "organization_id": str(station.organization_id)}
    data_truth = str(getattr(station, "data_truth", "UNKNOWN"))
    source_type = str(getattr(station, "source_type", "UNKNOWN"))
    test_only = data_truth == "TEST_ONLY"
    synthetic = test_only and source_type == "TEST_GENERATOR"
    scope = {
        "viewer_id": str(user.user_id),
        "organization_id": str(station.organization_id),
        "station_id": str(station.station_id),
        "revision_id": str(revision_id),
        "membership_version": member["version"],
        "scope_checked_at": point_profiles._database_now(tx),
        "data_truth": data_truth,
        "source_type": source_type,
        "test_only": test_only,
        "synthetic_observations_allowed": synthetic,
        "truth_label": "本地合成数据，不代表现场测量"
        if synthetic
        else getattr(station, "truth_label", "数据来源待核实"),
        "scope_fingerprint": digest(
            [
                str(user.user_id),
                str(tx.org),
                str(station.station_id),
                str(revision_id),
                member["membership_id"],
                member["version"],
                sorted(permissions),
                every,
                data_truth,
                source_type,
            ]
        ),
    }
    return scope, rows, chosen, permissions


def _run_history_read(service, user, station, revision_id, config, unit_id, operation):
    actor = _actor(service, user, station)
    pending = []

    def read(tx):
        tx.history_bootstrap_requests = []
        result = operation(tx)
        pending[:] = tx.history_bootstrap_requests
        return result

    options = {"admin_id": user.user_id, "iam_stations": actor["iam_stations"]}
    if actor.get("screen_account"):
        options["screen_account"] = True
    if actor.get("screen_surface"):
        options["screen_surface"] = True
    result = service.repository.run(
        actor["user_id"], station.organization_id, read, read_only=True, **options,
    )
    if pending:
        actor = _actor(service, user, station)

        def queue(tx):
            _, _, _, permissions = _context(tx, user, station, revision_id, unit_id, HISTORY_UNIT_TYPES)
            if "trends" not in config["modules"] or "iot.telemetry.read" not in permissions:
                fail("SCOPE_FORBIDDEN", "历史资料读取权限已变化，请重新读取", 403)
            tx.one("SELECT set_config('lock_timeout','250ms',true),"
                   "set_config('statement_timeout','5s',true)")
            for context in pending:
                history_projection.request_window(tx, *context)

        queue.screen_history_queue = True  # 大屏幕账号只有这个闭包可以在可写事务里跑（见 repository.run）
        try:
            service.repository.run(
                actor["user_id"], station.organization_id, queue,
                **options, **({"history_queue": True} if actor.get("screen_account") else {}),
            )
        except FarmError as error:
            if error.code != "RETRYABLE_UNAVAILABLE" or error.status != 503:
                raise
            # 仍是未完成的UPDATING；下一次同窗口读取会重新尝试初始化。
    return result


def catalog(service, user, station, revision_id):
    actor = _actor(service, user, station)

    def get(tx):
        scope, rows, _, _ = _context(tx, user, station, revision_id, unit_types=("POND", "FIELD"))
        # 地块有在用的相机视角时，大屏地块画面才显示“摄像头”按钮；一次查完全部地块
        fields = [row["unit_id"] for row in rows if row["unit_type"] == "FIELD"]
        cameras = camera_reads.has_cameras(tx, fields) if fields else set()
        rows = [{**row, "has_cameras": str(row["unit_id"]) in cameras} for row in rows]
        return {**scope, "items": rows, "total": len(rows), "complete": True, "read_only": True}

    return service.run(actor, station.organization_id, get)


def _matches_plan(row, anchor, proof):
    # 元数据可能代表同一实物较早配置；只比较不变的计划锚点，当前配置另作完整核验。
    if any(
        anchor.get(key) is None or anchor.get(key) != proof.get(key)
        for key in (
            "target_id",
            "target_registered_at",
            "physical_asset_id",
            "effective_from",
            "unit_id",
            "business_station_id",
        )
    ):
        return False
    expected = {
        "technical_asset_id": row.get("asset_id"),
        "point_id": row.get("point_id"),
        "channel_id": row.get("channel_id"),
        "metric_code": row.get("metric_code"),
        "config_revision": row.get("config_revision"),
        "binding_revision": row.get("binding_revision"),
    }
    if any(value is None or proof.get(key) != value for key, value in expected.items()):
        return False
    if (
        not isinstance(proof.get("config_hash"), str)
        or not proof["config_hash"]
        or not proof.get("channel_instance_id")
        or proof.get("control_eligible") is not False
    ):
        return False
    target = proof.get("config_target")
    if target is None:
        return (
            proof.get("installation_period_id") is not None and proof.get("installation_version") is not None
        )
    if not isinstance(target, dict):
        return False
    expected_target = {
        "target_id": proof["target_id"],
        "gateway_id": str(row["gateway_id"]),
        "technical_asset_id": row["asset_id"],
        "physical_asset_id": proof["physical_asset_id"],
        "config_revision": row["config_revision"],
        "config_hash": proof["config_hash"],
        "point_id": row["point_id"],
    }
    return (
        all(target.get(key) == value for key, value in expected_target.items())
        and target.get("recorded_at") is not None
        and isinstance(target.get("channel_instance_ids"), list)
        and proof["channel_instance_id"] in target["channel_instance_ids"]
    )


def _matches_channel(row, point, unit_id, station_id):
    if point.get("attribution_state") != "RESOLVED":
        return False
    anchor, proof = point.get("attribution") or {}, row.get("collection_provenance") or {}
    if not any(
        item.get("channel_id") == row.get("channel_id") and item.get("metric_code") == row.get("metric_code")
        for item in point.get("channel_options", [])
    ):
        return False
    if proof.get("managed") is True:
        return (
            anchor.get("managed") is True
            and proof.get("resolution_state") == "RESOLVED"
            and proof.get("is_current") is True
            and str(proof.get("unit_id")) == str(unit_id)
            and str(proof.get("business_station_id")) == str(station_id)
            and (
                _matches_plan(row, anchor, proof)
                if proof.get("basis") == "REGISTERED_PLAN"
                else all(
                    anchor.get(key) is not None and anchor.get(key) == proof.get(key)
                    for key in (
                        "physical_asset_id",
                        "deployment_period_id",
                        "installation_period_id",
                        "effective_from",
                    )
                )
            )
        )
    return anchor.get("managed") is False and str(anchor.get("unit_id")) == str(unit_id)


def _proof_identity_matches(row, proof, unit):
    if proof.get("managed") is not True:
        return True
    if (proof.get("organization_id") is not None
            and str(proof["organization_id"]) != str(unit["organization_id"])):
        return False
    expected = {
        "technical_asset_id": row.get("asset_id"),
        "point_id": row.get("point_id"),
        "channel_id": row.get("channel_id"),
        "metric_code": row.get("metric_code"),
        "config_revision": row.get("config_revision"),
        "binding_revision": row.get("binding_revision"),
    }
    return all(key not in proof or proof[key] == value for key, value in expected.items())


def _canonical_point(row, unit):
    """仅供本次SQL自产的当前通道；不把测点水层冲突改成已解决。"""
    proof = row.get("collection_provenance") or {}
    if (proof.get("managed") is not True or proof.get("basis") not in {"REGISTERED_PLAN", "ACTUAL_DEPLOYMENT"}
            or proof.get("resolution_state") != "RESOLVED" or proof.get("is_current") is not True
            or str(proof.get("unit_id")) != str(unit["unit_id"])
            or str(proof.get("business_station_id")) != str(unit["station_id"])
            or str(proof.get("organization_id")) != str(unit["organization_id"])
            or proof.get("control_eligible") is True
            or not proof.get("channel_instance_id") or not proof.get("physical_asset_id")):
        return None
    if (any(not row.get(key) for key in ("gateway_id", "asset_id", "channel_id"))
            or type(row.get("metric_code")) is not int or not 10000 <= row["metric_code"] <= 99999
            or any(type(row.get(key)) is not int or row[key] < 1
                   for key in ("config_revision", "binding_revision"))):
        return None
    try:
        UUID(str(row["point_id"]))
    except (KeyError, TypeError, ValueError):
        return None
    if proof["basis"] == "ACTUAL_DEPLOYMENT" and any(
        type(proof.get(key)) is not int or proof[key] < 1
        for key in ("deployment_version", "installation_version")
    ):
        return None
    point = {
        "attribution_state": "RESOLVED", "attribution": proof,
        "channel_options": [{"channel_id": row.get("channel_id"), "metric_code": row.get("metric_code")}],
    }
    return point if _matches_channel(row, point, unit["unit_id"], unit["station_id"]) else None


def _channels(tx, unit, raw_channels, config, *, canonical=False):
    if not isinstance(raw_channels, list) or len(raw_channels) > MAX_CHANNELS:
        fail("SCREEN_CHANNEL_LIMIT_EXCEEDED", "大屏当前通道目录不完整", 503)
    canonical_points = {
        index: point for index, row in enumerate(raw_channels)
        if canonical and _proof_identity_matches(row, row.get("collection_provenance") or {}, unit)
        and (point := _canonical_point(row, unit)) is not None
    }
    names = {}
    if canonical_points:
        ids = sorted({str(raw_channels[index]["point_id"]) for index in canonical_points})
        names = {
            str(row["point_id"]): row.get("name") for row in tx.all(
                "SELECT p.point_id,p.name FROM iot.measurement_points p "
                "JOIN iot.stations s ON s.station_id=p.station_id "
                "WHERE s.organization_id=%s AND p.point_id=ANY(%s::uuid[])",
                (tx.org, ids),
            )
        }
    points = None
    eligible = []
    for index, row in enumerate(raw_channels):
        proof = row.get("collection_provenance") or {}
        if not _proof_identity_matches(row, proof, unit):
            continue
        verified = index in canonical_points
        if verified:
            if str(row["point_id"]) not in names:
                continue
            point = {**canonical_points[index], "name": names[str(row["point_id"])]}
        else:
            if points is None:
                points = {
                    str(item["point_id"]): item for item in point_profiles.metadata(tx, unit["unit_id"])
                }
            point = points.get(str(row.get("point_id")))
        if (not verified and point and point.get("attribution_state") == "CONFLICT"
                and point.get("attribution") is None and proof.get("managed") is True
                and proof.get("basis") in {"REGISTERED_PLAN", "ACTUAL_DEPLOYMENT"}):
            # 共用旧测点时逐通道重核归属，不改变水层档案的冲突状态。
            current = tx.one(
                "SELECT farm.resolve_collection_source(%s,1,%s,coalesce(%s,"
                "farm.collection_gateway_evidence(%s,%s)->>'config_hash'),"
                "%s,%s,%s,clock_timestamp(),%s) AS proof",
                (row["gateway_id"], row["config_revision"], proof.get("config_hash"),
                 row["gateway_id"], row["config_revision"],
                 row["asset_id"], row["channel_id"], row["binding_revision"], row["metric_code"]),
            )["proof"]
            if not (current and current.get("managed") is True
                    and current.get("resolution_state") == "RESOLVED" and current.get("is_current") is True
                    and str(current.get("unit_id")) == str(unit["unit_id"])
                    and str(current.get("business_station_id")) == str(unit["station_id"])):
                continue
            point = {**point, "attribution_state": "RESOLVED", "attribution": current}
        if point and (verified or _matches_channel(row, point, unit["unit_id"], unit["station_id"])):
            proof = point["attribution"]
            eligible.append(
                {
                    **row,
                    "point_name": point.get("name"),
                    "physical_asset_id": proof.get("physical_asset_id"),
                    "attribution_basis": "REGISTERED_PLAN"
                    if (row.get("collection_provenance") or {}).get("basis") == "REGISTERED_PLAN"
                    else "COLLECTION_PERIOD_PROVEN"
                    if proof.get("managed")
                    else "LEGACY_POINT_BINDING",
                }
            )
    refs = published_refs(tx, unit["unit_id"], config)
    codes = set(config["metric_codes"])
    selected = [
        row
        for row in eligible
        if (not refs or (str(row["gateway_id"]), row["channel_id"]) in refs)
        and (not codes or row["metric_code"] in codes)
    ]
    return selected, bool(eligible) and not selected


def _channel_view(row):
    return {
        **{key: row.get(key) for key in CHANNEL_FIELDS},
        "unit": row.get("unit") or "",
        "name": row.get("name") or "指标待核对",
        "point_name": row.get("point_name"),
        "gateway_name": row.get("gateway_name") or row.get("gateway_code"),
        "physical_asset_id": row.get("physical_asset_id"),
        "attribution_basis": row["attribution_basis"],
    }


def _channel_identity(row):
    proof = row.get("collection_provenance") or {}
    physical = row.get("physical_asset_id") or proof.get("physical_asset_id")
    return (
        str(row.get("gateway_id")),
        row.get("channel_id"),
        str(row.get("point_id")),
        row.get("metric_code"),
        row.get("unit") or "",
        str(physical) if physical else None,
        row.get("asset_id"),
        row.get("config_revision"),
        row.get("binding_revision"),
    )


def _instant(value):
    try:
        result = (
            value
            if isinstance(value, datetime)
            else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        )
        if result.tzinfo is None:
            raise ValueError()
        return result.astimezone(UTC)
    except (TypeError, ValueError):
        fail("VALIDATION_FAILED", "查询时间必须包含时区", 422)


def _milliseconds(value):
    return (value - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)


def _history_index_items(result):
    if result["state"] == "READY":
        return result["items"]
    if result["state"] == "UNAVAILABLE" and result.get("reason_code") == "HISTORY_INDEX_NOT_INSTALLED":
        return None
    updating = result["state"] in {"BUILDING", "STALE"}
    fail("HISTORY_INDEX_UPDATING" if updating else "HISTORY_INDEX_UNAVAILABLE",
         "历史资料正在更新，请稍后重试" if updating else "历史资料暂不可用，请稍后重试", 503)


def _telemetry(
    tx,
    unit,
    *,
    start=None,
    end=None,
    gateway=None,
    channel=None,
    metric=None,
    point=None,
    physical=None,
    asset=None,
    buckets=48,
    output_unit=None,
    unregistered_source=False,
):
    try:
        if start is not None:
            rows = _history_index_items(history_projection.read_series(
                tx, unit["unit_id"], metric, _milliseconds(start), _milliseconds(end),
                gateway=gateway, channel=channel, point=point, physical=physical,
                asset=asset, buckets=buckets, output_unit=output_unit,
                unregistered_source=unregistered_source,
            ))
            if rows is not None:
                return rows
            if end - start > timedelta(hours=24):
                fail("HISTORY_INDEX_UNAVAILABLE", "历史查询暂不可用，请稍后重试", 503)
        return tx.one(
            "SELECT farm.screen_pond_telemetry(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS items",
            (
                unit["unit_id"],
                metric,
                _milliseconds(start) if start else None,
                _milliseconds(end) if end else None,
                start is None,
                gateway,
                channel,
                point,
                physical,
                asset,
                buckets,
                output_unit,
                unregistered_source,
            ),
        )["items"]
    except psycopg.errors.RaiseException as error:
        if error.diag.message_primary == "HUAI_REASON:RESOURCE_NOT_FOUND":
            fail()
        if error.diag.message_primary == "HUAI_REASON:VALIDATION_FAILED":
            fail("VALIDATION_FAILED", "塘口趋势参数无效", 422)
        if error.diag.message_primary == "HUAI_REASON:SCREEN_SOURCE_IDENTITY_REQUIRED":
            fail("SCREEN_SOURCE_IDENTITY_REQUIRED", "该通道有多个历史来源，请明确选择探头", 409)
        raise


def _bounded_history(tx, sql, params):
    try:
        return tx.one(sql, params)["items"]
    except psycopg.errors.RaiseException as error:
        if error.diag.message_primary == "HUAI_REASON:SCREEN_POND_CHANNEL_LIMIT":
            fail("SCREEN_POND_CHANNEL_LIMIT", "本塘历史资料过多，请缩小范围", 422)
        if error.diag.message_primary == "HUAI_REASON:RESOURCE_NOT_FOUND":
            fail()
        raise


def _legacy_observations(tx, unit, config, now, *, telemetry, allow_synthetic, test_only):
    if "metrics" not in config["modules"]:
        return [], "DISABLED"
    if not telemetry:
        return [], "FORBIDDEN"
    rows = _bounded_history(
        tx,
        "SELECT farm.screen_pond_legacy_observations(%s,%s,%s) AS items",
        (
            unit["unit_id"],
            _milliseconds(now - timedelta(days=31)),
            _milliseconds(now),
        ),
    )
    if not isinstance(rows, list) or len(rows) > MAX_HISTORY_CHANNELS:
        fail("SCREEN_POND_CHANNEL_LIMIT", "本塘历史资料过多，请缩小范围", 422)
    fields = (
        "event_id",
        "gateway_id",
        "sensor_id",
        "metric_code",
        "value_text",
        "unit",
        "observed_at",
        "received_at",
        "source_type",
        "quality",
        "unit_id",
        "station_id",
        "organization_id",
        "attribution_basis",
        "manifest_id",
        "historical_only",
        "read_only",
        "control_eligible",
    )
    chosen = []
    for row in rows:
        if (
            str(row.get("unit_id")) != str(unit["unit_id"])
            or str(row.get("station_id")) != str(unit["station_id"])
            or str(row.get("organization_id")) != str(tx.org)
            or row.get("attribution_basis") != "LEGACY_CONFIRMED"
            or row.get("historical_only") is not True
            or row.get("read_only") is not True
            or row.get("control_eligible") is not False
        ):
            fail("SCREEN_LEGACY_DATA_INVALID", "塘口历史资料归属未能核实", 503)
        if row.get("source_type") == "TEST_GENERATOR" and not allow_synthetic:
            continue
        if config["metric_codes"] and row.get("metric_code") not in config["metric_codes"]:
            continue
        # V1 没有通道身份，显式发布了 V2 通道时不将未知 V1 当作已发布通道。
        if config["channel_refs"]:
            continue
        chosen.append({**{key: row.get(key) for key in fields}, "test_only": test_only})
    return chosen, "OK" if chosen else "NO_DATA"


def _history_channels(tx, unit, config, now, *, allow_synthetic, start=None, end=None):
    params = (
        unit["unit_id"],
        _milliseconds(start if start is not None else now - timedelta(hours=config.get("trend_hours", 24))),
        _milliseconds(end if end is not None else now),
    )
    rows = _history_index_items(history_projection.read_catalog(tx, *params))
    if rows is None:
        if params[2] - params[1] > 24 * 60 * 60 * 1000:
            fail("HISTORY_INDEX_UNAVAILABLE", "历史查询暂不可用，请稍后重试", 503)
        rows = _bounded_history(tx, "SELECT farm.screen_pond_history_channels(%s,%s,%s) AS items", params)
    if not isinstance(rows, list) or len(rows) > MAX_HISTORY_CHANNELS:
        fail("SCREEN_HISTORY_CHANNEL_LIMIT_EXCEEDED", "历史测点目录不完整，请缩小时间范围", 503)
    refs = published_refs(tx, unit["unit_id"], config)
    codes = set(config["metric_codes"])
    eligible = [row for row in rows if allow_synthetic or "DEVICE" in row.get("source_types", [])]
    chosen = [
        row
        for row in eligible
        if (not refs or (str(row["gateway_id"]), row["channel_id"]) in refs)
        and (not codes or row["metric_code"] in codes)
    ]
    fields = (*CHANNEL_FIELDS, "physical_asset_id", "first_observed_at", "last_observed_at", "source_types")
    return [
        {
            **{key: row.get(key) for key in fields},
            "name": row.get("name") or "历史指标",
            "unit": row.get("unit") or "",
            "point_name": None,
        }
        for row in probe_history.merge_catalog(tx, chosen)
    ], bool(eligible) and not chosen


def _devices(tx, unit, selected, config):
    gateways = sorted({gateway for gateway, _ in published_refs(tx, unit["unit_id"], config)})
    rows = tx.all(
        """WITH deployed AS MATERIALIZED (
 SELECT d.* FROM farm.gateway_deployment_periods d
 JOIN farm.collection_resources h ON h.organization_id=d.organization_id AND h.kind='GATEWAY'
 AND h.id=d.gateway_id AND h.timeline_version=d.version
 WHERE d.organization_id=%s AND d.unit_id=%s AND d.station_id=%s
 AND d.valid_from<=now() AND (d.valid_until IS NULL OR d.valid_until>now())
 AND (%s::text[]='{}'::text[] OR d.gateway_id::text=ANY(%s::text[]))
), devices AS (
 SELECT 'GATEWAY' AS kind,d.gateway_id AS equipment_id,d.gateway_id,NULL::uuid AS physical_asset_id,
 coalesce(farm.collection_gateway_evidence(d.gateway_id,NULL)->>'name','盒子') AS name FROM deployed d
 UNION ALL
 SELECT 'SENSOR',a.physical_asset_id,i.gateway_id,a.physical_asset_id,a.name
 FROM deployed d JOIN farm.sensor_installation_periods i
 ON i.organization_id=d.organization_id AND i.gateway_id=d.gateway_id
 JOIN farm.collection_resources h ON h.organization_id=i.organization_id AND h.kind='SENSOR'
 AND h.id=i.physical_asset_id AND h.timeline_version=i.version
 JOIN farm.physical_sensor_assets a ON a.organization_id=i.organization_id
 AND a.physical_asset_id=i.physical_asset_id
 WHERE i.valid_from<=now() AND (i.valid_until IS NULL OR i.valid_until>now())
 AND i.resolution_state='RESOLVED'
) SELECT * FROM devices ORDER BY kind,equipment_id LIMIT 2001""",
        (tx.org, unit["unit_id"], unit["station_id"], gateways, gateways),
    )
    if len(rows) > MAX_DEVICES:
        fail("SCREEN_DEVICE_LIMIT_EXCEEDED", "本塘设备目录过大，请缩小发布范围", 422)
    if config["channel_refs"] or config["metric_codes"]:
        published_gateways = {str(row["gateway_id"]) for row in selected}
        published_sensors = {
            str(row["physical_asset_id"]) for row in selected if row.get("physical_asset_id")
        }
        rows = [
            row
            for row in rows
            if (row["kind"] == "GATEWAY" and str(row["gateway_id"]) in published_gateways)
            or (row["kind"] == "SENSOR" and str(row["equipment_id"]) in published_sensors)
        ]
    devices = {
        (row["kind"], str(row["equipment_id"])): {
            "kind": row["kind"],
            "equipment_id": str(row["equipment_id"]),
            "gateway_id": str(row["gateway_id"]),
            "physical_asset_id": str(row["physical_asset_id"]) if row["physical_asset_id"] else None,
            "name": row["name"],
            "online_status": "UNKNOWN",
            "last_seen_at": None,
            "attribution_basis": "COLLECTION_PERIOD_PROVEN",
        }
        for row in rows
    }
    if len(devices) != len(rows):
        fail("COLLECTION_PERIOD_CONFLICT", "设备当前归属区间有冲突，请核对后再读取", 409)
    for row in selected:
        gateway = str(row["gateway_id"])
        devices.setdefault(
            ("GATEWAY", gateway),
            {
                "kind": "GATEWAY",
                "equipment_id": gateway,
                "gateway_id": gateway,
                "physical_asset_id": None,
                "name": row.get("gateway_name") or row.get("gateway_code") or "盒子",
                "online_status": "UNKNOWN",
                "last_seen_at": None,
                "attribution_basis": row["attribution_basis"],
            },
        )
        asset = row.get("physical_asset_id") or row.get("asset_id")
        if asset:
            key = str(asset) if row.get("physical_asset_id") else gateway + ":" + str(asset)
            devices.setdefault(
                ("SENSOR", key),
                {
                    "kind": "SENSOR",
                    "equipment_id": key,
                    "gateway_id": gateway,
                    "physical_asset_id": row.get("physical_asset_id"),
                    "name": row.get("point_name") or "探头",
                    "online_status": "UNKNOWN",
                    "last_seen_at": None,
                    "attribution_basis": row["attribution_basis"],
                },
            )
    return list(devices.values())


def _reading(row, unit, now, *, latest_only=False, allow_synthetic=False, test_only=False):
    proof, original = row.get("collection_provenance") or {}, row.get("original") or {}
    if original.get("source_type") == "TEST_GENERATOR" and not allow_synthetic:
        return None
    if str(row.get("station_id")) != str(unit["station_id"]):
        return None
    if proof.get("managed") is True and (
        proof.get("resolution_state") != "RESOLVED"
        or (latest_only and proof.get("is_current") is not True)
        or str(proof.get("unit_id")) != str(unit["unit_id"])
        or str(proof.get("business_station_id")) != str(unit["station_id"])
    ):
        return None
    observed = _instant(row["observed_at"])
    return {
        **{key: row.get(key) for key in READING_FIELDS},
        "organization_id": str(unit["organization_id"]),
        "station_id": str(unit["station_id"]),
        "unit_id": str(unit["unit_id"]),
        "value": original.get("value_text"),
        "unit": row.get("unit") or "",
        "value_text": original.get("value_text"),
        "quality": original.get("quality", "MISSING"),
        "calibration_state": original.get("calibration_state", "UNVERIFIED"),
        "source_type": original.get("source_type"),
        "field_verified": original.get("field_verified", False),
        "test_only": test_only,
        "control_eligible": False,
        "physical_asset_id": proof.get("physical_asset_id"),
        "freshness_seconds": max(0, int((now - observed).total_seconds())),
        "read_only": True,
    }


def _alert_page(tx, unit_id=None, station_id=None, excluded_unit_id=None, critical=False, pond_only=False):
    page = alert_presentation.present(
        tx,
        alert_view.center(
            tx,
            unit_id=unit_id,
            station_id=station_id,
            status="ACTIVE",
            exclude_unit_id=excluded_unit_id,
            severity="CRITICAL" if critical else None,
        ),
    )
    for row in page["items"]:
        if (
            row.get("test_only") is not False
            or row.get("source_type") == "TEST_GENERATOR"
            or row.get("status") != "ACTIVE"
            or (unit_id and str(row.get("unit_id")) != str(unit_id))
            or (station_id and str(row.get("station_id")) != str(station_id))
            or (critical and row.get("severity") != "CRITICAL")
            or (excluded_unit_id and str(row.get("unit_id")) == str(excluded_unit_id))
        ):
            fail("SCREEN_ALERT_DATA_INVALID", "塘口预警范围未能核实，请重新读取", 503)
    items = page["items"]
    if pond_only:
        # 塘口画面的“其他塘紧急”只列塘口：混合基地里地块的严重土壤预警、基地天气预警不进来
        items = [row for row in items if row.get("unit_type") == "POND"]
    return {**page, "items": [{key: row.get(key) for key in ALERT_FIELDS} for row in items]}


def alert_explanation(service, user, station, revision_id, config, unit_id, alert_id):
    """只看屏身份沿原已发布基地/塘权限读取预警详情（时间线与处理记录），不取得后台权限。"""
    actor = _actor(service, user, station)

    def get(tx):
        scope, _, _, permissions = _context(tx, user, station, revision_id, unit_id)
        if "alerts" not in config["modules"] or "iot.alerts.read" not in permissions:
            fail("SCOPE_FORBIDDEN", "当前塘口预警详情不可查看", 403)
        found = tx.one(
            "SELECT a.* FROM farm.alerts a WHERE a.organization_id=%s AND a.alert_id=%s AND a.unit_id=%s "
            "AND coalesce(a.station_id,(SELECT u.station_id FROM farm.production_units u "
            "WHERE u.organization_id=a.organization_id AND u.unit_id=a.unit_id))=%s",
            (tx.org, alert_id, unit_id, station.station_id),
        )
        if not found:
            fail()
        metrics = alert_settings._metric_lookup()
        logs = tx.all(
            "SELECT l.at,l.kind,l.measures FROM farm.alert_logs l "
            "WHERE l.organization_id=%s AND l.alert_id=%s AND l.kind IN "
            "('OPENED','ESCALATED','CLAIMED','HANDLED','RECOVERED','CLOSED','RULE_CHANGED') "
            "ORDER BY l.at,l.log_id",
            (tx.org, alert_id),
        )
        return {
            **scope,
            "alert_id": str(alert_id),
            "unit_id": str(unit_id),
            "alert": {
                key: value
                for key, value in alert_view.row_view(found, metrics).items()
                # unit_type 是给位置文字用的新字段，预警解释的返回保持原样
                if key not in {"handled_by_name", "claimed_by_name", "unit_type"}
            },
            # 大屏常对外展示：只给动作类型、时间和措施名称，不含处理人姓名、备注、通知流水
            "logs": [
                {"at": row["at"], "kind": row["kind"], "measure_labels": measure_labels(row["measures"])}
                for row in logs
            ],
            "read_only": True,
        }

    return service.run(actor, station.organization_id, get)


def critical(service, user, station, revision_id, config, excluded_unit_id=None):
    actor = _actor(service, user, station)

    def get(tx):
        # 不带排除参数时塘口和地块都算（纯地块基地的“其他紧急”也要能列出）；
        # 带排除参数时仍只认塘口，传地块编号照旧 404
        types = ("POND",) if excluded_unit_id else ("POND", "FIELD")
        scope, rows, _, permissions = _context(
            tx, user, station, revision_id, excluded_unit_id, unit_types=types
        )
        state = (
            "DISABLED"
            if "alerts" not in config["modules"]
            else "FORBIDDEN"
            if "iot.alerts.read" not in permissions
            else "NO_DATA"
        )
        page = {"items": [], "has_more": False}
        if state == "NO_DATA" and rows:
            page = _alert_page(
                tx,
                station_id=station.station_id,
                excluded_unit_id=excluded_unit_id,
                critical=True,
                pond_only=bool(excluded_unit_id),
            )
            state = "OK" if page["items"] else "NO_DATA"
        return {
            **scope,
            "items": page["items"],
            "has_more": page["has_more"],
            "excluded_unit_id": str(excluded_unit_id) if excluded_unit_id else None,
            "module_status": state,
            "read_only": True,
        }

    return service.run(actor, station.organization_id, get)


ANALYSIS_INPUT_CODES = frozenset({41201, 41202, 41206})  # AI 分析要用的水温、pH、溶氧


def _metric_code(row):
    try:
        return int(row.get("metric_code"))
    except (TypeError, ValueError):
        return None


def _water_analysis(tx, unit, now):
    """读本塘最新一条 AI 分析（与小程序、农贸市场导出共用 farm 包的 read_presented）。"""
    return water_analysis.read_presented(tx, unit["unit_id"], now)


def snapshot(
    service, user, station, revision_id, config, unit_id, channel_catalog=None,
    *, repository=None, include_history=True, advice_reader=None,
):
    if type(include_history) is not bool:
        fail("VALIDATION_FAILED", "历史目录选项必须为布尔值", 422)
    actor = _actor(service, user, station)

    def get(tx):
        scope, rows, unit, permissions = _context(
            tx, user, station, revision_id, unit_id, unit_types=("POND", "FIELD")
        )
        if unit["unit_type"] == "FIELD":
            # 选中的是地块：交给地块快照（数据约定 B），不读塘口的通道、历史、设备和增氧建议
            from . import screen_fields

            return screen_fields.build(tx, station, config, scope, rows, unit, permissions)
        now = scope["scope_checked_at"]
        statuses, channels, observations, devices = {}, [], [], []
        telemetry = "iot.telemetry.read" in permissions
        need_catalog = (telemetry and bool(set(config["modules"]) & {"metrics", "trends"})) or (
            "collection.read" in permissions and "devices" in config["modules"]
        )
        selected, unpublished = [], False
        if need_catalog:
            raw_channels = (
                channel_catalog()
                if channel_catalog is not None
                else _bounded_history(
                    tx, "SELECT farm.screen_pond_current_channels(%s) AS items", (unit["unit_id"],)
                )
            )
            selected, unpublished = _channels(
                tx, unit, raw_channels, config, canonical=channel_catalog is None,
            )
        statuses["trends"] = (
            "DISABLED"
            if "trends" not in config["modules"]
            else "FORBIDDEN"
            if not telemetry
            else "NOT_PUBLISHED"
            if unpublished
            else "OK"
            if selected
            else "NO_DATA"
        )
        if telemetry and set(config["modules"]) & {"metrics", "trends"}:
            channels = [_channel_view(row) for row in selected]
        history_channels = []
        if include_history and telemetry and "trends" in config["modules"]:
            try:
                history_channels, history_unpublished = _history_channels(
                    tx, unit, config, now, allow_synthetic=scope["synthetic_observations_allowed"],
                )
                statuses["trends"] = (
                    "OK" if history_channels else "NOT_PUBLISHED" if history_unpublished else "NO_DATA"
                )
            except FarmError as error:
                if error.code != "HISTORY_INDEX_UPDATING":
                    raise
                statuses["trends"] = "UPDATING"
        if "metrics" not in config["modules"]:
            statuses["metrics"] = "DISABLED"
        elif not telemetry:
            statuses["metrics"] = "FORBIDDEN"
        else:
            raw = _telemetry(tx, unit)
            if not isinstance(raw, list) or len(raw) > 10000:
                fail("SCREEN_TELEMETRY_TOO_LARGE", "本塘读数过多，不能截断显示", 422)
            allowed = {_channel_identity(row) for row in selected}
            observations = [
                value
                for row in raw
                if _channel_identity(row) in allowed
                and (
                    value := _reading(
                        row,
                        unit,
                        now,
                        latest_only=True,
                        allow_synthetic=scope["synthetic_observations_allowed"],
                        test_only=scope["test_only"],
                    )
                )
                is not None
            ]
            statuses["metrics"] = "NOT_PUBLISHED" if unpublished else "OK" if observations else "NO_DATA"
        if "devices" not in config["modules"]:
            statuses["devices"] = "DISABLED"
        elif "collection.read" not in permissions:
            statuses["devices"] = "FORBIDDEN"
        else:
            devices = _devices(tx, unit, selected, config)
            statuses["devices"] = "NOT_PUBLISHED" if unpublished else "OK" if devices else "NO_DATA"
        if "alerts" not in config["modules"]:
            statuses["alerts"] = "DISABLED"
        elif "iot.alerts.read" not in permissions:
            statuses["alerts"] = "FORBIDDEN"
        else:
            statuses["alerts"] = "OK"
        alert_page = (
            _alert_page(tx, unit_id=unit_id, station_id=station.station_id)
            if statuses["alerts"] == "OK"
            else None
        )
        alerts = alert_page["items"] if alert_page else []
        metrics = {
            row["metric_code"]: {
                "code": row["metric_code"],
                "name": row.get("name") or "指标待核对",
                "unit": row.get("unit") or "",
            }
            for row in selected
        }
        aeration_advice = None
        if telemetry and advice_reader is not None and "metrics" in config["modules"]:
            from .metadata_repository import MetadataRepositoryError
            from huahai_iot.database import TDengineQueryError
            from .aeration_advice import predict_from_reported_channels, reported_oxygen_channel
            # 站点 + 测点 + 溶氧指标认探头，换网关/通道/资产后仍能匹配。
            if reported_oxygen_channel(station.station_id, selected) is not None:
                try:
                    aeration_advice = predict_from_reported_channels(station, selected, {}, advice_reader, now)
                except (MetadataRepositoryError, TDengineQueryError, TimeoutError, ConnectionError, OSError):
                    statuses["aeration_advice"] = "UNAVAILABLE"
        # 只有水温、pH、溶氧三项都已发布到本塘大屏（selected 里有）时才给 AI 分析，尊重大屏指标白名单
        published_codes = {_metric_code(row) for row in selected}
        analysis = (
            _water_analysis(tx, unit, now)
            if telemetry and "metrics" in config["modules"] and ANALYSIS_INPUT_CODES <= published_codes
            else None
        )
        legacy = screen_pond_legacy.read(tx, unit, repository, config, now)
        statuses.update(legacy["module_status"])
        legacy_alerts, statuses["legacy_alerts"] = screen_legacy_alerts.read(tx, unit, config)
        legacy_observations, statuses["legacy_metrics"] = _legacy_observations(
            tx,
            unit,
            config,
            now,
            telemetry=telemetry,
            allow_synthetic=scope["synthetic_observations_allowed"],
            test_only=scope["test_only"],
        )
        return {
            **scope,
            "unit_id": str(unit_id),
            "unit": unit,
            "retrieved_at": now,
            "observations": observations,
            "channels": channels,
            "history_channels": history_channels,
            "legacy_observations": legacy_observations,
            "legacy_alerts": legacy_alerts,
            "inspections": legacy["inspections"],
            "advice": legacy["advice"],
            "aeration_advice": aeration_advice,
            "water_analysis": analysis,
            "devices": devices,
            "metrics": list(metrics.values())
            if telemetry and set(config["modules"]) & {"metrics", "trends"}
            else [],
            "alerts": alerts,
            "alert_page": alert_page,
            "module_status": statuses,
            "module_messages": {"NOT_PUBLISHED": "尚未加入大屏配置"},
            "summary": {
                "point_count": len({row["point_id"] for row in channels})
                if statuses["metrics"] in {"OK", "NO_DATA", "NOT_PUBLISHED"}
                else None,
                "channel_count": len(channels)
                if statuses["metrics"] in {"OK", "NO_DATA", "NOT_PUBLISHED"}
                else None,
                "gateway_count": sum(row["kind"] == "GATEWAY" for row in devices)
                if statuses["devices"] in {"OK", "NO_DATA", "NOT_PUBLISHED"}
                else None,
                "sensor_count": sum(row["kind"] == "SENSOR" for row in devices)
                if statuses["devices"] in {"OK", "NO_DATA", "NOT_PUBLISHED"}
                else None,
                "active_alert_count": len(alerts) if alert_page and not alert_page["has_more"] else None,
                "critical_alert_count": sum(row["severity"] == "CRITICAL" for row in alerts)
                if alert_page and not alert_page["has_more"]
                else None,
                "basis": "CURRENT_PUBLISHED_UNIT_RESOURCES",
            },
            "unassigned_policy": "NEEDS_REVIEW_NO_BASE_FALLBACK",
            "read_only": True,
        }

    return service.run(actor, station.organization_id, get)


def history_channels(service, user, station, revision_id, config, unit_id, *, start=None, end=None):
    if (start is None) != (end is None):
        fail("VALIDATION_FAILED", "请同时填写历史来源的开始和结束时间", 422)
    if start is not None:
        start, end = _instant(start), _instant(end)
        if not timedelta(0) < end - start <= timedelta(days=31):
            fail("VALIDATION_FAILED", "历史来源范围须在31天以内", 422)
    def get(tx):
        scope, _, unit, permissions = _context(tx, user, station, revision_id, unit_id, HISTORY_UNIT_TYPES)
        now = scope["scope_checked_at"]
        window_start = start if start is not None else now - timedelta(hours=config.get("trend_hours", 24))
        window_end = end if end is not None else now
        state = (
            "DISABLED" if "trends" not in config["modules"]
            else "FORBIDDEN" if "iot.telemetry.read" not in permissions else None
        )
        try:
            items, unpublished = ([], False) if state else _history_channels(
                tx, unit, config, now, allow_synthetic=scope["synthetic_observations_allowed"],
                start=window_start, end=window_end,
            )
        except FarmError as error:
            if error.code != "HISTORY_INDEX_UPDATING":
                raise
            items, unpublished, state = [], False, "UPDATING"
        return {
            **scope, "unit_id": str(unit_id), "retrieved_at": now,
            "time_from": window_start, "time_to": window_end,
            "items": items, "complete": state != "UPDATING", "read_only": True,
            "module_status": state or ("OK" if items else "NOT_PUBLISHED" if unpublished else "NO_DATA"),
        }

    return _run_history_read(service, user, station, revision_id, config, unit_id, get)


def series(
    service,
    user,
    station,
    revision_id,
    config,
    unit_id,
    *,
    start,
    end,
    gateway,
    channel,
    point,
    metric,
    buckets,
    physical=None,
    asset=None,
    output_unit=None,
    unregistered_source=False,
):
    if unregistered_source and physical is not None:
        fail("VALIDATION_FAILED", "未登记实物的历史来源不能同时指定实物编号", 422)
    start, end = _instant(start), _instant(end)
    if not timedelta(0) < end - start <= timedelta(days=7) or not 12 <= buckets <= 96:
        fail("VALIDATION_FAILED", "大屏趋势范围须在7天以内，分段为12至96", 422)
    def get(tx):
        scope, _, unit, permissions = _context(tx, user, station, revision_id, unit_id, HISTORY_UNIT_TYPES)
        state = (
            "DISABLED"
            if "trends" not in config["modules"]
            else "FORBIDDEN"
            if "iot.telemetry.read" not in permissions
            else None
        )
        refs = published_refs(tx, unit["unit_id"], config)
        if state is None and (
            (refs and (str(gateway), channel) not in refs)
            or (config["metric_codes"] and metric not in config["metric_codes"])
        ):
            state = "NOT_PUBLISHED"
        try:
            def one(source):
                return _telemetry(
                    tx, unit, start=start, end=end, gateway=source["gateway_id"],
                    channel=source["channel_id"], metric=metric, point=source["point_id"],
                    physical=physical, asset=source["asset_id"], output_unit=output_unit,
                    unregistered_source=unregistered_source, buckets=buckets,
                )

            asked = {
                "gateway_id": gateway, "channel_id": channel, "point_id": point, "asset_id": asset,
                "metric_code": metric, "physical_asset_id": physical, "unit": output_unit,
            }
            # 只发布了其中几个通道的大屏，没发布的那段不接上
            rows = [] if state else one(asked) if unregistered_source else probe_history.read(
                tx, unit["unit_id"], _milliseconds(start), _milliseconds(end), buckets, asked, one,
                lambda source: not refs or (str(source["gateway_id"]), source["channel_id"]) in refs,
            )
        except FarmError as error:
            if error.code != "HISTORY_INDEX_UPDATING":
                raise
            rows, state = [], "UPDATING"
        if not isinstance(rows, list) or len(rows) > buckets:
            fail("SCREEN_TELEMETRY_TOO_LARGE", "本塘趋势过多，不能截断显示", 422)
        now = scope["scope_checked_at"]
        values = [
            value
            for row in rows
            if str(row.get("point_id")) == str(point)
            and str(row.get("gateway_id")) == str(gateway)
            and row.get("channel_id") == channel
            and row.get("metric_code") == metric
            and (
                physical is None
                or str((row.get("collection_provenance") or {}).get("physical_asset_id")) == str(physical)
            )
            and (
                not unregistered_source
                or (row.get("collection_provenance") or {}).get("physical_asset_id") is None
            )
            and (asset is None or row.get("asset_id") == asset)
            and (output_unit is None or (row.get("unit") or "") == output_unit)
            and start <= _instant(row.get("observed_at")) < end
            and (
                value := _reading(
                    row,
                    unit,
                    now,
                    allow_synthetic=scope["synthetic_observations_allowed"],
                    test_only=scope["test_only"],
                )
            )
            is not None
        ]
        # 历史读数不套用探头移走后另一塘的当前名称。
        values = [{**row, "point_name": None} for row in values]
        return {
            **scope,
            "unit_id": str(unit_id),
            "items": values,
            "read_only": True,
            "unit_status": unit["status"],
            "requested_identity": {
                "point_id": str(point),
                "metric_code": metric,
                "gateway_id": str(gateway),
                "channel_id": channel,
                "physical_asset_id": str(physical) if physical else None,
                "asset_id": asset,
                "output_unit": output_unit,
                "unregistered_source": unregistered_source,
            },
            "module_status": state or ("OK" if values else "NO_DATA"),
            "complete": state != "UPDATING",
            "sampling": "LAST_OBSERVATION_PER_BUCKET",
            "aggregation_method": "LAST_OBSERVATION_PER_BUCKET",
            "aggregated": False,
            "has_more": False,
            "truncated": False,
            "storage_source": "CHANNEL_DURABLE_PROJECTION",
            "tdengine_queried": False,
        }

    return _run_history_read(service, user, station, revision_id, config, unit_id, get)
