"""仅主任务分配的delivery副本；须等独占PG窗口后显式配置双DSN。"""

import hashlib
import io
import os
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from psycopg.conninfo import conninfo_to_dict
from test_production_scenario_audit_close import Scene

from huahai_iot_farm import create_farm_app


@pytest.fixture
def opening_scene(tmp_path, request):
    names = ("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_OPENING_API_DSN_FILE")
    if not all(os.environ.get(name) for name in names):
        pytest.skip("等待主任务独占PG窗口及delivery副本双DSN；不回落其他库")
    database = os.environ.get("HUAI_OPENING_AUDIT_DBNAME", "")
    port = os.environ.get("HUAI_FARM_REHEARSAL_PORT", "")
    assert database == "huahai_farm_audit_photo_alias_delivery_20261108"
    assert port == "55241"
    assert not any(os.environ.get(name) for name in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS"))
    owner_dsn, api_dsn = [Path(os.environ[name]).read_text().strip() for name in names]
    settings = [conninfo_to_dict(dsn) for dsn in (owner_dsn, api_dsn)]
    for setting in settings:
        assert setting.get("host") == "127.0.0.1" and setting.get("port") == port
        assert setting.get("dbname") == database
        assert not setting.get("service") and not setting.get("options")
        assert setting.get("hostaddr") in {None, "", "127.0.0.1"}
    assert settings[1].get("user") == "huahai_farm_api", "必须使用真实API LOGIN，不能SET ROLE或仅runtime"
    with psycopg.connect(api_dsn) as connection:
        proof = connection.execute(
            "SELECT session_user,current_user,rolcanlogin,rolsuper,rolbypassrls,"
            "row_security_active('farm.unit_cycles'::regclass),"
            "(SELECT oid FROM pg_database WHERE datname=current_database()) "
            "FROM pg_roles WHERE rolname=current_user"
        ).fetchone()
        assert proof == ("huahai_farm_api", "huahai_farm_api", True, False, False, True, 42369)
        request.node.user_properties.append(("database_role_proof", proof))
    ids = {key: str(uuid4()) for key in ("org", "user", "a", "b", "ga", "gb", "ua", "ub", "species")}
    request.node.user_properties.append(("synthetic_ids", ids))
    with psycopg.connect(owner_dsn) as owner:
        owner.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'首放API角色独立演练')",
            (ids["org"],),
        )
        owner.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids["org"],))
        owner.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'首放合成作者')",
                      (ids["user"],))
        owner.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY')", (ids["org"], ids["user"]),
        )
        for permission in ("iot.alerts.standard_configure", "iot.alerts.species_configure"):
            owner.execute(
                "INSERT INTO farm.member_permission_overrides"
                "(organization_id,membership_id,permission_code,allowed,updated_by) "
                "SELECT organization_id,membership_id,%s,true,%s FROM farm.company_memberships "
                "WHERE organization_id=%s AND user_id=%s",
                (permission, ids["user"], ids["org"], ids["user"]),
            )
        for key in ("a", "b"):
            owner.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
                "VALUES(%s,%s,%s,'首放API合成基地','AQUACULTURE')",
                (ids[key], ids["org"], "OPENING-" + ids[key][:8]),
            )
            owner.execute(
                "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',data_truth='TEST_ONLY' "
                "WHERE station_id=%s", (ids[key],),
            )
            owner.execute(
                "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone) "
                "VALUES(%s,%s,'Asia/Shanghai') ON CONFLICT(station_id) DO NOTHING", (ids[key], ids["org"]),
            )
            owner.execute(
                "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
                "VALUES(%s,%s,%s,'首放合成组')", (ids["g" + key], ids["org"], ids[key]),
            )
            owner.execute(
                "INSERT INTO farm.production_units"
                "(unit_id,organization_id,station_id,group_id,unit_type,name) "
                "VALUES(%s,%s,%s,%s,'POND','首放合成塘')",
                (ids["u" + key], ids["org"], ids[key], ids["g" + key]),
            )
        owner.execute(
            "INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit) "
            "VALUES(%s,%s,'AQUACULTURE','首放合成鱼种',%s,'尾')", (ids["species"], ids["org"], str(uuid4())),
        )
    app = create_farm_app(
        lambda: psycopg.connect(api_dsn), private_storage_root=tmp_path,
        local_test_mode=True, local_profiles={"opening": ids["user"]},
        load_alert_provider_from_environment=False,
    )
    prefix = "/api/iot/farm/v1"
    with TestClient(app) as client:
        login = client.post(prefix + "/auth/local-session", json={"profile": "opening"})
        assert login.status_code == 200, login.text
        client.headers["Authorization"] = "Bearer " + login.json()["data"]["access_token"]
        selected = client.post(prefix + "/auth/company-context", json={"organization_id": ids["org"]})
        assert selected.status_code == 200, selected.text
        client.headers["Authorization"] = "Bearer " + selected.json()["data"]["access_token"]
        scene = Scene(client, prefix + "/organizations/" + ids["org"], ids["ua"], ids["species"], ids["ga"])
        yield scene, ids


def workspace(scene, unit):
    return scene.get(f"/units/{unit}/workspace")


def cycle(scene, unit, cycle_id):
    return next(row for row in scene.get(f"/units/{unit}/cycles")["items"] if row["cycle_id"] == cycle_id)


def test_stock_same_record_and_batch_move_restore_and_replay_once(opening_scene):
    scene, _ = opening_scene
    a, b = scene.unit, scene.add_unit()
    first, body = scene.event("STOCK", 1)
    moved, command = scene.correct(first, body, unit_id=b, cycle_id=first["cycle_id"])
    assert moved["record_id"] == first["record_id"] and moved["batch_id"] == first["batch_id"]
    assert cycle(scene, a, first["cycle_id"])["state"] == "VOIDED"
    replay = scene.expect(scene.client.post(
        scene.base + f"/records/{first['record_id']}/corrections", json=command,
    ))
    assert replay["replayed"] is True and replay["revision"] == 2
    current = scene.get(f"/records/{first['record_id']}")["payload"]
    restored, _ = scene.correct(moved, current, unit_id=a)
    assert restored["cycle_id"] == first["cycle_id"] and restored["revision"] == 3
    assert cycle(scene, a, first["cycle_id"])["state"] == "OPEN"
    assert cycle(scene, b, moved["cycle_id"])["state"] == "VOIDED"
    assert Decimal(workspace(scene, a)["quantity"]["count"]) == 100
    assert Decimal(workspace(scene, b)["quantity"]["count"]) == 0
    assert len(scene.get(f"/records/{first['record_id']}/revisions")["items"]) == 3
    scene.event("HARVEST", 5, cycle_id=first["cycle_id"], count="100")
    scene.event("CLOSE_CYCLE", 6, cycle_id=first["cycle_id"])
    assert cycle(scene, a, first["cycle_id"])["state"] == "CLOSED"
    batch = next(row for row in scene.get("/batches")["items"] if row["batch_id"] == first["batch_id"])
    assert batch["status"] == "COMPLETED" and batch["source_quantity"] is None


def test_multi_target_first_transfer_dates_earlier_later_and_replay(opening_scene):
    scene, _ = opening_scene
    b, c = scene.add_unit(), scene.add_unit()
    stock, _ = scene.event("STOCK", 1)
    first, _ = scene.event("TRANSFER", 3, source={"cycle_id": stock["cycle_id"], "count": "30"},
                           destinations=[{"unit_id": b, "count": "20"}, {"unit_id": c, "count": "10"}])
    ids = {unit: workspace(scene, unit)["current_cycle"]["cycle_id"] for unit in (b, c)}
    for day in (2, 4):
        current = scene.get(f"/records/{first['record_id']}")["payload"]
        result, command = scene.correct(first, current, occurred_at=f"2026-10-{day:02}T08:00:00Z")
        replay = scene.expect(scene.client.post(
            scene.base + f"/records/{first['record_id']}/corrections", json=command,
        ))
        assert replay["replayed"] is True and replay["revision"] == result["revision"]
        for unit, amount in ((b, 20), (c, 10)):
            state = workspace(scene, unit)
            assert state["current_cycle"]["cycle_id"] == ids[unit]
            assert state["current_cycle"]["opened_at"].startswith(f"2026-10-{day:02}")
            assert Decimal(state["quantity"]["count"]) == amount
    assert Decimal(workspace(scene, scene.unit)["quantity"]["count"]) == 70
    assert len(scene.get(f"/records/{first['record_id']}/revisions")["items"]) == 3
    d = scene.add_unit()
    current = scene.get(f"/records/{first['record_id']}")["payload"]
    moved, _ = scene.correct(first, current, destinations=[
        {"unit_id": d, "count": "20"}, {"cycle_id": ids[c], "count": "10"},
    ])
    assert cycle(scene, b, ids[b])["state"] == "VOIDED"
    d_cycle = workspace(scene, d)["current_cycle"]["cycle_id"]
    current = scene.get(f"/records/{first['record_id']}")["payload"]
    restored, command = scene.correct(moved, current, destinations=[
        {"unit_id": b, "count": "20"}, {"cycle_id": ids[c], "count": "10"},
    ])
    assert restored["revision"] == 5
    assert cycle(scene, b, ids[b])["state"] == "OPEN"
    assert cycle(scene, d, d_cycle)["state"] == "VOIDED"
    replay = scene.expect(scene.client.post(
        scene.base + f"/records/{first['record_id']}/corrections", json=command,
    ))
    assert replay["replayed"] is True and replay["revision"] == 5
    for day, unit, cycle_id, amount in ((5, scene.unit, stock["cycle_id"], 70),
                                        (6, b, ids[b], 20), (7, c, ids[c], 10)):
        scene.event("HARVEST", day, unit_id=unit, cycle_id=cycle_id, count=str(amount))
        scene.event("CLOSE_CYCLE", day, unit_id=unit, cycle_id=cycle_id)
        batch = next(row for row in scene.get("/batches")["items"] if row["batch_id"] == stock["batch_id"])
        assert batch["status"] == ("COMPLETED" if unit == c else "ACTIVE")


def test_stock_restore_conflict_and_cross_station_correction_rejected(opening_scene):
    scene, ids = opening_scene
    a, b = scene.unit, scene.add_unit()
    first, body = scene.event("STOCK", 1)
    moved, _ = scene.correct(first, body, unit_id=b, cycle_id=first["cycle_id"])
    newer, _ = scene.event("STOCK", 3)
    current = scene.get(f"/records/{first['record_id']}")["payload"]
    restored, _ = scene.correct(moved, current, unit_id=a)
    assert restored["cycle_id"] == first["cycle_id"]
    assert cycle(scene, a, first["cycle_id"])["state"] == "CONFLICT"
    assert cycle(scene, a, newer["cycle_id"])["state"] == "OPEN"
    bad = {"client_command_id": str(uuid4()), "expected_version": 3, "reason": "跨基地负例",
           "production": {**current, "unit_id": ids["ub"], "cycle_id": None}}
    response = scene.client.post(scene.base + f"/records/{first['record_id']}/corrections", json=bad)
    assert response.status_code == 422
    assert response.json()["error"]["reason_code"] == "CROSS_STATION_TRANSFER_NOT_SUPPORTED"
    assert scene.get(f"/records/{first['record_id']}")["record"]["current_version"] == 3


@pytest.mark.parametrize("manual_stop", [False, True])
def test_stock_move_restore_preserves_photo_latest_stage_and_explicit_stop(opening_scene, manual_stop):
    scene, ids = opening_scene
    fry, adult = str(uuid4()), str(uuid4())

    def write(method, path, body, expected=200):
        return scene.expect(scene.client.request(method, scene.base + path,
                            json={"client_command_id": str(uuid4()), **body}), expected)

    write("PUT", "/species-alert-standards", {
        "expected_version": 0, "reason": "独立合成阶段验证，不用于真实养殖", "standards": [
            {"standard_id": fry, "species_id": ids["species"], "stage_name": "合成鱼苗",
             "limits": [{"metric_code": 41206, "lower": "5", "upper": None}]},
            {"standard_id": adult, "species_id": ids["species"], "stage_name": "合成成鱼",
             "limits": [{"metric_code": 41206, "lower": "6", "upper": None}]},
        ],
    })
    first, body = scene.event("STOCK", 1, alert_standard_id=fry)
    path = f"/units/{scene.unit}/species-alerts"
    protection = scene.get(path)
    source = protection["current_protection"][0]
    write("POST", f"/units/{scene.unit}/species-stage-changes", {
        "expected_version": protection["version"], "reason": "记录实际进入合成成鱼阶段",
        "changes": [{"entry_id": source["entry_id"], "standard_id": adult, "active": True,
                     "active_intent": None, "precision": "INSTANT", "effective_at": "2026-10-02T08:00:00Z"}],
    })
    if manual_stop:
        protection = scene.get(path)
        write("PUT", path, {
            "expected_version": protection["version"], "reason": "人工明确停用本来源保护",
            "entries": [{"entry_id": source["entry_id"], "species_id": ids["species"],
                         "standard_id": adult, "active": False, "active_intent": "DEACTIVATE"}],
        })
    raw = io.BytesIO()
    Image.new("RGB", (4, 4), "green").save(raw, format="PNG")
    image = raw.getvalue()
    ticket = scene.expect(scene.client.post(scene.base + "/media/upload-tickets", json={
        "client_asset_id": str(uuid4()), "content_type": "image/png", "byte_size": len(image),
    }), 201)
    uploaded = scene.client.put(ticket["upload_url"], content=image, headers={"Content-Type": "image/png"})
    assert uploaded.status_code == 200
    write("POST", f"/media/{ticket['asset_id']}/complete", {"sha256": hashlib.sha256(image).hexdigest()})
    photo = write("POST", "/photos", {
        "asset_id": ticket["asset_id"], "capture_kind": "ALBUM", "capture_at": "2026-10-01T09:00:00Z",
        "time_source": "USER_REPORTED", "note": "原始合成照片",
    }, 201)
    photo_path = f"/photos/{photo['photo_id']}"
    write("POST", photo_path + "/corrections", {
        "expected_version": 1, "expected_assignment_version": 1, "reason": "人工确认原轮归属",
        "unit_id": scene.unit, "cycle_id": first["cycle_id"],
    })
    histories = {name: scene.get(photo_path + "/" + name)["items"] for name in
                 ("content-history", "assignment-history", "capture-date-history")}
    before = scene.get(photo_path)
    b = scene.add_unit()
    moved, _ = scene.correct(first, body, unit_id=b, cycle_id=first["cycle_id"])
    assert cycle(scene, scene.unit, first["cycle_id"])["state"] == "VOIDED"
    assert "CYCLE_VOIDED" in scene.get(photo_path)["cycle_date_issue_codes"]
    current = scene.get(f"/records/{first['record_id']}")["payload"]
    restored, _ = scene.correct(moved, current, unit_id=scene.unit)
    assert restored["cycle_id"] == first["cycle_id"]
    after = scene.get(photo_path)
    assert "CYCLE_VOIDED" not in after["cycle_date_issue_codes"]
    for key in ("asset_id", "capture_at", "capture_local_date", "time_zone", "note"):
        assert after[key] == before[key]
    for name, rows in histories.items():
        assert scene.get(photo_path + "/" + name)["items"] == rows
    latest = next(row for row in scene.get(path)["current_protection"]
                  if row["entry_id"] == source["entry_id"])
    assert latest["standard_id"] == adult and latest["active"] is (not manual_stop)
    assert latest["source_record_id"] == first["record_id"]
