"""锦鲤通道第 5 步：手工填数（KH / GH / 余氯 / 氨氮 / 亚硝酸盐 / 硝酸盐）。

前提：本地专用测试库已执行 next/041；夹具把演练公司临时改成锦鲤，结束改回水产养殖。
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from koi_fixtures import koi_clients, koi_company, koi_unit, owner, set_business_type  # noqa: F401
from test_farm_postgres import ORG_PATH, I, clients, database, unit  # noqa: F401

from huahai_iot_farm import koi_manual
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository

CHLORINE_WARNING = "检出余氯，对锦鲤有毒：请立即停止进水并除氯。"


def now_iso(**delta):
    return (datetime.now(UTC) + timedelta(**delta)).isoformat()


def url(unit_id):
    return f"{ORG_PATH}/units/{unit_id}/koi/manual-readings"


def submit(client, unit_id, **body):
    return client.post(url(unit_id), json={"command_id": str(uuid4()), "measured_at": now_iso(), **body})


def listing(client, unit_id, query=""):
    response = client.get(url(unit_id) + query)
    assert response.status_code == 200, response.text
    return response.json()["data"]["items"]


def void(client, reading_id, command_id=None):
    return client.post(
        f"{ORG_PATH}/koi/manual-readings/{reading_id}/voids", json={"command_id": command_id or str(uuid4())}
    )


def in_tx(database, actor, callback):
    """以某个成员身份在演练公司里跑一个只读事务（直接调 koi_manual 的共享函数）。"""
    return PostgresFarmRepository(database).run(actor, I["organization_id"], callback)


def test_submit_and_read(koi_clients, koi_unit):
    r = submit(koi_clients.farmer, koi_unit, indicator="kh", value=120)
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["level"] == "GREAT" and data["warning"] is None
    assert data["indicator"] == "kh" and data["value"] == 120
    items = listing(koi_clients.farmer, koi_unit, "?indicator=kh")
    assert items[0]["reading_id"] == data["reading_id"]
    assert items[0]["value"] == 120 and items[0]["voided"] is False and items[0]["level"] == "GREAT"
    assert items[0]["recorded_by_name"] == "现场员工"
    # 只看的人能看列表
    assert listing(koi_clients.viewer, koi_unit)[0]["reading_id"] == data["reading_id"]


def test_numbered_pages_and_dates(koi_clients, koi_unit):
    for days in (3, 2, 1):
        assert submit(koi_clients.farmer, koi_unit, indicator="gh", value=days, measured_at=now_iso(days=-days)
                      ).status_code == 201

    def page(query):
        response = koi_clients.farmer.get(url(koi_unit) + "?indicator=gh" + query)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    assert "total" not in page("&limit=2")
    first, rest = page("&limit=2&offset=0"), page("&limit=2&offset=2")
    assert first["total"] == rest["total"] == 3
    assert [r["value"] for r in first["items"] + rest["items"]] == [1, 2, 3]
    assert page("&offset=0&date_to=2020-01-01")["total"] == 0


def test_chlorine_warning(koi_clients, koi_unit):
    data = submit(koi_clients.farmer, koi_unit, indicator="chlorine", value=0.1).json()["data"]
    assert data["level"] == "DANGER" and data["warning"] == CHLORINE_WARNING
    zero = submit(koi_clients.farmer, koi_unit, indicator="chlorine", value=0).json()["data"]
    assert zero["level"] == "GREAT" and zero["warning"] is None


@pytest.mark.parametrize(
    "body",
    [
        {"indicator": "kh", "value": 12000},  # 超出合理范围
        {"indicator": "kh", "value": -1},
        {"indicator": "do", "value": 6},  # 不允许手工的指标
        {"indicator": "nope", "value": 6},  # 不认识的指标
        {"indicator": "kh", "value": "120"},  # 数值必须是数字
        {"indicator": "kh", "value": 120, "measured_at": "2099-01-01T00:00:00+08:00"},  # 未来时间
        {"indicator": "kh", "value": 120, "measured_at": "2026-01-01T00:00:00"},  # 不带时区
    ],
)
def test_reject_bad_input(koi_clients, koi_unit, body):
    r = submit(koi_clients.farmer, koi_unit, **body)
    assert r.status_code == 422, r.text


def test_reject_measured_more_than_30_days_ago(koi_clients, koi_unit):
    r = submit(koi_clients.farmer, koi_unit, indicator="kh", value=120, measured_at=now_iso(days=-31))
    assert r.status_code == 422, r.text
    assert (
        submit(
            koi_clients.farmer, koi_unit, indicator="kh", value=120, measured_at=now_iso(days=-29)
        ).status_code
        == 201
    )


def test_same_command_is_idempotent(koi_clients, koi_unit):
    cid = str(uuid4())
    body = {"command_id": cid, "indicator": "gh", "value": 150, "measured_at": now_iso()}
    a = koi_clients.farmer.post(url(koi_unit), json=body).json()["data"]["reading_id"]
    b = koi_clients.farmer.post(url(koi_unit), json=body).json()["data"]["reading_id"]
    assert a == b
    assert [i["reading_id"] for i in listing(koi_clients.farmer, koi_unit)].count(a) == 1
    # 同一命令编号换内容 → 冲突
    r = koi_clients.farmer.post(url(koi_unit), json={**body, "value": 151})
    assert r.status_code == 409 and r.json()["error"]["reason_code"] == "COMMAND_PAYLOAD_CONFLICT"


def test_void(database, koi_clients, koi_unit):
    old = submit(koi_clients.farmer, koi_unit, indicator="kh", value=110, measured_at=now_iso(hours=-2))
    new = submit(koi_clients.farmer, koi_unit, indicator="kh", value=130, measured_at=now_iso(hours=-1))
    old_id, new_id = old.json()["data"]["reading_id"], new.json()["data"]["reading_id"]
    from huahai_iot_farm.local_fixture import LOCAL_PROFILES

    farmer = LOCAL_PROFILES["farmer"]
    latest = in_tx(database, farmer, lambda tx: koi_manual.latest(tx, koi_unit))
    assert latest["kh"]["value"] == 130

    # 列表里的 can_void：录入人本人能作废；只看的成员（不是录入人、也不能改提醒设置）不能
    assert all(i["can_void"] for i in listing(koi_clients.farmer, koi_unit, "?indicator=kh"))
    assert not any(i["can_void"] for i in listing(koi_clients.viewer, koi_unit, "?indicator=kh"))

    # 不是录入人、也不能改提醒设置的人不能作废
    denied = void(koi_clients.viewer, new_id)
    assert denied.status_code == 403, denied.text

    cid = str(uuid4())
    r = void(koi_clients.farmer, new_id, cid)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["reading_id"] == new_id and r.json()["data"]["voided"] is True
    assert void(koi_clients.farmer, new_id, cid).json()["data"]["voided"] is True  # 同一命令重放

    latest = in_tx(database, farmer, lambda tx: koi_manual.latest(tx, koi_unit))
    assert latest["kh"]["value"] == 110  # 作废的那条不再算最新
    items = {i["reading_id"]: i for i in listing(koi_clients.farmer, koi_unit, "?indicator=kh")}
    assert items[new_id]["voided"] is True and items[old_id]["voided"] is False
    # 已作废的不再给作废
    assert items[new_id]["can_void"] is False and items[old_id]["can_void"] is True

    points = in_tx(
        database,
        farmer,
        lambda tx: koi_manual.points(
            tx, koi_unit, "kh", datetime.now(UTC) - timedelta(hours=3), datetime.now(UTC)
        ),
    )
    assert [p["value"] for p in points] == [110]


def test_list_filters_and_limit(koi_clients, koi_unit):
    for value in (100, 101, 102):
        submit(koi_clients.farmer, koi_unit, indicator="gh", value=value)
    submit(koi_clients.farmer, koi_unit, indicator="kh", value=120)
    gh = listing(koi_clients.farmer, koi_unit, "?indicator=gh&limit=2")
    assert len(gh) == 2 and {i["indicator"] for i in gh} == {"gh"}
    assert koi_clients.farmer.get(url(koi_unit) + "?indicator=do").status_code == 422
    assert koi_clients.farmer.get(url(koi_unit) + "?limit=0").status_code == 422


def test_aquaculture_company_refused(clients):
    unit_id = unit(clients)
    r = clients["farmer"].post(
        url(unit_id),
        json={"command_id": str(uuid4()), "indicator": "kh", "value": 120, "measured_at": now_iso()},
    )
    assert r.status_code == 409 and r.json()["error"]["reason_code"] == "KOI_ONLY"
    assert clients["farmer"].get(url(unit_id)).status_code == 409
    # 不存在 / 不在范围的塘、不存在的读数：同样先回 409，不泄露是否存在
    missing = str(uuid4())
    for response in (
        submit(clients["farmer"], missing, indicator="kh", value=120),
        clients["farmer"].get(url(missing)),
        void(clients["farmer"], str(uuid4())),
    ):
        assert response.status_code == 409 and response.json()["error"]["reason_code"] == "KOI_ONLY"


def test_void_refused_after_company_is_no_longer_koi(koi_clients, koi_unit):
    reading = submit(koi_clients.farmer, koi_unit, indicator="kh", value=120).json()["data"]["reading_id"]
    set_business_type("AQUACULTURE")  # 夹具结束时同样改回水产养殖
    r = void(koi_clients.farmer, reading)
    assert r.status_code == 409 and r.json()["error"]["reason_code"] == "KOI_ONLY"


def test_configurer_who_is_not_recorder_can_void(koi_clients, koi_unit):
    """能改提醒设置（iot.alerts.configure）的人不是录入人也能作废。"""
    from huahai_iot_farm.local_fixture import LOCAL_PROFILES

    reading = submit(koi_clients.farmer, koi_unit, indicator="gh", value=150).json()["data"]["reading_id"]
    with owner() as c:
        membership = c.execute(
            "SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (I["organization_id"], LOCAL_PROFILES["admin"]),
        ).fetchone()[0]
        previous = c.execute(
            "SELECT allowed FROM farm.member_permission_overrides WHERE membership_id=%s "
            "AND permission_code='iot.alerts.configure'",
            (membership,),
        ).fetchone()
        c.execute(
            """INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,
updated_by) VALUES(%s,%s,'iot.alerts.configure',true,%s)
 ON CONFLICT (membership_id,permission_code) DO UPDATE SET allowed=true""",
            (I["organization_id"], membership, LOCAL_PROFILES["admin"]),
        )
    try:
        # 能改提醒设置的人在列表里看到别人录的也能作废
        assert next(i for i in listing(koi_clients.admin, koi_unit) if i["reading_id"] == reading)["can_void"]
        r = void(koi_clients.admin, reading)
        assert r.status_code == 200, r.text
        assert r.json()["data"] == {**r.json()["data"], "reading_id": reading, "voided": True}
        item = next(i for i in listing(koi_clients.farmer, koi_unit) if i["reading_id"] == reading)
        assert item["voided"] is True
    finally:
        with owner() as c:
            if previous is None:
                c.execute(
                    "DELETE FROM farm.member_permission_overrides WHERE membership_id=%s "
                    "AND permission_code='iot.alerts.configure'",
                    (membership,),
                )
            else:
                c.execute(
                    "UPDATE farm.member_permission_overrides SET allowed=%s WHERE membership_id=%s "
                    "AND permission_code='iot.alerts.configure'",
                    (previous[0], membership),
                )


def test_require_koi_shared_helper(database, clients):
    from huahai_iot_farm.local_fixture import LOCAL_PROFILES

    with pytest.raises(FarmError) as error:
        in_tx(database, LOCAL_PROFILES["farmer"], koi_manual.require_koi)
    assert error.value.code == "KOI_ONLY" and error.value.status == 409


def test_viewer_cannot_submit(koi_clients, koi_unit):
    r = submit(koi_clients.viewer, koi_unit, indicator="kh", value=120)
    assert r.status_code == 403, r.text


def test_permission_item_defaults(database, koi_clients):
    """“填手工水质”默认给公司超级管理员、场长、技术员、养殖员；只看等其他职责没有。"""
    with owner() as c:
        roles = {
            r[0]
            for r in c.execute(
                "SELECT role_code FROM farm.role_default_items WHERE item_key='koi_water'"
            ).fetchall()
        }
        assert roles == {"COMPANY_ADMIN", "MANAGER", "TECHNICIAN", "FARMER"}
        assert c.execute(
            "SELECT farm.role_allows_farm('FARMER','koi.water.submit'), farm.role_allows_farm('OBSERVER','koi.water.submit')"
        ).fetchone() == (True, False)
        # 系统任务账号不该有：显式拒绝清单里有这个码
        body = c.execute(
            "SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure('farm.ensure_runtime_task_actor(uuid)')"
        ).fetchone()[0]
        assert "'koi.water.submit'" in body


def test_rls_company_boundary(koi_clients, koi_unit):
    reading = submit(koi_clients.farmer, koi_unit, indicator="kh", value=120).json()["data"]["reading_id"]
    with owner() as c:
        c.execute("BEGIN")
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (I["other_organization_id"],))
        assert (
            c.execute(
                "SELECT count(*) FROM farm.koi_manual_readings WHERE reading_id=%s", (reading,)
            ).fetchone()[0]
            == 0
        )
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (I["organization_id"],))
        assert (
            c.execute(
                "SELECT count(*) FROM farm.koi_manual_readings WHERE reading_id=%s", (reading,)
            ).fetchone()[0]
            == 1
        )
        c.execute("ROLLBACK")


def test_043_narrows_update_to_void_columns():
    """043：运行账号对手工读数只剩作废两列的 UPDATE；回退恢复 041 的整表 UPDATE；都可重复执行。"""
    from pathlib import Path

    import psycopg

    root = Path(__file__).resolve().parents[2]
    up = (root / "sql/baseline/next/043_koi_manual_void_columns.sql").read_text()
    down = (root / "sql/baseline/next/rollback/043_koi_manual_void_columns_down.sql").read_text()

    def strip(text):
        return "\n".join(line for line in text.splitlines() if line.strip() not in {"BEGIN;", "COMMIT;"})

    def privileges(c):
        return c.execute(
            "SELECT has_table_privilege('huahai_farm_runtime','farm.koi_manual_readings','UPDATE'),"
            " has_column_privilege('huahai_farm_runtime','farm.koi_manual_readings','voided_at','UPDATE'),"
            " has_column_privilege('huahai_farm_runtime','farm.koi_manual_readings','voided_by','UPDATE'),"
            " has_column_privilege('huahai_farm_runtime','farm.koi_manual_readings','value','UPDATE'),"
            " has_table_privilege('huahai_farm_runtime','farm.koi_manual_readings','SELECT,INSERT'),"
            " has_table_privilege('huahai_farm_runtime','farm.koi_manual_readings','DELETE')"
        ).fetchone()

    dsn = (root / ".local/farm-dev/owner-dsn").read_text().strip()
    with psycopg.connect(dsn) as c:
        try:
            for _ in range(2):
                c.execute(strip(up))
                assert privileges(c) == (False, True, True, False, True, False)
            for _ in range(2):
                c.execute(strip(down))
                assert privileges(c) == (True, True, True, True, True, False)
        finally:
            c.rollback()
