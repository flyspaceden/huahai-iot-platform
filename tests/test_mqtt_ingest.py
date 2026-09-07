import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from huahai_iot.mqtt_ingest import DurableMQTTHandler, MQTTIngestRunner, create_client
from huahai_iot.mqtt_storage import MQTTStoreRejected


def message(**overrides):
    data = dict(
        schema="HH-MQTT-v1",
        message_id="sample_1",
        payload={
            "code": 41206,
            "type": "json",
            "data": {"node_id": "pilot_1", "timestamp": int(time.time()), "value": 6.8},
        },
    )
    return SimpleNamespace(
        **{
            **dict(
                topic="huahai/v1/devices/pilot_1/telemetry",
                payload=json.dumps(data).encode(),
                qos=1,
                retain=False,
                mid=7,
            ),
            **overrides,
        }
    )


def test_commit_precedes_ack():
    calls = []
    store, client = Mock(), Mock()
    store.accept.side_effect = lambda *_: calls.append("commit")
    client.ack.side_effect = lambda *_: calls.append("ack") or 0
    MQTTIngestRunner(client, store).process_one(message())
    assert calls == ["commit", "ack"]


def test_commit_failure_never_acks():
    store, client = Mock(), Mock()
    store.accept.side_effect = RuntimeError("db unavailable")
    with pytest.raises(RuntimeError):
        MQTTIngestRunner(client, store).process_one(message())
    client.ack.assert_not_called()


@pytest.mark.parametrize(
    "sample", [message(payload=b"x" * 4097), message(payload=b"{"), message(retain=True)]
)
def test_invalid_payload_durably_rejected_before_ack(sample):
    events = []
    store, client = Mock(), Mock()
    store.reject.side_effect = lambda *a, **k: events.append("reject_commit")
    client.ack.side_effect = lambda *_: events.append("ack") or 0
    MQTTIngestRunner(client, store).process_one(sample)
    assert events == ["reject_commit", "ack"]
    store.accept.assert_not_called()


def test_rejection_audit_failure_never_acks():
    store, client = Mock(), Mock()
    store.reject.side_effect = RuntimeError("audit unavailable")
    with pytest.raises(RuntimeError):
        MQTTIngestRunner(client, store).process_one(message(payload=b"{"))
    client.ack.assert_not_called()


def test_known_rejection_passes_correlated_envelope():
    store = Mock()
    store.accept.side_effect = MQTTStoreRejected("CALIBRATION_INVALID")
    result = DurableMQTTHandler(store).process(message())
    assert result["status"] == "REJECTED"
    assert store.reject.call_args.kwargs["envelope"].message_id == "sample_1"


def test_rate_limit_persists_retry_before_ack():
    calls = []
    store, client, limiter = Mock(), Mock(), Mock()
    limiter.check.return_value = SimpleNamespace(allowed=False, reason_code="RATE_LIMIT", retry_after=2.2)
    store.throttle_node.side_effect = lambda *a: calls.append(("retry", a[1]))
    client.ack.side_effect = lambda *_: calls.append(("ack",)) or 0
    MQTTIngestRunner(client, store, limiter).process_one(message())
    assert calls == [("retry", 3), ("ack",)]
    store.accept.assert_not_called()
    store.reject.assert_not_called()


def test_retry_persistence_failure_does_not_ack():
    store, client, limiter = Mock(), Mock(), Mock()
    limiter.check.return_value = SimpleNamespace(allowed=False, reason_code="RATE_LIMIT", retry_after=2)
    store.throttle_node.side_effect = RuntimeError("database unavailable")
    with pytest.raises(RuntimeError):
        MQTTIngestRunner(client, store, limiter).process_one(message())
    client.ack.assert_not_called()


def test_saturated_node_fast_path_does_not_fill_queue_or_audit():
    store, client, limiter = Mock(), Mock(), Mock()
    limiter.check.return_value = SimpleNamespace(allowed=False, reason_code="RATE_LIMIT", retry_after=60)
    store.throttle_node.return_value = {"status": "RETRY", "scope": "NODE"}
    client.ack.return_value = 0
    runner = MQTTIngestRunner(client, store, limiter)
    runner.process_one(message())
    for _ in range(6000):
        runner.on_message(client, None, message(payload=b"bad-json"))
    limiter.check.assert_called_once()
    store.throttle_node.assert_called_once()
    store.reject.assert_not_called()
    assert runner.messages.qsize() == 0 and not runner.failed.is_set()
    runner.on_message(client, None, message(topic="huahai/v1/devices/other/telemetry"))
    assert runner.messages.qsize() == 1


def test_qos_zero_burst_cannot_exhaust_reliable_queue():
    runner = MQTTIngestRunner(Mock(), Mock())
    for _ in range(6000):
        runner.on_message(runner.client, None, message(qos=0))
    assert runner.messages.qsize() == 1
    assert not runner.failed.is_set()
    runner.on_message(runner.client, None, message(topic="huahai/v1/devices/other/telemetry"))
    assert runner.messages.qsize() == 2


def test_revoked_identity_audit_is_bounded_until_broker_sync():
    store, limiter = Mock(), Mock()
    limiter.check.return_value = SimpleNamespace(allowed=False, reason_code="IDENTITY_INVALID", retry_after=0)
    handler = DurableMQTTHandler(store, limiter)
    for _ in range(600):
        assert handler.process(message())["status"] == "REJECTED"
    limiter.check.assert_called_once()
    store.reject.assert_called_once()
    store.accept.assert_not_called()


def test_connection_lost_after_commit_never_acks_old_mid():
    store, client = Mock(), Mock()
    runner = MQTTIngestRunner(client, store)
    store.accept.side_effect = lambda *_: runner.failed.set()
    runner.process_one(message())
    client.ack.assert_not_called()


def test_suback_must_grant_qos_one():
    runner = MQTTIngestRunner(Mock(), Mock())
    runner.on_subscribe(None, None, 1, [SimpleNamespace(is_failure=False, value=0)], None)
    assert runner.failed.is_set() and not runner.ready.is_set()


def test_queue_full_fails_without_ack():
    client = Mock()
    runner = MQTTIngestRunner(client, Mock())
    for _ in range(101):
        runner.on_message(client, None, message())
    assert runner.failed.is_set()
    assert runner.messages.qsize() == 100
    client.ack.assert_not_called()


@pytest.mark.parametrize("confirmed", [False, True])
def test_outbox_marks_sent_only_after_puback(confirmed):
    store, client = Mock(), Mock()
    store.pending_receipts.return_value = [
        dict(outbox_id="id", topic="a", payload={"status": "STORED"}, generation=1)
    ]
    publication = Mock(rc=0)
    publication.is_published.return_value = confirmed
    client.publish.return_value = publication
    runner = MQTTIngestRunner(client, store)
    if confirmed:
        runner.flush_receipts()
        store.mark_receipt_sent.assert_called_once_with("id", 1)
    else:
        with pytest.raises(RuntimeError):
            runner.flush_receipts()
        store.mark_receipt_sent.assert_not_called()
    assert client.publish.call_args.kwargs == {"qos": 1, "retain": False}


def test_client_uses_tls_persistent_session_and_manual_ack(tmp_path):
    secret = tmp_path / "token"
    secret.write_text("x" * 40)
    secret.chmod(0o600)
    client = create_client(
        host="localhost",
        port=8883,
        client_id="ingester",
        username="ingester",
        password_file=str(secret),
        ca_file=None,
    )
    assert client._manual_ack is True
    assert client._clean_session is False
    assert client._ssl_context.check_hostname is True
    assert client._reconnect_on_failure is False
