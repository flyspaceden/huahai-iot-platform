"""完整验收新专库：真实受限LOGIN和ASGI，禁止回落日常或正式库。"""

import hashlib
import io
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
import test_opening_corrections_postgres as opening_cases
import test_production_scenario_audit_close as production_cases
from fastapi.testclient import TestClient
from PIL import Image
from psycopg.conninfo import conninfo_to_dict
from test_production_scenario_audit_close import Scene

from huahai_iot_farm import create_farm_app

test_full_transfer_dates_and_replay = (
    opening_cases.test_multi_target_first_transfer_dates_earlier_later_and_replay
)
test_full_restore_photo_and_assignment = (
    opening_cases.test_stock_move_restore_preserves_photo_assignment_and_histories
)
test_full_stock_move_restore = opening_cases.test_stock_same_record_and_batch_move_restore_and_replay_once
test_full_historical_close_replay = (
    production_cases.test_historical_close_correction_after_next_round_keeps_both_rounds_and_replays_once
)
test_full_overlapping_close_correction = (
    production_cases.test_close_correction_with_real_overlap_keeps_facts_and_marks_both_rounds
)
test_full_earlier_close_keeps_harvest = (
    production_cases.test_earlier_close_correction_keeps_already_recorded_harvest_and_marks_date_difference
)
test_full_void_close_preserves_new_round = (
    production_cases.test_void_historical_close_still_preserves_new_round_and_restores_conflict
)
test_full_mixed_sources_and_late_destination = (
    production_cases.test_continuous_mixed_sources_split_harvest_mortality_closure_and_late_destination
)


@pytest.fixture
def full_scene(tmp_path, request):
    names = ("HUAI_FULL_ACCEPTANCE_OWNER_DSN_FILE", "HUAI_FULL_ACCEPTANCE_API_DSN_FILE")
    if not all(os.environ.get(name) for name in names):
        pytest.skip("等待本轮完整验收专库与明确的双身份连接，不回落旧库")
    database = os.environ["HUAI_FULL_ACCEPTANCE_DATABASE"]
    port = os.environ["HUAI_FULL_ACCEPTANCE_PORT"]
    oid = int(os.environ["HUAI_FULL_ACCEPTANCE_OID"])
    assert database.startswith("huahai_farm_audit_")
    assert not any(os.environ.get(k) for k in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS"))
    owner_dsn, api_dsn = [Path(os.environ[name]).read_text().strip() for name in names]
    for dsn in (owner_dsn, api_dsn):
        settings = conninfo_to_dict(dsn)
        assert settings.get("host") == "127.0.0.1" and settings.get("port") == port
        assert settings.get("dbname") == database
        assert not settings.get("service") and not settings.get("options")
        assert settings.get("hostaddr") in {None, "", "127.0.0.1"}
    assert conninfo_to_dict(api_dsn)["user"] == "huahai_farm_api"
    with psycopg.connect(api_dsn) as connection:
        proof = connection.execute(
            "SELECT session_user,current_user,rolcanlogin,rolsuper,rolbypassrls,"
            "row_security_active('farm.unit_cycles'::regclass),"
            "(SELECT oid FROM pg_database WHERE datname=current_database()) "
            "FROM pg_roles WHERE rolname=current_user"
        ).fetchone()
        assert proof == ("huahai_farm_api", "huahai_farm_api", True, False, False, True, oid)
        request.node.user_properties.append(("database_role_proof", proof))
    ids = {key: str(uuid4()) for key in ("org", "user", "station", "group", "unit", "species")}
    with psycopg.connect(owner_dsn) as owner:
        owner.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
            (ids["org"], "完整逻辑验收合成公司"),
        )
        owner.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids["org"],))
        owner.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)",
            (ids["user"], "完整逻辑验收业务人员"),
        )
        owner.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY')",
            (ids["org"], ids["user"]),
        )
        for permission in ("iot.alerts.standard_configure", "iot.alerts.species_configure"):
            owner.execute(
                "INSERT INTO farm.member_permission_overrides"
                "(organization_id,membership_id,permission_code,allowed,updated_by) "
                "SELECT organization_id,membership_id,%s,true,%s FROM farm.company_memberships "
                "WHERE organization_id=%s AND user_id=%s",
                (permission, ids["user"], ids["org"], ids["user"]),
            )
        owner.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,%s,'AQUACULTURE')",
            (ids["station"], ids["org"], "FULL-" + ids["station"], "完整逻辑验收基地"),
        )
        owner.execute(
            "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',"
            "data_truth='TEST_ONLY' WHERE station_id=%s",
            (ids["station"],),
        )
        owner.execute(
            "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone) "
            "VALUES(%s,%s,'Asia/Shanghai') ON CONFLICT(station_id) DO NOTHING",
            (ids["station"], ids["org"]),
        )
        owner.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
            "VALUES(%s,%s,%s,%s)",
            (ids["group"], ids["org"], ids["station"], "完整逻辑验收组"),
        )
        owner.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,"
            "unit_type,name) VALUES(%s,%s,%s,%s,'POND',%s)",
            (ids["unit"], ids["org"], ids["station"], ids["group"], "完整逻辑验收塘"),
        )
        owner.execute(
            "INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit) "
            "VALUES(%s,%s,'AQUACULTURE',%s,%s,'尾')",
            (ids["species"], ids["org"], "完整逻辑验收鱼种", "FULL-" + ids["species"]),
        )
    app = create_farm_app(
        lambda: psycopg.connect(api_dsn),
        private_storage_root=tmp_path,
        local_test_mode=True,
        local_profiles={"admin": ids["user"]},
    )
    with TestClient(app) as client:
        prefix = "/api/iot/farm/v1"
        login = client.post(prefix + "/auth/local-session", json={"profile": "admin"})
        assert login.status_code == 200, login.text
        client.headers["Authorization"] = "Bearer " + login.json()["data"]["access_token"]
        context = client.post(prefix + "/auth/company-context", json={"organization_id": ids["org"]})
        assert context.status_code == 200, context.text
        client.headers["Authorization"] = "Bearer " + context.json()["data"]["access_token"]
        request.node.user_properties.append(("synthetic_company", ids["org"]))
        yield (
            Scene(client, prefix + "/organizations/" + ids["org"], ids["unit"], ids["species"], ids["group"]),
            ids,
            Path(os.environ[names[0]]),
        )


@pytest.fixture
def opening_scene(full_scene):
    scene, ids, _ = full_scene
    return scene, ids


@pytest.fixture
def production_scene(full_scene):
    return full_scene[0]


def linked_test_photo(scene, unit_id, cycle_id, capture_at="2026-10-02T09:00:00Z"):
    content = io.BytesIO()
    Image.new("RGB", (4, 4), "green").save(content, format="PNG")
    raw = content.getvalue()
    ticket = scene.expect(
        scene.client.post(
            scene.base + "/media/upload-tickets",
            json={
                "client_asset_id": str(uuid4()),
                "content_type": "image/png",
                "byte_size": len(raw),
            },
        ),
        201,
    )
    response = scene.client.put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/png"})
    assert response.status_code == 200, response.text
    scene.expect(
        scene.client.post(
            scene.base + f"/media/{ticket['asset_id']}/complete",
            json={
                "client_command_id": str(uuid4()),
                "sha256": hashlib.sha256(raw).hexdigest(),
            },
        )
    )
    picture = scene.expect(
        scene.client.post(
            scene.base + "/photos",
            json={
                "client_command_id": str(uuid4()),
                "asset_id": ticket["asset_id"],
                "capture_kind": "ALBUM",
                "capture_at": capture_at,
                "time_source": "USER_REPORTED" if capture_at else "UNKNOWN",
                "note": "完整转塘验收合成照片，非现场资料",
            },
        ),
        201,
    )
    scene.expect(
        scene.client.post(
            scene.base + f"/photos/{picture['photo_id']}/corrections",
            json={
                "client_command_id": str(uuid4()),
                "expected_version": 1,
                "expected_assignment_version": 1,
                "reason": "模拟验收确认最初转入轮次",
                "unit_id": unit_id,
                "cycle_id": cycle_id,
            },
        )
    )
    return scene.get(f"/photos/{picture['photo_id']}")


def test_full_same_command_concurrent_purchase_has_one_ledger_and_changed_replay_is_rejected(full_scene):
    s, _, _ = full_scene
    warehouse = s.expect(
        s.client.post(
            s.base + "/warehouses",
            json={
                "client_command_id": str(uuid4()),
                "name": "完整并发验收总仓",
                "warehouse_type": "COMPANY",
            },
        ),
        201,
    )["warehouse_id"]
    product = s.expect(
        s.client.post(
            s.base + "/feed-products",
            json={
                "client_command_id": str(uuid4()),
                "name": "完整并发验收饲料",
                "brand": "合成",
            },
        ),
        201,
    )["product_id"]
    lot = s.expect(
        s.client.post(
            s.base + "/feed-lots",
            json={
                "client_command_id": str(uuid4()),
                "product_id": product,
                "lot_number": str(uuid4()),
            },
        ),
        201,
    )["lot_id"]
    body = {
        "client_command_id": str(uuid4()),
        "document_type": "PURCHASE",
        "occurred_at": datetime.now(UTC).isoformat(),
        "lines": [{"lot_id": lot, "quantity_kg": "100", "to_warehouse_id": warehouse}],
    }
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(
            executor.map(lambda _: s.client.post(s.base + "/inventory/documents", json=body), range(2))
        )
    results = [s.expect(response, 201) for response in responses]
    assert len({row["record_id"] for row in results}) == 1
    assert sorted(row["replayed"] for row in results) == [False, True]
    balances = s.expect(s.client.get(s.base + "/inventory/balances", params={"lot_id": lot}))["items"]
    assert len(balances) == 1 and Decimal(balances[0]["quantity_kg"]) == 100
    ledger = s.expect(
        s.client.get(
            s.base + "/inventory/ledger",
            params={
                "revision_id": results[0]["revision_id"],
            },
        )
    )["items"]
    assert len(ledger) == 1 and Decimal(ledger[0]["quantity_delta_kg"]) == 100
    altered = {**body, "lines": [{**body["lines"][0], "quantity_kg": "101"}]}
    conflict = s.client.post(s.base + "/inventory/documents", json=altered)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["reason_code"] == "COMMAND_PAYLOAD_CONFLICT"
    assert s.expect(s.client.get(s.base + "/inventory/balances", params={"lot_id": lot}))["items"] == balances


def test_full_two_origins_mixed_only_weight_transfer_and_each_destination_close(full_scene):
    s, _, _ = full_scene
    second, mixed, final = s.add_unit(), s.add_unit(), s.add_unit()
    first_stock, _ = s.event("STOCK", 1, count="100", weight_kg="20", supplier_name="来源甲")
    second_stock, _ = s.event("STOCK", 2, unit_id=second, count="80", weight_kg="16", supplier_name="来源乙")
    for origin, count, weight in [(first_stock, "40", "8"), (second_stock, "30", "6")]:
        s.event(
            "TRANSFER",
            3,
            source={"cycle_id": origin["cycle_id"], "count": count, "weight_kg": weight},
            destinations=[{"unit_id": mixed, "count": count, "weight_kg": weight}],
        )
    current = s.get(f"/units/{mixed}/workspace")
    origins = {first_stock["batch_id"], second_stock["batch_id"]}
    assert {row["batch_id"] for row in current["source_batches"]} == origins
    assert Decimal(current["quantity"]["count"]) == 70
    mixed_cycle = current["current_cycle"]["cycle_id"]
    s.event("MORTALITY", 4, unit_id=mixed, cycle_id=mixed_cycle, count="5")
    s.event("HARVEST", 4, unit_id=mixed, cycle_id=mixed_cycle, count="10", weight_kg="2")
    assert Decimal(s.get(f"/units/{mixed}/workspace")["quantity"]["count"]) == 55
    s.event(
        "TRANSFER",
        5,
        source={"cycle_id": mixed_cycle, "weight_kg": "1"},
        destinations=[{"unit_id": final, "weight_kg": "1"}],
    )
    last = s.get(f"/units/{final}/workspace")
    assert last["quantity"]["count"] is None
    assert Decimal(last["quantity"]["weight_kg"]) == 1
    assert {row["batch_id"] for row in last["source_batches"]} == origins
    assert s.get(f"/units/{mixed}/workspace")["quantity"]["count"] is None
    final_cycle = last["current_cycle"]["cycle_id"]
    destinations = [
        (s.unit, first_stock["cycle_id"]),
        (second, second_stock["cycle_id"]),
        (mixed, mixed_cycle),
    ]
    for unit, cycle in destinations:
        s.event("CLOSE_CYCLE", 6, unit_id=unit, cycle_id=cycle)
        status = {row["batch_id"]: row["status"] for row in s.get("/batches")["items"]}
        assert all(status[identifier] == "ACTIVE" for identifier in origins)
    s.event("CLOSE_CYCLE", 7, unit_id=final, cycle_id=final_cycle)
    status = {row["batch_id"]: row["status"] for row in s.get("/batches")["items"]}
    assert all(status[identifier] == "COMPLETED" for identifier in origins)


def test_full_future_actual_commands_leave_no_record_receipt_or_ledger(full_scene):
    s, ids, owner_path = full_scene
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    bodies = [
        (
            "/production/events",
            {"event_type": "STOCK", "unit_id": s.unit, "species_id": s.species, "count": "100"},
        ),
        (
            "/inventory/documents",
            {
                "document_type": "PURCHASE",
                "lines": [
                    {
                        "lot_id": str(uuid4()),
                        "quantity_kg": "100",
                        "to_warehouse_id": str(uuid4()),
                    }
                ],
            },
        ),
        (
            "/material-allocations",
            {
                "issue_line_id": str(uuid4()),
                "source_binding_revision_id": str(uuid4()),
                "allocations": [{"unit_id": s.unit, "quantity_kg": "10"}],
            },
        ),
    ]
    tables = ("business_records", "command_receipts", "inventory_ledger", "production_events")
    with psycopg.connect(owner_path.read_text().strip()) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        before = {
            table: connection.execute(
                f"SELECT count(*) FROM farm.{table} WHERE organization_id=%s", (ids["org"],)
            ).fetchone()[0]
            for table in tables
        }
    for path, body in bodies:
        response = s.client.post(
            s.base + path,
            json={
                **body,
                "client_command_id": str(uuid4()),
                "occurred_at": future,
            },
        )
        assert response.status_code == 422, response.text
        assert response.json()["error"]["message"] == "实际发生时间不能晚于当前时间，请核对后再提交"
    with psycopg.connect(owner_path.read_text().strip()) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        after = {
            table: connection.execute(
                f"SELECT count(*) FROM farm.{table} WHERE organization_id=%s", (ids["org"],)
            ).fetchone()[0]
            for table in tables
        }
    assert after == before


@pytest.mark.parametrize("newer_round", [False, True])
def test_full_first_transfer_retarget_restore_keeps_original_cycle_and_new_round_conflict(
    full_scene,
    newer_round,
):
    s, _, _ = full_scene
    original_target, corrected_target = s.add_unit(), s.add_unit()
    stock, _ = s.event("STOCK", 1)
    transfer, body = s.event(
        "TRANSFER",
        2,
        source={"cycle_id": stock["cycle_id"], "count": "30"},
        destinations=[{"unit_id": original_target, "count": "30"}],
    )
    original_cycle = s.get(f"/units/{original_target}/workspace")["current_cycle"]["cycle_id"]
    picture = linked_test_photo(s, original_target, original_cycle)
    corrected, command = s.correct(
        transfer, body, destinations=[{"unit_id": corrected_target, "count": "30"}]
    )
    old_cycles = s.get(f"/units/{original_target}/cycles")["items"]
    assert next(row for row in old_cycles if row["cycle_id"] == original_cycle)["state"] == "VOIDED"
    assert s.get(f"/units/{original_target}/workspace")["current_cycle"] is None
    paused_photo = s.get(f"/photos/{picture['photo_id']}")
    assert paused_photo["cycle_id"] == original_cycle
    assert "CYCLE_VOIDED" in paused_photo["cycle_date_issue_codes"]
    if newer_round:
        replacement, _ = s.event("STOCK", 4, unit_id=original_target, count="20")
    current_body = s.get(f"/records/{transfer['record_id']}")["payload"]
    restored, restore_command = s.correct(
        corrected, current_body, destinations=[{"unit_id": original_target, "count": "30"}]
    )
    replay = s.expect(
        s.client.post(s.base + f"/records/{transfer['record_id']}/corrections", json=restore_command)
    )
    assert replay["revision_id"] == restored["revision_id"] and replay["replayed"]
    old_cycles = s.get(f"/units/{original_target}/cycles")["items"]
    original = next(row for row in old_cycles if row["cycle_id"] == original_cycle)
    assert original["state"] == ("CONFLICT" if newer_round else "OPEN")
    if newer_round:
        assert any(row["cycle_id"] == replacement["cycle_id"] for row in old_cycles)
        assert "CYCLE_DATE_OVERLAP" in original["date_issue_codes"]
        assert any(row["reason_code"] == "CYCLE_DATE_OVERLAP" for row in restored["discrepancies"])
    assert len(s.get(f"/records/{transfer['record_id']}/revisions")["items"]) == 3
    final_photo = s.get(f"/photos/{picture['photo_id']}")
    fields = (
        "asset_id",
        "capture_at",
        "capture_local_date",
        "time_zone",
        "current_assignment_id",
        "cycle_id",
    )
    for field in fields:
        assert final_photo[field] == picture[field]
    assert final_photo["cycle_date_state"] == ("NEEDS_REVIEW" if newer_round else "CLEAR")
    s.expect(
        s.client.post(
            s.base + f"/photos/{picture['photo_id']}/corrections",
            json={
                "client_command_id": str(uuid4()),
                "expected_version": final_photo["current_version"],
                "reason": "只清除合成照片备注",
                "note": "",
            },
        )
    )
    cleared = s.get(f"/photos/{picture['photo_id']}")
    assert cleared["note"] == ""
    for field in fields:
        assert cleared[field] == final_photo[field]
    s.expect(
        s.client.post(
            s.base + f"/photos/{picture['photo_id']}/corrections",
            json={
                "client_command_id": str(uuid4()),
                "expected_version": cleared["current_version"],
                "reason": "合成验收明确更正拍摄时间",
                "capture_at": "2026-10-05T09:00:00Z",
                "time_source": "USER_REPORTED",
            },
        )
    )
    corrected_photo = s.get(f"/photos/{picture['photo_id']}")
    assert corrected_photo["unit_id"] == original_target
    assert corrected_photo["capture_local_date"] == "2026-10-05"
    assert corrected_photo["assignment_state"] == ("UNIT_ONLY" if newer_round else "UNIT_CYCLE")
    assert corrected_photo["cycle_id"] == (None if newer_round else original_cycle)


def test_full_unknown_photo_stays_pond_only_until_explicit_time_correction_and_can_return_unknown(full_scene):
    s, _, _ = full_scene
    photo = linked_test_photo(s, s.unit, None, capture_at=None)
    assert photo["assignment_state"] == "UNIT_ONLY" and photo["cycle_id"] is None
    assert photo["capture_local_date"] is None
    stock, _ = s.event("STOCK", 1)
    after_stock = s.get(f"/photos/{photo['photo_id']}")
    assert after_stock["current_assignment_id"] == photo["current_assignment_id"]
    assert after_stock["assignment_state"] == "UNIT_ONLY" and after_stock["cycle_id"] is None
    path = f"/photos/{photo['photo_id']}/corrections"
    s.expect(
        s.client.post(
            s.base + path,
            json={
                "client_command_id": str(uuid4()),
                "expected_version": after_stock["current_version"],
                "reason": "合成验收补足准确时间",
                "capture_at": "2026-10-02T09:00:00Z",
                "time_source": "USER_REPORTED",
            },
        )
    )
    known = s.get(f"/photos/{photo['photo_id']}")
    assert known["assignment_state"] == "UNIT_CYCLE" and known["cycle_id"] == stock["cycle_id"]
    assert known["capture_local_date"] == "2026-10-02" and known["time_zone"] == "Asia/Shanghai"
    s.expect(
        s.client.post(
            s.base + path,
            json={
                "client_command_id": str(uuid4()),
                "expected_version": known["current_version"],
                "reason": "合成验收明确时间仍未知",
                "capture_at": None,
                "time_source": "UNKNOWN",
            },
        )
    )
    unknown = s.get(f"/photos/{photo['photo_id']}")
    assert unknown["assignment_state"] == "UNIT_ONLY" and unknown["cycle_id"] is None
    assert unknown["unit_id"] == s.unit and unknown["capture_local_date"] is None
