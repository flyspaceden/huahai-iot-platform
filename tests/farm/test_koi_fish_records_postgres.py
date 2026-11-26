"""锦鲤通道第 2 步（我的鱼）：换池、改状态、参赛记录、删除鱼档案。

前提：本地专用测试库已执行 next/044；夹具把演练公司临时改成锦鲤，结束改回水产养殖。
每条用例自己直接插入的鱼池 / 分组 / 成员在结束时清掉；鱼档案四张表按演练公司清空（不碰其他公司）。
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from koi_fixtures import koi_clients, koi_company, koi_unit, owner  # noqa: F401
from test_farm_postgres import I, clients, database  # noqa: F401
from test_koi_fish_postgres import FISH, OPTIONS, create, drop, listing, login, reason, wipe

from huahai_iot_farm.local_fixture import LOCAL_PROFILES

SHOWS = FISH.rsplit("/fish", 1)[0] + "/fish-shows"
TZ = ZoneInfo("Asia/Shanghai")


def today():
    return datetime.now(UTC).astimezone(TZ).date()


def insert_pond(c, name, group_id=None):
    unit_id = str(uuid4())
    c.execute(
        """INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name)
 VALUES(%s,%s,%s,%s,'POND',%s)""",
        (unit_id, I["organization_id"], I["station_id"], group_id or I["group_id"], name),
    )
    return unit_id


@pytest.fixture
def ponds(koi_company):
    """1 号 / 2 号锦鲤池（直接插入，用例结束删掉）。"""
    suffix = uuid4().hex[:6]
    wipe()
    with owner() as c:
        made = {
            "one": insert_pond(c, f"1号锦鲤池-{suffix}"),
            "two": insert_pond(c, f"2号锦鲤池-{suffix}"),
            "suffix": suffix,
        }
    extra = {"units": [], "users": [], "groups": []}
    made["extra"] = extra
    yield made
    with owner() as c:
        drop(
            c,
            users=extra["users"],
            units=[made["one"], made["two"], *extra["units"]],
            groups=extra["groups"],
        )


def post(client, path, expect=200, **body):
    response = client.post(path, json={"command_id": str(uuid4()), **body})
    assert response.status_code == expect, response.text
    return response


def staff(database, tmp_path, ponds):
    """新建一个全公司范围的员工（FARMER 职责默认：有“管理鱼档案”，没有“撤销照片”），用例结束删掉。"""
    user_id = str(uuid4())
    ponds["extra"]["users"].append(user_id)
    with owner() as c:
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'锦鲤测试员工')", (user_id,))
        c.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
 VALUES(%s,%s,'FARMER','ALL_COMPANY')""",
            (I["organization_id"], user_id),
        )
    return login(database, tmp_path, I["organization_id"], user_id)


def detail(client, fish_id):
    response = client.get(f"{FISH}/{fish_id}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def fish_in(client, ponds, code="K-012"):
    return create(client, ponds["one"], code=code)["data"]["fish_id"]


def test_move_updates_pond_and_logs_event(koi_clients, ponds):
    admin, s = koi_clients.admin, ponds["suffix"]
    fish_id = fish_in(admin, ponds)
    moved = post(admin, f"{FISH}/{fish_id}/moves", unit_id=ponds["two"], moved_on=str(today())).json()["data"]
    assert moved["unit_id"] == ponds["two"] and moved["version"] == 2
    data = detail(admin, fish_id)
    assert data["fish"]["unit_name"] == f"2号锦鲤池-{s}" and data["fish"]["version"] == 2
    [event] = data["events"]
    assert {k: event[k] for k in ("kind", "from_label", "to_label", "effective_date")} == {
        "kind": "MOVE",
        "from_label": f"1号锦鲤池-{s}",
        "to_label": f"2号锦鲤池-{s}",
        "effective_date": str(today()),
    }
    assert event["recorded_at"]


def test_move_rules(database, tmp_path, koi_clients, ponds):
    admin = koi_clients.admin
    fish_id = fish_in(admin, ponds)
    url = f"{FISH}/{fish_id}/moves"
    post(admin, url, 422, unit_id=ponds["one"], moved_on=str(today()))
    with owner() as c:
        stopped = insert_pond(c, "停用池-" + ponds["suffix"])
        ponds["extra"]["units"].append(stopped)
        c.execute("UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (stopped,))
        group_id = str(uuid4())
        c.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,%s)",
            (group_id, I["organization_id"], I["station_id"], "锦鲤换池分组-" + group_id[:6]),
        )
        ponds["extra"]["groups"].append(group_id)
        far = insert_pond(c, "别组池-" + ponds["suffix"], group_id)
        ponds["extra"]["units"].append(far)
        user_id = str(uuid4())
        ponds["extra"]["users"].append(user_id)
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'只管1号池的员工')", (user_id,))
        membership = c.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
 VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id""",
            (I["organization_id"], user_id),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,group_id,granted_by) VALUES(%s,%s,%s,%s)",
            (I["organization_id"], membership, I["group_id"], LOCAL_PROFILES["admin"]),
        )
    response = post(admin, url, 422, unit_id=stopped, moved_on=str(today()))
    assert "这个鱼池已停用" in response.text
    member = login(database, tmp_path, I["organization_id"], user_id)
    post(member, url, 404, unit_id=far, moved_on=str(today()))
    post(admin, url, 422, unit_id=ponds["two"], moved_on=str(today() + timedelta(days=1)))
    post(admin, f"{FISH}/{fish_id}/status", status="SOLD", status_date=str(today()))
    response = post(admin, url, 409, unit_id=ponds["two"], moved_on=str(today()))
    assert reason(response) == "KOI_FISH_NOT_KEEPING"
    assert detail(admin, fish_id)["fish"]["unit_id"] == ponds["one"]


def test_fish_in_deactivated_pond_still_listed_and_movable(koi_clients, ponds):
    admin = koi_clients.admin
    fish_id = fish_in(admin, ponds)
    with owner() as c:
        c.execute("UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (ponds["one"],))
    [row] = listing(admin)["items"]
    assert row["fish_id"] == fish_id and row["unit_active"] is False
    post(admin, f"{FISH}/{fish_id}/moves", unit_id=ponds["two"], moved_on=str(today()))
    [row] = listing(admin)["items"]
    assert row["unit_id"] == ponds["two"] and row["unit_active"] is True


def test_status_change_and_back(koi_clients, ponds):
    admin = koi_clients.admin
    fish_id = fish_in(admin, ponds)
    fish_in(admin, ponds, code="K-013")
    url = f"{FISH}/{fish_id}/status"
    post(admin, url, 422, status="SOLD")
    post(admin, url, 422, status="KEEPING", status_date=str(today()))
    post(admin, url, 422, status="SOLD", status_date=str(today() + timedelta(days=1)))
    sold = post(admin, url, status="SOLD", status_date=str(today())).json()["data"]
    assert sold["status"] == "SOLD" and sold["version"] == 2
    keeping = listing(admin)
    assert fish_id not in {i["fish_id"] for i in keeping["items"]}
    assert keeping["counts"] == {"keeping": 1, "total": 2}
    [gone] = listing(admin, "?status=GONE")["items"]
    assert gone["fish_id"] == fish_id and gone["status_label"] == "已出售" and gone["status_date"] == str(today())
    back = post(admin, url, status="KEEPING").json()["data"]
    assert back["status"] == "KEEPING" and back["version"] == 3
    data = detail(admin, fish_id)
    assert data["fish"]["status"] == "KEEPING" and data["fish"]["status_date"] is None
    assert [(e["kind"], e["from_label"], e["to_label"]) for e in data["events"]] == [
        ("STATUS", "已出售", "在养"),
        ("STATUS", "在养", "已出售"),
    ]


def test_show_add_and_void(database, tmp_path, koi_clients, ponds):
    admin, farmer = koi_clients.admin, staff(database, tmp_path, ponds)
    fish_id = fish_in(admin, ponds)
    show = {"show_name": "全日本总合锦鲤品评会", "show_year": 2026, "class_name": "55 部", "placing": "部门优胜"}
    show_id = post(admin, f"{FISH}/{fish_id}/shows", 201, **show).json()["data"]["show_id"]
    [row] = detail(admin, fish_id)["shows"]
    assert row == {"show_id": show_id, **show, "can_void": True}
    # 本人作废后消失；同一命令重放结果相同
    body = {"command_id": str(uuid4())}
    first = admin.post(f"{SHOWS}/{show_id}/voids", json=body)
    assert first.status_code == 200 and first.json()["data"]["voided"] is True
    again = admin.post(f"{SHOWS}/{show_id}/voids", json=body).json()["data"]
    assert again["voided"] is True and again["replayed"] is True
    assert detail(admin, fish_id)["shows"] == []
    # 场长录的：员工（没有撤销照片）看到 can_void=False、作废 403；场长能作废员工录的
    other = post(admin, f"{FISH}/{fish_id}/shows", 201, **{**show, "show_year": 2025}).json()["data"]["show_id"]
    assert detail(farmer, fish_id)["shows"][0]["can_void"] is False
    post(farmer, f"{SHOWS}/{other}/voids", 403)
    mine = post(farmer, f"{FISH}/{fish_id}/shows", 201, **{**show, "class_name": None}).json()["data"]["show_id"]
    post(admin, f"{SHOWS}/{mine}/voids")
    # 已出售的鱼也能加参赛记录；年份 / 名次校验
    post(admin, f"{FISH}/{fish_id}/status", status="SOLD", status_date=str(today()))
    post(admin, f"{FISH}/{fish_id}/shows", 201, **{**show, "show_year": 2024})
    assert [s["show_year"] for s in detail(admin, fish_id)["shows"]] == [2025, 2024]
    post(admin, f"{FISH}/{fish_id}/shows", 422, **{**show, "show_year": today().year + 1})
    post(admin, f"{FISH}/{fish_id}/shows", 422, **{**show, "placing": "  "})
    post(admin, f"{SHOWS}/{uuid4()}/voids", 404)


def test_staff_without_void_can_void_own_show(database, tmp_path, koi_clients, ponds):
    """按 FARMER 职责默认新建的员工（没有“撤销照片”）能作废自己录的参赛记录，看到 can_void=True。"""
    admin, farmer = koi_clients.admin, staff(database, tmp_path, ponds)
    fish_id = fish_in(admin, ponds)
    show = {"show_name": "地方品评会", "show_year": 2026, "class_name": None, "placing": "优胜"}
    mine = post(farmer, f"{FISH}/{fish_id}/shows", 201, **show).json()["data"]["show_id"]
    assert detail(farmer, fish_id)["shows"][0]["can_void"] is True
    assert post(farmer, f"{SHOWS}/{mine}/voids").json()["data"]["voided"] is True
    assert detail(admin, fish_id)["shows"] == []


def test_events_hide_out_of_scope_pool_names(database, tmp_path, koi_clients, ponds):
    """换池流水：只负责 1 号池所在分组的员工，看不到别组池的真实名字（显示“其他鱼池”）。"""
    admin, s = koi_clients.admin, ponds["suffix"]
    with owner() as c:
        group_id = str(uuid4())
        c.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,%s)",
            (group_id, I["organization_id"], I["station_id"], "锦鲤流水分组-" + group_id[:6]),
        )
        ponds["extra"]["groups"].append(group_id)
        far = insert_pond(c, "别组池-" + s, group_id)
        ponds["extra"]["units"].append(far)
        user_id = str(uuid4())
        ponds["extra"]["users"].append(user_id)
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'只管1号池的员工')", (user_id,))
        membership = c.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
 VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id""",
            (I["organization_id"], user_id),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,group_id,granted_by) VALUES(%s,%s,%s,%s)",
            (I["organization_id"], membership, I["group_id"], LOCAL_PROFILES["admin"]),
        )
    fish_id = create(admin, far, code="K-020")["data"]["fish_id"]
    post(admin, f"{FISH}/{fish_id}/moves", unit_id=ponds["one"], moved_on=str(today()))
    member = login(database, tmp_path, I["organization_id"], user_id)
    [event] = detail(member, fish_id)["events"]
    assert (event["from_label"], event["to_label"]) == ("其他鱼池", f"1号锦鲤池-{s}")
    [event] = detail(admin, fish_id)["events"]
    assert event["from_label"] == f"别组池-{s}"


def test_commands_idempotent(koi_clients, ponds):
    admin = koi_clients.admin
    fish_id = fish_in(admin, ponds)
    body = {"command_id": str(uuid4()), "unit_id": ponds["two"], "moved_on": str(today())}
    first = admin.post(f"{FISH}/{fish_id}/moves", json=body).json()["data"]
    again = admin.post(f"{FISH}/{fish_id}/moves", json=body)
    assert again.status_code == 200, again.text
    assert again.json()["data"]["version"] == first["version"] == 2 and again.json()["data"]["replayed"] is True
    assert len(detail(admin, fish_id)["events"]) == 1


def test_delete_fish(database, tmp_path, koi_clients, ponds):
    admin, farmer = koi_clients.admin, staff(database, tmp_path, ponds)
    fish_id = fish_in(admin, ponds)
    url = f"{FISH}/{fish_id}/deletion"
    post(farmer, url, 403, confirm_code="K-012")
    response = post(admin, url, 422, confirm_code="K-013")
    assert "编号不对，没有删除" in response.text
    body = {"command_id": str(uuid4()), "confirm_code": " k-012 "}
    first = admin.post(url, json=body)
    assert first.status_code == 200, first.text
    assert first.json()["data"]["deleted"] is True and first.json()["data"]["fish_id"] == fish_id
    again = admin.post(url, json=body).json()["data"]
    assert again["deleted"] is True and again["replayed"] is True
    data = listing(admin, "?status=ALL")
    assert data["items"] == [] and data["counts"] == {"keeping": 0, "total": 0}
    assert data["total"] == len(data["items"])
    assert admin.get(f"{FISH}/{fish_id}").status_code == 404
    assert koi_clients.admin.get(OPTIONS).status_code == 200
    # 已删除的鱼对所有写接口 404
    post(admin, f"{FISH}/{fish_id}/moves", 404, unit_id=ponds["two"], moved_on=str(today()))
    post(admin, f"{FISH}/{fish_id}/status", 404, status="SOLD", status_date=str(today()))
    post(admin, f"{FISH}/{fish_id}/shows", 404, show_name="品评会", show_year=2026, placing="优胜")
    post(admin, url, 404, confirm_code="K-012")
    # 编号可以重新用；库里原行还在（软删除）
    new_id = create(admin, ponds["one"], code="K-012")["data"]["fish_id"]
    assert new_id != fish_id
    with owner() as c:
        deleted_at, deleted_by, version = c.execute(
            "SELECT deleted_at,deleted_by,version FROM farm.koi_fish WHERE fish_id=%s", (fish_id,)
        ).fetchone()
    assert deleted_at is not None and str(deleted_by) == LOCAL_PROFILES["admin"] and version == 2
