"""只写本任务专库内全新公司/单元，绝不seed或重算已有照片。"""

import hashlib
import io
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from psycopg.conninfo import conninfo_to_dict

from huahai_iot_farm import create_farm_app

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "/api/iot/farm/v1"


@pytest.fixture
def scene(tmp_path):
    private = ROOT / ".local/farm-dev"
    rehearsal_owner = os.environ.get("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE")
    rehearsal_runtime = os.environ.get("HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE")
    assert bool(rehearsal_owner) == bool(rehearsal_runtime), "一次性演练必须同时指定两种受限连接文件"
    owner_path = Path(rehearsal_owner) if rehearsal_owner else private / "owner-dsn"
    runtime_path = Path(rehearsal_runtime) if rehearsal_runtime else private / "runtime-dsn"
    if not owner_path.exists() or not runtime_path.exists():
        pytest.skip("任务专用数据库未配置")
    owner = owner_path.read_text().strip()
    runtime = runtime_path.read_text().strip()
    for dsn in [owner, runtime]:
        info = conninfo_to_dict(dsn)
        if rehearsal_owner:
            assert info["dbname"].startswith("huahai_farm_audit_")
        else:
            assert info["dbname"] == "huahai_farm_local_20261015"
        expected_port = os.environ.get("HUAI_FARM_REHEARSAL_PORT", "55461") if rehearsal_owner else "55461"
        assert info["host"] == "127.0.0.1" and info["port"] == expected_port
    assert conninfo_to_dict(owner)["dbname"] == conninfo_to_dict(runtime)["dbname"]
    assert conninfo_to_dict(runtime)["user"] == "huahai_farm_runtime"
    ids = {key: str(uuid4()) for key in ["org", "user", "peer", "a", "b", "ga", "gb", "ua", "ub", "species"]}
    with psycopg.connect(owner) as c:
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'独立照片日期演练公司')",
            (ids["org"],),
        )
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids["org"],))
        for key, name in [("user", "照片测试作者"), ("peer", "照片共享查看者")]:
            c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)", (ids[key], name))
            c.execute(
                "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,%s,%s)",
                (
                    ids["org"],
                    ids[key],
                    "COMPANY_ADMIN" if key == "user" else "FARMER",
                    "ALL_COMPANY" if key == "user" else "SCOPED",
                ),
            )
        for key, zone in [("a", "Asia/Shanghai"), ("b", "America/New_York")]:
            c.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) VALUES(%s,%s,%s,%s,'AQUACULTURE')",
                (ids[key], ids["org"], "PHOTO-" + ids[key][:8], "照片日期基地" + key),
            )
            c.execute(
                "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',data_truth='TEST_ONLY' WHERE station_id=%s",
                (ids[key],),
            )
            c.execute(
                "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone) VALUES(%s,%s,%s)",
                (ids[key], ids["org"], zone),
            )
            c.execute(
                "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,'日期测试组')",
                (ids["g" + key], ids["org"], ids[key]),
            )
            c.execute(
                "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) VALUES(%s,%s,%s,%s,'POND',%s)",
                (ids["u" + key], ids["org"], ids[key], ids["g" + key], "日期测试塘" + key),
            )
        c.execute(
            "INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit) VALUES(%s,%s,'AQUACULTURE','日期测试草鱼','PHOTO-DATE-GRASS','尾')",
            (ids["species"], ids["org"]),
        )

    def connect():
        return psycopg.connect(runtime)

    app = create_farm_app(
        connect,
        private_storage_root=tmp_path,
        local_test_mode=True,
        local_profiles={"admin": ids["user"], "farmer": ids["peer"]},
    )
    base = PREFIX + "/organizations/" + ids["org"]
    clients = []
    for profile in ["admin", "farmer"]:
        client = TestClient(app)
        login = client.post(PREFIX + "/auth/local-session", json={"profile": profile})
        assert login.status_code == 200, login.text
        client.headers["Authorization"] = "Bearer " + login.json()["data"]["access_token"]
        selected = client.post(PREFIX + "/auth/company-context", json={"organization_id": ids["org"]})
        assert selected.status_code == 200, selected.text
        client.headers["Authorization"] = "Bearer " + selected.json()["data"]["access_token"]
        clients.append(client)

    def post(path, body, expected=201):
        if path != "/media/upload-tickets":
            body = {"client_command_id": str(uuid4()), **body}
        response = clients[0].post(base + path, json=body)
        assert response.status_code == expected, response.text
        return response.json()["data"]

    cycles = {}
    for key in ["a", "b"]:
        cycles[key] = post(
            "/production/events",
            {
                "event_type": "STOCK",
                "occurred_at": "2026-01-01T12:00:00Z",
                "unit_id": ids["u" + key],
                "species_id": ids["species"],
                "count": "10",
                "cycle_id": str(uuid4()),
            },
        )["cycle_id"]

    def photo(at=None, base_key=None, **metadata):
        buffer = io.BytesIO()
        Image.new("RGB", (4, 4), "green").save(buffer, format="PNG")
        raw = buffer.getvalue()
        ticket = post(
            "/media/upload-tickets",
            {"client_asset_id": str(uuid4()), "content_type": "image/png", "byte_size": len(raw)},
        )
        upload = clients[0].put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/png"})
        assert upload.status_code == 200, upload.text
        post("/media/" + ticket["asset_id"] + "/complete", {"sha256": hashlib.sha256(raw).hexdigest()}, 200)
        created = post(
            "/photos",
            {
                "asset_id": ticket["asset_id"],
                "capture_kind": "ALBUM",
                "capture_at": at,
                "time_source": "USER_REPORTED" if at else "UNKNOWN",
                **metadata,
            },
        )
        if base_key:
            post(
                "/photos/" + created["photo_id"] + "/corrections",
                {
                    "expected_version": 1,
                    "expected_assignment_version": 1,
                    "reason": "明确本次照片实际归属",
                    "unit_id": ids["u" + base_key],
                    "cycle_id": cycles[base_key],
                },
                200,
            )
        return created["photo_id"]

    return ids, owner_path, connect, clients, base, post, photo


def test_capture_day_freezes_and_only_explicit_correction_versions_it(scene):
    ids, _, _, clients, base, post, photo = scene
    at = "2026-10-15T16:30:00.123456Z"
    a, b = photo(at, "a"), photo(at, "b")

    def get(pid):
        response = clients[0].get(base + "/photos/" + pid)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    first = get(a)
    assert first["capture_local_date"] == "2026-10-16" and first["time_zone"] == "Asia/Shanghai"
    assert get(b)["capture_local_date"] == "2026-10-15"
    changed = clients[0].put(
        base + "/stations/" + ids["a"] + "/settings",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "business_timezone": "America/New_York",
        },
    )
    assert changed.status_code == 200, changed.text
    assert get(a)["capture_local_date"] == "2026-10-16"
    post(
        "/photos/" + a + "/corrections",
        {"expected_version": 2, "reason": "只补备注", "note": "不改日期"},
        200,
    )
    assert get(a)["date_version"] == first["date_version"]
    corrected_at = "2026-10-15T16:31:00.123456+00:00"
    command = {
        "client_command_id": str(uuid4()),
        "expected_version": 3,
        "reason": "明确更正拍摄时间依据",
        "capture_at": corrected_at,
        "time_source": "USER_REPORTED",
    }
    for _ in range(2):
        response = clients[0].post(base + "/photos/" + a + "/corrections", json=command)
        assert response.status_code == 200, response.text
    latest = get(a)
    assert latest["capture_local_date"] == "2026-10-15" and latest["time_zone"] == "America/New_York"
    history = clients[0].get(base + "/photos/" + a + "/capture-date-history").json()["data"]["items"]
    assert len(history) == 3 and history[1]["time_zone"] == "Asia/Shanghai"
    assert latest["date_version"] == 3 and latest["capture_at"].endswith(".123456+00:00")
    assert latest["capture_at"] == corrected_at


def test_day_filter_is_before_pagination_unknown_is_not_upload_date_and_photo_scope_stays_shared(scene):
    ids, _, connect, clients, base, _, photo = scene
    b = photo("2026-10-15T16:00:00Z", "a")
    later = photo("2026-10-15T16:01:00Z", "a")
    a = photo("2026-10-15T15:59:59.999999Z", "a")
    unknown = photo()
    first = clients[0].get(base + "/photos", params={"capture_date": "2026-10-16", "limit": 1}).json()["data"]
    assert [x["photo_id"] for x in first["items"]] == [later] and first["has_more"]
    second = (
        clients[0]
        .get(
            base + "/photos",
            params={"capture_date": "2026-10-16", "limit": 1, "cursor": first["next_cursor"]},
        )
        .json()["data"]
    )
    assert [x["photo_id"] for x in second["items"]] == [b] and not second["has_more"]
    assert (
        clients[0]
        .get(base + "/photos", params={"capture_date": "2026-10-15", "cursor": first["next_cursor"]})
        .status_code
        == 409
    )
    assert {x["date"] for x in first["date_options"]} == {"UNKNOWN", "2026-10-15", "2026-10-16"}
    absent = clients[0].get(base + "/photos", params={"capture_date": "UNKNOWN"}).json()["data"]["items"]
    assert [x["photo_id"] for x in absent] == [unknown] and absent[0]["capture_local_date"] is None
    assert clients[0].get(base + "/photos", params={"capture_date": "2026-02-30"}).status_code == 422
    peer = clients[1].get(base + "/photos", params={"unit_id": ids["ua"], "capture_date": "2026-10-15"})
    assert peer.status_code == 200 and peer.json()["data"]["items"][0]["photo_id"] == a
    assert clients[1].get(base + "/photos/" + a + "/capture-date-history").status_code == 200
    assert clients[1].get(base + "/units/" + ids["ua"] + "/workspace").status_code == 404
    with connect() as c:
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (ids["user"], ids["org"]),
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("INSERT INTO farm.photo_capture_date_revisions DEFAULT VALUES")
        c.rollback()
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (ids["user"], ids["org"]),
        )
        with pytest.raises(psycopg.errors.RaiseException, match="CAPTURE_DATE_IMMUTABLE"):
            c.execute("UPDATE farm.photo_records SET current_capture_date_id=NULL WHERE photo_id=%s", (b,))


def test_dst_days_use_frozen_base_zone(scene):
    _, _, _, clients, base, _, photo = scene
    before = photo("2026-03-08T04:59:59.999999Z", "b")
    after = photo("2026-03-08T05:00:00Z", "b")
    for pid, day in [(before, "2026-03-07"), (after, "2026-03-08")]:
        result = clients[0].get(base + "/photos/" + pid).json()["data"]
        assert result["capture_local_date"] == day and result["time_zone"] == "America/New_York"


def test_legacy_photo_is_not_backfilled_and_explicit_time_confirmation_is_a_new_basis(scene):
    ids, owner, connect, clients, base, post, photo = scene
    original = photo("2026-10-15T16:30:00Z", "a")
    pid, record, revision, assignment = [str(uuid4()) for _ in range(4)]
    with psycopg.connect(owner.read_text().strip()) as c:
        source = c.execute(
            "SELECT p.asset_id,a.cycle_id FROM farm.photo_records p JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id WHERE p.photo_id=%s",
            (original,),
        ).fetchone()
        c.execute(
            "INSERT INTO farm.business_records(record_id,organization_id,record_kind,original_author_id,current_revision_id,current_version) VALUES(%s,%s,'PHOTO',%s,%s,1)",
            (record, ids["org"], ids["user"], revision),
        )
        c.execute(
            "INSERT INTO farm.record_revisions(revision_id,organization_id,record_id,revision_no,operation,occurred_at,submitted_by,payload_hash,review_requirement) VALUES(%s,%s,%s,1,'CREATE','2026-10-15T16:30:00Z',%s,'independent-legacy-test','NONE')",
            (revision, ids["org"], record, ids["user"]),
        )
        c.execute(
            "INSERT INTO farm.photo_records(photo_id,organization_id,asset_id,record_id,capture_kind,capture_at,time_source) VALUES(%s,%s,%s,%s,'ALBUM','2026-10-15T16:30:00Z','USER_REPORTED')",
            (pid, ids["org"], source[0], record),
        )
        c.execute(
            "INSERT INTO farm.photo_content_revisions(revision_id,organization_id,photo_id,category_code,effective_capture_at,time_basis) VALUES(%s,%s,%s,'NORMAL','2026-10-15T16:30:00Z','USER_REPORTED')",
            (revision, ids["org"], pid),
        )
        c.execute(
            "INSERT INTO farm.photo_assignment_revisions(assignment_id,organization_id,photo_id,revision_id,assignment_version,station_id,unit_id,cycle_id,state,method,created_by) VALUES(%s,%s,%s,%s,1,%s,%s,%s,'UNIT_CYCLE','MANUAL',%s)",
            (assignment, ids["org"], pid, revision, ids["a"], ids["ua"], source[1], ids["user"]),
        )
        c.execute(
            "UPDATE farm.photo_records SET current_assignment_id=%s WHERE photo_id=%s", (assignment, pid)
        )

    def read():
        return clients[0].get(base + "/photos/" + pid).json()["data"]

    assert read()["capture_local_date"] is None and read()["capture_date_basis"] == "LEGACY_UNCONFIRMED"
    post(
        "/photos/" + pid + "/corrections",
        {"expected_version": 1, "reason": "既有照片只补备注", "note": "不追算日期"},
        200,
    )
    assert read()["capture_local_date"] is None
    assert clients[0].get(base + "/photos/" + pid + "/capture-date-history").json()["data"]["items"] == []
    with connect() as c:
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (ids["user"], ids["org"]),
        )
        newer = str(uuid4())
        c.execute(
            "INSERT INTO farm.photo_assignment_revisions(assignment_id,organization_id,photo_id,assignment_version,station_id,unit_id,cycle_id,state,method) SELECT %s,organization_id,photo_id,2,station_id,unit_id,cycle_id,state,'AUTO' FROM farm.photo_assignment_revisions WHERE assignment_id=%s",
            (newer, assignment),
        )
        c.execute("UPDATE farm.photo_records SET current_assignment_id=%s WHERE photo_id=%s", (newer, pid))
        assert (
            c.execute("SELECT farm.freeze_photo_capture_date(%s,'AUTO_ASSIGN')", (pid,)).fetchone()[0] is None
        )
    assert read()["current_capture_date_id"] is None
    with connect() as c:
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (ids["user"], ids["org"]),
        )
        with pytest.raises(psycopg.errors.RaiseException, match="SCOPE_FORBIDDEN"):
            c.execute("SELECT farm.freeze_photo_capture_date(%s,'EXPLICIT_CORRECTION')", (pid,))
    post(
        "/photos/" + pid + "/corrections",
        {
            "expected_version": 2,
            "reason": "本人明确确认拍摄时间及归属依据",
            "capture_at": "2026-10-15T16:30:00Z",
            "time_source": "USER_REPORTED",
            "expected_assignment_version": 2,
            "unit_id": ids["ua"],
            "cycle_id": str(source[1]),
        },
        200,
    )
    assert read()["capture_local_date"] == "2026-10-16" and read()["date_version"] == 1


def test_capture_date_failure_rolls_back_photo_head_and_history(scene):
    _, _, _, clients, base, _, photo = scene
    pid = photo("2026-10-15T16:30:00Z", "a")
    original = clients[0].get(base + "/photos/" + pid).json()["data"]
    history = clients[0].get(base + "/photos/" + pid + "/capture-date-history").json()["data"]["items"]
    response = clients[0].post(
        base + "/photos/" + pid + "/corrections",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": 2,
            "reason": "拒绝换算后越界日期而不是写半条修订",
            "capture_at": "9999-12-31T23:00:00Z",
            "time_source": "USER_REPORTED",
        },
    )
    assert response.status_code == 422, response.text
    current = clients[0].get(base + "/photos/" + pid).json()["data"]
    assert (
        current["current_version"] == original["current_version"]
        and current["capture_at"] == original["capture_at"]
    )
    assert (
        clients[0].get(base + "/photos/" + pid + "/capture-date-history").json()["data"]["items"] == history
    )


def test_unique_frozen_geometry_can_confirm_base_before_a_cycle_exists(scene):
    ids, _, _, clients, base, post, photo = scene
    u = post("/units", {"group_id": ids["ga"], "unit_type": "POND", "name": "独立无轮次照片塘"})["unit_id"]
    post(
        "/units/" + u + "/geometry-versions",
        {
            "expected_version": 1,
            "coordinate_system": "WGS84",
            "polygon": [[120, 30], [120.002, 30], [120.002, 30.002], [120, 30.002], [120, 30]],
            "valid_from": "2026-01-01T00:00:00Z",
            "accuracy_m": "1",
            "source": "独立合成照片日期范围",
        },
        200,
    )
    pid = photo(
        "2026-10-15T16:30:00Z", latitude=30.001, longitude=120.001, coordinate_system="WGS84", accuracy_m="1"
    )
    first = clients[0].get(base + "/photos/" + pid).json()["data"]
    assert first["assignment_state"] == "UNIT_ONLY" and first["cycle_id"] is None
    assert first["unit_id"] == u
    assert first["capture_date_station_id"] == ids["a"] and first["capture_local_date"] == "2026-10-16"
    changed = clients[0].put(
        base + "/stations/" + ids["a"] + "/settings",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "business_timezone": "America/New_York",
        },
    )
    assert changed.status_code == 200, changed.text
    post(
        "/production/events",
        {
            "event_type": "STOCK",
            "unit_id": u,
            "cycle_id": str(uuid4()),
            "species_id": ids["species"],
            "count": "5",
            "occurred_at": "2026-10-14T00:00:00Z",
        },
    )
    final = clients[0].get(base + "/photos/" + pid).json()["data"]
    assert final["assignment_state"] == "UNIT_ONLY" and final["unit_id"] == u
    assert final["cycle_id"] is None and final["current_assignment_id"] == first["current_assignment_id"]
    assert final["time_zone"] == "Asia/Shanghai" and final["capture_local_date"] == "2026-10-16"
    assert final["date_version"] == first["date_version"]


def test_capture_date_catalog_cannot_be_shadowed_by_a_callers_temporary_view(scene):
    ids, _, connect, clients, base, _, photo = scene
    pid = photo("2026-10-15T16:30:00Z")
    with connect() as c:
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (ids["user"], ids["org"]),
        )
        c.execute("CREATE TEMP VIEW pg_timezone_names AS SELECT 'Fake/Zone'::text AS name")
        c.execute("GRANT SELECT ON pg_temp.pg_timezone_names TO huahai_farm_photo_date_owner")
        cycle = c.execute(
            "SELECT cycle_id FROM farm.unit_cycles WHERE unit_id=%s AND state='OPEN'", (ids["ua"],)
        ).fetchone()[0]
        assignment = str(uuid4())
        c.execute(
            "INSERT INTO farm.photo_assignment_revisions(assignment_id,organization_id,photo_id,assignment_version,station_id,unit_id,cycle_id,state,method) VALUES(%s,%s,%s,2,%s,%s,%s,'UNIT_CYCLE','AUTO')",
            (assignment, ids["org"], pid, ids["a"], ids["ua"], cycle),
        )
        c.execute(
            "UPDATE farm.photo_records SET current_assignment_id=%s WHERE photo_id=%s", (assignment, pid)
        )
        c.execute("SELECT farm.freeze_photo_capture_date(%s,'AUTO_ASSIGN')", (pid,))
    result = clients[0].get(base + "/photos/" + pid).json()["data"]
    assert result["capture_local_date"] == "2026-10-16" and result["time_zone"] == "Asia/Shanghai"
