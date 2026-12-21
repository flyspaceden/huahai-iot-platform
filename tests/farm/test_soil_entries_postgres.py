"""直接填写的土壤化验值：登记接口（填、改、停用、恢复、重发、冲突、校验、权限和跨公司）。
前提：本地专用测试库（已执行到 next/151）。"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from field_scene import make_field
from insurer_scene import grant, ins, scene  # noqa: F401
from people_scene import PREFIX, _session, command, data, error, new_phone, owner, standard_people


def ago(days):
    return (datetime.now(ZoneInfo("Asia/Shanghai")).date() - timedelta(days=days)).isoformat()


def url(org, unit, entry=None):
    base = f"{PREFIX}/organizations/{org}/units/{unit}/soil-nutrient-entries"
    return f"{base}/{entry}" if entry else base


def body(**values):
    return command(**{"sampled_on": ago(3), "n_value": "96", "p_value": "18.50", "k_value": None,
                      "institution": None, **values})


def change(entry, **values):
    """按现有内容整条给全，只改 values 里的。"""
    keys = ("sampled_on", "n_value", "p_value", "k_value", "institution", "status")
    return command(expected_version=entry["version"], **{**{k: entry[k] for k in keys}, **values})


@pytest.fixture
def people(scene):  # noqa: F811
    s = scene
    standard_people(s)
    s.person("大屏", "SCREEN_VIEWER", phone=new_phone(), scopes=[("station", s.ids.east)])
    return SimpleNamespace(s=s, org=str(s.ids.org), field=make_field(s, name="示例地块1号"),
                           pond=s.ids.units["east"][0], boss=s.client("超管"))


def test_fill_change_disable_restore_with_history(people):
    p = people
    first = body(k_value="1000", institution="  ")
    made = data(p.boss.post(url(p.org, p.field), json=first))
    assert (made["version"], made["status"], made["unit_id"]) == (1, "ACTIVE", p.field)
    assert [made[k] for k in ("n_value", "p_value", "k_value", "institution")] == ["96", "18.5", "1000", None]
    assert made["history"][0]["before"] is None and made["created_by_name"]
    # 同一次提交重发：还是那一条
    assert data(p.boss.post(url(p.org, p.field), json=first)) == made
    target = url(p.org, p.field, made["entry_id"])
    changed = data(p.boss.patch(target, json=change(made, n_value="90", institution="示例检测中心")))
    # 拿着旧版本再改：409；内容没变：422
    assert error(p.boss.patch(target, json=change(made, n_value="80")), 409) == "VERSION_CONFLICT"
    same = p.boss.patch(target, json=change(changed))
    assert error(same, 422) == "VALIDATION_FAILED" and "内容没有变化" in same.text
    off = data(p.boss.patch(target, json=change(changed, status="INACTIVE")))
    on = data(p.boss.patch(target, json=change(off, status="ACTIVE")))
    assert (off["status"], on["status"], on["version"]) == ("INACTIVE", "ACTIVE", 4)
    assert [h["version"] for h in on["history"]] == [4, 3, 2, 1]
    second = on["history"][2]
    assert (second["before"]["n_value"], second["after"]["n_value"]) == ("96", "90")
    # 列表：采样日期新的在前
    newer = data(p.boss.post(url(p.org, p.field), json=body(sampled_on=ago(1))))
    listed = data(p.boss.get(url(p.org, p.field)))
    assert [i["entry_id"] for i in listed["items"]] == [newer["entry_id"], made["entry_id"]]
    assert listed["can_edit"] is True and listed["items"][1] == on


def test_invalid_content_is_refused(people):
    p = people
    for bad in (
        {"sampled_on": ago(-1)}, {"sampled_on": "1999-12-31"}, {"n_value": None, "p_value": None},
        {"n_value": "0"}, {"n_value": "-1"}, {"n_value": "10000.01"}, {"n_value": "1.234"},
        {"n_value": "NaN"}, {"n_value": "Infinity"}, {"n_value": "1e3"}, {"institution": "示" * 81},
    ):
        response = p.boss.post(url(p.org, p.field), json=body(**bad))
        assert error(response, 422) == "VALIDATION_FAILED", bad
    assert data(p.boss.get(url(p.org, p.field)))["items"] == []


def test_only_managed_active_fields(people):
    p = people
    assert p.boss.post(url(p.org, p.pond), json=body()).status_code == 422
    made = data(p.s.client("东平场长").post(url(p.org, p.field), json=body()))
    older = body(sampled_on=ago(9))
    assert data(p.s.client("platform").post(url(p.org, p.field), json=older))["version"] == 1
    target = url(p.org, p.field, made["entry_id"])
    # 西平场长（管不到东平）、养殖员（没有 lab.edit）、只看大屏的：都写不进去
    for name, status in (("西平场长", 404), ("东平养殖员", 403), ("大屏", 403)):
        client = p.s.client(name)
        assert client.post(url(p.org, p.field), json=body()).status_code == status, name
        assert client.patch(target, json=change(made, n_value="1")).status_code == status, name
    assert p.s.client("大屏").get(url(p.org, p.field)).status_code == 403
    assert p.s.client("西平场长").get(url(p.org, p.field)).status_code == 404
    readonly = data(p.s.client("东平养殖员").get(url(p.org, p.field)))
    assert len(readonly["items"]) == 2 and readonly["can_edit"] is False
    # 平台管理员不是公司成员，人员表里读不到名字：写成固定称呼，看得出是平台填的
    by_platform = readonly["items"][1]
    assert by_platform["created_by_name"] == by_platform["history"][0]["actor_name"] == "平台管理员"
    # 编号对不上地块：404
    other = make_field(p.s, name="示例地块2号")
    assert p.boss.patch(url(p.org, other, made["entry_id"]), json=change(made)).status_code == 404
    # 停用的地块：能看，不能再填
    with owner() as c:
        c.execute("UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (p.field,))
    assert data(p.boss.get(url(p.org, p.field)))["can_edit"] is False
    assert p.boss.post(url(p.org, p.field), json=body()).status_code == 422


def test_revoked_editor_cannot_replay(people):
    p = people
    manager, sent = p.s.client("东平场长"), body()
    data(manager.post(url(p.org, p.field), json=sent))
    with owner() as c:
        c.execute(
            "INSERT INTO farm.member_permission_overrides"
            "(organization_id,membership_id,permission_code,allowed,updated_by) "
            "VALUES(%s,%s,'lab.edit',false,%s)",
            (p.org, p.s.ids.members["东平场长"], p.s.ids.people["超管"]),
        )
    assert manager.post(url(p.org, p.field), json=sent).status_code == 403


def test_other_company_and_insurer_are_refused(ins):  # noqa: F811
    field = make_field(ins, name="示例地块1号")
    made = data(ins.farm.post(url(ins.org, field), json=body()))
    grant(ins, [field], ["PROFILE", "DOCUMENTS"])
    # 别家公司的超管
    outsider_org = uuid4()
    with owner() as c:
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
                  (outsider_org, "示例别家公司" + outsider_org.hex[:6]))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (outsider_org,))
    person = ins.s.person("示例外人", None, phone=new_phone())
    with owner() as c:
        member = c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status) "
            "VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY','ACTIVE') RETURNING membership_id",
            (outsider_org, person),
        ).fetchone()["membership_id"]
        c.execute(
            "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
            "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)", (outsider_org, person, member, person))
    outsider = TestClient(ins.app, headers={"Authorization": "Bearer " + _session(person, outsider_org)})
    for client in (outsider, ins.client):
        for org in (ins.org, outsider_org):
            assert client.get(url(org, field)).status_code in {401, 403, 404}
            assert client.post(url(org, field), json=body()).status_code in {401, 403, 404}
            assert client.patch(
                url(org, field, made["entry_id"]), json=change(made, n_value="1")
            ).status_code in {401, 403, 404}
    assert data(ins.farm.get(url(ins.org, field)))["items"] == [made]
