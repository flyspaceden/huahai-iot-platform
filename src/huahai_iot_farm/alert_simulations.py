"""隔离历史试算；当前假设与当时方案使用不同输入契约，不改正式预警。"""

import json
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from . import alert_rule_center as center
from . import alert_rule_history as history
from . import alert_weather, alert_weather_observed, models
from .repository import digest, fail, serializable
from .rule_engine import MAX_OBSERVATIONS, instant


class HistoricalSimulationCreate(models.Command):
    mode: Literal["AS_WAS"]
    rule_id: UUID
    unit_ids: list[UUID] = Field(min_length=1, max_length=20)
    start_at: datetime
    end_at: datetime
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def valid_period(self):
        if self.start_at.tzinfo is None or self.end_at.tzinfo is None:
            raise ValueError("试算时间必须含时区")
        if not timedelta(0) < self.end_at - self.start_at <= timedelta(days=7):
            raise ValueError("试算时间范围必须大于0且不超过7天")
        if self.end_at > datetime.now(UTC):
            raise ValueError("历史试算结束时间不能晚于当前时间")
        if len(set(self.unit_ids)) != len(self.unit_ids):
            raise ValueError("试算塘口不能重复")
        return self


def options(tx):
    center.require(tx, "iot.alert_simulations.run")
    center._read_rule_permission(tx)
    units = center._units(tx)
    identities = [str(unit["unit_id"]) for unit in units]
    rows = tx.all(
        "SELECT r.rule_id,h.title,ARRAY(SELECT DISTINCT value FROM farm.company_alert_rule_versions v "
        "CROSS JOIN LATERAL jsonb_array_elements_text(v.definition->'unit_ids') value "
        "WHERE v.organization_id=r.organization_id AND v.rule_id=r.rule_id "
        "AND value=ANY(%s::text[]) ORDER BY value) AS unit_ids "
        "FROM farm.company_alert_rules r JOIN LATERAL(SELECT v.definition->>'title' AS title "
        "FROM farm.company_alert_rule_versions v WHERE v.organization_id=r.organization_id "
        "AND v.rule_id=r.rule_id AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(v.definition->'unit_ids') u "
        "WHERE u=ANY(%s::text[])) ORDER BY v.version DESC LIMIT 1) h ON true "
        "WHERE r.organization_id=%s ORDER BY r.rule_id LIMIT 1001",
        (identities, identities, tx.org),
    )
    if len(rows) > 1000:
        fail("DEPENDENCY_NOT_READY", "可试算历史规则超过当前读取上限，请缩小授权范围", 422)
    return {
        "items": rows,
        "unit_options": [
            {key: row[key] for key in ("unit_id", "station_id", "name", "code", "base_name")} for row in units
        ],
        "permissions": {"can_run": True},
    }


def _definitions(bundle):
    return bundle["input_definitions"]


def _weather_versions(bundle, first, last):
    rows = bundle["rows"].get("weather", [])
    prior = [row for row in rows if instant(row["updated_at"]) <= first]
    selected = [max(prior, key=lambda row: (instant(row["updated_at"]), row["version"]))] if prior else []
    selected += [row for row in rows if first < instant(row["updated_at"]) <= last]
    return sorted({row["version"] for row in selected})


def _inputs(tx, bundle, starts, last):
    unit_id, station_id = bundle["unit_id"], bundle["station_id"]
    families = set(bundle["input_family"])
    rows, unavailable = [], set()
    weather_families = families & {"WEATHER_OBSERVED", "WEATHER_FORECAST"}
    if weather_families:
        tx.require("iot.weather.read")
    if "WATER" in families:
        selectors = center.observation_selectors(
            (leaf for definition in bundle["input_definitions"] for leaf in center.leaves(definition["condition"])),
            "WATER",
        )
        metric_codes = sorted({code for code, _point, _channel in selectors})
        if len(metric_codes) > 64:
            values, truncated = [], True
        else:
            values, truncated = center._simulation_inputs(
                lambda start, end: center.live_observations(tx, unit_id, start, end, metric_codes, selectors),
                starts["WATER"], last, limit=MAX_OBSERVATIONS,
            )
        rows.extend(values)
        if truncated:
            unavailable.add("WATER")
    first = min((starts[family] for family in weather_families), default=last)
    versions = _weather_versions(bundle, first, last)
    if len(versions) > 32:
        unavailable.update(weather_families)
    else:
        if "WEATHER_OBSERVED" in weather_families:
            observed = []
            for version in versions:

                def read(start, end, selected=version):
                    result = alert_weather_observed.observed_inputs(
                        tx, station_id, unit_id, start, end, source_version=selected
                    )
                    return result["items"], result["has_more"]

                values, truncated = center._simulation_inputs(read, starts["WEATHER_OBSERVED"], last)
                observed.extend(values)
                if truncated or len(observed) > 2000:
                    unavailable.add("WEATHER_OBSERVED")
                    break
            rows.extend(observed[:2000])
        if "WEATHER_FORECAST" in weather_families and versions:
            result = alert_weather.replay_inputs(
                tx, station_id, unit_id, starts["WEATHER_FORECAST"], last, source_versions=versions
            )
            rows.extend(result["items"][:2000])
            if result["has_more"] or len(result["items"]) > 2000:
                unavailable.add("WEATHER_FORECAST")
    # 窄RPC已证明采样时塘归属；保留“现在是否仍绑定”的原字段，不改入库事实。
    return [
        {
            **row,
            "source_current_at_query": row.get("current_source"),
            "current_source": True,
            "historical_attribution": True,
        }
        for row in rows
    ], unavailable


def create(tx, body):
    center.require(tx, "iot.alert_simulations.run")
    tx.require("iot.telemetry.read")
    historical = isinstance(body, HistoricalSimulationCreate)
    if historical:
        center._read_rule_permission(tx)
        definition = None
    else:
        definition = center.normalized(tx, body.definition)
        if not set(map(str, body.unit_ids)) <= set(map(str, definition["unit_ids"])):
            fail("VALIDATION_FAILED", "试算塘口必须属于规则适用范围", 422)
    for unit_id in body.unit_ids:
        tx.resource("unit", unit_id)

    def apply():
        budget = {"evaluations": 0, "segments": 0}
        units = []
        for unit_id in body.unit_ids:
            bundle = (
                history.load_history(tx, unit_id, body.start_at, body.end_at, rule_id=body.rule_id)
                if historical
                else history.load_hypothesis_history(tx, unit_id, body.start_at, body.end_at, definition)
            )
            definitions = _definitions(bundle)
            if not definitions or bundle["truncated"]:
                units.append(
                    {
                        "unit_id": unit_id,
                        "sample_count": 0,
                        "segments": [],
                        "result": {
                            "truth": "UNKNOWN",
                            "missing": ["当时方案未启用或历史依据不完整"],
                            "history_context": history.context_at(bundle, body.end_at),
                        },
                        "history_snapshot": bundle,
                        "history_snapshot_hash": digest(bundle),
                        "input_snapshot": [],
                        "input_snapshot_hash": digest([]),
                    }
                )
                continue
            replay_start = instant(bundle["recommended_replay_start_at"])
            starts = {
                source: min(
                    center._simulation_context_start(value, replay_start, source) for value in definitions
                )
                for source in bundle["input_family"]
            }
            first = min(starts.values(), default=replay_start)
            if body.end_at - first > timedelta(days=14):
                fail("VALIDATION_FAILED", "所需历史上下文超过14天，请缩短试算区间或统计窗口", 422)
            inputs, unavailable = _inputs(tx, bundle, starts, body.end_at)
            result, segments, count = center._simulation_replay(
                definitions[0],
                inputs,
                start_at=body.start_at,
                end_at=body.end_at,
                unit_id=unit_id,
                truncated="WATER" in unavailable,
                baselines={},
                unavailable_sources=unavailable,
                budget=budget,
                history_bundle=bundle,
                replay_start_at=replay_start,
            )
            units.append(
                {
                    "unit_id": unit_id,
                    "sample_count": len(inputs),
                    "evaluation_count": count,
                    "context_start_at": first,
                    "segments": segments,
                    "result": result,
                    "truncated": bool(unavailable),
                    "historical_attribution": True,
                    "history_snapshot": bundle,
                    "history_snapshot_hash": digest(bundle),
                    "input_snapshot": inputs,
                    "input_snapshot_hash": digest(inputs),
                }
            )
        report = {
            "test_only": True,
            "formal_events_written": 0,
            "outbox_written": 0,
            "units": units,
            "warnings": [
                "按当时配置与后来确认的实际来源阶段回放" if historical else "当前假设不代表当时实际使用的方案"
            ],
        }
        stored_definition = definition or {
            "rule_id": str(body.rule_id),
            "title": "按当时配置回放",
            "unit_ids": list(map(str, body.unit_ids)),
        }
        if len(json.dumps(serializable(report), ensure_ascii=False).encode()) > 16_000_000:
            fail("VALIDATION_FAILED", "试算结果过大，请减少塘口或缩短区间", 422)
        return tx.insert(
            "alert_simulations",
            {
                "organization_id": tx.org,
                "simulation_id": uuid4(),
                "definition": Jsonb(stored_definition),
                "unit_ids": body.unit_ids,
                "start_at": body.start_at,
                "end_at": body.end_at,
                "mode": body.mode,
                "status": "COMPLETED",
                "report": Jsonb(serializable(report)),
                "created_by": tx.actor,
                "reason": body.reason,
            },
        )

    return tx.command("alert-simulation-create", body, apply)
