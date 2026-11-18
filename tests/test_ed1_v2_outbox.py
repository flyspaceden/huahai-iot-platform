import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "firmware/ed1_v2"))
spec = importlib.util.spec_from_file_location("mqtt_outbox", ROOT / "firmware/ed1_v2/mqtt_outbox.py")
outbox_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(outbox_module)


NODE = "node-01"
FRAME = "010304011a0000da08"


def event(channel_id="channel-1", value=28.2, binding_revision=2, config_revision=3, **overrides):
    result = {
        "asset_id": "asset-1",
        "point_id": "plot-1",
        "channel_id": channel_id,
        "channel_key": "temperature",
        "binding_revision": binding_revision,
        "config_epoch": 4,
        "config_revision": config_revision,
        "metric_code": 41301,
        "unit": "℃",
        "value": value,
        "raw_frame_hex": FRAME,
    }
    result.update(overrides)
    return result


class Client:
    def __init__(self):
        self.calls = []

    def publish(self, topic, payload, *, retain, qos):
        self.calls.append((topic, json.loads(payload), retain, qos))


class Clock:
    def __init__(self):
        self.tick = 0

    def ticks_ms(self):
        return self.tick

    def ticks_diff(self, current, previous):
        return current - previous


class SlowClient(Client):
    def __init__(self, clock, rtt_ms):
        super().__init__()
        self.clock = clock
        self.rtt_ms = rtt_ms

    def publish(self, topic, payload, *, retain, qos):
        super().publish(topic, payload, retain=retain, qos=qos)
        self.clock.tick += self.rtt_ms


def test_v2_queue_generates_stable_ids_and_round_trips_raw_frame(tmp_path):
    path = str(tmp_path / "telemetry-v2.json")
    box = outbox_module.Outbox(path, NODE, limit=3, stream_id="a" * 32)
    first = box.enqueue_event(event(), observed_at_ms=1800000000000)
    second = box.enqueue_event(event("channel-2", 29.1), observed_at_ms=1800000001000)
    assert first == "ed1v2-" + "a" * 32 + "-0"
    assert second.endswith("-1")
    restored = outbox_module.Outbox(path, NODE, limit=3)
    assert restored.stream_id == "a" * 32
    assert restored.next_sequence == 2
    assert restored.items == box.items
    assert restored.items[0]["payload"] == {
        "node_id": NODE,
        "channel_id": "channel-1",
        "config_epoch": 4,
        "config_revision": 3,
        "binding_revision": 2,
        "metric_code": 41301,
        "observed_at_ms": 1800000000000,
        "value": 28.2,
        "raw_frame_hex": FRAME,
    }


def test_publish_is_qos1_nonretained_and_never_removes_on_puback(tmp_path):
    box = outbox_module.Outbox(str(tmp_path / "queue.json"), NODE, stream_id="b" * 32)
    box.enqueue_event(event(), observed_at_ms=1800000000000)
    client = Client()
    assert box.publish_pending(client) == 1
    assert len(box.items) == 1
    assert client.calls[0][0] == b"huahai/v1/devices/node-01/telemetry"
    assert client.calls[0][2:] == (False, 1)


def test_publish_budget_stops_after_one_slow_attempt_and_retains_all_items(tmp_path):
    box = outbox_module.Outbox(str(tmp_path / "queue.json"), NODE, limit=8, stream_id="2" * 32)
    for index in range(8):
        box.enqueue_event(event("channel-" + str(index)), observed_at_ms=1800000000000 + index)
    clock = Clock()
    client = SlowClient(clock, 10000)
    published = box.publish_pending(client, limit=8, clock=clock, time_budget_ms=1000)
    assert published == 1
    assert len(client.calls) == 1
    assert len(box.items) == 8
    assert box.publish_cursor == 1


def test_publish_budget_requires_a_clock_and_rejects_bad_clock_values(tmp_path):
    box = outbox_module.Outbox(str(tmp_path / "queue.json"), NODE, stream_id="3" * 32)
    with pytest.raises(outbox_module.OutboxError, match="PUBLISH_CLOCK_REQUIRED"):
        box.publish_pending(Client(), time_budget_ms=1000)

    class BrokenClock:
        def ticks_ms(self):
            return True

    with pytest.raises(outbox_module.OutboxError, match="INVALID_PUBLISH_CLOCK"):
        box.publish_pending(Client(), clock=BrokenClock(), time_budget_ms=1000)


def test_only_matching_stored_receipt_removes_item(tmp_path):
    box = outbox_module.Outbox(str(tmp_path / "queue.json"), NODE, stream_id="c" * 32)
    message_id = box.enqueue_event(event(), observed_at_ms=1800000000000)
    topic = b"huahai/v1/devices/node-01/receipts"
    assert not box.receipt(topic, json.dumps({"message_id": message_id, "status": "QUEUED"}).encode())
    assert len(box.items) == 1
    assert not box.receipt(topic, json.dumps({"message_id": message_id, "status": "RETRY"}).encode())
    assert box.receipt(topic, json.dumps({"message_id": message_id, "status": "STORED"}).encode())
    assert box.items == []
    assert not box.receipt(topic, json.dumps({"message_id": message_id, "status": "STORED"}).encode())


def test_queue_full_and_bad_event_fields_do_not_discard_old_items(tmp_path):
    box = outbox_module.Outbox(str(tmp_path / "queue.json"), NODE, limit=1, stream_id="d" * 32)
    box.enqueue_event(event(), observed_at_ms=1800000000000)
    old = copy.deepcopy(box.items)
    with pytest.raises(outbox_module.OutboxError, match="QUEUE_FULL"):
        box.enqueue_event(event("channel-2"), observed_at_ms=1800000001000)
    with pytest.raises(outbox_module.OutboxError, match="INVALID_RAW_FRAME_HEX"):
        box.enqueue_event(dict(event(raw_frame_hex="bad")), observed_at_ms=1800000001000)
    assert box.items == old


@pytest.mark.parametrize(
    "field,value",
    [
        ("config_epoch", True),
        ("config_revision", 0),
        ("binding_revision", "2"),
        ("metric_code", 50000),
        ("observed_at_ms", True),
        ("value", float("nan")),
        ("raw_frame_hex", "010304011A0000DA08"),
    ],
)
def test_v2_payload_rejects_invalid_types_ranges_and_noncanonical_hex(tmp_path, field, value):
    box = outbox_module.Outbox(str(tmp_path / "queue.json"), NODE, stream_id="e" * 32)
    candidate = event()
    candidate[field] = value
    observed = None if field == "observed_at_ms" else 1800000000000
    with pytest.raises(outbox_module.OutboxError):
        box.enqueue_event(candidate, observed_at_ms=observed)


def test_failed_durable_write_blocks_further_publish_and_preserves_file(tmp_path, monkeypatch):
    path = str(tmp_path / "queue.json")
    box = outbox_module.Outbox(path, NODE, stream_id="f" * 32)
    box.enqueue_event(event(), observed_at_ms=1800000000000)
    old = Path(path).read_bytes()
    original_rename = outbox_module.os.rename

    def fail_rename(source, target):
        raise OSError("simulated power cut")

    monkeypatch.setattr(outbox_module.os, "rename", fail_rename)
    with pytest.raises(OSError, match="power cut"):
        box.enqueue_event(event("channel-2"), observed_at_ms=1800000001000)
    assert box.failed is True
    assert Path(path).read_bytes() == old
    with pytest.raises(OSError, match="reload"):
        box.publish_pending(Client())
    # Restore proves the test did not mutate a global file API permanently.
    monkeypatch.setattr(outbox_module.os, "rename", original_rename)


def test_queue_state_rejects_duplicate_message_ids_or_wrong_node(tmp_path):
    path = tmp_path / "queue.json"
    box = outbox_module.Outbox(str(path), NODE, stream_id="1" * 32)
    box.enqueue_event(event(), observed_at_ms=1800000000000)
    state = json.loads(path.read_text())
    state["items"].append(copy.deepcopy(state["items"][0]))
    path.write_text(json.dumps(state))
    with pytest.raises(outbox_module.OutboxError, match="DUPLICATE_MESSAGE_ID"):
        outbox_module.Outbox(str(path), NODE)

    state["items"].pop()
    state["node_id"] = "other-node"
    path.write_text(json.dumps(state))
    with pytest.raises(outbox_module.OutboxError, match="QUEUE_IDENTITY_MISMATCH"):
        outbox_module.Outbox(str(path), NODE)


def test_expired_sample_removes_only_exact_archived_item_and_unblocks_full_queue(tmp_path):
    path = str(tmp_path / "queue.json")
    box = outbox_module.Outbox(path, NODE, limit=1)
    message_id = box.enqueue_event(event(), observed_at_ms=1800000000000)
    topic = b"huahai/v1/devices/node-01/receipts"
    receipt = {"message_id": message_id, "status": "ARCHIVED", "trace_id": "archive-1",
               "reason_code": "OFFLINE_WINDOW_EXPIRED", "observed_at_ms": 1800000000000}
    for fields in ({"observed_at_ms": 1800000000001}, {"reason_code": "RETRY"}, {"trace_id": ""}):
        assert not box.receipt(topic, json.dumps({**receipt, **fields}).encode())
    assert box.receipt(topic, json.dumps(receipt).encode())
    restored = outbox_module.Outbox(path, NODE, limit=1)
    assert restored.enqueue_event(event(), observed_at_ms=1800000000001) != message_id
