"""Read existing IoT facts through the private, unit-scoped farm RPCs."""
from __future__ import annotations

import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from huahai_iot_farm import history_projection, probe_history
from huahai_iot_farm.iot_history import read_history
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository, Tx

from .farm_water_monitor_read import read_water_monitor


def _instant(value: Any, default: datetime) -> datetime:
    if value is None:
        return default
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone required")
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise FarmError("VALIDATION_FAILED", "查询时间必须包含时区", 422) from exc


def _history_source(params):
    def unique_object(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("duplicate source field")
        return value

    try:
        raw = params["source"]
        if not isinstance(raw, str) or len(raw) > 4096:
            raise ValueError("source JSON required")
        value = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(value, dict) or set(value) != {
            "gateway_id", "channel_id", "point_id", "metric_code", "physical_asset_id", "asset_id", "unit",
        }:
            raise ValueError("complete source required")
        for key in ("gateway_id", "point_id", "physical_asset_id"):
            if value[key] is None and key != "gateway_id":
                continue
            if not isinstance(value[key], str):
                raise ValueError("UUID required")
            value[key] = str(UUID(value[key]))
        if not isinstance(value["channel_id"], str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value["channel_id"],
        ):
            raise ValueError("channel required")
        if type(value["metric_code"]) is not int or not 10000 <= value["metric_code"] <= 99999:
            raise ValueError("metric required")
        for key, maximum in (("asset_id", 128), ("unit", 64)):
            if value[key] is not None:
                if not isinstance(value[key], str) or len(value[key]) > maximum or "\x00" in value[key]:
                    raise ValueError("source text invalid")
                value[key].encode("utf-8")
        if "gateway_id" in params and UUID(params["gateway_id"]) != UUID(value["gateway_id"]):
            raise ValueError("gateway conflict")
        if "channel_id" in params and params["channel_id"] != value["channel_id"]:
            raise ValueError("channel conflict")
        return value
    except (ValueError, TypeError, KeyError) as exc:
        raise FarmError("VALIDATION_FAILED", "历史来源信息无效，请刷新来源列表后重新选择", 422) from exc


class FarmIotReader:
    def __init__(self, connect_factory):
        self.connect_factory = connect_factory
        self.pagination_key = secrets.token_bytes(32)
        # 全平台“详细用药”开关读取：(actor, organization_id) -> bool；测试里可替换
        self.drug_detail_enabled = self._read_drug_detail_enabled

    def _read_drug_detail_enabled(self, actor: dict, organization_id: str) -> bool:
        from huahai_iot_farm import drug_detail_switch

        return PostgresFarmRepository(self.connect_factory).run(
            actor["user_id"], organization_id, drug_detail_switch.enabled, read_only=True
        )

    @staticmethod
    def _joined(tx, unit_id, since, until, buckets, asked, one):
        if "physical_asset_id" in asked and asked["physical_asset_id"] is None:
            return one(asked)  # 指明要查没登记实物的来源，不接别的
        return probe_history.read(tx, unit_id, since, until, buckets, asked, one)

    @staticmethod
    def _series(connection, unit_id, source, gateway, channel, since, until, buckets):
        def one(asked):
            if source is None:
                return tx.one(
                    "SELECT farm.iot_unit_telemetry(%s,%s,%s,%s,%s,%s,%s,%s) AS rows",
                    (unit_id, None, since, until, False, asked["gateway_id"], asked["channel_id"], buckets),
                )["rows"]
            return tx.one(
                "SELECT farm.iot_unit_source_telemetry(%s,%s,%s,%s,%s) AS rows",
                (unit_id, Jsonb(asked), since, until, buckets),
            )["rows"]

        with connection.cursor(row_factory=dict_row) as cursor:
            tx = Tx(cursor)
            return FarmIotReader._joined(
                tx, unit_id, since, until, buckets,
                source or {"gateway_id": gateway, "channel_id": channel}, one,
            )

    def __call__(self, actor: dict, organization_id: str, unit: dict | None,
                 kind: str, params: dict) -> dict:
        if kind == "knowledge":
            from . import pathogen_guide

            content = json.loads((Path(__file__).parent / "data" / "aquatic_feed_knowledge.json").read_text())
            sources = {source["id"]: source for source in content["sources"]}
            return {"items": [{**topic, "content": "\n".join(topic["facts"]),
                                "version": content["version"], "reviewed_on": content["reviewed_on"],
                                "source_details": [sources[key] for key in topic["sources"]]}
                               for topic in content["topics"]],
                    "version": content["version"], "mode": "KNOWLEDGE_ONLY", "policy": content["policy"],
                    "read_only": True, "next_cursor": None, "has_more": False,
                    "pathogens": pathogen_guide.build(self.drug_detail_enabled(actor, organization_id) is True)}
        if unit is None and kind not in {"station_alerts", "station_water_monitor"}:
            raise FarmError("DEPENDENCY_NOT_READY", "此项读取需要已授权的生产单元", 409)
        if unit is not None and str(unit["organization_id"]) != str(organization_id):
            raise FarmError("SCOPE_FORBIDDEN", "公司上下文不匹配", 403)
        station_id = unit["station_id"] if unit else params.get("station_id")
        scopes = actor.get("iam_stations")
        if scopes is not None and str(station_id) not in scopes:
            highest = PostgresFarmRepository(self.connect_factory).run(
                actor["user_id"], organization_id, lambda tx: tx.is_company_permission_owner(), read_only=True
            )
            if not highest:
                raise FarmError("SCOPE_FORBIDDEN", "不在后台基地授权范围", 403)
        if kind in {"water_monitor", "station_water_monitor"}:
            return read_water_monitor(self.connect_factory, actor, organization_id, unit, params)
        now = datetime.now(UTC)
        if kind in {"alerts", "station_alerts", "advice"}:
            history = read_history(
                self.connect_factory, self.pagination_key, actor, organization_id, unit, kind, params,
            )
            return {**history, "unit_id": str(unit["unit_id"]) if unit else None,
                    "station_id": str(station_id), "as_of": now.isoformat(), "read_only": True,
                    "sampling": None, "storage_source": "IOT_RECORDS", "tdengine_queried": False}
        since = until = None
        gateway = channel = None
        source = None
        metric_names = {}
        try:
            buckets = int(params.get("buckets", 200))
        except (ValueError, TypeError) as exc:
            raise FarmError("VALIDATION_FAILED", "趋势分段数量不正确", 422) from exc
        if not 1 <= buckets <= 500:
            raise FarmError("VALIDATION_FAILED", "趋势最多500段", 422)
        if kind in {"series", "history_channels"}:
            start = _instant(params.get("time_from"), now - timedelta(hours=24))
            end = _instant(params.get("time_to"), now)
            if not start < end or end - start > timedelta(days=31):
                raise FarmError("VALIDATION_FAILED", "趋势时间范围应在31天以内", 422)
            epoch = datetime(1970, 1, 1, tzinfo=UTC)
            since, until = ((value - epoch) // timedelta(milliseconds=1) for value in (start, end))
            if not 0 <= since < until <= 4102444800000:
                raise FarmError("VALIDATION_FAILED", "请选择1970年至2100年内的有效查询时间", 422)
            if kind == "series" and "source" in params:
                source = _history_source(params)
                gateway, channel = source["gateway_id"], source["channel_id"]
            elif kind == "series" or "gateway_id" in params or "channel_id" in params:
                channel = params.get("channel_id")
                try:
                    gateway = str(UUID(params["gateway_id"]))
                except (ValueError, KeyError, TypeError) as exc:
                    raise FarmError("VALIDATION_FAILED", "请选择有效通道", 422) from exc
                if not isinstance(channel, str) or not re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", channel,
                ):
                    raise FarmError("VALIDATION_FAILED", "请选择有效通道", 422)
        indexed = None
        with self.connect_factory() as connection:
            connection.execute("SELECT set_config('farm.actor_id',%s,true),"
                               "set_config('farm.organization_id',%s,true)",
                               (str(actor["user_id"]), str(organization_id)))
            try:
                if (kind == "history_channels" or source is not None) and str(unit["unit_id"]) == history_projection.TRIAL_UNIT_ID:
                    try:
                        with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
                            tx = Tx(cursor)
                            indexed = (
                                history_projection.read_catalog(tx, unit["unit_id"], since, until)
                                if kind == "history_channels" else
                                self._joined(
                                    tx, unit["unit_id"], since, until, buckets, source,
                                    lambda asked: history_projection.read_exact_series(
                                        tx, unit["unit_id"], asked, since, until, buckets
                                    ),
                                )
                            )
                    except psycopg.errors.RaiseException as error:
                        if kind != "history_channels" or gateway is None or error.diag.message_primary != "HUAI_REASON:SCREEN_POND_CHANNEL_LIMIT":
                            raise
                        # 旧接口允许在超过整塘上限时单查一个通道。
                        indexed = None
                    if indexed and indexed.get("reason_code") == "HISTORY_INDEX_NOT_INSTALLED":
                        indexed = None
                if indexed is not None:
                    rows = indexed["items"]
                    maximum = 1000
                    if kind == "history_channels" and gateway is not None:
                        rows = [row for row in rows if row.get("gateway_id") == gateway and row.get("channel_id") == channel]
                elif kind == "history_channels":
                    if gateway is None:
                        rows = connection.execute(
                            "SELECT farm.screen_pond_history_channels(%s,%s,%s)",
                            (unit["unit_id"], since, until),
                        ).fetchone()[0]
                    else:
                        rows = connection.execute(
                            "SELECT farm.screen_pond_history_channels(%s,%s,%s,%s,%s)",
                            (unit["unit_id"], since, until, gateway, channel),
                        ).fetchone()[0]
                    maximum = 1000
                elif kind == "series":
                    rows = self._series(connection, unit["unit_id"], source, gateway, channel, since, until, buckets)
                    maximum = 1000
                elif kind == "snapshot":
                    rows = connection.execute(
                        "SELECT farm.iot_unit_telemetry(%s,%s,%s,%s,%s,%s,%s,%s)",
                        (unit["unit_id"], None, since, until, True, gateway, channel, buckets),
                    ).fetchone()[0]
                    maximum = 10000
                    if rows:
                        definitions = connection.execute("SELECT iot.runtime_metric_catalog()").fetchone()[0]
                        metric_names = {metric["code"]: metric["name"] for metric in definitions}
                else:
                    raise FarmError("DEPENDENCY_NOT_READY", "该物联网读取接口尚未配置", 503)
                if kind == "history_channels" and gateway is None:  # 单查一个通道的照旧按通道给
                    with connection.cursor(row_factory=dict_row) as cursor:
                        rows = probe_history.merge_catalog(Tx(cursor), rows)
            except psycopg.errors.RaiseException as error:
                reason = error.diag.message_primary
                errors = {
                    "HUAI_REASON:SCREEN_SOURCE_IDENTITY_REQUIRED": (
                        "SCREEN_SOURCE_IDENTITY_REQUIRED",
                        "该通道在所选时段有多个历史来源，暂不能合并显示趋势", 409),
                    "HUAI_REASON:RESOURCE_NOT_FOUND": ("RESOURCE_NOT_FOUND", "资源不存在或当前不可访问", 404),
                    "HUAI_REASON:VALIDATION_FAILED": (
                        "VALIDATION_FAILED", "历史来源或查询范围不符合要求", 422),
                    "HUAI_REASON:SCREEN_POND_CHANNEL_LIMIT": (
                        "SCREEN_POND_CHANNEL_LIMIT",
                        "历史来源过多，暂无法完整读取，请联系管理员核对", 422),
                }
                if reason in errors:
                    raise FarmError(*errors[reason]) from error
                raise
            except psycopg.errors.UndefinedFunction as error:
                raise FarmError("DEPENDENCY_NOT_READY", "物联网历史来源接口尚未就绪", 503) from error
            except psycopg.errors.QueryCanceled as error:
                raise FarmError("TELEMETRY_READ_UNAVAILABLE", "历史数据读取超时，请稍后重试", 503) from error
        if indexed is not None:
            # 等派生任务提交后，再向页面报告索引尚未就绪。
            history_projection.complete_items(indexed)
        if not isinstance(rows, list) or kind == "history_channels" and len(rows) > maximum:
            raise FarmError("TELEMETRY_READ_UNAVAILABLE", "历史来源目录不完整，请重试", 503)
        readings = []
        for row in rows[:maximum]:
            if kind in {"snapshot", "series"}:
                original = row["original"]
                observed = _instant(row["observed_at"], now)
                if kind == "snapshot" and row.get("metric_code") in metric_names:
                    row = {**row, "metric_name": metric_names[row["metric_code"]]}
                readings.append({**row, **original, "value": original["value_text"],
                                 "freshness_seconds": max(0, int((now - observed).total_seconds())),
                                 "read_only": True})
            else:
                readings.append({**row, "read_only": True})
        return {"items": readings, "next_cursor": None, "has_more": False,
                **({"complete": True} if kind == "history_channels" else {}),
                "truncated": len(rows) > maximum,
                "unit_id": str(unit["unit_id"]) if unit else None, "station_id": str(station_id),
                "as_of": now.isoformat(), "read_only": True,
                "sampling": "LAST_OBSERVATION_PER_BUCKET" if kind == "series" else None,
                "storage_source": (
                    "CHANNEL_DURABLE_PROJECTION"
                    if kind in {"snapshot", "series", "history_channels"} else "IOT_RECORDS"),
                "tdengine_queried": False}
