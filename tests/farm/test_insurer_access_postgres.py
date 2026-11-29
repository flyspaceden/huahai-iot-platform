"""保险查看层与只读替身（insurer_access + repository.run(insurer_view=…)）：
保险公司的人只用身份级会话，只能读被授权的塘；替身事务只读、永远不是公司负责人。
前提：本地专用测试库（已执行 070、072）。养殖公司用 people_scene 的 scene（真实 HTTP + huahai_farm_runtime），
保险公司、人员、授权用 070 的平台函数造（提交进库，名称和手机号每次随机）。"""

from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from people_scene import (  # noqa: F401
    OWNER_DSN,
    PREFIX,
    RUNTIME_DSN,
    _session,
    data,
    error,
    new_phone,
    owner,
    scene,
)
from test_insurers_070_postgres import _act_as, _add_member, _cmd, _create, _save_grant

BASIC = ["PROFILE", "READINGS", "DEVICES", "WEATHER"]


def _platform():
    """070 的辅助函数按元组取第一列，这里用不带 dict_row 的属主连接（退出时提交）。"""
    return psycopg.connect(OWNER_DSN.read_text().strip())


def _leave_admin(c):
    """清掉本事务的后台操作授权，回到属主身份（避免把 request_capabilities 行提交进库）。"""
    c.execute("RESET ROLE")
    c.execute("SET LOCAL session_replication_role=replica")
    c.execute("DELETE FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid() "
              "AND transaction_id=txid_current()")
    c.execute("SET LOCAL session_replication_role=origin")


@pytest.fixture
def ins(scene):  # noqa: F811
    """scene 的公司里：保险公司 I 有一个人，授权“东平 1 号塘”（BASIC）；东平 2 号塘不授权。"""
    s = scene
    a, b = s.ids.units["east"]
    s.person("养殖户", "FARMER", phone=new_phone(), scopes=[("station", s.ids.east)])
    admin, session = s.ids.platform_admin, s.ids.platform_session  # scene 已建好的平台超管与电脑会话
    with _platform() as c:
        _act_as(c, admin, session)
        insurer = _create(c, "保险查看" + uuid4().hex[:8])
        member = _add_member(c, insurer["insurer_id"], new_phone(), "查勘员")
        today = date.today()
        grant = _save_grant(c, insurer["insurer_id"], {
            "organization_id": str(s.ids.org),
            "scope": {"mode": "UNITS", "unit_ids": [a], "station_ids": []},
            "categories": BASIC,
            "valid_from": (today - timedelta(days=1)).isoformat(),
            "valid_until": (today + timedelta(days=30)).isoformat(),
            "note": "保单 P-1",
        })
        _leave_admin(c)
    person = str(member["user_id"])
    client = TestClient(s.app, headers={"Authorization": "Bearer " + _session(person, None)})

    def revoke():
        with _platform() as c:
            _act_as(c, admin, session)
            c.execute("SELECT admin_rpc.insurer_grant_revoke(%s,%s,%s::jsonb)",
                      (grant["grant_id"], grant["version"], _cmd()))
            _leave_admin(c)

    def repository():
        from huahai_iot_farm.repository import PostgresFarmRepository

        return PostgresFarmRepository(lambda: psycopg.connect(RUNTIME_DSN.read_text().strip()))

    return SimpleNamespace(s=s, a=a, b=b, insurer=insurer, person=person, client=client,
                           revoke=revoke, repository=repository)


def test_insurer_person_lists_and_reads_only_granted_units(ins):
    groups = data(ins.client.get(f"{PREFIX}/insurer/units"))["groups"]
    assert len(groups) == 1
    group = groups[0]
    assert group["organization"]["id"] == str(ins.s.ids.org)
    assert group["station"]["station_id"] == ins.s.ids.east and group["station"]["name"] == "东平基地"
    assert [u["unit_id"] for u in group["units"]] == [ins.a]
    assert group["units"][0]["categories"] == BASIC
    assert group["units"][0]["valid_until"] == (date.today() + timedelta(days=30)).isoformat()

    unit = data(ins.client.get(f"{PREFIX}/insurer/units/{ins.a}"))
    assert unit["name"] == "东平基地1号塘" and unit["unit_id"] == ins.a
    assert unit["station"] == {"station_id": ins.s.ids.east, "name": "东平基地"}
    assert unit["organization"]["id"] == str(ins.s.ids.org) and unit["categories"] == BASIC
    assert set(unit) == {"unit_id", "name", "code", "unit_type", "area_value", "area_unit", "station",
                         "organization", "categories", "valid_until"}
    assert error(ins.client.get(f"{PREFIX}/insurer/units/{ins.b}"), 404) == "RESOURCE_NOT_FOUND"


def test_me_reports_insurer_identity(ins):
    me = data(ins.client.get(f"{PREFIX}/me"))
    assert me["insurer"] == {"insurer_id": ins.insurer["insurer_id"], "name": ins.insurer["name"]}
    mine = data(ins.client.get(f"{PREFIX}/insurer/me"))
    assert mine["insurer"]["name"] == ins.insurer["name"] and mine["display_name"] == "查勘员"

    token = _session(ins.s.ids.people["养殖户"], None)
    farmer = TestClient(ins.s.app, headers={"Authorization": "Bearer " + token})
    assert data(farmer.get(f"{PREFIX}/me"))["insurer"] is None
    assert error(farmer.get(f"{PREFIX}/insurer/me"), 404) == "RESOURCE_NOT_FOUND"
    assert data(farmer.get(f"{PREFIX}/insurer/units"))["groups"] == []
    assert error(farmer.get(f"{PREFIX}/insurer/units/{ins.a}"), 404) == "RESOURCE_NOT_FOUND"


def test_insurer_person_cannot_use_company_routes(ins):
    org = str(ins.s.ids.org)
    response = ins.client.post(f"{PREFIX}/auth/company-context", json={"organization_id": org})
    assert response.status_code == 403, response.text
    assert ins.client.get(f"{PREFIX}/organizations/{org}/units").status_code == 403


def test_stand_in_is_never_company_owner(ins):
    from huahai_iot_farm.insurer_access import CATEGORY_PERMISSIONS, InsurerView

    from huahai_iot_farm.repository import FarmError

    codes = CATEGORY_PERMISSIONS["READINGS"] | CATEGORY_PERMISSIONS["PROFILE"]
    seen = {}

    def op(tx):
        seen["owner"] = tx.is_company_permission_owner()
        seen["permissions"] = tx.permissions()
        seen["role"] = tx.membership()["role_code"]
        seen["a"] = str(tx.resource("unit", ins.a)["unit_id"])
        try:
            tx.resource("unit", ins.b)
        except FarmError as exc:
            seen["b"] = exc.status
        return True

    ins.repository().run(
        ins.person, str(ins.s.ids.org), op,
        insurer_view=InsurerView(ins.insurer["insurer_id"], (ins.a,), codes),
        platform_super_admin=True, read_only=True,
    )
    assert seen["owner"] is False and seen["role"] == "INSURER_VIEWER"
    assert seen["permissions"] == set(codes)
    assert seen["a"] == ins.a and seen["b"] == 404


def test_stand_in_transaction_is_read_only(ins):
    from huahai_iot_farm.insurer_access import CATEGORY_PERMISSIONS, InsurerView

    def op(tx):
        tx.execute("UPDATE farm.production_units SET name=name WHERE unit_id=%s", (ins.a,))

    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        ins.repository().run(
            ins.person, str(ins.s.ids.org), op,
            insurer_view=InsurerView(ins.insurer["insurer_id"], (ins.a,), CATEGORY_PERMISSIONS["PROFILE"]),
        )


def test_revoke_takes_effect_on_next_request(ins):
    assert data(ins.client.get(f"{PREFIX}/insurer/units"))["groups"]
    ins.revoke()
    assert data(ins.client.get(f"{PREFIX}/insurer/units"))["groups"] == []
    assert error(ins.client.get(f"{PREFIX}/insurer/units/{ins.a}"), 404) == "RESOURCE_NOT_FOUND"



def test_platform_disabled_person_is_no_longer_insurer(ins):
    """平台停用这个人（farm.business_users.status 不再是 ACTIVE）后：接口层会话直接 401；
    库里 farm.current_insurer() 也不再认他（为空、可见单元为空），不依赖接口层这一道。"""
    assert data(ins.client.get(f"{PREFIX}/insurer/units"))["groups"]
    with _platform() as c:
        c.execute("UPDATE farm.business_users SET status='DISABLED' WHERE user_id=%s", (ins.person,))
    try:
        assert error(ins.client.get(f"{PREFIX}/me"), 401) == "AUTH_REQUIRED"
        assert error(ins.client.get(f"{PREFIX}/insurer/units"), 401) == "AUTH_REQUIRED"
        with psycopg.connect(RUNTIME_DSN.read_text().strip()) as c:
            c.execute("SELECT set_config('farm.actor_id',%s,true)", (ins.person,))
            assert c.execute("SELECT farm.current_insurer(), farm.insurer_visible_units()").fetchone() == (None, [])
    finally:
        with _platform() as c:
            c.execute("UPDATE farm.business_users SET status='ACTIVE' WHERE user_id=%s", (ins.person,))
