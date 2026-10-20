"""仅独立空塘观察审计库：真实HTTP/PG，不调用微信或设备。"""

import hashlib
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from psycopg.conninfo import conninfo_to_dict

from huahai_iot_farm import create_farm_app, overview, structure_move
from huahai_iot_farm.repository import PostgresFarmRepository

ROOT = Path(__file__).resolve().parents[2]


def dsn(role):
    path = ROOT / ".local/empty-observation" / (role + "-dsn")
    if not path.exists():
        pytest.skip("独立空塘观察审计库未配置")
    value = path.read_text().strip()
    config = conninfo_to_dict(value)
    assert config["dbname"].startswith("huahai_farm_audit_empty_observation_")
    assert config["host"] == "127.0.0.1" and config["port"] == "55461"
    if role == "runtime":
        assert config["user"] == "huahai_farm_runtime"
    return value


@pytest.fixture
def scene(tmp_path):
    ids = {key: uuid4() for key in ["org", "owner", "peer", "station", "group", "group2", "a", "b", "fish"]}
    with psycopg.connect(dsn("owner")) as c:
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'空塘观察合成公司')", (ids["org"],)
        )
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids["org"],))
        for key, role, scope in [("owner", "COMPANY_ADMIN", "ALL_COMPANY"), ("peer", "FARMER", "SCOPED")]:
            c.execute(
                "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)",
                (ids[key], "空塘观察合成" + key),
            )
            c.execute(
                "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
                "VALUES(%s,%s,%s,%s)",
                (ids["org"], ids[key], role, scope),
            )
        c.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (ids["org"], ids["owner"], ids["owner"]),
        )
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'合成基地','AQUACULTURE')",
            (ids["station"], ids["org"], str(ids["station"])),
        )
        c.execute(
            "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',data_truth='TEST_ONLY' "
            "WHERE station_id=%s",
            (ids["station"],),
        )
        c.execute(
            "INSERT INTO farm.site_settings(organization_id,station_id,business_timezone) "
            "VALUES(%s,%s,'Asia/Shanghai')",
            (ids["org"], ids["station"]),
        )
        for key in ["group", "group2"]:
            c.execute(
                "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
                "VALUES(%s,%s,%s,%s)",
                (ids[key], ids["org"], ids["station"], key),
            )
        for key in ["a", "b"]:
            c.execute(
                "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,"
                "unit_type,name,code) VALUES(%s,%s,%s,%s,'POND',%s,%s)",
                (ids[key], ids["org"], ids["station"], ids["group"], "合成" + key + "塘", key),
            )
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "SELECT %s,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (ids["org"], ids["a"], ids["owner"], ids["org"], ids["peer"]),
        )
        c.execute(
            "INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit) "
            "VALUES(%s,%s,'AQUACULTURE','合成鱼','fish','尾')",
            (ids["fish"], ids["org"]),
        )
    runtime = dsn("runtime")
    repo = PostgresFarmRepository(lambda: psycopg.connect(runtime))
    app = create_farm_app(
        lambda: psycopg.connect(runtime),
        private_storage_root=tmp_path,
        local_test_mode=True,
        local_profiles={"admin": ids["owner"], "farmer": ids["peer"]},
    )
    prefix = "/api/iot/farm/v1"
    path = prefix + "/organizations/" + str(ids["org"])
    clients = {}
    for key, profile in [("owner", "admin"), ("peer", "farmer")]:
        client = TestClient(app, client=("127.0.0.1", 50100))
        token = client.post(prefix + "/auth/local-session", json={"profile": profile}).json()["data"][
            "access_token"
        ]
        client.headers["Authorization"] = "Bearer " + token
        response = client.post(prefix + "/auth/company-context", json={"organization_id": str(ids["org"])})
        assert response.status_code == 200
        client.headers["Authorization"] = "Bearer " + response.json()["data"]["access_token"]
        clients[key] = client

    def request(method, suffix, body=None, who="owner", expected=200):
        response = clients[who].request(method, path + suffix, json=body)
        assert response.status_code == expected, response.json()
        return response.json().get("data", response.json().get("error"))

    request.clients = clients
    yield ids, repo, request
    for client in clients.values():
        client.close()


def observation(ids, **values):
    return {
        "client_command_id": str(uuid4()),
        "record_id": str(uuid4()),
        "event_type": "OBSERVATION",
        "unit_id": str(ids["a"]),
        "occurred_at": datetime.now(UTC).isoformat(),
        "note": "本地合成现场观察，不是真实养殖作业",
        **values,
    }


def counts(ids):
    with psycopg.connect(dsn("owner")) as c:
        return tuple(
            c.execute(
                "SELECT count(*) FROM farm." + table + " WHERE organization_id=%s", (ids["org"],)
            ).fetchone()[0]
            for table in ["unit_cycles", "batch_profiles", "unit_quantity_entries"]
        )


def test_empty_pond_http_observation_idempotency_review_read_paths_and_void(scene):
    ids, _, request = scene
    body = observation(ids)
    saved = request("POST", "/production/events", body, "peer", 201)
    assert saved["cycle_id"] is None and saved["review_status"] == "PENDING"
    replay = request("POST", "/production/events", body, "peer", 201)
    assert replay["replayed"] and replay["revision_id"] == saved["revision_id"]
    assert counts(ids) == (0, 0, 0)
    record = request("GET", "/records/" + saved["record_id"], who="peer")
    assert record["payload"]["unit_id"] == str(ids["a"]) and record["payload"]["cycle_id"] is None
    line = record["production_lines"][0]
    assert line["cycle_id"] is None and line["unit_id"] == str(ids["a"])
    assert line["frozen_group_id"] == str(ids["group"]) and line["group_context_basis"] == "PERIOD_FROZEN"
    listing = request("GET", "/production/events?unit_id=" + str(ids["a"]))["items"]
    assert len(listing) == 1 and listing[0]["primary_cycle_id"] is None
    assert listing[0]["unit_id"] == str(ids["a"])
    assert request("GET", "/units/" + str(ids["a"]) + "/daily-totals")["items"][0]["event_count"] == 1
    queue = request("GET", "/review-queue")["items"]
    assert any(row["record_id"] == saved["record_id"] for row in queue)
    request(
        "POST",
        "/records/" + saved["record_id"] + "/reviews",
        {"client_command_id": str(uuid4()), "revision": 1, "decision": "VERIFIED"},
    )
    request(
        "POST",
        "/records/" + saved["record_id"] + "/voids",
        {"client_command_id": str(uuid4()), "expected_version": 1, "reason": "撤销合成观察"},
        "peer",
    )
    detail = request("GET", "/records/" + saved["record_id"], who="peer")
    assert detail["record"]["operation"] == "VOID" and detail["revision"] == 2
    assert len(request("GET", "/records/" + saved["record_id"] + "/revisions")["items"]) == 2
    assert counts(ids) == (0, 0, 0)


def test_later_backdated_stock_does_not_bind_existing_observation_or_note_correction(scene):
    ids, _, request = scene
    body = observation(ids)
    saved = request("POST", "/production/events", body, expected=201)
    stock = request(
        "POST",
        "/production/events",
        {
            "client_command_id": str(uuid4()),
            "event_type": "STOCK",
            "unit_id": str(ids["a"]),
            "species_id": str(ids["fish"]),
            "count": "100",
            "occurred_at": (datetime.fromisoformat(body["occurred_at"]) - timedelta(seconds=1)).isoformat(),
        },
        expected=201,
    )
    template = uuid4()
    with psycopg.connect(dsn("owner")) as c:
        c.execute(
            "INSERT INTO farm.form_templates(template_id,organization_id,category,name,current_version) "
            "VALUES(%s,%s,'AQUACULTURE','合成观察参考',1)",
            (template, ids["org"]),
        )
        c.execute(
            "INSERT INTO farm.form_template_versions(template_id,organization_id,version,created_by,"
            "content_hash) VALUES(%s,%s,1,%s,'synthetic')",
            (template, ids["org"], ids["owner"]),
        )
    preview = request(
        "POST",
        "/templates/" + str(template) + "/calculate",
        {
            "record_id": saved["record_id"],
            "event_type": "OBSERVATION",
            "version": 1,
            "unit_id": str(ids["a"]),
            "occurred_at": body["occurred_at"],
        },
    )
    assert preview["source_intakes"] == [] and preview["source_context"]["state"] == "EMPTY"
    request(
        "POST",
        "/templates/" + str(template) + "/calculate",
        {
            "record_id": saved["record_id"],
            "event_type": "OBSERVATION",
            "version": 1,
            "cycle_id": stock["cycle_id"],
            "occurred_at": body["occurred_at"],
        },
        expected=422,
    )
    detail = request("GET", "/records/" + saved["record_id"])
    assert detail["payload"]["cycle_id"] is None
    cycle_only = {k: v for k, v in detail["payload"].items() if k != "unit_id"}
    request(
        "POST",
        "/records/" + saved["record_id"] + "/corrections",
        {
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "reason": "省unit不能给旧观察补绑",
            "production": {**cycle_only, "cycle_id": stock["cycle_id"], "note": "只改合成备注"},
        },
        expected=422,
    )
    corrected = {**detail["payload"], "note": "仅更正合成备注，不重归轮次"}
    request(
        "POST",
        "/records/" + saved["record_id"] + "/corrections",
        {
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "reason": "更正合成备注",
            "production": corrected,
        },
    )
    assert request("GET", "/records/" + saved["record_id"])["payload"]["cycle_id"] is None
    request(
        "POST",
        "/records/" + saved["record_id"] + "/voids",
        {"client_command_id": str(uuid4()), "expected_version": 1, "reason": "旧版本不能撤销"},
        expected=409,
    )
    request(
        "POST",
        "/records/" + saved["record_id"] + "/voids",
        {"client_command_id": str(uuid4()), "expected_version": 2, "reason": "撤销更正后的合成观察"},
    )
    new = request("POST", "/production/events", observation(ids), expected=201)
    assert new["cycle_id"] == stock["cycle_id"]
    assert counts(ids) == (1, 1, 1)


def test_late_observation_matches_closed_cycle_by_actual_time_but_gap_stays_cycleless(scene):
    ids, _, request = scene
    now = datetime.now(UTC)
    stock = request(
        "POST",
        "/production/events",
        {
            "client_command_id": str(uuid4()),
            "event_type": "STOCK",
            "unit_id": str(ids["a"]),
            "species_id": str(ids["fish"]),
            "count": "100",
            "occurred_at": (now - timedelta(days=10)).isoformat(),
        },
        expected=201,
    )
    for event, days, extra in [("HARVEST", 6, {"count": "100"}), ("CLOSE_CYCLE", 5, {})]:
        request(
            "POST",
            "/production/events",
            {
                "client_command_id": str(uuid4()),
                "event_type": event,
                "cycle_id": stock["cycle_id"],
                "occurred_at": (now - timedelta(days=days)).isoformat(),
                **extra,
            },
            expected=201,
        )
    late = request(
        "POST",
        "/production/events",
        observation(ids, occurred_at=(now - timedelta(days=7)).isoformat()),
        expected=201,
    )
    assert late["cycle_id"] == stock["cycle_id"]
    gap = request(
        "POST",
        "/production/events",
        observation(ids, occurred_at=(now - timedelta(days=4)).isoformat()),
        expected=201,
    )
    assert gap["cycle_id"] is None and counts(ids) == (1, 1, 2)


def test_cycleless_observation_permission_scope_replay_and_other_operations_keep_guards(scene):
    ids, _, request = scene
    request("POST", "/production/events", observation(ids, unit_id=str(ids["b"])), "peer", 404)
    body = observation(ids)
    saved = request("POST", "/production/events", body, "peer", 201)
    with psycopg.connect(dsn("owner")) as c:
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
            "allowed,updated_by) SELECT %s,membership_id,'production.observation',false,%s "
            "FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (ids["org"], ids["owner"], ids["org"], ids["peer"]),
        )
    request("POST", "/production/events", body, "peer", 403)
    request(
        "POST",
        "/records/" + saved["record_id"] + "/voids",
        {"client_command_id": str(uuid4()), "expected_version": 1, "reason": "已撤权不许撤销"},
        "peer",
        403,
    )
    for event, extra in [
        ("HARVEST", {"count": "1"}),
        ("MORTALITY", {"count": "1"}),
        ("CLOSE_CYCLE", {}),
        ("SUPPLEMENT", {"count": "1", "batch_id": str(uuid4())}),
        (
            "FEED",
            {
                "feeds": [
                    {
                        "issue_line_id": str(uuid4()),
                        "source_binding_revision_id": str(uuid4()),
                        "lot_id": str(uuid4()),
                        "quantity_kg": "1",
                    }
                ]
            },
        ),
    ]:
        request(
            "POST",
            "/production/events",
            {**observation(ids, unit_id=str(ids["b"])), "event_type": event, **extra},
            expected=409,
        )
    request("POST", "/production/events", observation(ids, cycle_id=str(uuid4())), expected=409)
    request(
        "POST",
        "/production/events",
        {
            "client_command_id": str(uuid4()),
            "event_type": "TRANSFER",
            "occurred_at": datetime.now(UTC).isoformat(),
            "source": {"unit_id": str(ids["b"]), "cycle_id": str(uuid4()), "count": "1"},
            "destinations": [{"unit_id": str(ids["a"]), "count": "1"}],
        },
        expected=409,
    )
    assert counts(ids) == (0, 0, 0)


def test_cycleless_group_snapshot_statistics_and_current_pond_authorization(scene):
    ids, repo, request = scene
    saved = request("POST", "/production/events", observation(ids), "peer", 201)
    repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: structure_move.move(
            tx,
            ids["a"],
            structure_move.UnitGroupMove(
                client_command_id=uuid4(), expected_version=1, group_id=ids["group2"], reason="合成换组"
            ),
        ),
    )
    detail = request("GET", "/records/" + saved["record_id"], who="peer")
    assert detail["production_lines"][0]["frozen_group_id"] == str(ids["group"])
    for key, count in [("group", 1), ("group2", 0)]:
        value = repo.run(ids["owner"], ids["org"], lambda tx, key=key: overview.read(tx, group_id=ids[key]))
        assert value["modules"]["production"]["today_event_count"] == count
        assert value["modules"]["review"]["pending_count"] == count
    with psycopg.connect(dsn("owner")) as c:
        c.execute(
            "DELETE FROM farm.member_scopes WHERE organization_id=%s AND unit_id=%s", (ids["org"], ids["a"])
        )
    request("GET", "/records/" + saved["record_id"], who="peer", expected=404)
    request("GET", "/records/" + saved["record_id"] + "/revisions", who="peer", expected=404)
    assert counts(ids) == (0, 0, 0)


def test_cycleless_view_rls_and_schema_only_allow_observation_without_cycle(scene, tmp_path):
    ids, repo, request = scene
    other = globals()["scene"].__wrapped__(tmp_path / "foreign")
    foreign, _, foreign_request = next(other)
    try:
        foreign_record = foreign_request("POST", "/production/events", observation(foreign), expected=201)
        request("GET", "/records/" + foreign_record["record_id"], expected=404)
        hidden = repo.run(
            ids["owner"],
            ids["org"],
            lambda tx: tx.one(
                "SELECT count(*) AS n FROM farm.production_record_locations WHERE organization_id=%s",
                (foreign["org"],),
            ),
        )
        assert hidden["n"] == 0
        saved = request("POST", "/production/events", observation(ids), expected=201)
        with psycopg.connect(dsn("owner")) as c:
            assert c.execute(
                "SELECT reloptions FROM pg_class WHERE oid='farm.production_record_locations'::regclass"
            ).fetchone()[0] == ["security_invoker=true"]
            with pytest.raises(psycopg.errors.NotNullViolation), c.transaction():
                c.execute(
                    "INSERT INTO farm.production_event_lines(organization_id,station_id,revision_id,"
                    "cycle_id,direction,measurement_basis) VALUES(%s,%s,%s,NULL,'OBSERVATION','REPORTED')",
                    (ids["org"], ids["station"], saved["revision_id"]),
                )
            for event_type, target, expected_error in [
                ("MORTALITY", ids["a"], psycopg.errors.CheckViolation),
                ("OBSERVATION", foreign["a"], psycopg.errors.ForeignKeyViolation),
            ]:
                with pytest.raises(expected_error), c.transaction():
                    record, revision = uuid4(), uuid4()
                    c.execute(
                        "INSERT INTO farm.business_records(record_id,organization_id,record_kind,"
                        "original_author_id) VALUES(%s,%s,%s,%s)",
                        (record, ids["org"], event_type, ids["owner"]),
                    )
                    c.execute(
                        "INSERT INTO farm.record_revisions(revision_id,organization_id,record_id,"
                        "revision_no,operation,occurred_at,submitted_by,payload_hash,review_requirement) "
                        "VALUES(%s,%s,%s,1,'CREATE',now(),%s,'synthetic','NONE')",
                        (revision, ids["org"], record, ids["owner"]),
                    )
                    c.execute(
                        "INSERT INTO farm.production_events(revision_id,organization_id,station_id,"
                        "event_type,observation_unit_id,observation_measurement_basis) "
                        "VALUES(%s,%s,%s,%s,%s,'REPORTED')",
                        (revision, ids["org"], ids["station"], event_type, target),
                    )
    finally:
        next(other, None)


def test_cycleless_observation_attachment_only_correction_keeps_unit_group_and_history(scene):
    ids, _, request = scene
    saved = request("POST", "/production/events", observation(ids), expected=201)
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "green").save(buffer, format="PNG")
    raw = buffer.getvalue()
    ticket = request(
        "POST",
        "/media/upload-tickets",
        {
            "client_asset_id": str(uuid4()),
            "content_type": "image/png",
            "byte_size": len(raw),
        },
        expected=201,
    )
    upload = request.clients["owner"].put(
        ticket["upload_url"], content=raw, headers={"Content-Type": "image/png"}
    )
    assert upload.status_code == 200
    request(
        "POST",
        "/media/" + ticket["asset_id"] + "/complete",
        {
            "client_command_id": str(uuid4()),
            "sha256": hashlib.sha256(raw).hexdigest(),
        },
    )
    request(
        "POST",
        "/records/" + saved["record_id"] + "/corrections",
        {
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "mode": "ATTACHMENTS_ONLY",
            "reason": "合成附件后补",
            "append_asset_ids": [ticket["asset_id"]],
        },
    )
    detail = request("GET", "/records/" + saved["record_id"])
    assert detail["revision"] == 2 and detail["payload"]["cycle_id"] is None
    assert detail["payload"]["unit_id"] == str(ids["a"])
    assert detail["payload"]["attachments"] == [ticket["asset_id"]]
    assert detail["production_lines"][0]["frozen_group_id"] == str(ids["group"])
    assert len(request("GET", "/records/" + saved["record_id"] + "/revisions")["items"]) == 2
    assert counts(ids) == (0, 0, 0)


def test_correcting_observation_pond_or_time_uses_corrected_context_without_new_cycles(scene):
    ids, _, request = scene
    body = observation(ids)
    first = request("POST", "/production/events", body, "peer", 201)
    when = datetime.fromisoformat(body["occurred_at"])
    stock = request(
        "POST",
        "/production/events",
        {
            "client_command_id": str(uuid4()),
            "event_type": "STOCK",
            "unit_id": str(ids["b"]),
            "species_id": str(ids["fish"]),
            "count": "100",
            "occurred_at": (when - timedelta(days=2)).isoformat(),
        },
        expected=201,
    )
    original = request("GET", "/records/" + first["record_id"], who="peer")["payload"]
    # 只改备注不能夹带另一个cycle；新塘仍需独立通过当前塘权限。
    request(
        "POST",
        "/records/" + first["record_id"] + "/corrections",
        {
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "reason": "不能自动补绑",
            "production": {**original, "cycle_id": stock["cycle_id"], "note": "合成备注"},
        },
        expected=422,
    )
    move_body = {**{k: v for k, v in original.items() if k != "unit_id"}, "cycle_id": stock["cycle_id"]}
    request(
        "POST",
        "/records/" + first["record_id"] + "/corrections",
        {
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "reason": "合成更正塘",
            "production": move_body,
        },
        "peer",
        404,
    )
    moved = request(
        "POST",
        "/records/" + first["record_id"] + "/corrections",
        {
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "reason": "合成更正塘",
            "production": move_body,
        },
    )
    assert moved["cycle_id"] == stock["cycle_id"]
    detail = request("GET", "/records/" + first["record_id"])
    assert detail["production_lines"][0]["unit_id"] == str(ids["b"])
    # 原payload仍携带旧cycle；更正实际时间时不能让旧cycle钉住新时间。
    gap_body = {**detail["payload"], "occurred_at": (when - timedelta(days=3)).isoformat()}
    gap = request(
        "POST",
        "/records/" + first["record_id"] + "/corrections",
        {
            "client_command_id": str(uuid4()),
            "expected_version": 2,
            "reason": "合成更正时间至空档",
            "production": gap_body,
        },
    )
    assert gap["cycle_id"] is None
    detail = request("GET", "/records/" + first["record_id"])
    assert detail["payload"]["unit_id"] == str(ids["b"])
    restored = request(
        "POST",
        "/records/" + first["record_id"] + "/corrections",
        {
            "client_command_id": str(uuid4()),
            "expected_version": 3,
            "reason": "合成更正时间至旧轮内",
            "production": {**detail["payload"], "occurred_at": body["occurred_at"]},
        },
    )
    assert restored["cycle_id"] == stock["cycle_id"]
    assert len(request("GET", "/records/" + first["record_id"] + "/revisions")["items"]) == 4
    with psycopg.connect(dsn("owner")) as c:
        rows = c.execute(
            "SELECT r.revision_no,e.primary_cycle_id,e.observation_unit_id "
            "FROM farm.record_revisions r JOIN farm.production_events e USING(revision_id) "
            "WHERE r.organization_id=%s AND r.record_id=%s ORDER BY r.revision_no",
            (ids["org"], first["record_id"]),
        ).fetchall()
    assert [(r[0], r[1] is None, str(r[2]) if r[2] else None) for r in rows] == [
        (1, True, str(ids["a"])),
        (2, False, None),
        (3, True, str(ids["b"])),
        (4, False, None),
    ]
    assert counts(ids) == (1, 1, 1)
    current = request("GET", "/records/" + first["record_id"])
    request(
        "POST",
        "/records/" + first["record_id"] + "/corrections",
        {
            "client_command_id": str(uuid4()),
            "expected_version": 4,
            "reason": "合成更正回原塘",
            "production": {**current["payload"], "unit_id": str(ids["a"])},
        },
    )
    # 原作者只有A权限，不能用已知ID读取含B修订的完整历史；与列表ACL相同。
    request("GET", "/records/" + first["record_id"], who="peer", expected=404)
    request("GET", "/records/" + first["record_id"] + "/revisions", who="peer", expected=404)
