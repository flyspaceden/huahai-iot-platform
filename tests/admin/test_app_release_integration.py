"""Real PostgreSQL coverage for the APP_RELEASE registry and dispatch boundary.

The fixture is deliberately opt-in: it creates and destroys a disposable
database from ``HUAI_MQTT_TEST_DSN`` and uses only a TEST_ONLY MQTT identity.
It never talks to a broker, downloads an artifact, or uses a production key.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from huahai_iot.app_release import (
    AppReleaseService,
    ReviewedRelease,
)
from huahai_iot.config_dispatch import DownloadGrant, control_topic
from huahai_iot_admin.app_release_repository import AppReleaseRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.postgres_repository import PostgresPhase2Repository


def _sql(path: Path) -> str:
    return "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("\\"))


@pytest.fixture
def app_db(request):
    dsn = os.getenv("HUAI_MQTT_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable HUAI_MQTT_TEST_DSN")
    name = "app_release_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime') "
            "THEN CREATE ROLE huahai_runtime NOLOGIN; END IF; END $$"
        )
        connection.execute(f"CREATE DATABASE {name}")

    def cleanup() -> None:
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(f"DROP DATABASE {name} WITH (FORCE)")

    request.addfinalizer(cleanup)
    owner_dsn = make_conninfo(**(conninfo_to_dict(dsn) | {"dbname": name}))
    root = Path(__file__).resolve().parents[2]
    paths = [root / "sql/postgresql/001_schema.sql", root / "sql/postgresql/002_demo_seed.sql"]
    paths += [
        path
        for path in sorted((root / "sql/postgresql/migrations").glob("*.sql"))
        if not path.name.endswith("_rollback.sql")
    ]
    paths += sorted((root / "sql/postgresql/mqtt").glob("*.sql"))
    paths += [
        root / "sql/postgresql/sensor_config" / name
        for name in (
            "001_configuration_journal.sql",
            "002_template_catalog.sql",
            "003_control_dispatch.sql",
            "004_channel_telemetry.sql",
            "005_measurement_points.sql",
            "006_sensor_documents.sql",
            "007_app_releases.sql",
        )
    ]
    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        for path in paths:
            connection.execute(_sql(path))
        connection.execute("ALTER ROLE huahai_admin_login LOGIN PASSWORD 'app-release-test-only'")
    login_dsn = make_conninfo(
        **(
            conninfo_to_dict(owner_dsn)
            | {"user": "huahai_admin_login", "password": "app-release-test-only"}
        )
    )
    return owner_dsn, login_dsn


def _package(version: str, payload: bytes) -> ReviewedRelease:
    entry = {"path": "application.py", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
    manifest = {
        "schema": "HH-APP-PACKAGE-v1",
        "version": version,
        "files": [entry],
        "total_size": len(payload),
        "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0",
        "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    raw = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return ReviewedRelease(
        version=version,
        manifest=manifest,
        manifest_raw=raw,
        package_sha256=hashlib.sha256(raw).hexdigest(),
        test_evidence_sha256="a" * 64,
        files={"application.py": payload},
        artifact_directory="/private/operator/reviewed",
    )


class _OperatorConnection:
    def __init__(self, dsn: str):
        self.connection = psycopg.connect(dsn)
        self.connection.execute("SET ROLE huahai_release_operator")

    def __enter__(self):
        return self.connection

    def __exit__(self, *args):
        return self.connection.__exit__(*args)


class _ServiceConnection:
    def __init__(self, dsn: str):
        self.connection = psycopg.connect(dsn)
        self.connection.execute("SET ROLE huahai_config_dispatch")

    def __enter__(self):
        return self.connection

    def __exit__(self, *args):
        return self.connection.__exit__(*args)


class _KeyVault:
    def get_control_key(self, node: str) -> bytes:
        return b"K" * 32


class _Publisher:
    def __init__(self):
        self.messages: list[tuple[str, bytes, int, bool]] = []

    def publish(self, topic: str, payload: bytes, *, qos: int, retain: bool) -> bool:
        self.messages.append((topic, payload, qos, retain))
        return True


class _GrantIssuer:
    def __init__(self):
        self.tokens: dict[str, str] = {}

    def issue(self, *, node: str, revision: str, payload_sha256: str) -> DownloadGrant:
        token = f"app-grant-{revision}"
        self.tokens[revision] = token
        return DownloadGrant(token, datetime.now(UTC) + timedelta(minutes=5))


def _seed_identity(owner_dsn: str, node: str):
    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        station, organization, gateway = connection.execute(
            "SELECT s.station_id,s.organization_id,g.gateway_id FROM iot.stations s "
            "JOIN iot.gateways g USING(station_id) WHERE g.node_id=%s",
            (node,),
        ).fetchone()
        connection.execute(
            "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,credential_version,"
            "status,sync_status,expires_at) VALUES(%s,%s,%s,%s,1,'ACTIVE','SYNCED',now()+interval '1 day')",
            (gateway, node, f"app-{uuid4().hex}", f"client-{uuid4().hex}"),
        )
        connection.execute(
            "INSERT INTO iot.sensor_app_gateway_capabilities(gateway_id,hardware,vendor_firmware,"
            "config_schema,launcher_version) VALUES(%s,'ED1-V1','1.4.0','HH-CONFIG-v1','1.1.0')",
            (gateway,),
        )
    return station, organization, gateway


def _admin_repository(owner_dsn: str, login_dsn: str, station, organization):
    with psycopg.connect(owner_dsn) as connection:
        user = connection.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
            "VALUES(%s,'app release test','$argon2id$v=19$m=65536,t=3,p=4$test$test',"
            "'ACTIVE','NOT_ENROLLED') "
            "RETURNING user_id",
            (f"app-release-{uuid4().hex}",),
        ).fetchone()[0]
        role = connection.execute(
            "SELECT role_id FROM iam.roles WHERE role_code='STATION_OPERATOR'"
        ).fetchone()[0]
        connection.execute("INSERT INTO iam.user_roles(user_id,role_id) VALUES(%s,%s)", (user, role))
        connection.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (user, organization),
        )
        connection.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
            (user, station),
        )
    repository = PostgresPhase2Repository(connect_factory=lambda: psycopg.connect(login_dsn))
    now = datetime.now(UTC)
    session = AdminSession(
        session_id=str(uuid4()),
        family_id=str(uuid4()),
        user_id=str(user),
        user_version=1,
        token_hash="b" * 64,
        csrf_hash="c" * 64,
        issued_at=now,
        last_seen_at=now,
        idle_expires_at=now + timedelta(minutes=30),
        absolute_expires_at=now + timedelta(hours=1),
        auth_time=now,
        mfa_assurance=False,
    )
    repository.create_session(session)
    resolution = repository.resolve_session(session.token_hash, now)
    assert resolution.state.value == "ACTIVE"
    return AppReleaseRepository(repository), repository


def test_real_pg_registry_dispatch_download_ack_and_rollback(app_db):
    owner_dsn, login_dsn = app_db
    node = "crop_station_01"
    station, organization, gateway = _seed_identity(owner_dsn, node)
    operator = AppReleaseRepository(
        operator_connect_factory=lambda: _OperatorConnection(owner_dsn),
    )
    first = operator.register_reviewed_release(_package("1.0.0", b"print('one')\n"))
    second = operator.register_reviewed_release(_package("1.1.0", b"print('two')\n"))
    admin, admin_core = _admin_repository(owner_dsn, login_dsn, station, organization)
    assert admin_core.get_gateway(str(gateway)) is not None
    deployment = admin.create_deployment(gateway, first.version, 0, "create-first", uuid4())
    assert deployment["status"] == "PENDING_RELEASE" and deployment["device_applied"] is False
    replayed = admin.create_deployment(gateway, first.version, 0, "create-first", uuid4())
    assert replayed["replayed"] is True and replayed["deployment_id"] == deployment["deployment_id"]

    service_repository = AppReleaseRepository(connect_factory=lambda: _ServiceConnection(owner_dsn))
    publisher = _Publisher()
    issuer = _GrantIssuer()
    service = AppReleaseService(
        service_repository,
        key_vault=_KeyVault(),
        publisher=publisher,
        download_grant_issuer=issuer,
    )
    hello = {
        "node": node,
        "epoch": 1,
        "boot_nonce": "boot-one",
        "boot_id": "boot-one",
        "reported_revision": None,
        "reported_hash": None,
        "capabilities": {"app_slots": ["A", "B"]},
    }
    first_offer = service.handle_hello(control_topic(node, "hello"), hello)
    assert first_offer.published and first_offer.offer is not None
    assert first_offer.offer.seq == 1
    first_ack = service.handle_ack(
        control_topic(node, "ack"),
        {
            "node": node,
            "epoch": 1,
            "seq": first_offer.offer.seq,
            "ack_seq": 1,
            "nonce": "boot-one",
            "boot_id": "boot-one",
            "version": first.version,
            "package_sha256": first.package_sha256,
            "destination_slot": "B",
            "status": "HEALTHY",
            "local_health": "HEALTHY",
            "cloud_confirmation": False,
        },
    )
    assert first_ack.accepted and first_ack.advanced
    token_hash = hashlib.sha256(issuer.tokens[first.version].encode()).hexdigest()
    assert (
        service_repository.get_manifest(node, first.version, token_hash).package_sha256
        == first.package_sha256
    )
    assert service_repository.get_file(node, first.version, "application.py", token_hash) == b"print('one')\n"
    with pytest.raises(MetadataRepositoryError) as foreign:
        service_repository.get_manifest(node, first.version, hashlib.sha256(b"foreign").hexdigest())
    assert foreign.value.status_code == 403
    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        first_offer_id = connection.execute(
            "SELECT offer_id FROM iot.sensor_app_offers "
            "WHERE gateway_id=%s::uuid AND control_epoch=1 AND seq=%s",
            (gateway, first_offer.offer.seq),
        ).fetchone()[0]
        connection.execute(
            "UPDATE iot.sensor_app_download_grants SET expires_at=now()-interval '1 second' "
            "WHERE offer_id=%s::uuid",
            (first_offer_id,),
        )
    with pytest.raises(MetadataRepositoryError) as expired:
        service_repository.get_manifest(node, first.version, token_hash)
    assert expired.value.status_code == 403
    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        connection.execute(
            "UPDATE iot.sensor_app_download_grants "
            "SET expires_at=now()+interval '5 minutes',revoked_at=now() "
            "WHERE offer_id=%s::uuid",
            (first_offer_id,),
        )
    with pytest.raises(MetadataRepositoryError) as revoked:
        service_repository.get_manifest(node, first.version, token_hash)
    assert revoked.value.status_code == 403

    second_deployment = admin.create_deployment(gateway, second.version, 1, "create-second", uuid4())
    with pytest.raises(MetadataRepositoryError):
        admin.rollback_deployment(second_deployment['deployment_id'], 2, 'rollback-inflight', uuid4())
    second_offer = service.handle_hello(control_topic(node, "hello"), hello)
    assert second_offer.published and second_offer.offer is not None and second_offer.offer.seq == 2
    second_ack = service.handle_ack(
        control_topic(node, "ack"),
        {
            "node": node,
            "epoch": 1,
            "seq": second_offer.offer.seq,
            "ack_seq": 2,
            "nonce": "boot-one",
            "boot_id": "boot-one",
            "version": second.version,
            "package_sha256": second.package_sha256,
            "destination_slot": "A",
            "status": "HEALTHY",
            "local_health": "HEALTHY",
            "cloud_confirmation": True,
        },
    )
    assert second_ack.accepted and second_ack.advanced

    # A reconnect may repeat HEALTHY with a new ACK identity. Preserve A as
    # the rollback target instead of replacing it with the already-active B.
    repeated = service.handle_ack(control_topic(node, 'ack'), {
        'node': node, 'epoch': 1, 'seq': second_offer.offer.seq, 'ack_seq': 3,
        'nonce': 'boot-one', 'boot_id': 'boot-one', 'version': second.version,
        'package_sha256': second.package_sha256, 'destination_slot': 'A',
        'status': 'HEALTHY', 'local_health': 'HEALTHY', 'cloud_confirmation': True,
    })
    assert repeated.advanced
    state = admin.gateway_state(gateway)
    assert state['active_version'] == second.version
    assert state['previous_version'] == first.version

    rollback = admin.rollback_deployment(second_deployment["deployment_id"], 2, "rollback-first", uuid4())
    assert rollback["status"] == "PENDING_RELEASE" and rollback["version"] == first.version
    rollback_offer = service.handle_hello(control_topic(node, "hello"), hello)
    assert rollback_offer.published and rollback_offer.offer is not None and rollback_offer.offer.seq == 3
    rollback_ack = service.handle_ack(
        control_topic(node, "ack"),
        {
            "node": node,
            "epoch": 1,
            "seq": rollback_offer.offer.seq,
            "ack_seq": 4,
            "nonce": "boot-one",
            "boot_id": "boot-one",
            "version": first.version,
            "package_sha256": first.package_sha256,
            "destination_slot": "B",
            "status": "HEALTHY",
            "local_health": "HEALTHY",
            "cloud_confirmation": None,
        },
    )
    assert rollback_ack.accepted and rollback_ack.advanced
    assert any(message[2:] == (1, False) for message in publisher.messages)
    assert admin.get_deployment(rollback["deployment_id"])["status"] == "HEALTHY"

    failed = admin.create_deployment(gateway, second.version, 3, 'bad-upgrade', uuid4())
    bad_offer = service.handle_hello(control_topic(node, 'hello'), hello).offer
    body = {'node': node, 'epoch': 1, 'seq': bad_offer.seq, 'ack_seq': 5,
        'nonce': 'boot-one', 'boot_id': 'boot-one', 'version': second.version,
        'package_sha256': second.package_sha256, 'destination_slot': 'A',
        'status': 'BOOT_FAILED', 'local_health': 'FAILED', 'cloud_confirmation': False}
    assert service.handle_ack(control_topic(node, 'ack'), body).advanced
    assert service.handle_hello(control_topic(node, 'hello'), hello).reason_code == 'NO_PENDING_RELEASE'
    stale = service.handle_ack(control_topic(node, 'ack'), {**body, 'ack_seq': 6,
        'status': 'DOWNLOADING', 'local_health': 'UNKNOWN'})
    assert not stale.advanced and stale.reason_code == 'ACK_STATUS_CONFLICT'
    assert admin.get_deployment(failed['deployment_id'])['status'] == 'BOOT_FAILED'

    # The admin role can select packages but cannot read the release tables;
    # the service role can call fixed RPCs but cannot query application state.
    with psycopg.connect(login_dsn) as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        connection.execute("SELECT * FROM iot.sensor_app_releases")
    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        connection.execute("SET ROLE huahai_config_dispatch")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("SELECT * FROM iot.sensor_app_releases")
