"""只汇总明确到塘的有效领退/分料流水；不按比例摊仓库或混养批次。"""

from decimal import Decimal, localcontext

from .quality_report_analysis import instant, text
from .repository import serializable


def extract(tx, unit_ids, starts, ends, *, within=None):
    matches = within or (
        lambda unit, at: (
            str(unit) in set(map(str, unit_ids)) and instant(starts) <= instant(at) < instant(ends)
        )
    )
    lines = tx.all(
        """SELECT r.record_id,r.revision_id,r.occurred_at,r.payload_hash,d.document_type,
        l.line_id,l.lot_id,l.quantity_kg,l.from_warehouse_id,l.to_warehouse_id,
        w.warehouse_type,l.recipient_group_id,
        coalesce(l.recipient_unit_id,allocation.to_unit_id,source.recipient_unit_id) AS unit_id
        FROM farm.inventory_line_versions l JOIN farm.inventory_documents d USING(revision_id)
        JOIN farm.record_revisions r ON r.revision_id=l.revision_id
        JOIN farm.business_records b ON b.current_revision_id=r.revision_id
        LEFT JOIN farm.inventory_line_versions source ON source.line_id=l.return_issue_line_id
          AND source.revision_id=l.return_issue_revision_id
        LEFT JOIN farm.material_allocations allocation ON allocation.allocation_id=l.return_allocation_id
          AND allocation.revision_id=l.return_allocation_revision_id
        LEFT JOIN farm.warehouses w ON w.warehouse_id=l.from_warehouse_id
        WHERE l.organization_id=%s AND r.operation<>'VOID' AND d.document_type IN('ISSUE','RETURN')
          AND r.occurred_at>=%s AND r.occurred_at<%s
          AND coalesce(l.recipient_unit_id,allocation.to_unit_id,source.recipient_unit_id)=ANY(%s::uuid[])
        ORDER BY r.occurred_at,r.revision_id,l.line_id""",
        (tx.org, starts, ends, unit_ids),
    )
    allocations = tx.all(
        """SELECT r.record_id,r.revision_id,r.occurred_at,r.payload_hash,
        a.allocation_id,a.to_unit_id AS unit_id,a.from_group_id,a.lot_id,a.quantity_kg,
        a.source_issue_line_id,a.source_binding_revision_id
        FROM farm.material_allocations a JOIN farm.record_revisions r ON r.revision_id=a.revision_id
        JOIN farm.business_records b ON b.current_revision_id=r.revision_id
        WHERE a.organization_id=%s AND a.to_unit_id=ANY(%s::uuid[]) AND r.operation<>'VOID'
          AND r.occurred_at>=%s AND r.occurred_at<%s
        ORDER BY r.occurred_at,r.revision_id""",
        (tx.org, unit_ids, starts, ends),
    )
    lines = [row for row in lines if matches(row["unit_id"], row["occurred_at"])]
    allocations = [row for row in allocations if matches(row["unit_id"], row["occurred_at"])]
    with localcontext() as context:
        context.prec = 60
        sums = {
            kind: sum(
                (
                    row["quantity_kg"]
                    for row in lines
                    if row["document_type"] == "ISSUE" and row["warehouse_type"] == kind
                ),
                Decimal(0),
            )
            for kind in ("COMPANY", "BASE")
        }
        returned = sum((row["quantity_kg"] for row in lines if row["document_type"] == "RETURN"), Decimal(0))
        allocated = sum((row["quantity_kg"] for row in allocations), Decimal(0))
    evidence = []
    for row in [*lines, *allocations]:
        item = {
            "id": "inventory:" + str(row["revision_id"]),
            "kind": "INVENTORY",
            "label": "领退料或组到塘分料修订",
            "source_id": str(row["record_id"]),
            "revision_id": str(row["revision_id"]),
        }
        if item not in evidence:
            evidence.append(item)
    return {
        "summary": {
            "company_direct_issue_kg": text(sums["COMPANY"]),
            "base_direct_issue_kg": text(sums["BASE"]),
            "allocated_kg": text(allocated),
            "returned_kg": text(returned),
            "current_unused_kg": None,
            "basis": "分别列示区间内直接发到塘、组分到塘及退料；投喂量另列。期间差额不作为库存余额",
        },
        "basis": serializable({"inventory_lines": lines, "allocations": allocations}),
        "evidence": evidence,
    }
