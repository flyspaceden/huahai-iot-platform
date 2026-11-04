"""剩余生产/库存/公式的真实PG与ASGI HTTP契约；只允许显式一次性审计库。"""

from copy import deepcopy
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_stock_summary_rehearsal_postgres import rehearsal_dsns
from test_stock_summary_rehearsal_postgres import stock_audit_tx as stock_audit_tx

from huahai_iot_farm import create_farm_app

PREFIX = "/api/iot/farm/v1"


class HTTP:
    def __init__(self, ids, owner_dsn, client, manager):
        self.ids, self.owner_dsn, self.client, self.manager = ids, owner_dsn, client, manager
        self.base = PREFIX + "/organizations/" + str(ids["organization"])

    def post(self, path, body, expected=201, *, manager=False):
        payload = body if path.endswith("/calculate") else {"client_command_id": str(uuid4()), **body}
        response = (self.manager if manager else self.client).post(
            self.base + path, json=payload
        )
        assert response.status_code == expected, response.text
        return response.json()["data"]

    def get(self, path):
        response = self.client.get(self.base + path)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def event(self, kind, day, **body):
        return self.post(
            "/production/events", {"event_type": kind, "occurred_at": f"2026-10-{day:02d}T08:00:00Z", **body}
        )

    def catalog(self, *, category="AQUACULTURE", unit_type="POND", quantity_unit="尾", other_base=False):
        station, group = self.ids["station"], self.ids["group"]
        species, unit = uuid4(), uuid4()
        with psycopg.connect(self.owner_dsn) as owner:
            if other_base:
                station, group = uuid4(), uuid4()
                owner.execute(
                    "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
                    "VALUES(%s,%s,%s,'隔离HTTP另一基地','MIXED')",
                    (station, self.ids["organization"], "REST-" + str(uuid4())),
                )
                owner.execute(
                    "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',"
                    "data_truth='TEST_ONLY' "
                    "WHERE station_id=%s",
                    (station,),
                )
                owner.execute(
                    "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone) "
                    "VALUES(%s,%s,'Asia/Shanghai')",
                    (station, self.ids["organization"]),
                )
                owner.execute(
                    "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
                    "VALUES(%s,%s,%s,'隔离HTTP另一组')",
                    (group, self.ids["organization"], station),
                )
            owner.execute(
                "INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit) "
                "VALUES(%s,%s,%s,%s,%s,%s)",
                (
                    species,
                    self.ids["organization"],
                    category,
                    "隔离HTTP物种-" + category,
                    str(uuid4()),
                    quantity_unit,
                ),
            )
            owner.execute(
                "INSERT INTO farm.production_units"
                "(unit_id,organization_id,station_id,group_id,unit_type,name,created_by) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s)",
                (
                    unit,
                    self.ids["organization"],
                    station,
                    group,
                    unit_type,
                    "隔离HTTP单元-" + unit_type,
                    self.ids["actor"],
                ),
            )
        return str(unit), str(species)


@pytest.fixture
def http(stock_audit_tx, tmp_path):
    tx, ids = stock_audit_tx
    # 只复用已提交的全新目录；HTTP请求各自走真实受限事务，不共享未提交业务。
    tx.connection.rollback()
    owner_dsn, runtime_dsn = rehearsal_dsns()
    manager_id = uuid4()
    with psycopg.connect(owner_dsn) as owner:
        owner.execute(
            "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids["organization"],)
        )
        owner.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'隔离HTTP公式配置人')",
            (manager_id,),
        )
        owner.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'MANAGER','ALL_COMPANY')",
            (ids["organization"], manager_id),
        )
    app = create_farm_app(
        lambda: psycopg.connect(runtime_dsn),
        private_storage_root=tmp_path,
        local_test_mode=True,
        local_profiles={"farmer": str(ids["actor"]), "admin": str(manager_id)},
    )
    clients = [TestClient(app), TestClient(app)]
    try:
        for client, profile in zip(clients, ["farmer", "admin"], strict=True):
            login = client.post(PREFIX + "/auth/local-session", json={"profile": profile})
            assert login.status_code == 200
            client.headers["Authorization"] = "Bearer " + login.json()["data"]["access_token"]
            selected = client.post(
                PREFIX + "/auth/company-context", json={"organization_id": str(ids["organization"])}
            )
            assert selected.status_code == 200
            client.headers["Authorization"] = "Bearer " + selected.json()["data"]["access_token"]
        yield HTTP(ids, owner_dsn, *clients)
    finally:
        for client in clients:
            client.close()


@pytest.mark.parametrize(
    "category,kind,quantity_unit",
    [("POULTRY", "COOP", "只"), ("LIVESTOCK", "COOP", "头"), ("CROP", "FIELD", "株")],
)
def test_http_poultry_livestock_crop_partial_harvest_requires_explicit_round_close(
    http, category, kind, quantity_unit
):
    unit, species = http.catalog(category=category, unit_type=kind, quantity_unit=quantity_unit)
    stocked = http.event("STOCK", 1, unit_id=unit, species_id=species, count="100")
    cycle, batch = stocked["cycle_id"], stocked["batch_id"]
    first = http.event("HARVEST", 2, cycle_id=cycle, count="40")
    partial = http.get(f"/units/{unit}/workspace")
    assert partial["unit"]["unit_type"] == kind and partial["quantity"]["count"] == "60.000"
    assert partial["current_cycle"]["state"] == "OPEN"
    assert http.get(f"/batches/{batch}")["batch"]["status"] == "ACTIVE"
    last = http.event("HARVEST", 3, cycle_id=cycle, count="60")
    assert first["record_id"] != last["record_id"]
    empty = http.get(f"/units/{unit}/workspace")
    assert empty["quantity"]["count"] == "0.000" and empty["current_cycle"]["state"] == "OPEN"
    assert http.get(f"/batches/{batch}")["batch"]["status"] == "ACTIVE"
    http.event("CLOSE_CYCLE", 4, cycle_id=cycle)
    ended = http.get(f"/batches/{batch}")
    assert ended["batch"]["status"] == "COMPLETED" and ended["cycles"][0]["state"] == "CLOSED"
    assert ended["lifecycle_events"][-1]["action"] == "AUTO_COMPLETE"


def test_http_mixed_sources_then_second_transfer_keep_two_origins_and_whole_pond_quantities(http):
    a, species = str(http.ids["unit"]), str(http.ids["species"])
    b, species_b = http.catalog()
    c, _ = http.catalog()
    d, _ = http.catalog()
    first = http.event("STOCK", 1, unit_id=a, species_id=species, count="100", supplier_name="HTTP来源甲")
    second = http.event("STOCK", 2, unit_id=b, species_id=species_b, count="80", supplier_name="HTTP来源乙")
    for source, amount in [(first, "40"), (second, "30")]:
        http.event(
            "TRANSFER",
            3,
            source={"cycle_id": source["cycle_id"], "count": amount},
            destinations=[{"unit_id": c, "count": amount}],
        )
    cycle_c = http.get(f"/units/{c}/workspace")["current_cycle"]["cycle_id"]
    http.event("MORTALITY", 4, cycle_id=cycle_c, count="5")
    http.event("HARVEST", 4, cycle_id=cycle_c, count="10")
    http.event("HARVEST", 4, cycle_id=cycle_c, count="7")
    http.event(
        "TRANSFER",
        5,
        source={"cycle_id": cycle_c, "count": "20"},
        destinations=[{"unit_id": d, "count": "20"}],
    )
    assert [http.get(f"/units/{u}/workspace")["quantity"]["count"] for u in [a, b, c, d]] == [
        "60.000",
        "50.000",
        "28.000",
        "20.000",
    ]
    for u in [c, d]:
        workspace = http.get(f"/units/{u}/workspace")
        assert workspace["quantity"]["source_precision"] == "UNIT_CYCLE_ONLY"
        assert {row["batch_id"] for row in workspace["source_batches"]} == {
            first["batch_id"],
            second["batch_id"],
        }
        assert {
            (row["supplier_name"], row["arrival_business_date"]) for row in workspace["source_intakes"]
        } == {("HTTP来源甲", "2026-10-01"), ("HTTP来源乙", "2026-10-02")}


def test_http_late_supplement_reopens_completed_origin_with_contract_and_stable_receipt(http):
    a, species = str(http.ids["unit"]), str(http.ids["species"])
    b, _ = http.catalog()
    origin = http.event("STOCK", 1, unit_id=a, species_id=species, count="100")
    resident = http.event("STOCK", 2, unit_id=b, species_id=species, count="50")
    http.event("HARVEST", 9, cycle_id=origin["cycle_id"], count="100")
    http.event("CLOSE_CYCLE", 10, cycle_id=origin["cycle_id"])
    assert http.get(f"/batches/{origin['batch_id']}")["batch"]["status"] == "COMPLETED"
    body = {
        "client_command_id": str(uuid4()),
        "event_type": "SUPPLEMENT",
        "cycle_id": resident["cycle_id"],
        "batch_id": origin["batch_id"],
        "count": "20",
        "supplier_name": "HTTP迟到新来源",
        "occurred_at": "2026-10-05T08:00:00Z",
    }
    posted = http.post("/production/events", body)
    assert posted["effect_status"] == "POSTED" and posted["review_status"] == "PENDING"
    assert any(row["reason_code"] == "LATE_DESTINATION_REOPENED" for row in posted["discrepancies"])
    replay = http.post("/production/events", body)
    assert replay["replayed"] and replay["record_id"] == posted["record_id"]
    trace = http.get(f"/batches/{origin['batch_id']}/trace")
    assert trace["batch"]["status"] == "ACTIVE" and trace["batch"]["end_date"] is None
    reopened = [row for row in trace["lifecycle_events"] if row["action"] == "AUTO_REOPEN"]
    assert len(reopened) == 1 and reopened[0]["trigger_record_id"] == posted["record_id"]
    original = http.get(f"/units/{a}/workspace")
    assert original["current_cycle"] is None and original["cycles"][0]["state"] == "CLOSED"
    target = http.get(f"/units/{b}/workspace")
    assert target["quantity"]["count"] == "70.000"
    assert {row["batch_id"] for row in target["source_batches"]} == {origin["batch_id"], resident["batch_id"]}


def test_http_cross_base_transfer_is_rejected_atomically_without_half_a_record(http):
    a, species = str(http.ids["unit"]), str(http.ids["species"])
    other, _ = http.catalog(other_base=True)
    source = http.event("STOCK", 1, unit_id=a, species_id=species, count="100")
    response = http.client.post(
        http.base + "/production/events",
        json={
            "client_command_id": str(uuid4()),
            "event_type": "TRANSFER",
            "occurred_at": "2026-10-02T08:00:00Z",
            "source": {"cycle_id": source["cycle_id"], "count": "20"},
            "destinations": [{"unit_id": other, "count": "20"}],
        },
    )
    assert (
        response.status_code == 422
        and response.json()["error"]["reason_code"] == "CROSS_STATION_TRANSFER_NOT_SUPPORTED"
    )
    assert http.get(f"/units/{a}/workspace")["quantity"]["count"] == "100.000"
    target = http.get(f"/units/{other}/workspace")
    assert target["current_cycle"] is None and target["cycles"] == [] and target["quantity"]["count"] is None
    assert http.get(f"/batches/{source['batch_id']}/trace")["edges"] == []


def test_http_company_formula_corrections_and_versions_do_not_replace_actual_feed_or_warehouse_ledger(http):
    unit, species = str(http.ids["unit"]), str(http.ids["species"])
    first = http.event("STOCK", 1, unit_id=unit, species_id=species, count="100")
    http.event("STOCK", 2, unit_id=unit, species_id=species, count="50")
    warehouse = http.post(
        "/warehouses",
        {"warehouse_type": "BASE", "station_id": str(http.ids["station"]), "name": "HTTP组合基地仓"},
        manager=True,
    )["warehouse_id"]
    product = http.post("/feed-products", {"name": "HTTP组合饲料", "brand": "隔离测试"}, manager=True)[
        "product_id"
    ]
    lot = http.post("/feed-lots", {"product_id": product, "lot_number": str(uuid4())}, manager=True)["lot_id"]
    common = {"occurred_at": "2026-10-02T08:00:00Z"}
    http.post(
        "/inventory/documents",
        {
            **common,
            "document_type": "PURCHASE",
            "lines": [{"lot_id": lot, "quantity_kg": "100", "to_warehouse_id": warehouse}],
        },
    )
    issue = http.post(
        "/inventory/documents",
        {
            **common,
            "document_type": "ISSUE",
            "lines": [
                {
                    "lot_id": lot,
                    "quantity_kg": "100",
                    "from_warehouse_id": warehouse,
                    "recipient_unit_id": unit,
                }
            ],
        },
    )
    template = http.post(
        "/templates",
        {"name": "HTTP公司合成参考", "category": "AQUACULTURE", "species_id": species},
        manager=True,
    )["template_id"]
    fields = [
        {"key": "rate", "label": "公司演练系数", "value_type": "NUMBER", "unit": "kg"},
        {
            "key": "sourceReference",
            "label": "逐来源合成参考",
            "value_type": "NUMBER",
            "unit": "kg",
            "compute": {
                "expression": "age*rate",
                "scope": "SOURCE_INTAKE",
                "inputs": [
                    {"name": "age", "source": "SOURCE_AGE_DAYS"},
                    {"name": "rate", "source": "EXTRA_VALUE", "field_key": "rate"},
                ],
                "precision": 3,
            },
        },
    ]
    http.post(f"/templates/{template}/versions", {"expected_version": 0, "fields": fields}, manager=True)
    context = {
        "version": 1,
        "event_type": "FEED",
        "cycle_id": first["cycle_id"],
        "occurred_at": "2026-10-03T08:00:00Z",
        "extra_values": {"rate": "2"},
    }
    preview = http.post(f"/templates/{template}/calculate", context, 200)
    intake = next(
        row["intake_id"] for row in preview["source_intakes"] if row["arrival_business_date"] == "2026-10-01"
    )
    correction = {
        "field_key": "sourceReference",
        "intake_id": intake,
        "corrected_value": "9",
        "reason": "本地人工参考校正，不替代实际投喂",
    }
    body = {
        "event_type": "FEED",
        "cycle_id": first["cycle_id"],
        "occurred_at": context["occurred_at"],
        "template_ref": {"template_id": template, "version": 1},
        "extra_values": {"rate": "2"},
        "calculation_corrections": [correction],
        "feeds": [
            {
                "issue_line_id": issue["line_ids"][0],
                "source_binding_revision_id": issue["revision_id"],
                "lot_id": lot,
                "quantity_kg": "20",
            }
        ],
    }
    fed = http.post("/production/events", body)
    rows = {row["source"]["arrival_business_date"]: row for row in fed["calculation_snapshots"]}
    assert [
        (rows[day]["calculated_value"], rows[day]["corrected_value"]) for day in ["2026-10-01", "2026-10-02"]
    ] == [("6.000", "9.000"), ("4.000", None)]
    assert rows["2026-10-01"]["correction_reason"] == correction["reason"]
    assert http.get(f"/units/{unit}/workspace")["quantity"]["count"] == "150.000"
    changed_fields = deepcopy(fields)
    changed_fields[1]["compute"]["expression"] = "age*rate*100"
    http.post(
        f"/templates/{template}/versions", {"expected_version": 1, "fields": changed_fields}, manager=True
    )
    detail = http.get(f"/records/{fed['record_id']}")
    assert detail["calculation_snapshots"] == fed["calculation_snapshots"]
    revised = {**detail["payload"], "client_command_id": str(uuid4())}
    revised["feeds"][0]["quantity_kg"] = "25"
    saved = http.post(
        f"/records/{fed['record_id']}/corrections",
        {"expected_version": 1, "reason": "实际投喂核对为25公斤", "production": revised},
        200,
    )
    assert all(row["formula_version"]["template_version"] == 1 for row in saved["calculation_snapshots"])
    assert (
        next(row for row in saved["calculation_snapshots"] if row["intake_id"] == intake)["corrected_value"]
        == "9.000"
    )
    http.post(
        "/inventory/documents",
        {
            "document_type": "RETURN",
            "occurred_at": "2026-10-04T08:00:00Z",
            "lines": [
                {
                    "lot_id": lot,
                    "quantity_kg": "5",
                    "to_warehouse_id": warehouse,
                    "return_issue_line_id": issue["line_ids"][0],
                    "return_issue_revision_id": issue["revision_id"],
                }
            ],
        },
    )
    summary = http.get(f"/material-destination-summary?issue_line_id={issue['line_ids'][0]}")["items"][0]
    assert [summary[key] for key in ["issued_kg", "used_kg", "returned_kg", "unused_kg"]] == [
        "100.000",
        "25.000",
        "5.000",
        "70.000",
    ]
    balances = http.get(f"/inventory/balances?lot_id={lot}")["items"]
    assert len(balances) == 1 and balances[0]["quantity_kg"] == "5.000"
    assert http.get(f"/units/{unit}/workspace")["quantity"]["count"] == "150.000"
