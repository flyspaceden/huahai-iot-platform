"""只解释本次转塘记录引入的轮次；事实、照片及批次历史不回写。"""

from datetime import UTC, datetime

from psycopg.types.json import Jsonb

from .repository import fail, serializable
from .stage_timeline import resolve_stage_at


def _known_transfer_origin(tx, cycle, record_id):
    if str(cycle["open_record_id"]) != str(record_id):
        return False
    return bool(
        tx.one(
            """SELECT r.revision_id FROM farm.production_events e
        JOIN farm.record_revisions r ON r.revision_id=e.revision_id AND r.organization_id=e.organization_id
        JOIN farm.business_records b ON b.record_id=r.record_id AND b.organization_id=r.organization_id
        JOIN farm.production_event_lines l ON l.revision_id=e.revision_id
          AND l.organization_id=e.organization_id
        WHERE e.organization_id=%s AND r.record_id=%s AND b.record_kind='TRANSFER'
        AND e.event_type='TRANSFER' AND l.cycle_id=%s AND l.direction='IN'
        AND (l.count_value>0 OR l.weight_kg>0) LIMIT 1""",
            (tx.org, record_id, cycle["cycle_id"]),
        )
    )


def _current_reference(tx, cycle_id, record_id, *, own):
    relation = "=" if own else "<>"
    return bool(
        tx.one(
            f"""SELECT r.revision_id FROM farm.production_events e
        JOIN farm.record_revisions r ON r.revision_id=e.revision_id AND r.organization_id=e.organization_id
        JOIN farm.business_records b ON b.current_revision_id=r.revision_id
          AND b.organization_id=r.organization_id
        WHERE e.organization_id=%s AND r.record_id{relation}%s AND r.operation<>'VOID'
        AND (e.primary_cycle_id=%s OR EXISTS(
          SELECT 1 FROM farm.production_event_lines l WHERE l.organization_id=e.organization_id
          AND l.revision_id=e.revision_id AND l.cycle_id=%s)) LIMIT 1""",
            (tx.org, record_id, cycle_id, cycle_id),
        )
    )


def _snapshot(tx, cycle):
    protection = tx.one(
        "SELECT version,cycle_id FROM farm.pond_species_alerts WHERE organization_id=%s AND unit_id=%s",
        (tx.org, cycle["unit_id"]),
    )
    return serializable(
        {
            key: cycle.get(key)
            for key in [
                "state",
                "version",
                "opened_at",
                "closed_at",
                "close_record_id",
                "void_record_id",
                "date_issue_codes",
            ]
        }
        | {"species_protection": dict(protection) if protection else None}
    )


def _change(tx, cycle, revision, *, state, action, reason):
    tx.resource("unit", cycle["unit_id"], True)
    before = _snapshot(tx, cycle)
    changes = getattr(tx, "_cycle_lifecycle_changes", {})
    key = str(cycle["cycle_id"])
    if key in changes:
        fail("VERSION_CONFLICT", "同一轮次的状态依据需要重新核对", 409)
    restoring = state != "VOIDED"
    updated = tx.one(
        """UPDATE farm.unit_cycles SET state=%s,void_record_id=%s,closed_at=%s,close_record_id=%s,
        version=version+1 WHERE organization_id=%s AND cycle_id=%s AND version=%s RETURNING *""",
        (
            state,
            None if restoring else revision["record_id"],
            None if restoring else cycle.get("closed_at"),
            None if restoring else cycle.get("close_record_id"),
            tx.org,
            cycle["cycle_id"],
            cycle["version"],
        ),
    )
    if not updated:
        fail("VERSION_CONFLICT", "轮次状态已有新版，请重新核对", 409)
    changes[key] = {
        "before": before,
        "action": action,
        "reason": reason,
        "state": state,
        "record_id": revision["record_id"],
        "revision_id": revision["revision_id"],
    }
    tx._cycle_lifecycle_changes = changes
    return updated


def reconcile_removed_transfer_cycles(tx, record_id, revision):
    """只凭明确首次转入证据判断；零余额、照片或不明历史都不是作废依据。"""
    if str(revision["record_id"]) != str(record_id):
        fail("VALIDATION_FAILED", "轮次状态与触发记录不一致", 422)
    cycles = tx.all(
        """SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND open_record_id=%s
        ORDER BY cycle_id FOR UPDATE""",
        (tx.org, record_id),
    )
    touched = set()
    for cycle in cycles:
        if cycle["state"] == "VOIDED" or not _known_transfer_origin(tx, cycle, record_id):
            continue
        tx.resource("unit", cycle["unit_id"], True)
        touched.add(cycle["cycle_id"])
        if _current_reference(tx, cycle["cycle_id"], record_id, own=True):
            continue
        if _current_reference(tx, cycle["cycle_id"], record_id, own=False):
            tx.discrepancy(revision, "CYCLE", cycle["cycle_id"], "INITIAL_TRANSFER_SOURCE_REMOVED_WITH_FACTS")
            continue
        _change(
            tx, cycle, revision, state="VOIDED", action="AUTO_VOID", reason="INITIAL_TRANSFER_SOURCE_REMOVED"
        )
    return touched


def restore_transfer_cycle(tx, cycle_id, unit_id, when, record_id, revision):
    """只有同一更正记录明确作废过的首次转入轮次，才允许按原ID恢复。"""
    if str(revision["record_id"]) != str(record_id):
        fail("VALIDATION_FAILED", "恢复轮次的更正依据不一致", 422)
    if cycle_id:
        row = tx.one(
            "SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND cycle_id=%s FOR UPDATE",
            (tx.org, cycle_id),
        )
        candidates = [row] if row and row["state"] == "VOIDED" else []
    else:
        candidates = tx.all(
            """SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s
            AND open_record_id=%s AND state='VOIDED' ORDER BY cycle_id FOR UPDATE""",
            (tx.org, unit_id, record_id),
        )
    proven = []
    for cycle in candidates:
        if unit_id and str(cycle["unit_id"]) != str(unit_id):
            fail("VALIDATION_FAILED", "塘期不属于所选单元", 422)
        tx.resource("unit", cycle["unit_id"], True)
        if not _known_transfer_origin(tx, cycle, record_id):
            continue
        evidence = tx.one(
            """SELECT e.* FROM farm.cycle_lifecycle_events e JOIN farm.record_revisions r
            ON r.revision_id=e.trigger_revision_id AND r.organization_id=e.organization_id
            WHERE e.organization_id=%s AND e.cycle_id=%s AND r.record_id=%s
            AND e.action='AUTO_VOID' ORDER BY e.version_after DESC,e.event_id DESC LIMIT 1""",
            (tx.org, cycle["cycle_id"], record_id),
        )
        if evidence and str(cycle.get("void_record_id")) == str(record_id):
            proven.append((cycle, evidence))
    if len(proven) > 1:
        fail("VERSION_CONFLICT", "原转入轮次不唯一，请先核对历史", 409)
    if not proven and candidates and not cycle_id:
        fail("VERSION_CONFLICT", "原转入轮次的作废依据尚未确认，不能自动新建替代轮次", 409)
    if not proven:
        return None
    cycle, evidence = proven[0]
    if when < cycle["opened_at"]:
        fail("VALIDATION_FAILED", "作业早于本轮开始，请先核对原始日期", 422)
    newer = tx.all(
        """SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s AND cycle_id<>%s
        AND state<>'VOIDED' AND (closed_at IS NULL OR closed_at>=%s) ORDER BY cycle_id FOR UPDATE""",
        (tx.org, cycle["unit_id"], cycle["cycle_id"], cycle["opened_at"]),
    )
    conflict = bool(newer)
    restored = _change(
        tx,
        cycle,
        revision,
        state="CONFLICT" if conflict else "OPEN",
        action="RESTORE_CONFLICT" if conflict else "AUTO_RESTORE",
        reason="INITIAL_TRANSFER_RESTORE_NEW_CYCLE_CONFLICT"
        if conflict
        else "INITIAL_TRANSFER_SOURCE_RESTORED",
    )
    restoring = getattr(tx, "_restored_transfer_cycles", {})
    restoring[str(cycle["cycle_id"])] = evidence
    tx._restored_transfer_cycles = restoring
    if conflict:
        for row in [cycle, *newer]:
            tx.discrepancy(revision, "CYCLE", row["cycle_id"], "INITIAL_TRANSFER_RESTORE_NEW_CYCLE_CONFLICT")
    return restored


def flush(tx, revision):
    """日期及保护来源已同步后，冻结本次事务最终状态；重放仍由原命令幂等保护。"""
    for key, change in getattr(tx, "_cycle_lifecycle_changes", {}).items():
        if (
            str(change["record_id"]) != str(revision["record_id"])
            or change["revision_id"] != revision["revision_id"]
        ):
            fail("VERSION_CONFLICT", "轮次审计与当前触发版本不一致", 409)
        cycle = tx.cycle(key, True)
        before, after = change["before"], _snapshot(tx, cycle)
        if after["state"] != change["state"] or after["version"] <= before["version"]:
            fail("VERSION_CONFLICT", "轮次审计状态已有变化，请重新核对", 409)
        tx.insert(
            "cycle_lifecycle_events",
            {
                "organization_id": tx.org,
                "station_id": cycle["station_id"],
                "cycle_id": cycle["cycle_id"],
                "trigger_revision_id": revision["revision_id"],
                "action": change["action"],
                "from_state": before["state"],
                "to_state": after["state"],
                "version_before": before["version"],
                "version_after": after["version"],
                "reason_code": change["reason"],
                "before_context": Jsonb(serializable(before)),
                "after_context": Jsonb(serializable(after)),
                "actor_id": tx.actor,
                "occurred_at": revision["occurred_at"],
            },
        )
    tx._cycle_lifecycle_changes = {}
    tx._restored_transfer_cycles = {}


def restored_protection(tx, unit_id, cycle_id, sources):
    """用原保护版本及当前有效明确启停恢复；旧不明意图不猜。"""
    evidence = getattr(tx, "_restored_transfer_cycles", {}).get(str(cycle_id))
    if not evidence or not sources:
        return {}
    tx.resource("unit", unit_id, True)
    pointer = evidence.get("before_context", {}).get("species_protection")
    empty = {
        str(entry["entry_id"]): {"entry": {}, "active": False, "known": False, "manual_phase": False}
        for entry in sources
    }
    if (
        not isinstance(pointer, dict)
        or str(pointer.get("cycle_id")) != str(cycle_id)
        or type(pointer.get("version")) is not int
        or pointer["version"] < 1
    ):
        return empty
    version = tx.one(
        """SELECT entries FROM farm.pond_species_alert_versions WHERE organization_id=%s AND unit_id=%s
        AND version=%s AND cycle_id=%s""",
        (tx.org, unit_id, pointer["version"], cycle_id),
    )
    if not version or not isinstance(version.get("entries"), list):
        return empty
    from .species_alerts import _stage_rows

    stage_rows = _stage_rows(tx, unit_id)
    history = tx.all(
        """SELECT v.version,v.entries,v.revision_id,ARRAY(SELECT sv.entry_id::text
        FROM farm.pond_source_stage_versions sv WHERE sv.organization_id=v.organization_id
        AND sv.unit_id=v.unit_id AND sv.record_revision_id=v.revision_id) AS stage_entry_ids
        FROM farm.pond_species_alert_versions v
        JOIN farm.record_revisions r ON r.revision_id=v.revision_id AND r.organization_id=v.organization_id
        JOIN farm.business_records b ON b.record_id=r.record_id AND b.organization_id=r.organization_id
        WHERE v.organization_id=%s AND v.unit_id=%s AND v.version>%s
        AND b.record_kind='POND_SPECIES_ALERTS' ORDER BY v.version LIMIT 10001""",
        (tx.org, unit_id, pointer["version"]),
    )
    if len(history) > 10000:
        fail("DEPENDENCY_NOT_READY", "来源保护历史超过本次核对上限，不能使用截断结果", 409)
    original = {
        str(entry["entry_id"]): entry
        for entry in version["entries"]
        if isinstance(entry, dict) and entry.get("entry_id")
    }
    result = {}
    for source in sources:
        key = str(source["entry_id"])
        before = original.get(key)
        identity = ("entry_id", "species_id", "origin", "source_record_id", "manual_source_id")
        if not before or any(str(before.get(field)) != str(source.get(field)) for field in identity):
            result[key] = empty[key]
            continue
        intent = before.get("manual_active_intent")
        known = intent in {"ACTIVATE", "DEACTIVATE"} or before.get("active") is True
        active = (
            intent == "ACTIVATE" if intent in {"ACTIVATE", "DEACTIVATE"} else before.get("active") is True
        )
        latest, manual_phase = before, False
        decisions = []
        for row in history:
            if not isinstance(row.get("entries"), list):
                decisions.append((row["version"], False, False))
                continue
            snapshot = next(
                (
                    entry
                    for entry in row["entries"]
                    if isinstance(entry, dict) and str(entry.get("entry_id")) == key
                ),
                None,
            )
            if snapshot is not None:
                latest = snapshot
                manual_phase = True
            if not isinstance(row.get("stage_entry_ids"), list):
                decisions.append((row["version"], False, False))
                continue
            if row["stage_entry_ids"]:
                # 实际阶段的CREATE/CORRECT/VOID只认下方当前有效版本，不能沿保存顺序复活旧启停。
                continue
            selected = snapshot
            if selected is None:
                continue
            if "active_intent" not in selected:
                explicit = selected.get("manual_active_intent")
                decision = explicit == "ACTIVATE"
                proven = (
                    explicit in {"ACTIVATE", "DEACTIVATE"}
                    and str(selected.get("manual_active_intent_revision_id")) == str(row["revision_id"])
                    and selected.get("active") is decision
                )
                decisions.append((row["version"], decision if proven else False, proven))
            elif selected["active_intent"] in {"ACTIVATE", "DEACTIVATE"}:
                decision = selected["active_intent"] == "ACTIVATE"
                decisions.append((row["version"], decision, selected.get("active") is decision))
        manual_rows = [
            row for row in stage_rows if str(row.get("entry_id")) == key and row.get("origin") == "MANUAL"
        ]
        source_records = {
            str(value)
            for value in (source.get("source_record_id"), source.get("last_transfer_record_id"))
            if value
        }
        production_rows = [
            row
            for row in stage_rows
            if str(row.get("entry_id")) == key
            and row.get("origin") in {"PRODUCTION", "TRANSFER"}
            and str(row.get("source_record_id")) in source_records
            and isinstance(row.get("provenance", {}).get("production_basis"), dict)
            and str(row["provenance"]["production_basis"].get("record_id")) == str(row["source_record_id"])
            and row["active"] is True
            and row["provenance"]["production_basis"].get("active") is True
        ]
        relevant = [*manual_rows, *production_rows]
        current_changes = {str(row["change_id"]): row for row in relevant}
        original_proof_replaced = False
        for proof in before.get("stage_change_ids", []):
            current = current_changes.get(str(proof.get("change_id")))
            if current and (current["version"] != proof.get("version") or current.get("operation") == "VOID"):
                decision_revision = before.get("manual_active_intent_revision_id")
                original_stage = (
                    tx.one(
                        "SELECT record_revision_id,provenance FROM farm.pond_source_stage_versions "
                        "WHERE organization_id=%s AND unit_id=%s AND entry_id=%s "
                        "AND change_id=%s AND version=%s",
                        (tx.org, unit_id, key, proof.get("change_id"), proof.get("version")),
                    )
                    if decision_revision
                    else None
                )
                if (
                    original_stage
                    and original_stage.get("record_revision_id")
                    and str(original_stage["record_revision_id"]) != str(decision_revision)
                ):
                    # 后来在配置页另行明确停用仍然有效，不能随这条旧阶段变化一起撤销。
                    continue
                # 原保护依赖的人工变化已被替换；单凭旧快照不能证明启停仍有效。
                known, active = False, False
                original_proof_replaced = intent in {"ACTIVATE", "DEACTIVATE"} and (
                    not decision_revision
                    or bool(
                        original_stage
                        and str(original_stage.get("record_revision_id")) == str(decision_revision)
                        and original_stage.get("provenance", {}).get("active_intent") == intent
                    )
                )
        activity_rows = [
            row
            for row in relevant
            if row.get("operation") != "VOID"
            and (
                "active_intent" not in row.get("provenance", {})
                or row["provenance"]["active_intent"] is not None
            )
        ]
        if activity_rows:
            proof = resolve_stage_at(activity_rows, datetime.now(UTC), unit_id=unit_id, entry_id=key)
            selected_ids = {(value["change_id"], value["version"]) for value in proof["versions"]}
            selected = [
                row for row in activity_rows if (str(row["change_id"]), row["version"]) in selected_ids
            ]
            changed = [row for row in selected if row["protection_version"] > pointer["version"]]
            stage_known = proof["resolution"] in {"KNOWN", "INACTIVE", "STAGE_UNSET"} and all(
                row in production_rows
                or (
                    row.get("provenance", {}).get("active_intent")
                    == ("ACTIVATE" if proof["active"] else "DEACTIVATE")
                )
                for row in selected
            )
            if changed:
                decisions.append(
                    (
                        max(row["protection_version"] for row in changed),
                        proof["active"] if stage_known else False,
                        stage_known,
                    )
                )
            elif stage_known and (original_proof_replaced or before.get("active") is proof["active"]):
                known, active = True, proof["active"]
        # 阶段版本只关联实际触达来源；缺现行证明时也不能借整份快照猜成KEEP。
        for row in history:
            if key not in row.get("stage_entry_ids", []):
                continue
            snapshot = next(
                (
                    entry
                    for entry in row.get("entries", [])
                    if isinstance(entry, dict) and str(entry.get("entry_id")) == key
                ),
                {},
            )
            if not manual_rows and not ("active_intent" in snapshot and snapshot["active_intent"] is None):
                decisions.append((row["version"], False, False))
        for _, decision, decision_known in sorted(decisions):
            known, active = decision_known, decision if decision_known else False
        if any(str(latest.get(field)) != str(source.get(field)) for field in identity):
            result[key] = empty[key]
            continue
        result[key] = {
            "entry": dict(latest),
            "active": active if known else False,
            "known": known,
            "manual_phase": manual_phase,
        }
    return result


def read_events(tx, *, cycle_ids=(), revision_ids=()):
    tx.require("production.read")
    if not cycle_ids and not revision_ids:
        return []
    scope, scope_params = tx.scope_sql("unit", "u")
    events = tx.all(
        f"""SELECT e.*,c.unit_id,r.record_id AS trigger_record_id FROM farm.cycle_lifecycle_events e
        JOIN farm.unit_cycles c ON c.cycle_id=e.cycle_id AND c.organization_id=e.organization_id
          AND c.station_id=e.station_id
        JOIN farm.production_units u ON u.unit_id=c.unit_id AND u.organization_id=c.organization_id
        JOIN farm.record_revisions r ON r.revision_id=e.trigger_revision_id
          AND r.organization_id=e.organization_id
        WHERE e.organization_id=%s AND ({scope})
        AND (e.cycle_id=ANY(%s::uuid[]) OR e.trigger_revision_id=ANY(%s::uuid[]))
        ORDER BY e.cycle_id,e.version_after,e.event_id LIMIT 10001""",
        (tx.org, *scope_params, list(cycle_ids), list(revision_ids)),
    )
    if len(events) > 10000:
        fail("DIRECTORY_TOO_LARGE", "轮次审计记录超过本次读取上限，请按记录版本缩小范围", 422)
    return events
