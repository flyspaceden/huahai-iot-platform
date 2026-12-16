"""Isolated tests for the durable-control orchestration boundary."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest

from huahai_iot.config_control import verify_control_envelope
from huahai_iot.config_dispatch import (
    AckResult,
    ConfigAck,
    ConfigDispatchError,
    ConfigDispatchService,
    ControlState,
    DownloadGrant,
    OfferRecord,
    OfferReservation,
    TrustedCompiledTarget,
    build_config_manifest,
    control_acls,
    control_topic,
    fixed_download_path,
    parse_control_topic,
)

KEY = b"0123456789abcdef0123456789abcdef"
NODE = "node-test-01"
GATEWAY = "gateway-test-01"
PAYLOAD = b'{"schema":"HH-CONFIG-v1","node_id":"node-test-01"}'
PAYLOAD_HASH = hashlib.sha256(PAYLOAD).hexdigest()
NOW = datetime(2026, 9, 17, 12, tzinfo=UTC)


def hello_message(**overrides):
    value = {
        "node": NODE,
        "epoch": 1,
        "boot_nonce": "boot-nonce-1",
        "boot_id": "boot-id-1",
        "reported_revision": None,
        "reported_hash": None,
        "capabilities": {"max_channels": 64},
    }
    value.update(overrides)
    return value


def ack_message(**overrides):
    value = {
        "node": NODE,
        "epoch": 1,
        "seq": 1,
        "ack_seq": 1,
        "nonce": "boot-nonce-1",
        "boot_id": "boot-id-1",
        "revision": 1,
        "payload_sha256": PAYLOAD_HASH,
        "status": "APPLIED",
    }
    value.update(overrides)
    return value


class FakeKeyVault:
    def __init__(self):
        self.calls = []

    def get_control_key(self, node):
        self.calls.append(node)
        return KEY


class FakePublisher:
    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def publish(self, topic, payload, *, qos, retain):
        self.calls.append((topic, payload, qos, retain))
        return self.result


class FakeGrantIssuer:
    def __init__(self):
        self.calls = []

    def issue(self, *, node, revision, payload_sha256):
        self.calls.append((node, revision, payload_sha256))
        return DownloadGrant("opaque-download-grant", NOW + timedelta(minutes=5))


class FakeDispatchRepository:
    def __init__(self, *, reported=False, existing_manifest=None, publisher_error=False):
        self.calls = []
        self.state = ControlState(
            gateway_id=GATEWAY,
            node=NODE,
            control_epoch=1,
            current_boot_nonce="boot-nonce-1",
            boot_id="boot-id-1",
            next_seq=1,
            last_ack_seq=-1,
            reported_revision=1 if reported else None,
            reported_hash=PAYLOAD_HASH if reported else None,
        )
        self.target = TrustedCompiledTarget(GATEWAY, NODE, 1, PAYLOAD, PAYLOAD_HASH)
        self.existing_manifest = existing_manifest
        self.publisher_error = publisher_error

    def register_hello(self, hello):
        self.calls.append(("hello", hello))
        return self.state

    def latest_desired(self, node):
        self.calls.append(("latest", node))
        return self.target

    def reserve_offer(self, *, node, control_epoch, nonce, revision, payload_sha256):
        self.calls.append(("reserve", node, control_epoch, nonce, revision, payload_sha256))
        return OfferReservation(
            gateway_id=GATEWAY,
            node=node,
            control_epoch=control_epoch,
            nonce=nonce,
            seq=1,
            revision=revision,
            payload_sha256=payload_sha256,
            offer_id="offer-1" if self.existing_manifest else None,
            manifest=self.existing_manifest,
        )

    def store_offer(self, reservation, manifest):
        self.calls.append(("store_offer", reservation, manifest))
        return OfferRecord(
            gateway_id=reservation.gateway_id,
            node=reservation.node,
            control_epoch=reservation.control_epoch,
            nonce=reservation.nonce,
            seq=reservation.seq,
            revision=reservation.revision,
            payload_sha256=reservation.payload_sha256,
            offer_id="offer-1",
            manifest=manifest,
        )

    def store_download_grant(self, offer_id, token_hash, expires_at):
        self.calls.append(("grant", offer_id, token_hash, expires_at))

    def mark_offer_published(self, offer_id):
        self.calls.append(("published", offer_id))

    def mark_offer_failed(self, offer_id, reason_code):
        self.calls.append(("failed", offer_id, reason_code))

    def record_ack(self, ack):
        self.calls.append(("ack", ack))
        return AckResult(True, ack.status in {"APPLIED", "APPLIED_WITH_WARNINGS"}, "ACK_ACCEPTED")

    def offered_configuration(self, gateway_id, control_epoch, revision, payload_sha256):
        self.calls.append(("offered", gateway_id, control_epoch, revision, payload_sha256))
        return None

    def authorize_offer(self, cursor, gateway_id, control_epoch, revision, payload_sha256):
        self.calls.append(("authorize", gateway_id, control_epoch, revision, payload_sha256))
        return True


def service(repository=None, *, publisher=None, grant_issuer=None, key_vault=None):
    repository = repository or FakeDispatchRepository()
    publisher = publisher or FakePublisher()
    grant_issuer = grant_issuer if grant_issuer is not None else FakeGrantIssuer()
    key_vault = key_vault or FakeKeyVault()
    return (
        ConfigDispatchService(
            repository,
            key_vault=key_vault,
            publisher=publisher,
            download_grant_issuer=grant_issuer,
        ),
        repository,
        publisher,
        grant_issuer,
        key_vault,
    )


def test_topics_and_acl_are_exact_per_node_without_wildcards():
    assert control_topic(NODE, "hello") == f"huahai/control/v1/devices/{NODE}/hello"
    assert parse_control_topic(control_topic(NODE, "ack")).channel == "ack"
    assert [item["topic"] for item in control_acls(NODE)] == [
        control_topic(NODE, "hello"),
        control_topic(NODE, "desired"),
        control_topic(NODE, "desired"),
        control_topic(NODE, "ack"),
        control_topic(NODE, "reported"),
        control_topic(NODE, "diagnostic"),
    ]
    assert [item["acltype"] for item in control_acls(NODE)] == [
        "publishClientSend",
        "subscribeLiteral",
        "publishClientReceive",
        "publishClientSend",
        "publishClientSend",
        "publishClientSend",
    ]
    assert all("#" not in item["topic"] and "+" not in item["topic"] for item in control_acls(NODE))

    for topic in (
        "huahai/control/v1/devices/+/hello",
        "huahai/control/v1/devices/node/hello/extra",
        "huahai/control/v1/devices/node/unknown",
        "huahai/control/v1/devices/node\nforged/hello",
    ):
        with pytest.raises(ConfigDispatchError):
            parse_control_topic(topic)

    with pytest.raises(ConfigDispatchError, match="INVALID_NODE"):
        control_topic("../other", "hello")


def test_fixed_download_path_has_no_scheme_or_caller_supplied_url():
    path = fixed_download_path(NODE, 1)
    assert path == f"/api/iot/control/v1/devices/{NODE}/configuration/1/payload"
    assert "http" not in path and "?" not in path and "#" not in path


def test_temporary_failure_saving_the_grant_keeps_its_type_so_the_same_offer_is_sent_again():
    class Down(Exception):
        pass

    class Repository(FakeDispatchRepository):
        def store_download_grant(self, *_):
            raise Down

    service_value, _, publisher, _, _ = service(Repository())
    with pytest.raises(Down):
        service_value.handle_hello(control_topic(NODE, "hello"), hello_message())
    assert publisher.calls == []


def test_hello_loads_latest_target_signs_bounded_manifest_and_publishes_after_persistence():
    service_value, repository, publisher, grant_issuer, key_vault = service()
    result = service_value.handle_hello(control_topic(NODE, "hello"), hello_message())

    assert result.published is True
    assert result.reason_code == "OFFER_PUBLISHED"
    assert result.offer is not None
    assert result.offer.seq == 1
    assert key_vault.calls == [NODE]
    assert grant_issuer.calls == [(NODE, 1, PAYLOAD_HASH)]
    assert publisher.calls[0][0] == control_topic(NODE, "desired")
    assert publisher.calls[0][2:] == (1, False)
    published = json.loads(publisher.calls[0][1])
    assert set(published) == {"manifest", "download_grant"}
    assert published["manifest"]["download_path"] == fixed_download_path(NODE, 1)
    assert "payload" not in published["manifest"]
    assert len(publisher.calls[0][1]) <= 4096

    persisted_manifest = next(item[2] for item in repository.calls if item[0] == "store_offer")
    assert b"opaque-download-grant" not in persisted_manifest.raw
    persisted_grant = next(item for item in repository.calls if item[0] == "grant")
    assert persisted_grant[2] == hashlib.sha256(b"opaque-download-grant").hexdigest()
    assert [item[0] for item in repository.calls] == [
        "hello",
        "latest",
        "reserve",
        "store_offer",
        "grant",
        "published",
    ]

    verified = verify_control_envelope(
        result.offer.manifest.envelope(),
        control_key=KEY,
        expected_node=NODE,
        expected_epoch=1,
        current_nonce="boot-nonce-1",
        min_seq=1,
        expected_kind="CONFIG",
        payload=PAYLOAD,
    )
    assert verified.seq == 1


def test_existing_offer_retry_reuses_seq_and_manifest_without_new_signature():
    existing = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce="boot-nonce-1",
        seq=1,
        revision=1,
        payload_sha256=PAYLOAD_HASH,
    )
    service_value, repository, publisher, grant_issuer, key_vault = service(
        FakeDispatchRepository(existing_manifest=existing)
    )
    result = service_value.handle_hello(control_topic(NODE, "hello"), hello_message())

    assert result.published is True
    assert result.offer.manifest == existing
    assert key_vault.calls == []
    assert not any(item[0] == "store_offer" for item in repository.calls)
    assert publisher.calls
    assert grant_issuer.calls


def test_hello_does_not_offer_already_reported_target():
    service_value, repository, publisher, _, _ = service(FakeDispatchRepository(reported=True))
    result = service_value.handle_hello(control_topic(NODE, "hello"), hello_message())

    assert result.offer is None
    assert result.reason_code == "ALREADY_REPORTED"
    assert publisher.calls == []
    assert [item[0] for item in repository.calls] == ["hello", "latest"]


def test_publish_failure_keeps_offer_pending_and_records_retry_reason():
    repository = FakeDispatchRepository()
    publisher = FakePublisher(result=False)
    service_value, repository, publisher, _, _ = service(repository, publisher=publisher)
    result = service_value.handle_hello(control_topic(NODE, "hello"), hello_message())

    assert result.published is False
    assert result.reason_code == "PUBLISH_FAILED"
    assert ("failed", "offer-1", "PUBLISH_FAILED") in repository.calls
    assert ("published", "offer-1") not in repository.calls


def test_unknown_publisher_result_is_fail_closed():
    repository = FakeDispatchRepository()
    publisher = FakePublisher(result=None)
    service_value, repository, publisher, _, _ = service(repository, publisher=publisher)
    result = service_value.handle_hello(control_topic(NODE, "hello"), hello_message())

    assert result.published is False
    assert result.reason_code == "PUBLISH_FAILED"


def test_publisher_adapter_must_confirm_puback_before_marking_published():
    class PendingPublish:
        rc = 0

        def __init__(self):
            self.confirmed = False

        def is_published(self):
            return self.confirmed

        def wait_for_publish(self, timeout=None):
            assert timeout == 5
            self.confirmed = True

    receipt = PendingPublish()
    publisher = FakePublisher(result=receipt)
    service_value, repository, _, _, _ = service(publisher=publisher)
    result = service_value.handle_hello(control_topic(NODE, "hello"), hello_message())

    assert result.published is True
    assert ("published", "offer-1") in repository.calls


def test_ack_parser_and_service_keep_repository_decision_authoritative():
    service_value, repository, _, _, _ = service()
    result = service_value.handle_ack(control_topic(NODE, "ack"), ack_message())

    assert result == AckResult(True, True, "ACK_ACCEPTED")
    assert repository.calls[-1][0] == "ack"
    assert repository.calls[-1][1].offer_seq == 1

    # Error code is optional for successful ACKs but all unknown fields remain forbidden.
    parsed = ConfigAck.from_mapping(ack_message(error_code="HASH_MISMATCH"))
    assert parsed.error_code == "HASH_MISMATCH"
    with pytest.raises(ConfigDispatchError, match="INVALID_ACK_FIELDS"):
        ConfigAck.from_mapping(ack_message(extra="unexpected"))
    with pytest.raises(ConfigDispatchError, match="ACK_TOPIC_REQUIRED"):
        service_value.handle_ack(control_topic(NODE, "reported"), ack_message())


def test_malformed_hello_and_target_hash_never_reach_repository_or_publisher():
    service_value, repository, publisher, _, _ = service()
    with pytest.raises(ConfigDispatchError):
        service_value.handle_hello(control_topic(NODE, "hello"), hello_message(boot_nonce="bad\nnonce"))
    assert repository.calls == [] and publisher.calls == []

    with pytest.raises(ConfigDispatchError, match="TARGET_PAYLOAD_HASH_MISMATCH"):
        TrustedCompiledTarget(GATEWAY, NODE, 1, PAYLOAD, "0" * 64)


def test_state_and_offer_dataclasses_reject_out_of_bounds_values():
    with pytest.raises(ConfigDispatchError, match="INVALID_NEXT_SEQ"):
        ControlState(GATEWAY, NODE, 1, "nonce", "boot", 0)
    with pytest.raises(ConfigDispatchError, match="INVALID_REVISION"):
        fixed_download_path(NODE, 0)
    with pytest.raises(ConfigDispatchError, match="DOWNLOAD_GRANT_TOO_LONG|INVALID_DOWNLOAD_GRANT"):
        DownloadGrant("x" * 513, NOW + timedelta(minutes=1))
