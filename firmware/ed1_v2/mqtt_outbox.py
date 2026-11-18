"""Durable HH-MQTT-v2 telemetry outbox for ED1 V2.

The queue is deliberately independent from the ED1 V1 queue file.  Message
IDs use a persisted stream ID and monotonically increasing sequence, while
each payload freezes channel identity, binding/configuration revisions, the
observed timestamp, engineering value, and the complete Modbus frame.  A
publish/PUBACK is transport evidence only; only an application receipt of storage or durable expiry archive removes an item.

All file operations are local and bounded.  The MQTT client is injected and
must enforce TLS, hostname verification, QoS 1, and ``retain=False`` itself.
"""

import binascii
import json
import math
import os

from app_slots import portable_json

MAX_QUEUE_ITEMS = 1000
MAX_QUEUE_BYTES = 1024 * 1024
MAX_PAYLOAD_BYTES = 4096
MAX_RAW_FRAME_HEX = 510
MAX_COUNTER = (1 << 63) - 1
MAX_PUBLISH_BUDGET_MS = 10000
DEFAULT_PUBLISH_BUDGET_MS = 1000
MIN_UNIX_MS = 946684800000
MAX_UNIX_MS = 4102444800000
_STATE_KEYS = frozenset(("version", "node_id", "stream_id", "next_sequence", "items"))
_ITEM_KEYS = frozenset(("schema", "message_id", "payload"))
_PAYLOAD_KEYS = frozenset(
    (
        "node_id",
        "channel_id",
        "config_epoch",
        "config_revision",
        "binding_revision",
        "metric_code",
        "observed_at_ms",
        "value",
        "raw_frame_hex",
    )
)


class OutboxError(ValueError):
    """Stable outbox validation or durability failure."""

    def __init__(self, reason_code):
        self.reason_code = reason_code
        # Keep the reason field without calling absent MicroPython base __init__.


TelemetryOutboxError = OutboxError


def _error(reason):
    raise OutboxError(reason)


def _identifier(value, reason, maximum=128):
    if type(value) is not str or not 1 <= len(value) <= maximum:
        _error(reason)
    first = value[0]
    if not (("A" <= first <= "Z") or ("a" <= first <= "z") or ("0" <= first <= "9")):
        _error(reason)
    for char in value[1:]:
        if not (("A" <= char <= "Z") or ("a" <= char <= "z") or ("0" <= char <= "9") or char in "_.:-"):
            _error(reason)
    return value


def _message_identifier(value):
    if type(value) is not str or not 1 <= len(value) <= 128:
        _error("INVALID_MESSAGE_ID")
    for char in value:
        if not (("A" <= char <= "Z") or ("a" <= char <= "z") or ("0" <= char <= "9") or char in "_-"):
            _error("INVALID_MESSAGE_ID")
    return value


def _counter(value, reason, minimum=0, maximum=MAX_COUNTER):
    if type(value) is not int or not minimum <= value <= maximum:
        _error(reason)
    return value


def _finite(value):
    if type(value) not in (int, float) or isinstance(value, bool):
        _error("INVALID_VALUE")
    try:
        valid = math.isfinite(value)
    except (TypeError, ValueError, OverflowError, AttributeError):
        valid = False
    if not valid:
        _error("INVALID_VALUE")
    return value


def _frame_hex(value):
    if type(value) is not str or not 10 <= len(value) <= MAX_RAW_FRAME_HEX or len(value) % 2:
        _error("INVALID_RAW_FRAME_HEX")
    for char in value:
        if char not in "0123456789abcdef":
            _error("INVALID_RAW_FRAME_HEX")
    return value


def _portable_json(value):
    try:
        return portable_json(value)
    except Exception:
        _error("INVALID_QUEUE_JSON")


def _mode_is_symlink(mode):
    return (mode & 0o170000) == 0o120000


def _json_load(raw):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                _error("DUPLICATE_QUEUE_KEY")
            result[key] = value
        return result

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
    except TypeError:
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            _error("CORRUPT_QUEUE")
    except OutboxError:
        raise
    except Exception:
        _error("CORRUPT_QUEUE")


def _validate_payload(payload, node_id):
    if type(payload) is not dict or set(payload.keys()) != _PAYLOAD_KEYS:
        _error("INVALID_V2_PAYLOAD")
    if payload["node_id"] != node_id:
        _error("PAYLOAD_NODE_MISMATCH")
    _identifier(payload["node_id"], "INVALID_NODE_ID")
    _identifier(payload["channel_id"], "INVALID_CHANNEL_ID")
    _counter(payload["config_epoch"], "INVALID_CONFIG_EPOCH", 1)
    _counter(payload["config_revision"], "INVALID_CONFIG_REVISION", 1)
    _counter(payload["binding_revision"], "INVALID_BINDING_REVISION", 1)
    _counter(payload["metric_code"], "INVALID_METRIC_CODE", 40000, 49999)
    _counter(payload["observed_at_ms"], "INVALID_OBSERVED_AT", MIN_UNIX_MS, MAX_UNIX_MS)
    _finite(payload["value"])
    _frame_hex(payload["raw_frame_hex"])
    return payload


def _validate_item(item, node_id):
    if type(item) is not dict or set(item.keys()) != _ITEM_KEYS:
        _error("INVALID_QUEUE_ITEM")
    if item["schema"] != "HH-MQTT-v2":
        _error("INVALID_QUEUE_SCHEMA")
    _message_identifier(item["message_id"])
    _validate_payload(item["payload"], node_id)
    return item


class Outbox:
    """Bounded durable HH-MQTT-v2 queue with application-level receipts."""

    def __init__(self, path, node_id, limit=100, stream_id=None):
        if type(path) is not str or not path or "\x00" in path:
            _error("INVALID_QUEUE_PATH")
        _identifier(node_id, "INVALID_NODE_ID")
        _counter(limit, "INVALID_QUEUE_LIMIT", 1, MAX_QUEUE_ITEMS)
        if stream_id is None:
            stream_id = binascii.hexlify(os.urandom(16)).decode()
        if (
            type(stream_id) is not str
            or len(stream_id) != 32
            or any(char not in "0123456789abcdef" for char in stream_id)
        ):
            _error("INVALID_STREAM_ID")
        self.path = path
        self.node_id = node_id
        self.limit = limit
        self.stream_id = stream_id
        self.next_sequence = 0
        self.items = []
        self.publish_cursor = 0
        self.failed = False
        self._load()

    def _load(self):
        try:
            info = os.lstat(self.path) if hasattr(os, "lstat") else os.stat(self.path)
        except OSError as error:
            if error.args and error.args[0] in (2, "ENOENT", "No such file or directory"):
                return
            raise
        if _mode_is_symlink(info[0]):
            _error("QUEUE_SYMLINK_FORBIDDEN")
        if info[6] > MAX_QUEUE_BYTES:
            _error("QUEUE_TOO_LARGE")
        try:
            with open(self.path, "rb") as stream:
                raw = stream.read(MAX_QUEUE_BYTES + 1)
        except OSError:
            raise
        if len(raw) > MAX_QUEUE_BYTES:
            _error("QUEUE_TOO_LARGE")
        state = _json_load(raw)
        if type(state) is not dict or set(state.keys()) != _STATE_KEYS:
            _error("INVALID_QUEUE_STATE")
        if state["version"] != 2 or state["node_id"] != self.node_id:
            _error("QUEUE_IDENTITY_MISMATCH")
        stream_id = state["stream_id"]
        if (
            type(stream_id) is not str
            or len(stream_id) != 32
            or any(char not in "0123456789abcdef" for char in stream_id)
        ):
            _error("INVALID_STREAM_ID")
        self.stream_id = stream_id
        self.next_sequence = _counter(state["next_sequence"], "INVALID_NEXT_SEQUENCE")
        items = state["items"]
        if type(items) is not list or len(items) > self.limit:
            _error("INVALID_QUEUE_ITEMS")
        seen = set()
        for item in items:
            _validate_item(item, self.node_id)
            if item["message_id"] in seen:
                _error("DUPLICATE_MESSAGE_ID")
            seen.add(item["message_id"])
        self.items = items

    def _state_bytes(self, items, next_sequence):
        value = {
            "version": 2,
            "node_id": self.node_id,
            "stream_id": self.stream_id,
            "next_sequence": next_sequence,
            "items": items,
        }
        raw = _portable_json(value).encode("utf-8")
        if len(raw) > MAX_QUEUE_BYTES:
            _error("QUEUE_TOO_LARGE")
        return raw

    def _commit(self, items, next_sequence=None):
        if self.failed:
            raise OSError("queue state uncertain; reload required")
        if type(items) is not list or len(items) > self.limit:
            _error("INVALID_QUEUE_ITEMS")
        if next_sequence is None:
            next_sequence = self.next_sequence
        _counter(next_sequence, "INVALID_NEXT_SEQUENCE")
        raw = self._state_bytes(items, next_sequence)
        temporary = self.path + ".tmp"
        try:
            with open(temporary, "wb") as stream:
                written = stream.write(raw)
                if type(written) is int and written != len(raw):
                    _error("PARTIAL_QUEUE_WRITE")
                stream.flush()
                fileno = getattr(stream, "fileno", None)
                fsync = getattr(os, "fsync", None)
                if callable(fileno) and callable(fsync):
                    fsync(fileno())
            if hasattr(os, "sync"):
                os.sync()
            os.rename(temporary, self.path)
            if hasattr(os, "sync"):
                os.sync()
            self.items = items
            self.next_sequence = next_sequence
        except Exception:
            self.failed = True
            try:  # noqa: SIM105 - cleanup must not mask the original queue fault
                os.remove(temporary)
            except Exception:
                pass
            raise

    def _message_id(self, sequence):
        return "ed1v2-" + self.stream_id + "-" + str(sequence)

    def enqueue_event(self, event, observed_at_ms=None):
        """Freeze one scheduler event into a v2 envelope and persist it."""
        if self.failed:
            raise OSError("queue state uncertain; reload required")
        if type(event) is not dict:
            _error("INVALID_EVENT")
        required = frozenset(
            (
                "asset_id",
                "point_id",
                "channel_id",
                "channel_key",
                "binding_revision",
                "config_epoch",
                "config_revision",
                "metric_code",
                "unit",
                "value",
                "raw_frame_hex",
            )
        )
        if not required <= set(event.keys()):
            _error("INVALID_EVENT")
        if observed_at_ms is None:
            observed_at_ms = event.get("observed_at_ms")
        _counter(observed_at_ms, "INVALID_OBSERVED_AT", MIN_UNIX_MS, MAX_UNIX_MS)
        payload = {
            "node_id": self.node_id,
            "channel_id": event["channel_id"],
            "config_epoch": event["config_epoch"],
            "config_revision": event["config_revision"],
            "binding_revision": event["binding_revision"],
            "metric_code": event["metric_code"],
            "observed_at_ms": observed_at_ms,
            "value": event["value"],
            "raw_frame_hex": event["raw_frame_hex"],
        }
        _validate_payload(payload, self.node_id)
        if len(self.items) >= self.limit:
            _error("QUEUE_FULL")
        if self.next_sequence >= MAX_COUNTER:
            _error("MESSAGE_SEQUENCE_EXHAUSTED")
        message_id = self._message_id(self.next_sequence)
        item = {"schema": "HH-MQTT-v2", "message_id": message_id, "payload": payload}
        _validate_item(item, self.node_id)
        if any(old["message_id"] == message_id for old in self.items):
            _error("MESSAGE_ID_CONFLICT")
        self._commit(self.items + [item], self.next_sequence + 1)
        return message_id

    enqueue = enqueue_event

    def publish_pending(self, client, limit=4, *, clock=None, time_budget_ms=None):
        """Publish pending items within a monotonic per-turn budget.

        A single injected MQTT publish remains bounded by the network adapter;
        the clock check prevents a batch of eight sequential 10-second socket
        timeouts from monopolizing the cooperative acquisition loop.  No
        publish/PUBACK removes an item; only a matching application receipt does.
        """
        if self.failed:
            raise OSError("queue state uncertain; reload required")
        _counter(limit, "INVALID_PUBLISH_LIMIT", 1, MAX_QUEUE_ITEMS)
        if clock is not None:
            if not callable(getattr(clock, "ticks_ms", None)):
                _error("INVALID_PUBLISH_CLOCK")
            if time_budget_ms is None:
                time_budget_ms = DEFAULT_PUBLISH_BUDGET_MS
            _counter(time_budget_ms, "INVALID_PUBLISH_BUDGET", 1, MAX_PUBLISH_BUDGET_MS)
            ticks_diff = getattr(clock, "ticks_diff", None)
            started = clock.ticks_ms()
            if type(started) is not int:
                _error("INVALID_PUBLISH_CLOCK")
        elif time_budget_ms is not None:
            _error("PUBLISH_CLOCK_REQUIRED")
        else:
            started = None
            ticks_diff = None
        if not self.items:
            return 0
        topic = ("huahai/v1/devices/" + self.node_id + "/telemetry").encode()
        batch = list(self.items)
        start = self.publish_cursor % len(batch)
        count = min(limit, len(batch))
        published = 0
        for offset in range(count):
            if offset and started is not None:
                current = clock.ticks_ms()
                if type(current) is not int:
                    _error("INVALID_PUBLISH_CLOCK")
                elapsed = ticks_diff(current, started) if callable(ticks_diff) else current - started
                if type(elapsed) is not int:
                    _error("INVALID_PUBLISH_CLOCK")
                if elapsed >= time_budget_ms:
                    break
            item = batch[(start + offset) % len(batch)]
            raw = _portable_json(item).encode("utf-8")
            if len(raw) > MAX_PAYLOAD_BYTES:
                _error("TELEMETRY_PAYLOAD_TOO_LARGE")
            client.publish(topic, raw, retain=False, qos=1)
            self.publish_cursor = (start + offset + 1) % len(batch)
            published += 1
            if started is not None:
                current = clock.ticks_ms()
                if type(current) is not int:
                    _error("INVALID_PUBLISH_CLOCK")
                elapsed = ticks_diff(current, started) if callable(ticks_diff) else current - started
                if type(elapsed) is not int:
                    _error("INVALID_PUBLISH_CLOCK")
                if elapsed >= time_budget_ms:
                    break
        return published

    def receipt(self, topic, raw):
        """Remove exactly one item after a matching storage or durable archive receipt."""
        expected = ("huahai/v1/devices/" + self.node_id + "/receipts").encode()
        if topic != expected or type(raw) is not bytes or len(raw) > MAX_PAYLOAD_BYTES:
            return False
        try:
            receipt = _json_load(raw)
        except OutboxError:
            return False
        if type(receipt) is not dict:
            return False
        status = receipt.get("status")
        if status not in ("STORED", "ARCHIVED"):
            return False
        message_id = receipt.get("message_id")
        try:
            _message_identifier(message_id)
        except OutboxError:
            return False
        if status == "ARCHIVED":
            if (receipt.get("reason_code") != "OFFLINE_WINDOW_EXPIRED"
                    or type(receipt.get("observed_at_ms")) is not int
                    or not receipt.get("trace_id")
                    or not any(item["message_id"] == message_id
                               and item["payload"]["observed_at_ms"] == receipt["observed_at_ms"]
                               for item in self.items)):
                return False
        remaining = [item for item in self.items if item["message_id"] != message_id]
        if len(remaining) == len(self.items):
            return False
        self._commit(remaining)
        return True


__all__ = (
    "DEFAULT_PUBLISH_BUDGET_MS",
    "MAX_PUBLISH_BUDGET_MS",
    "MAX_COUNTER",
    "MAX_PAYLOAD_BYTES",
    "MAX_QUEUE_BYTES",
    "MAX_QUEUE_ITEMS",
    "Outbox",
    "OutboxError",
    "TelemetryOutboxError",
)
