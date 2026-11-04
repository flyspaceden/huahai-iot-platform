"""有界公司规则评价；由既有worker显式调用，不启动通知或设备控制。"""

import logging
from datetime import datetime, timedelta
from heapq import heappop, heappush
from uuid import uuid4

from psycopg.types.json import Jsonb

from . import alert_rule_center as center
from . import alert_weather, pond_alerts
from .repository import FarmError, digest, serializable


def _unknown(reason):
    return {
        "truth": "UNKNOWN",
        "missing": [reason],
        "evidence": [],
        "observed_at": None,
        "input_fingerprint": None,
    }


def _applicability(tx, unit_id, definition):
    if not definition.get("species_ids") and not definition.get("standard_ids"):
        return True, None
    row = tx.one(
        "SELECT entries,updated_at FROM farm.pond_species_alerts WHERE organization_id=%s AND unit_id=%s",
        (tx.org, unit_id),
    )
    if not row:
        return False, None
    return bool(center.matching_entries(row["entries"], definition)), row["updated_at"]


def _matched_sources(tx, unit_id, definition):
    from . import species_alerts

    row = species_alerts._row(tx, unit_id)
    _, standards = species_alerts._catalog(tx)
    entries = species_alerts._enrich(row["entries"] if row else [], standards)
    return [
        {
            key: entry.get(key)
            for key in (
                "entry_id",
                "species_id",
                "species_name",
                "stage_name",
                "standard_id",
                "standard_version",
                "source_label",
                "arrival_at",
                "source_issue",
            )
        }
        | {"protection_version": row["version"]}
        for entry in center.matching_entries(entries, definition)
    ]


def _requires_forecast(result):
    if type(result.get("requires_forecast")) is bool:
        return result["requires_forecast"]
    return any(
        row.get("condition", {}).get("source") == "WEATHER_FORECAST"
        for row in center.supporting_results(result)
    )


def _event(tx, rule, unit, result, action, now, definition, policy, *, drill=None, history=None):
    rule_id, unit_id = rule["rule_id"], unit["unit_id"]
    fingerprint = digest(
        ["company-rule", str(rule_id), str(unit_id), rule["active_version"], False]
        if drill is None
        else [
            "company-rule-drill",
            str(drill.manifest.run_id),
            str(rule_id),
            str(unit_id),
            rule["active_version"],
            True,
        ]
    )
    if history is not None:
        fingerprint = digest(
            [
                "company-rule-completed",
                str(rule_id),
                str(unit_id),
                rule["active_version"],
                history["episode_key"],
            ]
        )
        if action == "OPEN":
            overlap = tx.one(
                """SELECT * FROM farm.pond_alert_events e WHERE organization_id=%s AND unit_id=%s
AND rule_id=%s AND rule_version=%s AND NOT test_only
AND (CASE WHEN evidence->>'history_only'='true' OR evidence->>'completed_on_discovery'='true'
 THEN triggered_at ELSE
 coalesce(nullif(evidence#>>'{condition_result,clock_at}','')::timestamptz,
 nullif(evidence#>>'{condition_result,observed_at}','')::timestamptz,observed_at,triggered_at) END)<%s
AND (status='ACTIVE' OR (CASE WHEN evidence->>'history_only'='true'
 OR evidence->>'completed_on_discovery'='true'
 THEN recovered_at ELSE
 coalesce(nullif(evidence#>>'{recovery_result,clock_at}','')::timestamptz,
 nullif(evidence#>>'{recovery_result,observed_at}','')::timestamptz,recovered_at,updated_at) END)>%s)
ORDER BY CASE WHEN evidence->>'history_only'='true' THEN 1 ELSE 0 END,triggered_at LIMIT 1 FOR UPDATE""",
                (tx.org, unit_id, rule_id, rule["active_version"], history["end"], history["start"]),
            )
            if overlap:
                if (
                    overlap["evidence"].get("history_only")
                    and overlap["status"] == "RECOVERED"
                    and (
                        history["start"] < overlap["triggered_at"] or history["end"] > overlap["recovered_at"]
                    )
                ):
                    extension = {
                        "previous_interval": {
                            "start": overlap["triggered_at"],
                            "end": overlap["recovered_at"],
                        },
                        "opening_result": result,
                        "recovery_result": history.get("recovery_result"),
                        "expanded_at": now,
                    }
                    tx.execute(
                        "UPDATE farm.pond_alert_events SET triggered_at=least(triggered_at,%s),"
                        "recovered_at=greatest(recovered_at,%s),"
                        "evidence=jsonb_set(evidence,'{historical_extensions}',coalesce(evidence->'historical_extensions','[]'::jsonb)||%s),"
                        "updated_at=%s,revision=revision+1 WHERE organization_id=%s AND event_id=%s",
                        (
                            history["start"],
                            history["end"],
                            Jsonb(serializable([extension])),
                            now,
                            tx.org,
                            overlap["event_id"],
                        ),
                    )
                return
    event_at = pond_alerts.instant(history["at"]) if history is not None else now
    old = tx.one(
        "SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND fingerprint=%s "
        + (
            "ORDER BY triggered_at DESC,event_id DESC LIMIT 1 FOR UPDATE"
            if history is not None
            else "AND status='ACTIVE' FOR UPDATE"
        ),
        (tx.org, fingerprint),
    )
    if history is not None and old and old["status"] == "RECOVERED":
        return
    if action == "RECOVER":
        if old:
            # 触发证据保持冻结，恢复另存，不覆盖为当前配置。
            tx.execute(
                "UPDATE farm.pond_alert_events SET status='RECOVERED',recovered_at=%s,updated_at=%s,"
                "revision=revision+1,evidence=evidence||%s WHERE organization_id=%s AND event_id=%s",
                (event_at, now, Jsonb({"recovery_result": serializable(result)}), tx.org, old["event_id"]),
            )
        return
    kind = "FORECAST" if _requires_forecast(result) else "RULE"
    observed_at = pond_alerts.instant(
        (result.get("forecast_issued_at") or result.get("observed_at"))
        if kind == "FORECAST"
        else (result.get("clock_at") if result.get("clock_mode") == "OBSERVATION" else None)
        or result.get("observed_at")
    )
    previous_event_id = None
    if old and old["alert_type"] != kind:
        previous_event_id = old["event_id"]
        # 来源类别变更另记当前事实；退役不冒充恢复，旧触发证据及个人mute保持原事件。
        tx.execute(
            "UPDATE farm.pond_alert_events SET status='RETIRED',updated_at=%s,revision=revision+1,"
            "evidence=evidence||%s WHERE organization_id=%s AND event_id=%s",
            (
                now,
                Jsonb({"retired_reason": "SUPPORT_SOURCE_CHANGED", "next_support_type": kind}),
                tx.org,
                previous_event_id,
            ),
        )
        old = None
    if old:
        old = tx.one(
            "UPDATE farm.pond_alert_events SET evidence=evidence||%s,"
            "observed_at=%s,updated_at=%s,revision=revision+1 "
            "WHERE organization_id=%s AND event_id=%s RETURNING *",
            (
                Jsonb(
                    serializable(
                        {
                            "latest_condition_result": result,
                            "latest_source_versions": result.get("source_versions", []),
                        }
                    )
                ),
                observed_at,
                now,
                tx.org,
                old["event_id"],
            ),
        )
        if drill is None and (history is None or history.get("notify")):
            pond_alerts._outbox(tx, old, policy, now)
        return
    supporting = [
        item.get("condition") for item in center.supporting_results(result) if item.get("condition")
    ]
    first = next(
        leaf
        for leaf in supporting + center.leaves(definition["condition"])
        if pond_alerts.get_metric(leaf.get("metric_code")) is not None
    )
    bound = pond_alerts.get_metric(first["metric_code"])
    metric = {"label": bound.name, "unit": bound.unit}
    title = f"{unit['base_name']} · {unit.get('code') or unit['name']}号塘 · {definition['title']}"
    evidence = {
        "condition_result": serializable(result),
        "previous_event_id": str(previous_event_id) if previous_event_id else None,
        "_company_rule": {**definition, "unit_ids": [str(unit_id)]},
        "_company_rule_hash": digest(definition),
        "company_rule_version": rule["active_version"],
        "rule_metric_bindings": rule.get("active_metric_bindings"),
        "evaluated_metric_bindings": result.get("metric_bindings"),
        "source_versions": result.get("source_versions", []),
        "matched_sources": _matched_sources(tx, unit_id, definition),
        "current_source": True,
        "baseline_versions": [
            {"baseline_id": leaf["baseline_id"], "version": leaf["baseline_version"]}
            for leaf in center.leaves(definition["condition"])
            if leaf["statistic"] == "DEVIATION_PERCENT"
        ],
    }
    if drill is not None:
        evidence["drill"] = drill.metadata()
    if history is not None:
        evidence.update(
            history_only=not history.get("notify", False),
            completed_on_discovery=True,
            discovered_at=now.isoformat(),
            historical_episode_key=history["episode_key"],
        )
        if not history.get("notify"):
            evidence["notification_suppressed_reason"] = "LATE_RECOVERED_INPUTS"
    event = tx.insert(
        "pond_alert_events",
        {
            "event_id": uuid4(),
            "organization_id": tx.org,
            "unit_id": unit_id,
            "station_id": unit["station_id"],
            "rule_id": rule_id,
            "rule_version": rule["active_version"],
            "fingerprint": fingerprint,
            "alert_type": kind,
            "severity": definition["severity"],
            "status": "ACTIVE",
            "metric_code": first["metric_code"],
            "metric_label": metric["label"],
            "value": None,
            "unit": metric["unit"],
            "threshold_text": definition["title"],
            "base_name": unit["base_name"],
            "pond_code": unit.get("code") or "",
            "pond_name": unit["name"],
            "title": title,
            "message": title,
            "source_type": (
                "TEST_GENERATOR"
                if drill is not None
                else "WEATHER_FORECAST"
                if kind == "FORECAST"
                else "DEVICE"
            ),
            "test_only": drill is not None,
            "evidence": Jsonb(evidence),
            "triggered_at": event_at,
            "observed_at": observed_at,
            "updated_at": now,
        },
    )
    if drill is None and (history is None or history.get("notify")):
        pond_alerts._outbox(tx, event, policy, now)


def evaluate(tx, *, now=None, test_only=False):
    _permission(tx)
    now = pond_alerts._now(now)
    # 正式规则不会把测试事实写入正式状态/事件/发件箱。
    if test_only:
        return {"evaluated_rules": 0, "evaluated_units": 0, "test_only": True, "has_more": False}
    return _evaluate(tx, now=now)


def evaluate_drill(tx, manifest, step):
    """仅由本地runner传入服务端清单；不接受HTTP采样，不启动发件或控制。"""
    from .alert_drills import execute

    return execute(
        tx, manifest, step, lambda context: _evaluate(tx, now=context.step.evaluated_at, drill=context)
    )


def _prepare_day_range(definition, inputs, *, now, unit_id, organization_id, unavailable, truncated):
    from . import rule_engine

    condition = definition.get("condition", {})
    if (condition.get("op") != "compare" or condition.get("source") != "WATER"
            or condition.get("statistic") != "DAY_RANGE" or unavailable or truncated
            or definition.get("time_window") or not inputs or len(inputs) > rule_engine.MAX_OBSERVATIONS):
        return None
    rows, identities, previous = [], set(), None
    for row, _key, entered in inputs:
        if (entered is None or previous is not None and entered < previous
                or str(row.get("unit_id")) != str(unit_id) or row.get("current_source") is not True
                or row.get("source_type") != "DEVICE" or row.get("test_only")
                or row.get("source_version") is not None or row.get("historical_attribution")
                or not pond_alerts.metric_reference_valid(row)):
            return None
        previous = entered
        profile = row.get("point_profile")
        if isinstance(profile, dict) and (
            profile.get("has_moved") or profile.get("position_action") == "MOVE"
            or not isinstance(profile.get("state"), str)
            or profile.get("state") not in {"RESOLVED", "UNPROVEN"}
            or profile.get("valid_until") is not None or profile.get("position_valid_until") is not None
            or profile.get("movement_actual_at") is not None
        ):
            return None
        proof = row.get("collection_provenance")
        if isinstance(proof, dict) and proof.get("managed") is True:
            lower = pond_alerts.instant(proof.get("effective_from"))
            if (proof.get("resolution_state") != "RESOLVED" or lower is None or lower > entered
                    or proof.get("effective_until") is not None
                    or str(proof.get("unit_id")) != str(unit_id)
                    or str(proof.get("organization_id")) != str(organization_id)):
                return None
        identity = (row.get("point_id"), row.get("gateway_id"), row.get("channel_id"))
        if any(not isinstance(value, str) or not value for value in identity):
            return None
        identities.add(identity)
        rows.append(row)
    # 多探头证据按探头分组，乱序还会改变前缀索引；不能用摘要指纹冒充原SHA。
    if len(identities) != 1:
        return None
    return rule_engine._prepare_day_range(
        definition["condition"], rows, now=now, unit_id=unit_id,
        stale_after_seconds=definition["stale_after_seconds"],
    )


def _live_result(
    definition,
    rows,
    state,
    *,
    now,
    effective,
    window_start,
    unit_id,
    organization_id,
    baselines,
    unavailable,
    truncated,
    applicable,
    _prepared=True,
):
    """按可见事实边界推进；重复扫描不制造采样，旧时点只重核连续性。"""
    from .rule_engine import MAX_OBSERVATIONS, instant, transition

    wanted = {(leaf["source"], leaf["metric_code"]) for leaf in center.leaves(definition["condition"])}
    sources = {source for source, code in wanted}
    rows = [
        row
        for row in rows
        if (row.get("input_source", row.get("source", "WATER")), row.get("metric_code")) in wanted
    ]
    unavailable = set(unavailable) & sources
    truncated = truncated and "WATER" in sources
    if len(rows) > MAX_OBSERVATIONS:
        rows, unavailable = [], sources
    initial = dict(state)
    previous_check = pond_alerts.instant(initial.get("last_checked_at"))
    previous_clock = pond_alerts.instant(initial.get("last_clock_at"))
    active_at = pond_alerts.instant(initial.get("live_active_at"))
    inputs = [(row, digest(row), center._input_entry_time(row)) for row in rows]
    known = set(initial.get("live_seen_inputs", []))
    fresh_times = [at for row, key, at in inputs if at is not None and key not in known]
    late = [at for at in fresh_times if previous_clock is not None and effective <= at <= previous_clock]
    forward = [at for at in fresh_times if previous_clock is None or at > previous_clock]
    result, current, emissions, evaluations, overflow = None, None, [], 0, False
    prepared_failed = False
    prepared = _prepare_day_range(
        definition, inputs, now=now, unit_id=unit_id, organization_id=organization_id,
        unavailable=unavailable, truncated=truncated,
    ) if _prepared and applicable and effective < now and (late or len(fresh_times) > 1) else None

    def evaluate_at(at):
        if at == now and current is not None:
            return current
        if not applicable or effective > at:
            return _unknown("当前保护来源不匹配规则适用范围" if not applicable else "规则尚未生效")
        prefix = []
        for row, _key, entered in inputs:
            if entered is None or entered > at:
                continue
            proof = row.get("collection_provenance")
            station_weather = (
                isinstance(proof, dict)
                and row.get("input_source", row.get("source")) == "WEATHER_OBSERVED"
                and proof.get("business_station_id") is not None
                and str(proof["business_station_id"]) == str(row.get("station_id"))
            )
            if (
                at < now
                and isinstance(proof, dict)
                and proof.get("managed") is True
                and proof.get("resolution_state") == "RESOLVED"
                and (str(proof.get("unit_id")) == str(unit_id) or station_weather)
                and str(proof.get("organization_id")) == str(organization_id)
            ):
                lower, upper = (
                    pond_alerts.instant(proof.get("effective_from")),
                    pond_alerts.instant(proof.get("effective_until")),
                )
                if lower is not None and lower <= entered and (upper is None or entered < upper):
                    row = {
                        **row,
                        "source_current_at_query": row.get("current_source"),
                        "historical_attribution": True,
                        "current_source": lower <= at and (upper is None or at < upper),
                    }
            prefix.append(row)
        return center._result(
            definition,
            prefix,
            now=at,
            unit_id=unit_id,
            truncated=truncated,
            baselines=baselines,
            unavailable_sources=unavailable,
        )

    def advance(first, last, *, seed=False):
        nonlocal state, result, evaluations, overflow, active_at, prepared_failed
        pending, scheduled = [], set()
        seed_changes, recovered_current = [], False

        def add(at, *, edge=False):
            nonlocal overflow
            if at is None:
                return
            at = instant(at)
            if not first <= at <= last:
                return
            for value in (at, at + timedelta(microseconds=1)) if edge and at < last else (at,):
                if value not in scheduled:
                    if len(scheduled) >= center.MAX_SIMULATION_EVALUATIONS:
                        overflow = True
                        return
                    scheduled.add(value)
                    heappush(pending, value)

        add(first)
        add(last)
        center._schedule_input_edges(
            add,
            [definition],
            rows,
            first,
            last,
            baselines.values(),
            unavailable | ({"WATER"} if truncated else set()),
        )
        while pending and not overflow:
            at = heappop(pending)
            evaluations += 1
            if evaluations > center.MAX_SIMULATION_EVALUATIONS:
                overflow = True
                break
            summary = prepared is not None and at != now and applicable and effective <= at
            day_spans = None
            if summary:
                result, day_spans = prepared.at(at)
            else:
                result = evaluate_at(at)
            before_state = state
            state, changes = transition(
                state,
                result,
                now=at,
                effective_at=effective,
                sustain_seconds=definition["sustain_seconds"],
                recovery_seconds=definition["recovery_seconds"],
                stale_after_seconds=definition["stale_after_seconds"],
            )
            if summary and changes:
                full = evaluate_at(at)
                checked_state, checked_changes = transition(
                    before_state, full, now=at, effective_at=effective,
                    sustain_seconds=definition["sustain_seconds"],
                    recovery_seconds=definition["recovery_seconds"],
                    stale_after_seconds=definition["stale_after_seconds"],
                )
                if checked_state != state or checked_changes != changes:
                    prepared_failed = True
                    return
                state, result, day_spans = checked_state, full, None
            for action in changes:
                occurred = max(at, instant(state["effective_at"]))
                if seed:
                    seed_changes.append((result, action, occurred))
                    if (
                        action == "RECOVER"
                        and initial.get("active")
                        and active_at is not None
                        and occurred >= active_at
                        and not recovered_current
                    ):
                        emissions.append((result, action, occurred, None))
                        recovered_current = True
                else:
                    emissions.append((result, action, occurred, None))
                    active_at = occurred if action == "OPEN" else None
            center._schedule_result_edges(add, state, result, definition, at, last, day_spans=day_spans)
        if seed:
            opening = None
            for decision, action, occurred in seed_changes:
                if action == "OPEN":
                    opening = (decision, occurred)
                elif action == "RECOVER" and opening is not None:
                    trigger, opened = opening
                    episode = digest([opened.isoformat()])
                    received = pond_alerts.instant(trigger.get("input_received_at"))
                    notify = _requires_forecast(trigger) or received is not None and received < occurred
                    history = {
                        "episode_key": episode,
                        "start": opened,
                        "end": occurred,
                        "recovery_result": decision,
                        "notify": notify,
                    }
                    emissions.extend(
                        [
                            (trigger, "OPEN", opened, {**history, "at": opened}),
                            (decision, "RECOVER", occurred, {**history, "at": occurred}),
                        ]
                    )
                    opening = None
            if initial.get("active") and not recovered_current:
                state["active"] = True
            elif state.get("active") and opening:
                active_at = opening[1]
            elif not state.get("active"):
                active_at = None

    current = evaluate_at(now)
    if late and current.get("clock_mode", "OBSERVATION") == "OBSERVATION":
        for key in ("last_clock_at", "last_observed_at", "input_fingerprint"):
            state.pop(key, None)
        for key in ("bad_since", "good_since"):
            if state.get(key) and instant(state[key]) > max(window_start, effective, min(late)):
                state.pop(key, None)
        advance(max(window_start, effective, min(late)), min(previous_clock, now), seed=True)
    first = max(
        window_start, effective, min([now, *(forward or []), *([previous_check] if previous_check else [])])
    )
    if first <= now and not overflow and not prepared_failed:
        advance(first, now)
    if prepared_failed:
        return _live_result(
            definition, rows, initial, now=now, effective=effective, window_start=window_start,
            unit_id=unit_id, organization_id=organization_id, baselines=baselines,
            unavailable=unavailable, truncated=truncated, applicable=applicable, _prepared=False,
        )
    if overflow or result is None:
        result = _unknown("输入边界超过单轮处理上限，未使用不完整的连续时间" if overflow else "规则尚未生效")
        state, _ = transition(
            initial,
            result,
            now=now,
            effective_at=effective,
            sustain_seconds=definition["sustain_seconds"],
            recovery_seconds=definition["recovery_seconds"],
            stale_after_seconds=definition["stale_after_seconds"],
        )
        return state, result, []

    opening = None
    for index, (decision, action, at, history) in enumerate(emissions):
        if history is not None:
            continue
        if action == "OPEN":
            opening = index
        elif action == "RECOVER" and opening is not None:
            trigger, _, opened_at, _ = emissions[opening]
            received = pond_alerts.instant(trigger.get("input_received_at"))
            notify = _requires_forecast(trigger) or received is not None and received < at
            episode = digest([opened_at.isoformat()])
            context = {
                "episode_key": episode,
                "start": opened_at,
                "end": at,
                "recovery_result": decision,
                "notify": notify,
            }
            emissions[opening] = (trigger, "OPEN", opened_at, {**context, "at": opened_at})
            emissions[index] = (decision, "RECOVER", at, {**context, "at": at})
            opening = None
    unclosed = emissions[opening][0] if opening is not None else None
    expired_prediction = (
        unclosed is not None
        and _requires_forecast(unclosed)
        and unclosed.get("clock_valid_until")
        and instant(unclosed["clock_valid_until"]) <= now
    )
    if opening is not None and (unclosed.get("historical_inputs") or expired_prediction):
        emissions.pop(opening)
        carry_active = bool(initial.get("active")) and not any(
            action == "RECOVER" and history is None for decision, action, at, history in emissions
        )
        clock, since = (
            pond_alerts.instant(result.get("clock_at") or result.get("observed_at")),
            pond_alerts.instant(state.get("bad_since")),
        )
        ready = (
            result["truth"] == "TRUE"
            and not result.get("historical_inputs")
            and clock is not None
            and since is not None
            and (max(clock, effective) - since).total_seconds() >= definition["sustain_seconds"]
        )
        state["active"] = carry_active or ready
        active_at = (
            pond_alerts.instant(initial.get("live_active_at"))
            if carry_active
            else max(clock, effective)
            if ready
            else None
        )
    if (
        state.get("active")
        and result["truth"] == "TRUE"
        and (not emissions or emissions[-1][0] is not result or emissions[-1][1] != "OPEN")
    ):
        emissions.append((result, "OPEN", now, None))
    state["live_seen_inputs"] = sorted({key for row, key, at in inputs if at is not None})
    if state.get("active") and active_at is not None:
        state["live_active_at"] = active_at.isoformat()
    else:
        state.pop("live_active_at", None)
    return state, result, emissions


def _observation_selectors(leaves, source):
    selected = set()
    for leaf in leaves:
        if leaf["source"] != source:
            continue
        selected.add((leaf["metric_code"], leaf.get("point_id", ""), leaf.get("channel_id", "")))
        if leaf["statistic"] == "SPATIAL_DIFFERENCE":
            selected.add((leaf["metric_code"], leaf["reference_point_id"], leaf.get("reference_channel_id", "")))
    return tuple(sorted(selected))


def _rule_duration(definition):
    leaves = list(center.leaves(definition["condition"]))
    duration = max((leaf.get("window_seconds", 0) for leaf in leaves), default=0)
    duration += definition["stale_after_seconds"]
    if any(leaf["statistic"] == "DAY_RANGE" for leaf in leaves):
        duration = max(duration, 172800)
    return min(604800, max(duration, 1))


def _rule_lane(definition):
    return "window" if _rule_duration(definition) > 900 else "short"


def _selected(tx, drill=None, *, target=None, lane=None):
    rules = (
        drill.rules
        if drill is not None
        else tx.all(
            "SELECT * FROM farm.company_alert_rules WHERE organization_id=%s AND status='ENABLED' "
            "AND (%s::uuid IS NULL OR rule_id=%s) ORDER BY rule_id",
            (tx.org, target[0] if target else None, target[0] if target else None),
        )
    )
    directory = (
        [drill.unit] if drill is not None else center._units(tx, unit_id=target[1])
        if target else center._units(tx)
    )
    units = {
        str(row["unit_id"]): row
        for row in directory
        if row["status"] == "ACTIVE" and row.get("station_status", "ACTIVE") == "ACTIVE"
    }
    selected = {}
    for rule in rules:
        if lane is not None and _rule_lane(rule['active_definition']) != lane:
            continue
        for value in rule["active_definition"]["unit_ids"]:
            if str(value) in units:
                selected.setdefault(str(value), []).append(rule)
    return units, selected


def _permission(tx):
    tx.require("iot.alerts.read")
    tx.require("iot.telemetry.read")


def scan(service, actor, organization_id, *, now=None, lane=None, stopping=None):
    """按塘与规则冻结资料，计算完再短事务重验，避免持锁执行长回放。"""
    now = pond_alerts._now(now)

    def targets(tx):
        _permission(tx)
        _, selected = _selected(tx, lane=lane)
        return [(str(rule["rule_id"]), unit_id) for unit_id, rules in selected.items() for rule in rules]

    pairs = service.run(actor, organization_id, targets)
    count, deferred, units = 0, 0, set()
    for target in pairs:
        if stopping is not None and stopping.is_set():
            break
        try:
            snapshot = service.run(
                actor, organization_id, lambda tx: _evaluate(tx, now=now, target=target, prepare=True)
            )
            if snapshot is None:
                continue
            fingerprint = digest(snapshot)
            computation = _compute_live(snapshot, now=now, organization_id=organization_id)
            result = service.run(
                actor, organization_id,
                lambda tx: _evaluate(tx, now=now, target=target, prepared=(fingerprint, computation)),
            )
        except FarmError as error:
            if error.status not in {403, 404, 409, 503}:
                raise
            logging.getLogger(__name__).warning("一条预警规则暂未评价，将在后续扫描重新读取")
            deferred += 1
            continue
        if result["evaluated_rules"]:
            count += 1
            units.add(target[1])
        else:
            deferred += 1
    return {"evaluated_rules": count, "evaluated_units": len(units), "deferred_rules": deferred,
            "test_only": False, "has_more": False}


def _compute_live(inputs, *, now, organization_id):
    effective = inputs["effective"]
    if isinstance(effective, str):
        effective = datetime.fromisoformat(effective)
    return _live_result(
        inputs["rule"]["active_definition"], inputs["rows"], inputs["state"],
        now=now, effective=effective, window_start=now - timedelta(seconds=inputs["duration"]),
        unit_id=inputs["unit"]["unit_id"], organization_id=organization_id,
        baselines={tuple(key): value for key, value in inputs["baselines"]}, unavailable=inputs["unavailable"],
        truncated=inputs["truncated"], applicable=inputs["applicable"],
    )


def _lock_write_authority(tx, unit, rule, weather_source):
    from .repository import fail

    if not tx.one(
        "SELECT 1 FROM farm.company_alert_rules WHERE organization_id=%s AND rule_id=%s "
        "AND status='ENABLED' AND active_version=%s FOR SHARE",
        (tx.org, rule["rule_id"], rule["active_version"]),
    ):
        fail("VERSION_CONFLICT", "预警规则已变化，需重新评价", 409)
    if not tx.one(
        "SELECT 1 FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s "
        "AND status='ACTIVE' FOR SHARE",
        (tx.org, tx.actor),
    ):
        fail("SCOPE_FORBIDDEN", "当前任务身份已失去公司访问权限", 403)
    tx.resource("unit", unit["unit_id"], lock=True)
    if weather_source is not None:
        alert_weather._source(tx, unit["station_id"], lock=True)


def _evaluate(tx, *, now, drill=None, target=None, prepare=False, prepared=None):
    from .rule_engine import in_time_window, transition

    if target is not None:
        _permission(tx)
    immediate_write = not prepare and prepared is None
    if immediate_write:
        center._lock(tx)
    units, selected = _selected(tx, drill, target=target)
    count = 0
    for unit_id, group in selected.items():
        unit = units[unit_id]
        if immediate_write:
            tx.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (f"pond-alert-evaluate:{tx.org}:{unit_id}",),
            )
        weather_source = (
            alert_weather._source(tx, unit["station_id"], lock=immediate_write)
            if drill is None
            and any(
                leaf["source"] != "WATER"
                for rule in group
                for leaf in center.leaves(rule["active_definition"]["condition"])
            )
            else None
        )
        weather_allowed = drill is None and (
            tx.is_company_permission_owner() or "iot.weather.read" in tx.permissions()
        )
        settings = (
            None
            if drill is not None
            else tx.one(
                "SELECT notification_policy FROM farm.pond_alert_settings WHERE organization_id=%s "
                "AND unit_id=%s",
                (tx.org, unit["unit_id"]),
            )
        )
        policy = settings["notification_policy"] if settings else {"mode": "ALL_AUTHORIZED"}
        input_cache = {}
        for rule in group:
            definition = rule["active_definition"]
            leaves = list(center.leaves(definition["condition"]))
            duration = _rule_duration(definition)
            start = now - timedelta(seconds=duration)
            sources = {leaf["source"] for leaf in leaves}
            rows, truncated, forecast_truncated, weather_truncated = [], False, False, False
            if drill is not None:
                key = ("DRILL", duration)
                if key not in input_cache:
                    input_cache[key] = drill.inputs(start, now)
                rows.extend(input_cache[key])
            elif "WATER" in sources:
                selectors = _observation_selectors(leaves, "WATER")
                metrics = tuple(sorted({item[0] for item in selectors}))
                key = ("WATER", duration, selectors)
                if key not in input_cache:
                    input_cache[key] = center.live_observations(tx, unit["unit_id"], start, now, metrics, selectors)
                water, truncated = input_cache[key]
                rows.extend(water)
            if weather_allowed and "WEATHER_FORECAST" in sources:
                key = ("WEATHER_FORECAST", duration)
                if key not in input_cache:
                    input_cache[key] = alert_weather.replay_inputs(
                        tx, unit["station_id"], unit["unit_id"], start, now
                    )
                forecasts = input_cache[key]
                rows.extend(forecasts["items"])
                forecast_truncated = forecasts["has_more"]
            if weather_allowed and "WEATHER_OBSERVED" in sources:
                from .alert_weather_observed import observed_inputs

                selectors = _observation_selectors(leaves, "WEATHER_OBSERVED")
                metrics = tuple(sorted({item[0] for item in selectors}))
                key = ("WEATHER_OBSERVED", duration, selectors)
                if key not in input_cache:
                    input_cache[key] = observed_inputs(
                        tx, unit["station_id"], unit["unit_id"], start, now, metric_codes=metrics, selectors=selectors
                    )
                observed = input_cache[key]
                rows.extend(observed["items"])
                weather_truncated = observed["has_more"]
            previous = tx.one(
                "SELECT * FROM farm.company_alert_rule_states WHERE organization_id=%s AND rule_id=%s "
                + (
                    "AND unit_id=%s AND test_only FOR UPDATE"
                    if drill is not None
                    else "AND unit_id=%s AND NOT test_only" + (" FOR UPDATE" if immediate_write else "")
                ),
                (tx.org, rule["rule_id"], unit["unit_id"]),
            )
            if target is not None and previous and pond_alerts.instant(previous["evaluated_at"]) > now:
                continue
            applicable, applicability_at = _applicability(tx, unit["unit_id"], definition)
            effective = (
                max(rule["effective_at"], applicability_at) if applicability_at else rule["effective_at"]
            )
            if weather_source and any(
                leaf["source"] != "WATER" for leaf in center.leaves(definition["condition"])
            ):
                effective = max(effective, weather_source["updated_at"])
            state = (
                previous["state"] if previous and previous["rule_version"] == rule["active_version"] else {}
            )
            if drill is None and state.get("active") and not state.get("live_active_at"):
                active_event = tx.one(
                    "SELECT evidence,observed_at,triggered_at FROM farm.pond_alert_events "
                    "WHERE organization_id=%s "
                    "AND unit_id=%s AND rule_id=%s AND rule_version=%s AND status='ACTIVE' AND NOT test_only "
                    "ORDER BY triggered_at DESC,event_id DESC LIMIT 1" + (" FOR UPDATE" if immediate_write else ""),
                    (tx.org, unit["unit_id"], rule["rule_id"], rule["active_version"]),
                )
                if active_event:
                    trigger = active_event["evidence"].get("condition_result", {})
                    state = {
                        **state,
                        "live_active_at": trigger.get("clock_at")
                        or trigger.get("observed_at")
                        or active_event["observed_at"]
                        or active_event["triggered_at"],
                    }
            unavailable = (
                (
                    ({"WEATHER_OBSERVED"} if weather_truncated else set())
                    | ({"WEATHER_FORECAST"} if forecast_truncated else set())
                    | ({"WEATHER_OBSERVED", "WEATHER_FORECAST"} if not weather_allowed else set())
                )
                if drill is None
                else set()
            )
            baselines = center.rule_baselines(tx, definition)
            if drill is None:
                inputs = {
                    "unit": unit, "rule": rule, "rows": rows, "state": state, "previous": previous,
                    "duration": duration, "baselines": list(baselines.items()), "unavailable": sorted(unavailable),
                    "truncated": truncated, "applicable": applicable, "effective": effective,
                    "policy": policy, "weather_source": weather_source,
                }
                if prepare:
                    return inputs
                if prepared is not None:
                    fingerprint, computation = prepared
                    if digest(inputs) != fingerprint:
                        continue
                    # 全部采样与证据重读取在锁外。串行事务下行锁检测等待期间的规则、
                    # 成员和塘变化；同一规则状态的并发插入仍由唯一约束和事务重试保护。
                    center._lock(tx)
                    tx.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                        (f"pond-alert-evaluate:{tx.org}:{unit_id}",),
                    )
                    _lock_write_authority(tx, unit, rule, weather_source)
                    state, result, emissions = computation
                else:
                    state, result, emissions = _compute_live(inputs, now=now, organization_id=tx.org)
            else:
                if not applicable:
                    result = _unknown("当前保护来源不匹配规则适用范围")
                elif not in_time_window(definition.get("time_window"), now):
                    result = _unknown("当前不在规则适用时段")
                else:
                    result = center._result(
                        definition,
                        rows,
                        now=now,
                        unit_id=unit["unit_id"],
                        truncated=truncated,
                        baselines=baselines,
                        unavailable_sources=(
                            ({"WEATHER_OBSERVED"} if weather_truncated else set())
                            | ({"WEATHER_OBSERVED", "WEATHER_FORECAST"} if not weather_allowed else set())
                        )
                        if drill is None
                        else set(),
                        test_only=drill is not None,
                    )
                state, changes = transition(
                    state,
                    result,
                    now=now,
                    effective_at=effective,
                    sustain_seconds=definition["sustain_seconds"],
                    recovery_seconds=definition["recovery_seconds"],
                    stale_after_seconds=definition["stale_after_seconds"],
                )
                emissions = [(result, action, now, None) for action in changes]
                if state.get("active") and result["truth"] == "TRUE" and not changes:
                    emissions.append((result, "OPEN", now, None))
            if drill is not None:
                state["drill"] = drill.metadata()
                result["drill"] = drill.metadata()
            tx.execute(
                "INSERT INTO farm.company_alert_rule_states(organization_id,rule_id,unit_id,rule_version,"
                "test_only,state,result,evaluated_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT(organization_id,rule_id,unit_id,test_only) DO UPDATE SET "
                "rule_version=excluded.rule_version,"
                "state=excluded.state,result=excluded.result,evaluated_at=excluded.evaluated_at",
                (
                    tx.org,
                    rule["rule_id"],
                    unit["unit_id"],
                    rule["active_version"],
                    drill is not None,
                    Jsonb(serializable(state)),
                    Jsonb(serializable(result)),
                    now,
                ),
            )
            for decision, action, _at, history in emissions:
                _event(
                    tx, rule, unit, decision, action, now, definition, policy, drill=drill, history=history
                )
            count += 1
    if prepare:
        return None
    return {
        "evaluated_rules": count,
        "evaluated_units": len(selected),
        "test_only": drill is not None,
        "has_more": False,
    }
