"""保险查看层与只读替身（insurer_access + repository.run(insurer_view=…)）：
保险公司的人只用身份级会话，只能读被授权的塘；替身事务只读、永远不是公司负责人。
前提：本地专用测试库（已执行 070、072）。场景用 insurer_scene 的 ins（养殖公司、保险公司和它的一个人），
这里再授权“东平 1 号塘”（BASIC）；东平 2 号塘不授权。"""

from datetime import date, timedelta
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient
from insurer_scene import grant, ins, platform, revoke, scene  # noqa: F401
from people_scene import PREFIX, RUNTIME_DSN, _session, data, error, new_phone

BASIC = ["PROFILE", "READINGS", "DEVICES", "WEATHER"]


@pytest.fixture
def granted(ins):  # noqa: F811
    """ins 的公司里：保险公司授权“东平 1 号塘”（BASIC）；东平 2 号塘不授权；另有一位东平养殖户。"""
    ins.s.person("养殖户", "FARMER", phone=new_phone(), scopes=[("station", ins.station)])
    grant_id = grant(ins, [ins.pond_a], BASIC)
    return SimpleNamespace(**vars(ins), a=ins.pond_a, b=ins.pond_b, revoke=lambda: revoke(ins, grant_id))


def test_insurer_person_lists_and_reads_only_granted_units(granted):
    groups = data(granted.client.get(f"{PREFIX}/insurer/units"))["groups"]
    assert len(groups) == 1
    group = groups[0]
    assert group["organization"]["id"] == str(granted.s.ids.org)
    assert group["station"]["station_id"] == granted.s.ids.east and group["station"]["name"] == "东平基地"
    assert [u["unit_id"] for u in group["units"]] == [granted.a]
    assert group["units"][0]["categories"] == BASIC
    assert group["units"][0]["valid_until"] == (date.today() + timedelta(days=30)).isoformat()

    unit = data(granted.client.get(f"{PREFIX}/insurer/units/{granted.a}"))
    assert unit["name"] == "东平基地1号塘" and unit["unit_id"] == granted.a
    assert unit["station"] == {"station_id": granted.s.ids.east, "name": "东平基地"}
    assert unit["organization"]["id"] == str(granted.s.ids.org) and unit["categories"] == BASIC
    assert set(unit) == {"unit_id", "name", "code", "unit_type", "area_value", "area_unit", "station",
                         "organization", "categories", "valid_until", "status", "species", "geometry"}
    assert error(granted.client.get(f"{PREFIX}/insurer/units/{granted.b}"), 404) == "RESOURCE_NOT_FOUND"


def test_me_reports_insurer_identity(granted):
    me = data(granted.client.get(f"{PREFIX}/me"))
    assert me["insurer"] == {"insurer_id": granted.insurer["insurer_id"], "name": granted.insurer["name"]}
    mine = data(granted.client.get(f"{PREFIX}/insurer/me"))
    assert mine["insurer"]["name"] == granted.insurer["name"] and mine["display_name"] == "查勘员"

    token = _session(granted.s.ids.people["养殖户"], None)
    farmer = TestClient(granted.s.app, headers={"Authorization": "Bearer " + token})
    assert data(farmer.get(f"{PREFIX}/me"))["insurer"] is None
    assert error(farmer.get(f"{PREFIX}/insurer/me"), 404) == "RESOURCE_NOT_FOUND"
    assert data(farmer.get(f"{PREFIX}/insurer/units"))["groups"] == []
    assert error(farmer.get(f"{PREFIX}/insurer/units/{granted.a}"), 404) == "RESOURCE_NOT_FOUND"


def test_insurer_person_cannot_use_company_routes(granted):
    org = str(granted.s.ids.org)
    response = granted.client.post(f"{PREFIX}/auth/company-context", json={"organization_id": org})
    assert response.status_code == 403, response.text
    assert granted.client.get(f"{PREFIX}/organizations/{org}/units").status_code == 403


def test_stand_in_is_never_company_owner(granted):
    from huahai_iot_farm.insurer_access import CATEGORY_PERMISSIONS, InsurerView
    from huahai_iot_farm.repository import FarmError

    codes = CATEGORY_PERMISSIONS["READINGS"] | CATEGORY_PERMISSIONS["PROFILE"]
    seen = {}

    def op(tx):
        seen["owner"] = tx.is_company_permission_owner()
        seen["permissions"] = tx.permissions()
        seen["role"] = tx.membership()["role_code"]
        seen["a"] = str(tx.resource("unit", granted.a)["unit_id"])
        try:
            tx.resource("unit", granted.b)
        except FarmError as exc:
            seen["b"] = exc.status
        return True

    granted.repository().run(
        granted.person, str(granted.s.ids.org), op,
        insurer_view=InsurerView(granted.insurer["insurer_id"], (granted.a,), codes),
        platform_super_admin=True, read_only=True,
    )
    assert seen["owner"] is False and seen["role"] == "INSURER_VIEWER"
    assert seen["permissions"] == set(codes)
    assert seen["a"] == granted.a and seen["b"] == 404


def test_stand_in_transaction_is_read_only(granted):
    from huahai_iot_farm.insurer_access import CATEGORY_PERMISSIONS, InsurerView

    def op(tx):
        tx.execute("UPDATE farm.production_units SET name=name WHERE unit_id=%s", (granted.a,))

    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        granted.repository().run(
            granted.person, str(granted.s.ids.org), op,
            insurer_view=InsurerView(
                granted.insurer["insurer_id"], (granted.a,), CATEGORY_PERMISSIONS["PROFILE"]
            ),
        )


def test_revoke_takes_effect_on_next_request(granted):
    assert data(granted.client.get(f"{PREFIX}/insurer/units"))["groups"]
    granted.revoke()
    assert data(granted.client.get(f"{PREFIX}/insurer/units"))["groups"] == []
    assert error(granted.client.get(f"{PREFIX}/insurer/units/{granted.a}"), 404) == "RESOURCE_NOT_FOUND"



def test_platform_disabled_person_is_no_longer_insurer(granted):
    """平台停用这个人（farm.business_users.status 不再是 ACTIVE）后：接口层会话直接 401；
    库里 farm.current_insurer() 也不再认他（为空、可见单元为空），不依赖接口层这一道。"""
    assert data(granted.client.get(f"{PREFIX}/insurer/units"))["groups"]
    with platform() as c:
        c.execute("UPDATE farm.business_users SET status='DISABLED' WHERE user_id=%s", (granted.person,))
    try:
        assert error(granted.client.get(f"{PREFIX}/me"), 401) == "AUTH_REQUIRED"
        assert error(granted.client.get(f"{PREFIX}/insurer/units"), 401) == "AUTH_REQUIRED"
        with psycopg.connect(RUNTIME_DSN.read_text().strip()) as c:
            c.execute("SELECT set_config('farm.actor_id',%s,true)", (granted.person,))
            row = c.execute("SELECT farm.current_insurer(), farm.insurer_visible_units()").fetchone()
            assert row == (None, [])
    finally:
        with platform() as c:
            c.execute("UPDATE farm.business_users SET status='ACTIVE' WHERE user_id=%s", (granted.person,))
