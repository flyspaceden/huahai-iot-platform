"""公司鱼种阶段标准、逐来源保护清单和正式规则编译；不推算混养余量。"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from psycopg.types.json import Jsonb
from pydantic import Field, model_serializer, model_validator

from huahai_iot.metric_catalog import current_snapshot
from huahai_iot.metrics import ValueType

from . import koi_manual
from . import models as m
from .repository import digest, fail, serializable
from .stage_timeline import (
    StageTimelineError,
    StageTimingInput,
    StageVoidInput,
    normalize_timing,
    resolve_stage_at,
)
from .stage_timeline import (
    instant as stage_instant,
)

STANDARD_PERMISSION = "iot.alerts.standard_configure"
SPECIES_PERMISSION = "iot.alerts.species_configure"
SPECIES_EDIT_MESSAGE = "仅提交者或有改提醒设置权限的人可更正该设置"
KINDS = {"SPECIES_ALERT_STANDARDS": STANDARD_PERMISSION, "POND_SPECIES_ALERTS": SPECIES_PERMISSION}


def number_text(value):
    text = format(Decimal(value), "f")
    text = text.rstrip("0").rstrip(".") if "." in text else text
    return "0" if Decimal(text) == 0 else text


def equal_number(left, right):
    return left == right if left is None or right is None else Decimal(left) == Decimal(right)


class SpeciesLimit(m.Input):
    metric_code: int = Field(strict=True)
    lower: m.ReferenceNumber | None = None
    upper: m.ReferenceNumber | None = None

    @model_validator(mode="after")
    def valid(self):
        binding = current_snapshot().get(self.metric_code)
        if binding is None or binding.definition.value_type != ValueType.NUMBER:
            raise ValueError("只能设置已登记数值指标")
        if self.lower is None and self.upper is None:
            raise ValueError("请至少填写一项上下限")
        if self.lower is not None and self.upper is not None and Decimal(self.lower) >= Decimal(self.upper):
            raise ValueError("标准下限必须小于上限")
        return self


class SpeciesStandard(m.Input):
    standard_id: UUID
    species_id: UUID
    stage_name: str = Field(min_length=1, max_length=100)
    limits: list[SpeciesLimit] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def unique(self):
        if len({r.metric_code for r in self.limits}) != len(self.limits):
            raise ValueError("同一阶段指标不能重复")
        return self


class StandardsSave(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    standards: list[SpeciesStandard] = Field(max_length=200)
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def unique(self):
        if len({r.standard_id for r in self.standards}) != len(self.standards):
            raise ValueError("标准编号不能重复")
        if len({(r.species_id, r.stage_name) for r in self.standards}) != len(self.standards):
            raise ValueError("同一鱼种的阶段名称不能重复")
        return self


class ProtectionEntry(m.Input):
    entry_id: UUID
    species_id: UUID
    standard_id: UUID | None = None
    active: bool = True
    active_intent: Literal["ACTIVATE", "DEACTIVATE"] | None = None

    @model_serializer(mode="wrap")
    def preserve_missing_intent(self, handler):
        values = handler(self)
        if "active_intent" not in self.model_fields_set:
            values.pop("active_intent", None)
        return values

    @model_validator(mode="after")
    def matching_active_intent(self):
        if self.active_intent is not None and (self.active_intent == "ACTIVATE") != self.active:
            raise ValueError("启停意图与在塘状态不一致，请重新核对")
        return self


class ProtectionSave(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    entries: list[ProtectionEntry] = Field(max_length=200)
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def unique(self):
        if len({r.entry_id for r in self.entries}) != len(self.entries):
            raise ValueError("保护来源不能重复")
        return self


def permitted(tx, permission):
    return tx.is_company_permission_owner() or permission in tx.permissions()


def require(tx, permission):
    if not permitted(tx, permission):
        tx.require(permission)


def _read(tx, *, company=False):
    permissions = tx.permissions()
    allowed = {"iot.alerts.read", "iot.alerts.configure", STANDARD_PERMISSION, SPECIES_PERMISSION}
    if company:
        allowed |= {"production.stock", "production.supplement"}
    if not tx.is_company_permission_owner() and not permissions & allowed:
        tx.require("iot.alerts.read")


def _lock(tx):
    # 生产来源和设置统一锁序，标准发布不得与补传/阶段变更交错。
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"farm-production:{tx.org}",))
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"species-alerts:{tx.org}",))


def _catalog(tx):
    row = tx.one("SELECT * FROM farm.species_alert_standards WHERE organization_id=%s", (tx.org,))
    return row, (row["standards"] if row else [])


def options(tx):
    return tx.all(
        "SELECT species_id,name FROM farm.species WHERE category='AQUACULTURE' "
        "AND (organization_id=%s OR organization_id IS NULL) ORDER BY name,species_id",
        (tx.org,),
    )


def metric_options():
    return [
        {"code": r.code, "label": r.name, "unit": r.unit}
        for r in current_snapshot().iter_metrics()
        if r.value_type == ValueType.NUMBER
    ]


def _may_edit(tx, row):
    """更正塘内保护设置：提交者本人，或在范围内有“改提醒设置”（iot.alerts.species_configure）的人；最高负责人始终可以。
    范围由调用方先按塘核验（tx.resource）。不再有“公司指定复核负责人”。"""
    if not row or not row.get("record_id") or permitted(tx, SPECIES_PERMISSION):
        return True
    record = tx.one(
        "SELECT original_author_id FROM farm.business_records WHERE organization_id=%s AND record_id=%s",
        (tx.org, row["record_id"]),
    )
    return bool(record and str(record["original_author_id"]) == str(tx.actor))


def permissions(tx, company=None, unit=None):
    return {
        "can_manage_standards": permitted(tx, STANDARD_PERMISSION),
        "can_manage_species": permitted(tx, SPECIES_PERMISSION) and _may_edit(tx, unit),
    }


def catalog(tx):
    _read(tx, company=True)
    row, standards = _catalog(tx)
    scope, params = tx.scope_sql("unit", "u")
    return {
        "version": row["version"] if row else 0,
        "standards": standards,
        "species_options": options(tx),
        "metric_options": koi_manual.company_metric_options(tx, metric_options()),
        "unit_options": tx.all(
            "SELECT u.unit_id,u.station_id,u.code,u.name,s.name AS base_name "
            "FROM farm.production_units u JOIN iot.stations s USING(organization_id,station_id) "
            f"WHERE u.organization_id=%s AND ({scope}) AND u.unit_type='POND' "
            "ORDER BY u.station_id,u.code,u.unit_id",
            [tx.org, *params],
        ),
        "permissions": permissions(tx, company=row),
    }


def _review(tx, revision_id):
    if not revision_id:
        return "NONE"
    row = tx.one(
        """SELECT coalesce((SELECT decision FROM farm.record_reviews WHERE revision_id=r.revision_id
 ORDER BY reviewed_at DESC LIMIT 1),CASE r.review_requirement WHEN 'REQUIRED' THEN 'PENDING'
 ELSE r.review_requirement END) AS state FROM farm.record_revisions r WHERE revision_id=%s""",
        (revision_id,),
    )
    return row["state"] if row else "NONE"


def _revision(tx, kind, before, body, *, station_id=None):
    if kind == "SPECIES_ALERT_STANDARDS":
        require(tx, STANDARD_PERMISSION)
    old = (
        tx.one(
            "SELECT * FROM farm.business_records WHERE organization_id=%s AND record_id=%s",
            (tx.org, before["record_id"]),
        )
        if before and before.get("record_id")
        else None
    )
    if (
        kind != "SPECIES_ALERT_STANDARDS"
        and old
        and str(old["original_author_id"]) != str(tx.actor)
        and not permitted(tx, SPECIES_PERMISSION)
    ):
        fail("SCOPE_FORBIDDEN", SPECIES_EDIT_MESSAGE, 403)
    record_id, revision = tx.new_revision(
        kind,
        datetime.now(UTC),
        body.model_dump(mode="json"),
        old=old,
        record_id=old["record_id"] if old else None,
        operation="CORRECT" if old else "CREATE",
        reason=body.reason,
        station_id=station_id,
        no_review=kind == "SPECIES_ALERT_STANDARDS",
    )
    return record_id, revision, tx.finish(record_id, revision)


def save_catalog(tx, body):
    require(tx, STANDARD_PERMISSION)
    # 非锦鲤公司不能给阶段标准设锦鲤专用指标（目录里也不给它看）
    koi_manual.require_company_metrics(
        tx, [limit.metric_code for item in body.standards for limit in item.limits], "只能设置已登记数值指标"
    )

    def apply():
        _lock(tx)
        before, old_standards = _catalog(tx)
        if (before["version"] if before else 0) != body.expected_version:
            fail("VERSION_CONFLICT", "公司鱼种标准已有新版本，请重新读取", 409)
        old = {s["standard_id"]: s for s in old_standards}
        species = {str(s["species_id"]): s for s in options(tx)}
        rows = []
        for item in body.standards:
            value = item.model_dump(mode="json")
            prior = old.get(value["standard_id"])
            prior_limits = {limit["metric_code"]: limit for limit in prior["limits"]} if prior else {}
            for limit in value["limits"]:
                previous = prior_limits.get(limit["metric_code"])
                unchanged = previous is not None and all(
                    equal_number(previous.get(side), limit.get(side)) for side in ("lower", "upper")
                )
                metric = current_snapshot().get_metric(limit["metric_code"])
                if not unchanged and (metric is None or metric.value_type != ValueType.NUMBER):
                    fail("DEPENDENCY_NOT_READY", "新增或修改的标准须使用当前可执行的数值指标", 409)
            historical = tx.one(
                """SELECT item AS standard FROM farm.species_alert_standard_versions v
 CROSS JOIN LATERAL jsonb_array_elements(v.standards) item WHERE v.organization_id=%s
 AND item->>'standard_id'=%s ORDER BY (item->>'version')::bigint DESC,v.version DESC LIMIT 1""",
                (tx.org, value["standard_id"]),
            )
            identity = prior or (historical["standard"] if historical else None)
            if value["species_id"] not in species:
                fail("VALIDATION_FAILED", "请选择本公司可用的水产鱼种", 422)
            if identity and identity["species_id"] != value["species_id"]:
                fail("VALIDATION_FAILED", "已有标准的鱼种不可替换，请另建标准", 422)
            value["species_name"] = species[value["species_id"]]["name"]
            value["version"] = (identity["version"] if identity else 0) + int(
                prior is None or any(prior[k] != value[k] for k in ("species_id", "stage_name", "limits"))
            )
            rows.append(value)
        record_id, revision, receipt = _revision(tx, "SPECIES_ALERT_STANDARDS", before, body)
        version = (before["version"] if before else 0) + 1
        tx.execute(
            """INSERT INTO farm.species_alert_standards
 (organization_id,version,standards,record_id,updated_by) VALUES(%s,%s,%s,%s,%s)
 ON CONFLICT(organization_id) DO UPDATE SET version=excluded.version,standards=excluded.standards,
 record_id=excluded.record_id,updated_by=excluded.updated_by,updated_at=now()""",
            (tx.org, version, Jsonb(rows), record_id, tx.actor),
        )
        tx.insert(
            "species_alert_standard_versions",
            {
                "organization_id": tx.org,
                "version": version,
                "standards": Jsonb(rows),
                "revision_id": revision["revision_id"],
                "changed_by": tx.actor,
                "reason": body.reason,
            },
        )
        # 标准是全公司主数据；发布同步所有引用塘，不将其资料返回给无范围的发布者。
        for unit in tx.all(
            "SELECT unit_id FROM farm.pond_species_alerts WHERE organization_id=%s ORDER BY unit_id",
            (tx.org,),
        ):
            compile_settings(tx, unit["unit_id"])
        return {**catalog(tx), **receipt, "review_state": receipt["review_status"]}

    return tx.command("species-alert-standards", body, apply)


def history(tx, unit_id=None):
    require(tx, SPECIES_PERMISSION if unit_id else STANDARD_PERMISSION)
    if unit_id:
        tx.resource("unit", unit_id)
        rows = tx.all(
            """SELECT v.*,r.record_id FROM farm.pond_species_alert_versions v
 JOIN farm.record_revisions r USING(revision_id) WHERE v.organization_id=%s AND v.unit_id=%s
 ORDER BY v.version DESC LIMIT 200""",
            (tx.org, unit_id),
        )
        for row in rows:
            row["current_protection"] = row.pop("entries")
    else:
        rows = tx.all(
            """SELECT v.*,r.record_id FROM farm.species_alert_standard_versions v
 JOIN farm.record_revisions r USING(revision_id) WHERE v.organization_id=%s
 ORDER BY v.version DESC LIMIT 200""",
            (tx.org,),
        )
    for row in rows:
        row["review_state"] = _review(tx, row["revision_id"])
    return {"items": rows}


def _entry_id(cycle_id, source_record_id):
    return str(uuid5(NAMESPACE_URL, f"huahai-pond-species:{cycle_id}:{source_record_id}"))


def _entries_at(tx, cycle_id, when):
    row = tx.one(
        """SELECT entries FROM farm.pond_species_alert_versions WHERE organization_id=%s
 AND cycle_id=%s AND changed_at<=%s ORDER BY version DESC LIMIT 1""",
        (tx.org, cycle_id, when),
    )
    return (
        {
            r.get("source_record_id") or "manual:" + r.get("manual_source_id", r["entry_id"]): r
            for r in row["entries"]
        }
        if row
        else {}
    )


def merge_destination(existing, inherited, target, source_key, transfer_record_id):
    value = {
        **inherited,
        "entry_id": _entry_id(target, source_key),
        "origin": "MANUAL" if inherited["origin"] == "MANUAL" else "PRODUCTION",
        "active": True,
        "manual_override": False,
        "last_transfer_record_id": str(transfer_record_id),
    }
    if existing and (
        existing.get("standard_id") != inherited.get("standard_id")
        or existing.get("inherited_standard_ids")
        or inherited.get("inherited_standard_ids")
        or existing.get("source_issue") == "SOURCE_STAGE_CONFLICT"
    ):
        choices = {
            v
            for source in (existing, inherited)
            for v in ([source.get("standard_id")] + source.get("inherited_standard_ids", []))
            if v
        }
        value["inherited_standard_ids"] = sorted(choices)
        value["source_issue"] = "SOURCE_STAGE_CONFLICT"
    return value


def source_contexts(tx):
    """逐来源重放；补苗独立、转塘继承当时本塘阶段，后续各塘分别维护。"""
    facts = tx.all(
        """SELECT r.record_id,r.revision_id,r.occurred_at,e.event_type,e.alert_standard_id
 FROM farm.production_events e JOIN farm.record_revisions r USING(revision_id)
 JOIN farm.business_records b ON b.current_revision_id=r.revision_id
 WHERE e.organization_id=%s AND r.operation<>'VOID' AND e.event_type IN ('STOCK','SUPPLEMENT','TRANSFER')
 ORDER BY r.occurred_at,CASE WHEN e.event_type='TRANSFER' THEN 1 ELSE 0 END,r.received_at,r.revision_id""",
        (tx.org,),
    )
    contexts, missing = {}, {}
    for fact in facts:
        if fact["event_type"] in {"STOCK", "SUPPLEMENT"}:
            for item in tx.all(
                """SELECT i.species_id,i.arrival_at,l.cycle_id,s.name AS species_name
 FROM farm.batch_intakes i JOIN farm.production_event_lines l ON l.line_id=i.source_line_id
 JOIN farm.species s USING(species_id) WHERE l.organization_id=%s AND l.revision_id=%s
 AND s.category='AQUACULTURE'""",
                (tx.org, fact["revision_id"]),
            ):
                cycle_id, source_id = str(item["cycle_id"]), str(fact["record_id"])
                contexts.setdefault(cycle_id, {})[source_id] = {
                    "entry_id": _entry_id(cycle_id, source_id),
                    "species_id": str(item["species_id"]),
                    "species_name": item["species_name"],
                    "source_record_id": source_id,
                    "source_label": "放养来源" if fact["event_type"] == "STOCK" else "补苗来源",
                    "arrival_at": item["arrival_at"].isoformat(),
                    "standard_id": str(fact["alert_standard_id"]) if fact["alert_standard_id"] else None,
                    "active": True,
                    "origin": "PRODUCTION",
                }
        else:
            # 同次多个目标均使用操作前来源，不受遍历顺序影响。
            before = {k: dict(v) for k, v in contexts.items()}
            for edge in tx.all(
                "SELECT from_cycle_id,to_cycle_id FROM farm.lineage_edges WHERE organization_id=%s "
                "AND revision_id=%s",
                (tx.org, fact["revision_id"]),
            ):
                origin, target = str(edge["from_cycle_id"]), str(edge["to_cycle_id"])
                sources = before.get(origin, {})
                overrides = _entries_at(tx, edge["from_cycle_id"], fact["occurred_at"])
                sources = {
                    **sources,
                    **{key: item for key, item in overrides.items() if key.startswith("manual:")},
                }
                if not sources or missing.get(origin):
                    missing.setdefault(target, []).append("来源待核对")
                for key, entry in sources.items():
                    override = overrides.get(key)
                    inherited = override if override else entry
                    if not inherited.get("active", True):
                        continue
                    existing = contexts.setdefault(target, {}).get(key)
                    contexts[target][key] = merge_destination(
                        existing, inherited, target, key, fact["record_id"]
                    )
    return contexts, missing


def _row(tx, unit_id):
    return tx.one(
        "SELECT * FROM farm.pond_species_alerts WHERE organization_id=%s AND unit_id=%s", (tx.org, unit_id)
    )


def _cycle(tx, unit_id):
    return tx.one(
        "SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s "
        "AND state IN ('OPEN','CONFLICT') "
        "ORDER BY opened_at DESC LIMIT 1",
        (tx.org, unit_id),
    )


def _enrich(entries, standards):
    indexed = {s["standard_id"]: s for s in standards}
    result = []
    for entry in entries:
        standard = indexed.get(entry.get("standard_id"))
        result.append(
            {
                **entry,
                "stage_name": standard["stage_name"] if standard else None,
                "standard_version": standard["version"] if standard else None,
            }
        )
    return result


def ranges(entries, standards, base_rules=(), source_missing=False):
    indexed = {s["standard_id"]: s for s in standards}
    by_metric, missing, conflicts = {}, [], []
    active = [e for e in entries if e.get("active")]
    if source_missing:
        missing.append({"code": "SOURCE_UNKNOWN", "message": "部分放养来源待核对"})
    for entry in active:
        candidates = [entry.get("standard_id"), *entry.get("inherited_standard_ids", [])]
        if entry.get("source_issue") == "SOURCE_STAGE_CONFLICT":
            missing.append(
                {
                    "code": "SOURCE_STAGE_CONFLICT",
                    "message": entry["species_name"] + "同一来源回塘后阶段待核对，暂保留各阶段保护",
                }
            )
        selected = [indexed.get(key) for key in dict.fromkeys(candidates)]
        if any(not standard or standard["species_id"] != entry["species_id"] for standard in selected):
            missing.append(
                {"code": "STAGE_STANDARD_MISSING", "message": entry["species_name"] + "尚未选择有效阶段标准"}
            )
        for standard in selected:
            alternate_evidence = (
                entry.get("source_issue") == "SOURCE_STAGE_CONFLICT"
                and standard
                and standard["standard_id"] != entry.get("standard_id")
            )
            if not standard or standard["species_id"] != entry["species_id"] and not alternate_evidence:
                continue
            for limit in standard["limits"]:
                metric = by_metric.setdefault(
                    limit["metric_code"], {"lower": [], "upper": [], "present": set()}
                )
                metric["present"].add(entry["entry_id"])
                for side in ("lower", "upper"):
                    if limit.get(side) is not None:
                        metric[side].append(
                            {
                                "entry_id": entry["entry_id"],
                                "species_id": standard["species_id"],
                                "species_name": standard["species_name"],
                                "stage_name": standard["stage_name"],
                                "standard_id": standard["standard_id"],
                                "standard_version": standard["version"],
                                "value": limit[side],
                            }
                        )
    for rule in base_rules:
        by_metric.setdefault(rule["metric_code"], {"lower": [], "upper": [], "present": set()})
    outputs = []
    for code, values in sorted(by_metric.items()):
        snapshot = current_snapshot()
        definition = snapshot.get_metric(code)
        binding = snapshot.get(code)
        historical_definition = definition or (binding.definition if binding else None)
        label = historical_definition.name if historical_definition else "指标目录待核对"
        unit = historical_definition.unit if historical_definition else None
        available = definition is not None and definition.value_type == ValueType.NUMBER
        lower = max((Decimal(v["value"]) for v in values["lower"]), default=None)
        upper = min((Decimal(v["value"]) for v in values["upper"]), default=None)
        partial = bool(missing) or len(values["present"]) < len(active) or not available
        if not available:
            missing.append(
                {"code": "METRIC_CATALOG_UNAVAILABLE", "message": label + "当前指标目录不可用于执行"}
            )
        if len(values["present"]) < len(active):
            missing.append({"code": "METRIC_STANDARD_MISSING", "message": label + "部分鱼种未设置标准"})
        conflict = lower is not None and upper is not None and lower >= upper
        if conflict:
            conflicts.append({"code": "EMPTY_SAFE_RANGE", "message": label + "混养标准没有共同安全范围"})
        outputs.append(
            {
                "metric_code": code,
                "label": label,
                "unit": unit,
                "metric_available": available,
                "metric_issue": (binding.reason_code if binding else "METRIC_NOT_REGISTERED")
                if not available
                else None,
                "lower": number_text(lower) if lower is not None else None,
                "upper": number_text(upper) if upper is not None else None,
                "state": "CONFLICT" if conflict else "INCOMPLETE" if partial else "COMPLETE",
                "lower_basis": [v for v in values["lower"] if Decimal(v["value"]) == lower],
                "upper_basis": [v for v in values["upper"] if Decimal(v["value"]) == upper],
            }
        )
    if not active:
        missing.append({"code": "NO_PROTECTED_SPECIES", "message": "尚无当前保护鱼种"})
    parameters = {r["metric_code"] for r in base_rules if r.get("enabled", True)}
    for item in outputs:
        if item["metric_code"] not in parameters:
            missing.append({"code": "PARAMETERS_MISSING", "message": item["label"] + "尚未设置塘口预警参数"})
    return {
        "state": "CONFLICT" if conflicts else "INCOMPLETE" if missing else "COMPLETE",
        "effective_ranges": outputs,
        "missing": missing,
        "conflicts": conflicts,
    }


def read(tx, unit_id):
    _read(tx)
    tx.resource("unit", unit_id)
    row = _row(tx, unit_id)
    company, standards = _catalog(tx)
    setting = tx.one(
        "SELECT * FROM farm.pond_alert_settings WHERE organization_id=%s AND unit_id=%s", (tx.org, unit_id)
    )
    base = (
        (setting["base_rules"] if setting.get("base_rules") is not None else setting["rules"])
        if setting
        else []
    )
    entries = _enrich(row["entries"] if row else [], standards)
    summary = ranges(entries, standards, base, any(e.get("source_issue") for e in entries))
    revision = (
        tx.one(
            "SELECT revision_id FROM farm.pond_species_alert_versions WHERE organization_id=%s "
            "AND unit_id=%s AND version=%s",
            (tx.org, unit_id, row["version"]),
        )
        if row
        else None
    )
    return {
        "unit_id": unit_id,
        "version": row["version"] if row else 0,
        "cycle_id": row["cycle_id"] if row else None,
        "current_protection": entries,
        "standard_catalog": standards,
        "species_options": options(tx),
        "metric_options": koi_manual.company_metric_options(tx, metric_options()),
        **summary,
        "permissions": permissions(tx, company=company, unit=row),
        "review_state": _review(tx, revision["revision_id"] if revision else None),
    }


def save(tx, unit_id, body):
    require(tx, SPECIES_PERMISSION)
    unit = tx.resource("unit", unit_id)

    def apply():
        _lock(tx)
        before = _row(tx, unit_id)
        if (before["version"] if before else 0) != body.expected_version:
            fail("VERSION_CONFLICT", "塘内鱼种已有新版本，请重新读取", 409)
        _, standards = _catalog(tx)
        species = {str(s["species_id"]): s for s in options(tx)}
        old = {e["entry_id"]: e for e in before["entries"]} if before else {}
        submitted = {str(e.entry_id) for e in body.entries}
        if set(old) - submitted:
            fail("VALIDATION_FAILED", "请使用停用保留原保护来源，不可删除历史", 422)
        entries, explicit_intents = [], {}
        for item in body.entries:
            data = item.model_dump(mode="json")
            intent = data.pop("active_intent", None)
            if intent is not None:
                explicit_intents[data["entry_id"]] = intent
            previous = old.get(data["entry_id"])
            if (
                previous and "active_intent" in item.model_fields_set and intent is None
                and data["active"] != previous.get("active", True)
            ):
                fail("VALIDATION_FAILED", "请明确选择启用或停用；仅修改阶段不能改变在塘状态", 422)
            if data["species_id"] not in species:
                fail("VALIDATION_FAILED", "请选择可用的水产鱼种", 422)
            if (
                previous
                and previous["origin"] == "PRODUCTION"
                and previous["species_id"] != data["species_id"]
            ):
                fail("VALIDATION_FAILED", "已有来源的鱼种不可替换", 422)
            validate_standard_reference(tx, data["standard_id"], data["species_id"], standards)
            value = {
                **(
                    previous
                    or {
                        "source_record_id": None,
                        "source_label": "人工登记",
                        "arrival_at": None,
                        "origin": "MANUAL",
                    }
                ),
                **data,
                "species_name": species[data["species_id"]]["name"],
                "manual_override": True,
            }
            # 本轮presence独立于保留的最近明确启停指针；旧missing不能继承成null或新动作。
            value.pop("active_intent", None)
            if "active_intent" in item.model_fields_set:
                value["active_intent"] = intent
            if previous is None or any(
                previous.get(key) != data.get(key) for key in ("standard_id", "active")
            ):
                # 旧客户端没有实际时间字段，不能沿用已知时间线冒充这次变更的依据。
                value.pop("stage_change_ids", None)
                value["stage_timing_state"] = "ACTUAL_TIME_REQUIRED"
            value.pop("inherited_standard_ids", None)
            if value["origin"] == "MANUAL":
                value.setdefault("manual_source_id", value["entry_id"])
            if value.get("source_issue") == "SOURCE_STAGE_CONFLICT":
                value.pop("source_issue")
            entries.append(value)
        cycle = _cycle(tx, unit_id)
        record_id, revision, receipt = _revision(
            tx, "POND_SPECIES_ALERTS", before, body, station_id=unit["station_id"]
        )
        for entry in entries:
            if str(entry["entry_id"]) in explicit_intents:
                entry.update(
                    manual_active_intent=explicit_intents[str(entry["entry_id"])],
                    manual_active_intent_revision_id=str(revision["revision_id"]),
                    manual_active_intent_protection_version=(before["version"] if before else 0) + 1,
                    active_intent_state="CONFIRMED",
                )
                if entry.get("source_issue") == "ACTIVE_INTENT_UNPROVEN":
                    entry.pop("source_issue")
        _store(tx, unit_id, cycle["cycle_id"] if cycle else None, entries, revision, body.reason, record_id)
        compile_settings(tx, unit_id)
        return {**read(tx, unit_id), **receipt, "review_state": receipt["review_status"]}

    return tx.command(f"pond-species-alerts:{unit_id}", body, apply)


_TIMING_FIELDS = (
    "precision",
    "effective_at",
    "actual_date",
    "business_timezone_snapshot",
    "timezone_version",
    "lower_bound",
    "upper_bound",
)


def _stage_rows(tx, unit_id):
    rows = tx.all(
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
    if len(rows) > 2000:
        fail("DEPENDENCY_NOT_READY", "来源阶段历史超过本次核对上限，不能使用截断结果", 409)
    for row in rows:
        provenance = row.get("provenance", {})
        if "active_intent" in provenance:
            row["active_intent"] = provenance["active_intent"]
    return rows


def _stage_projection(entries, rows, at, unit_id, *, keep_active=False):
    result = []
    for original in entries:
        value = dict(original)
        relevant = [row for row in rows if str(row["entry_id"]) == str(value["entry_id"])]
        proof = resolve_stage_at(
            relevant, at, unit_id=unit_id, entry_id=value["entry_id"],
            source_active=value.get("active"),
        )
        value["stage_timing_state"] = proof["resolution"]
        value["stage_change_ids"] = proof["versions"]
        if proof["resolution"] in {"KNOWN", "INACTIVE", "STAGE_UNSET"}:
            value.update(standard_id=proof["standard_id"], active=proof["active"])
            value.pop("inherited_standard_ids", None)
            if (
                value.get("source_issue", "").startswith("STAGE_")
                or value.get("source_issue") == "SOURCE_STAGE_CONFLICT"
            ):
                value.pop("source_issue")
        elif relevant:
            value.update(standard_id=None, source_issue="STAGE_" + proof["resolution"])
        if keep_active:
            value["active"] = original.get("active", True)
            value["manual_override"] = True
            if proof["resolution"] == "INACTIVE":
                value["stage_timing_state"] = "KNOWN" if proof["standard_id"] else "STAGE_UNSET"
        result.append(value)
    return result


def stage_read(tx, unit_id):
    """必要来源元数据沿用逐塘读范围；未记实际时间的旧阶段明确待补，不能猜日期。"""
    _read(tx)
    unit = tx.resource("unit", unit_id)
    row = _row(tx, unit_id)
    rows = _stage_rows(tx, unit_id)
    _, standards = _catalog(tx)
    now = datetime.now(UTC)
    sources = []
    for entry in _enrich(row["entries"] if row else [], standards):
        relevant = [value for value in rows if str(value["entry_id"]) == str(entry["entry_id"])]
        proof = resolve_stage_at(relevant, now, unit_id=unit_id, entry_id=entry["entry_id"])
        if not entry.get("stage_change_ids"):
            proof = {**proof, "resolution": "ACTUAL_TIME_REQUIRED", "standard_id": None}
        if entry.get("source_issue"):
            proof = {**proof, "resolution": "SOURCE_UNAVAILABLE", "standard_id": None}
        sources.append({**entry, "actual_stage": proof, "changes": relevant})
    setting = tx.one(
        "SELECT business_timezone,version FROM farm.site_settings WHERE organization_id=%s AND station_id=%s",
        (tx.org, unit["station_id"]),
    )
    return {
        "unit_id": unit_id,
        "version": row["version"] if row else 0,
        "sources": sources,
        "standard_options": [
            {key: standard[key] for key in ("standard_id", "species_id", "stage_name")}
            for standard in standards
        ],
        "business_timezone": setting["business_timezone"] if setting else None,
        "timezone_version": setting["version"] if setting else None,
        "permissions": permissions(tx, unit=row),
    }


def save_stage_changes(tx, unit_id, body):
    """独立新命令保留旧ProtectionSave散列；POND仍按原作者和事后复核处理。"""
    require(tx, SPECIES_PERMISSION)
    unit = tx.resource("unit", unit_id)

    def apply():
        _lock(tx)
        before = _row(tx, unit_id)
        if not before or before["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "保护来源已有新版本，请保留输入后重新读取", 409)
        if not _may_edit(tx, before):
            fail("SCOPE_FORBIDDEN", SPECIES_EDIT_MESSAGE, 403)
        entries = {str(entry["entry_id"]): entry for entry in before["entries"]}
        existing = _stage_rows(tx, unit_id)
        by_change = {str(row["change_id"]): row for row in existing}
        _, standards = _catalog(tx)
        setting = tx.one(
            "SELECT business_timezone,version FROM farm.site_settings "
            "WHERE organization_id=%s AND station_id=%s",
            (tx.org, unit["station_id"]),
        )
        now = datetime.now(UTC)
        pending = []
        for item in body.changes:
            entry = entries.get(str(item.entry_id))
            if entry is None:
                fail("RESOURCE_NOT_FOUND", "该保护来源不在当前塘", 404)
            prior = by_change.get(str(item.change_id)) if item.change_id else None
            if item.operation != "CREATE" and (
                prior is None
                or str(prior["entry_id"]) != str(item.entry_id)
                or prior["version"] != item.expected_change_version
            ):
                fail("VERSION_CONFLICT", "实际阶段变化已有新版本，请重新读取", 409)
            if isinstance(item, StageVoidInput):
                timing = {key: prior[key] for key in _TIMING_FIELDS}
                standard_id, active = prior["standard_id"], prior["active"]
            else:
                try:
                    timing = normalize_timing(
                        item,
                        business_timezone=setting["business_timezone"] if setting else None,
                        timezone_version=setting["version"] if setting else None,
                        server_now=now,
                    ).payload()
                except StageTimelineError as error:
                    status = 409 if error.reason_code == "STAGE_TIMEZONE_VERSION_CONFLICT" else 422
                    fail(error.reason_code, "请核对已发生的实际时间与基地业务时区版本", status)
                validate_standard_reference(tx, item.standard_id, entry["species_id"], standards)
                active = (
                    entry.get("active", True)
                    if "active_intent" in item.model_fields_set and item.active_intent is None
                    else item.active
                )
                if (
                    str(item.standard_id) != str(entry.get("standard_id"))
                    or active
                    and not entry.get("active")
                ):
                    selected = next((s for s in standards if s["standard_id"] == str(item.standard_id)), None)
                    if item.standard_id and (
                        not selected
                        or any(
                            current_snapshot().get_metric(limit["metric_code"]) is None
                            for limit in selected["limits"]
                        )
                    ):
                        fail("DEPENDENCY_NOT_READY", "新选阶段标准的指标当前不可执行", 409)
                standard_id = item.standard_id
            provenance = {
                key: prior["provenance"][key]
                for key in ("production_basis", "resolves_untimed")
                if prior and key in prior.get("provenance", {})
            }
            if not isinstance(item, StageVoidInput) and "active_intent" in item.model_fields_set:
                provenance["active_intent"] = item.active_intent
            if (
                not entry.get("stage_change_ids")
                and str(standard_id) == str(entry.get("standard_id"))
                and active == entry.get("active")
            ):
                provenance["resolves_untimed"] = {
                    "through_protection_version": before["version"],
                    "standard_id": str(standard_id) if standard_id else None,
                    "active": active,
                }
            pending.append(
                {
                    "organization_id": tx.org,
                    "unit_id": unit_id,
                    "entry_id": item.entry_id,
                    "change_id": prior["change_id"] if prior else uuid4(),
                    "version": prior["version"] + 1 if prior else 1,
                    "operation": item.operation,
                    "standard_id": standard_id,
                    "active": active,
                    **timing,
                    "origin": prior["origin"] if prior else "MANUAL",
                    "source_record_id": entry.get("source_record_id"),
                    "recorded_at": now,
                    "review_state": "EXEMPT" if tx.membership()["is_reviewer"] else "PENDING",
                    "provenance": provenance,
                }
            )
        replaced = {str(row["change_id"]) for row in pending}
        combined = [row for row in existing if str(row["change_id"]) not in replaced] + pending
        changed_entries = {str(item.entry_id) for item in body.changes}
        projected = _stage_projection(
            [entry for key, entry in entries.items() if key in changed_entries],
            combined,
            now,
            unit_id,
        )
        for entry in projected:
            entry["manual_override"] = True
            item = next(item for item in body.changes if str(item.entry_id) == str(entry["entry_id"]))
            entry.pop("active_intent", None)
            if not isinstance(item, StageVoidInput) and "active_intent" in item.model_fields_set:
                entry["active_intent"] = item.active_intent
            if not isinstance(item, StageVoidInput) and (
                "active_intent" in item.model_fields_set and item.active_intent is None
            ):
                entry["active"] = entries[str(item.entry_id)].get("active", True)
        updated = {str(entry["entry_id"]): entry for entry in projected}
        values = [updated.get(key, entry) for key, entry in entries.items()]
        record_id, revision, receipt = _revision(
            tx, "POND_SPECIES_ALERTS", before, body, station_id=unit["station_id"]
        )
        for entry in projected:
            proof_ids = {
                (value["change_id"], value["version"])
                for value in entry.get("stage_change_ids", [])
            }
            explicit = [
                value for value in pending
                if (str(value["change_id"]), value["version"]) in proof_ids
                and value.get("provenance", {}).get("active_intent") in {"ACTIVATE", "DEACTIVATE"}
            ]
            if explicit and all(value["active"] is entry["active"] for value in explicit):
                entry.update(
                    manual_active_intent="ACTIVATE" if entry["active"] else "DEACTIVATE",
                    manual_active_intent_revision_id=str(revision["revision_id"]),
                    manual_active_intent_protection_version=before["version"] + 1,
                    active_intent_state="CONFIRMED",
                )
                if entry.get("source_issue") == "ACTIVE_INTENT_UNPROVEN":
                    entry.pop("source_issue")
        protection_version = _store(tx, unit_id, before["cycle_id"], values, revision, body.reason, record_id)
        _write_stage_changes(
            tx, pending, revision, protection_version, record_id, body.reason, "MANUAL_ACTUAL_STAGE"
        )
        compile_settings(tx, unit_id)
        return {**stage_read(tx, unit_id), **receipt, "review_state": receipt["review_status"]}

    return tx.command(f"pond-species-stage:{unit_id}", body, apply)


def _write_stage_changes(tx, pending, revision, protection_version, record_id, reason, kind):
    for row in pending:
        if row["version"] == 1:
            tx.insert(
                "pond_source_stage_changes",
                {
                    key: row[key]
                    for key in (
                        "organization_id",
                        "change_id",
                        "unit_id",
                        "entry_id",
                        "origin",
                        "source_record_id",
                    )
                }
                | {"current_version": 1, "created_by": tx.actor},
            )
        else:
            tx.execute(
                "UPDATE farm.pond_source_stage_changes SET current_version=%s "
                "WHERE organization_id=%s AND change_id=%s",
                (row["version"], tx.org, row["change_id"]),
            )
        tx.insert(
            "pond_source_stage_versions",
            {
                key: value
                for key, value in row.items()
                if key not in {"origin", "source_record_id", "review_state", "provenance"}
            }
            | {
                "record_id": record_id,
                "record_revision_id": revision["revision_id"],
                "protection_version": protection_version,
                "changed_by": tx.actor,
                "reason": reason,
                "provenance": Jsonb({**row.get("provenance", {}), "kind": kind}),
            },
        )


def _production_stage_changes(tx, unit_id, sources, revision):
    """只记录本次生产修订触达的来源；不从旧arrival/changed_at回填阶段日期。"""
    record_id, at = revision.get("record_id"), revision.get("occurred_at")
    if not record_id or not at or revision.get("operation") == "VOID":
        return []
    touched = [
        entry
        for entry in sources
        if str(record_id)
        in {
            str(entry.get("source_record_id")),
            str(entry.get("last_transfer_record_id")),
        }
    ]
    if not touched:
        return []
    existing = {str(row["change_id"]): row for row in _stage_rows(tx, unit_id)}
    now = datetime.now(UTC)
    try:
        timing = normalize_timing(
            # 放养/转入已由正式生产记录提供实际occurred_at，不使用接收时间。
            StageTimingInput(precision="INSTANT", effective_at=at),
            server_now=now,
        ).payload()
    except StageTimelineError as error:
        fail(error.reason_code, "来源实际发生时间不能在未来", 422)
    pending = []
    for entry in touched:
        key = str(uuid5(UUID(str(entry["entry_id"])), "production-stage:" + str(record_id)))
        prior = existing.get(key)
        standard_id, active = entry.get("standard_id"), entry.get("active", True)
        basis = {
            "record_id": str(record_id),
            "occurred_at": stage_instant(at).isoformat(),
            "standard_id": str(standard_id) if standard_id else None,
            "active": active,
        }
        if prior and prior.get("provenance", {}).get("production_basis") == basis:
            continue
        pending.append(
            {
                "organization_id": tx.org,
                "unit_id": unit_id,
                "entry_id": entry["entry_id"],
                "change_id": key,
                "version": prior["version"] + 1 if prior else 1,
                "operation": "CORRECT" if prior else "CREATE",
                "standard_id": standard_id,
                "active": active,
                **timing,
                "origin": "TRANSFER"
                if str(entry.get("last_transfer_record_id")) == str(record_id)
                else "PRODUCTION",
                "source_record_id": record_id,
                "recorded_at": now,
                "provenance": {"production_basis": basis},
            }
        )
    return pending


def _store(tx, unit_id, cycle_id, entries, revision, reason, record_id=None):
    _, standards = _catalog(tx)
    entries = _enrich(entries, standards)
    before = _row(tx, unit_id)
    version = (before["version"] if before else 0) + 1
    tx.execute(
        """INSERT INTO farm.pond_species_alerts
 (organization_id,unit_id,version,cycle_id,entries,record_id,updated_by) VALUES(%s,%s,%s,%s,%s,%s,%s)
 ON CONFLICT(organization_id,unit_id) DO UPDATE SET version=excluded.version,cycle_id=excluded.cycle_id,
 entries=excluded.entries,record_id=coalesce(excluded.record_id,pond_species_alerts.record_id),
 updated_by=excluded.updated_by,updated_at=now()""",
        (tx.org, unit_id, version, cycle_id, Jsonb(entries), record_id, tx.actor),
    )
    tx.insert(
        "pond_species_alert_versions",
        {
            "organization_id": tx.org,
            "unit_id": unit_id,
            "version": version,
            "cycle_id": cycle_id,
            "entries": Jsonb(entries),
            "revision_id": revision["revision_id"],
            "changed_by": tx.actor,
            "reason": reason,
        },
    )
    return version


# 预警重做（spec §5.1）：旧预警表冻结，生产记录不再同步鱼种保护/旧塘规则/旧事件。
# 旧表原样保留，供回退到旧 release 时使用；旧测试需要旧行为时显式打开本开关。
PRODUCTION_SYNC = False


def sync_after_production(tx, revision):
    """生产记录（放养/补苗/流转/结束轮次及其更正、作废）之后调用；默认什么都不写。"""
    if PRODUCTION_SYNC:
        sync_production(tx, revision)


def sync_production(tx, revision):
    _lock(tx)
    contexts, unknown = source_contexts(tx)
    cycles = tx.all(
        "SELECT c.* FROM farm.unit_cycles c JOIN farm.production_units u USING(unit_id) "
        "WHERE c.organization_id=%s AND u.unit_type='POND' ORDER BY opened_at,cycle_id",
        (tx.org,),
    )
    by_unit = {}
    for cycle in cycles:
        if cycle["state"] in {"OPEN", "CONFLICT"}:
            by_unit.setdefault(str(cycle["unit_id"]), []).append(cycle)
    existing = {
        str(r["unit_id"]): r
        for r in tx.all("SELECT * FROM farm.pond_species_alerts WHERE organization_id=%s", (tx.org,))
    }
    for unit_id in sorted(set(by_unit) | set(existing)):
        active_cycles, before = by_unit.get(unit_id, []), existing.get(unit_id)
        cycle = active_cycles[-1] if active_cycles else None
        cycle_id = str(cycle["cycle_id"]) if cycle else None
        same_cycle = before and (str(before["cycle_id"]) if before["cycle_id"] else None) == cycle_id
        retain_unassigned = before and before["cycle_id"] is None
        old = (
            {e["entry_id"]: e for e in before["entries"]}
            if (same_cycle or retain_unassigned or len(active_cycles) > 1)
            else {}
        )
        entries = []
        sources = [
            source
            for active_cycle in active_cycles
            for source in contexts.get(str(active_cycle["cycle_id"]), {}).values()
        ]
        from . import cycle_lifecycle

        restored = {}
        for active_cycle in active_cycles:
            selected_cycle = str(active_cycle["cycle_id"])
            if not unknown.get(selected_cycle):
                restored.update(cycle_lifecycle.restored_protection(
                    tx, unit_id, active_cycle["cycle_id"], list(contexts.get(selected_cycle, {}).values()),
                ))
        restored_stage_rows = _stage_rows(tx, unit_id) if restored else []
        for source in sources:
            previous = old.pop(source["entry_id"], None)
            restoration = restored.get(source["entry_id"])
            if restoration and restoration["entry"]:
                previous = restoration["entry"]
            preserve_manual = (
                previous
                and (restoration is not None or previous.get("manual_override"))
                and not (
                    restoration is None
                    and
                    source.get("source_issue") == "SOURCE_STAGE_CONFLICT"
                    and source.get("last_transfer_record_id") != previous.get("last_transfer_record_id")
                )
            )
            value = {**source, **(previous if preserve_manual else {})}
            if preserve_manual and not previous.get("inherited_standard_ids"):
                value.pop("inherited_standard_ids", None)
                if value.get("source_issue") == "SOURCE_STAGE_CONFLICT" and not previous.get("source_issue"):
                    value.pop("source_issue")
            # 更正来源时间保留人工阶段，事实字段仍取当前有效修订。
            value.update(source_record_id=source["source_record_id"], arrival_at=source["arrival_at"])
            if not source.get("source_issue") and not (
                restoration and (value.get("source_issue", "").startswith("STAGE_")
                                 or value.get("source_issue") == "SOURCE_STAGE_CONFLICT")
            ):
                value.pop("source_issue", None)
            if restoration:
                if restoration["manual_phase"]:
                    value["manual_override"] = True
                if any(str(row["entry_id"]) == str(value["entry_id"]) for row in restored_stage_rows):
                    value = _stage_projection([value], restored_stage_rows, datetime.now(UTC), unit_id,
                                              keep_active=True)[0]
                value["active"] = restoration["active"]
                value["active_intent_state"] = "CONFIRMED" if restoration["known"] else "UNPROVEN"
                if not restoration["known"]:
                    value["source_issue"] = "ACTIVE_INTENT_UNPROVEN"
            elif previous and previous.get("active_intent_state") == "UNPROVEN":
                value["active"] = previous.get("active", False)
                value["active_intent_state"] = "UNPROVEN"
                value["source_issue"] = "ACTIVE_INTENT_UNPROVEN"
            if len(active_cycles) > 1:
                value["source_issue"] = "CYCLE_CONFLICT"
            entries.append(value)
        for entry in old.values():
            entries.append(
                entry if entry["origin"] == "MANUAL" else {**entry, "source_issue": "SOURCE_REVOKED"}
            )
        if not cycle:
            # 无轮次的人工登记不是清塘依据；只在该保护轮次明确结束/作废后停用。
            entries = [
                {**e, "active": False} if before and before["cycle_id"] else e
                for e in (before["entries"] if before else [])
            ]
        if unknown.get(cycle_id):
            for e in entries:
                e["source_issue"] = "SOURCE_UNKNOWN"
        entries.sort(key=lambda e: e["entry_id"])
        _, standards = _catalog(tx)
        entries = _enrich(entries, standards)
        stage_changes = _production_stage_changes(tx, unit_id, sources, revision)
        for entry in entries:
            created = next(
                (row for row in stage_changes if str(row["entry_id"]) == str(entry["entry_id"])), None
            )
            if created and not entry.get("manual_override"):
                entry["stage_change_ids"] = [
                    {"change_id": str(created["change_id"]), "version": created["version"]}
                ]
                entry["stage_timing_state"] = "KNOWN" if entry.get("standard_id") else "STAGE_UNSET"
        if (
            before
            and (str(before["cycle_id"]) if before["cycle_id"] else None) == cycle_id
            and before["entries"] == entries
            and not stage_changes
        ):
            continue
        if not entries and not before:
            continue
        version = _store(
            tx, unit_id, cycle["cycle_id"] if cycle else None, entries, revision, "生产记录同步保护来源"
        )
        if stage_changes:
            _write_stage_changes(
                tx,
                stage_changes,
                revision,
                version,
                revision["record_id"],
                "生产记录同步实际阶段",
                "PRODUCTION_OCCURRED_AT",
            )
        compile_settings(tx, unit_id)


def validate_intake_standard(tx, body, species_id):
    if body.alert_standard_id is None:
        return
    _, standards = _catalog(tx)
    validate_standard_reference(tx, body.alert_standard_id, species_id, standards)


def validate_standard_reference(tx, standard_id, species_id, standards):
    if standard_id is None:
        return
    selected = next((s for s in standards if str(standard_id) == s["standard_id"]), None)
    if selected:
        if str(species_id) != selected["species_id"]:
            fail("VALIDATION_FAILED", "阶段标准不属于该鱼种", 422)
        return
    # 离线时已选的公司历史标准仍是来源依据；不将旧阈值恢复为当前执行标准。
    historical = tx.one(
        """SELECT 1 FROM farm.species_alert_standard_versions v
 CROSS JOIN LATERAL jsonb_array_elements(v.standards) item WHERE v.organization_id=%s
 AND item->>'standard_id'=%s AND item->>'species_id'=%s LIMIT 1""",
        (tx.org, str(standard_id), str(species_id)),
    )
    if not historical:
        fail("VALIDATION_FAILED", "请选择该鱼种的有效阶段标准", 422)


def summary(tx, unit_id, base_rules=None):
    row = _row(tx, unit_id)
    _, standards = _catalog(tx)
    return ranges(
        row["entries"] if row else [],
        standards,
        base_rules or (),
        any(e.get("source_issue") for e in (row["entries"] if row else [])),
    )


def evidence(tx, unit_id, base_rules):
    value = summary(tx, unit_id, base_rules)
    # 提醒可见范围不附带来源供应商、放养数量或其他塘资料。
    return {
        "state": value["state"],
        "effective_ranges": value["effective_ranges"],
        "missing": value["missing"],
        "conflicts": value["conflicts"],
    }


def coverage(tx, unit_ids):
    if not unit_ids:
        return {"standard_incomplete_units": 0, "standard_conflict_units": 0}
    _, standards = _catalog(tx)
    configured = {
        str(r["unit_id"]): r
        for r in tx.all(
            "SELECT * FROM farm.pond_species_alerts WHERE organization_id=%s AND unit_id=ANY(%s::uuid[])",
            (tx.org, unit_ids),
        )
    }
    settings = {
        str(r["unit_id"]): r
        for r in tx.all(
            "SELECT unit_id,rules,base_rules FROM farm.pond_alert_settings WHERE organization_id=%s "
            "AND unit_id=ANY(%s::uuid[])",
            (tx.org, unit_ids),
        )
    }
    incomplete = conflicts = 0
    for identifier in unit_ids:
        row, setting = configured.get(str(identifier)), settings.get(str(identifier))
        entries = row["entries"] if row else []
        if row and entries and not any(e.get("active") for e in entries):
            continue
        base = (
            (setting["base_rules"] if setting["base_rules"] is not None else setting["rules"])
            if setting
            else []
        )
        result = ranges(entries, standards, base, any(e.get("source_issue") for e in entries))
        incomplete += result["state"] == "INCOMPLETE"
        conflicts += result["state"] == "CONFLICT"
    return {"standard_incomplete_units": incomplete, "standard_conflict_units": conflicts}


def compose_rules(base_rules, protection):
    """仅编译界限；持续、等级、恢复等完全沿用塘原配置。"""
    from .pond_alerts import AlertRule

    indexed = {r["metric_code"]: r for r in protection["effective_ranges"]}
    result = []
    for original in base_rules:
        rule = dict(original)
        metric = current_snapshot().get_metric(rule["metric_code"])
        if metric is None or metric.value_type != ValueType.NUMBER:
            # 旧界限仍由ranges返回；不可执行目录不能阻断其他指标编译。
            continue
        standard = indexed.get(rule["metric_code"], {})
        for side, aggregate in (("lower", max), ("upper", min)):
            candidates = [Decimal(v) for v in (rule.get(side), standard.get(side)) if v is not None]
            rule[side] = number_text(aggregate(candidates)) if candidates else None
        if rule["lower"] is None and rule["upper"] is None:
            continue
        # 交集为空仍分别评价有效上下界，不能由空区间停止所有预警。
        conflict = (
            rule["lower"] is not None
            and rule["upper"] is not None
            and Decimal(rule["lower"]) >= Decimal(rule["upper"])
        )
        pieces = ("lower", "upper") if conflict else (None,)
        for side in pieces:
            compiled = dict(rule)
            if side:
                other = "upper" if side == "lower" else "lower"
                compiled["rule_id"] = str(uuid5(UUID(str(rule["rule_id"])), "species-conflict:" + side))
                compiled[other] = compiled["recovery_" + other] = None
            # 收紧后的恢复线只能留在有效安全区间；不将旧更松恢复线误作恢复。
            if compiled["lower"] is not None and (
                side
                or original.get("lower") is None
                or Decimal(compiled["lower"]) != Decimal(original["lower"])
            ):
                compiled["recovery_lower"] = number_text(
                    max(
                        Decimal(compiled["lower"]),
                        Decimal(compiled.get("recovery_lower") or compiled["lower"]),
                    ),
                )
            if compiled["upper"] is not None and (
                side
                or original.get("upper") is None
                or Decimal(compiled["upper"]) != Decimal(original["upper"])
            ):
                compiled["recovery_upper"] = number_text(
                    min(
                        Decimal(compiled["upper"]),
                        Decimal(compiled.get("recovery_upper") or compiled["upper"]),
                    ),
                )
            if (
                compiled.get("recovery_lower") is not None
                and compiled.get("recovery_upper") is not None
                and Decimal(compiled["recovery_lower"]) > Decimal(compiled["recovery_upper"])
            ):
                compiled["recovery_lower"], compiled["recovery_upper"] = compiled["lower"], compiled["upper"]
            result.append(AlertRule.model_validate(compiled).model_dump(mode="json"))
    return result


def stabilize_rules(compiled, previous):
    def semantic(rule):
        return {
            key: number_text(value)
            if key in {"lower", "upper", "recovery_lower", "recovery_upper"} and value is not None
            else value
            for key, value in rule.items()
        }

    prior = {str(rule["rule_id"]): rule for rule in previous}
    return [
        prior[str(rule["rule_id"])]
        if str(rule["rule_id"]) in prior and semantic(prior[str(rule["rule_id"])]) == semantic(rule)
        else rule
        for rule in compiled
    ]


def validate_tightening(proposed, previous, protection):
    ranges_by_code = {r["metric_code"]: r for r in protection["effective_ranges"]}
    prior = {str(r["rule_id"]): r for r in previous}
    for rule in proposed:
        baseline = ranges_by_code.get(rule["metric_code"], {})
        old = prior.get(str(rule["rule_id"]), {})
        if old.get("metric_code") != rule["metric_code"]:
            old = {}
        for side in ("lower", "upper"):
            boundary, value = baseline.get(side), rule.get(side)
            if boundary is None or equal_number(old.get(side), value):
                continue
            looser = value is not None and (
                Decimal(value) < Decimal(boundary) if side == "lower" else Decimal(value) > Decimal(boundary)
            )
            if looser:
                fail("SPECIES_STANDARD_RELAXATION_FORBIDDEN", "单塘只能调严鱼种保护标准", 422)
        lower_values = [Decimal(v) for v in (baseline.get("lower"), rule.get("lower")) if v is not None]
        upper_values = [Decimal(v) for v in (baseline.get("upper"), rule.get("upper")) if v is not None]
        lower, upper = max(lower_values, default=None), min(upper_values, default=None)
        conflict = lower is not None and upper is not None and lower >= upper
        for side in ("lower", "upper"):
            recovery = rule.get("recovery_" + side)
            if recovery is None or equal_number(recovery, old.get("recovery_" + side)):
                continue
            value = Decimal(recovery)
            if (
                side == "lower"
                and (lower is None or value < lower or not conflict and upper is not None and value > upper)
                or side == "upper"
                and (upper is None or value > upper or not conflict and lower is not None and value < lower)
            ):
                fail("RECOVERY_RANGE_INVALID", "恢复线必须位于本塘最终保护范围内", 422)
        recovery_lower = Decimal(rule["recovery_lower"]) if rule.get("recovery_lower") is not None else lower
        recovery_upper = Decimal(rule["recovery_upper"]) if rule.get("recovery_upper") is not None else upper
        changed = any(
            not equal_number(rule.get("recovery_" + side), old.get("recovery_" + side))
            for side in ("lower", "upper")
        )
        if (
            changed
            and not conflict
            and recovery_lower is not None
            and recovery_upper is not None
            and recovery_lower > recovery_upper
        ):
            fail("RECOVERY_RANGE_INVALID", "恢复区间不能为空", 422)


def compile_settings(tx, unit_id):
    from . import pond_alerts

    row = tx.one(
        "SELECT * FROM farm.pond_alert_settings WHERE organization_id=%s AND unit_id=%s FOR UPDATE",
        (tx.org, unit_id),
    )
    if not row:
        return
    base = row["base_rules"] if row.get("base_rules") is not None else row["rules"]
    protection = summary(tx, unit_id, base)
    compiled = stabilize_rules(compose_rules(base, protection), row["rules"])
    if digest(compiled) == digest(row["rules"]):
        return
    updated = tx.one(
        "UPDATE farm.pond_alert_settings SET rules=%s,base_rules=%s,version=version+1,updated_by=%s,"
        "updated_at=now() WHERE organization_id=%s AND unit_id=%s RETURNING *",
        (Jsonb(compiled), Jsonb(base), tx.actor, tx.org, unit_id),
    )
    tx.insert(
        "pond_alert_setting_audits",
        {
            "organization_id": tx.org,
            "unit_id": unit_id,
            "actor_id": tx.actor,
            "previous_value": Jsonb(serializable(row)),
            "new_value": Jsonb(serializable(updated)),
        },
    )
    changed = pond_alerts.changed_rule_ids(row["rules"], compiled)
    if changed:
        tx.execute(
            "UPDATE farm.pond_alert_events SET status='RETIRED',updated_at=now(),revision=revision+1 "
            "WHERE organization_id=%s AND unit_id=%s AND status='ACTIVE' AND rule_id=ANY(%s::uuid[])",
            (tx.org, unit_id, changed),
        )
