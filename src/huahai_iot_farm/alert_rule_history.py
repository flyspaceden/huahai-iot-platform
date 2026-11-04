"""回放的历史方案依据；不读取事件状态，不评价或写入正式预警。"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta

from .repository import digest, fail, serializable
from .stage_timeline import instant, resolve_stage_at

SIMULATE = "iot.alert_simulations.run"
MAX_ROWS = 2000
MAX_TOTAL_ROWS = 6000
MAX_SNAPSHOT_BYTES = 16_000_000
ENTRY_FIELDS = {
    "entry_id",
    "species_id",
    "species_name",
    "standard_id",
    "standard_version",
    "stage_name",
    "active",
    "origin",
    "source_record_id",
    "source_label",
    "last_transfer_record_id",
    "source_issue",
    "stage_change_ids",
    "stage_timing_state",
    "manual_source_id",
}


def _leaves(node):
    if not isinstance(node, dict):
        return []
    if node.get("op") == "compare":
        return [node]
    return [leaf for child in node.get("conditions", []) for leaf in _leaves(child)]


def _require(tx, unit_id):
    tx.membership()
    if not tx.is_company_permission_owner():
        tx.require(SIMULATE)
    return tx.resource("unit", unit_id)


def _project_rule(row, unit_id):
    definition = row.get("definition") or {}
    applicable = str(unit_id) in set(map(str, definition.get("unit_ids", [])))
    return {
        key: deepcopy(row.get(key))
        for key in (
            "rule_id",
            "version",
            "status",
            "active_version",
            "effective_at",
            "changed_at",
            "metric_bindings",
        )
    } | {
        "definition": {**deepcopy(definition), "unit_ids": [str(unit_id)]} if applicable else None,
        "metric_bindings": deepcopy(row.get("metric_bindings")) if applicable else None,
        "applies_to_unit": applicable,
    }


def definitions_between(rows, start_at, end_at):
    from .rule_engine import validate_definition

    before = [row for row in rows if instant(row["changed_at"]) <= start_at]
    prior = max(before, key=lambda row: (instant(row["changed_at"]), row["version"]), default=None)
    controls = [row for row in rows if start_at <= instant(row["changed_at"]) <= end_at]
    if prior:
        controls.append(prior)
    versions = {
        row.get("active_version")
        for row in controls
        if row.get("status") == "ENABLED"
        and row.get("effective_at")
        and instant(row["effective_at"]) <= end_at
    }
    result = []
    for row in rows:
        value = row.get("definition")
        if row["version"] not in versions:
            continue
        try:
            if validate_definition(value) != value:
                continue
        except (ValueError, TypeError, KeyError):
            continue
        if value not in result:
            result.append(value)
    return result


def load_history(tx, unit_id, start_at, end_at, *, rule_id):
    """只选已有规则与当前有权塘；返回可序列化快照，截断绝不冒充完整。"""
    return _load_history(tx, unit_id, start_at, end_at, rule_id=rule_id)


def load_hypothesis_history(tx, unit_id, start_at, end_at, validated_definition):
    """仅供server已严格校验的当前假设；不是client可上传的历史方案。"""
    from huahai_iot.metric_catalog import current_snapshot

    from .rule_engine import validate_definition

    validated_definition = validate_definition(
        validated_definition,
        metric_codes={row.code for row in current_snapshot().iter_metrics() if row.is_numeric},
    )
    if str(unit_id) not in set(map(str, validated_definition.get("unit_ids", []))):
        fail()
    return _load_history(tx, unit_id, start_at, end_at, hypothesis=validated_definition)


def _load_history(tx, unit_id, start_at, end_at, *, rule_id=None, hypothesis=None):
    unit = _require(tx, unit_id)
    start, end = instant(start_at), instant(end_at)
    if not timedelta(0) < end - start <= timedelta(days=7) or end > datetime.now(UTC):
        fail("VALIDATION_FAILED", "历史回放区间须在七天以内", 422)
    rule = (
        tx.one(
            "SELECT rule_id FROM farm.company_alert_rules WHERE organization_id=%s AND rule_id=%s",
            (tx.org, rule_id),
        )
        if hypothesis is None
        else None
    )
    if hypothesis is None and not rule:
        fail()
    rows = {}
    rows["rules"] = (
        [
            _project_rule(row, unit_id)
            for row in tx.all(
                "SELECT rule_id,version,status,definition,metric_bindings,active_version,"
                "effective_at,changed_at "
                "FROM farm.company_alert_rule_versions WHERE organization_id=%s AND rule_id=%s "
                "ORDER BY version LIMIT 2001",
                (tx.org, rule_id),
            )
        ]
        if hypothesis is None
        else []
    )
    if hypothesis is None and not any(row["definition"] for row in rows["rules"]):
        fail()
    rows["protection"] = tx.all(
        "SELECT version,cycle_id,entries,changed_at FROM farm.pond_species_alert_versions "
        "WHERE organization_id=%s AND unit_id=%s ORDER BY version LIMIT 2001",
        (tx.org, unit_id),
    )
    rows["protection"] = [
        {
            **row,
            "entries": [
                {key: deepcopy(value) for key, value in entry.items() if key in ENTRY_FIELDS}
                for entry in row["entries"]
            ],
        }
        for row in rows["protection"]
    ]
    rows["stages"] = tx.all(
        """SELECT v.*,c.origin,c.source_record_id,
 coalesce((SELECT decision FROM farm.record_reviews WHERE revision_id=v.record_revision_id
 ORDER BY reviewed_at DESC LIMIT 1),CASE r.review_requirement WHEN 'REQUIRED' THEN 'PENDING'
 ELSE r.review_requirement END) AS review_state
 FROM farm.pond_source_stage_changes c JOIN farm.pond_source_stage_versions v
 ON v.organization_id=c.organization_id AND v.change_id=c.change_id AND v.version=c.current_version
 JOIN farm.record_revisions r ON r.organization_id=v.organization_id AND r.revision_id=v.record_revision_id
 WHERE c.organization_id=%s AND c.unit_id=%s ORDER BY c.entry_id,c.change_id LIMIT 2001""",
        (tx.org, unit_id),
    )
    entries = [entry for row in rows["protection"] for entry in row["entries"]]
    standard_ids = {str(entry["standard_id"]) for entry in entries if entry.get("standard_id")}
    standard_ids |= {str(row["standard_id"]) for row in rows["stages"] if row.get("standard_id")}
    projected_hypothesis = (
        {**deepcopy(hypothesis), "unit_ids": [str(unit_id)]} if hypothesis is not None else None
    )
    warmup_start = start
    if hypothesis is None:
        control = _latest(rows["rules"], start, "changed_at")
        active = next(
            (row for row in rows["rules"] if control and row["version"] == control.get("active_version")),
            None,
        )
        if (
            active
            and active.get("definition")
            and control["status"] == "ENABLED"
            and control.get("effective_at")
            and instant(control["effective_at"]) <= start
        ):
            durations = [active["definition"].get(key) for key in ("sustain_seconds", "recovery_seconds")]
            if all(type(value) is int and 0 <= value <= 86400 for value in durations):
                duration = timedelta(seconds=max(durations))
                if duration <= start - datetime.min.replace(tzinfo=UTC):
                    warmup_start = start - duration
                    if control.get("effective_at"):
                        warmup_start = max(warmup_start, instant(control["effective_at"]))
    definitions = definitions_between(rows["rules"], warmup_start, end)
    if projected_hypothesis is not None:
        definitions.append(projected_hypothesis)
    standard_ids |= {str(value) for definition in definitions for value in definition.get("standard_ids", [])}
    rows["standards"] = tx.all(
        """SELECT v.version,v.changed_at,coalesce((SELECT jsonb_agg(item)
 FROM jsonb_array_elements(v.standards) item
 WHERE item->>'standard_id'=ANY(%s::text[])),'[]'::jsonb) AS standards
 FROM farm.species_alert_standard_versions v WHERE v.organization_id=%s ORDER BY v.version LIMIT 2001""",
        (sorted(standard_ids), tx.org),
    )
    baseline_ids = {
        str(leaf["baseline_id"])
        for definition in definitions
        for leaf in _leaves(definition.get("condition"))
        if leaf.get("baseline_id")
    }
    rows["baselines"] = (
        tx.all(
            "SELECT * FROM farm.alert_baseline_versions WHERE organization_id=%s AND unit_id=%s "
            "AND baseline_id=ANY(%s::uuid[]) ORDER BY baseline_id,version LIMIT 2001",
            (tx.org, unit_id, sorted(baseline_ids)),
        )
        if baseline_ids
        else []
    )
    rows["weather"] = tx.all(
        "SELECT station_id,version,provider,observed_point_ids,station_snapshot,updated_at "
        "FROM farm.alert_weather_source_versions WHERE organization_id=%s AND station_id=%s "
        "ORDER BY version LIMIT 2001",
        (tx.org, unit["station_id"]),
    )
    rows["cycles"] = tx.all(
        "SELECT cycle_id,opened_at,closed_at,state,version FROM farm.unit_cycles "
        "WHERE organization_id=%s AND unit_id=%s ORDER BY opened_at,cycle_id LIMIT 2001",
        (tx.org, unit_id),
    )
    source_ids = {
        str(value)
        for entry in entries
        for value in (
            entry.get("source_record_id"),
            entry.get("last_transfer_record_id"),
        )
        if value
    }
    source_ids |= {str(row["source_record_id"]) for row in rows["stages"] if row.get("source_record_id")}
    rows["production"] = (
        tx.all(
            """SELECT b.record_id,r.revision_id,r.operation,r.occurred_at,r.received_at,
 coalesce((SELECT bool_or(l.direction='IN') FROM farm.production_event_lines l
 JOIN farm.unit_cycles c ON c.organization_id=l.organization_id AND c.cycle_id=l.cycle_id
 WHERE l.organization_id=b.organization_id AND l.revision_id=r.revision_id AND c.unit_id=%s),false)
 AS is_inbound
 FROM farm.business_records b JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
 WHERE b.organization_id=%s AND b.record_id=ANY(%s::uuid[]) AND EXISTS(
 SELECT 1 FROM farm.record_revisions old JOIN farm.production_event_lines l USING(revision_id)
 JOIN farm.unit_cycles c ON c.organization_id=l.organization_id AND c.cycle_id=l.cycle_id
 WHERE old.organization_id=b.organization_id AND old.record_id=b.record_id AND c.unit_id=%s)
 ORDER BY b.record_id LIMIT 2001""",
            (unit_id, tx.org, sorted(source_ids), unit_id),
        )
        if source_ids
        else []
    )
    if any(leaf.get("source") == "WATER" for definition in definitions for leaf in _leaves(definition.get("condition"))):
        from .point_profiles import load_context

        point_context = load_context(tx, unit_id)
        profile_fields = {"unit_id", "point_id", "change_id", "version", "operation", "position_action", "position_epoch", "actual_at", "recorded_at", "measurement_role", "layer", "depth_m"}
        proof_fields = {"managed", "resolution_state", "physical_asset_id", "effective_from", "effective_until", "binding_id", "valid_from", "valid_until", "unit_id", "business_station_id"}
        rows["point_profiles"] = [
            {**{key: value for key, value in row.items() if key in profile_fields},
             "attribution_snapshot": {key: value for key, value in (row.get("attribution_snapshot") or {}).items() if key in proof_fields}}
            for row in point_context["changes"]
        ]
        rows["point_bindings"] = point_context["legacy_bindings"]
    truncated = [name for name, values in rows.items() if len(values) > MAX_ROWS]
    if sum(map(len, rows.values())) > MAX_TOTAL_ROWS:
        truncated.append("TOTAL_HISTORY")
    snapshot = serializable(
        {
            "unit_id": unit_id,
            "station_id": unit["station_id"],
            "rule_id": rule_id,
            "mode": "CURRENT_HYPOTHESIS" if hypothesis is not None else "AS_WAS",
            "hypothesis": projected_hypothesis,
            "start_at": start,
            "end_at": end,
            "recommended_replay_start_at": warmup_start,
            "rows": rows,
            "truncated": truncated,
            "input_family": sorted(
                {
                    leaf.get("source")
                    for definition in definitions
                    for leaf in _leaves(definition.get("condition"))
                    if leaf.get("source") in {"WATER", "WEATHER_OBSERVED", "WEATHER_FORECAST"}
                }
            ),
            "input_definitions": deepcopy(definitions),
        }
    )

    if len(json.dumps(snapshot, ensure_ascii=False).encode()) > MAX_SNAPSHOT_BYTES:
        snapshot["rows"] = {}
        snapshot["truncated"] = [*truncated, "HISTORY_BYTES"]
    # 撤权/范围在同次读取后仍复核；不把缓存bundle当新的授权。
    _require(tx, unit_id)
    return snapshot


def _latest(rows, at, field):
    selected = [row for row in rows if row.get(field) and instant(row[field]) <= at]
    return max(selected, key=lambda row: (instant(row[field]), row["version"]), default=None)


def _stage_descriptors(rows):
    entries, barriers, previous = {}, {}, {}
    for revision in sorted(rows, key=lambda row: row["version"]):
        for entry in revision["entries"]:
            key = str(entry["entry_id"])
            state = (entry.get("standard_id"), entry.get("active", True))
            entries[key] = {**entry, "cycle_id": revision.get("cycle_id")}
            if previous.get(key) != state and not entry.get("stage_change_ids"):
                barriers.setdefault(key, []).append(
                    {
                        "version": revision["version"],
                        "recorded_at": revision["changed_at"],
                        "standard_id": state[0],
                        "active": state[1],
                    }
                )
            previous[key] = state
    return entries, barriers


def _barrier_resolved(barrier, stages):
    for row in stages:
        if row.get("operation") == "VOID":
            continue
        proof = row.get("provenance", {}).get("resolves_untimed") or {}
        if (
            type(proof.get("through_protection_version")) is int
            and proof["through_protection_version"] >= barrier["version"]
            and str(proof.get("standard_id")) == str(barrier.get("standard_id"))
            and proof.get("active") == barrier["active"]
        ):
            return True
    return False


def _certainty_since(row):
    if row["precision"] == "INSTANT":
        return instant(row["lower_bound"])
    upper = instant(row["upper_bound"])
    return min(upper, instant(row["recorded_at"])) if row.get("recorded_at") else upper


def _standard_basis(rows, sources):
    references = sorted(
        {
            (source["standard_id"], source["standard_version"])
            for source in sources
            if source.get("standard_id") and source.get("standard_version")
        }
    )
    effective = []
    for key, version in references:
        published = [
            instant(row["changed_at"])
            for row in rows
            if any(
                str(item["standard_id"]) == key and item["version"] == version for item in row["standards"]
            )
        ]
        if published:
            effective.append(min(published))
    return references, effective


def _sources(bundle, at, catalog):
    rows, unit_id = bundle["rows"], bundle["unit_id"]
    entries, barriers = _stage_descriptors(rows.get("protection", []))
    cycle_index = {str(row["cycle_id"]): row for row in rows.get("cycles", [])}
    result, missing, effective = [], [], []
    for key, entry in entries.items():
        cycle = cycle_index.get(str(entry.get("cycle_id")))
        if cycle and (
            at < instant(cycle["opened_at"]) or cycle.get("closed_at") and at >= instant(cycle["closed_at"])
        ):
            continue
        relevant = [row for row in rows.get("stages", []) if str(row["entry_id"]) == key]
        related_ids = {
            str(value)
            for version in rows.get("protection", [])
            for old in version["entries"]
            if str(old["entry_id"]) == key
            for value in (
                old.get("source_record_id"),
                old.get("last_transfer_record_id"),
            )
            if value
        }
        related_ids |= {str(row["source_record_id"]) for row in relevant if row.get("source_record_id")}
        facts = [
            row
            for row in rows.get("production", [])
            if str(row["record_id"]) in related_ids and row["operation"] != "VOID" and row["is_inbound"]
        ]
        if entry.get("origin") != "MANUAL":
            if facts and at < min(instant(row["occurred_at"]) for row in facts):
                continue
            if not facts:
                missing.append({"code": "SOURCE_HISTORY_UNPROVEN", "entry_id": key})
        proof = resolve_stage_at(relevant, at, unit_id=unit_id, entry_id=key)
        selected = [
            row
            for row in relevant
            if {"change_id": str(row["change_id"]), "version": row["version"]} in proof["versions"]
        ]
        since = max((_certainty_since(row) for row in selected), default=None)
        unresolved = [
            barrier
            for barrier in barriers.get(key, [])
            if not _barrier_resolved(barrier, relevant)
            and (since is None or since < instant(barrier["recorded_at"]))
        ]
        if unresolved:
            proof = {
                **proof,
                "resolution": "ACTUAL_TIME_REQUIRED",
                "standard_id": None,
                "untimed_protection_versions": [row["version"] for row in unresolved],
            }
        protection = {version["version"]: version for version in rows.get("protection", [])}
        selected_entries = [
            old
            for stage in selected
            for old in protection.get(stage.get("protection_version"), {}).get("entries", [])
            if str(old["entry_id"]) == key
        ]
        if any(old.get("source_issue") for old in selected_entries):
            proof = {**proof, "resolution": "SOURCE_UNAVAILABLE", "standard_id": None}
        if cycle and cycle["state"] in {"CONFLICT", "VOIDED"}:
            proof = {**proof, "resolution": "SOURCE_UNAVAILABLE", "standard_id": None}
        if proof["resolution"] == "INACTIVE":
            continue
        standard = next(
            (row for row in catalog.get("standards", []) if str(row["standard_id"]) == proof["standard_id"]),
            None,
        )
        if proof["resolution"] != "KNOWN":
            missing.append({"code": proof["resolution"], "entry_id": key})
        elif standard is None or str(standard["species_id"]) != str(entry["species_id"]):
            missing.append({"code": "STAGE_STANDARD_HISTORY_MISSING", "entry_id": key})
        if since:
            effective.append(since)
        if cycle:
            effective.append(instant(cycle["opened_at"]))
        if facts:
            effective.append(min(instant(row["occurred_at"]) for row in facts))
        bounds = [since] if since else []
        if cycle:
            bounds.append(instant(cycle["opened_at"]))
        if facts:
            bounds.append(min(instant(row["occurred_at"]) for row in facts))
        result.append(
            {
                **{
                    name: entry.get(name)
                    for name in ("entry_id", "species_id", "species_name", "source_label")
                },
                **proof,
                "stage_name": standard.get("stage_name") if standard else None,
                "standard_version": standard.get("version") if standard else None,
                "effective_since": since.isoformat() if since else None,
                "applicability_since": max(bounds).isoformat() if bounds else None,
            }
        )
    return result, missing, effective


def _applicability_sources(definition, sources, issues):
    incomplete = {str(issue["entry_id"]) for issue in issues if issue.get("entry_id")}

    def species_matches(source):
        return not definition.get("species_ids") or source.get("species_id") in definition["species_ids"]

    def standard_matches(source):
        return not definition.get("standard_ids") or source.get("standard_id") in definition["standard_ids"]

    matches = [
        source
        for source in sources
        if source.get("active")
        and source["resolution"] == "KNOWN"
        and str(source["entry_id"]) not in incomplete
        and species_matches(source)
        and standard_matches(source)
    ]
    if matches:
        return "TRUE", matches
    possible = [
        source
        for source in sources
        if species_matches(source)
        and (source["resolution"] != "KNOWN" or standard_matches(source))
        and (str(source["entry_id"]) in incomplete or source["resolution"] != "KNOWN")
    ]
    return ("UNKNOWN", possible) if possible else ("FALSE", [])


def context_at(bundle, at):
    """真实历史方案与最新确认实际阶段分开；不存在的历史依赖保持UNKNOWN。"""
    at = instant(at)
    base = {
        "unit_id": bundle["unit_id"],
        "rule_id": bundle["rule_id"],
        "evaluated_at": at.isoformat(),
        "mode": bundle.get("mode", "AS_WAS"),
    }
    if bundle.get("truncated"):
        return {
            **base,
            "state": "UNKNOWN",
            "missing": [{"code": "TRUNCATED", "families": bundle["truncated"]}],
        }
    rows = bundle["rows"]
    hypothesis = bundle.get("mode") == "CURRENT_HYPOTHESIS"
    current = (
        {"status": "ENABLED", "effective_at": bundle["start_at"], "active_version": None}
        if hypothesis
        else _latest(rows.get("rules", []), at, "changed_at")
    )
    if current is None:
        return {**base, "state": "UNKNOWN", "missing": [{"code": "RULE_HISTORY_MISSING"}]}
    if current["status"] != "ENABLED":
        return {**base, "state": "DISABLED", "missing": [], "rule_version": current["version"]}
    active = (
        {"version": None, "definition": bundle.get("hypothesis"), "metric_bindings": None}
        if hypothesis
        else next((row for row in rows["rules"] if row["version"] == current.get("active_version")), None)
    )
    if active and active.get("applies_to_unit") is False:
        return {
            **base,
            "state": "DISABLED",
            "missing": [],
            "reason_code": "RULE_NOT_ASSIGNED",
            "rule_version": active["version"],
        }
    if not active or not active.get("definition") or not current.get("effective_at"):
        return {**base, "state": "UNKNOWN", "missing": [{"code": "ACTIVE_RULE_VERSION_MISSING"}]}
    if instant(current["effective_at"]) > at:
        return {**base, "state": "UNKNOWN", "missing": [{"code": "RULE_NOT_YET_EFFECTIVE"}]}
    definition = deepcopy(active["definition"])
    from .rule_engine import validate_definition

    try:
        normalized = validate_definition(definition)
        if not hypothesis and normalized != definition:
            raise ValueError("历史未保存完整规范化执行依据")
        if hypothesis:
            definition = normalized
    except (ValueError, TypeError, KeyError):
        return {**base, "state": "UNKNOWN", "missing": [{"code": "RULE_HISTORY_UNPROVEN"}]}
    effective = [instant(current["effective_at"])]
    missing = []
    catalog = _latest(rows.get("standards", []), at, "changed_at") or {}
    sources, source_missing, _ = _sources(bundle, at, catalog)
    filtered = bool(definition.get("species_ids") or definition.get("standard_ids"))
    applicability = "TRUE"
    standard_references = []
    clock_sources = []
    if filtered:
        missing.extend(source_missing)
        applicability, clock_sources = _applicability_sources(definition, sources, source_missing)
        standard_references, standard_edges = _standard_basis(rows.get("standards", []), clock_sources)
        effective.extend(standard_edges)
        effective.extend(
            instant(source["applicability_since"])
            for source in clock_sources
            if source.get("applicability_since")
        )
    baseline_values = {}
    late_confirmed_baselines = []
    for leaf in _leaves(definition.get("condition")):
        if leaf.get("statistic") != "DEVIATION_PERCENT":
            continue
        baseline = next(
            (
                row
                for row in rows.get("baselines", [])
                if str(row["baseline_id"]) == str(leaf.get("baseline_id"))
                and row["version"] == leaf.get("baseline_version")
                and str(row["unit_id"]) == str(bundle["unit_id"])
                and row["metric_code"] == leaf.get("metric_code")
                and (not leaf.get("point_id") or str(row.get("point_id")) == str(leaf["point_id"]))
            ),
            None,
        )
        if (
            not baseline
            or baseline["status"] != "CONFIRMED"
            or not baseline.get("confirmed_at")
            or not hypothesis
            and instant(baseline["confirmed_at"]) > at
            or not instant(baseline["valid_from"]) <= at < instant(baseline["valid_until"])
        ):
            missing.append(
                {
                    "code": "BASELINE_HISTORY_MISSING",
                    "baseline_id": leaf.get("baseline_id"),
                    "version": leaf.get("baseline_version"),
                }
            )
        else:
            baseline_values[str(baseline["baseline_id"]) + ":" + str(baseline["version"])] = deepcopy(
                baseline
            )
            confirmed = instant(baseline["confirmed_at"])
            effective.append(instant(baseline["valid_from"]))
            if confirmed <= at:
                effective.append(confirmed)
            else:
                late_confirmed_baselines.append(
                    {
                        "baseline_id": str(baseline["baseline_id"]),
                        "version": baseline["version"],
                        "confirmed_at": baseline["confirmed_at"],
                        "reason_code": "LATE_CONFIRMED_HYPOTHESIS_BASELINE",
                    }
                )
    families = sorted({leaf["source"] for leaf in _leaves(definition.get("condition"))})
    weather = _latest(rows.get("weather", []), at, "updated_at")
    if any(value.startswith("WEATHER_") for value in families):
        if not weather:
            missing.append({"code": "WEATHER_SOURCE_HISTORY_MISSING"})
        else:
            effective.append(instant(weather["updated_at"]))
            if "WEATHER_FORECAST" in families and not weather.get("provider"):
                missing.append({"code": "FORECAST_SOURCE_NOT_CONFIGURED"})
            if "WEATHER_OBSERVED" in families and not weather.get("observed_point_ids"):
                missing.append({"code": "WEATHER_OBSERVED_NOT_CONFIGURED"})
    signature = digest(
        {
            "rule": (active["version"], definition),
            "standards": standard_references,
            "sources": [
                {
                    key: source.get(key)
                    for key in (
                        "entry_id",
                        "standard_id",
                        "active",
                        "resolution",
                        "versions",
                        "untimed_protection_versions",
                    )
                }
                for source in clock_sources
            ]
            if filtered
            else [],
            "baselines": sorted(baseline_values),
            "weather": weather if any(value.startswith("WEATHER_") for value in families) else None,
        }
    )
    return {
        **base,
        "state": "UNKNOWN" if missing else "READY",
        "missing": missing,
        "applicability": applicability,
        "definition": definition,
        "rule_version": active["version"],
        "mode": "CURRENT_HYPOTHESIS" if hypothesis else "AS_WAS",
        "metric_bindings": active.get("metric_bindings"),
        "standards": deepcopy(catalog),
        "sources": sources,
        "baseline_versions": baseline_values,
        "late_confirmed_baselines": late_confirmed_baselines,
        "weather_source": deepcopy(weather),
        "input_family": families,
        "effective_since": max(effective).isoformat(),
        "version_signature": signature,
    }


def version_edges(bundle):
    edges = set()
    rows = bundle.get("rows", {})
    for family, names in {
        "rules": ("changed_at", "effective_at"),
        "standards": ("changed_at",),
        "weather": ("updated_at",),
        "baselines": ("confirmed_at", "valid_from", "valid_until"),
        "cycles": ("opened_at", "closed_at"),
        "production": ("occurred_at",),
        "point_profiles": ("actual_at",),
        "point_bindings": ("valid_from", "valid_until"),
    }.items():
        for row in rows.get(family, []):
            edges.update(instant(row[name]) for name in names if row.get(name))
    for row in rows.get("stages", []):
        if row.get("operation") != "VOID":
            edges.update(instant(row[name]) for name in ("lower_bound", "upper_bound") if row.get(name))
            if row.get("precision") == "DATE_ONLY" and row.get("recorded_at"):
                edges.add(min(instant(row["upper_bound"]), instant(row["recorded_at"])))
    return [edge.isoformat() for edge in sorted(edges)]


def carry_basis(bundle, start_at):
    """只证明方案版本依据；状态是否区间前开始仍须真实输入和engine重算证明。"""
    context = context_at(bundle, start_at)
    if context["state"] != "READY":
        return {"state": "UNKNOWN", "missing": context["missing"], "requires_input_proof": True}
    return {
        "state": "VERSION_BASIS_READY",
        "proof_start_at": context["effective_since"],
        "version_signature": context["version_signature"],
        "requires_input_proof": True,
        "may_have_started_before_range": instant(context["effective_since"]) < instant(start_at),
    }
