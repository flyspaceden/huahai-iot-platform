"""锦鲤通道第 2 步（我的鱼）：鱼档案的选项、列表、建档、详情、改资料。

前提：本地专用测试库已执行 next/044；夹具把演练公司临时改成锦鲤，结束改回水产养殖。
每条用例前后清掉演练公司（本地农事演练公司）下的鱼档案测试数据，不碰其他公司（含“华海锦鲤场（本机预览）”）。
"""

from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from koi_fixtures import koi_clients, koi_company, koi_unit, owner  # noqa: F401
from test_farm_postgres import ORG_PATH, PREFIX, I, clients, command, database, post, unit  # noqa: F401

from huahai_iot_farm import create_farm_app
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.permissions import route_permission

FISH = ORG_PATH + "/koi/fish"
OPTIONS = ORG_PATH + "/koi/fish-options"
KOI_TABLES = ("koi_fish_photos", "koi_fish_shows", "koi_fish_events", "koi_fish")


def wipe():
    with owner() as c:
        for table in KOI_TABLES:
            c.execute(f"DELETE FROM farm.{table} WHERE organization_id=%s", (I["organization_id"],))


def _delete_history(c, sql, params):
    """命令回执、分组归属历史等只增不改（触发器拒删）：只在删这几行时临时跳过触发器，其余删除照常做外键检查。"""
    with c.transaction():
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(sql, params)


def drop(c, *, users=(), units=(), groups=()):
    """清掉用例自己直接插入的成员 / 鱼池 / 分组（先清鱼档案，再清依赖它们的登录会话、命令回执、范围）。"""
    for table in KOI_TABLES:
        c.execute(f"DELETE FROM farm.{table} WHERE organization_id=%s", (I["organization_id"],))
    for user_id in users:
        receipts = "SELECT receipt_id FROM farm.command_receipts WHERE actor_id=%s"
        _delete_history(c, f"DELETE FROM farm.command_records WHERE receipt_id IN ({receipts})", (user_id,))
        _delete_history(c, "DELETE FROM farm.command_receipts WHERE actor_id=%s", (user_id,))
        c.execute("DELETE FROM farm.app_sessions WHERE user_id=%s", (user_id,))
        memberships = "SELECT membership_id FROM farm.company_memberships WHERE user_id=%s"
        c.execute(f"DELETE FROM farm.member_scopes WHERE membership_id IN ({memberships})", (user_id,))
        c.execute("DELETE FROM farm.company_memberships WHERE user_id=%s", (user_id,))
        c.execute("DELETE FROM farm.business_users WHERE user_id=%s", (user_id,))
    for unit_id in units:
        _delete_history(c, "DELETE FROM farm.unit_group_history WHERE unit_id=%s", (unit_id,))
        c.execute("DELETE FROM farm.production_units WHERE unit_id=%s", (unit_id,))
    for group_id in groups:
        c.execute("DELETE FROM farm.management_groups WHERE group_id=%s", (group_id,))


@pytest.fixture
def fresh(koi_company):
    wipe()
    yield
    wipe()


def create(client, unit_id, status=201, **body):
    payload = {
        "command_id": str(uuid4()),
        "code": "K-" + uuid4().hex[:6],
        "variety": "KOHAKU",
        "unit_id": str(unit_id),
        **body,
    }
    response = client.post(FISH, json=payload)
    assert response.status_code == status, response.text
    return response.json()


def listing(client, query=""):
    response = client.get(FISH + query)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def profile_body(**body):
    return {
        "command_id": str(uuid4()),
        "code": "K-012",
        "variety": "KOHAKU",
        "birth_year": None,
        "sex": None,
        "origin": None,
        "breeder": None,
        "note": None,
        **body,
    }


def login(database, tmp_path, organization_id, user_id):
    app = create_farm_app(
        database, private_storage_root=tmp_path, local_test_mode=True, local_profiles={"member": user_id}
    )
    client = TestClient(app)
    token = client.post(PREFIX + "/auth/local-session", json={"profile": "member"}).json()["data"][
        "access_token"
    ]
    client.headers["Authorization"] = "Bearer " + token
    token = client.post(PREFIX + "/auth/company-context", json={"organization_id": organization_id}).json()[
        "data"
    ]["access_token"]
    client.headers["Authorization"] = "Bearer " + token
    return client


def reason(response):
    return response.json()["error"]["reason_code"]


def test_aquaculture_gets_koi_only(clients):
    farmer, missing = clients["farmer"], str(uuid4())
    responses = [
        farmer.get(OPTIONS),
        farmer.get(FISH),
        farmer.post(
            FISH, json={"command_id": str(uuid4()), "code": "K-1", "variety": "KOHAKU", "unit_id": missing}
        ),
        farmer.get(f"{FISH}/{missing}"),
        farmer.post(f"{FISH}/{missing}/profile", json=profile_body(expected_version=1)),
    ]
    for response in responses:
        assert response.status_code == 409, response.text
        assert reason(response) == "KOI_ONLY"


def test_create_then_list_and_detail(koi_clients, koi_unit, fresh):
    created = create(koi_clients.admin, koi_unit, code="K-012", birth_year=2025, sex="FEMALE")["data"]
    assert created["version"] == 1 and created["replayed"] is False
    data = listing(koi_clients.admin)
    assert data["counts"] == {"keeping": 1, "total": 1} and data["truncated"] is False
    assert data["can_manage"] is True
    [row] = data["items"]
    assert row["fish_id"] == created["fish_id"] and row["code"] == "K-012"
    assert row["variety"] == "KOHAKU" and row["variety_label"] == "紅白"
    assert row["birth_year"] == 2025 and row["sex"] == "FEMALE"
    assert (
        row["unit_id"] == koi_unit and row["unit_name"].startswith("测试塘-") and row["unit_active"] is True
    )
    assert row["status"] == "KEEPING" and row["status_label"] == "在养" and row["status_date"] is None
    assert row["photo_count"] == 0 and row["latest_length_cm"] is None and row["cover"] is None
    detail = koi_clients.admin.get(f"{FISH}/{created['fish_id']}")
    assert detail.status_code == 200, detail.text
    detail = detail.json()["data"]
    assert detail["fish"]["version"] == 1 and detail["fish"]["code"] == "K-012"
    assert detail["fish"]["origin"] is None and detail["fish"]["breeder"] is None
    assert detail["photos"] == [] and detail["shows"] == [] and detail["events"] == []
    # 场长有“撤销照片”，能删（只看成员不能删，见 test_observer_reads_but_cannot_write）
    assert detail["can_manage"] is True and detail["can_delete"] is True
    # 离场筛选里没有在养的鱼
    assert listing(koi_clients.admin, "?status=GONE")["items"] == []
    assert len(listing(koi_clients.admin, "?status=ALL")["items"]) == 1
    assert koi_clients.admin.get(FISH + "?status=NOPE").status_code == 422


def test_options(koi_clients, koi_unit, fresh):
    data = koi_clients.admin.get(OPTIONS)
    assert data.status_code == 200, data.text
    data = data.json()["data"]
    assert [v["code"] for v in data["varieties"]][:3] == ["KOHAKU", "SANKE", "SHOWA"]
    assert data["varieties"][-1] == {"code": "OTHER", "label": "其他"} and len(data["varieties"]) == 17
    assert {s["code"] for s in data["statuses"]} == {"KEEPING", "SOLD", "CULLED", "DEAD"}
    assert data["sexes"] == [{"code": "MALE", "label": "雄"}, {"code": "FEMALE", "label": "雌"}]
    assert data["origins"] == [{"code": "SELF_BRED", "label": "自繁"}, {"code": "PURCHASED", "label": "购入"}]
    assert koi_unit in {p["unit_id"] for p in data["pools"]} and data["can_manage"] is True
    assert koi_clients.viewer.get(OPTIONS).json()["data"]["can_manage"] is False


def test_create_is_idempotent(koi_clients, koi_unit, fresh):
    body = {"command_id": str(uuid4()), "code": "K-500", "variety": "SANKE", "unit_id": koi_unit}
    first = koi_clients.admin.post(FISH, json=body).json()["data"]
    again = koi_clients.admin.post(FISH, json=body)
    assert again.status_code == 201, again.text
    assert again.json()["data"]["fish_id"] == first["fish_id"] and again.json()["data"]["replayed"] is True
    assert [i["fish_id"] for i in listing(koi_clients.admin)["items"]] == [first["fish_id"]]


def test_duplicate_code_rejected(koi_clients, koi_unit, fresh):
    create(koi_clients.admin, koi_unit, code="K-012")
    for code in (" K-012 ", "k-012"):
        response = koi_clients.admin.post(
            FISH, json={"command_id": str(uuid4()), "code": code, "variety": "KOHAKU", "unit_id": koi_unit}
        )
        assert response.status_code == 409, response.text
        assert reason(response) == "KOI_FISH_CODE_TAKEN"
    # 存下来的是去掉首尾空格后的原样写法（大小写不变）
    create(koi_clients.admin, koi_unit, code="　 Kx-77 ")
    codes = {i["code"] for i in listing(koi_clients.admin)["items"]}
    assert codes == {"K-012", "Kx-77"}


def test_validation(koi_clients, koi_unit, fresh):
    next_year = datetime.now(ZoneInfo("Asia/Shanghai")).year + 1
    for body in (
        {"variety": "GOLDFISH"},
        {"birth_year": 1979},
        {"birth_year": next_year},
        {"code": "K" * 33},
        {"code": "   "},
        {"sex": "UNKNOWN"},
        {"breeder": "繁" * 61},
    ):
        response = koi_clients.admin.post(
            FISH,
            json={
                "command_id": str(uuid4()),
                "code": "K-9",
                "variety": "KOHAKU",
                "unit_id": koi_unit,
                **body,
            },
        )
        assert response.status_code == 422, (body, response.text)
    # 不是鱼池（塘）的生产单元、已停用的鱼池：422；不存在的：404
    coop = post(
        koi_clients.admin,
        "/units",
        command(group_id=I["group_id"], unit_type="COOP", name="测试舍-" + uuid4().hex[:6]),
    )
    stopped = unit({"admin": koi_clients.admin})
    with owner() as c:
        c.execute("UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (stopped,))
    create(koi_clients.admin, coop["unit_id"], status=422)
    create(koi_clients.admin, stopped, status=422)
    create(koi_clients.admin, str(uuid4()), status=404)
    assert listing(koi_clients.admin)["items"] == []
    # 停用的鱼池不出现在选项里
    pools = {p["unit_id"] for p in koi_clients.admin.get(OPTIONS).json()["data"]["pools"]}
    assert stopped not in pools and coop["unit_id"] not in pools


def test_update_profile_version_conflict(koi_clients, koi_unit, fresh):
    fish_id = create(koi_clients.admin, koi_unit, code="K-012")["data"]["fish_id"]
    url = f"{FISH}/{fish_id}/profile"
    stale = koi_clients.admin.post(url, json=profile_body(expected_version=2, code="K-013"))
    assert stale.status_code == 409 and reason(stale) == "VERSION_CONFLICT"
    ok = koi_clients.admin.post(
        url,
        json=profile_body(
            expected_version=1,
            code=" K-013 ",
            variety="SHOWA",
            birth_year=2024,
            sex="MALE",
            origin="PURCHASED",
            breeder=" 阪井 ",
            note="",
        ),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["version"] == 2
    fish = koi_clients.admin.get(f"{FISH}/{fish_id}").json()["data"]["fish"]
    assert (fish["code"], fish["variety"], fish["variety_label"], fish["birth_year"]) == (
        "K-013",
        "SHOWA",
        "昭和三色",
        2024,
    )
    assert (fish["sex"], fish["origin"], fish["breeder"], fish["note"], fish["version"]) == (
        "MALE",
        "PURCHASED",
        "阪井",
        None,
        2,
    )
    # 改编号撞上别的鱼 → 409；改资料要“管理鱼档案”
    create(koi_clients.admin, koi_unit, code="K-900")
    taken = koi_clients.admin.post(url, json=profile_body(expected_version=2, code="k-900"))
    assert taken.status_code == 409 and reason(taken) == "KOI_FISH_CODE_TAKEN"
    assert koi_clients.viewer.post(url, json=profile_body(expected_version=2)).status_code == 403


def test_scope_hides_other_pond_fish(database, tmp_path, koi_clients, koi_unit, fresh):
    """只负责 1 号池所在分组的员工：看不到 2 号池（另一分组）的鱼，选项里也没有 2 号池。"""
    group_id, pond2, user_id = str(uuid4()), str(uuid4()), str(uuid4())
    with owner() as c:
        c.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,%s)",
            (group_id, I["organization_id"], I["station_id"], "锦鲤测试分组-" + group_id[:6]),
        )
        c.execute(
            """INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name)
 VALUES(%s,%s,%s,%s,'POND',%s)""",
            (pond2, I["organization_id"], I["station_id"], group_id, "2号池-" + pond2[:6]),
        )
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'只管1号池的员工')", (user_id,)
        )
        membership = c.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
 VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id""",
            (I["organization_id"], user_id),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,group_id,granted_by) VALUES(%s,%s,%s,%s)",
            (I["organization_id"], membership, I["group_id"], LOCAL_PROFILES["admin"]),
        )
    try:
        _scope_checks(database, tmp_path, koi_clients, koi_unit, pond2, user_id)
    finally:
        with owner() as c:
            drop(c, users=[user_id], units=[pond2], groups=[group_id])


def _scope_checks(database, tmp_path, koi_clients, koi_unit, pond2, user_id):
    mine = create(koi_clients.admin, koi_unit, code="K-1")["data"]["fish_id"]
    theirs = create(koi_clients.admin, pond2, code="K-2")["data"]["fish_id"]
    member = login(database, tmp_path, I["organization_id"], user_id)
    data = listing(member)
    assert [i["fish_id"] for i in data["items"]] == [mine]
    assert data["counts"] == {"keeping": 1, "total": 1}
    assert member.get(f"{FISH}/{theirs}").status_code == 404
    assert member.post(f"{FISH}/{theirs}/profile", json=profile_body(expected_version=1)).status_code == 404
    assert member.get(f"{FISH}/{mine}").status_code == 200
    pools = {p["unit_id"] for p in member.get(OPTIONS).json()["data"]["pools"]}
    assert koi_unit in pools and pond2 not in pools
    # 往范围外的鱼池建档 → 404
    create(member, pond2, status=404)
    # 按鱼池筛选
    assert [i["fish_id"] for i in listing(koi_clients.admin, f"?status=ALL&unit_id={pond2}")["items"]] == [
        theirs
    ]
    assert koi_clients.admin.get(FISH + "?unit_id=not-a-uuid").status_code == 422


def test_observer_reads_but_cannot_write(koi_clients, koi_unit, fresh):
    fish_id = create(koi_clients.admin, koi_unit)["data"]["fish_id"]
    data = listing(koi_clients.viewer)
    assert [i["fish_id"] for i in data["items"]] == [fish_id] and data["can_manage"] is False
    detail = koi_clients.viewer.get(f"{FISH}/{fish_id}").json()["data"]
    assert detail["can_manage"] is False and detail["can_delete"] is False
    create(koi_clients.viewer, koi_unit, status=403)


def test_other_company_isolated(database, tmp_path, koi_clients, koi_unit, fresh):
    fish_id = create(koi_clients.admin, koi_unit)["data"]["fish_id"]
    other, user_id = I["other_organization_id"], str(uuid4())
    with owner() as c:
        c.execute("UPDATE iot.organizations SET business_type='KOI' WHERE organization_id=%s", (other,))
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'别家锦鲤场长')", (user_id,)
        )
        c.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
 VALUES(%s,%s,'MANAGER','ALL_COMPANY')""",
            (other, user_id),
        )
    try:
        manager = login(database, tmp_path, other, user_id)
        other_fish = f"{PREFIX}/organizations/{other}/koi/fish"
        assert manager.get(f"{other_fish}/{fish_id}").status_code == 404
        assert fish_id not in {
            i["fish_id"] for i in manager.get(other_fish + "?status=ALL").json()["data"]["items"]
        }
    finally:
        with owner() as c:
            c.execute(
                "UPDATE iot.organizations SET business_type='AQUACULTURE' WHERE organization_id=%s", (other,)
            )
            drop(c, users=[user_id])


def test_list_natural_order_and_search(koi_clients, koi_unit, fresh):
    for code in ("K-2", "K-10", "K-1"):
        create(koi_clients.admin, koi_unit, code=code)
    assert [i["code"] for i in listing(koi_clients.admin)["items"]] == ["K-1", "K-2", "K-10"]
    assert [i["code"] for i in listing(koi_clients.admin, "?q=k-1")["items"]] == ["K-1", "K-10"]
    assert listing(koi_clients.admin, "?q=k-1")["counts"] == {"keeping": 3, "total": 3}


def test_route_permission_fish_reads_use_photos_read():
    base = "/api/iot/farm/v1/organizations/" + I["organization_id"]
    fish_id = str(uuid4())
    assert route_permission(base + "/koi/fish", "GET") == "photos.read"
    assert route_permission(base + "/koi/fish-options", "GET") == "photos.read"
    assert route_permission(f"{base}/koi/fish/{fish_id}", "GET") == "photos.read"
    for path in (
        "/koi/fish",
        f"/koi/fish/{fish_id}/profile",
        f"/koi/fish-photos/{fish_id}/voids",
        f"/koi/fish-shows/{fish_id}/voids",
    ):
        assert route_permission(base + path, "POST") is None
    # 原有锦鲤接口不变
    assert route_permission(base + "/koi/pools", "GET") == "iot.telemetry.read"
    assert route_permission(f"{base}/units/{fish_id}/koi/board", "GET") == "iot.telemetry.read"
    assert route_permission(base + "/koi/manual-readings/x/voids", "POST") is None
