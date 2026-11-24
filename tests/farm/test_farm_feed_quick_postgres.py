"""养殖重做：投喂先记后核销。"""

from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from test_farm_postgres import (  # noqa: F401  复用专用库夹具
    ORG_PATH,
    PREFIX,
    ROOT,
    I,
    clients,
    command,
    database,
    post,
    stock,
)

from huahai_iot_farm import create_farm_app


def unit_of(clients, s):
    return clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]["cycles"][0]["unit_id"]


def feed_kg(clients, unit_id):
    rows = clients["farmer"].get(ORG_PATH + f"/units/{unit_id}/daily-totals").json()["data"]["items"]
    return next(row for row in rows if row["event_type"] == "FEED")["feed_kg"]


def quick_feed(clients, s, kg, hour=9, **item):
    body = command(
        event_type="FEED",
        cycle_id=s["cycle_id"],
        occurred_at=f"2026-10-15T{hour:02d}:00:00+08:00",
        feed_items=[{"feed_name": "膨化料", "quantity_kg": kg, **item}],
    )
    return post(clients["farmer"], "/production/events", body), body


def test_quick_feed_saves_without_lot_and_counts_in_daily_total(clients):
    s, _ = stock(clients)
    u = unit_of(clients, s)
    created, body = quick_feed(clients, s, "12.5")
    assert created["record_id"]
    assert post(clients["farmer"], "/production/events", body)["replayed"]
    assert feed_kg(clients, u) == "12.500"


def test_quick_feed_rejects_product_from_other_company(clients):
    s, _ = stock(clients)
    response = clients["farmer"].post(
        ORG_PATH + "/production/events",
        json=command(
            event_type="FEED",
            cycle_id=s["cycle_id"],
            occurred_at="2026-10-15T09:00:00+08:00",
            feed_items=[{"product_id": str(uuid4()), "quantity_kg": "5"}],
        ),
    )
    assert response.status_code == 422, response.text


def test_quick_feed_requires_amount_and_name(clients):
    s, _ = stock(clients)
    for item in ({"quantity_kg": "5"}, {"feed_name": "膨化料", "quantity_kg": "0"}):
        response = clients["farmer"].post(
            ORG_PATH + "/production/events",
            json=command(
                event_type="FEED", cycle_id=s["cycle_id"], occurred_at="2026-10-15T09:00:00+08:00", feed_items=[item]
            ),
        )
        assert response.status_code == 422, response.text


def test_reconcile_by_correction_moves_quantity_to_issue_without_double_count(clients):
    s, _ = stock(clients)
    u = unit_of(clients, s)
    created, _ = quick_feed(clients, s, "20")
    issued = post(
        clients["farmer"],
        "/inventory/documents",
        command(
            document_type="ISSUE",
            occurred_at="2026-10-15T08:00:00+08:00",
            lines=[{"lot_id": I["lot_id"], "quantity_kg": "100", "from_warehouse_id": I["base_warehouse_id"], "recipient_unit_id": u}],
        ),
    )
    payload = clients["farmer"].get(ORG_PATH + f"/records/{created['record_id']}").json()["data"]["payload"]
    assert payload["feed_items"][0]["quantity_kg"] == "20.000"
    payload.pop("feed_items")
    payload["feeds"] = [
        {
            "issue_line_id": issued["line_ids"][0],
            "source_binding_revision_id": issued["revision_id"],
            "lot_id": I["lot_id"],
            "quantity_kg": "20",
        }
    ]
    post(
        clients["farmer"],
        f"/records/{created['record_id']}/corrections",
        command(expected_version=1, reason="饲料核销", production=payload),
        200,
    )
    assert feed_kg(clients, u) == "20.000"


def retire_member(user):
    """用完把合成成员退回旧职责并离开（记录有外键引用，不删）：不给迁移 013 的回退检查留下新职责的人。"""
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "UPDATE farm.company_memberships SET role_code='FARMER',status='LEFT' "
            "WHERE organization_id=%s AND user_id=%s",
            (I["organization_id"], user),
        )


def member_client(connect, tmp_path, role, units=()):
    """新建一位只按职责默认算权限的成员（无个人调整；给了塘就只管这些塘，否则全公司），
    返回已进入公司的客户端与成员编号。"""
    user = str(uuid4())
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'职责用例')", (user,))
        membership = c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,%s,%s) RETURNING membership_id",
            (I["organization_id"], user, role, "SCOPED" if units else "ALL_COMPANY"),
        ).fetchone()[0]
        for unit_id in units:
            c.execute(
                "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
                "VALUES(%s,%s,%s,%s)",
                (I["organization_id"], membership, unit_id, user),
            )
    app = create_farm_app(
        connect, private_storage_root=tmp_path, local_test_mode=True, local_profiles={"m": user}
    )
    client = TestClient(app)
    for path, body in [("/auth/local-session", {"profile": "m"}),
                       ("/auth/company-context", {"organization_id": I["organization_id"]})]:
        token = client.post(PREFIX + path, json=body).json()["data"]["access_token"]
        client.headers["Authorization"] = "Bearer " + token
    return client, user


def test_warehouse_keeper_reconciles_and_can_safely_retry(request, tmp_path):
    farm_clients = request.getfixturevalue("clients")
    s, _ = stock(farm_clients)
    u = unit_of(farm_clients, s)
    created, _ = quick_feed(farm_clients, s, "15")
    issued = post(
        farm_clients["farmer"],
        "/inventory/documents",
        command(
            document_type="ISSUE",
            occurred_at="2026-10-15T08:00:00+08:00",
            lines=[{"lot_id": I["lot_id"], "quantity_kg": "50", "from_warehouse_id": I["base_warehouse_id"],
                    "recipient_unit_id": u}],
        ),
    )
    # 仓管员：有饲料核销，没有喂料与更正记录
    keeper, keeper_id = member_client(request.getfixturevalue("database"), tmp_path, "WAREHOUSE")
    try:
        reconcile_and_retry(farm_clients, keeper, created, issued)
    finally:
        retire_member(keeper_id)


def reconcile_and_retry(farm_clients, keeper, created, issued):
    payload = keeper.get(ORG_PATH + f"/records/{created['record_id']}").json()["data"]["payload"]
    payload.pop("feed_items")
    payload["feeds"] = [
        {
            "issue_line_id": issued["line_ids"][0],
            "source_binding_revision_id": issued["revision_id"],
            "lot_id": I["lot_id"],
            "quantity_kg": "15",
        }
    ]
    body = command(expected_version=1, reason="饲料核销", production=payload)
    first = post(keeper, f"/records/{created['record_id']}/corrections", body, 200)
    assert first["replayed"] is False and first["feed_reconcile"] is True
    again = post(keeper, f"/records/{created['record_id']}/corrections", body, 200)
    assert again["replayed"] is True
    # 只补来源，不能顺带改公斤数
    payload["feeds"][0]["quantity_kg"] = "14"
    changed = keeper.post(
        ORG_PATH + f"/records/{created['record_id']}/corrections",
        json=command(expected_version=2, reason="饲料核销", production=payload),
    )
    assert changed.status_code in {403, 409, 422}, changed.text


def test_manager_corrects_others_feed_in_own_pond_without_designated_reviewer(request, tmp_path):
    farm_clients = request.getfixturevalue("clients")
    in_scope, _ = stock(farm_clients)
    out_of_scope, _ = stock(farm_clients)
    pond_a, pond_b = unit_of(farm_clients, in_scope), unit_of(farm_clients, out_of_scope)
    mine, _ = quick_feed(farm_clients, in_scope, "8")
    other, _ = quick_feed(farm_clients, out_of_scope, "8")
    # 场长只管 A 塘，不是复核负责人；记录都是养殖员记的
    manager, manager_id = member_client(request.getfixturevalue("database"), tmp_path, "MANAGER", [pond_a])
    try:
        payload = manager.get(ORG_PATH + f"/records/{mine['record_id']}").json()["data"]["payload"]
        payload["feed_items"][0]["quantity_kg"] = "9"
        post(manager, f"/records/{mine['record_id']}/corrections",
             command(expected_version=1, reason="称错了", production=payload), 200)
        assert feed_kg(farm_clients, pond_a) == "9.000"
        payload["cycle_id"] = out_of_scope["cycle_id"]
        denied = manager.post(
            ORG_PATH + f"/records/{other['record_id']}/corrections",
            json=command(expected_version=1, reason="称错了", production=payload),
        )
        assert denied.status_code in {403, 404}, denied.text
        assert feed_kg(farm_clients, pond_b) == "8.000"
    finally:
        retire_member(manager_id)
