"""Opt-in routing of channel telemetry without changing legacy v1 parsing."""

import json

from .mqtt_storage import MQTTStoreRejected


class VersionedMQTTStore:
    def __init__(self, legacy, channels):
        self.legacy, self.channels = legacy, channels

    def accept_raw(self, topic, raw):
        schema = None
        if isinstance(raw, bytes) and len(raw) <= 4096:
            try:
                body = json.loads(raw)
                schema = body.get("schema") if isinstance(body, dict) else None
            except (ValueError, UnicodeError, RecursionError):
                pass
        if schema == "HH-MQTT-v2":
            return self.channels.accept_raw(topic, raw)
        # The existing v1 store performs its own strict parser/admission and
        # node lock. A v2 message ID may not be reused by switching schemas.
        if schema == "HH-MQTT-v1" and isinstance(body, dict) and isinstance(body.get("message_id"), str):
            node = topic.split("/")[-2] if isinstance(topic, str) else ""
            with self.legacy._transaction() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mqtt-node:" + node,))
                cursor.execute(
                    """SELECT 1 FROM iot.channel_ingest c JOIN iot.gateways g USING(gateway_id)
                    WHERE g.node_id=%s AND c.message_id=%s""",
                    (node, body.get("message_id")),
                )
                if cursor.fetchone():
                    raise MQTTStoreRejected("MESSAGE_ID_CONFLICT")
                # Keep this transaction's advisory lock held while the v1
                # implementation runs on the SAME cursor, not another connection.
                return self.legacy.accept_raw(topic, raw, _cursor=cursor)
        return self.legacy.accept_raw(topic, raw)

    def reject(self, *args, **kwargs):
        return self.legacy.reject(*args, **kwargs)

    def throttle_node(self, *args, **kwargs):
        return self.legacy.throttle_node(*args, **kwargs)

    def pending_receipts(self, limit=20):
        half = max(1, limit // 2)
        old = [{**r, "outbox_id": "v1:" + r["outbox_id"]} for r in self.legacy.pending_receipts(half)]
        new = [{**r, "outbox_id": "v2:" + r["outbox_id"]} for r in self.channels.pending_receipts(half)]
        return old + new

    def mark_receipt_sent(self, outbox_id, generation):
        version, identifier = outbox_id.split(":", 1)
        if version not in {"v1", "v2"}:
            raise ValueError("invalid receipt version")
        return (self.channels if version == "v2" else self.legacy).mark_receipt_sent(identifier, generation)
