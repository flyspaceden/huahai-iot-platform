"""结构批量新增先预览再应用；不提供数量同步裁减或删除。"""

from datetime import UTC, datetime, timedelta

from psycopg.types.json import Jsonb

from . import models as m
from .repository import digest, fail


def validate(tx, body):
    if body.groups:
        tx.require("structure.group.create")
    if body.units:
        tx.require("structure.unit.create")
    groups = {g.group_id: g for g in body.groups}
    for group in body.groups:
        tx.resource("station", group.station_id)
        if tx.one("SELECT 1 FROM farm.management_groups WHERE group_id=%s", (group.group_id,)):
            fail("VERSION_CONFLICT", "新增组ID已存在，不能覆盖档案", 409)
    for unit in body.units:
        if unit.group_id in groups:
            station = groups[unit.group_id].station_id
        else:
            station = tx.resource("group", unit.group_id)["station_id"]
        tx.resource("station", station)
        if tx.one("SELECT 1 FROM farm.production_units WHERE unit_id=%s", (unit.unit_id,)):
            fail("VERSION_CONFLICT", "新增单元ID已存在，不能覆盖档案", 409)


def preview(tx, body: m.StructurePreview):
    def create():
        validate(tx, body)
        plan = body.model_dump(mode="json")
        row = tx.insert(
            "structure_change_previews",
            {
                "organization_id": tx.org,
                "created_by": tx.actor,
                "plan_json": Jsonb(plan),
                "plan_hash": digest(plan),
                "expires_at": datetime.now(UTC) + timedelta(minutes=30),
            },
        )
        return {
            "preview_id": row["preview_id"],
            "version": row["version"],
            "expires_at": row["expires_at"],
            "additions": {"groups": plan["groups"], "units": plan["units"]},
            "updates": [],
            "deletions": [],
            "plan_hash": row["plan_hash"],
        }

    return tx.command("structure/preview", body, create)


def apply(tx, body: m.StructureApply):
    def create():
        row = tx.one(
            """SELECT * FROM farm.structure_change_previews WHERE organization_id=%s AND preview_id=%s FOR
UPDATE""",
            (tx.org, body.preview_id),
        )
        if not row:
            fail()
        # 只看真实任命（最高负责人），不看职责码：没有任命的 COMPANY_ADMIN 职责不能应用别人的结构草稿
        if (str(row["created_by"]) != str(tx.actor)
                and not getattr(tx, "is_company_permission_owner", lambda: False)()):
            fail("SCOPE_FORBIDDEN", "仅草稿提交者或本公司最高负责人可应用", 403)
        if row["version"] != body.expected_version or row["state"] != "PREVIEW":
            fail("VERSION_CONFLICT", "结构预览已应用或已有新版", 409)
        if row["expires_at"] <= datetime.now(UTC):
            fail("VERSION_CONFLICT", "结构预览已过期，请重新预览", 409)
        draft = m.StructurePreview.model_validate(row["plan_json"])
        validate(tx, draft)
        if digest(row["plan_json"]) != row["plan_hash"]:
            fail("VERSION_CONFLICT", "结构预览依据已变化", 409)
        groups = []
        units = []
        for group in draft.groups:
            groups.append(
                tx.insert(
                    "management_groups",
                    {"organization_id": tx.org, "created_by": tx.actor, **group.model_dump()},
                )
            )
        for unit in draft.units:
            group = tx.resource("group", unit.group_id)
            units.append(
                tx.insert(
                    "production_units",
                    {
                        "organization_id": tx.org,
                        "station_id": group["station_id"],
                        "created_by": tx.actor,
                        **unit.model_dump(),
                    },
                )
            )
        tx.execute(
            """UPDATE farm.structure_change_previews SET state='APPLIED',version=version+1,applied_at=now()
 WHERE preview_id=%s""",
            (body.preview_id,),
        )
        return {
            "preview_id": body.preview_id,
            "version": row["version"] + 1,
            "state": "APPLIED",
            "groups": groups,
            "units": units,
        }

    return tx.command("structure/apply", body, create)
