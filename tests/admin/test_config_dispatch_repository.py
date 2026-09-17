"""Isolated tests for the restricted service-RPC dispatch adapter."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from huahai_iot.config_dispatch import (
    AckResult,
    ConfigAck,
    GatewayHello,
    OfferReservation,
    TrustedCompiledTarget,
)
from huahai_iot_admin.config_dispatch_repository import SERVICE_ROLE, ConfigDispatchRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError

ROOT = Path(__file__).resolve().parents[2]
SQL = ROOT / "sql/postgresql/sensor_config/003_control_dispatch.sql"
KEY = b"0123456789abcdef0123456789abcdef"
PAYLOAD = b'{"schema":"HH-CONFIG-v1"}'
PAYLOAD_HASH = hashlib.sha256(PAYLOAD).hexdigest()


class Cursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self.calls = []

    def execute(self, statement, params=()):
        self.calls.append((statement, params))
        return self

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


class Connection:
    def __init__(self, cursor):
        self.cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, statement, params=()):
        return self.cursor.execute(statement, params)


class ConnectionFactory:
    def __init__(self, rows):
        self.cursor = Cursor(rows)

    def __call__(self):
        return Connection(self.cursor)


def hello():
    return GatewayHello(
        node="node-1",
        control_epoch=2,
        boot_nonce="nonce-1",
        boot_id="boot-1",
        reported_revision=None,
        reported_hash=None,
        capabilities={"max_channels": 64},
    )


def ack():
    return ConfigAck(
        node="node-1",
        control_epoch=2,
        offer_seq=5,
        ack_seq=7,
        nonce="nonce-1",
        boot_id="boot-1",
        revision=3,
        payload_sha256=PAYLOAD_HASH,
        status="APPLIED",
    )


def manifest():
    from huahai_iot.config_dispatch import build_config_manifest

    return build_config_manifest(
        control_key=KEY,
        node="node-1",
        control_epoch=2,
        nonce="nonce-1",
        seq=5,
        revision=3,
        payload_sha256=PAYLOAD_HASH,
    )


def test_repository_uses_fixed_service_rpc_calls_and_parses_results():
    offer_manifest = manifest()
    rows = [
        (
            {
                "gateway_id": "gateway-1",
                "node_id": "node-1",
                "control_epoch": 2,
                "current_boot_nonce": "nonce-1",
                "boot_id": "boot-1",
                "next_seq": 5,
                "last_ack_seq": -1,
                "reported_revision": None,
                "reported_hash": None,
            },
        ),
        (
            {
                "gateway_id": "gateway-1",
                "node_id": "node-1",
                "revision": 3,
                "payload": PAYLOAD,
                "payload_hash": PAYLOAD_HASH,
            },
        ),
        (
            {
                "offer_id": None,
                "gateway_id": "gateway-1",
                "node_id": "node-1",
                "control_epoch": 2,
                "nonce": "nonce-1",
                "seq": 5,
                "revision": 3,
                "payload_hash": PAYLOAD_HASH,
                "signature": None,
                "manifest": None,
                "published_at": None,
            },
        ),
        (
            {
                "offer_id": "offer-1",
                "gateway_id": "gateway-1",
                "node_id": "node-1",
                "control_epoch": 2,
                "nonce": "nonce-1",
                "seq": 5,
                "revision": 3,
                "payload_hash": PAYLOAD_HASH,
                "signature": offer_manifest.signature,
                "manifest": offer_manifest.raw.decode("ascii"),
                "published_at": None,
            },
        ),
        (True,),
        (True,),
        (True,),
        ({"accepted": True, "advanced": True, "reason_code": "ACK_ACCEPTED", "duplicate": False},),
        (
            {
                "gateway_id": "gateway-1",
                "node_id": "node-1",
                "control_epoch": 2,
                "seq": 5,
                "revision": 3,
                "payload_hash": PAYLOAD_HASH,
            },
        ),
        (True,),
    ]
    factory = ConnectionFactory(rows)
    repository = ConfigDispatchRepository(factory)

    state = repository.register_hello(hello())
    target = repository.latest_desired("node-1")
    reservation = repository.reserve_offer(
        node="node-1", control_epoch=2, nonce="nonce-1", revision=3, payload_sha256=PAYLOAD_HASH
    )
    record = repository.store_offer(
        OfferReservation(
            gateway_id="gateway-1",
            node="node-1",
            control_epoch=2,
            nonce="nonce-1",
            seq=5,
            revision=3,
            payload_sha256=PAYLOAD_HASH,
        ),
        offer_manifest,
    )
    repository.store_download_grant("offer-1", "a" * 64, datetime(2026, 9, 18, tzinfo=UTC))
    repository.mark_offer_published("offer-1")
    repository.mark_offer_failed("offer-1", "PUBLISH_FAILED")
    decision = repository.record_ack(ack())
    offered = repository.offered_configuration("gateway-1", 2, 3, PAYLOAD_HASH)

    assert state.next_seq == 5
    assert isinstance(target, TrustedCompiledTarget)
    assert reservation.seq == 5 and reservation.manifest is None
    assert record.offer_id == "offer-1" and record.manifest == offer_manifest
    assert decision == AckResult(True, True, "ACK_ACCEPTED", False)
    assert offered is not None and offered.revision == 3

    statements = [call[0] for call in factory.cursor.calls]
    assert len(statements) == 9
    assert all("service_rpc.sensor_control_" in statement for statement in statements)
    assert all("admin_rpc" not in statement for statement in statements)
    assert all("UPDATE iot." not in statement for statement in statements)
    assert factory.cursor.calls[0][1][-1] == '{"max_channels":64}'


def test_authorize_offer_uses_caller_cursor_for_identity_locked_ingest():
    cursor = Cursor([(True,)])
    repository = ConfigDispatchRepository(lambda: pytest.fail("cursor seam must not open a connection"))

    assert repository.authorize_offer(cursor, "gateway-1", 2, 3, PAYLOAD_HASH) is True
    assert len(cursor.calls) == 1
    statement, params = cursor.calls[0]
    assert statement == "SELECT service_rpc.sensor_control_authorize_offer(%s::uuid,%s,%s,%s)"
    assert params == ("gateway-1", 2, 3, PAYLOAD_HASH)


def test_get_download_exposes_only_authorized_immutable_snapshot_bytes():
    factory = ConnectionFactory(
        [
            (
                {
                    "gateway_id": "gateway-1",
                    "node_id": "node-1",
                    "revision": 3,
                    "payload": PAYLOAD,
                    "payload_hash": PAYLOAD_HASH,
                },
            )
        ]
    )
    repository = ConfigDispatchRepository(factory)

    target = repository.get_download("node-1", 3, "a" * 64)

    assert isinstance(target, TrustedCompiledTarget)
    assert target.payload == PAYLOAD and target.payload_sha256 == PAYLOAD_HASH
    statement, params = factory.cursor.calls[0]
    assert statement == "SELECT service_rpc.sensor_control_download(%s,%s,%s)"
    assert params == ("node-1", 3, "a" * 64)


@pytest.mark.parametrize(
    "denial",
    [
        "foreign gateway/node has no matching offer",
        "expired grant is rejected",
        "revoked or unsynced identity is rejected",
    ],
)
def test_download_denials_are_collapsed_to_no_snapshot(denial):
    # The SQL RPC performs these three checks before returning bytes.  A
    # server-only HTTP adapter must map each denial to no payload rather than
    # exposing grant or identity details.
    factory = ConnectionFactory([(None,)])
    repository = ConfigDispatchRepository(factory)

    assert repository.get_download("node-1", 3, "a" * 64) is None, denial


def test_repository_wraps_connection_failures_without_raw_details():
    class Broken:
        def __call__(self):
            raise RuntimeError("password=must-not-escape")

    repository = ConfigDispatchRepository(Broken())
    with pytest.raises(MetadataRepositoryError) as error:
        repository.latest_desired("node-1")
    assert error.value.status_code == 503
    assert error.value.reason_code == "CONFIG_DISPATCH_UNAVAILABLE"
    assert "password" not in error.value.message


def test_candidate_sql_has_durable_offer_tuple_and_restricted_reported_rpc():
    sql = SQL.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS iot.sensor_control_state" in sql
    assert "CREATE TABLE IF NOT EXISTS iot.sensor_control_offers" in sql
    assert "UNIQUE (gateway_id, control_epoch, nonce, revision, payload_hash)" in sql
    assert "service_rpc.sensor_control_authorize_offer" in sql
    assert "service_rpc.sensor_control_download" in sql
    assert "i.status=''ACTIVE''" in sql and "i.sync_status=''SYNCED''" in sql
    assert "grant_row.expires_at>clock_timestamp()" in sql
    assert "gateway IS NULL" in sql
    assert "a.revoked_at IS NULL" in sql and "FOR SHARE OF i,g2,s,o,a" in sql
    assert "reported_revision=p_revision" in sql
    assert "GRANT UPDATE (reported_revision, reported_hash, sync_status, updated_at)" in sql
    assert "TO huahai_config_dispatch_owner" in sql
    assert "GRANT EXECUTE ON FUNCTION" in sql and "TO huahai_config_dispatch" in sql
    assert "download_token" not in sql
    assert "control_key" not in sql.lower()
    assert SERVICE_ROLE == "huahai_config_dispatch"
