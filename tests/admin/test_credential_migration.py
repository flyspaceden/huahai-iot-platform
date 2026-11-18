"""Disposable PostgreSQL + firmware interoperability; Broker is fault-injected."""

import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from test_mqtt_admin_postgres import db as db  # noqa: F401
from test_mqtt_admin_postgres import mqtt_admin_db, mqtt_legacy_db  # noqa: F401
from test_mqtt_device_execution import enrolled
from test_mqtt_provision_worker import connect_worker, identity_state, request_state

from huahai_iot.credential_migration import (
    CredentialMigration,
    CredentialProofHandler,
    MigrationError,
    _identity,
    migration_topic,
)
from huahai_iot.mqtt_provision_worker import MQTTProvisionWorker

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "firmware/ed1_v2"))
from credential_store import CredentialError, CredentialStore  # noqa: E402

KEY = b"x" * 32
HARDWARE = hashlib.sha256(b"isolated-physical-uid").hexdigest()


class Publisher:
    def __init__(self):
        self.messages = []

    def publish(self, topic, payload, **_kwargs):
        self.messages.append((topic, payload))


@pytest.fixture
def rotation(db, tmp_path):
    applicant, reviewer, station, gateway, node, broker, old_worker = enrolled(db, tmp_path)
    payload = dict(
        station_id=station,
        gateway_id=gateway,
        action="ROTATE",
        expected_version=1,
        reason="isolated migration",
    )
    request = applicant.request(payload, "c" * 64, str(uuid4()))["id"]
    reviewer.review(request, "APPROVE", 1, "reviewed migration", "d" * 64, str(uuid4()))
    migration = CredentialMigration(connect_worker(db[0]), broker, old_worker.vault, control_enabled=False)
    return SimpleNamespace(
        applicant=applicant,
        reviewer=reviewer,
        station=station,
        gateway=gateway,
        node=node,
        broker=broker,
        request=request,
        migration=migration,
        worker=old_worker,
        db=db,
        tmp=tmp_path,
    )


def device(r):
    with psycopg.connect(r.db[0]) as c:
        row = r.migration.get(c, r.request)
    old = row["old_identity"]
    credential = r.migration.vault.get_or_create(_identity(old))
    config = SimpleNamespace(
        NODE_ID=r.node,
        CONTROL_KEY_HEX=KEY.hex(),
        CONTROL_EPOCH=1,
        MQTT_USERNAME=old["username"],
        MQTT_CLIENT_ID=old["client_id"],
        MQTT_PASSWORD=credential.value,
        MQTT_CREDENTIAL_VERSION=1,
    )
    store = CredentialStore(config, str(r.tmp / "identity"), HARDWARE)
    package = r.migration.package(r.request, KEY)
    assert store.stage(json.dumps(package).encode(), int(datetime.now(UTC).timestamp() * 1000)) == "SAVED"
    publisher = Publisher()
    receiver = CredentialProofHandler(
        connect_worker(r.db[0]), SimpleNamespace(get_control_key=lambda _n: KEY), publisher
    )
    return store, receiver, publisher, package


def stage(r):
    return r.migration.stage(r.request, hardware_sha256=HARDWARE, control_epoch=1)


def send_proof(r, store, receiver):
    store.profile()  # the real application does this before MQTT connect
    proof = store.proof("isolated-boot-1", int(datetime.now(UTC).timestamp() * 1000))
    return receiver.handle(migration_topic(r.node, 2, "proof"), proof)


def test_direct_rotation_is_rejected_without_touching_current_identity_or_broker(rotation):
    r = rotation
    old = identity_state(r.db, r.gateway)
    count = len(r.broker.commands)
    assert r.worker.process_once() == {"request_id": r.request, "status": "FAILED"}
    assert request_state(r.db, r.request)[1] == "DEVICE_MIGRATION_REQUIRED"
    assert identity_state(r.db, r.gateway) == old
    assert len(r.broker.commands) == count
    request = next(x for x in r.applicant.station(r.station)["requests"] if x["id"] == r.request)
    assert request["maintenance_required"] is True


def test_prepare_preserves_old_identity_and_exclusive_new_proof_acl(rotation):
    r = rotation
    old = identity_state(r.db, r.gateway)
    assert stage(r)["status"] == "WAITING_DEVICE"
    assert identity_state(r.db, r.gateway) == old
    assert r.broker.clients[old[4]]["disabled"] is False
    old_role = r.broker.clients[old[4]]["roles"][0]["rolename"]
    assert migration_topic(r.node, 2, "proof") not in {a["topic"] for a in r.broker.roles[old_role]["acls"]}
    count = len(r.broker.commands)
    assert stage(r)["status"] == "WAITING_DEVICE"
    assert len(r.broker.commands) == count


def test_device_durable_proof_precedes_cutover_and_old_retirement(rotation):
    r = rotation
    old = identity_state(r.db, r.gateway)
    stage(r)
    store, receiver, publisher, _ = device(r)
    assert send_proof(r, store, receiver) == "DEVICE_CONFIRMED"
    assert identity_state(r.db, r.gateway) == old
    assert r.migration.reconcile(r.request)["status"] == "COMPLETE"
    assert identity_state(r.db, r.gateway)[:3] == ("ACTIVE", "SYNCED", 2)
    assert r.broker.clients[old[4]]["disabled"] is True
    # Lost response is recovered by another valid proof, including a new boot.
    assert send_proof(r, store, receiver) == "COMPLETE"
    assert store.result(publisher.messages[-1][1]) == "COMMITTED"
    cold = CredentialStore(store.config, str(r.tmp / "identity"), HARDWARE)
    assert cold.profile()["credential_version"] == 2
    cold.connect_failed()
    assert cold.profile()["credential_version"] == 2
    with psycopg.connect(r.db[0]) as c:
        assert c.execute("SELECT count(*) FROM iot.mqtt_device_admissions").fetchone()[0] == 2
        assert c.execute(
            "SELECT phase FROM iot.mqtt_credential_migration_events WHERE request_id=%s ORDER BY event_id",
            (r.request,),
        ).fetchall() == [
            ("PREPARING",),
            ("WAITING_DEVICE",),
            ("DEVICE_CONFIRMED",),
            ("COMMITTED",),
            ("COMPLETE",),
        ]


@pytest.mark.parametrize(
    "field,value",
    [
        ("hardware_sha256", "f" * 64),
        ("challenge", "a" * 64),
        ("credential_version", 3),
        ("signature", "0" * 64),
    ],
)
def test_wrong_physical_device_or_replayed_proof_cannot_cut_over(rotation, field, value):
    r = rotation
    old = identity_state(r.db, r.gateway)
    stage(r)
    store, receiver, _, _ = device(r)
    store.profile()
    proof = store.proof("isolated-boot-1", int(datetime.now(UTC).timestamp() * 1000))
    proof[field] = value
    with pytest.raises(MigrationError):
        receiver.handle(migration_topic(r.node, 2, "proof"), proof)
    assert identity_state(r.db, r.gateway) == old


def test_retirement_failure_is_recovered_even_after_request_applied(rotation):
    r = rotation
    stage(r)
    store, receiver, _, _ = device(r)
    send_proof(r, store, receiver)
    r.broker.disable_failures = 1
    with pytest.raises(RuntimeError):
        r.migration.reconcile(r.request)
    assert request_state(r.db, r.request)[0] == "APPLIED"
    worker = MQTTProvisionWorker(
        connect_worker(r.db[0]), r.broker, r.worker.vault, migration_service=r.migration
    )
    assert worker.process_once()["status"] == "COMPLETE"


def test_restart_before_device_confirmation_and_fallback_keep_old_working(rotation):
    r = rotation
    old = identity_state(r.db, r.gateway)
    stage(r)
    store, _, _, packet = device(r)
    cold = CredentialStore(store.config, str(r.tmp / "identity"), HARDWARE)
    assert cold.profile()["credential_version"] == 2
    cold.connect_failed()
    assert cold.profile()["credential_version"] == 1
    assert cold.proof("offline-boot", 1) is None
    cold.connect_failed()
    assert cold.profile()["credential_version"] == 2
    assert (
        cold.stage(json.dumps(packet).encode(), int(datetime.now(UTC).timestamp() * 1000)) == "ALREADY_SAVED"
    )
    assert identity_state(r.db, r.gateway) == old
    assert r.migration.reconcile(r.request)["status"] == "WAITING_DEVICE"


def test_database_guard_rejects_unsafe_old_binary_cutover(rotation):
    r = rotation
    with connect_worker(r.db[0])() as c, pytest.raises(psycopg.errors.RaiseException, match="proof required"):
        c.execute(
            "UPDATE iot.mqtt_identities SET credential_version=2,approval_id=%s WHERE gateway_id=%s",
            (r.request, r.gateway),
        )


def test_admin_cannot_read_secret_binding_or_forge_device_proof(rotation):
    r = rotation
    stage(r)
    with psycopg.connect(r.db[1]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM iot.mqtt_credential_migrations")
    with psycopg.connect(r.db[1]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT iot.mqtt_record_credential_proof(%s,%s)", (r.request, "a" * 64))


def test_untrusted_package_and_failed_persist_do_not_change_current_profile(rotation, monkeypatch):
    r = rotation
    stage(r)
    store, _, _, packet = device(r)
    packet["password"] = "A" * 43
    with pytest.raises(CredentialError):
        store.stage(json.dumps(packet).encode(), int(datetime.now(UTC).timestamp() * 1000))
    assert store.profile()["credential_version"] == 2
    previous = store.store.load()

    def fail_write(*_args):
        raise OSError("injected interrupted flash write")

    monkeypatch.setattr(store.store, "_write_slot", fail_write)
    with pytest.raises(OSError):
        store.store.commit(b"{}", 1, previous["seq"] + 1)
    assert store.store.load()["generation"] == previous["generation"]
    assert (r.tmp / "identity").stat().st_mode & 0o077 == 0
    assert (r.tmp / "identity/config.a").stat().st_mode & 0o077 == 0


def test_preparing_broker_outage_is_retried(rotation, monkeypatch):
    r = rotation
    original = r.broker.verify_login

    def outage(*_args):
        raise OSError("temporary isolated Broker outage")

    monkeypatch.setattr(r.broker, "verify_login", outage)
    with pytest.raises(OSError):
        stage(r)
    with psycopg.connect(r.db[0]) as c:
        assert r.migration.get(c, r.request)["phase"] == "PREPARING"
    monkeypatch.setattr(r.broker, "verify_login", original)
    assert r.migration.process(r.request)["status"] == "WAITING_DEVICE"


def test_confirmed_proof_with_disabled_source_terminates_without_touching_old(rotation):
    r = rotation
    old = identity_state(r.db, r.gateway)
    stage(r)
    store, receiver, _, _ = device(r)
    send_proof(r, store, receiver)
    with psycopg.connect(r.db[0]) as c:
        c.execute("UPDATE iot.stations SET status='MAINTENANCE' WHERE station_id=%s", (r.station,))
    assert r.migration.sweep_one()["status"] == "EXPIRED"
    assert r.migration.sweep_one() is None
    assert identity_state(r.db, r.gateway) == old
    assert r.broker.clients[old[4]]["disabled"] is False
    assert all(v["disabled"] for k, v in r.broker.clients.items() if k != old[4])


def test_source_drift_during_broker_preparation_disables_only_new_identity(rotation, monkeypatch):
    r = rotation
    old = identity_state(r.db, r.gateway)
    original = r.broker.verify_login

    def drift(*args):
        original(*args)
        with psycopg.connect(r.db[0]) as c:
            c.execute("UPDATE iot.stations SET status='MAINTENANCE' WHERE station_id=%s", (r.station,))

    monkeypatch.setattr(r.broker, "verify_login", drift)
    assert stage(r)["status"] == "EXPIRED"
    assert identity_state(r.db, r.gateway) == old
    with pytest.raises(MigrationError):
        r.migration.package(r.request, KEY)


def test_real_power_loss_temporary_record_recovers_without_deleting_other_files(rotation):
    r = rotation
    stage(r)
    store, receiver, publisher, _ = device(r)
    send_proof(r, store, receiver)
    r.migration.reconcile(r.request)
    send_proof(r, store, receiver)
    (r.tmp / "identity/config.b.tmp").write_bytes(b"power lost before rename")
    (r.tmp / "identity/operator-note").write_bytes(b"preserve")
    cold = CredentialStore(store.config, str(r.tmp / "identity"), HARDWARE)
    assert cold.result(publisher.messages[-1][1]) == "COMMITTED"
    assert (r.tmp / "identity/operator-note").read_bytes() == b"preserve"


def test_old_lifecycle_pending_upsert_cannot_bypass_sql_guard(rotation):
    from dataclasses import replace

    from huahai_iot.mqtt_identity import MqttIdentityLifecycle

    r = rotation
    with psycopg.connect(r.db[0]) as c:
        row = c.execute(
            "SELECT gateway_id,node_id,username,client_id,credential_version,approval_id,expires_at,"
            "source_policy FROM iot.mqtt_identities WHERE gateway_id=%s",
            (r.gateway,),
        ).fetchone()
    old = _identity(
        dict(
            zip(
                (
                    "gateway_id",
                    "node_id",
                    "username",
                    "client_id",
                    "credential_version",
                    "approval_id",
                    "expires_at",
                    "source_policy",
                ),
                map(str, row),
                strict=True,
            )
        )
        | {"credential_version": 1}
    )
    desired = replace(old, approval_id=uuid4(), credential_version=2)
    # Bind to the independently approved request, preserving old-binary username.
    desired = replace(desired, approval_id=__import__("uuid").UUID(r.request))
    with psycopg.connect(r.db[0]) as c:
        expiry = c.execute(
            "SELECT approved_expires_at FROM iot.mqtt_admin_requests WHERE id=%s", (r.request,)
        ).fetchone()[0]
    desired = replace(desired, expires_at=expiry)
    credential = r.worker.vault.get_or_create(desired)
    with connect_worker(r.db[0])() as c:
        c.execute(
            "UPDATE iot.mqtt_admin_requests SET status='APPLYING',version=version+1 WHERE id=%s", (r.request,)
        )
    count = len(r.broker.commands)
    with pytest.raises(psycopg.errors.RaiseException, match="proof required"):
        MqttIdentityLifecycle(connect_worker(r.db[0]), r.broker).apply(desired, credential)
    assert len(r.broker.commands) == count


def test_concurrent_preparation_is_one_migration_and_preserves_old(rotation):
    from concurrent.futures import ThreadPoolExecutor

    r = rotation
    old = identity_state(r.db, r.gateway)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: stage(r), range(2)))
    assert all(result["status"] == "WAITING_DEVICE" for result in results)
    assert identity_state(r.db, r.gateway) == old
    with psycopg.connect(r.db[0]) as c:
        assert c.execute("SELECT count(*) FROM iot.mqtt_credential_migrations").fetchone()[0] == 1


def test_multiple_expired_windows_can_replace_exact_saved_pending_request(rotation, monkeypatch):
    from datetime import timedelta

    import huahai_iot.credential_migration as module

    r = rotation
    stage(r)
    store, _, _, _ = device(r)
    first = r.request

    def expire():
        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(hours=1)

        with monkeypatch.context() as patch:
            patch.setattr(module, "datetime", Later)
            assert r.migration.reconcile(r.request)["status"] == "EXPIRED"

    def next_request(key):
        payload = dict(
            station_id=r.station,
            gateway_id=r.gateway,
            action="ROTATE",
            expected_version=1,
            reason="retry isolated expired migration",
        )
        r.request = r.applicant.request(payload, key * 64, str(uuid4()))["id"]
        r.reviewer.review(r.request, "APPROVE", 1, "reviewed retry", (key + "0")[:1] * 64, str(uuid4()))

    expire()
    next_request("e")
    stage(r)
    expire()  # the second package was never installed onto this device
    next_request("f")
    stage(r)
    assert store.status()["request_id"] == first
    packet = r.migration.package(r.request, KEY, supersedes_request_id=first)
    assert store.stage(json.dumps(packet).encode(), int(datetime.now(UTC).timestamp() * 1000)) == "SAVED"
    assert store.status()["request_id"] == r.request
    with pytest.raises(MigrationError):
        r.migration.package(r.request, KEY, supersedes_request_id=str(uuid4()))


def test_sweep_failure_has_backoff_and_does_not_poison_next_call(rotation):
    r = rotation
    stage(r)
    store, receiver, _, _ = device(r)
    send_proof(r, store, receiver)
    r.broker.disable_failures = 1
    assert r.migration.sweep_one() is None
    with psycopg.connect(r.db[0]) as c:
        row = r.migration.get(c, r.request)
        assert row["phase"] == "COMMITTED" and row["next_retry_at"] is not None
    assert r.migration.sweep_one() is None
    assert r.migration.reconcile(r.request)["status"] == "COMPLETE"


def test_private_package_export_never_overwrites_and_requires_private_parent(rotation):
    import runpy

    r = rotation
    stage(r)
    export = runpy.run_path(str(ROOT / "scripts/export_credential_migration.py"))["export"]
    keys = SimpleNamespace(get_control_key=lambda _node: KEY)
    private = r.tmp / "private-export"
    private.mkdir(mode=0o700)
    target = private / "packet.json"
    assert export(r.migration, r.request, keys, target)["status"] == "PRIVATE_PACKAGE_EXPORTED"
    assert target.stat().st_mode & 0o077 == 0
    with pytest.raises(ValueError):
        export(r.migration, r.request, keys, target)
    private.chmod(0o755)
    with pytest.raises(ValueError):
        export(r.migration, r.request, keys, private / "other.json")


def test_clean_repl_maintenance_imports_only_root_and_support(rotation):
    import shutil
    import subprocess

    r = rotation
    stage(r)
    store, _, _, packet = device(r)
    root = r.tmp / "fake-board"
    app_root = root / "ed1"
    (app_root / "support").mkdir(parents=True)
    (app_root / "private").mkdir()
    shutil.copy(ROOT / "firmware/ed1_v2/config_store.py", root / "config_store.py")
    shutil.copy(ROOT / "firmware/ed1_v2/main.py", root / "main.py")
    shutil.copy(ROOT / "firmware/ed1_v2/credential_store.py", app_root / "support/credential_store.py")
    (app_root / "private/credential-migration.json").write_text(json.dumps(packet))
    profile = store._initial()
    profile["NODE_ID"] = r.node
    (app_root / "private/config.json").write_text(json.dumps(profile))
    child = r"""
import sys, json, runpy
from pathlib import Path
from types import SimpleNamespace
root=Path(sys.argv[1])
app_root=root/'ed1'
p=json.loads((app_root/'private/config.json').read_text())
c=SimpleNamespace(NODE_ID=p['NODE_ID'],MQTT_USERNAME=p['username'],MQTT_CLIENT_ID=p['client_id'],
 MQTT_PASSWORD=p['password'],MQTT_CREDENTIAL_VERSION=1,CONTROL_KEY_HEX=(b'x'*32).hex(),CONTROL_EPOCH=1,
 CREDENTIAL_MIGRATION_ENABLED=True,APP_ROOT=str(app_root),SUPPORT_PATH=str(app_root/'support'),validate=lambda:True)
sys.path.insert(0,str(root))
script=runpy.run_path(sys.argv[2])
import time
clock=SimpleNamespace(gmtime=time.gmtime,time=lambda:int(time.time()))
slots=SimpleNamespace(state=lambda:{'status':'HEALTHY','pending_slot':None})
assert script['execute'](c,'isolated-physical-uid',clock,slots,str(root/'main.py'))=='SAVED'
assert 'application' not in sys.modules and 'control_runtime' not in sys.modules
print('PRIVATE_STAGE_OK')
"""
    result = subprocess.run(
        [sys.executable, "-c", child, str(root), str(ROOT / "scripts/ed1_stage_credential_migration.py")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "PRIVATE_STAGE_OK"


def test_real_tls_broker_requires_new_identity_for_device_proof(mqtt_admin_db, tmp_path):
    db = mqtt_admin_db
    import os
    import runpy
    import secrets

    if os.getenv("HUAI_MQTT_BROKER_TEST") != "1":
        pytest.skip("requires isolated Docker Broker")
    sys.path.insert(0, str(ROOT / "scripts"))
    from test_mqtt_broker import Client, main, wait

    from huahai_iot.mqtt_identity import DynamicSecurityBroker

    boot = runpy.run_path(str(ROOT / "scripts/bootstrap_sensor_control_identity.py"))

    def hook(port, ca, **kwargs):
        control = kwargs["control"]
        secret = secrets.token_urlsafe(32)
        control(
            {
                "command": "createRole",
                "rolename": "migration-provision",
                "acls": [
                    {"acltype": "publishClientSend", "topic": "$CONTROL/dynamic-security/v1", "allow": True},
                    {
                        "acltype": "publishClientReceive",
                        "topic": "$CONTROL/dynamic-security/v1/response",
                        "allow": True,
                    },
                    {
                        "acltype": "subscribeLiteral",
                        "topic": "$CONTROL/dynamic-security/v1/response",
                        "allow": True,
                    },
                ],
            }
        )
        control(
            {
                "command": "createClient",
                "username": "migration-provision",
                "clientid": "migration-provision",
                "password": secret,
                "roles": [{"rolename": "migration-provision"}],
            }
        )
        broker = DynamicSecurityBroker(
            "localhost", port, ca, "migration-provision", secret, "migration-provision"
        )
        clients = []
        try:
            applicant, reviewer, station, gateway, node, _, worker = enrolled(db, tmp_path, broker)
            req = applicant.request(
                dict(
                    station_id=station,
                    gateway_id=gateway,
                    action="ROTATE",
                    expected_version=1,
                    reason="isolated real Broker migration",
                ),
                "c" * 64,
                str(uuid4()),
            )["id"]
            reviewer.review(req, "APPROVE", 1, "reviewed", "d" * 64, str(uuid4()))
            migration = CredentialMigration(
                connect_worker(db[0]), broker, worker.vault, control_enabled=False
            )
            r = SimpleNamespace(request=req, migration=migration, db=db, tmp=tmp_path, node=node)
            stage(r)
            store, _, _, _ = device(r)
            old = store._initial()
            old_client = Client(port, ca, old["username"], old["password"], old["client_id"])
            clients.append(old_client)
            assert old_client.publish(migration_topic(node, 2, "proof"), "{}") == 135
            receiver_secret = secrets.token_urlsafe(32)
            control(
                {
                    "command": "createRole",
                    "rolename": "migration-receiver",
                    "acls": boot["acls"](credential_migration=True),
                }
            )
            control(
                {
                    "command": "createClient",
                    "username": "migration-receiver",
                    "clientid": "migration-receiver",
                    "password": receiver_secret,
                    "roles": [{"rolename": "migration-receiver"}],
                }
            )
            reader = Client(port, ca, "migration-receiver", receiver_secret, "migration-receiver")
            clients.append(reader)
            assert reader.subscribe("huahai/identity/v1/devices/+/+/proof") == [1]
            profile = store.profile()
            fresh = Client(port, ca, profile["username"], profile["password"], profile["client_id"])
            clients.append(fresh)
            assert fresh.reason == 0
            assert fresh.subscribe(migration_topic(node, 2, "result")) == [1]
            proof = store.proof("real-broker-boot", int(datetime.now(UTC).timestamp() * 1000))
            assert fresh.publish(migration_topic(node, 2, "proof"), json.dumps(proof)) == 0
            wait(lambda: bool(reader.messages))
            receiver = CredentialProofHandler(
                connect_worker(db[0]),
                SimpleNamespace(get_control_key=lambda _n: KEY),
                SimpleNamespace(publish=lambda topic, raw, **_kw: reader.publish(topic, raw)),
            )
            assert (
                receiver.handle(reader.messages[-1][0], json.loads(reader.messages[-1][1]))
                == "DEVICE_CONFIRMED"
            )
            assert migration.reconcile(req)["status"] == "COMPLETE"
            receiver.handle(migration_topic(node, 2, "proof"), proof)
            wait(lambda: any(json.loads(raw)["status"] == "COMMITTED" for _, raw in fresh.messages))
            result = next(raw for _, raw in fresh.messages if json.loads(raw)["status"] == "COMMITTED")
            assert store.result(result) == "COMMITTED"
        finally:
            for client in clients:
                client.close()
            broker.close()

    main(hook)


def test_waiting_device_does_not_block_another_gateway_enrollment_or_revoke(rotation):
    r = rotation
    stage(r)
    other = str(uuid4())
    with psycopg.connect(r.db[0]) as c:
        c.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status) "
            "SELECT %s,station_id,%s,%s,'PENDING' FROM iot.gateways WHERE gateway_id=%s",
            (other, "migration-other-" + uuid4().hex[:8], "migration-other-" + uuid4().hex[:8], r.gateway),
        )
        c.execute(
            "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version) "
            "VALUES(%s,1,%s,'isolated-test-only')",
            (other, uuid4().hex * 2),
        )
        c.execute(
            "UPDATE iot.gateways SET serial_no=%s,auth_status='ACTIVE' WHERE gateway_id=%s",
            ("isolated-serial-" + uuid4().hex, other),
        )
        c.execute(
            "UPDATE iot.mqtt_admin_requests SET next_attempt_at=now()-interval '1 second' WHERE id=%s",
            (r.request,),
        )
    worker = MQTTProvisionWorker(
        connect_worker(r.db[0]), r.broker, r.worker.vault, migration_service=r.migration
    )
    for action, version, key in [("ENROLL", 0, "0"), ("REVOKE", 1, "2")]:
        req = r.applicant.request(
            dict(
                station_id=r.station,
                gateway_id=other,
                action=action,
                expected_version=version,
                reason="independent other gateway",
            ),
            key * 64,
            str(uuid4()),
        )["id"]
        r.reviewer.review(req, "APPROVE", 1, "reviewed", str(int(key) + 1) * 64, str(uuid4()))
        assert worker.process_once() == {"request_id": req, "status": "APPLIED"}
    with psycopg.connect(r.db[0]) as c:
        assert r.migration.get(c, r.request)["phase"] == "WAITING_DEVICE"


def test_proof_expiry_race_is_sanitized_rejection_and_does_not_stop_dispatcher(rotation, monkeypatch, caplog):
    from contextlib import contextmanager
    from datetime import timedelta

    import huahai_iot.credential_migration as module
    from huahai_iot.config_control_service import ControlHandler

    r = rotation
    stage(r)
    store, _, publisher, _ = device(r)
    store.profile()
    proof = store.proof("racing-proof", int(datetime.now(UTC).timestamp() * 1000))

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(hours=1)

    class ExpiryRace:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, query, *args, **kwargs):
            if "mqtt_record_credential_proof" in query:
                with monkeypatch.context() as patch:
                    patch.setattr(module, "datetime", Later)
                    assert r.migration.reconcile(r.request)["status"] == "EXPIRED"
            return self.connection.execute(query, *args, **kwargs)

    @contextmanager
    def race_connection():
        with connect_worker(r.db[0])() as c:
            yield ExpiryRace(c)

    receiver = CredentialProofHandler(
        race_connection, SimpleNamespace(get_control_key=lambda _n: KEY), publisher
    )
    handler = ControlHandler(SimpleNamespace(), credential_proof_handler=receiver)
    handler.process(
        SimpleNamespace(
            topic=migration_topic(r.node, 2, "proof"), qos=1, retain=False, payload=json.dumps(proof).encode()
        )
    )
    assert "Invalid control frame rejected" in caplog.text
    assert not publisher.messages


def test_natural_expiry_renewal_requires_new_approval_and_emergency_revoke_remains_blocked(db, tmp_path):
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    applicant, reviewer, station, gateway, node, broker, worker = enrolled(db, tmp_path)
    with psycopg.connect(db[0]) as c:
        c.execute(
            "UPDATE iot.mqtt_identities SET status='REVOKED',expires_at=now()-interval '1 second' "
            "WHERE gateway_id=%s",
            (gateway,),
        )
    req = applicant.request(
        dict(
            station_id=station,
            gateway_id=gateway,
            action="ROTATE",
            expected_version=1,
            reason="approved expiry renewal",
        ),
        "c" * 64,
        str(uuid4()),
    )["id"]
    reviewer.review(req, "APPROVE", 1, "explicit renewal", "d" * 64, str(uuid4()))
    service = CredentialMigration(connect_worker(db[0]), broker, worker.vault, control_enabled=False)
    assert service.stage(req, hardware_sha256=HARDWARE, control_epoch=1)["status"] == "WAITING_DEVICE"
    with psycopg.connect(db[0]) as c:
        assert c.execute(
            "SELECT status,credential_version FROM iot.mqtt_identities WHERE gateway_id=%s", (gateway,)
        ).fetchone() == ("REVOKED", 1)
    # Existing emergency revocation entry cannot be renewed through this exception.
    # Use another disposable fixture by terminating only the unconfirmed new task.
    from datetime import timedelta

    import huahai_iot.credential_migration as module

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(hours=1)

    original = module.datetime
    try:
        module.datetime = Later
        service.reconcile(req)
    finally:
        module.datetime = original

    revoke = applicant.request(
        dict(
            station_id=station,
            gateway_id=gateway,
            action="REVOKE",
            expected_version=1,
            reason="explicit emergency revocation",
        ),
        "e" * 64,
        str(uuid4()),
    )["id"]
    reviewer.review(revoke, "APPROVE", 1, "emergency revoke", "f" * 64, str(uuid4()))
    assert worker.process_once() == {"request_id": revoke, "status": "APPLIED"}
    with psycopg.connect(db[0]) as c:
        c.execute(
            "UPDATE iot.mqtt_identities SET expires_at=now()-interval '1 second' WHERE gateway_id=%s",
            (gateway,),
        )
    with pytest.raises(MetadataRepositoryError):
        applicant.request(
            dict(
                station_id=station,
                gateway_id=gateway,
                action="ROTATE",
                expected_version=2,
                reason="must not revive explicit revoke",
            ),
            "0" * 64,
            str(uuid4()),
        )


def test_committed_identity_survives_rollback_to_an_older_application_slot(rotation):
    import runpy

    r = rotation
    stage(r)
    store, receiver, publisher, _ = device(r)
    send_proof(r, store, receiver)
    r.migration.reconcile(r.request)
    send_proof(r, store, receiver)
    store.result(publisher.messages[-1][1])
    root = runpy.run_path(str(ROOT / "firmware/ed1_v2/main.py"))
    old_config = SimpleNamespace(**vars(store.config), CREDENTIAL_MIGRATION_ENABLED=True)
    assert old_config.MQTT_CREDENTIAL_VERSION == 1
    result = root["_committed_credentials"](old_config, store)
    assert result.MQTT_CREDENTIAL_VERSION == 2
    assert store.profile()["username"] == result.MQTT_USERNAME


@pytest.mark.parametrize(
    "slot", [{"status": "TRIAL_READY", "pending_slot": "B"}, {"status": "HEALTHY", "pending_slot": "B"}]
)
def test_local_maintenance_rejects_previously_staged_application_change(rotation, monkeypatch, slot):
    import runpy

    r = rotation
    script = runpy.run_path(str(ROOT / "scripts/ed1_stage_credential_migration.py"))
    config = SimpleNamespace(CREDENTIAL_MIGRATION_ENABLED=True, APP_ROOT=str(r.tmp), validate=lambda: True)
    (r.tmp / "main.py").write_bytes((ROOT / "firmware/ed1_v2/main.py").read_bytes())
    monkeypatch.delitem(sys.modules, "application", raising=False)
    with pytest.raises(ValueError, match="FINISH_APPLICATION_CHANGE"):
        script["execute"](
            config, "isolated-physical-uid", None, SimpleNamespace(state=lambda: slot), str(r.tmp / "main.py")
        )


def test_pending_identity_is_not_projected_into_legacy_config(rotation):
    import runpy

    r = rotation
    stage(r)
    store, _, _, _ = device(r)
    root = runpy.run_path(str(ROOT / "firmware/ed1_v2/main.py"))
    config = SimpleNamespace(**vars(store.config), CREDENTIAL_MIGRATION_ENABLED=True)
    assert root["_committed_credentials"](config, store).MQTT_CREDENTIAL_VERSION == 1


def test_operator_readonly_export_borrows_private_service_vault_without_minting(rotation, monkeypatch):
    import runpy

    r = rotation
    stage(r)
    module = runpy.run_path(str(ROOT / "scripts/export_credential_migration.py"))
    files = set(r.worker.vault.directory.iterdir())
    monkeypatch.setattr(module["os"], "geteuid", lambda: 0)
    vault = module["OperatorCredentialVault"](r.worker.vault.directory)
    service = CredentialMigration(connect_worker(r.db[0]), None, vault, control_enabled=False)
    packet = service.package(r.request, KEY)
    assert hashlib.sha256(packet["password"].encode()).hexdigest() == packet["credential_sha256"]
    with psycopg.connect(r.db[0]) as c:
        row = r.migration.get(c, r.request)
    from dataclasses import replace

    with pytest.raises(OSError):
        vault.get_or_create(replace(_identity(row["target_identity"]), approval_id=uuid4()))
    assert set(r.worker.vault.directory.iterdir()) == files
