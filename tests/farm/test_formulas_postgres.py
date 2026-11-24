"""公式真实HTTP/专用PG：公司隔离、有效来源时序、不可变修订、权限与零账本效果。"""

import io
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from test_farm_postgres import ORG_PATH, PREFIX, I, command, post, stock, unit, upload
from test_farm_postgres import clients as clients
from test_farm_postgres import database as database

from huahai_iot_farm import create_farm_app

ROOT = Path(__file__).resolve().parents[2]


def definitions():
    return [
        {"key": "rate", "label": "公司参考系数", "value_type": "NUMBER", "unit": "kg"},
        {
            "key": "recordReference",
            "label": "本次参考值",
            "value_type": "NUMBER",
            "unit": "kg",
            "compute": {
                "expression": "rate*2",
                "scope": "RECORD",
                "inputs": [{"name": "rate", "source": "EXTRA_VALUE", "field_key": "rate"}],
                "precision": 3,
            },
        },
        {
            "key": "sourceReference",
            "label": "逐来源参考",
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
        {
            "key": "initialReference",
            "label": "原放养初始量参考（非当前数量）",
            "value_type": "NUMBER",
            "unit": "kg",
            "compute": {
                "expression": "n*rate",
                "scope": "SOURCE_INTAKE",
                "inputs": [
                    {"name": "n", "source": "SOURCE_INITIAL_COUNT"},
                    {"name": "rate", "source": "EXTRA_VALUE", "field_key": "rate"},
                ],
                "precision": 3,
            },
        },
    ]


def template(client):
    row = post(
        client,
        "/templates",
        command(
            name="本机公司公式测试-" + uuid4().hex[:6], category="AQUACULTURE", species_id=I["species_id"]
        ),
    )
    version = post(
        client, f"/templates/{row['template_id']}/versions", command(expected_version=0, fields=definitions())
    )
    return row["template_id"], version["version"]


@pytest.fixture
def make_actor(database, tmp_path):
    opened = []

    def make(scope="ALL_COMPANY", units=(), denied=(), granted=()):
        user, member = uuid4(), uuid4()
        with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
            assert c.info.dbname == "huahai_farm_local_20261015"
            c.execute(
                "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'公式独立测试人员')", (user,)
            )
            c.execute(
                "INSERT INTO farm.company_memberships(membership_id,organization_id,"
                "user_id,role_code,scope_mode) "
                "VALUES(%s,%s,%s,'MANAGER',%s)",
                (member, I["organization_id"], user, scope),
            )
            for target in units:
                c.execute(
                    "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
                    "VALUES(%s,%s,%s,%s)",
                    (I["organization_id"], member, target, user),
                )
            for code, allowed in [*((d, False) for d in denied), *((g, True) for g in granted)]:
                c.execute(
                    "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,"
                    "permission_code,allowed,updated_by) VALUES(%s,%s,%s,%s,%s)",
                    (I["organization_id"], member, code, allowed, user),
                )
        app = create_farm_app(
            database,
            private_storage_root=tmp_path,
            local_test_mode=True,
            local_profiles={"farmer": str(user)},
        )
        client = TestClient(app)
        opened.append(client)
        identity = client.post(PREFIX + "/auth/local-session", json={"profile": "farmer"}).json()["data"]
        client.headers["Authorization"] = "Bearer " + identity["access_token"]
        scoped = client.post(
            PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]}
        ).json()["data"]
        client.headers["Authorization"] = "Bearer " + scoped["access_token"]
        return client, member

    yield make
    for client in opened:
        client.close()


def test_company_formula_validate_permissions_cas_and_source_day_one(clients, make_actor):
    admin = clients["admin"]
    template_id, version = template(admin)
    result = post(
        admin,
        f"/templates/{template_id}/validate",
        {"fields": definitions(), "sample_inputs": {"sourceReference": {"age": "1", "rate": "2"}}},
        200,
    )
    assert result["valid"] and result["samples"][0]["calculated_value"] == "2.000"
    invalid = definitions()
    invalid[1]["compute"]["expression"] = "__import__('os')"
    rejected = post(admin, f"/templates/{template_id}/validate", {"fields": invalid}, 200)
    assert not rejected["valid"] and rejected["errors"][0]["reason_code"] == "FORMULA_OPERATION_FORBIDDEN"
    denied, _ = make_actor(denied=["formulas.configure"])
    changed = definitions()
    changed[1]["compute"]["expression"] = "rate*3"
    response = denied.post(
        ORG_PATH + f"/templates/{template_id}/versions",
        json=command(expected_version=version, fields=changed),
    )
    assert response.status_code == 403
    for changed_property in ["event_types", "unit"]:
        alternate = definitions()
        alternate[1][changed_property] = ["OBSERVATION"] if changed_property == "event_types" else "g"
        attempt = denied.post(
            ORG_PATH + f"/templates/{template_id}/versions",
            json=command(expected_version=version, fields=alternate),
        )
        assert attempt.status_code == 403, attempt.text
    versions = admin.get(ORG_PATH + f"/templates/{template_id}/versions").json()["data"]["items"]
    assert len(versions) == 1, "denied formula edit must roll back CAS version increment"
    response = admin.post(
        ORG_PATH + f"/templates/{template_id}/versions",
        json=command(expected_version=0, fields=definitions()),
    )
    assert response.status_code == 409
    u = unit(clients)
    preview = post(
        clients["farmer"],
        f"/templates/{template_id}/calculate",
        {
            "version": version,
            "event_type": "STOCK",
            "occurred_at": "2026-10-15T23:30:00+08:00",
            "unit_id": u,
            "count": "100",
            "extra_values": {"rate": "2"},
        },
        200,
    )
    assert preview["source_intakes"][0]["age_days"] == 1
    assert preview["source_intakes"][0]["arrival_business_date"] == "2026-10-15"
    assert preview["source_context"]["business_timezone"] == "Asia/Shanghai"
    assert preview["reference_only"]
    assert (
        clients["farmer"]
        .get(PREFIX + f"/organizations/{I['other_organization_id']}/templates/{template_id}/versions")
        .status_code
        == 403
    )


def test_formula_snapshots_corrections_attachment_copy_void_history_and_no_quantity_effect(clients):
    template_id, version = template(clients["admin"])
    u = unit(clients)
    body = command(
        event_type="STOCK",
        unit_id=u,
        species_id=I["species_id"],
        count="100",
        occurred_at="2026-10-15T08:00:00+08:00",
        template_ref={"template_id": template_id, "version": version},
        extra_values={"rate": "2"},
        calculation_corrections=[
            {
                "field_key": "recordReference",
                "intake_id": None,
                "corrected_value": "9",
                "reason": "本机参考值人工校正",
            }
        ],
    )
    receipt = post(clients["farmer"], "/production/events", body)
    rows = receipt["calculation_snapshots"]
    record = next(row for row in rows if row["field_key"] == "recordReference")
    assert (record["calculated_value"], record["corrected_value"], record["effective_value"]) == (
        "4.000",
        "9.000",
        "9.000",
    )
    assert (
        clients["farmer"].get(ORG_PATH + f"/units/{u}/workspace").json()["data"]["quantity"]["count"]
        == "100.000"
    )
    detail = clients["farmer"].get(ORG_PATH + f"/records/{receipt['record_id']}").json()["data"]
    changed = {**detail["payload"], "extra_values": {"rate": "3"}, "count": "110"}
    corrected = post(
        clients["farmer"],
        f"/records/{receipt['record_id']}/corrections",
        command(expected_version=1, reason="实际放养110，参考系数修订", production=changed),
        200,
    )
    reference = next(
        row for row in corrected["calculation_snapshots"] if row["field_key"] == "recordReference"
    )
    assert (reference["calculated_value"], reference["corrected_value"]) == ("6.000", "9.000")
    assert (
        clients["farmer"].get(ORG_PATH + f"/units/{u}/workspace").json()["data"]["quantity"]["count"]
        == "110.000"
    )
    fields = definitions()
    fields[1]["compute"]["expression"] = "rate*100"
    post(clients["admin"], f"/templates/{template_id}/versions", command(expected_version=1, fields=fields))
    image = Image.new("RGB", (3, 3), "green")
    data = io.BytesIO()
    image.save(data, format="PNG")
    asset = upload(clients["farmer"], data.getvalue())
    appended = post(
        clients["farmer"],
        f"/records/{receipt['record_id']}/corrections",
        command(expected_version=2, mode="ATTACHMENTS_ONLY", reason="仅补附件", append_asset_ids=[asset]),
        200,
    )
    assert appended["calculation_snapshots"] == corrected["calculation_snapshots"], (
        "attachments copy frozen original result/inputs/correction and formula version"
    )
    assert (
        clients["farmer"].get(ORG_PATH + f"/units/{u}/workspace").json()["data"]["quantity"]["count"]
        == "110.000"
    )
    post(
        clients["farmer"],
        f"/records/{receipt['record_id']}/voids",
        command(expected_version=3, reason="本机撤销测试"),
        200,
    )
    history = clients["farmer"].get(ORG_PATH + f"/records/{receipt['record_id']}/revisions")
    assert history.status_code == 200
    values = history.json()["data"]["items"]
    assert values[0]["calculation_snapshots"] == receipt["calculation_snapshots"]
    assert values[1]["calculation_snapshots"] == corrected["calculation_snapshots"]
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        with pytest.raises(psycopg.Error, match="immutable"), c.transaction():
            c.execute(
                "UPDATE farm.reference_calculations SET engine_version=%s WHERE revision_id=%s",
                ("bad", receipt["revision_id"]),
            )
        with pytest.raises(psycopg.Error, match="foreign key"), c.transaction():
            c.execute(
                "INSERT INTO farm.reference_calculations(revision_id,organization_id,engine_version) "
                "VALUES(%s,%s,'invalid')",
                (values[-1]["revision_id"], I["other_organization_id"]),
            )


def test_source_intake_replay_partial_transfer_later_supplement_acl_and_receipt_filter(clients, make_actor):
    # 第三期起场长默认没有“模板”“参考公式”（全公司共用配置），按个人调整多给
    actor, membership = make_actor(granted=["templates.create", "templates.publish", "formulas.configure"])
    template_id, version = template(actor)
    a, b, c = unit(clients), unit(clients), unit(clients)
    s, stock_body = stock(clients, a, when="2026-10-01T08:00:00+08:00")
    first = post(
        clients["farmer"],
        "/production/events",
        command(
            event_type="TRANSFER",
            source={"cycle_id": s["cycle_id"], "count": "40"},
            destinations=[{"unit_id": b, "count": "40"}],
            occurred_at="2026-10-02T08:00:00+08:00",
        ),
    )
    post(
        clients["farmer"],
        "/production/events",
        command(
            event_type="SUPPLEMENT",
            cycle_id=s["cycle_id"],
            batch_id=s["batch_id"],
            count="10",
            occurred_at="2026-10-03T08:00:00+08:00",
        ),
    )
    b_workspace = clients["farmer"].get(ORG_PATH + f"/units/{b}/workspace").json()["data"]
    assert len(b_workspace["source_intakes"]) == 1, (
        "A later supplement cannot join B earlier transfer context"
    )
    post(
        clients["farmer"],
        "/production/events",
        command(
            event_type="TRANSFER",
            source={"cycle_id": b_workspace["current_cycle"]["cycle_id"], "count": "20"},
            destinations=[{"unit_id": c, "count": "20"}],
            occurred_at="2026-10-04T08:00:00+08:00",
        ),
    )
    cw = clients["farmer"].get(ORG_PATH + f"/units/{c}/workspace").json()["data"]
    source = cw["source_intakes"][0]
    assert (
        source["initial_count"] == "100.000"
        and source["initial_quantity_basis"] == "ORIGINAL_INTAKE_NOT_CURRENT"
    )
    command_body = command(
        event_type="OBSERVATION",
        cycle_id=cw["current_cycle"]["cycle_id"],
        occurred_at="2026-10-05T08:00:00+08:00",
        template_ref={"template_id": template_id, "version": version},
        extra_values={"rate": "2"},
        calculation_corrections=[
            {
                "field_key": "initialReference",
                "intake_id": source["intake_id"],
                "corrected_value": "190",
                "reason": "原来源200参考调整为190",
            }
        ],
    )
    stored = post(actor, "/production/events", command_body)
    assert (
        next(row for row in stored["calculation_snapshots"] if row["field_key"] == "initialReference")[
            "calculated_value"
        ]
        == "200.000"
    )
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as conn:
        conn.execute(
            "UPDATE farm.company_memberships SET scope_mode='SCOPED',version=version+1 "
            "WHERE membership_id=%s",
            (membership,),
        )
        conn.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "VALUES(%s,%s,%s,(SELECT user_id FROM farm.company_memberships WHERE membership_id=%s))",
            (I["organization_id"], membership, c, membership),
        )
    preview = post(
        actor,
        f"/templates/{template_id}/calculate",
        {
            "version": version,
            "event_type": "OBSERVATION",
            "cycle_id": cw["current_cycle"]["cycle_id"],
            "occurred_at": "2026-10-05T08:00:00+08:00",
            "extra_values": {"rate": "2"},
        },
        200,
    )
    assert (
        preview["source_intakes"][0]["age_days"] == 5
        and preview["source_intakes"][0]["initial_count"] is None
    )
    for path in [f"/records/{stored['record_id']}", f"/sync/receipts/{command_body['client_command_id']}"]:
        response = actor.get(ORG_PATH + path)
        assert response.status_code == 200, response.text
        ref = next(
            row
            for row in response.json()["data"]["calculation_snapshots"]
            if row["field_key"] == "initialReference"
        )
        assert all(
            ref[key] is None
            for key in ["calculated_value", "corrected_value", "effective_value", "correction_reason"]
        )
        assert ref["error_code"] == "SOURCE_INPUT_FORBIDDEN"
    revisions = actor.get(ORG_PATH + f"/records/{stored['record_id']}/revisions").json()["data"]["items"]
    assert (
        next(row for row in revisions[0]["calculation_snapshots"] if row["field_key"] == "initialReference")[
            "calculated_value"
        ]
        is None
    )
    source_read = actor.get(
        ORG_PATH + f"/units/{c}/source-intakes",
        params={"occurred_at": "2026-10-05T08:00:00+08:00", "cycle_id": cw["current_cycle"]["cycle_id"]},
    )
    assert source_read.status_code == 200 and source_read.json()["data"]["source_intakes"][0]["age_days"] == 5
    assert source_read.json()["data"]["source_intakes"][0]["initial_count"] is None
    original = clients["farmer"].get(ORG_PATH + f"/records/{s['record_id']}").json()["data"]["payload"]
    original["occurred_at"] = "2026-10-03T07:00:00+08:00"
    post(
        clients["farmer"],
        f"/records/{s['record_id']}/corrections",
        command(expected_version=1, reason="纠正初放发生时间，晚于原转出", production=original),
        200,
    )
    changed_context = post(
        clients["farmer"],
        f"/templates/{template_id}/calculate",
        {
            "version": version,
            "event_type": "OBSERVATION",
            "cycle_id": cw["current_cycle"]["cycle_id"],
            "occurred_at": "2026-10-05T08:00:00+08:00",
            "extra_values": {"rate": "2"},
        },
        200,
    )
    assert changed_context["source_context"]["state"] == "UNKNOWN" and not changed_context["source_intakes"]
    # 撤销有效上游转塘后，下游事实仍在，但不能继续冒认其来源初始量。
    post(
        clients["farmer"],
        f"/records/{first['record_id']}/voids",
        command(expected_version=1, reason="本机模拟上游来源撤销"),
        200,
    )
    after = post(
        clients["farmer"],
        f"/templates/{template_id}/calculate",
        {
            "version": version,
            "event_type": "OBSERVATION",
            "cycle_id": cw["current_cycle"]["cycle_id"],
            "occurred_at": "2026-10-05T08:00:00+08:00",
            "extra_values": {"rate": "2"},
        },
        200,
    )
    assert after["source_context"]["state"] == "UNKNOWN" and not after["source_intakes"]


def test_plain_no_formula_record_history_and_reserved_named_extra_fields_still_work(clients):
    s, _ = stock(clients)
    tid = post(clients["admin"], "/templates", command(name="普通字段同名测试", category="AQUACULTURE"))[
        "template_id"
    ]
    keys = ["source_intakes", "calculation_snapshots", "revision_id"]
    post(
        clients["admin"],
        f"/templates/{tid}/versions",
        command(
            expected_version=0, fields=[{"key": key, "label": key, "value_type": "STRING"} for key in keys]
        ),
    )
    plain = post(
        clients["farmer"],
        "/production/events",
        command(
            event_type="OBSERVATION",
            cycle_id=s["cycle_id"],
            occurred_at="2026-10-15T10:00:00+08:00",
            template_ref={"template_id": tid, "version": 1},
            extra_values={key: "现场普通文字" for key in keys},
        ),
    )
    response = clients["farmer"].get(ORG_PATH + f"/records/{plain['record_id']}")
    assert (
        response.status_code == 200
        and response.json()["data"]["payload"]["extra_values"]["source_intakes"] == "现场普通文字"
    )
    history = clients["farmer"].get(ORG_PATH + f"/records/{plain['record_id']}/revisions")
    assert history.status_code == 200 and history.json()["data"]["items"][0]["calculation_snapshots"] == []


def test_supplement_and_formula_preview_cannot_reference_hidden_same_station_batch(clients, make_actor):
    a, b = unit(clients), unit(clients)
    sa, _ = stock(clients, a)
    sb, _ = stock(clients, b)
    actor, _ = make_actor(scope="SCOPED", units=[a])
    tid, version = template(clients["admin"])
    body = command(
        event_type="SUPPLEMENT",
        cycle_id=sa["cycle_id"],
        batch_id=sb["batch_id"],
        count="10",
        occurred_at="2026-10-15T12:00:00+08:00",
    )
    response = actor.post(ORG_PATH + "/production/events", json=body)
    assert response.status_code == 404, response.text
    response = actor.post(
        ORG_PATH + f"/templates/{tid}/calculate",
        json={
            "version": version,
            "event_type": "SUPPLEMENT",
            "cycle_id": sa["cycle_id"],
            "batch_id": sb["batch_id"],
            "count": "10",
            "occurred_at": "2026-10-15T12:00:00+08:00",
            "extra_values": {"rate": "2"},
        },
    )
    assert response.status_code == 404, response.text
    assert (
        clients["farmer"].get(ORG_PATH + f"/units/{a}/workspace").json()["data"]["quantity"]["count"]
        == "100.000"
    )
    visible = post(
        actor, "/production/events", {**body, "client_command_id": str(uuid4()), "batch_id": sa["batch_id"]}
    )
    assert visible["batch_id"] == sa["batch_id"]


def test_cancelled_initial_source_cannot_be_revived_by_new_supplement_or_preview(clients):
    first, _ = stock(clients)
    active, _ = stock(clients)
    post(
        clients["farmer"],
        f"/records/{first['record_id']}/voids",
        command(expected_version=1, reason="撤销错误初放"),
        200,
    )
    tid, version = template(clients["admin"])
    body = command(
        event_type="SUPPLEMENT",
        cycle_id=active["cycle_id"],
        batch_id=first["batch_id"],
        count="10",
        occurred_at="2026-10-15T12:00:00+08:00",
    )
    response = clients["farmer"].post(ORG_PATH + "/production/events", json=body)
    assert response.status_code == 409 and response.json()["error"]["reason_code"] == "DEPENDENCY_VOIDED"
    response = clients["farmer"].post(
        ORG_PATH + f"/templates/{tid}/calculate",
        json={
            "version": version,
            "event_type": "SUPPLEMENT",
            "cycle_id": active["cycle_id"],
            "batch_id": first["batch_id"],
            "occurred_at": body["occurred_at"],
            "count": "10",
            "extra_values": {"rate": "2"},
        },
    )
    assert response.status_code == 409 and response.json()["error"]["reason_code"] == "DEPENDENCY_VOIDED"
    assert clients["farmer"].get(ORG_PATH + f"/batches/{first['batch_id']}").status_code == 200
