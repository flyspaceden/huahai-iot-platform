"""二期 Task 3：地块档案（作物、土壤质地、田间持水量）与作物下拉（公司接口）。
作物清单在平台的 farm.crops（补充文档 B'）。前提：本地专用测试库（farm-at-080 + 081/082）。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from field_scene import make_field
from people_scene import PREFIX, data, error, new_phone, owner
from people_scene import scene as base_scene  # noqa: F401


@pytest.fixture
def scene(base_scene):  # noqa: F811
    s = base_scene
    s.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    s.person("东平养殖员", "FARMER", phone=new_phone(), scopes=[("station", s.ids.east)])
    return SimpleNamespace(
        s=s, ids=s.ids, owner=s.client("超管"), worker=s.client("东平养殖员"),
        org=str(s.ids.org), pond=s.ids.units["east"][0], station=s.ids.east,
    )


@pytest.fixture
def extra_crop():
    """临时在全平台作物表里加作物（名字唯一），用完删掉（引用它的测试地块档案先删；修改记录只追加，留着）。"""
    made = []

    def make(status="ACTIVE", sort_order=100):
        with owner() as c:
            row = c.execute(
                "INSERT INTO farm.crops(name,status,sort_order) VALUES(%s,%s,%s) RETURNING crop_code,name",
                ("测试作物" + uuid4().hex[:8], status, sort_order),
            ).fetchone()
        made.append(row["crop_code"])
        return row

    yield make
    with owner() as c:
        for code in made:
            c.execute("DELETE FROM farm.field_profiles WHERE crop_code=%s", (code,))
            c.execute("DELETE FROM farm.crops WHERE crop_code=%s", (code,))


def url(scene, unit):
    return f"{PREFIX}/organizations/{scene.org}/units/{unit}/field-profile"


def body(**values):
    return {"client_command_id": str(uuid4()), "expected_version": 0, "crop_code": "lychee", **values}


def test_save_and_read_a_field_profile(scene):
    field = make_field(scene)
    assert data(scene.owner.get(url(scene, field))) == {
        "unit_id": field, "crop_code": None, "crop_name": None, "crop_status": None,
        "soil_texture": None, "field_capacity_pct": None, "version": 0,
    }
    first = body(soil_texture="LOAM", field_capacity_pct="32.5")
    saved = data(scene.owner.put(url(scene, field), json=first))
    assert saved == {
        "unit_id": field, "crop_code": "lychee", "crop_name": "荔枝", "crop_status": "ACTIVE",
        "soil_texture": "LOAM", "field_capacity_pct": "32.50", "version": 1,
    }
    assert data(scene.owner.get(url(scene, field))) == saved
    # 同一命令重放：结果不变、不再写一版
    assert data(scene.owner.put(url(scene, field), json=first))["version"] == 1
    # 版本旧了
    assert error(scene.owner.put(url(scene, field), json=body(crop_code="longan")), 409) == "VERSION_CONFLICT"
    # 可选项清空（后台空白发 null）
    cleared = data(scene.owner.put(url(scene, field), json=body(
        expected_version=1, crop_code="longan", soil_texture=None, field_capacity_pct=None)))
    got = (cleared["crop_name"], cleared["soil_texture"], cleared["field_capacity_pct"], cleared["version"])
    assert got == ("龙眼", None, None, 2)
    with owner() as c:
        events = c.execute(
            "SELECT version,before_value,after_value FROM farm.field_profile_events "
            "WHERE unit_id=%s ORDER BY version",
            (field,),
        ).fetchall()
    assert [e["version"] for e in events] == [1, 2]
    assert events[0]["before_value"] is None
    first_after, second = events[0]["after_value"], events[1]
    assert (first_after["crop_code"], first_after["crop_name"]) == ("lychee", "荔枝")
    assert (second["before_value"]["crop_name"], second["after_value"]["crop_name"]) == ("荔枝", "龙眼")


def test_crop_must_exist_and_be_active_unless_already_chosen(scene, extra_crop):
    field = make_field(scene)
    response = scene.owner.put(url(scene, field), json=body(crop_code="no_such_crop"))
    assert error(response, 422) == "VALIDATION_FAILED" and "没有这个作物" in response.text
    disabled = extra_crop(status="DISABLED")
    response = scene.owner.put(url(scene, field), json=body(crop_code=disabled["crop_code"]))
    assert error(response, 422) == "VALIDATION_FAILED" and "这个作物已停用" in response.text
    # 已经选了它的地块不受停用影响：照样能保存（改土壤质地）
    kept = make_field(scene, name="停用作物地块", crop=disabled["crop_code"])
    saved = data(scene.owner.put(url(scene, kept), json=body(
        expected_version=1, crop_code=disabled["crop_code"], soil_texture="CLAY")))
    assert (saved["crop_name"], saved["crop_status"], saved["version"]) == (disabled["name"], "DISABLED", 2)


def test_crop_options_list_only_active_crops_in_order(scene, extra_crop):
    middle = extra_crop(sort_order=15)
    hidden = extra_crop(status="DISABLED", sort_order=1)
    items = data(scene.worker.get(f"{PREFIX}/organizations/{scene.org}/crops"))["items"]
    codes = [i["code"] for i in items]
    assert hidden["crop_code"] not in codes
    assert {"code": "lychee", "name": "荔枝"} in items
    expected = ["lychee", middle["crop_code"], "longan", "cherry_tomato", "agarwood"]
    assert [c for c in codes if c in expected] == expected


def test_only_fields_and_only_with_permission(scene):
    assert error(scene.owner.put(url(scene, scene.pond), json=body()), 422) == "VALIDATION_FAILED"
    assert error(scene.owner.get(url(scene, scene.pond)), 422) == "VALIDATION_FAILED"
    field = make_field(scene)
    assert scene.worker.get(url(scene, field)).status_code == 200
    assert scene.worker.put(url(scene, field), json=body()).status_code == 403
    west = make_field(scene, name="西平地块", station=scene.ids.west)
    assert scene.worker.get(url(scene, west)).status_code == 404


def test_admin_web_creates_and_edits_fields_through_unit_routes(scene):
    units = f"{PREFIX}/organizations/{scene.org}/units"
    with owner() as c:
        group = c.execute(
            "SELECT group_id FROM farm.management_groups WHERE station_id=%s", (scene.station,)
        ).fetchone()["group_id"]
    created = data(scene.owner.post(units, json={
        "client_command_id": str(uuid4()), "group_id": str(group), "unit_type": "FIELD", "name": "新地块",
        "area_value": "3.5", "area_unit": "亩"}), 201)
    assert (created["unit_type"], created["code"]) == ("FIELD", None)
    unit = created["unit_id"]
    renamed = data(scene.owner.patch(f"{units}/{unit}", json={
        "client_command_id": str(uuid4()), "expected_version": created["version"], "name": "新地块二"}))
    assert (renamed["unit_id"], renamed["name"]) == (unit, "新地块二")
    resized = data(scene.owner.patch(f"{units}/{unit}", json={
        "client_command_id": str(uuid4()), "expected_version": renamed["version"],
        "area_value": "4", "area_unit": "亩", "reason": "重新丈量"}))
    assert (resized["area_value"], resized["area_unit"]) == ("4.000", "亩")
    assert error(scene.owner.patch(f"{units}/{unit}", json={
        "client_command_id": str(uuid4()), "expected_version": resized["version"],
        "code": "9", "reason": "地块没有编号"}), 422) == "VALIDATION_FAILED"
    stopped = data(scene.owner.patch(f"{units}/{unit}", json={
        "client_command_id": str(uuid4()), "expected_version": resized["version"], "status": "INACTIVE"}))
    assert stopped["status"] == "INACTIVE"
