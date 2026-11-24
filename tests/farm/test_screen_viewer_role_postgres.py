"""第六期 Task 1：第 8 个职责“只看大屏”（SQL 021 + Python 闸门）。只测主流程与安全：
场长可以安排它但只能在本基地、范围不能是塘；个人调整 403；迁移 021 执行 → 回退 → 再执行。
只连本机任务专用测试库。"""

import re
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from people_scene import (  # noqa: F401
    _session,
    command,
    data,
    error,
    new_phone,
    owner,
    scene,
    standard_people,
)

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "021_screen_viewer_role.sql"
DOWN = NEXT / "rollback/021_screen_viewer_role_down.sql"
strip = lambda text: re.sub(r"^(BEGIN|COMMIT);\s*$", "", text, flags=re.M)  # noqa: E731


def add(client, s, scope):
    return client.post(
        s.path("/members"),
        json=command(display_name="大屏值班", phone=new_phone(), role_code="SCREEN_VIEWER", scope=scope),
    )


def test_manager_assigns_screen_viewer_in_own_station_and_adjustments_refused(scene):  # noqa: F811
    s = scene
    standard_people(s)
    ids = s.ids
    sm, boss = s.client("东平场长"), s.client("超管")

    assert "SCREEN_VIEWER" in data(sm.get(s.path("/me/member-authority")))["assignable_roles"]
    # 场长：本基地可以；西平 / 全公司不行；超管也不能只给几口塘
    member = data(add(sm, s, {"mode": "STATIONS", "station_ids": [ids.east]}), 201)["member"]
    assert member["role_code"] == "SCREEN_VIEWER" and member["scope"]["station_ids"] == [ids.east]
    assert error(add(sm, s, {"mode": "STATIONS", "station_ids": [ids.west]}), 403) == "SCOPE_OUTSIDE_STATION"
    assert error(add(sm, s, {"mode": "ALL_COMPANY"}), 403) == "SCOPE_OUTSIDE_STATION"
    units = {"mode": "UNITS", "unit_ids": ids.units["east"][:1]}
    assert error(add(boss, s, units), 422) == "SCOPE_MODE_NOT_ALLOWED"
    data(add(boss, s, {"mode": "ALL_COMPANY"}), 201)

    # 个人调整：超管保存返回 403；已有的调整读的时候不算
    membership = member["membership_id"]
    with owner() as c:
        version = c.execute(
            "SELECT version FROM farm.company_memberships WHERE membership_id=%s", (membership,)
        ).fetchone()["version"]
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
            "allowed,updated_by) VALUES(%s,%s,'production.feed',true,%s)",
            (ids.org, membership, ids.people["超管"]),
        )
    refused = boss.put(
        s.path(f"/members/{membership}/adjustments"),
        json={"expected_version": version, "adjust": {"feed": True}},
    )
    assert error(refused, 403) == "ROLE_NOT_ADJUSTABLE"
    items = {row["key"]: row for row in data(boss.get(s.path(f"/members/{membership}/adjustments")))["items"]}
    assert items["feed"]["on"] is False and not any(row["adjusted"] for row in items.values())

    # 农事侧只有基础结构读取：不派生检测报告 / 化验资料的共享阅读
    s.person("东平看屏人", "SCREEN_VIEWER", phone=new_phone(), scopes=[("station", ids.east)])
    viewer = s.client("东平看屏人")
    granted = set(data(viewer.get(s.path("/bootstrap")))["member"]["permissions"])
    assert not granted & {"reports.read", "lab.read"} and "structure.unit.read" in granted
    assert error(viewer.get(s.path("/quality-reports")), 403) == "SCOPE_FORBIDDEN"


def test_migration_021_rollback_and_reapply():
    with owner() as c:
        try:
            c.execute(
                "UPDATE farm.company_memberships SET role_code='FARMER' WHERE role_code='SCREEN_VIEWER'"
            )
            user = c.execute(
                "INSERT INTO farm.business_users(display_name) VALUES('回退演练') RETURNING user_id"
            ).fetchone()["user_id"]
            org = c.execute("SELECT organization_id FROM iot.organizations LIMIT 1").fetchone()[
                "organization_id"
            ]
            c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(org),))
            membership = c.execute(
                "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
                "VALUES(%s,%s,'SCREEN_VIEWER','ALL_COMPANY') RETURNING membership_id",
                (org, user),
            ).fetchone()["membership_id"]
            # 有人用着“只看大屏”：拒绝回退
            c.execute("SAVEPOINT s")
            with pytest.raises(psycopg.errors.RaiseException, match="SCREEN_VIEWER_ROLLBACK_BLOCKED"):
                c.execute(strip(DOWN.read_text()))
            c.execute("ROLLBACK TO SAVEPOINT s")
            c.execute("DELETE FROM farm.company_memberships WHERE membership_id=%s", (membership,))

            c.execute(strip(DOWN.read_text()))
            allows = "SELECT farm.role_allows_backend(%s,%s) AS v"
            assert c.execute("SELECT count(*) AS n FROM farm.role_definitions").fetchone()["n"] == 7
            assert c.execute(allows, ("OBSERVER", "surface.backend.access")).fetchone()["v"] is True
            with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
                c.execute(
                    "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
                    "VALUES(%s,%s,'SCREEN_VIEWER','ALL_COMPANY')",
                    (org, user),
                )
            c.execute(strip(UP.read_text()))
            c.execute(strip(UP.read_text()))
            row = c.execute(
                "SELECT sort,editable FROM farm.role_definitions WHERE role_code='SCREEN_VIEWER'"
            ).fetchone()
            assert row == {"sort": 8, "editable": False}
            assert c.execute(allows, ("SCREEN_VIEWER", "screen:read")).fetchone()["v"] is True
            assert c.execute(allows, ("SCREEN_VIEWER", "surface.backend.access")).fetchone()["v"] is False
            assert c.execute(allows, ("OBSERVER", "surface.backend.access")).fetchone()["v"] is True
        finally:
            c.rollback()


def test_approving_stopped_member_as_screen_viewer_keeps_whole_station_rule(scene):  # noqa: F811
    """停用的人（留着塘范围）重新申请，超管用旧字段通过为只看大屏、不替换范围 → 422。"""
    s = scene
    standard_people(s)
    ids = s.ids
    boss, name = s.client("超管"), "东平养殖员"
    stop = command(expected_version=s.version(name), status="SUSPENDED")
    data(boss.patch(s.path(f"/members/{ids.members[name]}"), json=stop))
    body = command(applicant_name=name, station_id=ids.east)
    joiner = TestClient(s.app, headers={"Authorization": "Bearer " + _session(ids.people[name], None)})
    made = data(joiner.post(f"/api/iot/farm/v1/companies/{ids.org}/join-requests", json=body), 201)
    decided = boss.post(
        s.path(f"/join-requests/{made['request_id']}/decision"),
        json=command(expected_version=made["version"], decision="APPROVED", role_code="SCREEN_VIEWER"),
    )
    assert error(decided, 422) == "SCOPE_MODE_NOT_ALLOWED"
