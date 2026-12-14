"""Real PostgreSQL scoped onboarding, private delivery, signed readiness and cleanup."""

import base64
import hashlib
import hmac
import importlib.util
import json
import secrets
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from pydantic import ValidationError
from test_mqtt_admin_postgres import db as db  # noqa: F401
from test_mqtt_approval_postgres import actor_repo
from test_mqtt_provision_worker import FakeBroker

from huahai_iot.app_release import ReviewedRelease
from huahai_iot.gateway_onboarding_service import (
    OnboardingProofReceiver,
    OnboardingWorker,
    PrivateDelivery,
    cleanup_onboarding,
    control_key,
    install_digest,
)
from huahai_iot.mqtt_identity import ApprovedIdentity
from huahai_iot.mqtt_provision_worker import FileCredentialVault, MQTTProvisionWorker
from huahai_iot_admin.app_release_repository import AppReleaseRepository
from huahai_iot_admin.gateway_onboarding import OnboardingRepository, Probe
from huahai_iot_admin.metadata_repository import MetadataRepositoryError

ROOT = Path(__file__).resolve().parents[2]


def role_connect(dsn, role):
    def connect():
        conn = psycopg.connect(dsn)
        conn.execute("SET ROLE " + role)
        conn.commit()
        return conn

    return connect


@pytest.fixture
def setup(db, tmp_path):
    with psycopg.connect(db[0], autocommit=True) as conn:
        for p in sorted((ROOT / "sql/postgresql/sensor_config").glob("*.sql")):
            # First onboarding paths require the release/control foundational chain.
            if int(p.name[:3]) <= 18:
                conn.execute(
                    "\n".join(
                        line for line in p.read_text().splitlines() if not line.lstrip().startswith("\\")
                    )
                )
        conn.execute((ROOT / "sql/postgresql/gateway_onboarding/001_self_service.sql").read_text())
        # 下发查询要读型号名单；这里只用 130 的建表一节。
        hardware = (ROOT / "sql/baseline/next/130_gateway_hardware_models.sql").read_text()
        conn.execute(hardware.split("-- ── 1. ")[1].partition("\n")[2].split("-- ── 2. ")[0])
        conn.execute("UPDATE iot.simple_device_management SET enabled=true,reason='disposable test only'")
    mqtt, station, _ = actor_repo(db)
    repo = OnboardingRepository(mqtt.repository)
    spec = importlib.util.spec_from_file_location("bundle_build", ROOT / "scripts/build_ed1_v2_bundle.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    bundle = builder.build_bundle(
        tmp_path / "bundle",
        version="1.1.0",
        target_hardware="ED1-V2",
        vendor_firmware_min="2.1.6",
        vendor_firmware_max="2.1.6",
    )
    raw = bundle["manifest_raw"]
    release = ReviewedRelease(
        version="1.1.0",
        manifest=bundle["manifest"],
        manifest_raw=raw,
        package_sha256=hashlib.sha256(raw).hexdigest(),
        test_evidence_sha256="a" * 64,
        files={x["path"]: (bundle["app_dir"] / x["path"]).read_bytes() for x in bundle["manifest"]["files"]},
        artifact_directory="/private/test/only",
    )
    registered = AppReleaseRepository(
        operator_connect_factory=role_connect(db[0], "huahai_release_operator")
    ).register_reviewed_release(release)
    spec = importlib.util.spec_from_file_location(
        "install_build", ROOT / "scripts/register_gateway_install_bundle.py"
    )
    install = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(install)
    manifest, files, _ = install.load_bundle(tmp_path / "bundle")
    manifest["review_evidence_sha256"] = "b" * 64
    with role_connect(db[0], "huahai_release_operator")() as conn:
        bid = conn.execute(
            "SELECT operator_rpc.gateway_install_bundle_register(%s,%s,true)",
            (Jsonb(manifest), Jsonb(files)),
        ).fetchone()[0]["bundle_id"]
    return repo, station, str(bid), registered, bundle


def mutate(repo, state, kind, body=None, key=None):
    return repo.mutate(
        state["id"], state["version"], kind, body or {}, key or secrets.token_hex(32), str(uuid4())
    )


def test_install_bundle_registration_is_reviewed_immutable_and_operator_only(db, setup):
    with psycopg.connect(db[0]) as conn:
        manifest, files = conn.execute(
            "SELECT manifest,files FROM iot.gateway_install_bundles WHERE bundle_id=%s", (setup[2],)
        ).fetchone()
    statement = "SELECT operator_rpc.gateway_install_bundle_register(%s,%s,%s)"
    operator = role_connect(db[0], "huahai_release_operator")
    with operator() as conn:
        assert conn.execute(statement, (Jsonb(manifest), Jsonb(files), False)).fetchone()[0]["verified"]
        assert (
            conn.execute(statement, (Jsonb(manifest), Jsonb(files), True)).fetchone()[0]["bundle_id"]
            == setup[2]
        )
    for change, reason in [
        ({"review_evidence_sha256": None}, "INSTALL_BUNDLE_INVALID"),
        ({"package_sha256": "c" * 64}, "REVIEWED_RELEASE_REQUIRED"),
        ({"template_sha256": "d" * 64}, "INSTALL_DIGEST_INVALID"),
    ]:
        with operator() as conn, pytest.raises(psycopg.errors.RaiseException, match=reason):
            conn.execute(statement, (Jsonb(manifest | change), Jsonb(files), True))
    changed = manifest | {"template_sha256": "d" * 64}
    changed["install_sha256"] = install_digest(changed, files)
    with operator() as conn, pytest.raises(psycopg.errors.RaiseException, match="INSTALL_BUNDLE_IMMUTABLE"):
        conn.execute(statement, (Jsonb(changed), Jsonb(files), True))
    broken = [dict(item) for item in files]
    broken[0]["body_b64"] = base64.b64encode(b"corrupt").decode()
    oversized = files * 3
    for invalid, reason in [(broken, "INSTALL_FILE_INVALID"), (oversized, "INSTALL_BUNDLE_INVALID")]:
        with operator() as conn, pytest.raises(psycopg.errors.RaiseException, match=reason):
            conn.execute(statement, (Jsonb(manifest), Jsonb(invalid), True))
    with (
        role_connect(db[0], "huahai_admin_login")() as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute(statement, (Jsonb(manifest), Jsonb(files), True))


def detected(repo, station):
    state = repo.create(station, "测试盒子", "测试位置", None, secrets.token_hex(32), str(uuid4()))
    return mutate(
        repo,
        state,
        "probe",
        dict(
            hardware="ED1-V2",
            vendor_firmware="2.1.6",
            uid=uuid4().hex,
            free_bytes=1000000,
            existing_identity=False,
        ),
    )


def provisioning(db, setup, tmp_path):
    repo, station, bid, release, bundle = setup
    state = mutate(repo, detected(repo, station), "prepare", {"bundle_id": bid})
    broker = FakeBroker()
    mqtt_dir = tmp_path / "mqtt"
    vault = FileCredentialVault(mqtt_dir)
    mqtt_worker = MQTTProvisionWorker(
        role_connect(db[0], "huahai_mqtt_provisioner"), broker, vault, control_enabled=True
    )
    assert mqtt_worker.process_once()["status"] == "APPLIED"
    control_dir = tmp_path / "keys"
    control_dir.mkdir(mode=0o700)
    worker = OnboardingWorker(
        role_connect(db[0], "huahai_gateway_onboarding_worker"), control_directory=control_dir
    )
    assert worker.process_once()["phase"] == "INSTALL_READY"
    state = repo.get(state["id"])
    delivery = PrivateDelivery(
        role_connect(db[0], "huahai_gateway_onboarding_worker"),
        mqtt_directory=mqtt_dir,
        control_directory=control_dir,
        config_templates=[(ROOT / "firmware/ed1_v2/config.example.py").read_text()],
    )
    return state, delivery, control_dir, broker, mqtt_worker


def test_atomic_create_and_scoped_replay(db, setup):
    repo, station, *_ = setup
    key = secrets.token_hex(32)
    state = repo.create(station, "盒子A", "东侧", None, key, str(uuid4()))
    again = repo.create(station, "盒子A", "东侧", None, key, str(uuid4()))
    assert again["id"] == state["id"]
    with pytest.raises(MetadataRepositoryError):
        repo.create(station, "不同名称", "东侧", None, key, str(uuid4()))
    other, _, _ = actor_repo(db)
    # Same base permission does not allow another actor to take over installation.
    with pytest.raises(MetadataRepositoryError):
        OnboardingRepository(other.repository).mutate(state["id"], 1, "probe", {}, "b" * 64, str(uuid4()))
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM iot.gateway_onboardings").fetchone()[0] == 1


def test_private_delivery_replay_and_signed_readiness_without_browser_report(db, setup, tmp_path):
    repo = setup[0]
    state, delivery, keys, _, _ = provisioning(db, setup, tmp_path)
    token = secrets.token_urlsafe(48)
    state = mutate(repo, state, "delivery", {"delivery_token": token})
    payload = delivery.deliver(state["id"], token)
    assert (
        hashlib.sha256(json.dumps(delivery.deliver(state["id"], token), sort_keys=True).encode()).digest()
        == hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).digest()
    )
    config = {}
    exec(base64.b64decode(payload["device_config_b64"]), config)
    assert config["NETWORK_MODE"] == "LTE" and config["HARDWARE"] == "ED1-V2"
    assert config["validate"]() is True
    assert "MQTT_PASSWORD" not in json.dumps(repo.get(state["id"]))
    with pytest.raises(ValueError):
        delivery.deliver(state["id"], secrets.token_urlsafe(48))
    caps = {
        "max_devices": 16,
        "max_channels": 64,
        "app_version": setup[3].version,
        "app_package_sha256": setup[3].package_sha256,
        "local_health": "HEALTHY",
    }
    hello = {
        "node": config["NODE_ID"],
        "epoch": 1,
        "boot_id": "boot-123",
        "boot_nonce": "nonce-123",
        "capabilities": caps,
    }
    proof = {
        "session_id": state["id"],
        "install_nonce": payload["install_nonce"],
        "observed_at_ms": int(datetime.now(UTC).timestamp() * 1000),
    }
    parts = [
        "HH-GATEWAY-ONBOARDING-v1",
        proof["session_id"],
        proof["install_nonce"],
        hello["node"],
        "1",
        hello["boot_id"],
        hello["boot_nonce"],
        caps["app_version"],
        caps["app_package_sha256"],
        "16",
        "64",
        str(proof["observed_at_ms"]),
        "HEALTHY",
    ]
    proof["signature"] = hmac.new(
        bytes.fromhex(control_key(keys, hello["node"])), "\n".join(parts).encode(), hashlib.sha256
    ).hexdigest()
    caps["onboarding_proof"] = proof
    receiver = OnboardingProofReceiver(
        role_connect(db[0], "huahai_gateway_onboarding_worker"), control_directory=keys
    )
    assert receiver.handle_hello("huahai/control/v1/devices/" + hello["node"] + "/hello", hello)
    assert repo.get(state["id"])["phase"] == "READY"
    with pytest.raises(ValueError):
        delivery.deliver(state["id"], token)
    assert receiver.handle_hello("huahai/control/v1/devices/" + hello["node"] + "/hello", hello) is False


def test_cancel_revokes_only_attempt_identity(db, setup, tmp_path):
    repo = setup[0]
    state, _, _, broker, worker = provisioning(db, setup, tmp_path)
    state = mutate(repo, state, "cancel")
    assert state["phase"] == "CANCEL_PENDING"
    with role_connect(db[0], "huahai_mqtt_provisioner")() as conn:
        assert cleanup_onboarding(conn, broker)["phase"] == "CLOSED"
    assert repo.get(state["id"])["phase"] == "CANCELLED"
    with psycopg.connect(db[0]) as conn:
        assert (
            conn.execute(
                "SELECT status FROM iot.mqtt_identities WHERE gateway_id=%s", (state["gateway_id"],)
            ).fetchone()[0]
            == "REVOKED"
        )


def test_wrong_profile_and_stale_version_are_rejected(db, setup):
    repo, station, *_ = setup
    state = repo.create(station, "盒子", "", None, "a" * 64, str(uuid4()))
    body = dict(
        hardware="ED1-V2",
        vendor_firmware="2.1.6",
        uid=uuid4().hex,
        free_bytes=1000000,
        existing_identity=True,
    )
    with pytest.raises(MetadataRepositoryError):
        mutate(repo, state, "probe", body)
    body["existing_identity"] = False
    updated = mutate(repo, state, "probe", body)
    with pytest.raises(MetadataRepositoryError):
        mutate(repo, state, "probe", body)
    assert updated["phase"] == "DETECTED"


def test_expiry_candidate_cannot_downgrade_ready_after_snapshot(db, setup, tmp_path):
    repo = setup[0]
    state = mutate(repo, detected(repo, setup[1]), "prepare", {"bundle_id": setup[2]})
    role = role_connect(db[0], "huahai_gateway_onboarding_worker")

    class Capture:
        def __init__(self, conn):
            self.conn = conn

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.conn.__exit__(*args)

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def execute(self, sql, params=None):
            result = self.conn.execute(sql, params)
            if sql.startswith("SELECT id,gateway_id"):
                with psycopg.connect(db[0]) as other:
                    other.execute(
                        """UPDATE iot.gateway_onboardings SET phase='READY',ready_at=now(),
expires_at=now()-interval '1 second' WHERE id=%s""",
                        (state["id"],),
                    )
            return result

    keys = tmp_path / "keys"
    keys.mkdir(mode=0o700)
    worker = OnboardingWorker(lambda: Capture(role()), control_directory=keys)
    assert worker.process_once() is None
    assert repo.get(state["id"])["phase"] == "READY"
    assert not list(keys.iterdir())


def test_complete_install_manifest_binds_root_and_template(db, setup, tmp_path):
    from huahai_iot.gateway_onboarding_service import install_digest, validate_install_files

    spec = importlib.util.spec_from_file_location(
        "install_test", ROOT / "scripts/register_gateway_install_bundle.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    load_bundle = module.load_bundle
    manifest, files, _ = load_bundle(setup[4]["output_dir"])
    assert manifest["install_sha256"] == install_digest(manifest, files)
    changed = [dict(f) for f in files]
    item = next(f for f in changed if f["path"] == "main.py")
    raw = b"changed root launcher"
    item.update(
        body_b64=base64.b64encode(raw).decode(), size=len(raw), sha256=hashlib.sha256(raw).hexdigest()
    )
    validate_install_files(
        changed
    )  # Internally consistent bytes still need separate reviewed bundle binding.
    assert install_digest(manifest, changed) != manifest["install_sha256"]


def test_cancelled_attempt_can_rotate_and_retry_same_owned_gateway(db, setup, tmp_path):
    repo = setup[0]
    state, _, _, broker, _ = provisioning(db, setup, tmp_path)
    state = mutate(repo, state, "cancel")
    with role_connect(db[0], "huahai_mqtt_provisioner")() as conn:
        cleanup_onboarding(conn, broker)
    closed = repo.get(state["id"])
    renewed = repo.begin(state["gateway_id"], "重新接入", "", secrets.token_hex(32), str(uuid4()))
    with psycopg.connect(db[0]) as conn:
        uid = conn.execute(
            "SELECT probe->>'uid' FROM iot.gateway_onboardings WHERE id=%s", (closed["id"],)
        ).fetchone()[0]
    renewed = mutate(
        repo,
        renewed,
        "probe",
        dict(
            hardware="ED1-V2",
            vendor_firmware="2.1.6",
            uid=uid,
            free_bytes=1000000,
            existing_identity=True,
            previous_session_id=closed["id"],
        ),
    )
    renewed = mutate(repo, renewed, "prepare", {"bundle_id": setup[2]})
    with psycopg.connect(db[0]) as conn:
        action, expected = conn.execute(
            """SELECT action,expected_version FROM iot.mqtt_admin_requests WHERE id=
(SELECT mqtt_request_id FROM iot.gateway_onboardings WHERE id=%s)""",
            (renewed["id"],),
        ).fetchone()
        assert (action, expected) == ("ROTATE", 1)
        assert (
            conn.execute(
                "SELECT control_epoch FROM iot.gateway_onboardings WHERE id=%s", (renewed["id"],)
            ).fetchone()[0]
            == 2
        )


def test_field_gateway_gets_automatic_configuration_baseline(db, setup, tmp_path):
    repo, station, *_ = setup
    with psycopg.connect(db[0]) as conn:
        conn.execute(
            """UPDATE iot.organizations SET data_truth='FIELD_UNVERIFIED' WHERE organization_id=
(SELECT organization_id FROM iot.stations WHERE station_id=%s)""",
            (station,),
        )
        conn.execute(
            """UPDATE iot.stations SET source_type='DEVICE',data_truth='FIELD_UNVERIFIED',
field_telemetry_verified=false WHERE station_id=%s""",
            (station,),
        )
    test_private_delivery_replay_and_signed_readiness_without_browser_report(db, setup, tmp_path)
    with psycopg.connect(db[0]) as conn:
        assert conn.execute(
            "SELECT commissioned_by,max_devices,max_channels FROM iot.sensor_app_gateway_baselines"
        ).fetchone() == ("ONBOARDING_PROOF", 16, 64)


def test_recovery_cancel_before_rotate_applied_closes_exact_old_identity(db, setup, tmp_path):
    repo = setup[0]
    state, _, keys, broker, _ = provisioning(db, setup, tmp_path)
    state = mutate(repo, state, "cancel")
    with role_connect(db[0], "huahai_mqtt_provisioner")() as conn:
        cleanup_onboarding(conn, broker)
    closed = repo.get(state["id"])
    retry = repo.begin(state["gateway_id"], "重试", "", secrets.token_hex(32), str(uuid4()))
    with psycopg.connect(db[0]) as conn:
        uid = conn.execute(
            "SELECT probe->>'uid' FROM iot.gateway_onboardings WHERE id=%s", (closed["id"],)
        ).fetchone()[0]
    retry = mutate(
        repo,
        retry,
        "probe",
        dict(
            hardware="ED1-V2",
            vendor_firmware="2.1.6",
            uid=uid,
            free_bytes=1000000,
            existing_identity=False,
            previous_session_id=closed["id"],
        ),
    )
    retry = mutate(repo, retry, "prepare", {"bundle_id": setup[2]})
    retry = mutate(repo, retry, "cancel")
    worker = OnboardingWorker(role_connect(db[0], "huahai_gateway_onboarding_worker"), control_directory=keys)
    worker.process_once()
    with role_connect(db[0], "huahai_mqtt_provisioner")() as conn:
        assert cleanup_onboarding(conn, broker)["phase"] == "CLOSED"
    assert repo.get(retry["id"])["phase"] == "CANCELLED"
    with psycopg.connect(db[0]) as conn:
        assert conn.execute(
            "SELECT status,credential_version FROM iot.mqtt_identities WHERE gateway_id=%s",
            (state["gateway_id"],),
        ).fetchone() == ("REVOKED", 1)


def test_old_closed_session_does_not_authorize_later_independent_identity(db, setup, tmp_path):
    repo = setup[0]
    state, _, _, broker, _ = provisioning(db, setup, tmp_path)
    state = mutate(repo, state, "cancel")
    with role_connect(db[0], "huahai_mqtt_provisioner")() as conn:
        cleanup_onboarding(conn, broker)
    with psycopg.connect(db[0]) as conn:
        conn.execute(
            "UPDATE iot.mqtt_identities SET credential_version=credential_version+1 WHERE gateway_id=%s",
            (state["gateway_id"],),
        )
    with pytest.raises(MetadataRepositoryError):
        repo.begin(state["gateway_id"], "不应接管", "", secrets.token_hex(32), str(uuid4()))


@pytest.mark.parametrize("violation", [None, "prior_ready", "different_uid"])
def test_cancelled_device_first_install_can_retry_only_same_unready_box(db, setup, tmp_path, violation):
    repo, station = setup[:2]
    with psycopg.connect(db[0]) as c:
        c.execute(
            (ROOT / "sql/postgresql/gateway_onboarding/004_credential_migration_profile.sql").read_text()
        )
        c.execute(
            "UPDATE iot.organizations SET data_truth='FIELD_UNVERIFIED' WHERE organization_id="
            "(SELECT organization_id FROM iot.stations WHERE station_id=%s)",
            (station,),
        )
        c.execute(
            "UPDATE iot.stations SET source_type='DEVICE',data_truth='FIELD_UNVERIFIED' WHERE station_id=%s",
            (station,),
        )
    state, _, keys, broker, mqtt = provisioning(db, setup, tmp_path)
    state = mutate(repo, state, "cancel")
    with role_connect(db[0], "huahai_mqtt_provisioner")() as c:
        cleanup_onboarding(c, broker)
    closed = repo.get(state["id"])
    renewed = repo.begin(state["gateway_id"], "同盒子首次安装重试", "", secrets.token_hex(32), str(uuid4()))
    with psycopg.connect(db[0]) as c:
        uid = c.execute(
            "SELECT probe->>'uid' FROM iot.gateway_onboardings WHERE id=%s", (closed["id"],)
        ).fetchone()[0]
    renewed = mutate(
        repo,
        renewed,
        "probe",
        dict(
            hardware="ED1-V2",
            vendor_firmware="2.1.6",
            uid=uid,
            free_bytes=1000000,
            existing_identity=True,
            previous_session_id=closed["id"],
        ),
    )
    renewed = mutate(repo, renewed, "prepare", {"bundle_id": setup[2]})
    with psycopg.connect(db[0]) as c:
        if violation == "prior_ready":
            c.execute("UPDATE iot.gateway_onboardings SET ready_at=now() WHERE id=%s", (closed["id"],))
        elif violation == "different_uid":
            c.execute(
                "UPDATE iot.gateway_onboardings SET hardware_hash=repeat('f',64) WHERE id=%s",
                (renewed["id"],),
            )
    before = len(broker.passwords_applied)
    assert mqtt.process_once()["status"] == ("APPLIED" if violation is None else "FAILED")
    if violation is None:
        worker = OnboardingWorker(
            role_connect(db[0], "huahai_gateway_onboarding_worker"), control_directory=keys
        )
        assert worker.process_once()["phase"] == "INSTALL_READY"
    else:
        assert len(broker.passwords_applied) == before


# ── 按型号下发（不需要数据库） ──────────────────────────────────────────────

OLD_TEMPLATE = (ROOT / "firmware/ed1_v2/config.example.py").read_text()
NEW_TEMPLATE_PATH = ROOT / "firmware/ed1_v2/config.v2.example.py"
SESSION, GATEWAY, APPROVAL = (UUID(int=n) for n in (1, 2, 3))


class ScriptedConnection:
    """按语句里的关键字返回预置行，并记下写入语句。"""

    def __init__(self, answers):
        self.answers, self.writes = answers, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def commit(self):
        pass

    def transaction(self):
        return self

    def execute(self, sql, params=()):
        if not sql.lstrip().startswith("SELECT"):
            self.writes.append((sql, params))
        row = next((row for marker, row in self.answers if marker in sql), None)
        return SimpleNamespace(fetchone=lambda: row)


def install_file(path, raw=b"# synthetic\n"):
    return dict(
        path=path,
        size=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        body_b64=base64.b64encode(raw).decode(),
    )


def deliver_bytes(tmp_path, *, hardware, vendor_firmware, network_mode, template, loaded):
    """跑真实的 PrivateDelivery.deliver，只把数据库换成预置行；返回写进盒子的配置原文。"""
    mqtt, keys = tmp_path / "mqtt", tmp_path / "keys"
    keys.mkdir(mode=0o700)
    (keys / "node-1.key").write_text("a" * 64)
    (keys / "node-1.key").chmod(0o600)
    expires = datetime(2099, 1, 1, tzinfo=UTC)
    FileCredentialVault(mqtt).get_or_create(
        ApprovedIdentity(GATEWAY, APPROVAL, "node-1", "user-1", "client-1", 1, expires)
    )
    secret = json.loads((mqtt / f"{APPROVAL}.json").read_text()) | {"credential": "synthetic-password"}
    (mqtt / f"{APPROVAL}.json").write_text(json.dumps(secret))
    files = [
        install_file(p)
        for p in ("main.py", "app_slots.py", "config_store.py", "isrgrootx1.pem", "ed1/manifest.json")
    ]
    manifest = {"package_sha256": "b" * 64, "template_sha256": hashlib.sha256(template.encode()).hexdigest()}
    manifest["install_sha256"] = install_digest(manifest, files)
    token = "t" * 64
    row = (
        "INSTALLING",
        hashlib.sha256(token.encode()).hexdigest(),
        expires,
        expires,
        1,
        "nonce-1",
        1,
        APPROVAL,
        {"uid": "0" * 12},
        "node-1",
        "user-1",
        "client-1",
        1,
        "ACTIVE",
        "SYNCED",
        expires,
        "TEST_ONLY",
        files,
        manifest,
        "9.9.9",
        hardware,
        vendor_firmware,
        network_mode,
    )
    conn = ScriptedConnection(
        [("SELECT gateway_id FROM iot.gateway_onboardings", (GATEWAY,)), ("s.delivery_hash", row)]
    )
    delivery = PrivateDelivery(
        lambda: conn, mqtt_directory=mqtt, control_directory=keys, config_templates=loaded
    )
    return base64.b64decode(delivery.deliver(str(SESSION), token)["device_config_b64"])


def test_delivery_fills_config_from_bundle_model(tmp_path):
    new = NEW_TEMPLATE_PATH.read_text()
    cfg = {}
    exec(
        deliver_bytes(
            tmp_path,
            hardware="ED2-V1",
            vendor_firmware="0.1.1",
            network_mode="WIFI",
            template=new,
            loaded=[OLD_TEMPLATE, new],
        ),
        cfg,
    )
    assert (cfg["HARDWARE"], cfg["VENDOR_FIRMWARE"], cfg["NETWORK_MODE"]) == ("ED2-V1", "0.1.1", "WIFI")
    assert cfg["WIFI_SSID"] == "" and cfg["WIFI_PASSWORD"] == ""
    with pytest.raises(ValueError):
        cfg["validate"]()  # 浏览器没填 WiFi 之前盒子不会启动
    cfg.update(WIFI_SSID="synthetic-ssid", WIFI_PASSWORD="synthetic-only")
    assert cfg["validate"]() is True
    cfg["NETWORK_MODE"] = "LTE"
    with pytest.raises(ValueError):
        cfg["validate"]()  # ED2 没有 4G


def test_delivery_picks_template_by_fingerprint(tmp_path):
    ed1 = dict(hardware="ED1-V2", vendor_firmware="2.1.6", network_mode="LTE", template=OLD_TEMPLATE)
    new = NEW_TEMPLATE_PATH.read_text()
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    raw = deliver_bytes(tmp_path / "a", **ed1, loaded=[new, OLD_TEMPLATE])
    # 同样的输入在改动前的代码上生成的原文指纹
    assert (
        hashlib.sha256(raw).hexdigest() == "93b71d03f750171886f0f63e8c29eeafcbe74448134ae94c9452eaed5f9bb0a2"
    )
    with pytest.raises(ValueError, match="REVIEWED_INSTALL_BUNDLE_MISMATCH"):
        deliver_bytes(tmp_path / "b", **ed1, loaded=[new])


def test_hello_records_bundle_hardware_and_updates(tmp_path):
    (tmp_path / "node-1.key").write_text("a" * 64)
    (tmp_path / "node-1.key").chmod(0o600)
    tmp_path.chmod(0o700)
    expires = datetime(2099, 1, 1, tzinfo=UTC)
    caps = {
        "max_devices": 16,
        "max_channels": 64,
        "app_version": "9.9.9",
        "app_package_sha256": "b" * 64,
        "local_health": "HEALTHY",
    }
    at = int(datetime.now(UTC).timestamp() * 1000)
    parts = [
        "HH-GATEWAY-ONBOARDING-v1",
        str(SESSION),
        "nonce-1",
        "node-1",
        "1",
        "boot-1",
        "boot-nonce",
        "9.9.9",
        "b" * 64,
        "16",
        "64",
        str(at),
        "HEALTHY",
    ]
    signature = hmac.new(bytes.fromhex("a" * 64), "\n".join(parts).encode(), hashlib.sha256).hexdigest()
    caps["onboarding_proof"] = {
        "session_id": str(SESSION),
        "install_nonce": "nonce-1",
        "observed_at_ms": at,
        "signature": signature,
    }
    row = (
        "WAITING_DEVICE",
        expires,
        "nonce-1",
        1,
        expires,
        1,
        "node-1",
        1,
        "ACTIVE",
        "SYNCED",
        "9.9.9",
        "b" * 64,
        UUID(int=4),
        "ED2-V1",
        "0.1.1",
    )
    station = UUID(int=5)
    conn = ScriptedConnection(
        [
            ("SELECT gateway_id FROM iot.gateway_onboardings", (GATEWAY,)),
            ("s.install_nonce", row),
            ("st.organization_id", (station, UUID(int=6), "DEVICE", APPROVAL, station)),
        ]
    )
    receiver = OnboardingProofReceiver(lambda: conn, control_directory=tmp_path)
    assert receiver.handle_hello(
        "huahai/control/v1/devices/node-1/hello",
        {"node": "node-1", "epoch": 1, "boot_id": "boot-1", "boot_nonce": "boot-nonce", "capabilities": caps},
    )
    # 覆盖旧 ED1 能力行的真实写入见 tests/farm/test_gateway_hardware_130_postgres.py
    for table in ("sensor_app_gateway_baselines", "sensor_app_gateway_capabilities"):
        sql, params = next(w for w in conn.writes if table in w[0])
        assert "ED2-V1" in params and "0.1.1" in params and "ED1-V2" not in sql


def test_probe_dto_accepts_new_model_and_rejects_junk():
    base = dict(
        expected_version=1,
        hardware="ED2-V1",
        vendor_firmware="0.1.1",
        uid="0" * 12,
        free_bytes=1,
        existing_identity=False,
    )
    uname = "HaaS506-ED2 module V0.1.1 NONE with ESP32S31"
    assert Probe(**base, uname_machine=uname).uname_machine == uname
    assert Probe(**base).uname_machine is None
    for junk in (
        {"hardware": "ED2 V1"},
        {"hardware": "ED2-V1\n"},
        {"vendor_firmware": "0.1.1-beta"},
        {"uname_machine": "x" * 129},
        {"uname_machine": "型号"},
        {"uname_machine": ""},
    ):
        with pytest.raises(ValidationError):
            Probe(**(base | junk))


def test_register_script_accepts_ed2_bundle(tmp_path):
    def script(name):
        spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def load(folder, low, high):
        script("build_ed1_v2_bundle").build_bundle(
            tmp_path / folder, target_hardware="ED2-V1", vendor_firmware_min=low, vendor_firmware_max=high,
            config_template="config.v2.example.py",
        )
        return script("register_gateway_install_bundle").load_bundle(tmp_path / folder)[0]

    assert load("ok", "0.1.1", "0.1.1")["target_hardware"] == "ED2-V1"
    with pytest.raises(ValueError):
        load("range", "0.1.1", "0.1.2")
