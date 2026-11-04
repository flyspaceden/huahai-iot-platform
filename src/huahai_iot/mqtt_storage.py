"""Transactional governed MQTT ingress; no implicit migrations or memory fallback."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict, replace
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from .database import PostgresInbox, TelemetryTags, message_fingerprint, observation_key
from .measurement_admission import admit_measurement
from .metadata import MetadataResolutionError
from .mqtt_admission import AdmissionRejected, AdmissionSnapshot, resolve_source
from .mqtt_payload_adapter import parse_mqtt_payload
from .protocol import SourceType, parse_jsonl_line


class MQTTStoreRejected(ValueError):
    def __init__(self, reason_code):
        self.reason_code = reason_code
        super().__init__(reason_code)


class PostgresMQTTStore:
    _BINDING_SQL = """
        SELECT i.gateway_id::text,i.credential_version,st.organization_id::text,
               st.station_id::text,st.station_code,g.gateway_code,s.sensor_id::text,
               s.sensor_code,st.station_type,s.calibration_version,s.calibration_due_at,
               jsonb_build_object('definition',row_to_json(d),'calibration',row_to_json(c))
        FROM iot.mqtt_identities i JOIN iot.gateways g ON g.gateway_id=i.gateway_id
        JOIN iot.stations st ON st.station_id=g.station_id
        JOIN iot.organizations o ON o.organization_id=st.organization_id
        JOIN iot.sensors s ON s.gateway_id=g.gateway_id
        JOIN iot.metric_definitions d ON d.code=s.metric_code
        JOIN iot.sensor_calibrations c ON c.sensor_id=s.sensor_id
          AND c.version_label=s.calibration_version AND c.revoked_at IS NULL
          AND c.valid_from<=now() AND c.due_at>now()
          AND c.calibration_purpose='SENSOR_MEASUREMENT'
          AND (c.quality_status='VERIFIED' OR (
            c.source_type='LEGACY_IMPORT' AND c.quality_status='UNVERIFIED'
            AND i.source_policy='TEST_ONLY' AND c.parameters @> '{"test_generator":true}'::jsonb))
        WHERE i.node_id=%s AND g.node_id=i.node_id AND s.metric_code=%s
          AND i.status='ACTIVE' AND i.sync_status='SYNCED' AND i.expires_at>now()
          AND iot.mqtt_node_source(i.node_id)=%s AND i.format_version='HH-MQTT-v1'
          AND g.auth_status='ACTIVE' AND st.status='ACTIVE' AND o.status='ACTIVE'
          AND s.status='ACTIVE'
          AND d.registry_status IN ('ACTIVE','TEST_ONLY')
          AND (i.source_policy='TEST_ONLY' OR d.registry_status='ACTIVE')
        ORDER BY s.sensor_code LIMIT 2 FOR SHARE OF i,g,st,o,s,d,c
    """

    # A separate conservative query: missing/expired calibration is not
    # substituted with a synthetic VERIFIED row. Identity/scope/metric gates
    # are identical to the strict query. No nullable-side row locks are used.
    _UNCALIBRATED_BINDING_SQL = _BINDING_SQL.replace(
        "s.calibration_version,s.calibration_due_at", "NULL::text,NULL::timestamptz"
    ).replace(
        "jsonb_build_object('definition',row_to_json(d),'calibration',row_to_json(c))",
        "jsonb_build_object('definition',row_to_json(d),'calibration',NULL,"
        "'calibration_state','UNVERIFIED','control_eligible',false)",
    )
    _UNCALIBRATED_BINDING_SQL = (
        _UNCALIBRATED_BINDING_SQL[: _UNCALIBRATED_BINDING_SQL.index("        JOIN iot.sensor_calibrations")]
        + _UNCALIBRATED_BINDING_SQL[_UNCALIBRATED_BINDING_SQL.index("        WHERE i.node_id") :]
    ).replace("FOR SHARE OF i,g,st,o,s,d,c", "FOR SHARE OF i,g,st,o,s,d")

    def __init__(
        self, connection_factory, *, allow_device=False, allow_test=True, allow_uncalibrated_device=False,
        metric_catalog_loader=None,
    ):
        self._factory = connection_factory
        self.allow_device = allow_device
        self.allow_test = allow_test
        self.allow_uncalibrated_device = allow_uncalibrated_device is True
        self._metric_catalog_loader = metric_catalog_loader
        self._catalog_pin = ContextVar("mqtt_transaction_catalog", default=None)

    def _catalog(self, cursor):
        from .metric_catalog import MetricCatalogError, MetricCatalogSnapshot, legacy_snapshot

        if self._metric_catalog_loader is None:
            return legacy_snapshot()
        try:
            snapshot = self._metric_catalog_loader(cursor)
            if not isinstance(snapshot, MetricCatalogSnapshot):
                raise MetricCatalogError("METRIC_CATALOG_SNAPSHOT_REQUIRED")
            return snapshot
        except MetricCatalogError:
            raise
        except Exception as error:
            raise MetricCatalogError("METRIC_CATALOG_UNAVAILABLE") from error

    @contextmanager
    def _transaction(self):
        connection = self._factory()
        try:
            with connection.cursor() as cursor:
                yield cursor
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def accept_raw(self, topic, raw, *, _cursor=None):
        """Resolve source from locked metadata, parse and commit in one transaction.

        DEVICE needs opt-in and matching governed approval records. Never infer
        authorization from wire JSON.
        """
        match = re.fullmatch(r"huahai/v1/devices/([A-Za-z0-9_-]{1,128})/telemetry", topic)
        if not match:
            raise MQTTStoreRejected("INVALID_TOPIC")
        node = match.group(1)
        with self._transaction() if _cursor is None else nullcontext(_cursor) as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mqtt-node:" + node,))
            cursor.execute(
                """SELECT i.source_policy,i.node_id,g.node_id,i.status,i.sync_status,
                i.expires_at,g.auth_status,s.status,o.status,s.data_truth,s.source_type,
                s.field_telemetry_verified,o.data_truth,i.credential_version
                FROM iot.mqtt_identities i JOIN iot.gateways g USING(gateway_id)
                JOIN iot.stations s USING(station_id)
                JOIN iot.organizations o USING(organization_id)
                WHERE i.node_id=%s AND i.format_version='HH-MQTT-v1'
                FOR SHARE OF i,g,s,o""",
                (node,),
            )
            row = cursor.fetchone()
            if row is None:
                raise MQTTStoreRejected("IDENTITY_OR_BINDING_INVALID")
            snapshot = AdmissionSnapshot(*row[:13], credential_version=row[13])
            if snapshot.policy == "TEST_ONLY" and not self.allow_test:
                raise MQTTStoreRejected("TEST_INGRESS_DISABLED")
            if snapshot.policy == "DEVICE":
                if not self.allow_device:
                    raise MQTTStoreRejected("DEVICE_INGRESS_DISABLED")
                # No UUID supplied by a caller can stand in for durable approval.
                cursor.execute(
                    """SELECT a.request_id,a.approved_at,a.revoked_at,
                    a.credential_version,a.expires_at
                    FROM iot.mqtt_device_admissions a
                    JOIN iot.mqtt_identities i ON i.gateway_id=a.gateway_id
                    JOIN iot.gateways g ON g.gateway_id=a.gateway_id
                    JOIN iot.stations s ON s.station_id=g.station_id
                    WHERE i.node_id=%s AND a.node_id=i.node_id
                      AND a.request_id=i.approval_id
                      AND a.credential_version=i.credential_version
                      AND a.station_id=g.station_id AND a.organization_id=s.organization_id
                      AND a.expires_at=i.expires_at
                    FOR SHARE OF a""",
                    (node,),
                )
                approval = cursor.fetchone()
                if approval is None:
                    raise MQTTStoreRejected("DEVICE_APPROVAL_REQUIRED")
                snapshot = replace(
                    snapshot,
                    approval_id=approval[0],
                    approved_at=approval[1],
                    revoked_at=approval[2],
                    approved_credential_version=approval[3],
                )
            try:
                source = resolve_source(snapshot, node_id=node, now=datetime.now(UTC))
            except AdmissionRejected as exc:
                raise MQTTStoreRejected("SOURCE_ADMISSION_DENIED") from exc
            catalog = self._catalog(cursor)
            envelope = parse_mqtt_payload(topic, raw, source_type=source, metric_catalog=catalog)
            token = self._catalog_pin.set(catalog)
            try:
                return self.accept(envelope, topic, _cursor=cursor)
            except MQTTStoreRejected as exc:
                exc.envelope = envelope
                raise
            finally:
                self._catalog_pin.reset(token)

    def accept(self, envelope, topic, *, _cursor=None):
        message = envelope.message
        if topic != f"huahai/v1/devices/{envelope.node_id}/telemetry":
            raise MQTTStoreRejected("TOPIC_NODE_MISMATCH")
        if message.source_type not in (SourceType.TEST_GENERATOR, SourceType.DEVICE):
            raise MQTTStoreRejected("PILOT_SOURCE_REQUIRED")
        if message.source_type == SourceType.DEVICE and not self.allow_device:
            raise MQTTStoreRejected("DEVICE_INGRESS_DISABLED")
        if message.source_type == SourceType.TEST_GENERATOR and not self.allow_test:
            raise MQTTStoreRejected("TEST_INGRESS_DISABLED")
        identity = observation_key(message)
        fingerprint = message_fingerprint(message)
        inbox_id = str(uuid5(NAMESPACE_URL, f"huahai-message:{identity}"))
        trace_id = str(uuid5(NAMESPACE_URL, f"huahai-ingest:{identity}"))
        with self._transaction() if _cursor is None else nullcontext(_cursor) as cursor:
            # Serializes message-ID and observation alias races across this adapter.
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mqtt-node:" + envelope.node_id,)
            )
            cursor.execute(self._BINDING_SQL, (envelope.node_id, message.code, message.source_type.value))
            rows = list(cursor.fetchall())
            uncalibrated = False
            if not rows and self.allow_uncalibrated_device and message.source_type == SourceType.DEVICE:
                cursor.execute(
                    self._UNCALIBRATED_BINDING_SQL,
                    (envelope.node_id, message.code, message.source_type.value),
                )
                rows = list(cursor.fetchall())
                uncalibrated = True
            if len(rows) != 1:
                raise MQTTStoreRejected("IDENTITY_OR_BINDING_INVALID")
            row = rows[0]
            due = row[10]
            if not uncalibrated and (
                not row[9] or not isinstance(due, datetime) or due.tzinfo is None or due <= datetime.now(UTC)
            ):
                raise MQTTStoreRejected("CALIBRATION_INVALID")
            if uncalibrated:
                message = admit_measurement(
                    message,
                    version=None,
                    due_at=None,
                    verified=False,
                    now=datetime.now(UTC),
                    allow_uncalibrated=True,
                ).message
                fingerprint = message_fingerprint(message)
            gateway_id = row[0]
            cursor.execute(
                """SELECT r.payload_hash,r.receive_id,m.trace_id,m.status
                FROM iot.mqtt_received r JOIN iot.ingest_messages m ON m.message_id=r.inbox_id
                WHERE r.gateway_id=%s AND r.message_id=%s""",
                (gateway_id, envelope.message_id),
            )
            previous = cursor.fetchone()
            if previous:
                if previous[0] != envelope.payload_hash:
                    raise MQTTStoreRejected("MESSAGE_ID_CONFLICT")
                status = self._status(previous[3])
                result = self._receipt(
                    cursor, previous[1], topic, envelope.message_id, status, str(previous[2])
                )
                return {**result, "duplicate": True}
            from .metric_catalog import MetricCatalogError

            catalog = self._catalog_pin.get() or self._catalog(cursor)
            try:
                binding = catalog.require_binding(
                    message.code, wire_schema="HH-MQTT-v1", source_type=message.source_type.value
                )
            except MetricCatalogError as error:
                raise MQTTStoreRejected(error.reason_code) from error
            if self._metric_catalog_loader is not None:
                locked = row[11].get("definition", {})
                if (locked.get("current_version_id") != binding.version_id
                        or locked.get("unit") != binding.definition.unit):
                    raise MetricCatalogError("V1_METRIC_CATALOG_CHANGED")
                parsed = parse_jsonl_line(
                    message.raw_json + "\n", source_type=message.source_type, quality=message.quality,
                    time_source=message.time_source, received_at=message.received_at, metric_catalog=catalog,
                )
                if message_fingerprint(parsed) != fingerprint:
                    raise MetricCatalogError("V1_METRIC_CATALOG_CHANGED")
                message = parsed
            cursor.execute(
                """SELECT outbox_id,payload FROM iot.mqtt_receipts
                WHERE rejection_gateway_id=%s AND payload->>'message_id'=%s AND status='REJECTED'
                ORDER BY created_at LIMIT 1""",
                (gateway_id, envelope.message_id),
            )
            rejected = cursor.fetchone()
            if rejected:
                result = rejected[1]
                if result["rejected_payload_hash"] != envelope.payload_hash:
                    raise MQTTStoreRejected("MESSAGE_ID_CONFLICT")
                cursor.execute(
                    "UPDATE iot.mqtt_receipts SET sent_at=NULL,generation=generation+1 WHERE outbox_id=%s",
                    (rejected[0],),
                )
                return {**result, "duplicate": True}
            tags = TelemetryTags(
                station_code=row[4],
                gateway_code=row[5],
                sensor_code=row[7],
                station_type=row[8],
                station_id=row[3],
                calibration_version=row[9],
            )
            if message.code // 100 in {422, 423, 424}:
                cursor.execute(
                    """SELECT batch_id::text,batch_code FROM iot.production_batches
                    WHERE station_id=%s AND status='ACTIVE' LIMIT 2 FOR SHARE""",
                    (row[3],),
                )
                batches = list(cursor.fetchall())
                if len(batches) != 1:
                    raise MQTTStoreRejected("BATCH_BINDING_INVALID")
                tags = TelemetryTags(
                    **{**asdict(tags), "batch_id": batches[0][0], "batch_code": batches[0][1]}
                )
            cursor.execute(
                PostgresInbox._INSERT_SQL,
                (
                    inbox_id,
                    trace_id,
                    fingerprint,
                    identity,
                    message.node_id,
                    message.code,
                    message.source_type.value,
                    message.quality.value,
                    message.time_source.value,
                    message.raw_json,
                    datetime.fromtimestamp(message.received_at, UTC),
                ),
            )
            inserted = cursor.rowcount == 1
            status = "QUEUED"
            if not inserted:
                cursor.execute(PostgresInbox._EXISTING_SQL + " FOR SHARE", (identity,))
                existing = cursor.fetchone()
                if not existing or existing[0] != fingerprint:
                    raise MQTTStoreRejected("OBSERVATION_CONFLICT")
                inbox_id, trace_id, status = str(existing[1]), str(existing[2]), self._status(existing[3])
                cursor.execute(
                    "SELECT gateway_id::text,tags FROM iot.mqtt_bindings WHERE inbox_id=%s", (inbox_id,)
                )
                frozen = cursor.fetchone()
                if not frozen or frozen[0] != gateway_id or frozen[1] != asdict(tags):
                    raise MQTTStoreRejected("OBSERVATION_BINDING_CONFLICT")
            else:
                cursor.execute(
                    """INSERT INTO iot.mqtt_bindings(inbox_id,observation_key,
                    gateway_id,organization_id,sensor_id,credential_version,tags,metric_snapshot)
                    VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)""",
                    (
                        inbox_id,
                        identity,
                        gateway_id,
                        row[2],
                        row[6],
                        row[1],
                        json.dumps(asdict(tags)),
                        json.dumps({**row[11], "runtime_binding": binding.freeze()}),
                    ),
                )
            cursor.execute(
                """INSERT INTO iot.mqtt_received(gateway_id,message_id,payload_hash,topic,raw_json,inbox_id)
                VALUES(%s,%s,%s,%s,%s::jsonb,%s) RETURNING receive_id""",
                (gateway_id, envelope.message_id, envelope.payload_hash, topic, message.raw_json, inbox_id),
            )
            receive_id = cursor.fetchone()[0]
            result = self._receipt(cursor, receive_id, topic, envelope.message_id, status, trace_id)
            cursor.execute(
                """UPDATE iot.mqtt_receipts SET sent_at=now(),generation=generation+1
                WHERE rejection_gateway_id=%s AND payload->>'message_id'=%s AND status='RETRY'""",
                (gateway_id, envelope.message_id),
            )
            return {**result, "duplicate": not inserted}

    @staticmethod
    def _status(status):
        return (
            "STORED" if status == "PROCESSED" else "REJECTED" if status in {"DEAD", "REJECTED"} else "QUEUED"
        )

    @staticmethod
    def _receipt(cursor, receive_id, topic, message_id, status, trace_id):
        result = dict(message_id=message_id, status=status, trace_id=trace_id)
        cursor.execute(
            """INSERT INTO iot.mqtt_receipts(receive_id,status,topic,payload)
            VALUES(%s,%s,%s,%s::jsonb) ON CONFLICT(receive_id,status)
            DO UPDATE SET sent_at=NULL,generation=mqtt_receipts.generation+1""",
            (receive_id, status, topic.removesuffix("/telemetry") + "/receipts", json.dumps(result)),
        )
        return result

    def reject(self, topic, payload, reason, envelope=None):
        raw = payload if isinstance(payload, bytes) else str(payload).encode()
        safe_reason = reason if re.fullmatch(r"[A-Za-z0-9_]{1,64}", reason) else "INVALID_MESSAGE"
        with self._transaction() as cursor:
            cursor.execute(
                """INSERT INTO iot.mqtt_rejections(topic_hash,payload_hash,payload_size,reason_code)
                VALUES(%s,%s,%s,%s)""",
                (
                    hashlib.sha256(topic.encode()).hexdigest(),
                    hashlib.sha256(raw).hexdigest(),
                    len(raw),
                    safe_reason,
                ),
            )
            # Only a parsed envelope on an ACL-protected, currently registered topic
            # receives a rejection. Never derive reply topics from arbitrary JSON.
            if envelope is None:
                return
            node_id = envelope.node_id
            if (
                topic != f"huahai/v1/devices/{node_id}/telemetry"
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", node_id)
                or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", envelope.message_id)
                or not re.fullmatch(r"[a-f0-9]{64}", envelope.payload_hash)
            ):
                return
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mqtt-node:" + node_id,))
            cursor.execute(
                """SELECT i.gateway_id::text FROM iot.mqtt_identities i
                JOIN iot.gateways g ON g.gateway_id=i.gateway_id
                WHERE i.node_id=%s AND g.node_id=i.node_id AND i.status='ACTIVE'
                AND i.sync_status='SYNCED' AND i.expires_at>now()
                AND iot.mqtt_node_source(i.node_id) IS NOT NULL AND g.auth_status='ACTIVE'
                FOR SHARE OF i,g""",
                (node_id,),
            )
            row = cursor.fetchone()
            if row is None:
                return
            cursor.execute(
                "SELECT 1 FROM iot.mqtt_received WHERE gateway_id=%s AND message_id=%s",
                (row[0], envelope.message_id),
            )
            if cursor.fetchone() is not None:
                # An ID conflict must not turn the original QUEUED/STORED message
                # into REJECTED and cause the device to discard its legitimate sample.
                return
            cursor.execute(
                """SELECT payload->>'rejected_payload_hash' FROM iot.mqtt_receipts
                WHERE rejection_gateway_id=%s AND payload->>'message_id'=%s AND status='REJECTED' LIMIT 1""",
                (row[0], envelope.message_id),
            )
            prior_rejection = cursor.fetchone()
            if prior_rejection and prior_rejection[0] != envelope.payload_hash:
                return
            key = hashlib.sha256(
                f"{row[0]}:{envelope.message_id}:{envelope.payload_hash}".encode()
            ).hexdigest()
            result = dict(
                message_id=envelope.message_id,
                status="REJECTED",
                reason_code=safe_reason,
                rejected_payload_hash=envelope.payload_hash,
                trace_id=str(uuid5(NAMESPACE_URL, "mqtt-rejection:" + key)),
            )
            cursor.execute(
                """INSERT INTO iot.mqtt_receipts(rejection_key,rejection_gateway_id,status,topic,payload)
                VALUES(%s,%s,'REJECTED',%s,%s::jsonb) ON CONFLICT(rejection_key)
                DO UPDATE SET sent_at=NULL,generation=mqtt_receipts.generation+1""",
                (key, row[0], topic.removesuffix("/telemetry") + "/receipts", json.dumps(result)),
            )

    def throttle_node(self, topic, retry_after):
        """Bounded node-wide backpressure notice; never one row per excess sample."""
        match = re.fullmatch(r"huahai/v1/devices/([A-Za-z0-9_-]{1,128})/telemetry", topic)
        if not match or type(retry_after) is not int or not 1 <= retry_after <= 3600:
            raise ValueError("invalid throttle request")
        node = match.group(1)
        with self._transaction() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mqtt-node:" + node,))
            cursor.execute(
                """SELECT i.gateway_id::text FROM iot.mqtt_identities i
                JOIN iot.gateways g USING(gateway_id) JOIN iot.stations st USING(station_id)
                WHERE i.node_id=%s AND g.node_id=i.node_id AND i.status='ACTIVE'
                AND i.sync_status='SYNCED' AND i.expires_at>clock_timestamp()
                AND g.auth_status='ACTIVE' AND st.status='ACTIVE'
                AND iot.mqtt_node_source(i.node_id) IS NOT NULL
                FOR SHARE OF i,g,st""",
                (node,),
            )
            row = cursor.fetchone()
            if not row:
                raise MQTTStoreRejected("IDENTITY_OR_BINDING_INVALID")
            key = hashlib.sha256(("node-rate:" + row[0]).encode()).hexdigest()
            cursor.execute("SELECT payload FROM iot.mqtt_receipts WHERE rejection_key=%s", (key,))
            previous = cursor.fetchone()
            cursor.execute("SELECT floor(extract(epoch from clock_timestamp()))::bigint")
            now = cursor.fetchone()[0]
            if previous and previous[0]["retry_until"] > now:
                return previous[0]
            result = dict(
                status="RETRY",
                scope="NODE",
                node_id=node,
                reason_code="RATE_LIMIT",
                retry_after_seconds=retry_after,
                retry_until=now + retry_after,
                trace_id=str(uuid5(NAMESPACE_URL, "node-throttle:" + key + ":" + str(now))),
            )
            cursor.execute(
                """INSERT INTO iot.mqtt_receipts(rejection_key,rejection_gateway_id,status,topic,payload)
                VALUES(%s,%s,'RETRY',%s,%s::jsonb) ON CONFLICT(rejection_key)
                DO UPDATE SET payload=EXCLUDED.payload,sent_at=NULL,generation=mqtt_receipts.generation+1""",
                (key, row[0], topic.removesuffix("/telemetry") + "/receipts", json.dumps(result)),
            )
            return result

    def pending_receipts(self, limit=20):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("invalid receipt batch limit")
        with self._transaction() as cursor:
            cursor.execute(
                """SELECT outbox_id::text,topic,payload,generation FROM iot.mqtt_receipts
                WHERE sent_at IS NULL ORDER BY created_at,outbox_id LIMIT %s""",
                (limit,),
            )
            return [
                dict(outbox_id=r[0], topic=r[1], payload=r[2], generation=r[3]) for r in cursor.fetchall()
            ]

    def mark_receipt_sent(self, outbox_id, generation):
        if type(generation) is not int or generation < 1:
            raise ValueError("invalid receipt generation")
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE iot.mqtt_receipts SET sent_at=now() "
                "WHERE outbox_id=%s AND generation=%s AND sent_at IS NULL",
                (outbox_id, generation),
            )
            return cursor.rowcount == 1


class FrozenMQTTBindingResolver:
    """Preserve accepted ownership; only non-MQTT observations use live metadata."""

    def __init__(self, connection_factory, fallback):
        self.store = PostgresMQTTStore(connection_factory)
        self.fallback = fallback

    def __call__(self, message):
        with self.store._transaction() as cursor:
            cursor.execute(
                "SELECT tags FROM iot.mqtt_bindings WHERE observation_key=%s", (observation_key(message),)
            )
            row = cursor.fetchone()
        if row is None:
            return self.fallback(message)
        try:
            return TelemetryTags(**row[0])
        except (TypeError, ValueError) as exc:
            raise MetadataResolutionError("invalid MQTT binding snapshot") from exc

    def metric_catalog_for(self, claimed):
        from .metric_catalog import restore_binding_snapshot

        with self.store._transaction() as cursor:
            cursor.execute(
                "SELECT metric_snapshot FROM iot.mqtt_bindings WHERE inbox_id=%s", (claimed.message_id,)
            )
            row = cursor.fetchone()
        # Only pre-catalog bindings retain their original legacy replay behavior.
        if row is None or "runtime_binding" not in row[0]:
            return None
        return restore_binding_snapshot(row[0]["runtime_binding"])
