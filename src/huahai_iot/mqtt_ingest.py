"""MQTT subscriber: durable handling before PUBACK, fail closed on outage.

Run separately from the existing API. DEVICE requires explicit opt-in and the
governed admission migrations; all inbox workers must enable frozen bindings.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import queue
import signal
import ssl
import threading
from pathlib import Path
from time import monotonic

from .mqtt_payload_adapter import parse_mqtt_payload
from .protocol import ProtocolValidationError, SourceType
from .runtime import postgres_connection_factory, read_secret_file

LOG = logging.getLogger(__name__)
TELEMETRY_FILTER = "huahai/v1/devices/+/telemetry"


def load_ingest_metric_catalog(cursor):
    from .metric_catalog import MetricCatalogError, load_snapshot

    def read():
        cursor.execute("SELECT iot.runtime_metric_catalog()")
        row = cursor.fetchone()
        value = row[0] if row else None
        if not isinstance(value, list):
            raise MetricCatalogError("METRIC_CATALOG_UNAVAILABLE")
        return value

    return load_snapshot(read, supported_source_families=("WATER", "WEATHER_OBSERVED"))


class DurableMQTTHandler:
    def __init__(self, store, rate_limiter=None):
        self.store = store
        self.rate_limiter = rate_limiter
        self._cooldowns = {}
        self._cooldown_lock = threading.Lock()

    def cooling(self, topic):
        with self._cooldown_lock:
            return self._cooldowns.get(topic, (0, None))[0] > monotonic()

    def cached_status(self, topic):
        with self._cooldown_lock:
            return self._cooldowns.get(topic, (0, "REJECTED"))[1]

    def remember_cooldown(self, topic, seconds, status="RETRY"):
        with self._cooldown_lock:
            now = monotonic()
            self._cooldowns = {k: v for k, v in self._cooldowns.items() if v[0] > now}
            if len(self._cooldowns) < 128 or topic in self._cooldowns:
                self._cooldowns[topic] = (now + seconds, status)

    def process(self, message):
        """Return only after accept or rejection audit committed successfully."""
        from .mqtt_storage import MQTTStoreRejected

        envelope = None
        try:
            if self.cooling(message.topic):
                return {"status": self.cached_status(message.topic), "scope": "NODE"}
            decision = self.rate_limiter.check(message.topic) if self.rate_limiter else None
            if decision is not None and not decision.allowed and decision.reason_code != "RATE_LIMIT":
                raise ProtocolValidationError(decision.reason_code, "MQTT identity is unavailable")
            if decision is not None and not decision.allowed:
                delay = max(1, math.ceil(decision.retry_after))
                response = self.store.throttle_node(message.topic, delay)
                self.remember_cooldown(message.topic, delay)
                return response
            if message.qos != 1 or message.retain:
                raise ProtocolValidationError("mqtt_delivery_policy", "QoS1 non-retained telemetry required")
            # Real database store resolves provenance while holding metadata locks
            # through parse + persistence. Legacy test doubles keep the old seam.
            if callable(getattr(type(self.store), "accept_raw", None)):
                return self.store.accept_raw(message.topic, message.payload)
            envelope = parse_mqtt_payload(
                message.topic,
                message.payload,
                source_type=SourceType.TEST_GENERATOR,
            )
            return self.store.accept(envelope, message.topic)
        except (ProtocolValidationError, MQTTStoreRejected) as exc:
            envelope = getattr(exc, "envelope", envelope)
            self.store.reject(message.topic, message.payload, exc.reason_code, envelope=envelope)
            if exc.reason_code in {"IDENTITY_INVALID", "INVALID_TOPIC", "IDENTITY_OR_BINDING_INVALID"}:
                self.remember_cooldown(message.topic, 30, status="REJECTED")
            return {"status": "REJECTED", "reason_code": exc.reason_code}


def create_client(*, host, port, client_id, username, password_file, ca_file):
    import paho.mqtt.client as mqtt

    if not host or not client_id or not username or not 1 <= port <= 65535:
        raise ValueError("explicit MQTT endpoint and identity required")
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=client_id,
        protocol=mqtt.MQTTv311,
        clean_session=False,
        manual_ack=True,
        reconnect_on_failure=False,
    )
    client.username_pw_set(username, read_secret_file(password_file, label="MQTT subscriber"))
    context = ssl.create_default_context(cafile=ca_file)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    client.tls_set_context(context)
    client.max_inflight_messages_set(20)
    client.max_queued_messages_set(40)
    client.connect_timeout = 10
    return client


class MQTTIngestRunner:
    """One MQTT session per process; reconnect via supervisor avoids stale MIDs."""

    def __init__(self, client, store, rate_limiter=None):
        self.client, self.store = client, store
        self.handler = DurableMQTTHandler(store, rate_limiter)
        self.messages = queue.Queue(maxsize=100)
        self.failed = threading.Event()
        self.ready = threading.Event()
        self.stopping = threading.Event()
        self.invalid_pending = set()
        self.invalid_lock = threading.Lock()
        client.on_connect = self.on_connect
        client.on_subscribe = self.on_subscribe
        client.on_disconnect = self.on_disconnect
        client.on_message = self.on_message

    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            self.failed.set()
            return
        rc, _ = client.subscribe(TELEMETRY_FILTER, qos=1)
        if rc != 0:
            self.failed.set()

    def on_subscribe(self, client, userdata, mid, reason_codes, properties):
        if not reason_codes or any(code.is_failure or code.value != 1 for code in reason_codes):
            self.failed.set()
        else:
            self.ready.set()

    def on_disconnect(self, client, userdata, flags, reason_code, properties):
        if not self.stopping.is_set():
            self.failed.set()

    def on_message(self, client, userdata, message):
        if self.handler.cooling(message.topic):
            # A durable NODE/RETRY or invalid-identity audit covers this window.
            # Samples are not accepted; devices must retain them until STORED.
            if (
                message.qos == 1
                and not self.failed.is_set()
                and not self.stopping.is_set()
                and client.ack(message.mid, 1) != 0
            ):
                self.failed.set()
            return
        if message.qos != 1:
            # Unsupported QoS0 has no delivery guarantee. Keep at most one
            # audit sample per topic pending, so a QoS0 burst cannot exhaust
            # the reliable ingestion queue before a rate check completes.
            with self.invalid_lock:
                if message.topic in self.invalid_pending or len(self.invalid_pending) >= 20:
                    return
                self.invalid_pending.add(message.topic)
        try:
            # Oversized frames are durably rejected by the parser/handler, not
            # retried forever. The broker has a separate 8192-byte packet cap.
            self.messages.put_nowait(message)
        except queue.Full:
            self.failed.set()  # Unacked messages must be redelivered, not silently dropped.

    def process_one(self, message):
        try:
            self.handler.process(message)
        finally:
            if message.qos != 1:
                with self.invalid_lock:
                    self.invalid_pending.discard(message.topic)
        if self.failed.is_set() or self.stopping.is_set():
            return  # Never ack a delivery using a replacement/reconnected session.
        if message.qos == 1 and self.client.ack(message.mid, message.qos) != 0:
            raise RuntimeError("MQTT acknowledgment failed")

    def flush_receipts(self):
        for receipt in self.store.pending_receipts(limit=20):
            if self.failed.is_set() or self.stopping.is_set():
                return
            info = self.client.publish(
                receipt["topic"],
                json.dumps(receipt["payload"], separators=(",", ":")),
                qos=1,
                retain=False,
            )
            if info.rc != 0:
                raise RuntimeError("receipt publish unavailable")
            info.wait_for_publish(timeout=5)
            if not info.is_published():
                raise RuntimeError("receipt publish unconfirmed")
            self.store.mark_receipt_sent(receipt["outbox_id"], receipt["generation"])

    def run(self, host, port):
        self.client.connect(host, port, keepalive=60)
        self.client.loop_start()
        publisher = None
        try:
            deadline = monotonic() + 15
            while not self.ready.wait(0.1):
                if self.failed.is_set() or monotonic() >= deadline:
                    raise RuntimeError("MQTT connection or subscription unavailable")
            publisher = threading.Thread(target=self.receipt_loop, name="mqtt-receipts", daemon=True)
            publisher.start()
            while not self.stopping.is_set():
                if self.failed.is_set():
                    raise RuntimeError("MQTT connection lost")
                try:
                    message = self.messages.get(timeout=0.2)
                except queue.Empty:
                    message = None
                if message is not None:
                    self.process_one(message)
        finally:
            self.stopping.set()
            self.client.disconnect()
            self.client.loop_stop()
            if publisher:
                publisher.join(timeout=10)

    def receipt_loop(self):
        try:
            while not self.stopping.is_set() and not self.failed.is_set():
                self.flush_receipts()
                self.stopping.wait(0.2)
        except Exception:
            LOG.error("MQTT receipt publisher unavailable; durable outbox retained")
            self.failed.set()


def ingest_connection_from_env():
    """The subscriber only needs PostgreSQL; never hand it TDengine secrets."""
    from .config import _env_bool

    device_mode = _env_bool("HUAI_MQTT_ALLOW_DEVICE_SOURCE", False)
    if (
        os.getenv("HUAI_STORAGE_BACKEND", "memory").strip().lower() != "database"
        or (
            not device_mode
            and (
                os.getenv("HUAI_ENV", "demo").strip().lower() not in {"demo", "test"}
                or not _env_bool("HUAI_ALLOW_TEST_SOURCE", False)
            )
        )
        or not _env_bool("HUAI_MQTT_ENABLED", False)
    ):
        raise ValueError("MQTT subscriber requires explicit database/test-source/MQTT configuration")
    return postgres_connection_factory(
        os.getenv("HUAI_POSTGRES_DSN", ""), os.getenv("HUAI_POSTGRES_PASSWORD_FILE")
    )


def main():
    from .mqtt_rate_limit import PostgresMQTTRateLimiter
    from .mqtt_storage import PostgresMQTTStore

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8883)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--ca-file", type=Path)
    args = parser.parse_args()
    try:
        connect = ingest_connection_from_env()
    except (ValueError, RuntimeError):
        parser.error("MQTT subscriber configuration is invalid; check isolated source and PG credentials")
    client = create_client(**vars(args))
    from .config import _env_bool

    store = PostgresMQTTStore(
        connect,
        allow_device=_env_bool("HUAI_MQTT_ALLOW_DEVICE_SOURCE", False),
        allow_test=_env_bool("HUAI_ALLOW_TEST_SOURCE", False),
        allow_uncalibrated_device=_env_bool("HUAI_MQTT_ALLOW_UNCALIBRATED_DEVICE", False),
        metric_catalog_loader=load_ingest_metric_catalog,
    )
    if _env_bool('HUAI_SENSOR_CONFIG_ENABLED', False):
        from huahai_iot_admin.config_dispatch_repository import ConfigDispatchRepository

        from .mqtt_v2_storage import ChannelMQTTStore
        from .mqtt_versioned_store import VersionedMQTTStore

        dispatch = ConfigDispatchRepository(connect)
        channels = ChannelMQTTStore(connect, authorize_offer=dispatch.authorize_offer,
                                    allow_device=_env_bool('HUAI_MQTT_ALLOW_DEVICE_SOURCE', False),
                                    allow_test=_env_bool('HUAI_ALLOW_TEST_SOURCE', False),
                                    metric_catalog_loader=load_ingest_metric_catalog)
        store = VersionedMQTTStore(store, channels)
    runner = MQTTIngestRunner(client, store, PostgresMQTTRateLimiter(
        connect, channel_configuration=_env_bool('HUAI_SENSOR_CONFIG_ENABLED', False)))
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: runner.stopping.set())
    try:
        runner.run(args.host, args.port)
    except Exception:
        LOG.error("MQTT ingest stopped; inspect service/database health; pending data remains unacknowledged")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
