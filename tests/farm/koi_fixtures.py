"""锦鲤通道测试共用夹具（第 5–8 步复用）。

- koi_company：把本地演练公司临时改成锦鲤（business_type='KOI'），用例结束改回水产养殖（AQUACULTURE），
  不影响同库其他水产养殖用例；
- koi_clients：farmer（养殖员，单基地范围）/ reviewer（养殖员，全公司）/ admin（场长）/ viewer（只看，全公司）；
- koi_unit：在锦鲤公司下新建一个鱼池（塘），返回 unit_id。

用法：`from koi_fixtures import koi_clients, koi_company, koi_unit  # noqa: F401`，
同时照常从 test_farm_postgres 导入 clients / database。
"""

from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_farm_postgres import PREFIX, ROOT, I, unit

from huahai_iot_farm import create_farm_app


def owner():
    return psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text().strip(), autocommit=True)


def set_business_type(value):
    with owner() as c:
        c.execute(
            "UPDATE iot.organizations SET business_type=%s WHERE organization_id=%s",
            (value, I["organization_id"]),
        )


def member_client(database, tmp_path, role_code, *, name="锦鲤测试成员", scope_mode="ALL_COMPANY"):
    """新建一个指定职责的在职成员，返回已进入演练公司的客户端。"""
    user_id = str(uuid4())
    with owner() as c:
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)", (user_id, name))
        c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,%s,%s)",
            (I["organization_id"], user_id, role_code, scope_mode),
        )
    app = create_farm_app(
        database, private_storage_root=tmp_path, local_test_mode=True, local_profiles={"member": user_id}
    )
    client = TestClient(app)
    token = client.post(PREFIX + "/auth/local-session", json={"profile": "member"}).json()["data"][
        "access_token"
    ]
    client.headers["Authorization"] = "Bearer " + token
    token = client.post(
        PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]}
    ).json()["data"]["access_token"]
    client.headers["Authorization"] = "Bearer " + token
    return client


@pytest.fixture
def koi_company(clients):
    set_business_type("KOI")
    try:
        yield I["organization_id"]
    finally:
        set_business_type("AQUACULTURE")


@pytest.fixture
def koi_clients(database, tmp_path, clients, koi_company):
    return SimpleNamespace(
        farmer=clients["farmer"],
        reviewer=clients["reviewer"],
        admin=clients["admin"],
        viewer=member_client(database, tmp_path, "OBSERVER", name="锦鲤只看成员"),
    )


@pytest.fixture
def koi_unit(clients, koi_company):
    return unit(clients)
