"""仓库扣账与领用去向分开；组分料不生成第二次出库。"""

from decimal import Decimal
from uuid import UUID, uuid4

from . import models as m
from .effective_permissions import require_company_wide
from .record_lists import LOCAL_DAY
from .repository import FarmError, day_range, fail, items, narrow


def source_issue(tx, line_id, revision_id, lot_id=None, *, check_group_scope=True):
    row = tx.one(
        """SELECT l.*,d.document_type,k.record_id,r.occurred_at AS source_occurred_at
        FROM farm.inventory_line_versions l
        JOIN farm.inventory_documents d USING(revision_id) JOIN farm.inventory_line_keys k
USING(line_id)
        JOIN farm.record_revisions r ON r.revision_id=l.revision_id
        WHERE l.organization_id=%s AND l.line_id=%s AND l.revision_id=%s AND
r.operation<>'VOID'""",
        (tx.org, line_id, revision_id),
    )
    if not row or row["document_type"] != "ISSUE" or (lot_id and str(row["lot_id"]) != str(lot_id)):
        fail("VALIDATION_FAILED", "原领料版本、归属或批号不合法", 422)
    if row["recipient_group_id"] and check_group_scope:
        tx.resource("group", row["recipient_group_id"])
    if row["recipient_unit_id"]:
        tx.resource("unit", row["recipient_unit_id"])
    return row


def source_allocation(tx, allocation_id, revision_id, issue, unit_id=None):
    row = tx.one(
        """SELECT a.*,r.occurred_at AS source_occurred_at FROM farm.material_allocations a
        JOIN farm.record_revisions r ON r.organization_id=a.organization_id AND r.revision_id=a.revision_id
        WHERE a.organization_id=%s AND a.allocation_id=%s AND a.revision_id=%s""",
        (tx.org, allocation_id, revision_id),
    )
    if (
        not row
        or row["source_issue_line_id"] != issue["line_id"]
        or row["source_binding_revision_id"] != issue["revision_id"]
        or row["lot_id"] != issue["lot_id"]
    ):
        fail("VALIDATION_FAILED", "分料版本不属于该领料及批号", 422)
    if unit_id and str(row["to_unit_id"]) != str(unit_id):
        fail("VALIDATION_FAILED", "分料不属于当前生产单元", 422)
    tx.resource("unit", row["to_unit_id"])
    return row


def authorize_return_receipt(tx, response):
    """只核验本人回执的退料来源范围，写入及差异口径保持原样。"""
    record_id = response.get("record_id")
    record = tx.one(
        "SELECT record_kind FROM farm.business_records WHERE organization_id=%s AND record_id=%s",
        (tx.org, record_id),
    )
    if not record or record["record_kind"] != "RETURN":
        return
    tx.require("inventory.return")
    revision_id, number = response.get("revision_id"), response.get("revision")
    revision = None
    if revision_id:
        try:
            revision_id = UUID(str(revision_id))
        except (ValueError, TypeError):
            fail("RECEIPT_VERSION_UNAVAILABLE", "原退料回执版本不完整，请保留原命令并联系负责人核对", 409)
        revision = tx.one(
            "SELECT revision_id FROM farm.record_revisions "
            "WHERE organization_id=%s AND record_id=%s AND revision_id=%s",
            (tx.org, record_id, revision_id),
        )
    elif isinstance(number, int) and not isinstance(number, bool) and number > 0:
        revision = tx.one(
            "SELECT revision_id FROM farm.record_revisions "
            "WHERE organization_id=%s AND record_id=%s AND revision_no=%s",
            (tx.org, record_id, number),
        )
    if not revision:
        fail("RECEIPT_VERSION_UNAVAILABLE", "原退料回执版本不完整，请保留原命令并联系负责人核对", 409)
    lines = tx.all(
        "SELECT * FROM farm.inventory_line_versions WHERE organization_id=%s AND revision_id=%s",
        (tx.org, revision["revision_id"]),
    )
    if not lines:
        fail("RECEIPT_VERSION_UNAVAILABLE", "原退料回执来源不完整，请保留原命令并联系负责人核对", 409)
    for line in lines:
        issue = source_issue(
            tx, line["return_issue_line_id"], line["return_issue_revision_id"], line["lot_id"],
            check_group_scope=not bool(line["return_allocation_id"]),
        )
        tx.resource("warehouse", issue["from_warehouse_id"])
        if line["return_allocation_id"]:
            source_allocation(
                tx, line["return_allocation_id"], line["return_allocation_revision_id"], issue,
            )


def post(tx, body: m.InventoryDocument, *, old=None, reason=None):
    tx.require("inventory." + body.document_type.lower())
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"farm-warehouse:{tx.org}",))
    kind = "WAREHOUSE_TRANSFER" if body.document_type == "TRANSFER" else body.document_type
    if old and old["record_kind"] != kind:
        fail("VALIDATION_FAILED", "不能改变仓库单据类型", 422)
    record_id = old["record_id"] if old else body.record_id or uuid4()
    record_id, revision = tx.new_revision(
        kind,
        body.occurred_at,
        body.model_dump(mode="json"),
        record_id=record_id,
        old=old,
        operation="CORRECT" if old else "CREATE",
        reason=reason,
    )
    if old:
        reverse(tx, old, revision)
    tx.insert(
        "inventory_documents",
        {
            "revision_id": revision["revision_id"],
            "organization_id": tx.org,
            "document_type": body.document_type,
            "note": body.note,
        },
    )
    ids = []
    for line in body.lines:
        lot = tx.one(
            "SELECT * FROM farm.feed_lots WHERE organization_id=%s AND lot_id=%s", (tx.org, line.lot_id)
        )
        if not lot:
            fail()
        source = tx.resource("warehouse", line.from_warehouse_id, True) if line.from_warehouse_id else None
        target = tx.resource("warehouse", line.to_warehouse_id, True) if line.to_warehouse_id else None
        if any(w is not None and w["station_id"] is None for w in (source, target)):
            # 公司级仓库（不属于任何基地）是全公司共用配置：只有全公司范围的人能动它的账。
            require_company_wide(tx)
        if (
            source
            and target
            and (
                source["warehouse_type"] == target["warehouse_type"]
                or (source["station_id"] and target["station_id"])
            )
        ):
            fail("VALIDATION_FAILED", "调拨必须在公司总仓与所属基地仓之间", 422)
        if body.document_type == "ISSUE":
            if source["warehouse_type"] != "BASE":
                fail("VALIDATION_FAILED", "领料从基地仓发出", 422)
            recipient = (
                tx.resource("group", line.recipient_group_id)
                if line.recipient_group_id
                else tx.resource("unit", line.recipient_unit_id)
            )
            if recipient["station_id"] != source["station_id"]:
                fail("VALIDATION_FAILED", "领料去向必须属于该基地仓", 422)
        if body.document_type == "RETURN":
            issue = source_issue(
                tx,
                line.return_issue_line_id,
                line.return_issue_revision_id,
                line.lot_id,
                check_group_scope=not bool(line.return_allocation_id),
            )
            if target["warehouse_id"] != issue["from_warehouse_id"]:
                fail("VALIDATION_FAILED", "退料必须退回原领料仓库", 422)
            if line.return_allocation_id:
                if not line.return_allocation_revision_id:
                    fail("VALIDATION_FAILED", "缺少分料绑定版本", 422)
                source_allocation(tx, line.return_allocation_id, line.return_allocation_revision_id, issue)
            elif line.return_allocation_revision_id:
                fail("VALIDATION_FAILED", "缺少原分料ID", 422)
        line_id = line.line_id or uuid4()
        existing = tx.one("SELECT * FROM farm.inventory_line_keys WHERE line_id=%s", (line_id,))
        if existing and existing["record_id"] != record_id:
            fail("VALIDATION_FAILED", "明细ID已属于另一单据", 422)
        if existing is None:
            tx.insert(
                "inventory_line_keys", {"line_id": line_id, "organization_id": tx.org, "record_id": record_id}
            )
        values = line.model_dump(exclude={"line_id"})
        values["quantity_kg"] = Decimal(line.quantity_kg)
        tx.insert(
            "inventory_line_versions",
            {"revision_id": revision["revision_id"], "line_id": line_id, "organization_id": tx.org, **values},
        )
        for warehouse, sign in [(source, -1), (target, 1)]:
            if not warehouse:
                continue
            tx.insert(
                "inventory_ledger",
                {
                    "organization_id": tx.org,
                    "warehouse_id": warehouse["warehouse_id"],
                    "lot_id": line.lot_id,
                    "revision_id": revision["revision_id"],
                    "line_id": line_id,
                    "quantity_delta_kg": Decimal(line.quantity_kg) * sign,
                    "effect": "APPLY",
                    "occurred_at": body.occurred_at,
                },
            )
        ids.append(line_id)
    balance_checks(tx, revision)
    response = tx.finish(record_id, revision)
    for line in body.lines:
        if line.return_issue_line_id:
            destination_checks(tx, revision, line.return_issue_line_id)
    if old and body.document_type == "ISSUE":
        for line in tx.all("SELECT line_id FROM farm.inventory_line_keys WHERE record_id=%s", (record_id,)):
            destination_checks(tx, revision, line["line_id"])
    response["line_ids"] = ids
    response["discrepancies"] = tx.all(
        "SELECT * FROM farm.record_discrepancies WHERE revision_id=%s", (revision["revision_id"],)
    )
    return response


def reverse(tx, old, revision):
    entries = tx.all(
        "SELECT * FROM farm.inventory_ledger WHERE revision_id=%s AND effect='APPLY'",
        (old["current_revision_id"],),
    )
    if entries:
        tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"farm-warehouse:{tx.org}",))
    for entry in entries:
        tx.insert(
            "inventory_ledger",
            {
                "organization_id": tx.org,
                "warehouse_id": entry["warehouse_id"],
                "lot_id": entry["lot_id"],
                "revision_id": revision["revision_id"],
                "line_id": entry["line_id"],
                "quantity_delta_kg": -entry["quantity_delta_kg"],
                "effect": "REVERSE",
                "reverses_entry_id": entry["entry_id"],
                "occurred_at": entry["occurred_at"],
            },
        )


def balance_checks(tx, revision):
    # 更正的冲销和新入账须一起核对，不能把中间负值当成最终差异。
    for row in tx.all(
        """SELECT warehouse_id,lot_id,sum(quantity_delta_kg) AS balance
        FROM farm.inventory_ledger WHERE organization_id=%s AND (warehouse_id,lot_id) IN
        (SELECT warehouse_id,lot_id FROM farm.inventory_ledger WHERE revision_id=%s)
        GROUP BY warehouse_id,lot_id HAVING sum(quantity_delta_kg)<0""",
        (tx.org, revision["revision_id"]),
    ):
        tx.discrepancy(
            revision, "WAREHOUSE", row["warehouse_id"], "WAREHOUSE_BALANCE_NEGATIVE",
            Decimal(0), row["balance"],
        )


def allocate(tx, body: m.MaterialAllocation, *, old=None, reason=None):
    tx.require("allocations.create")
    if old and (old["record_kind"] != "ALLOCATION" or len(body.allocations) != 1):
        fail("VALIDATION_FAILED", "只能更正同一笔分料记录", 422)
    ready = tx.one(
        "SELECT EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass('farm.material_allocations') "
        "AND attname='note' AND atttypid='text'::regtype AND NOT attisdropped) AS ready"
    )
    if not ready["ready"]:
        fail("ALLOCATION_NOTE_STORAGE_NOT_READY", "分料说明存储尚未准备，请保留原命令并联系负责人", 503)
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"farm-warehouse:{tx.org}",))
    issue = source_issue(
        tx, body.issue_line_id, body.source_binding_revision_id, check_group_scope=False,
    )
    if not issue["recipient_group_id"]:
        fail("VALIDATION_FAILED", "只有组领料可分到塘", 422)
    group = tx.one(
        "SELECT group_id,station_id FROM farm.management_groups WHERE organization_id=%s AND group_id=%s",
        (tx.org, issue["recipient_group_id"]),
    )
    responses = []
    for allocation in body.allocations:
        unit = tx.resource("unit", allocation.unit_id)
        at_group = tx.one(
            "SELECT farm.unit_group_at(%s,%s) AS group_id", (unit["unit_id"], body.occurred_at),
        )
        if (
            not group
            or at_group["group_id"] != group["group_id"]
            or unit["station_id"] != group["station_id"]
        ):
            fail("VALIDATION_FAILED", "分料目标在实际发生时须属于原领料管理组，请核对时间和来源", 422)
        record_id, revision = tx.new_revision(
            "ALLOCATION",
            body.occurred_at,
            (body.model_dump(mode="json") if old
             else {**allocation.model_dump(mode="json"), "note": body.note}),
            station_id=group["station_id"],
            record_id=old["record_id"] if old else None,
            old=old,
            operation="CORRECT" if old else "CREATE",
            reason=reason,
        )
        tx.insert(
            "material_allocations",
            {
                "revision_id": revision["revision_id"],
                "allocation_id": record_id,
                "organization_id": tx.org,
                "source_issue_line_id": body.issue_line_id,
                "source_binding_revision_id": body.source_binding_revision_id,
                "from_group_id": group["group_id"],
                "to_unit_id": unit["unit_id"],
                "lot_id": issue["lot_id"],
                "quantity_kg": Decimal(allocation.quantity_kg),
                "note": body.note,
            },
        )
        response = tx.finish(record_id, revision)
        issue_ids = {body.issue_line_id}
        if old:
            issue_ids.update(
                row["source_issue_line_id"] for row in tx.all(
                    "SELECT source_issue_line_id FROM farm.material_allocations "
                    "WHERE organization_id=%s AND allocation_id=%s", (tx.org, record_id),
                )
            )
        for issue_id in issue_ids:
            destination_checks(tx, revision, issue_id)
        response["discrepancies"] = tx.all(
            "SELECT * FROM farm.record_discrepancies WHERE revision_id=%s", (revision["revision_id"],)
        )
        responses.append(response)
    return responses[0] if old else {"records": responses}


def add_uses(tx, body, cycle, revision):
    dated_sources = set()
    for position, use in enumerate(body.feeds):
        issue = source_issue(
            tx,
            use.issue_line_id,
            use.source_binding_revision_id,
            use.lot_id,
            check_group_scope=not bool(use.allocation_id),
        )
        sources = [(issue, "ISSUE_LINE", use.issue_line_id, "FEED_BEFORE_ISSUE")]
        if issue["recipient_group_id"]:
            if not use.allocation_id or not use.allocation_revision_id:
                fail("VALIDATION_FAILED", "组领料的投喂必须引用分到本塘的实际分料", 422)
            allocation = source_allocation(
                tx, use.allocation_id, use.allocation_revision_id, issue, cycle["unit_id"],
            )
            sources.append((allocation, "ALLOCATION", use.allocation_id, "FEED_BEFORE_ALLOCATION"))
        elif str(issue["recipient_unit_id"]) != str(cycle["unit_id"]) or use.allocation_id:
            fail("VALIDATION_FAILED", "领料去向不属于本塘", 422)
        for source, kind, identity, code in sources:
            if body.occurred_at < source["source_occurred_at"] and (kind, identity) not in dated_sources:
                tx.discrepancy(revision, kind, identity, code)
                dated_sources.add((kind, identity))
        tx.insert(
            "material_uses",
            {
                "revision_id": revision["revision_id"],
                "use_line_no": position,
                "organization_id": tx.org,
                "feeding_event_revision_id": revision["revision_id"],
                "issue_line_id": use.issue_line_id,
                "allocation_id": use.allocation_id,
                "allocation_revision_id": use.allocation_revision_id,
                "source_binding_revision_id": use.source_binding_revision_id,
                "lot_id": use.lot_id,
                "quantity_kg": Decimal(use.quantity_kg),
            },
        )
        # 当前修订在finish前尚未切换；其使用量在finish后再次核对。
    tx._use_issue_ids = [use.issue_line_id for use in body.feeds]


def summary(tx, issue_line_id, *, for_read=False):
    issue = tx.one(
        """SELECT l.* FROM farm.inventory_line_versions l JOIN farm.inventory_documents d USING(revision_id)
        JOIN farm.business_records b ON
b.current_revision_id=l.revision_id
        JOIN farm.record_revisions r ON r.revision_id=l.revision_id WHERE l.line_id=%s AND
l.organization_id=%s AND d.document_type='ISSUE' AND r.operation<>'VOID'""",
        (issue_line_id, tx.org),
    )
    effective_issue = issue is not None
    if issue is None:
        issue = tx.one(
            """SELECT l.* FROM farm.inventory_line_versions l
            JOIN farm.inventory_documents d USING(revision_id)
            WHERE l.organization_id=%s AND l.line_id=%s AND d.document_type='ISSUE'
            ORDER BY l.revision_id LIMIT 1""",
            (tx.org, issue_line_id),
        )
        if issue is None:
            fail()
    allocations = tx.all(
        """SELECT a.* FROM farm.material_allocations a JOIN farm.business_records b ON
b.current_revision_id=a.revision_id
        JOIN farm.record_revisions r ON r.revision_id=a.revision_id WHERE
a.organization_id=%s AND a.source_issue_line_id=%s AND r.operation<>'VOID'""",
        (tx.org, issue_line_id),
    )
    uses = tx.all(
        """SELECT u.*,c.unit_id FROM farm.material_uses u JOIN farm.business_records b ON
b.current_revision_id=u.revision_id
        JOIN farm.record_revisions r ON r.revision_id=u.revision_id JOIN
farm.production_events e ON e.revision_id=u.revision_id
        JOIN farm.unit_cycles c ON c.cycle_id=e.primary_cycle_id WHERE u.organization_id=%s
AND u.issue_line_id=%s AND r.operation<>'VOID'""",
        (tx.org, issue_line_id),
    )
    returns = tx.all(
        """SELECT l.* FROM farm.inventory_line_versions l JOIN farm.business_records b ON
b.current_revision_id=l.revision_id
        JOIN farm.record_revisions r ON r.revision_id=l.revision_id WHERE
l.organization_id=%s AND l.return_issue_line_id=%s AND r.operation<>'VOID'""",
        (tx.org, issue_line_id),
    )
    bindings = {a["source_binding_revision_id"] for a in allocations + uses}
    bindings.update(r["return_issue_revision_id"] for r in returns)
    source_versions = tx.all(
        """SELECT * FROM farm.inventory_line_versions WHERE organization_id=%s AND line_id=%s
        AND revision_id=ANY(%s)""",
        (tx.org, issue_line_id, list(bindings)),
    ) if bindings else []
    source_keys = ("lot_id", "from_warehouse_id", "recipient_group_id", "recipient_unit_id")
    binding_changed = bool(bindings) and (
        not effective_issue
        or any(any(row[key] != issue[key] for key in source_keys) for row in source_versions)
    )
    issued = issue["quantity_kg"] if effective_issue else Decimal(0)
    allocated = sum((a["quantity_kg"] for a in allocations), Decimal(0))
    used = sum((u["quantity_kg"] for u in uses), Decimal(0))
    returned = sum((r["quantity_kg"] for r in returns), Decimal(0))
    historical_allocations = tx.all(
        "SELECT * FROM farm.material_allocations WHERE organization_id=%s AND source_issue_line_id=%s",
        (tx.org, issue_line_id),
    )
    allocation_units = {
        (row["allocation_id"], row["revision_id"]): row["to_unit_id"] for row in historical_allocations
    }
    source_units = {row["revision_id"]: row["recipient_unit_id"] for row in source_versions}
    source_groups = {row["revision_id"]: row["recipient_group_id"] for row in source_versions}
    group_id = issue["recipient_group_id"]
    group_unused = None
    if group_id:
        group_allocated = sum(
            (row["quantity_kg"] for row in allocations
             if source_groups.get(row["source_binding_revision_id"]) == group_id),
            Decimal(0),
        )
        group_returned = sum(
            (row["quantity_kg"] for row in returns if row["return_allocation_id"] is None
             and source_groups.get(row["return_issue_revision_id"]) == group_id),
            Decimal(0),
        )
        group_unused = issued - group_allocated - group_returned
    unit_ids = {a["to_unit_id"] for a in allocations} | {u["unit_id"] for u in uses}
    unit_ids.update(
        allocation_units[(row["return_allocation_id"], row["return_allocation_revision_id"])]
        for row in returns
        if (row["return_allocation_id"], row["return_allocation_revision_id"]) in allocation_units
    )
    unit_ids.update(
        source_units[row["return_issue_revision_id"]]
        for row in returns
        if row["return_allocation_id"] is None and source_units.get(row["return_issue_revision_id"])
    )
    if issue["recipient_unit_id"]:
        unit_ids.add(issue["recipient_unit_id"])
    if for_read:
        # 更正可跨领用去向；完整摘要须同时有当前及仍被引用的历史去向权限。
        for source in [issue, *source_versions]:
            if source["recipient_group_id"]:
                tx.resource("group", source["recipient_group_id"])
            if source["recipient_unit_id"]:
                tx.resource("unit", source["recipient_unit_id"])
        for unit_id in unit_ids:
            tx.resource("unit", unit_id)
    units = []
    for unit_id in unit_ids:
        unit_allocations = [a for a in allocations if a["to_unit_id"] == unit_id]
        received = (issued if issue["recipient_unit_id"] == unit_id else Decimal(0)) + sum(
            (a["quantity_kg"] for a in unit_allocations), Decimal(0)
        )
        unit_used = sum((u["quantity_kg"] for u in uses if u["unit_id"] == unit_id), Decimal(0))
        unit_returned = sum(
            (
                r["quantity_kg"]
                for r in returns
                if allocation_units.get(
                    (r["return_allocation_id"], r["return_allocation_revision_id"])
                ) == unit_id
                or (
                    r["return_allocation_id"] is None
                    and source_units.get(r["return_issue_revision_id"]) == unit_id
                )
            ),
            Decimal(0),
        )
        units.append(
            {
                "unit_id": unit_id,
                "received_kg": received,
                "used_kg": unit_used,
                "returned_kg": unit_returned,
                "unused_kg": received - unit_used - unit_returned,
            }
        )
    return {
        "issue_line_id": issue_line_id,
        "group_id": issue["recipient_group_id"],
        "unit_id": issue["recipient_unit_id"],
        "lot_id": issue["lot_id"],
        "source_binding_changed": binding_changed,
        "issued_kg": issued,
        "allocated_kg": allocated,
        "used_kg": used,
        "returned_kg": returned,
        "unused_kg": issued - used - returned,
        "unallocated_kg": group_unused,
        "units": units,
    }


def summaries(tx, *, unit_id=None, group_id=None, lot_id=None, date_from=None, date_to=None, unused=None):
    """领用去向按页取：先对领料行筛选、排序、分页，再只算这一页的去向。
    未用公斤在库里先算一遍（口径同 summary），才能按“还有剩的 / 用超了的”筛和排。"""
    gs, gp = tx.scope_sql("group", "g")
    us, up = tx.scope_sql("unit", "u")
    extra, chosen = narrow(
        ("q.recipient_unit_id=%s", unit_id), ("q.recipient_group_id=%s", group_id), ("q.lot_id=%s", lot_id),
        *day_range(LOCAL_DAY.format("q.occurred_at"), date_from, date_to),
        ("(CASE WHEN q.unused_kg>0 THEN 'yes' WHEN q.unused_kg<0 THEN 'over' END)=%s", unused),
    )
    current = """JOIN farm.business_records cb ON cb.current_revision_id=x.revision_id
        JOIN farm.record_revisions cr ON cr.revision_id=x.revision_id AND cr.operation<>'VOID'"""
    # 牵涉的塘和组（同 summary 的 unit_ids 和 source_versions）有一个看不到，剩多少就留空：
    # 这一条不给看，也不能靠“还有剩的 / 用超了的”筛和排试出来
    parts = f"""parts AS (
        SELECT x.source_issue_line_id AS line_id,x.source_binding_revision_id AS source_id,x.to_unit_id AS unit_id
          FROM farm.material_allocations x {current} WHERE x.organization_id=%s
        UNION SELECT x.issue_line_id,x.source_binding_revision_id,c.unit_id FROM farm.material_uses x {current}
          JOIN farm.production_events e ON e.revision_id=x.revision_id
          JOIN farm.unit_cycles c ON c.cycle_id=e.primary_cycle_id WHERE x.organization_id=%s
        UNION SELECT x.return_issue_line_id,x.return_issue_revision_id,a.to_unit_id
          FROM farm.inventory_line_versions x {current} LEFT JOIN farm.material_allocations a
            ON a.allocation_id=x.return_allocation_id AND a.revision_id=x.return_allocation_revision_id
          WHERE x.organization_id=%s AND x.return_issue_line_id IS NOT NULL),
      hidden AS (
        SELECT p.line_id FROM parts p JOIN farm.production_units u USING(unit_id) WHERE NOT coalesce(({us}),false)
        UNION SELECT p.line_id FROM parts p
          JOIN farm.inventory_line_versions v ON v.line_id=p.line_id AND v.revision_id=p.source_id
          LEFT JOIN farm.production_units u ON u.unit_id=v.recipient_unit_id
          LEFT JOIN farm.management_groups g ON g.group_id=v.recipient_group_id
          WHERE (u.unit_id IS NOT NULL AND NOT coalesce(({us}),false))
             OR (g.group_id IS NOT NULL AND NOT coalesce(({gs}),false)))"""
    rows = tx.listing(
        f"""WITH {parts}
        SELECT q.* FROM (SELECT l.line_id,l.lot_id,l.recipient_unit_id,l.recipient_group_id,r.occurred_at,
            CASE WHEN r.operation='VOID' THEN 0 ELSE l.quantity_kg END AS issued_kg,
            CASE WHEN l.line_id IN (SELECT line_id FROM hidden) THEN NULL ELSE
              CASE WHEN r.operation='VOID' THEN 0 ELSE l.quantity_kg END
              -coalesce((SELECT sum(x.quantity_kg) FROM farm.material_uses x {current}
                WHERE x.organization_id=l.organization_id AND x.issue_line_id=l.line_id),0)
              -coalesce((SELECT sum(x.quantity_kg) FROM farm.inventory_line_versions x {current}
                WHERE x.organization_id=l.organization_id AND x.return_issue_line_id=l.line_id),0) END AS unused_kg
            FROM farm.inventory_line_versions l JOIN farm.inventory_documents d USING(revision_id)
            JOIN farm.business_records b ON b.current_revision_id=d.revision_id
            JOIN farm.record_revisions r ON r.revision_id=d.revision_id
            LEFT JOIN farm.management_groups g ON g.group_id=l.recipient_group_id
            LEFT JOIN farm.production_units u ON u.unit_id=l.recipient_unit_id
            WHERE l.organization_id=%s AND d.document_type='ISSUE'
            AND ((g.group_id IS NOT NULL AND ({gs})) OR (u.unit_id IS NOT NULL AND ({us})))) q
        WHERE TRUE{extra} ORDER BY q.occurred_at DESC""",
        (tx.org, tx.org, tx.org, *up, *up, *gp, tx.org, *gp, *up, *chosen), id_key="line_id", default="-occurred_at",
        sorts={"occurred_at": "occurred_at", "unused_kg": "unused_kg", "issued_kg": "issued_kg"},
    )
    found, withheld = [], 0
    for row in rows:
        try:
            found.append({**summary(tx, row["line_id"], for_read=True), "occurred_at": row["occurred_at"]})
        except FarmError as error:
            if error.status not in {403, 404}:
                raise
            withheld += 1  # 分到过看不到的塘，去向说不全，整条不给
    return {**items(rows), "items": found, "withheld": withheld}


def destination_checks(tx, revision, issue_line_id):
    state = summary(tx, issue_line_id)
    if state["source_binding_changed"]:
        tx.discrepancy(revision, "ISSUE_LINE", issue_line_id, "SOURCE_BINDING_CHANGED")
    if state["unused_kg"] < 0:
        tx.discrepancy(
            revision,
            "ISSUE_LINE",
            issue_line_id,
            "MATERIAL_USE_EXCEEDS_ISSUE",
            state["issued_kg"],
            state["used_kg"] + state["returned_kg"],
        )
    if state["unallocated_kg"] is not None and state["unallocated_kg"] < 0:
        tx.discrepancy(
            revision,
            "ISSUE_LINE",
            issue_line_id,
            "ALLOCATION_EXCEEDS_ISSUE",
            state["issued_kg"],
            state["issued_kg"] - state["unallocated_kg"],
        )
    for unit in state["units"]:
        if unit["unused_kg"] < 0:
            tx.discrepancy(
                revision,
                "UNIT",
                unit["unit_id"],
                "MATERIAL_USE_EXCEEDS_ALLOCATION",
                unit["received_kg"],
                unit["used_kg"] + unit["returned_kg"],
            )
