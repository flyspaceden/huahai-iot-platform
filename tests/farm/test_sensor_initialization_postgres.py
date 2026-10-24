"""101 opt-in专用clone：正常IAM与TEST_ONLY签名ACK/真实采集适配器，不连硬件/发送器。"""

# ruff: noqa: F401,F811 -- 显式先guard，禁止旧fixture日常库fallback。
import hashlib
import json
import os
import secrets
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb
from test_collection_postgres import activate_synthetic_gateway
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene

from huahai_iot.config_dispatch import ConfigAck, GatewayHello, build_config_manifest
from huahai_iot.mqtt_v2 import crc16
from huahai_iot.mqtt_v2_storage import ChannelMQTTStore, process_channel_once
from huahai_iot.sensor_configuration import Template
from huahai_iot_admin import AdminSettings, create_admin_app, hash_admin_password
from huahai_iot_admin.config_dispatch_repository import ConfigDispatchRepository
from huahai_iot_admin.function_permissions import FunctionPermissionService, PostgresFunctionPermissionStore
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.sensor_catalog import canonical_template, template_sha256

PREFIX = "/api/iot/admin/v1"


def admin_connection_file():
    guarded_connections()
    path = os.environ.get("HUAI_FARM_REHEARSAL_ADMIN_DSN_FILE")
    if not path:
        pytest.skip("仅显式101专用clone管理员连接")
    path = Path(path)
    mode = path.lstat()
    assert stat.S_ISREG(mode.st_mode) and mode.st_uid == os.getuid() and not mode.st_mode & 0o077
    value = path.read_text().strip()
    info = conninfo_to_dict(value)
    assert info.get("host") == "127.0.0.1" and info.get("port") == "55461"
    assert (
        info.get("dbname", "").startswith("huahai_farm_audit_pond_context_")
        and info.get("user") == "huahai_admin_login"
    )
    assert not info.get("service")
    return value


def setup_sensor_initial_scene(s, *, admin_dsn):
    """只生成本场景新ID；可由父任务受控私有GUIfixture复用，不输出密码。"""
    ids = {key: str(uuid4()) for key in ("actor", "business", "login", "gateway", "point")}
    password = secrets.token_urlsafe(32)
    ids.update(org=s.ids["org"], base=s.ids["a"], unit=s.ids["ua"], node="initial-probe-" + uuid4().hex)
    template = Template.model_validate(
        dict(
            template_id="initial-" + uuid4().hex,
            version=1,
            source_ref="仅本地合成协议",
            blocks=[dict(block_id="water", function=3, start=0, count=1)],
            outputs=[
                dict(
                    channel_key="oxygen",
                    metric_code=41206,
                    unit="mg/L",
                    block_id="water",
                    register_offset=0,
                    data_type="u16",
                    byte_order="AB",
                    scale=0.1,
                )
            ],
        )
    )
    with s.owner() as c:
        assert c.execute(
            "SELECT to_regprocedure('admin_rpc.sensor_initial_create(jsonb,text,text,uuid)')"
        ).fetchone()[0]
        c.execute(
            (
                "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_"
                "status) VALUES(%s,%s,'本人新探头合成账号',%s,'ACTIVE','NOT_ENROLLED')"
            ),
            (ids["actor"], ids["login"], hash_admin_password(password)),
        )
        c.execute(
            (
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE ro"
                "le_code='VIEWER'"
            ),
            (ids["actor"],),
        )
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (ids["actor"], ids["org"]),
        )
        c.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
            (ids["actor"], ids["base"]),
        )
        c.execute(
            (
                "INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) VALUES(%s,"
                "'本人新探头合成账号',%s)"
            ),
            (ids["business"], ids["actor"]),
        )
        membership = c.execute(
            (
                "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VA"
                "LUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id"
            ),
            (ids["org"], ids["business"]),
        ).fetchone()[0]
        c.execute(
            (
                "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) VALU"
                "ES(%s,%s,%s,%s)"
            ),
            (ids["org"], membership, ids["unit"], s.ids["user"]),
        )
        grants = [
            dict(permission_code=code, allowed=code == "sensor:create")
            for code in [
                "sensor:create",
                "sensor:read",
                "sensor:update",
                "gateway:read",
                "gateway:update",
                "station:read",
                "metric:read",
                "telemetry:read",
            ]
        ]
        c.execute(
            (
                "INSERT INTO iam.function_permission_sets(user_id,organization_id,grants,updated_by) V"
                "ALUES(%s,%s,%s,%s)"
            ),
            (ids["actor"], ids["org"], Jsonb(grants), ids["actor"]),
        )
        c.execute(
            (
                "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status) VALU"
                "ES(%s,%s,%s,%s,'PENDING')"
            ),
            (ids["gateway"], ids["base"], "SENSOR-INITIAL-" + ids["gateway"], ids["node"]),
        )
        activate_synthetic_gateway(c, ids["gateway"], ids["actor"])
        c.execute(
            (
                "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,r"
                "ecorded_by) VALUES(%s,%s,%s,%s,%s)"
            ),
            (ids["org"], ids["base"], ids["unit"], ids["gateway"], ids["actor"]),
        )
        c.execute(
            (
                "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,"
                "'本人新探头测点',%s)"
            ),
            (ids["point"], ids["base"], ids["actor"]),
        )
        c.execute(
            "INSERT INTO farm.pond_measurement_points(point_id,organization_id,unit_id) VALUES(%s,%s,%s)",
            (ids["point"], ids["org"], ids["unit"]),
        )
        draft = c.execute(
            (
                "INSERT INTO iot.sensor_template_drafts(organization_id,template_id,manufacturer,model"
                "_name,protocol_type,source_ref,created_by) VALUES(%s,%s,'本地合成','合成溶氧',"
                "'MODBUS_RTU','仅"
                "本地合成协议',%s) RETURNING draft_id"
            ),
            (ids["org"], template.template_id, ids["actor"]),
        ).fetchone()[0]
        c.execute(
            (
                "INSERT INTO iot.sensor_template_versions(organization_id,template_id,version,manufact"
                "urer,model_name,protocol_type,canonical_template,template_hash,evidence_snapshot,samp"
                "le_frames_snapshot,source_draft_id,published_by) VALUES(%s,%s,1,'本地合成','合成溶氧',"
                "'MODBUS"
                "_RTU',%s,%s,'[]','[]',%s,%s)"
            ),
            (
                ids["org"],
                template.template_id,
                Jsonb(canonical_template(template)),
                template_sha256(template),
                draft,
                ids["actor"],
            ),
        )
        c.execute(
            (
                "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,status,sync_sta"
                "tus,source_policy,credential_version,expires_at) VALUES(%s,%s,%s,%s,'ACTIVE','SYNCED'"
                ",'TEST_ONLY',1,now()+interval '1 day')"
            ),
            (ids["gateway"], ids["node"], ids["node"], ids["node"]),
        )
    repo = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(admin_dsn))
    functions = FunctionPermissionService(repo, PostgresFunctionPermissionStore(repo))
    origin = "https://sensor-initial.test"
    app = create_admin_app(
        repository=repo,
        farm_service=s.service,
        function_permission_service=functions,
        settings=AdminSettings(
            allowed_origins=frozenset({origin}), sensor_config_enabled=True, require_login_mfa=False
        ),
    )
    client = TestClient(app, base_url=origin)
    login = client.post(
        PREFIX + "/auth/login",
        json=dict(login_name=ids["login"], password=password),
        headers={"Origin": origin},
    )
    assert login.status_code == 200, login.text
    headers = {"Origin": origin, "X-CSRF-Token": login.json()["data"]["csrf_token"]}
    return SimpleNamespace(
        s=s, ids=ids, template=template, client=client, headers=headers, password=password, origin=origin
    )


@pytest.fixture
def initial_scene(maps_scene):
    value = setup_sensor_initial_scene(maps_scene, admin_dsn=admin_connection_file())
    try:
        yield value
    finally:
        value.client.close()


def command_headers(scene, path, body, label):
    """本轮测试写命令先落私有日志，失败不靠重新生成key恢复。"""
    key = label + "-" + uuid4().hex
    root = Path(__file__).resolve().parents[2] / ".local/rule-center-dev/sensor-initial-101-pg/commands"
    root.mkdir(parents=True, exist_ok=True)
    record = {
        "path": path,
        "body": body,
        "key": key,
        "body_sha256": hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        ).hexdigest(),
    }
    fd = os.open(root / (key + ".json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(record, out, ensure_ascii=False, indent=2)
        out.write("\n")
        out.flush()
        os.fsync(out.fileno())
    return {**scene.headers, "Idempotency-Key": key}


def data(response, status=200):
    assert response.status_code == status, response.text
    return response.json()["data"]


def create_and_save(scene):
    ids, client = scene.ids, scene.client
    options = data(
        client.get(
            PREFIX + "/sensor-initialization-options",
            params=dict(unit_id=ids["unit"], gateway_id=ids["gateway"]),
        )
    )
    assert options["readiness"]["state"] == "READY" and options["configuration"]["revision"] == 0
    body = dict(
        unit_id=ids["unit"],
        gateway_id=ids["gateway"],
        point_id=ids["point"],
        name="仅本次新探头",
        template_id=scene.template.template_id,
        template_version=1,
    )
    created = data(
        client.post(
            PREFIX + "/sensor-initializations",
            json=body,
            headers=command_headers(scene, PREFIX + "/sensor-initializations", body, "create"),
        ),
        201,
    )
    task = created["initialization_id"]
    config = dict(
        unit_id=ids["unit"],
        expected_task_version=1,
        expected_revision=0,
        bus_id="rs485-1",
        modbus_address=1,
        interval_seconds=30,
        enabled_channel_keys=["oxygen"],
    )
    preview = data(
        client.post(PREFIX + f"/sensor-initializations/{task}/preview", json=config, headers=scene.headers)
    )
    assert preview["revision"] == 1 and preview["noop"] is False
    save_headers = command_headers(scene, PREFIX + f"/sensor-initializations/{task}/save", config, "save")
    key = save_headers["Idempotency-Key"]
    saved = data(
        client.post(
            PREFIX + f"/sensor-initializations/{task}/save",
            json=config,
            headers=save_headers,
        )
    )
    assert saved["job"]["phase"] == "CONFIGURED" and saved["job"]["can_edit"] is True
    return task, config, key, saved


def restricted(scene, role):
    assert role in {"huahai_mqtt", "huahai_worker", "huahai_config_dispatch"}

    def connect():
        c = scene.s.owner()
        c.execute("SET SESSION AUTHORIZATION " + role)
        assert c.execute(
            "SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
        ).fetchone() == (False, False)
        return c

    return connect


def offered(scene):
    dispatch = ConfigDispatchRepository(restricted(scene, "huahai_config_dispatch"))
    state = dispatch.register_hello(
        GatewayHello(scene.ids["node"], 1, "initial-nonce", "initial-boot", None, None, {})
    )
    target = dispatch.latest_desired(scene.ids["node"])
    reserved = dispatch.reserve_offer(
        node=target.node,
        control_epoch=state.control_epoch,
        nonce=state.current_boot_nonce,
        revision=target.revision,
        payload_sha256=target.payload_sha256,
    )
    manifest = build_config_manifest(
        control_key=b"synthetic-only-control-key-32bytes",
        node=target.node,
        control_epoch=reserved.control_epoch,
        nonce=reserved.nonce,
        seq=reserved.seq,
        revision=reserved.revision,
        payload_sha256=reserved.payload_sha256,
    )
    dispatch.store_offer(reserved, manifest)
    ack = ConfigAck(
        node=target.node,
        control_epoch=reserved.control_epoch,
        offer_seq=reserved.seq,
        ack_seq=1,
        nonce=reserved.nonce,
        boot_id=state.boot_id,
        revision=reserved.revision,
        payload_sha256=reserved.payload_sha256,
        status="APPLIED",
    )
    return dispatch, target, ack


def enqueue(scene, dispatch, target, *, asset_id=None):
    body = json.loads(target.payload)
    device = next(d for d in body["devices"] if asset_id is None or d["asset_id"] == asset_id)
    channel = device["channels"][0]
    frame = bytes([device["modbus_address"], 3, 2, 0, 50])
    frame = (frame + crc16(frame)).hex()
    raw = dict(
        schema="HH-MQTT-v2",
        message_id=uuid4().hex,
        payload=dict(
            node_id=target.node,
            channel_id=channel["channel_id"],
            config_epoch=1,
            config_revision=target.revision,
            binding_revision=channel["binding_revision"],
            metric_code=41206,
            observed_at_ms=int(time.time() * 1000),
            value=5.0,
            raw_frame_hex=frame,
        ),
    )
    ingress = ChannelMQTTStore(restricted(scene, "huahai_mqtt"), authorize_offer=dispatch.authorize_offer)
    queued = ingress.accept_raw(f"huahai/v1/devices/{target.node}/telemetry", json.dumps(raw).encode())
    assert queued["status"] == "QUEUED"
    return queued["trace_id"]


def process(scene, event_id):
    written = []

    class MemoryOnlyWriter:
        def write_channel(self, job):
            assert job["event_id"] == event_id and job["frozen"]["source_type"] == "TEST_GENERATOR"
            assert job["frozen"]["quality"] == "SUSPECT" and job["frozen"]["control_eligible"] is False
            written.append(deepcopy(job))

    worker = ChannelMQTTStore(restricted(scene, "huahai_worker"), authorize_offer=lambda *_: False)
    # 唯一本场景队列，专库同一runner；不冒真实TDengine写入。
    assert process_channel_once(worker, MemoryOnlyWriter()) and len(written) == 1


def test_sensor_create_only_pending_edits_completion_and_frozen_replay(initial_scene):
    scene = initial_scene
    ids, client = scene.ids, scene.client
    task, config, original_key, first = create_and_save(scene)
    route = PREFIX + f"/sensor-initializations/{task}"
    assert (
        client.get(
            PREFIX + f"/gateways/{ids['gateway']}/configuration", params=dict(unit_id=ids["unit"])
        ).status_code
        == 403
    )
    assert client.get(PREFIX + "/metrics").status_code == 403
    changed = {
        **config,
        "expected_task_version": 2,
        "expected_revision": 1,
        "modbus_address": 2,
        "interval_seconds": 60,
    }
    saved = data(
        client.post(
            route + "/save",
            json=changed,
            headers=command_headers(scene, route + "/save", changed, "pending-edit"),
        )
    )
    assert saved["job"]["phase"] == "CONFIGURED" and saved["job"]["can_edit"] is True
    assert saved["job"]["new_device_config"]["modbus_address"] == 2
    dispatch, target, ack = offered(scene)
    result = dispatch.record_ack(ack)
    assert result.accepted and result.advanced
    pending = data(client.get(route, params=dict(unit_id=ids["unit"])))
    assert (
        pending["acceptance"]["accepted_ack"] is True
        and pending["acceptance"]["valid_sample"] is False
        and pending["can_edit"] is True
    )
    event_id = enqueue(scene, dispatch, target)
    process(scene, event_id)
    completed = data(client.get(route, params=dict(unit_id=ids["unit"])))
    assert (
        completed["phase"] == "COMPLETE" and completed["can_edit"] is False and completed["read_only"] is True
    )
    assert completed["acceptance"]["accepted_ack"] is completed["acceptance"]["valid_sample"] is True
    assert (
        completed["acceptance"]["source_type"] == "TEST_GENERATOR"
        and completed["acceptance"]["test_only"] is True
    )
    assert set(completed["acceptance"]) == {
        "state",
        "accepted_ack",
        "valid_sample",
        "ack_at",
        "sample_observed_at",
        "completed_at",
        "source_type",
        "test_only",
    }
    replay = data(
        client.post(route + "/save", json=config, headers={**scene.headers, "Idempotency-Key": original_key})
    )
    assert replay["replayed"] and replay["job"] == completed and replay["submission"] == first["submission"]
    closed_body = {
        **changed,
        "expected_task_version": completed["version"],
        "expected_revision": target.revision,
    }
    closed = client.post(
        route + "/save",
        json=closed_body,
        headers=command_headers(scene, route + "/save", closed_body, "closed"),
    )
    assert closed.status_code == 409 and closed.json()["error"]["reason_code"] == "SENSOR_INITIAL_CLOSED"
    with scene.s.owner() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM farm.sensor_initial_completions WHERE initialization_id=%s", (task,)
            ).fetchone()[0]
            == 1
        )
        assert (
            c.execute(
                "SELECT count(*) FROM farm.sensor_installation_periods WHERE gateway_id=%s", (ids["gateway"],)
            ).fetchone()[0]
            == 0
        )


def wait_for_real_lock(connection, fragment):
    """确认数据库已实际阻塞，不把线程尚未启动当作锁回归通过。"""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        connection.execute("SELECT pg_stat_clear_snapshot()")
        count = connection.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
            "AND pid<>pg_backend_pid() AND wait_event_type='Lock' AND query LIKE %s",
            ("%" + fragment + "%",),
        ).fetchone()[0]
        if count:
            return
        time.sleep(0.02)
    raise AssertionError("本轮合成事务未观察到预期数据库锁等待")


def test_single_stored_input_waits_for_gateway_lock_and_completes_without_next_sample(initial_scene):
    scene = initial_scene
    ids = scene.ids
    task, _, _, _ = create_and_save(scene)
    dispatch, target, ack = offered(scene)
    assert dispatch.record_ack(ack).advanced
    event = enqueue(scene, dispatch, target)
    with scene.s.owner() as lock:
        lock.execute("SELECT 1 FROM iot.gateways WHERE gateway_id=%s FOR UPDATE", (ids["gateway"],))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(process, scene, event)
            wait_for_real_lock(lock, "UPDATE iot.channel_ingest SET state")
            assert not future.done()
            lock.commit()
            future.result(timeout=10)
    result = data(
        scene.client.get(PREFIX + f"/sensor-initializations/{task}", params=dict(unit_id=ids["unit"]))
    )
    assert result["phase"] == "COMPLETE" and result["can_edit"] is False


def test_only_one_sample_and_ack_compete_for_gateway_lock_without_losing_completion(initial_scene):
    scene = initial_scene
    task, _, _, _ = create_and_save(scene)
    dispatch, target, ack = offered(scene)
    event = enqueue(scene, dispatch, target)
    with scene.s.owner() as lock:
        lock.execute("SELECT 1 FROM iot.gateways WHERE gateway_id=%s FOR UPDATE", (scene.ids["gateway"],))
        with ThreadPoolExecutor(max_workers=2) as pool:
            stored = pool.submit(process, scene, event)
            acknowledged = pool.submit(dispatch.record_ack, ack)
            wait_for_real_lock(lock, "UPDATE iot.channel_ingest SET state")
            wait_for_real_lock(lock, "service_rpc.sensor_control_record_ack")
            assert not stored.done() and not acknowledged.done()
            lock.commit()
            stored.result(timeout=10)
            assert acknowledged.result(timeout=10).advanced
    value = data(
        scene.client.get(PREFIX + f"/sensor-initializations/{task}", params=dict(unit_id=scene.ids["unit"]))
    )
    assert value["phase"] == "COMPLETE" and value["acceptance"]["valid_sample"] is True
    with scene.s.owner() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM farm.sensor_initial_completions WHERE initialization_id=%s", (task,)
            ).fetchone()[0]
            == 1
        )


def test_wrong_scope_cas_and_full_payload_never_create_orphan_probe(initial_scene):
    scene = initial_scene
    task, body, _, saved = create_and_save(scene)
    route = PREFIX + f"/sensor-initializations/{task}"
    with scene.s.owner() as c:
        before = c.execute(
            "SELECT count(*) FROM farm.physical_sensor_assets WHERE origin_gateway_id=%s",
            (scene.ids["gateway"],),
        ).fetchone()[0]
    attempts = [
        (dict(body, devices=[]), 422),
        (dict(body, expected_task_version=999, expected_revision=1), 409),
        (dict(body, expected_task_version=saved["job"]["version"], expected_revision=999), 409),
        (dict(body, unit_id=scene.s.ids["ub"]), 404),
    ]
    for value, status in attempts:
        response = scene.client.post(
            route + "/save",
            json=value,
            headers=command_headers(scene, route + "/save", value, "rejected"),
        )
        assert response.status_code == status, response.text
    assert (
        scene.client.get(
            PREFIX + "/sensor-initializations/" + str(uuid4()), params=dict(unit_id=scene.ids["unit"])
        ).status_code
        == 404
    )
    with scene.s.owner() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM farm.physical_sensor_assets WHERE origin_gateway_id=%s",
                (scene.ids["gateway"],),
            ).fetchone()[0]
            == before
            == 1
        )
        assert (
            c.execute(
                "SELECT desired_revision FROM iot.sensor_configuration_state WHERE gateway_id=%s",
                (scene.ids["gateway"],),
            ).fetchone()[0]
            == 1
        )


def test_stored_before_ack_stays_editable_then_exact_accepted_ack_completes(initial_scene):
    scene = initial_scene
    task, _, _, _ = create_and_save(scene)
    dispatch, target, ack = offered(scene)
    event = enqueue(scene, dispatch, target)
    process(scene, event)
    route = PREFIX + f"/sensor-initializations/{task}"
    before = data(scene.client.get(route, params=dict(unit_id=scene.ids["unit"])))
    assert before["phase"] == "CONFIGURED" and before["can_edit"] is True
    assert before["acceptance"]["state"] == "PENDING" and before["acceptance"]["accepted_ack"] is False
    assert dispatch.record_ack(ack).advanced
    after = data(scene.client.get(route, params=dict(unit_id=scene.ids["unit"])))
    assert after["phase"] == "COMPLETE" and after["can_edit"] is False
    assert after["acceptance"]["accepted_ack"] is after["acceptance"]["valid_sample"] is True


def test_initial_private_cores_and_completion_evidence_have_no_login_or_runtime_entrypoint():
    owner, _ = guarded_connections()
    private = [
        "admin_rpc.sensor_initial_begin(uuid,uuid,uuid,boolean)",
        "admin_rpc.sensor_initial_allowed(uuid,boolean)",
        "admin_rpc.sensor_initial_technical_station(uuid)",
        "admin_rpc.sensor_initial_job(uuid)",
        "admin_rpc.sensor_initial_get_core(uuid)",
        "admin_rpc.sensor_initial_replay_core(uuid,text,text)",
        "admin_rpc.sensor_initial_save_core(uuid,bigint,text,text,text,text,uuid)",
        "iot.sensor_initial_metric_core(uuid,jsonb)",
        "farm.sensor_initial_lineage_core(uuid,bigint)",
        "farm.sensor_initial_lock_gateway(uuid)",
        "farm.sensor_initial_ack(uuid,bigint,text)",
        "farm.sensor_initial_complete_gateway(uuid)",
    ]
    with owner() as c:
        c.execute("SET TRANSACTION READ ONLY")
        assert (
            c.execute("SELECT current_database()").fetchone()[0].startswith("huahai_farm_audit_pond_context_")
        )
        for signature in private:
            row = c.execute(
                (
                    "SELECT p.prosecdef,has_function_privilege('huahai_admin_login',p.oid,'EXECU"
                    "TE'),has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE'),EXISTS(S"
                    "ELECT 1 FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a WH"
                    "ERE a.grantee=0 AND a.privilege_type='EXECUTE') FROM pg_proc p WHERE p.oid="
                    "to_regprocedure(%s)"
                ),
                (signature,),
            ).fetchone()
            assert row == (True, False, False, False), signature
        for table in [
            "farm.sensor_initializations",
            "farm.sensor_initial_submissions",
            "farm.sensor_initial_completions",
        ]:
            assert c.execute(
                (
                    "SELECT has_table_privilege('huahai_admin_login',%s,'SELECT'),has_table_priv"
                    "ilege('huahai_farm_runtime',%s,'SELECT')"
                ),
                (table, table),
            ).fetchone() == (False, False)
        c.rollback()


def test_valid_old_probe_and_old_own_configuration_stored_do_not_complete_new_task(initial_scene):
    """两类反例均通过真实采集适配器并合法STORED，不把拒绝入库误当完成门禁。"""
    from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration, compile_configuration

    scene = initial_scene
    ids, client = scene.ids, scene.client
    old_asset, old_channel = "baseline-" + uuid4().hex, "baseline-channel-" + uuid4().hex
    old_config = GatewayConfiguration.model_validate(
        dict(
            node_id=ids["node"],
            buses=[dict(bus_id="rs485-1")],
            devices=[
                dict(
                    asset_id=old_asset,
                    point_id=ids["point"],
                    bus_id="rs485-1",
                    modbus_address=1,
                    interval_seconds=30,
                    template=canonical_template(scene.template),
                    channels=[dict(channel_id=old_channel, channel_key="oxygen")],
                )
            ],
        )
    )
    archived = compile_configuration(old_config, 1, CapabilityProfile(max_buses=1))
    with scene.s.owner() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM iot.channel_ingest WHERE state IN('QUEUED','RETRY','PROCESSING')"
            ).fetchone()[0]
            == 0
        )
        c.execute(
            (
                "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node"
                "_id,station_id,canonical_payload,payload_hash,created_by) VALUES(%s,1,"
                "%s,%s,%s,%s,%s)"
            ),
            (
                ids["gateway"],
                ids["node"],
                ids["base"],
                archived.payload.decode(),
                archived.sha256,
                ids["actor"],
            ),
        )
        c.execute(
            (
                "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision"
                ",reported_revision,reported_hash,sync_status) VALUES(%s,1,1,%s,'APPLIE"
                "D')"
            ),
            (ids["gateway"], archived.sha256),
        )
        c.execute(
            (
                "SELECT admin_rpc.pond_declare_configuration_snapshot(%s,%s,%s,clock_ti"
                "mestamp(),(SELECT to_jsonb(v) FROM iot.sensor_configuration_versions v"
                " WHERE gateway_id=%s AND revision=1))"
            ),
            (ids["gateway"], ids["unit"], ids["actor"], ids["gateway"]),
        )
    options = data(
        client.get(
            PREFIX + "/sensor-initialization-options",
            params=dict(unit_id=ids["unit"], gateway_id=ids["gateway"]),
        )
    )
    assert options["can_create"] and options["configuration"]["revision"] == 1
    creation = dict(
        unit_id=ids["unit"],
        gateway_id=ids["gateway"],
        point_id=ids["point"],
        name="旧样本不能完成本人新探头",
        template_id=scene.template.template_id,
        template_version=1,
    )
    job = data(
        client.post(
            PREFIX + "/sensor-initializations",
            json=creation,
            headers=command_headers(scene, PREFIX + "/sensor-initializations", creation, "old-source-create"),
        ),
        201,
    )
    task, asset = job["initialization_id"], job["asset_id"]
    route = PREFIX + f"/sensor-initializations/{task}"
    settings = dict(
        unit_id=ids["unit"],
        expected_task_version=1,
        expected_revision=1,
        bus_id="rs485-1",
        modbus_address=2,
        interval_seconds=30,
        enabled_channel_keys=["oxygen"],
    )
    first = data(
        client.post(
            route + "/save",
            json=settings,
            headers=command_headers(scene, route + "/save", settings, "old-source-first"),
        )
    )
    assert first["job"]["phase"] == "CONFIGURED" and first["submission"]["configuration_revision"] == 2
    dispatch, prior_target, _ = offered(scene)
    # 真实采集发生在本人更改参数之前；仅时序worker延迟入库，保留原revision/binding/采集时间。
    old_own_event = enqueue(scene, dispatch, prior_target, asset_id=asset)
    changed = {
        **settings,
        "expected_task_version": 2,
        "expected_revision": 2,
        "modbus_address": 3,
        "interval_seconds": 60,
    }
    data(
        client.post(
            route + "/save",
            json=changed,
            headers=command_headers(scene, route + "/save", changed, "old-source-adjust"),
        )
    )
    dispatch, current_target, ack = offered(scene)
    assert current_target.revision == 3 and dispatch.record_ack(ack).advanced
    old_probe_event = enqueue(scene, dispatch, current_target, asset_id=old_asset)
    process(scene, old_own_event)
    process(scene, old_probe_event)
    pending = data(client.get(route, params=dict(unit_id=ids["unit"])))
    assert pending["phase"] == "CONFIGURED" and pending["can_edit"] is True
    assert pending["acceptance"]["accepted_ack"] is True and pending["acceptance"]["valid_sample"] is False
    with scene.s.owner() as c:
        rows = c.execute(
            (
                "SELECT event_id::text,state,frozen->>'asset_id',frozen->>'config_revis"
                "ion',frozen#>>'{collection_provenance,resolution_state}' FROM iot.chan"
                "nel_ingest WHERE event_id=ANY(%s::uuid[]) ORDER BY observed_at_ms"
            ),
            ([old_own_event, old_probe_event],),
        ).fetchall()
        assert rows == [
            (old_own_event, "STORED", asset, "2", "RESOLVED"),
            (old_probe_event, "STORED", old_asset, "3", "RESOLVED"),
        ]
        assert (
            c.execute(
                "SELECT count(*) FROM farm.sensor_initial_completions WHERE initialization_id=%s", (task,)
            ).fetchone()[0]
            == 0
        )
    current_own_event = enqueue(scene, dispatch, current_target, asset_id=asset)
    process(scene, current_own_event)
    complete = data(client.get(route, params=dict(unit_id=ids["unit"])))
    assert complete["phase"] == "COMPLETE" and complete["can_edit"] is False
    with scene.s.owner() as c:
        completed = c.execute(
            (
                "SELECT ingest_id::text,applied_revision FROM farm.sensor_initial_compl"
                "etions WHERE initialization_id=%s"
            ),
            (task,),
        ).fetchone()
        assert completed == (current_own_event, 3)
        latest = json.loads(
            c.execute(
                (
                    "SELECT canonical_payload FROM iot.sensor_configuration_versions WHERE "
                    "gateway_id=%s AND revision=3"
                ),
                (ids["gateway"],),
            ).fetchone()[0]
        )
        assert (
            next(d for d in latest["devices"] if d["asset_id"] == old_asset)
            == json.loads(archived.payload)["devices"][0]
        )
