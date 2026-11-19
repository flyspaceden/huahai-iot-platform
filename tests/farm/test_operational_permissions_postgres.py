"""显式启用的本机专库：纯投喂／补苗、原回执恢复及事后复核。

只初始化全新UUID身份／结构；业务事实全部经过正常HTTP及runtime角色。
保留合成数据与公开ID供后续界面验收，不seed、迁移或清理任何已有目录。
"""

import json
import os
import re
import stat
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from huahai_iot_farm import create_farm_app
from huahai_iot_farm.permissions import baseline

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "/api/iot/farm/v1"
ARTIFACTS = ROOT / ".local/operational-flow-20261025"
WHEN = "2026-10-25T08:30:12.123456+08:00"


def secret(path):
    info = path.lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
    assert not info.st_mode & 0o077, "本机连接文件必须仅本人可读"
    return path.read_text().strip()


def guarded_connections():
    if os.environ.get("HUAI_FARM_OPERATIONAL_POSTGRES") != "1":
        pytest.skip("须显式HUAI_FARM_OPERATIONAL_POSTGRES=1，仅连接规则中心专库")
    assert not os.environ.get("PGSERVICE")
    assert os.environ.get("PGHOSTADDR") in {None, "127.0.0.1"}
    clone_flag = os.environ.get("HUAI_FARM_ALLOCATION_NOTE_CLONE")
    assert clone_flag in {None, "1"}, "克隆库开关只允许显式1，不得回退原库"
    private = ROOT / ".local/rule-center-dev"
    source_target = json.loads((private / "target.json").read_text())["database"]
    assert source_target.startswith("huahai_farm_audit_rulecenter_")
    target = source_target
    if clone_flag == "1":
        clone = json.loads(secret(ROOT / ".local/inventory-operation-20261025/clone-target.json"))
        assert clone["created_by_this_task"] is True and clone["state"] == "SCHEMA_READY_105"
        assert clone["source_database"] == source_target == "huahai_farm_audit_rulecenter_36cd8b7732"
        assert clone["host"] == "127.0.0.1" and clone["port"] == 55461
        target = clone["database"]
        assert re.fullmatch(r"huahai_farm_audit_allocation_note_20261025_[0-9a-f]{10}", target)
        assert target != source_target
    owner_file = os.environ.get("HUAI_FARM_OPERATIONAL_OWNER_DSN_FILE")
    assert owner_file, "须显式提供同一规则中心专库的owner连接文件"
    owner = secret(Path(owner_file))
    if "password" not in conninfo_to_dict(owner):
        password_file = os.environ.get("HUAI_OPERATIONAL_OWNER_PASSWORD_FILE")
        assert password_file, "owner连接未含密码，须显式提供本机密码文件"
        owner = make_conninfo(owner, password=secret(Path(password_file)))
    configs = {}
    for role in ["admin", "runtime"]:
        value = secret(private / (role + "-dsn"))
        configs[role] = make_conninfo(value, password=secret(private / (role + "-password")))
    for value in [owner, *configs.values()]:
        info = conninfo_to_dict(value)
        assert info.get("dbname") == source_target
        assert info.get("host") == "127.0.0.1" and info.get("port") == "55461"
        assert not info.get("service") and info.get("hostaddr") in {None, "127.0.0.1"}
    assert conninfo_to_dict(configs["admin"])["user"] == "huahai_admin_login"
    assert conninfo_to_dict(configs["runtime"])["user"] == "huahai_farm_runtime"
    if clone_flag == "1":
        owner = make_conninfo(owner, dbname=target)
        configs = {role: make_conninfo(value, dbname=target) for role, value in configs.items()}

    def connect_owner():
        return psycopg.connect(owner, hostaddr="127.0.0.1")

    def connect_runtime():
        connection = psycopg.connect(configs["runtime"], hostaddr="127.0.0.1")
        assert connection.info.user == "huahai_farm_runtime"
        return connection

    return connect_owner, connect_runtime, target


def cmd(**values):
    return {"client_command_id": str(uuid4()), **values}


def data(response, expected=200):
    assert response.status_code == expected, response.text
    return response.json()["data"]


@pytest.fixture(scope="module")
def operation_scene(tmp_path_factory):
    owner, runtime, database = guarded_connections()
    keys = [
        "org",
        "foreign_org",
        "owner",
        "feed",
        "supplement",
        "viewer",
        "reviewer",
        "station",
        "other_station",
        "foreign_station",
        "group",
        "other_group",
        "foreign_group",
        "a",
        "b",
        "c",
        "foreign_unit",
        "species",
        "foreign_species",
    ]
    ids = {key: str(uuid4()) for key in keys}
    company_name = "受限农事合成验收-" + ids["org"][:8]
    permitted = {
        "feed": {"production.feed"},
        "supplement": {"production.supplement"},
        "stock": {"production.stock"},
        "viewer": {"production.read"},
        "reviewer": {"records.review", "production.read", "production.feed", "production.supplement"},
    }
    with owner() as connection:
        for org, name in [(ids["org"], company_name), (ids["foreign_org"], company_name + "-越界对照")]:
            connection.execute(
                "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
                (org, name),
            )
            connection.execute(
                "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,)
            )
        for key in ["owner", *permitted]:
            connection.execute(
                "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)",
                (ids[key], "本地受限验收-" + key),
            )
            membership = connection.execute(
                "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
                "VALUES(%s,%s,%s,%s) RETURNING membership_id",
                (
                    ids["org"],
                    ids[key],
                    "COMPANY_ADMIN" if key == "owner" else "FARMER",
                    "ALL_COMPANY" if key == "owner" else "SCOPED",
                ),
            ).fetchone()[0]
            ids[key + "_membership"] = str(membership)
            if key in permitted:
                for code in baseline("FARMER") | permitted[key]:
                    connection.execute(
                        "INSERT INTO farm.member_permission_overrides"
                        "(organization_id,membership_id,permission_code,allowed,updated_by) "
                        "VALUES(%s,%s,%s,%s,%s)",
                        (ids["org"], membership, code, code in permitted[key], ids["owner"]),
                    )
        for station, group, org, label in [
            ("station", "group", "org", "同基地"),
            ("other_station", "other_group", "org", "跨基地"),
            ("foreign_station", "foreign_group", "foreign_org", "跨公司"),
        ]:
            connection.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
                "VALUES(%s,%s,%s,%s,'AQUACULTURE')",
                (ids[station], ids[org], "OP-" + ids[station][:8], "合成-" + label),
            )
            connection.execute(
                "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',"
                "data_truth='TEST_ONLY' WHERE station_id=%s",
                (ids[station],),
            )
            connection.execute(
                "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone) "
                "VALUES(%s,%s,'Asia/Shanghai')",
                (ids[station], ids[org]),
            )
            connection.execute(
                "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
                "VALUES(%s,%s,%s,%s)",
                (ids[group], ids[org], ids[station], "合成组-" + label),
            )
        for key, station, group, org in [
            ("a", "station", "group", "org"),
            ("b", "station", "group", "org"),
            ("c", "other_station", "other_group", "org"),
            ("foreign_unit", "foreign_station", "foreign_group", "foreign_org"),
        ]:
            connection.execute(
                "INSERT INTO farm.production_units"
                "(unit_id,organization_id,station_id,group_id,unit_type,name) "
                "VALUES(%s,%s,%s,%s,'POND',%s)",
                (ids[key], ids[org], ids[station], ids[group], "合成塘-" + key.upper()),
            )
        for key, org in [("species", "org"), ("foreign_species", "foreign_org")]:
            connection.execute(
                "INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit) "
                "VALUES(%s,%s,'AQUACULTURE','合成草鱼',%s,'尾')",
                (ids[key], ids[org], "OP-" + ids[key][:8]),
            )
        for key in permitted:
            for unit in ["a", "b", "c"] if key == "reviewer" else ["a"]:
                connection.execute(
                    "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
                    "VALUES(%s,%s,%s,%s)",
                    (ids["org"], ids[key + "_membership"], ids[unit], ids["owner"]),
                )
        for key in ["owner", "reviewer"]:
            connection.execute(
                "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
                (ids["org"], ids[key], ids["owner"]),
            )

    app = create_farm_app(
        runtime,
        private_storage_root=tmp_path_factory.mktemp("operational-media"),
        local_test_mode=True,
        local_profiles={key: ids[key] for key in ["owner", *permitted]},
        load_alert_provider_from_environment=False,
    )
    clients = {}
    for key in ["owner", *permitted]:
        client = TestClient(app)
        login = data(client.post(PREFIX + "/auth/local-session", json={"profile": key}))
        client.headers["Authorization"] = "Bearer " + login["access_token"]
        context = data(client.post(PREFIX + "/auth/company-context", json={"organization_id": ids["org"]}))
        client.headers["Authorization"] = "Bearer " + context["access_token"]
        clients[key] = client
    base = PREFIX + "/organizations/" + ids["org"]
    manifest = {
        "database": database,
        "organization_name": company_name,
        "ids": ids,
        "local_profiles": {key: ids[key] for key in clients},
        "records": {},
        "boundary": "仅合成新公司；业务全部正常HTTP/runtime；无tokens、密码或真实设备",
    }
    ARTIFACTS.mkdir(parents=True, exist_ok=True)

    def save_manifest():
        path = ARTIFACTS / "manifest.json"
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
        path.chmod(0o600)

    def post(path, body, who="owner", expected=201):
        for _ in range(3):
            response = clients[who].post(base + path, json=body)
            if (
                response.status_code != 503
                or response.json().get("error", {}).get("reason_code") != "RETRYABLE_UNAVAILABLE"
            ):
                break
        return data(response, expected)

    def stock(unit, when="2026-10-24T08:00:00+08:00"):
        return post(
            "/production/events",
            cmd(
                event_type="STOCK",
                unit_id=ids[unit],
                species_id=ids["species"],
                count="1000",
                occurred_at=when,
            ),
        )

    # 已结束来源与当前来源由业务HTTP形成，不向生产事实表直接写fixture。
    ended = stock("a", "2026-10-20T08:00:00+08:00")
    post(
        "/production/events",
        cmd(
            event_type="HARVEST",
            cycle_id=ended["cycle_id"],
            count="1000",
            occurred_at="2026-10-21T08:00:00+08:00",
        ),
    )
    post(
        "/production/events",
        cmd(event_type="CLOSE_CYCLE", cycle_id=ended["cycle_id"], occurred_at="2026-10-21T09:00:00+08:00"),
    )
    stocks = {key: stock(key) for key in ["a", "b", "c"]}
    company = post("/warehouses", cmd(name="合成总仓", warehouse_type="COMPANY"))["warehouse_id"]
    warehouse = post("/warehouses", cmd(name="合成基地仓", warehouse_type="BASE", station_id=ids["station"]))[
        "warehouse_id"
    ]
    product = post("/feed-products", cmd(name="合成育成料", brand="合成品牌"))["product_id"]
    lot = post("/feed-lots", cmd(product_id=product, lot_number="十月合成批号"))["lot_id"]

    def document(kind, quantity, **directions):
        return post(
            "/inventory/documents",
            cmd(
                document_type=kind,
                occurred_at="2026-10-24T09:00:00+08:00",
                lines=[{"lot_id": lot, "quantity_kg": quantity, **directions}],
            ),
        )

    document("PURCHASE", "500", to_warehouse_id=company)
    document("TRANSFER", "300", from_warehouse_id=company, to_warehouse_id=warehouse)
    direct = document("ISSUE", "100", from_warehouse_id=warehouse, recipient_unit_id=ids["a"])
    group_issue = document("ISSUE", "100", from_warehouse_id=warehouse, recipient_group_id=ids["group"])
    allocations = post(
        "/material-allocations",
        cmd(
            issue_line_id=group_issue["line_ids"][0],
            source_binding_revision_id=group_issue["revision_id"],
            occurred_at="2026-10-24T10:00:00+08:00",
            allocations=[
                {"unit_id": ids["a"], "quantity_kg": "60"},
                {"unit_id": ids["b"], "quantity_kg": "40"},
            ],
        ),
    )
    manifest["prepared"] = {
        "stocks": stocks,
        "ended": ended,
        "company_warehouse": company,
        "base_warehouse": warehouse,
        "lot": lot,
        "direct": direct,
        "group_issue": group_issue,
        "allocations": allocations,
    }
    save_manifest()

    def remember(key, body, result):
        manifest["records"][key] = {"body": body, "result": result}
        save_manifest()

    scene = SimpleNamespace(
        ids=ids,
        clients=clients,
        base=base,
        owner=owner,
        runtime=runtime,
        stocks=stocks,
        ended=ended,
        lot=lot,
        direct=direct,
        group_issue=group_issue,
        allocations=allocations,
        warehouse=warehouse,
        post=post,
        permitted=permitted,
        remember=remember,
    )
    yield scene
    for client in clients.values():
        client.close()


def feed_body(s, quantity="1", allocation=False):
    source = {"issue_line_id": s.direct["line_ids"][0], "source_binding_revision_id": s.direct["revision_id"]}
    if allocation:
        row = s.allocations["records"][0]
        source = {
            "issue_line_id": s.group_issue["line_ids"][0],
            "source_binding_revision_id": s.group_issue["revision_id"],
            "allocation_id": row["record_id"],
            "allocation_revision_id": row["revision_id"],
        }
    return cmd(
        event_type="FEED",
        unit_id=s.ids["a"],
        cycle_id=s.stocks["a"]["cycle_id"],
        occurred_at=WHEN,
        note="合成受限投喂",
        feeds=[{**source, "lot_id": s.lot, "quantity_kg": quantity}],
    )


def supplement_body(s):
    return cmd(
        event_type="SUPPLEMENT",
        unit_id=s.ids["a"],
        cycle_id=s.stocks["a"]["cycle_id"],
        batch_id=s.stocks["a"]["batch_id"],
        occurred_at=WHEN,
        count="10",
        measurement_basis="ESTIMATED",
        supplier_name="合成供应来源",
        source_reference="本地离线补苗演练",
        note="合成受限补苗",
    )


def database_counts(s):
    with s.owner() as connection:
        return connection.execute(
            "SELECT (SELECT count(*) FROM farm.business_records WHERE organization_id=%s), "
            "(SELECT count(*) FROM farm.material_uses WHERE organization_id=%s), "
            "(SELECT coalesce(sum(quantity_delta_kg),0) FROM farm.inventory_ledger "
            "WHERE organization_id=%s AND warehouse_id=%s)",
            (s.ids["org"], s.ids["org"], s.ids["org"], s.warehouse),
        ).fetchone()


def test_runtime_identity_and_exact_pure_permissions(operation_scene):
    s = operation_scene
    with s.runtime() as connection:
        assert connection.execute("SELECT session_user,current_user").fetchone() == (
            "huahai_farm_runtime",
            "huahai_farm_runtime",
        )
        assert connection.execute(
            "SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
        ).fetchone() == (False, False)
    for who, allowed in s.permitted.items():
        boot = data(s.clients[who].get(s.base + "/bootstrap"))
        assert set(boot["member"]["permissions"]) == allowed
        assert boot["member"]["is_reviewer"] is (who == "reviewer")
        if who in {"feed", "supplement"}:
            assert boot["units"] == boot["warehouses"] == boot["species"] == []
        if who == "stock":
            # 只有放养权（没有 species.read）：首次放养要选物种，物种目录照给（只读），权限清单不变
            assert "species.read" not in boot["member"]["permissions"]
            shown = {row["species_id"] for row in boot["species"]}
            assert s.ids["species"] in shown and s.ids["foreign_species"] not in shown


@pytest.mark.parametrize("who,kind", [("feed", "feed"), ("supplement", "supplement")])
def test_narrow_unit_catalog_without_structure_read(operation_scene, who, kind):
    s = operation_scene
    rows = data(s.clients[who].get(s.base + "/production/" + kind + "-unit-options"))["items"]
    assert [row["unit_id"] for row in rows] == [s.ids["a"]]
    assert set(rows[0]) == {
        "unit_id",
        "name",
        "station_id",
        "station_name",
        "group_id",
        "group_name",
        "unit_type",
        "status",
        "business_timezone",
    }
    assert rows[0]["business_timezone"] == "Asia/Shanghai"


def test_real_feed_sources_are_minimal_direct_and_allocated(operation_scene):
    s = operation_scene
    result = data(s.clients["feed"].get(s.base + "/production/feed-sources", params={"unit_id": s.ids["a"]}))
    rows = result["items"]
    assert {row["source_kind"] for row in rows} == {"ISSUE", "ALLOCATION"}
    assert len(rows) == 2
    fields = {
        "source_kind",
        "source_id",
        "issue_line_id",
        "source_binding_revision_id",
        "allocation_id",
        "allocation_revision_id",
        "lot_id",
        "feed_name",
        "brand",
        "lot_number",
        "source_quantity_kg",
        "occurred_at",
    }
    assert all(set(row) == fields for row in rows)
    assert all(row["lot_id"] == s.lot and row["lot_number"] == "十月合成批号" for row in rows)
    allocated = next(row for row in rows if row["source_kind"] == "ALLOCATION")
    assert allocated["allocation_id"] == s.allocations["records"][0]["record_id"]
    assert Decimal(allocated["source_quantity_kg"]) == 60


def test_real_supplement_catalog_includes_current_and_completed_not_other_pond(operation_scene):
    s = operation_scene
    result = data(
        s.clients["supplement"].get(s.base + "/production/supplement-options", params={"unit_id": s.ids["a"]})
    )
    assert {row["batch_id"] for row in result["items"]} == {s.stocks["a"]["batch_id"], s.ended["batch_id"]}
    assert {row["cycle_id"] for row in result["cycles"]} == {s.stocks["a"]["cycle_id"], s.ended["cycle_id"]}
    assert all(
        set(row)
        == {
            "batch_id",
            "station_id",
            "species_id",
            "batch_code",
            "species",
            "start_date",
            "end_date",
            "status",
        }
        for row in result["items"]
    )
    assert all(
        set(row) == {"cycle_id", "unit_id", "station_id", "state", "opened_at", "closed_at"}
        for row in result["cycles"]
    )


def test_pure_actions_do_not_grant_complete_history_inventory_or_other_action(operation_scene):
    s = operation_scene
    for who in ["feed", "supplement"]:
        for path in [
            "/production/events",
            "/batches",
            "/units/" + s.ids["a"] + "/workspace",
            "/warehouses",
            "/inventory/ledger",
        ]:
            assert s.clients[who].get(s.base + path).status_code == 403
    for path in ["/production/feed-unit-options", "/production/supplement-unit-options"]:
        assert s.clients["viewer"].get(s.base + path).status_code == 403
    assert s.clients["feed"].post(s.base + "/production/events", json=supplement_body(s)).status_code == 403
    assert s.clients["supplement"].post(s.base + "/production/events", json=feed_body(s)).status_code == 403
    assert s.clients["viewer"].post(s.base + "/production/events", json=feed_body(s)).status_code == 403


def test_pond_company_and_source_boundaries_do_not_write_facts(operation_scene):
    s = operation_scene
    before = database_counts(s)
    for who, suffix in [("feed", "feed-sources"), ("supplement", "supplement-options")]:
        for key in ["b", "foreign_unit"]:
            assert (
                s.clients[who]
                .get(s.base + "/production/" + suffix, params={"unit_id": s.ids[key]})
                .status_code
                == 404
            )
        foreign = PREFIX + "/organizations/" + s.ids["foreign_org"] + "/production/" + suffix
        assert s.clients[who].get(foreign, params={"unit_id": s.ids["foreign_unit"]}).status_code == 403
    wrong = feed_body(s)
    wrong["feeds"][0]["lot_id"] = str(uuid4())
    assert s.clients["feed"].post(s.base + "/production/events", json=wrong).status_code == 422
    wrong = feed_body(s, allocation=True)
    wrong["feeds"][0]["allocation_id"] = s.allocations["records"][1]["record_id"]
    wrong["feeds"][0]["allocation_revision_id"] = s.allocations["records"][1]["revision_id"]
    assert s.clients["feed"].post(s.base + "/production/events", json=wrong).status_code == 422
    wrong = supplement_body(s)
    wrong["batch_id"] = s.stocks["b"]["batch_id"]
    assert s.clients["supplement"].post(s.base + "/production/events", json=wrong).status_code == 404
    wrong["batch_id"] = s.stocks["c"]["batch_id"]
    assert s.clients["reviewer"].post(s.base + "/production/events", json=wrong).status_code == 422
    assert database_counts(s) == before


def test_signed_source_pagination_is_complete_and_not_reusable_for_another_pond(operation_scene):
    s = operation_scene
    url = s.base + "/production/feed-sources"
    first = data(s.clients["feed"].get(url, params={"unit_id": s.ids["a"], "limit": 1}))
    assert first["has_more"] and first["next_cursor"]
    second = data(
        s.clients["feed"].get(url, params={"unit_id": s.ids["a"], "limit": 1, "cursor": first["next_cursor"]})
    )
    assert not second["has_more"]
    assert {first["items"][0]["source_kind"], second["items"][0]["source_kind"]} == {"ISSUE", "ALLOCATION"}
    assert (
        s.clients["feed"]
        .get(url, params={"unit_id": s.ids["a"], "cursor": first["next_cursor"] + "bad"})
        .status_code
        == 409
    )


@pytest.mark.parametrize("allocation", [False, True])
def test_pure_feeding_posts_once_and_does_not_deduct_warehouse_again(operation_scene, allocation):
    s = operation_scene
    body = feed_body(s, allocation=allocation)
    before = database_counts(s)
    result = s.post("/production/events", body, "feed")
    assert result["effect_status"] == "POSTED" and result["review_status"] == "PENDING"
    replay = s.post("/production/events", body, "feed")
    assert replay["replayed"] and replay["record_id"] == result["record_id"]
    after = database_counts(s)
    assert after[0] == before[0] + 1 and after[1] == before[1] + 1
    assert after[2] == before[2] == Decimal(100)
    altered = deepcopy(body)
    altered["feeds"][0]["quantity_kg"] = "2"
    assert s.clients["feed"].post(s.base + "/production/events", json=altered).status_code == 409
    s.remember("feed-allocated" if allocation else "feed-direct", body, result)


@pytest.mark.parametrize("who", ["feed", "supplement"])
def test_pure_employee_recovers_committed_response_by_original_receipt_without_read_permission(
    operation_scene, who
):
    s = operation_scene
    body = feed_body(s) if who == "feed" else supplement_body(s)
    result = s.post("/production/events", body, who)
    before = database_counts(s)
    s.remember(who + "-lost-response", body, result)
    # 模拟客户端未收到成功响应：仅GET原UUID，不再POST或增授生产查看权。
    receipt = data(s.clients[who].get(s.base + "/sync/receipts/" + body["client_command_id"]))
    assert receipt["replayed"] and receipt["record_id"] == result["record_id"]
    assert (
        s.clients["reviewer"].get(s.base + "/sync/receipts/" + body["client_command_id"]).status_code == 404
    )
    assert "production.read" not in data(s.clients[who].get(s.base + "/bootstrap"))["member"]["permissions"]
    assert database_counts(s) == before


def test_posted_supplement_preserves_real_batch_time_and_estimated_quantity(operation_scene):
    s = operation_scene
    body = supplement_body(s)
    result = s.post("/production/events", body, "supplement")
    assert result["batch_id"] == body["batch_id"] and result["review_status"] == "PENDING"
    detail = data(s.clients["owner"].get(s.base + "/records/" + result["record_id"]))
    payload = detail["payload"]
    assert payload["measurement_basis"] == "ESTIMATED" and Decimal(payload["count"]) == 10
    assert payload["occurred_at"].endswith(".123456+00:00")
    assert payload["cycle_id"] == body["cycle_id"] and payload["batch_id"] == body["batch_id"]
    assert payload["supplier_name"] == body["supplier_name"]
    s.remember("supplement-normal", body, result)


def test_designated_review_is_versioned_and_never_posts_or_counts_again(operation_scene):
    s = operation_scene
    result = s.post("/production/events", feed_body(s), "feed")
    queue = data(s.clients["reviewer"].get(s.base + "/review-queue"))["items"]
    assert result["record_id"] in {row["record_id"] for row in queue}
    before = database_counts(s)
    review = cmd(revision=1, decision="VERIFIED", note="本地合成事后核对")
    reviewed = s.post("/records/" + result["record_id"] + "/reviews", review, "reviewer", 200)
    assert reviewed["review_status"] == "VERIFIED"
    assert s.post("/records/" + result["record_id"] + "/reviews", review, "reviewer", 200)["replayed"]
    stale = cmd(revision=2, decision="VERIFIED")
    assert (
        s.clients["reviewer"]
        .post(s.base + "/records/" + result["record_id"] + "/reviews", json=stale)
        .status_code
        == 409
    )
    assert (
        s.clients["feed"]
        .post(
            s.base + "/records/" + result["record_id"] + "/reviews", json=cmd(revision=1, decision="VERIFIED")
        )
        .status_code
        == 403
    )
    assert database_counts(s) == before
    detail = data(s.clients["reviewer"].get(s.base + "/records/" + result["record_id"]))
    assert detail["review_status"] == "VERIFIED" and detail["record"]["current_version"] == 1
    assert {line["unit_name"] for line in detail["production_lines"]} == {"合成塘-A"}
    permissions = data(s.clients["reviewer"].get(s.base + "/bootstrap"))["member"]["permissions"]
    assert "structure.unit.read" not in permissions and "inventory.read" not in permissions
    listed = data(s.clients["viewer"].get(s.base + "/production/events"))["items"]
    assert listed and {row["unit_id"] for row in listed} == {s.ids["a"]}
    assert {row["unit_name"] for row in listed} == {"合成塘-A"}
    assert s.clients["viewer"].get(s.base + "/records/" + s.stocks["b"]["record_id"]).status_code == 404


def test_current_permission_revocation_blocks_directory_write_and_old_receipt(operation_scene):
    s = operation_scene
    body = feed_body(s)
    result = s.post("/production/events", body, "feed")
    before = database_counts(s)
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.member_permission_overrides SET allowed=false WHERE organization_id=%s "
            "AND membership_id=%s AND permission_code='production.feed'",
            (s.ids["org"], s.ids["feed_membership"]),
        )
    try:
        assert s.clients["feed"].get(s.base + "/production/feed-unit-options").status_code == 403
        assert (
            s.clients["feed"].get(s.base + "/sync/receipts/" + body["client_command_id"]).status_code == 403
        )
        assert s.clients["feed"].post(s.base + "/production/events", json=body).status_code == 403
        assert s.clients["feed"].post(s.base + "/production/events", json=feed_body(s)).status_code == 403
        assert database_counts(s) == before
    finally:
        with s.owner() as connection:
            connection.execute(
                "UPDATE farm.member_permission_overrides SET allowed=true WHERE organization_id=%s "
                "AND membership_id=%s AND permission_code='production.feed'",
                (s.ids["org"], s.ids["feed_membership"]),
            )
    s.remember("feed-revocation", body, result)


def test_existing_production_read_still_recovers_own_receipt_after_feed_action_revoked(operation_scene):
    s = operation_scene
    body = feed_body(s)
    result = s.post("/production/events", body, "feed")
    before = database_counts(s)
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.member_permission_overrides SET allowed=(permission_code='production.read') "
            "WHERE organization_id=%s AND membership_id=%s "
            "AND permission_code IN ('production.feed','production.read')",
            (s.ids["org"], s.ids["feed_membership"]),
        )
    try:
        receipt = data(s.clients["feed"].get(s.base + "/sync/receipts/" + body["client_command_id"]))
        assert receipt["record_id"] == result["record_id"] and receipt["replayed"]
        assert s.clients["feed"].post(s.base + "/production/events", json=body).status_code == 403
        assert database_counts(s) == before
    finally:
        with s.owner() as connection:
            connection.execute(
                "UPDATE farm.member_permission_overrides SET allowed=(permission_code='production.feed') "
                "WHERE organization_id=%s AND membership_id=%s "
                "AND permission_code IN ('production.feed','production.read')",
                (s.ids["org"], s.ids["feed_membership"]),
            )
    s.remember("feed-read-only-receipt", body, result)


def test_current_pond_scope_revocation_blocks_own_receipt_and_original_uuid_replay(operation_scene):
    s = operation_scene
    body = feed_body(s)
    result = s.post("/production/events", body, "feed")
    before = database_counts(s)
    with s.owner() as connection:
        scopes = connection.execute(
            "UPDATE farm.member_scopes SET valid_until=now() "
            "WHERE organization_id=%s AND membership_id=%s AND unit_id=%s "
            "AND valid_until IS NULL RETURNING scope_id",
            (s.ids["org"], s.ids["feed_membership"], s.ids["a"]),
        ).fetchall()
    try:
        assert len(scopes) == 1
        boot = data(s.clients["feed"].get(s.base + "/bootstrap"))
        assert set(boot["member"]["permissions"]) == {"production.feed"}
        for response in [
            s.clients["feed"].get(s.base + "/sync/receipts/" + body["client_command_id"]),
            s.clients["feed"].post(s.base + "/production/events", json=body),
        ]:
            assert response.status_code == 404, response.text
            assert response.json()["error"]["reason_code"] == "RESOURCE_NOT_FOUND"
        assert database_counts(s) == before
    finally:
        with s.owner() as connection:
            connection.execute(
                "UPDATE farm.member_scopes SET valid_until=NULL "
                "WHERE organization_id=%s AND scope_id=ANY(%s::uuid[])",
                (s.ids["org"], [row[0] for row in scopes]),
            )
    s.remember("feed-scope-revocation", body, result)


def test_transfer_list_does_not_disclose_primary_pond_name_outside_current_viewer_scope(operation_scene):
    s = operation_scene
    body = cmd(
        event_type="TRANSFER",
        occurred_at=WHEN,
        source={"cycle_id": s.stocks["a"]["cycle_id"], "count": "50"},
        destinations=[{"cycle_id": s.stocks["b"]["cycle_id"], "count": "50"}],
        note="仅目的塘授权的名称隔离验收",
    )
    result = s.post("/production/events", body)
    before = database_counts(s)
    with s.owner() as connection:
        original_scopes = connection.execute(
            "UPDATE farm.member_scopes SET valid_until=now() "
            "WHERE organization_id=%s AND membership_id=%s AND valid_until IS NULL RETURNING scope_id",
            (s.ids["org"], s.ids["viewer_membership"]),
        ).fetchall()
        temporary_scope = connection.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "VALUES(%s,%s,%s,%s) RETURNING scope_id",
            (s.ids["org"], s.ids["viewer_membership"], s.ids["b"], s.ids["owner"]),
        ).fetchone()[0]
    try:
        assert len(original_scopes) == 1
        response = s.clients["viewer"].get(
            s.base + "/production/events", params={"unit_id": s.ids["b"], "event_type": "TRANSFER"}
        )
        rows = data(response)["items"]
        transfer = next(row for row in rows if row["record_id"] == result["record_id"])
        assert transfer["unit_id"] == s.ids["a"], "保持原有主塘UUID，不扩展本次名称改动"
        assert transfer["unit_name"] is None
        assert "合成塘-A" not in response.text
        detail = s.clients["viewer"].get(s.base + "/records/" + result["record_id"])
        assert detail.status_code == 404, detail.text
        assert detail.json()["error"]["reason_code"] == "RESOURCE_NOT_FOUND"
        assert database_counts(s) == before
    finally:
        with s.owner() as connection:
            connection.execute(
                "UPDATE farm.member_scopes SET valid_until=now() "
                "WHERE organization_id=%s AND scope_id=%s",
                (s.ids["org"], temporary_scope),
            )
            connection.execute(
                "UPDATE farm.member_scopes SET valid_until=NULL "
                "WHERE organization_id=%s AND scope_id=ANY(%s::uuid[])",
                (s.ids["org"], [row[0] for row in original_scopes]),
            )
    s.remember("transfer-name-scope", body, result)
