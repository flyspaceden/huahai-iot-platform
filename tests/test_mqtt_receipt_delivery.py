from test_mqtt_storage import TOPIC, database, envelope  # noqa: F401

from huahai_iot.mqtt_storage import PostgresMQTTStore


def test_old_publish_cannot_mark_new_generation_sent(database):  # noqa: F811
    store = PostgresMQTTStore(database)
    env = envelope()
    store.accept(env, TOPIC)
    old = store.pending_receipts()[0]
    store.accept(env, TOPIC)
    new = store.pending_receipts()[0]
    assert new["generation"] == old["generation"] + 1
    assert not store.mark_receipt_sent(old["outbox_id"], old["generation"])
    assert len(store.pending_receipts()) == 1
    assert store.mark_receipt_sent(new["outbox_id"], new["generation"])
    assert store.pending_receipts() == []


def test_throttled_sample_can_be_accepted_later(database):  # noqa: F811
    store = PostgresMQTTStore(database)
    env = envelope()
    assert store.throttle_node(TOPIC, 30)["status"] == "RETRY"
    old = store.pending_receipts()[0]
    with database() as conn:
        assert conn.execute("SELECT count(*) FROM iot.ingest_messages").fetchone()[0] == 0
    assert store.accept(env, TOPIC)["status"] == "QUEUED"
    assert store.mark_receipt_sent(old["outbox_id"], old["generation"])
    assert [r["payload"]["status"] for r in store.pending_receipts()] == ["QUEUED"]


def test_throttle_never_overrides_existing_terminal_rejection(database):  # noqa: F811
    store = PostgresMQTTStore(database)
    env = envelope()
    store.reject(TOPIC, b"invalid", "CALIBRATION_INVALID", envelope=env)
    assert store.throttle_node(TOPIC, 30)["scope"] == "NODE"
    assert store.accept(env, TOPIC)["status"] == "REJECTED"


def test_throttle_repeat_updates_one_transient_receipt(database):  # noqa: F811
    store = PostgresMQTTStore(database)
    store.throttle_node(TOPIC, 30)
    for _ in range(100):
        store.throttle_node(TOPIC, 10)
    pending = store.pending_receipts()
    assert len(pending) == 1
    assert pending[0]["generation"] == 1
    assert pending[0]["payload"]["retry_after_seconds"] == 30
    assert "message_id" not in pending[0]["payload"]
