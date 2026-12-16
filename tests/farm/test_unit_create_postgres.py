"""建塘、建地块：不用先有组，没给组时自动归组；地块的作物和土壤资料在同一个命令里一起存。
前提：本机专用测试库。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from people_scene import PREFIX, command, data, error, new_phone, owner
from people_scene import scene as base_scene  # noqa: F401
from psycopg.types.json import Jsonb

from huahai_iot_farm.repository import digest


@pytest.fixture
def scene(base_scene):  # noqa: F811
    s = base_scene
    s.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    s.person("养殖员", "FARMER", phone=new_phone(), scope_mode="ALL_COMPANY")
    s.person("建塘员", "FARMER", phone=new_phone(), scope_mode="ALL_COMPANY")
    allow_unit_create(s, "建塘员")
    return SimpleNamespace(
        s=s, ids=s.ids, org=s.ids.org, owner=s.client("超管"),
        worker=s.client("养殖员"), unit_editor=s.client("建塘员"),
    )


def allow_unit_create(s, name):
    """只给“建和改塘”里的新建，不给“建和改管理组”。"""
    with owner() as c:
        c.execute(
            "INSERT INTO farm.member_permission_overrides"
            "(organization_id,membership_id,permission_code,allowed,updated_by) "
            "VALUES(%s,%s,'structure.unit.create',true,%s)",
            (s.ids.org, s.ids.members[name], s.ids.people[name]),
        )


def empty_base(scene, org=None):
    station = uuid4()
    with owner() as c:
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'新基地','MIXED')",
            (station, org or scene.org, "UC-" + station.hex[:12]),
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
    return str(station)


def base_with_groups(scene, count):
    """count 个在用的组，另加一个停用的组（停用的不参与自动归组）。"""
    base = empty_base(scene)
    with owner() as c:
        for n in range(count + 1):
            c.execute(
                "INSERT INTO farm.management_groups(organization_id,station_id,name,status,sort_order) "
                "VALUES(%s,%s,%s,%s,%s)",
                (scene.org, base, f"{n + 1}组", "ACTIVE" if n < count else "INACTIVE", n),
            )
    return base


def group_rows(base):
    with owner() as c:
        return c.execute(
            "SELECT * FROM farm.management_groups WHERE station_id=%s AND status='ACTIVE' "
            "ORDER BY sort_order",
            (base,),
        ).fetchall()


def groups(base):
    return [str(row["group_id"]) for row in group_rows(base)]


def unit_names(base):
    with owner() as c:
        rows = c.execute(
            "SELECT name FROM farm.production_units WHERE station_id=%s ORDER BY created_at", (base,)
        ).fetchall()
    return [row["name"] for row in rows]


def post_unit(client, scene, **values):
    values.setdefault("name", f"{values.get('code')}号塘")
    return client.post(f"{PREFIX}/organizations/{scene.org}/units", json=command(**values))


def test_first_pond_makes_one_default_group_even_when_two_people_create(scene):
    base = empty_base(scene)
    ready = Barrier(2)

    def create(client, code):
        ready.wait()
        return post_unit(client, scene, station_id=base, code=code)

    with ThreadPoolExecutor(2) as pool:
        made = list(pool.map(create, [scene.owner, scene.unit_editor], ["1", "2"]))
    assert [r.status_code for r in made] == [201, 201], [r.text for r in made]
    (group,) = group_rows(base)
    assert group["name"] == "默认分组"
    assert str(group["created_by"]) in {scene.ids.people["超管"], scene.ids.people["建塘员"]}
    assert {data(r, 201)["group_id"] for r in made} == {str(group["group_id"])}


def test_unit_create_group_rules(scene):
    one, two = base_with_groups(scene, 1), base_with_groups(scene, 2)
    assert data(post_unit(scene.owner, scene, station_id=one, code="1"), 201)["group_id"] == groups(one)[0]
    unchosen = post_unit(scene.owner, scene, station_id=two, code="1")
    assert error(unchosen, 422) == "GROUP_REQUIRED"
    assert "这个基地有几个分组，请选一个" in unchosen.text
    chosen = data(post_unit(scene.owner, scene, group_id=groups(two)[1], code="1"), 201)
    assert (chosen["group_id"], chosen["station_id"]) == (groups(two)[1], two)
    # 两个都给时组必须属于该基地；一个都不给不行
    both = post_unit(scene.owner, scene, station_id=two, group_id=groups(two)[0], code="2")
    assert data(both, 201)["group_id"] == groups(two)[0]
    mismatch = post_unit(scene.owner, scene, station_id=one, group_id=groups(two)[0], code="2")
    assert error(mismatch, 422) == "VALIDATION_FAILED"
    assert post_unit(scene.owner, scene, code="2").status_code == 422


def test_field_with_crop_is_saved_together_or_not_at_all(scene):
    base = empty_base(scene)
    ok = data(post_unit(
        scene.owner, scene, station_id=base, unit_type="FIELD", name="一号地", crop_code="lychee",
        soil_texture="LOAM", field_capacity_pct="32.5"), 201)
    profile = ok["field_profile"]
    keys = ("crop_code", "soil_texture", "field_capacity_pct", "version")
    assert [profile[key] for key in keys] == ["lychee", "LOAM", "32.50", 1]
    url = f"{PREFIX}/organizations/{scene.org}/units/{ok['unit_id']}/field-profile"
    assert data(scene.owner.get(url)) == profile

    failed_base = empty_base(scene)
    for target in (base, failed_base):
        bad = post_unit(
            scene.owner, scene, station_id=target, unit_type="FIELD", name="二号地", crop_code="没有")
        assert error(bad, 422) == "VALIDATION_FAILED"
    assert unit_names(base) == ["一号地"]
    assert (unit_names(failed_base), groups(failed_base)) == ([], [])  # 自动建的组也一起退回

    # 没带作物时没有档案；有土壤资料必须有作物；塘不能带作物
    plain = data(post_unit(scene.owner, scene, station_id=base, unit_type="FIELD", name="三号地"), 201)
    assert "field_profile" not in plain
    for values in (
        {"unit_type": "FIELD", "soil_texture": "LOAM"},
        {"unit_type": "POND", "crop_code": "lychee"},
    ):
        assert post_unit(scene.owner, scene, station_id=base, name="四号", **values).status_code == 422


def test_permission_and_scope(scene):
    # 有“建和改塘”、没有“建和改管理组”的人也能在空基地建塘
    assert post_unit(scene.unit_editor, scene, station_id=empty_base(scene), code="1").status_code == 201
    base = base_with_groups(scene, 1)
    assert post_unit(scene.worker, scene, station_id=base, code="9").status_code == 403
    other = uuid4()
    with owner() as c:
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
                  (other, "乙水产公司" + other.hex[:6]))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (other,))
    foreign = empty_base(scene, org=other)
    assert post_unit(scene.owner, scene, station_id=foreign, code="9").status_code == 404
    # 只分到一个组的人：带自己的组照旧能建，只给基地时看不到这个基地
    scene.s.person("组员", "FARMER", phone=new_phone(), scopes=[("group", groups(base)[0])])
    allow_unit_create(scene.s, "组员")
    member = scene.s.client("组员")
    assert post_unit(member, scene, group_id=groups(base)[0], code="1").status_code == 201
    assert post_unit(member, scene, station_id=base, code="2").status_code == 404


def test_command_sent_before_upgrade_still_replays(scene):
    base = base_with_groups(scene, 1)
    body = command(group_id=groups(base)[0], name="老塘", unit_type="POND", code="7",
                   area_value="5", area_unit="亩")
    old_unit = str(uuid4())
    with owner() as c:
        c.execute(
            "INSERT INTO farm.command_receipts(receipt_id,scope_kind,organization_id,actor_id,"
            "client_command_id,route_key,payload_hash,response) "
            "VALUES(%s,'COMPANY',%s,%s,%s,'create:units',%s,%s)",
            (uuid4(), scene.org, scene.ids.people["超管"], body["client_command_id"],
             digest({"route": "create:units", "payload": body}),
             Jsonb({"unit_id": old_unit, "replayed": False})),
        )
    replay = data(scene.owner.post(f"{PREFIX}/organizations/{scene.org}/units", json=body), 201)
    assert replay["replayed"] is True and replay["unit_id"] == old_unit
    assert unit_names(base) == []
