"""同基地即时换组；事实历史不回填，读取授权继续按当前塘。"""

from uuid import UUID

from pydantic import Field

from . import models as m
from .repository import fail


class UnitGroupMove(m.Command):
    expected_version: int = Field(strict=True, ge=1)
    group_id: UUID
    reason: str = Field(min_length=1, max_length=2000)


def move(tx, unit_id, body: UnitGroupMove):
    tx.require("structure.unit.move_group")
    # 重放也核验当前塘及目标组；旧回执不能恢复已失去的范围。
    tx.resource("unit", unit_id)
    tx.resource("group", body.group_id)

    def apply():
        for domain in ["production", "warehouse"]:
            tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"farm-{domain}:{tx.org}",))
        unit = tx.resource("unit", unit_id, True)
        group = tx.resource("group", body.group_id)
        if unit["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "生产单元已有新版本，请重新读取后核对", 409)
        if unit["station_id"] != group["station_id"]:
            fail("CROSS_STATION_MOVE_NOT_SUPPORTED", "仅支持同一基地内调整管理组", 422)
        if unit["group_id"] == group["group_id"]:
            fail("VALIDATION_FAILED", "该单元已属于所选管理组", 422)
        changed = tx.insert(
            "unit_group_history",
            {
                "organization_id": tx.org,
                "station_id": unit["station_id"],
                "unit_id": unit_id,
                "from_group_id": unit["group_id"],
                "to_group_id": group["group_id"],
                "unit_version": unit["version"] + 1,
                "basis": "GROUP_MOVED",
                "created_by": tx.actor,
                "reason": body.reason,
            },
        )
        updated = tx.one(
            """UPDATE farm.production_units SET group_id=%s,version=version+1,updated_at=now()
            WHERE organization_id=%s AND unit_id=%s AND version=%s RETURNING *""",
            (body.group_id, tx.org, unit_id, body.expected_version),
        )
        if not updated:
            fail("VERSION_CONFLICT", "生产单元已有新版本，请重新读取后核对", 409)
        return {"unit": updated, "change": changed}

    return tx.command(f"unit-group:{unit_id}", body, apply)


def history(tx, unit_id):
    tx.require("structure.unit.read")
    tx.resource("unit", unit_id)
    return tx.all(
        """SELECT h.*,f.name AS from_group_name,t.name AS to_group_name FROM farm.unit_group_history h
        LEFT JOIN farm.management_groups f ON f.group_id=h.from_group_id
         AND f.organization_id=h.organization_id
        JOIN farm.management_groups t ON t.group_id=h.to_group_id AND t.organization_id=h.organization_id
        WHERE h.organization_id=%s AND h.unit_id=%s ORDER BY h.effective_at DESC,h.unit_version DESC""",
        (tx.org, unit_id),
    )


def context(tx, unit_id, when, frozen_group_id=None, basis=None):
    """旧行仅可由已知有效区间派生；空证据不借当前组补造。调用方先按当前塘授权。"""
    if basis:
        return {"group_id": frozen_group_id, "basis": basis}
    resolved = tx.one("SELECT farm.unit_group_at(%s,%s) AS group_id", (unit_id, when))
    return {
        "group_id": resolved["group_id"],
        "basis": "PERIOD_DERIVED" if resolved["group_id"] else "UNPROVEN",
    }
