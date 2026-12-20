"""逐次生产事件及有依据的生命周期；混塘不构造来源余量。"""

from decimal import Decimal
from uuid import uuid4

from psycopg.types.json import Jsonb

from . import cycle_lifecycle, formulas
from . import models as m
from .repository import digest, fail, serializable


def effective_links(tx, cycle_id, when=None):
    return tx.all(
        """SELECT DISTINCT l.batch_id FROM farm.cycle_batch_links l
        JOIN farm.record_revisions r ON r.revision_id=l.introduced_by_revision_id
        JOIN farm.business_records b ON b.current_revision_id=r.revision_id
        WHERE l.organization_id=%s AND l.cycle_id=%s AND r.operation<>'VOID'
        AND l.valid_until IS NULL AND (%s::timestamptz IS NULL OR l.valid_from<=%s)""",
        (tx.org, cycle_id, when, when),
    )


def cycle_for(
    tx, cycle_id, unit_id, when, record_id, create=False, close_correction=False, opening_correction=False,
    opening_revision=None, opening_kind="TRANSFER",
):
    if opening_revision is not None:
        restored = cycle_lifecycle.restore_opening_cycle(
            tx, cycle_id, unit_id, when, record_id, opening_revision, kind=opening_kind,
        )
        if restored is not None:
            return restored
    if opening_correction and not cycle_id and unit_id:
        own = tx.all(
            """SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s
            AND open_record_id=%s AND state<>'VOIDED' ORDER BY cycle_id FOR UPDATE""",
            (tx.org, unit_id, record_id),
        )
        if len(own) > 1:
            fail("VERSION_CONFLICT", "原始轮次不唯一，请指定并核对塘期", 409)
        if own:
            cycle_id = own[0]["cycle_id"]
    if cycle_id:
        found = tx.one(
            "SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND cycle_id=%s FOR UPDATE",
            (tx.org, cycle_id),
        )
        if found:
            if found["state"] == "VOIDED":
                fail("DEPENDENCY_VOIDED", "依赖的放养轮次已作废，请核对原记录；不能补传到作废轮次", 409)
            tx.resource("unit", found["unit_id"])
            if unit_id and str(found["unit_id"]) != str(unit_id):
                fail("VALIDATION_FAILED", "塘期不属于所选单元", 422)
            correcting_open = opening_correction and found["open_record_id"] == record_id
            if when < found["opened_at"] and not correcting_open:
                fail("VALIDATION_FAILED", "作业早于本轮开始", 422)
            if found["closed_at"] and when > found["closed_at"] and not (close_correction or correcting_open):
                fail("VALIDATION_FAILED", "普通作业必须实际发生在结束前", 422)
            return found
        if not create or not unit_id:
            fail("DEPENDENCY_NOT_READY", "塘期尚未创建", 409)
    if not unit_id:
        fail("VALIDATION_FAILED", "缺少单元", 422)
    unit = tx.resource("unit", unit_id, True)
    candidates = tx.all(
        """SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s
        AND state<>'VOIDED' AND opened_at<=%s AND (closed_at IS NULL OR closed_at>=%s) ORDER
 BY opened_at FOR UPDATE""",
        (tx.org, unit_id, when, when),
    )
    if len(candidates) > 1 or (candidates and candidates[0]["state"] == "CONFLICT"):
        fail("VERSION_CONFLICT", "本单元历史轮次存在冲突，请指定并核对塘期", 409)
    if candidates:
        if cycle_id and str(candidates[0]["cycle_id"]) != str(cycle_id):
            fail("VERSION_CONFLICT", "该单元已有同时间养殖轮次", 409)
        return candidates[0]
    if not create:
        fail("DEPENDENCY_NOT_READY", "请先建立对应养殖轮次", 409)
    open_now = tx.one(
        "SELECT cycle_id FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s AND state='OPEN'",
        (tx.org, unit_id),
    )
    if open_now:
        fail("VERSION_CONFLICT", "该单元已有尚未结束轮次", 409)
    return tx.insert(
        "unit_cycles",
        {
            "cycle_id": cycle_id or uuid4(),
            "organization_id": tx.org,
            "station_id": unit["station_id"],
            "unit_id": unit_id,
            "opened_at": when,
            "open_record_id": record_id,
        },
    )


def change_cycle_start(tx, cycle, revision, when):
    if cycle["open_record_id"] != revision["record_id"] or cycle["opened_at"] == when:
        return
    tx.insert(
        "cycle_start_revisions",
        {
            "organization_id": tx.org,
            "station_id": cycle["station_id"],
            "cycle_id": cycle["cycle_id"],
            "trigger_revision_id": revision["revision_id"],
            "previous_opened_at": cycle["opened_at"],
            "opened_at": when,
        },
    )
    tx.execute(
        "UPDATE farm.unit_cycles SET opened_at=%s,version=version+1 WHERE organization_id=%s AND cycle_id=%s",
        (when, tx.org, cycle["cycle_id"]),
    )


def observation_reference(previous_unit, previous_cycle, previous_when, unit_id, cycle_id, when):
    """更正时沿用未改的定位；明确改塘/时间后不被原payload里的旧cycle钉住。"""
    original_cycle = cycle_id is None or str(cycle_id) == str(previous_cycle)
    selected_unit = unit_id or (previous_unit if original_cycle else None)
    if str(selected_unit) == str(previous_unit) and when == previous_when:
        if not original_cycle:
            fail("VALIDATION_FAILED", "仅修改备注不能补绑或替换观察的养殖轮次", 422)
        return selected_unit, previous_cycle, previous_cycle is None
    return selected_unit, None if original_cycle else cycle_id, False


def observation_context(tx, cycle_id, unit_id, when, record_id, old=None):
    """仅现场观察可没有轮次；原无轮次事实不因后来放苗或仅改备注而倒绑。"""
    if old:
        previous = tx.one("SELECT * FROM farm.production_events WHERE revision_id=%s",
                          (old["current_revision_id"],))
        previous_unit = previous.get("observation_unit_id") if previous else None
        if previous and not previous_unit:
            previous_unit = tx.one("SELECT unit_id FROM farm.unit_cycles WHERE organization_id=%s "
                                   "AND cycle_id=%s", (tx.org, previous["primary_cycle_id"]))["unit_id"]
        if previous:
            if cycle_id and not unit_id and str(cycle_id) != str(previous["primary_cycle_id"]):
                # cycle-only输入也必须先解析真实目标塘，不能绕过同塘/同时间的不倒绑规则。
                unit_id = tx.cycle(cycle_id)["unit_id"]
            unit_id, cycle_id, pinned = observation_reference(
                previous_unit, previous["primary_cycle_id"], old["occurred_at"], unit_id, cycle_id, when,
            )
        else:
            pinned = False
        if pinned:
            unit = tx.resource("unit", unit_id, True)
            return {"cycle_id": None, "unit_id": unit["unit_id"], "station_id": unit["station_id"]}
    if cycle_id:
        return cycle_for(tx, cycle_id, unit_id, when, record_id)
    unit = tx.resource("unit", unit_id, True)
    candidates = tx.all(
        """SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s
 AND state<>'VOIDED' AND opened_at<=%s AND (closed_at IS NULL OR closed_at>=%s)
 ORDER BY opened_at FOR UPDATE""", (tx.org, unit_id, when, when),
    )
    if len(candidates) > 1 or (candidates and candidates[0]["state"] == "CONFLICT"):
        fail("VERSION_CONFLICT", "本单元历史轮次存在冲突，请指定并核对塘期", 409)
    if candidates:
        return candidates[0]
    return {"cycle_id": None, "unit_id": unit["unit_id"], "station_id": unit["station_id"]}


DATE_ISSUE_CODES = (
    "EVENT_BEFORE_CYCLE_START", "EVENT_AFTER_CYCLE_END", "CYCLE_START_AFTER_END", "CYCLE_DATE_OVERLAP"
)


def cycle_date_issues(cycles, events):
    issues = {row["cycle_id"]: set() for row in cycles}
    cycles = [row for row in cycles if row["state"] != "VOIDED"]
    by_id = {row["cycle_id"]: row for row in cycles}
    for cycle in cycles:
        if cycle["closed_at"] and cycle["opened_at"] > cycle["closed_at"]:
            issues[cycle["cycle_id"]].add("CYCLE_START_AFTER_END")
    for event in events:
        if event["cycle_id"] not in by_id:
            continue
        cycle = by_id[event["cycle_id"]]
        if event["occurred_at"] < cycle["opened_at"]:
            issues[cycle["cycle_id"]].add("EVENT_BEFORE_CYCLE_START")
        if cycle["closed_at"] and event["occurred_at"] > cycle["closed_at"]:
            issues[cycle["cycle_id"]].add("EVENT_AFTER_CYCLE_END")
    for index, left in enumerate(cycles):
        for right in cycles[index + 1 :]:
            if left["unit_id"] != right["unit_id"]:
                continue
            if left["closed_at"] and left["opened_at"] > left["closed_at"]:
                continue
            if right["closed_at"] and right["opened_at"] > right["closed_at"]:
                continue
            if (not left["closed_at"] or right["opened_at"] <= left["closed_at"]) and (
                not right["closed_at"] or left["opened_at"] <= right["closed_at"]
            ):
                issues[left["cycle_id"]].add("CYCLE_DATE_OVERLAP")
                issues[right["cycle_id"]].add("CYCLE_DATE_OVERLAP")
    return {key: sorted(value) for key, value in issues.items()}


def reconcile_cycle_dates(tx, revision, cycle_ids):
    if not cycle_ids:
        return False
    cycles = tx.all(
        """SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id IN
        (SELECT unit_id FROM farm.unit_cycles WHERE organization_id=%s AND cycle_id=ANY(%s::uuid[]))
        ORDER BY cycle_id FOR UPDATE""",
        (tx.org, tx.org, list(cycle_ids)),
    )
    related_ids = [row["cycle_id"] for row in cycles]
    events = tx.all(
        """SELECT DISTINCT l.cycle_id,r.occurred_at FROM farm.production_event_lines l
        JOIN farm.record_revisions r USING(revision_id)
        JOIN farm.business_records b ON b.current_revision_id=r.revision_id
        WHERE l.organization_id=%s AND l.cycle_id=ANY(%s::uuid[]) AND r.operation<>'VOID'""",
        (tx.org, related_ids),
    )
    issues = cycle_date_issues(cycles, events)
    changed = False
    for cycle in cycles:
        codes = issues[cycle["cycle_id"]]
        if codes != list(cycle["date_issue_codes"]):
            changed = True
            tx.execute(
                """UPDATE farm.unit_cycles SET date_issue_codes=%s,date_issue_revision_id=%s,version=version+1
                WHERE organization_id=%s AND cycle_id=%s""",
                (codes, revision["revision_id"], tx.org, cycle["cycle_id"]),
            )
    for cycle_id, codes in issues.items():
        tx.execute(
            """UPDATE farm.record_discrepancies SET status='RESOLVED',resolved_by=%s,resolution_revision_id=%s
            WHERE organization_id=%s AND resource_kind='CYCLE' AND resource_id=%s
            AND reason_code=ANY(%s::text[]) AND NOT(reason_code=ANY(%s::text[])) AND status='OPEN'""",
            (tx.actor, revision["revision_id"], tx.org, cycle_id, list(DATE_ISSUE_CODES), codes),
        )
        for code in codes:
            if not tx.one(
                """SELECT 1 FROM farm.record_discrepancies WHERE organization_id=%s AND resource_kind='CYCLE'
                AND resource_id=%s AND reason_code=%s AND status='OPEN' LIMIT 1""",
                (tx.org, cycle_id, code),
            ):
                tx.discrepancy(revision, "CYCLE", cycle_id, code)
    return changed


def link(tx, cycle, batch_id, revision, when, basis):
    tx.execute(
        """INSERT INTO
farm.cycle_batch_links(organization_id,station_id,cycle_id,batch_id,introduced_by_revision_id,valid_from,basis)
        VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (tx.org, cycle["station_id"], cycle["cycle_id"], batch_id, revision["revision_id"], when, basis),
    )


def authorized_batch(tx, batch_id, lock=False):
    scope, params = tx.scope_sql("unit", "u")
    profile = tx.one(
        f"""SELECT p.*,b.status AS batch_status FROM farm.batch_profiles p JOIN iot.production_batches b USING(batch_id) WHERE p.organization_id=%s AND p.batch_id=%s
AND EXISTS(SELECT 1 FROM farm.cycle_batch_links l JOIN farm.unit_cycles c USING(cycle_id)
JOIN farm.production_units u ON u.unit_id=c.unit_id
WHERE l.organization_id=p.organization_id AND l.batch_id=p.batch_id AND ({scope}))"""
        + (" FOR UPDATE OF p" if lock else ""),
        (tx.org, batch_id, *params),
    )
    if not profile:
        fail()
    if profile["batch_status"] == "CANCELLED":
        fail("DEPENDENCY_VOIDED", "来源批次已作废，不能以新补苗恢复；请核对原记录", 409)
    return profile


def is_feed_reconcile(tx, record_id, body) -> bool:
    """饲料核销 = 把“先记”的投喂（只有饲料与公斤）更正为带领料来源的投喂；由 inventory.reconcile 把关。"""
    production = body.production
    if not production or body.inventory or body.allocation or body.mode == "ATTACHMENTS_ONLY":
        return False
    if production.event_type != "FEED" or not production.feeds or production.feed_items:
        return False
    return bool(tx.one(
        """SELECT 1 FROM farm.business_records b
 JOIN farm.feed_record_lines f ON f.revision_id=b.current_revision_id
 WHERE b.organization_id=%s AND b.record_id=%s AND b.record_kind='FEED' LIMIT 1""",
        (tx.org, record_id),
    ))


def assert_reconcile_only(tx, old, body):
    """核销只补批号与领料来源：塘口轮次、时间、公斤数都必须与原记录一致。"""
    original = tx.one(
        """SELECT e.primary_cycle_id,c.unit_id,r.occurred_at,
 (SELECT sum(f.quantity_kg) FROM farm.feed_record_lines f WHERE f.revision_id=r.revision_id) AS quantity_kg
 FROM farm.record_revisions r JOIN farm.production_events e ON e.revision_id=r.revision_id
 JOIN farm.unit_cycles c ON c.cycle_id=e.primary_cycle_id WHERE r.revision_id=%s""",
        (old["current_revision_id"],),
    )
    same_place = (
        str(body.cycle_id) == str(original["primary_cycle_id"])
        if body.cycle_id
        else str(body.unit_id) == str(original["unit_id"])
    )
    if (
        not same_place
        or body.occurred_at != original["occurred_at"]
        or sum((Decimal(f.quantity_kg) for f in body.feeds), Decimal(0)) != original["quantity_kg"]
    ):
        fail("VALIDATION_FAILED", "饲料核销只补批号和领料来源，不能改塘、时间和公斤数", 422)


def post(tx, body: m.ProductionEvent, *, old=None, reason=None, attachments_only=False, reconcile=False):
    # 稳定公司锁统一串行化来源图变更；Serializable仍校验跨事务读写冲突。
    if reconcile:
        tx.require("inventory.reconcile")
        assert_reconcile_only(tx, old, body)
    else:
        tx.require("production." + body.event_type.lower())
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"farm-production:{tx.org}",))
    record_id = old["record_id"] if old else body.record_id or uuid4()
    if old and old["record_kind"] != body.event_type:
        fail("VALIDATION_FAILED", "不能改变记录类型", 422)
    template = validate_template(tx, body)
    primary_id = body.source.cycle_id if body.source else body.cycle_id
    primary_unit = body.source.unit_id if body.source else body.unit_id
    correcting_stock = old and body.event_type == "STOCK"
    if correcting_stock:
        original_event = tx.one(
            "SELECT primary_cycle_id FROM farm.production_events WHERE revision_id=%s",
            (old["current_revision_id"],),
        )
        primary = tx.cycle(original_event["primary_cycle_id"], True)
        if primary_id is None or str(primary_id) == str(primary["cycle_id"]):
            # 改塘时丢弃表单沿用的旧轮次；未改塘则保留原轮，避免重新匹配历史。
            primary_id = None if primary_unit and primary_unit != primary["unit_id"] else primary["cycle_id"]
        if primary_unit and tx.resource("unit", primary_unit)["station_id"] != primary["station_id"]:
            fail("CROSS_STATION_TRANSFER_NOT_SUPPORTED", "放养更正仅支持同一基地", 422)
    elif body.event_type == "OBSERVATION":
        primary = observation_context(tx, primary_id, primary_unit, body.occurred_at, record_id, old)
    else:
        if body.event_type == "STOCK" and not old and not body.join_open_cycle and primary_unit and not primary_id:
            # 不再把新苗静默并入未结束的上一轮，必须由用户明确选择。
            # 旧客户端显式带 cycle_id 时仍按原规则处理（同轮加入/异轮409），保证新旧版本可并存上线。
            if tx.one(
                """SELECT 1 FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s AND state<>'VOIDED'
                AND opened_at<=%s AND (closed_at IS NULL OR closed_at>=%s) LIMIT 1""",
                (tx.org, primary_unit, body.occurred_at, body.occurred_at),
            ):
                fail("OPEN_CYCLE_EXISTS", "这口塘还有未结束的养殖，请选择「先结束上一轮」或「加入本轮」", 409)
        primary = cycle_for(
            tx,
            primary_id,
            primary_unit,
            body.occurred_at,
            record_id,
            body.event_type == "STOCK",
            close_correction=bool(
                old and old["record_kind"] == "CLOSE_CYCLE" and body.event_type == "CLOSE_CYCLE"
            ),
        )
    previous_batches = (
        {
            r["batch_id"]
            for r in tx.all(
                """SELECT DISTINCT l.batch_id FROM farm.cycle_batch_links l JOIN farm.production_event_lines e
USING(cycle_id) WHERE e.revision_id=%s AND l.valid_until IS NULL""",
                (old["current_revision_id"],),
            )
        }
        if old
        else set()
    )
    old_cycles = (
        {
            r["cycle_id"]
            for r in tx.all(
                "SELECT cycle_id FROM farm.production_event_lines WHERE revision_id=%s",
                (old["current_revision_id"],),
            )
        }
        if old
        else set()
    )
    replacing_close = bool(
        old
        and old["record_kind"] == body.event_type == "CLOSE_CYCLE"
        and primary["state"] == "CLOSED"
        and primary["close_record_id"] == old["record_id"]
    )
    if old:
        reverse(tx, old, body.occurred_at)
        if primary["cycle_id"]:
            primary = tx.cycle(primary["cycle_id"], True)
    record_id, revision = tx.new_revision(
        body.event_type,
        body.occurred_at,
        body.model_dump(mode="json"),
        record_id=record_id,
        old=old,
        operation="CORRECT" if old else "CREATE",
        reason=reason,
        station_id=primary["station_id"],
    )
    if correcting_stock:
        original_station = primary["station_id"]
        primary = cycle_for(
            tx, primary_id, primary_unit, body.occurred_at, record_id, True,
            opening_correction=True, opening_revision=revision, opening_kind="STOCK",
        )
        if primary["station_id"] != original_station:
            fail("CROSS_STATION_TRANSFER_NOT_SUPPORTED", "放养更正仅支持同一基地", 422)
    rid = revision["revision_id"]
    apply_reversals(tx, revision)
    tx.insert(
        "production_events",
        {
            "revision_id": rid,
            "organization_id": tx.org,
            "station_id": primary["station_id"],
            "event_type": body.event_type,
            "primary_cycle_id": primary["cycle_id"],
            "template_id": body.template_ref.template_id if body.template_ref else None,
            "template_version": body.template_ref.version if body.template_ref else None,
            "extra_values": Jsonb(body.extra_values),
            "note": body.note,
            "alert_standard_id": body.alert_standard_id,
            "observation_unit_id": primary["unit_id"] if primary["cycle_id"] is None else None,
            "observation_measurement_basis": body.measurement_basis if primary["cycle_id"] is None else None,
            # 新列只在使用时写入：普通作业插入与原版本完全一致，迁移未应用前后端也可运行。
            **({"opening_balance": True} if body.opening_balance else {}),
            **({"fish_per_jin": body.fish_per_jin} if body.fish_per_jin is not None else {}),
        },
    )
    affected = set(previous_batches)
    touched_cycles = set(old_cycles)

    def add_line(cycle, direction, count, weight, basis):
        touched_cycles.add(cycle["cycle_id"])
        line = tx.insert(
            "production_event_lines",
            {
                "revision_id": rid,
                "organization_id": tx.org,
                "station_id": cycle["station_id"],
                "cycle_id": cycle["cycle_id"],
                "direction": direction,
                "count_value": Decimal(count) if count else None,
                "weight_kg": Decimal(weight) if weight else None,
                "measurement_basis": basis,
            },
        )
        if direction != "OBSERVATION" and (count is not None or weight is not None):
            sign = 1 if direction == "IN" else -1
            tx.insert(
                "unit_quantity_entries",
                {
                    "organization_id": tx.org,
                    "station_id": cycle["station_id"],
                    "cycle_id": cycle["cycle_id"],
                    "revision_id": rid,
                    "line_id": line["line_id"],
                    "count_delta": Decimal(count) * sign if count is not None else None,
                    "weight_delta_kg": Decimal(weight) * sign if weight is not None else None,
                    "effect": "APPLY",
                    "occurred_at": body.occurred_at,
                },
            )
            balance = tx.balance(cycle["cycle_id"])
            for key in ("count", "weight_kg"):
                if balance[key] is not None and balance[key] < 0:
                    tx.discrepancy(
                        revision,
                        "CYCLE",
                        cycle["cycle_id"],
                        "UNIT_BALANCE_NEGATIVE",
                        Decimal(0),
                        balance[key],
                    )
        return line

    if body.event_type in {"STOCK", "SUPPLEMENT"}:
        species = (
            tx.one(
                """SELECT * FROM farm.species WHERE species_id=%s AND (organization_id=%s OR organization_id IS
 NULL)""",
                (body.species_id, tx.org),
            )
            if body.species_id
            else None
        )
        if body.event_type == "STOCK":
            if not species:
                fail()
            previous = (
                tx.one(
                    "SELECT * FROM farm.batch_profiles WHERE organization_id=%s AND created_from_record_id=%s",
                    (tx.org, record_id),
                )
                if old
                else None
            )
            if previous and body.batch_id and str(previous["batch_id"]) != str(body.batch_id):
                fail("VALIDATION_FAILED", "来源批次ID不可替换", 422)
            if previous and (
                previous["station_id"] != primary["station_id"] or previous["species_id"] != body.species_id
            ):
                fail("VALIDATION_FAILED", "已有来源引用的批次基地及物种不可改写", 422)
            batch_id = previous["batch_id"] if previous else body.batch_id or uuid4()
            if not previous:
                tx.execute(
                    """INSERT INTO
iot.production_batches(batch_id,station_id,batch_code,species,start_date,initial_quantity,current_quantity,farm_managed,status)
                VALUES(%s,%s,%s,%s,%s,%s,NULL,true,'ACTIVE')""",
                    (
                        batch_id,
                        primary["station_id"],
                        f"FARM-{batch_id}",
                        species["name"],
                        tx.station_day(primary["station_id"], body.occurred_at),
                        Decimal(body.count) if body.count else None,
                    ),
                )
            if not previous:
                tx.insert(
                    "batch_profiles",
                    {
                        "batch_id": batch_id,
                        "organization_id": tx.org,
                        "station_id": primary["station_id"],
                        "species_id": body.species_id,
                        "created_from_record_id": record_id,
                    },
                )
        else:
            profile = authorized_batch(tx, body.batch_id, lock=True)
            if not profile:
                fail()
            if profile["station_id"] != primary["station_id"]:
                fail("CROSS_STATION_TRANSFER_NOT_SUPPORTED", "仅支持同一基地补苗和流转", 422)
            if body.species_id and str(body.species_id) != str(profile["species_id"]):
                fail("VALIDATION_FAILED", "补苗不能改写原批次物种", 422)
            batch_id = body.batch_id
            if species is None:
                species = tx.one("SELECT * FROM farm.species WHERE species_id=%s", (profile["species_id"],))
        line = add_line(primary, "IN", body.count, body.weight_kg, body.measurement_basis)
        from . import species_alerts

        species_alerts.validate_intake_standard(tx, body, species["species_id"])
        tx.insert(
            "batch_intakes",
            {
                "organization_id": tx.org,
                "station_id": primary["station_id"],
                "batch_id": batch_id,
                "source_line_id": line["line_id"],
                "intake_kind": body.event_type,
                "supplier_name": body.supplier_name,
                "source_reference": body.source_reference,
                "arrival_at": body.occurred_at,
                "species_id": species["species_id"],
            },
        )
        link(tx, primary, batch_id, revision, body.occurred_at, "DIRECT")
        affected.add(batch_id)
    elif body.event_type == "TRANSFER":
        source = body.source
        batches = effective_links(tx, primary["cycle_id"], body.occurred_at)
        if not batches:
            fail("DEPENDENCY_NOT_READY", "源塘期在发生时尚无有效来源", 409)
        source_line = add_line(primary, "OUT", source.count, source.weight_kg, source.measurement_basis)
        totals = {"count": Decimal(0), "weight_kg": Decimal(0)}
        for dest in body.destinations:
            target = cycle_for(
                tx, dest.cycle_id, dest.unit_id, body.occurred_at, record_id, True,
                opening_correction=bool(old),
                **({"opening_revision": revision} if old and old["record_kind"] == "TRANSFER" else {}),
            )
            if target["station_id"] != primary["station_id"]:
                fail("CROSS_STATION_TRANSFER_NOT_SUPPORTED", "转塘仅支持同一基地", 422)
            if target["cycle_id"] == primary["cycle_id"]:
                fail("VALIDATION_FAILED", "源塘期不能等于目标塘期", 422)
            if old:
                change_cycle_start(tx, target, revision, body.occurred_at)
            target_line = add_line(target, "IN", dest.count, dest.weight_kg, dest.measurement_basis)
            tx.insert(
                "lineage_edges",
                {
                    "organization_id": tx.org,
                    "station_id": primary["station_id"],
                    "revision_id": rid,
                    "from_cycle_id": primary["cycle_id"],
                    "to_cycle_id": target["cycle_id"],
                    "source_line_id": source_line["line_id"],
                    "target_line_id": target_line["line_id"],
                    "occurred_at": body.occurred_at,
                },
            )
            for b in batches:
                link(tx, target, b["batch_id"], revision, body.occurred_at, "TRANSFER_CONTEXT")
                affected.add(b["batch_id"])
            for key in totals:
                value = getattr(dest, key)
                if value is None:
                    totals[key] = None
                elif totals[key] is not None:
                    totals[key] += Decimal(value)
        for key, value in totals.items():
            origin = getattr(source, key)
            if value is not None and origin is not None and value != Decimal(origin):
                tx.discrepancy(
                    revision,
                    "CYCLE",
                    primary["cycle_id"],
                    "TRANSFER_QUANTITY_MISMATCH",
                    Decimal(origin),
                    value,
                )
    elif body.event_type in {"MORTALITY", "HARVEST"}:
        add_line(primary, "OUT", body.count, body.weight_kg, body.measurement_basis)
    else:
        if primary["cycle_id"] is not None:
            add_line(primary, "OBSERVATION", None, None, body.measurement_basis)
        if body.event_type == "CLOSE_CYCLE":
            # 更正原清塘不等于撤销清塘；反向处理的临时冲突由新结束日期重新核对。
            if primary["state"] != "OPEN" and not replacing_close:
                fail("VERSION_CONFLICT", "本轮已结束或存在关闭冲突", 409)
            tx.execute(
                """UPDATE farm.unit_cycles SET state='CLOSED',closed_at=%s,close_record_id=%s,version=version+1
 WHERE cycle_id=%s""",
                (body.occurred_at, record_id, primary["cycle_id"]),
            )
            balance = tx.balance(primary["cycle_id"])
            if any(v is not None and v != 0 for v in (balance["count"], balance["weight_kg"])):
                tx.discrepancy(
                    revision,
                    "CYCLE",
                    primary["cycle_id"],
                    "CYCLE_CLOSED_WITH_RECORDED_BALANCE",
                    Decimal(0),
                    balance["count"],
                )
        elif body.event_type == "FEED":
            from .warehouse import add_uses

            add_uses(tx, body, primary, revision)
            add_feed_items(tx, body, revision)
    for b in effective_links(tx, primary["cycle_id"]) if primary["cycle_id"] else []:
        affected.add(b["batch_id"])
    for position, asset in enumerate(body.attachments):
        assert_asset(tx, asset)
        tx.insert(
            "record_media_links",
            {
                "revision_id": rid,
                "organization_id": tx.org,
                "asset_id": asset,
                "purpose": "ATTACHMENT",
                "position": position,
            },
        )
    response = tx.finish(record_id, revision)
    if old and old["record_kind"] in {"STOCK", "TRANSFER"}:
        touched_cycles.update(cycle_lifecycle.reconcile_removed_opening_cycles(
            tx, record_id, revision, kind=old["record_kind"],
        ))
    if body.event_type == "STOCK" and old and previous:
        change_cycle_start(tx, primary, revision, body.occurred_at)
        tx.execute(
            """UPDATE iot.production_batches SET start_date=%s,initial_quantity=%s,updated_at=now()
            WHERE batch_id=%s""",
            (
                revision["business_date"],
                Decimal(body.count) if body.count is not None else None,
                batch_id,
            ),
        )
    dates_changed = reconcile_cycle_dates(tx, revision, touched_cycles)
    for cycle_id in old_cycles:
        balance = tx.balance(cycle_id)
        for value in (balance["count"], balance["weight_kg"]):
            if value is not None and value < 0:
                tx.discrepancy(
                    revision, "CYCLE", cycle_id, "REVERSED_SOURCE_BALANCE_NEGATIVE", Decimal(0), value
                )
    if body.event_type == "FEED":
        from .warehouse import destination_checks

        for issue_id in getattr(tx, "_use_issue_ids", []):
            destination_checks(tx, revision, issue_id)
    if body.event_type in {"STOCK", "SUPPLEMENT", "TRANSFER"}:
        rebuild_lineage(tx, revision)
    if body.event_type in {"STOCK", "SUPPLEMENT", "TRANSFER", "CLOSE_CYCLE"}:
        from . import species_alerts

        species_alerts.sync_after_production(tx, revision)
    if body.event_type in {"STOCK", "SUPPLEMENT", "TRANSFER", "CLOSE_CYCLE"}:
        recompute(
            tx,
            revision,
            affected,
            "LATE_NEW_DESTINATION"
            if body.event_type in {"TRANSFER", "SUPPLEMENT"}
            else "ALL_DESTINATIONS_CLOSED",
        )
    if dates_changed or body.event_type in {"STOCK", "SUPPLEMENT", "TRANSFER", "CLOSE_CYCLE"}:
        from .media import retry_auto_archive

        retry_auto_archive(tx, touched_cycles if old and old["record_kind"] in {"STOCK", "TRANSFER"} else ())
    cycle_lifecycle.flush(tx, revision)
    response["discrepancies"] = tx.all("SELECT * FROM farm.record_discrepancies WHERE revision_id=%s", (rid,))
    response.update(formulas.persist(tx, body, template, primary, revision))
    response["cycle_id"] = primary["cycle_id"]
    if body.event_type in {"STOCK", "SUPPLEMENT"}:
        response["batch_id"] = batch_id
    if reconcile:
        # 回执里记下这是饲料核销：重放时按 inventory.reconcile 核验，不按“更正记录”的编辑口径
        response["feed_reconcile"] = True
    return response


def add_feed_items(tx, body, revision):
    """先记后核销：只存饲料与公斤；选了饲料产品时名称以产品为准。"""
    for position, item in enumerate(body.feed_items):
        name = item.feed_name
        if item.product_id:
            product = tx.one(
                "SELECT name,brand FROM farm.feed_products WHERE organization_id=%s AND product_id=%s",
                (tx.org, item.product_id),
            )
            if not product:
                fail("VALIDATION_FAILED", "所选饲料不存在或不属于本公司", 422)
            name = name or " ".join(part for part in (product["brand"], product["name"]) if part)[:100]
        tx.insert(
            "feed_record_lines",
            {
                "revision_id": revision["revision_id"],
                "line_no": position,
                "organization_id": tx.org,
                "product_id": item.product_id,
                "feed_name": name,
                "quantity_kg": Decimal(item.quantity_kg),
            },
        )


def assert_asset(tx, asset_id):
    asset = tx.one(
        """SELECT * FROM farm.media_assets WHERE organization_id=%s AND asset_id=%s AND
upload_state='VERIFIED'""",
        (tx.org, asset_id),
    )
    if not asset or asset.get("upload_purpose") in {
        "AI_REPORT_INSURER", "AI_REPORT_COMPANY", "KOI_MONTHLY_REPORT",
        "CAMERA_PHOTO", "CAMERA_THUMB", "SAMPLE_TREE_PHOTO", "CAMERA_PREVIEW",
    }:
        # 承保基地 AI 报告、锦鲤月度报告、摄像头和样本树照片、调球机预览图不能挂到记录上
        # （免得经记录附件列出文件编号）；与文件不存在同样回答
        fail("DEPENDENCY_NOT_READY", "附件尚未完成校验", 409)
    # 别人的文件只有最高负责人能引用（保持原限制，不按更正权限放开，免得跨范围引用他人私有文件）
    if str(asset["uploaded_by"]) != str(tx.actor) and not tx.is_company_permission_owner():
        fail("SCOPE_FORBIDDEN", "不能凭文件编号引用他人私有文件", 403)
    # 视频只给锦鲤鱼档案用，不能做生产记录附件（新建、更正、后补附件都经这里）
    if asset["content_type"] == "video/mp4":
        fail("VALIDATION_FAILED", "视频只能用在鱼档案里", 422)
    return asset


def reverse(tx, old, when):
    # 写反向条目时使用即将生成的新版本，先暂由原始版本关联；调用者在新版本创建后重绑。
    entries = tx.all(
        "SELECT * FROM farm.unit_quantity_entries WHERE revision_id=%s AND effect='APPLY'",
        (old["current_revision_id"],),
    )
    tx._reverse_quantity = entries
    if old["record_kind"] == "CLOSE_CYCLE":
        cycle = tx.one(
            "SELECT * FROM farm.unit_cycles WHERE close_record_id=%s AND organization_id=%s FOR UPDATE",
            (old["record_id"], tx.org),
        )
        if cycle:
            newer = tx.one(
                """SELECT cycle_id FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s
AND cycle_id<>%s AND state<>'VOIDED' AND (closed_at IS NULL OR closed_at>=%s) LIMIT 1""",
                (tx.org, cycle["unit_id"], cycle["cycle_id"], cycle["opened_at"]),
            )
            state = "CONFLICT" if newer else "OPEN"
            tx.execute(
                """UPDATE farm.unit_cycles SET state=%s,closed_at=NULL,close_record_id=NULL,version=version+1
WHERE cycle_id=%s""",
                (state, cycle["cycle_id"]),
            )
            tx._closure_conflict = cycle["cycle_id"] if newer else None


def apply_reversals(tx, revision):
    for entry in getattr(tx, "_reverse_quantity", []):
        tx.insert(
            "unit_quantity_entries",
            {
                "organization_id": tx.org,
                "station_id": entry["station_id"],
                "cycle_id": entry["cycle_id"],
                "revision_id": revision["revision_id"],
                "line_id": entry["line_id"],
                "count_delta": -entry["count_delta"] if entry["count_delta"] is not None else None,
                "weight_delta_kg": -entry["weight_delta_kg"]
                if entry["weight_delta_kg"] is not None
                else None,
                "effect": "REVERSE",
                "reverses_entry_id": entry["entry_id"],
                "occurred_at": entry["occurred_at"],
            },
        )
    tx._reverse_quantity = []


def recompute(tx, revision, batch_ids, reason):
    for batch_id in sorted(batch_ids, key=str):
        profile = tx.one(
            """SELECT p.*,b.status FROM farm.batch_profiles p JOIN iot.production_batches b USING(batch_id)
 WHERE p.organization_id=%s AND p.batch_id=%s FOR UPDATE OF p,b""",
            (tx.org, batch_id),
        )
        cycles = tx.all(
            """SELECT DISTINCT c.* FROM farm.cycle_batch_links l JOIN farm.unit_cycles c USING(cycle_id)
            JOIN farm.record_revisions r ON r.revision_id=l.introduced_by_revision_id
            JOIN farm.business_records b ON b.current_revision_id=r.revision_id
            WHERE l.organization_id=%s AND l.batch_id=%s AND l.valid_until IS NULL AND
r.operation<>'VOID' ORDER BY c.cycle_id""",
            (tx.org, batch_id),
        )
        if not cycles:
            continue
        conflict = any(c["state"] == "CONFLICT" for c in cycles)
        all_closed = all(c["state"] == "CLOSED" for c in cycles)
        action = (
            "CLOSURE_CONFLICT"
            if conflict
            else "AUTO_COMPLETE"
            if all_closed
            else "AUTO_REOPEN"
            if profile["status"] == "COMPLETED"
            else None
        )
        if not action:
            continue
        basis = [
            {
                "cycle_id": c["cycle_id"],
                "state": c["state"],
                "close_record_id": c["close_record_id"],
                "version": c["version"],
            }
            for c in cycles
        ]
        lineage = profile["lineage_version"] + 1
        basis_hash = digest({"cycles": basis, "revision": revision["revision_id"], "reason": reason})
        lifecycle = tx.insert(
            "batch_lifecycle_events",
            {
                "organization_id": tx.org,
                "station_id": profile["station_id"],
                "batch_id": batch_id,
                "action": action,
                "reason_code": reason if action != "CLOSURE_CONFLICT" else "CLOSE_BASIS_REVOKED_NEW_CYCLE",
                "trigger_revision_id": revision["revision_id"],
                "lineage_version": lineage,
                "relevant_cycles": Jsonb(serializable(basis)),
                "basis_hash": basis_hash,
                "occurred_at": revision["occurred_at"],
            },
        )
        tx.execute(
            """UPDATE farm.batch_profiles SET
lifecycle_issue_state=%s,last_lifecycle_event_id=%s,lineage_version=%s,version=version+1
WHERE batch_id=%s""",
            ("CLOSURE_CONFLICT" if conflict else "NONE", lifecycle["lifecycle_event_id"], lineage, batch_id),
        )
        if not conflict:
            end_date = (
                max((c["closed_at"] for c in cycles if c["closed_at"]), default=None) if all_closed else None
            )
            tx.execute(
                """UPDATE iot.production_batches SET
status=%s,end_date=%s,current_quantity=NULL,updated_at=now() WHERE batch_id=%s""",
                (
                    "COMPLETED" if all_closed else "ACTIVE",
                    tx.station_day(profile["station_id"], end_date) if end_date else None,
                    batch_id,
                ),
            )
        if action in {"AUTO_REOPEN", "CLOSURE_CONFLICT"}:
            tx.discrepancy(
                revision,
                "BATCH",
                batch_id,
                "LATE_DESTINATION_REOPENED"
                if action == "AUTO_REOPEN" and reason == "LATE_NEW_DESTINATION"
                else "CLOSE_BASIS_REVOKED"
                if not conflict
                else "CLOSURE_CONFLICT",
            )


def rebuild_lineage(tx, trigger_revision=None):
    """按有效事件发生顺序重算来源解释，保留所有旧关系及照片历史。"""
    previous = tx.all(
        "SELECT * FROM farm.cycle_batch_links WHERE organization_id=%s AND valid_until IS NULL", (tx.org,)
    )
    version = tx.one(
        """SELECT coalesce(max(interpretation_version),0)+1 AS version FROM farm.cycle_batch_links
WHERE organization_id=%s""",
        (tx.org,),
    )["version"]
    tx.execute(
        """UPDATE farm.cycle_batch_links SET valid_until=now() WHERE organization_id=%s AND valid_until
 IS NULL""",
        (tx.org,),
    )
    facts = tx.all(
        """SELECT r.revision_id,r.occurred_at,e.event_type FROM farm.production_events e
        JOIN farm.record_revisions r USING(revision_id) JOIN farm.business_records b ON
b.current_revision_id=r.revision_id
        WHERE e.organization_id=%s AND r.operation<>'VOID' AND e.event_type IN
('STOCK','SUPPLEMENT','TRANSFER')
        ORDER BY r.occurred_at,CASE WHEN e.event_type='TRANSFER' THEN 1 ELSE 0
END,r.received_at,r.revision_id""",
        (tx.org,),
    )
    contexts = {}
    for fact in facts:
        if fact["event_type"] in {"STOCK", "SUPPLEMENT"}:
            intakes = tx.all(
                """SELECT i.batch_id,l.cycle_id,l.station_id FROM farm.batch_intakes i
                JOIN farm.production_event_lines l ON l.line_id=i.source_line_id WHERE
l.revision_id=%s""",
                (fact["revision_id"],),
            )
            additions = [(i["cycle_id"], i["station_id"], i["batch_id"], "DIRECT") for i in intakes]
        else:
            edges = tx.all("SELECT * FROM farm.lineage_edges WHERE revision_id=%s", (fact["revision_id"],))
            additions = []
            for edge in edges:
                source_batches = contexts.get(edge["from_cycle_id"], set())
                if source_batches:
                    additions.extend(
                        (edge["to_cycle_id"], edge["station_id"], batch_id, "TRANSFER_CONTEXT")
                        for batch_id in source_batches
                    )
                else:
                    inherited = {
                        p["batch_id"]
                        for p in previous
                        if p["introduced_by_revision_id"] == fact["revision_id"]
                        and p["cycle_id"] == edge["to_cycle_id"]
                    }
                    additions.extend(
                        (edge["to_cycle_id"], edge["station_id"], batch_id, "HISTORICAL_UNRESOLVED")
                        for batch_id in inherited
                    )
                    newly_unresolved = any(
                        p["introduced_by_revision_id"] == fact["revision_id"]
                        and p["cycle_id"] == edge["to_cycle_id"]
                        and p["basis"] != "HISTORICAL_UNRESOLVED"
                        for p in previous
                    )
                    if trigger_revision and inherited and newly_unresolved:
                        tx.discrepancy(
                            trigger_revision,
                            "CYCLE",
                            edge["from_cycle_id"],
                            "DOWNSTREAM_LINEAGE_SOURCE_CHANGED",
                        )
        for cycle_id, station_id, batch_id, basis in additions:
            contexts.setdefault(cycle_id, set()).add(batch_id)
            tx.execute(
                """INSERT INTO
farm.cycle_batch_links(organization_id,station_id,cycle_id,batch_id,introduced_by_revision_id,valid_from,basis,interpretation_version)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (
                    tx.org,
                    station_id,
                    cycle_id,
                    batch_id,
                    fact["revision_id"],
                    fact["occurred_at"],
                    basis,
                    version,
                ),
            )
    tx.execute(
        "UPDATE farm.batch_profiles SET lineage_version=lineage_version+1 WHERE organization_id=%s", (tx.org,)
    )
    return {b for batches in contexts.values() for b in batches}


def validate_template(tx, body):
    if not body.template_ref:
        if body.extra_values or body.calculation_corrections:
            fail("VALIDATION_FAILED", "额外字段必须绑定明确模板版本", 422)
        return
    ref = body.template_ref
    template = tx.one(
        """SELECT v.* FROM farm.form_template_versions v JOIN farm.form_templates t USING(template_id)
WHERE v.template_id=%s AND v.version=%s AND (t.organization_id=%s OR t.organization_id IS
NULL) AND t.status='ACTIVE'""",
        (ref.template_id, ref.version, tx.org),
    )
    if not template:
        fail("VALIDATION_FAILED", "模板版本不可访问", 422)
    if any(field.get("compute") for field in template["fields"]):
        template = formulas.template_for(tx, ref.template_id, ref.version)
    if body.calculation_corrections and not any(field.get("compute") for field in template["fields"]):
        fail("FORMULA_CORRECTION_TARGET_INVALID", "当前模板没有可校正的计算字段", 422)
    if len(body.attachments) < template["required_attachments"]:
        fail("DEPENDENCY_NOT_READY", "模板要求的附件尚未完成", 409)
    fields = {
        f["key"]: f
        for f in template["fields"]
        if not f.get("event_types") or body.event_type in f["event_types"]
    }
    if set(body.extra_values) - set(fields):
        fail("VALIDATION_FAILED", "模板未定义该项字段", 422)
    for key, field in fields.items():
        if field.get("compute"):
            if key in body.extra_values:
                fail("VALIDATION_FAILED", "计算值由服务端产生；手工校正须单独填写原因", 422)
            continue
        value = body.extra_values.get(key)
        if value is None or value == "":
            if field.get("required"):
                fail("VALIDATION_FAILED", "模板必填字段缺失: " + key, 422)
            continue
        kind = field["value_type"]
        valid = (
            isinstance(value, str)
            if kind in {"STRING", "DATE"}
            else isinstance(value, bool)
            if kind == "BOOLEAN"
            else isinstance(value, (str, int)) and not isinstance(value, bool)
        )
        if kind == "NUMBER" and valid:
            try:
                valid = Decimal(str(value)).is_finite()
            except Exception:
                valid = False
        if kind == "DATE" and valid:
            from datetime import date

            try:
                date.fromisoformat(value)
            except ValueError:
                valid = False
        if not valid:
            fail("VALIDATION_FAILED", "模板字段类型不正确: " + key, 422)

    return template


def append_attachments(tx, old, asset_ids, reason):
    """复制已核验业务内容；数量旧效果反向+新版等量写入，轮次状态保持。"""
    for asset in asset_ids:
        assert_asset(tx, asset)
    event = tx.one("SELECT * FROM farm.production_events WHERE revision_id=%s", (old["current_revision_id"],))
    if not event:
        fail("VALIDATION_FAILED", "只有生产作业支持此附件后补方式", 422)
    record_id, revision = tx.new_revision(
        old["record_kind"],
        old["occurred_at"],
        {"append_asset_ids": asset_ids},
        record_id=old["record_id"],
        old=old,
        operation="CORRECT",
        reason=reason,
        station_id=event["station_id"],
    )
    rid = revision["revision_id"]
    tx.insert(
        "production_events", {**event, "revision_id": rid, "extra_values": Jsonb(event["extra_values"])}
    )
    old_lines = tx.all(
        "SELECT * FROM farm.production_event_lines WHERE revision_id=%s", (old["current_revision_id"],)
    )
    mapping = {}
    for line in old_lines:
        line_id = uuid4()
        mapping[line["line_id"]] = line_id
        tx.insert("production_event_lines", {**line, "line_id": line_id, "revision_id": rid})
    entries = tx.all(
        "SELECT * FROM farm.unit_quantity_entries WHERE revision_id=%s AND effect='APPLY'",
        (old["current_revision_id"],),
    )
    tx._reverse_quantity = entries
    apply_reversals(tx, revision)
    for entry in entries:
        tx.insert(
            "unit_quantity_entries",
            {
                **{k: v for k, v in entry.items() if k not in {"entry_id", "reverses_entry_id"}},
                "revision_id": rid,
                "line_id": mapping[entry["line_id"]],
            },
        )
    for intake in tx.all(
        "SELECT * FROM farm.batch_intakes WHERE source_line_id=ANY(%s::uuid[])", (list(mapping),)
    ):
        tx.insert(
            "batch_intakes",
            {
                **{k: v for k, v in intake.items() if k != "intake_id"},
                "source_line_id": mapping[intake["source_line_id"]],
            },
        )
    for edge in tx.all(
        "SELECT * FROM farm.lineage_edges WHERE revision_id=%s", (old["current_revision_id"],)
    ):
        tx.insert(
            "lineage_edges",
            {
                **{k: v for k, v in edge.items() if k != "edge_id"},
                "revision_id": rid,
                "source_line_id": mapping[edge["source_line_id"]],
                "target_line_id": mapping[edge["target_line_id"]],
            },
        )
    for use in tx.all("SELECT * FROM farm.material_uses WHERE revision_id=%s", (old["current_revision_id"],)):
        tx.insert("material_uses", {**use, "revision_id": rid, "feeding_event_revision_id": rid})
    if old["record_kind"] == "FEED":
        for item in tx.all(
            "SELECT * FROM farm.feed_record_lines WHERE revision_id=%s", (old["current_revision_id"],)
        ):
            tx.insert("feed_record_lines", {**item, "revision_id": rid})
    assets = [
        a["asset_id"]
        for a in tx.all(
            "SELECT asset_id FROM farm.record_media_links WHERE revision_id=%s", (old["current_revision_id"],)
        )
    ]
    for position, asset in enumerate(dict.fromkeys([*assets, *asset_ids])):
        tx.insert(
            "record_media_links",
            {
                "revision_id": rid,
                "organization_id": tx.org,
                "asset_id": asset,
                "purpose": "ATTACHMENT",
                "position": position,
            },
        )
    response = tx.finish(record_id, revision)
    original_reference = formulas.read_snapshot(tx, old["current_revision_id"], filter_access=False)
    if original_reference["calculation_snapshots"]:
        formulas.save_snapshot(tx, rid, original_reference)
        response.update(formulas.protect_snapshot(tx, original_reference))
    if event["event_type"] in {"STOCK", "SUPPLEMENT", "TRANSFER"}:
        rebuild_lineage(tx, revision)
        from . import species_alerts

        species_alerts.sync_after_production(tx, revision)
    return response


def void_initial_stock(tx, old, revision):
    """仅无后续生产事实的初始轮次可作废；照片与来源历史全部保留。"""
    if old["record_kind"] != "STOCK":
        return
    cycles = tx.all(
        "SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND open_record_id=%s FOR UPDATE",
        (tx.org, old["record_id"]),
    )
    for cycle in cycles:
        if cycle["state"] == "VOIDED":
            continue
        downstream = tx.one(
            """SELECT 1 FROM farm.production_event_lines l JOIN farm.record_revisions r USING(revision_id)
            JOIN farm.business_records b ON b.current_revision_id=r.revision_id WHERE
l.organization_id=%s AND l.cycle_id=%s
            AND r.record_id<>%s AND r.operation<>'VOID' LIMIT 1""",
            (tx.org, cycle["cycle_id"], old["record_id"]),
        )
        if downstream:
            tx.discrepancy(
                revision, "CYCLE", cycle["cycle_id"], "INITIAL_SOURCE_VOIDED_WITH_DOWNSTREAM_FACTS"
            )
            continue
        tx.execute(
            """UPDATE farm.unit_cycles SET state='VOIDED',void_record_id=%s,version=version+1 WHERE
cycle_id=%s""",
            (old["record_id"], cycle["cycle_id"]),
        )
        profiles = tx.all(
            """SELECT * FROM farm.batch_profiles WHERE organization_id=%s AND created_from_record_id=%s FOR
 UPDATE""",
            (tx.org, old["record_id"]),
        )
        for profile in profiles:
            other = tx.one(
                """SELECT 1 FROM farm.cycle_batch_links WHERE organization_id=%s AND batch_id=%s AND
valid_until IS NULL AND cycle_id<>%s LIMIT 1""",
                (tx.org, profile["batch_id"], cycle["cycle_id"]),
            )
            if other:
                tx.discrepancy(
                    revision, "BATCH", profile["batch_id"], "INITIAL_SOURCE_VOIDED_WITH_DOWNSTREAM_FACTS"
                )
                continue
            basis = {
                "cycle_id": cycle["cycle_id"],
                "state": "VOIDED",
                "record_id": old["record_id"],
                "revision_id": revision["revision_id"],
            }
            event = tx.insert(
                "batch_lifecycle_events",
                {
                    "organization_id": tx.org,
                    "station_id": profile["station_id"],
                    "batch_id": profile["batch_id"],
                    "action": "AUTO_CANCEL",
                    "reason_code": "INITIAL_STOCK_VOIDED_NO_DOWNSTREAM",
                    "trigger_revision_id": revision["revision_id"],
                    "lineage_version": profile["lineage_version"] + 1,
                    "relevant_cycles": Jsonb(serializable([basis])),
                    "basis_hash": digest(basis),
                    "occurred_at": revision["occurred_at"],
                },
            )
            tx.execute(
                """UPDATE farm.batch_profiles SET
last_lifecycle_event_id=%s,lineage_version=lineage_version+1,version=version+1 WHERE
batch_id=%s""",
                (event["lifecycle_event_id"], profile["batch_id"]),
            )
            tx.execute(
                """UPDATE iot.production_batches SET status='CANCELLED',end_date=NULL,updated_at=now() WHERE
batch_id=%s""",
                (profile["batch_id"],),
            )
