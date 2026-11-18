"""Durable channel inbox and version-frozen TD writes. No automatic migration."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

from .database import TDengineRestWriter, TDengineWriteError, _sql_literal
from .metric_catalog import MetricCatalogError
from .mqtt_admission import AdmissionRejected, AdmissionSnapshot, resolve_source
from .mqtt_storage import MQTTStoreRejected, PostgresMQTTStore
from .mqtt_v2 import HISTORY_WINDOW_MS, parse_v2, resolve_sample
from .sensor_configuration import ConfigurationError, GatewayConfiguration

_COLLECTION_ARGUMENT_TYPES = "2950 20 20 25 25 25 20 1184 23"  # PostgreSQL 内建类型 OID。
_COLLECTION_KEYS = (
    "managed",
    "resolution_state",
    "reason_code",
    "organization_id",
    "technical_station_id",
    "node_id",
    "business_station_id",
    "unit_id",
    "physical_asset_id",
    "deployment_period_id",
    "deployment_version",
    "installation_period_id",
    "installation_version",
    "channel_instance_id",
    "effective_from",
    "effective_until",
    "is_current",
    "control_generation",
    "attribution_revision",
)
_COLLECTION_PLAN_KEYS = (
    "basis",
    "assignment_basis",
    "target_id",
    "target_registered_at",
    "technical_asset_id",
    "point_id",
    "channel_id",
    "binding_revision",
    "metric_code",
    "config_revision",
    "config_hash",
    "config_target",
    "control_eligible",
)
_CONFIG_TARGET_KEYS = {
    "target_id",
    "gateway_id",
    "technical_asset_id",
    "physical_asset_id",
    "config_revision",
    "config_hash",
    "point_id",
    "recorded_at",
    "channel_instance_ids",
}


def _collection_instant(value):
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        raise ValueError()
    return instant


def _planned_collection(value, *, gateway, sample, frozen, config_hash, observed):
    """计划仅证明本条读数的业务目标；不能补造实装期或控制资格。"""
    if (
        value["reason_code"] != "COLLECTION_TARGET_PLAN_PROVEN"
        or value["assignment_basis"]
        not in {
            "REGISTERED_PLAN",
            "LEGACY_CONFIRMED",
            "EXPLICIT_POINT_BINDING",
            "ACTUAL_DEPLOYMENT",
        }
        or value["control_eligible"] is not False
        or value["technical_asset_id"] != frozen["asset_id"]
        or value["point_id"] != frozen["point_id"]
        or value["channel_id"] != sample.channel_id
        or not isinstance(config_hash, str)
        or len(config_hash) != 64
        or any(char not in "0123456789abcdef" for char in config_hash)
        or value["config_hash"] != config_hash
        or _collection_instant(value["target_registered_at"]) > observed
    ):
        raise ValueError()
    for key in ("target_id", "point_id"):
        UUID(value[key])
    for key, expected in (
        ("binding_revision", sample.binding_revision),
        ("metric_code", sample.metric_code),
        ("config_revision", sample.config_revision),
    ):
        if type(value[key]) is not int or value[key] < 1 or value[key] != expected:
            raise ValueError()
    for key in ("control_generation", "attribution_revision"):
        if type(value[key]) is not int or value[key] < 0:
            raise ValueError()
    for kind in ("deployment", "installation"):
        identifier, version = value[kind + "_period_id"], value[kind + "_version"]
        if identifier is None and version is None:
            continue
        UUID(identifier)
        if type(version) is not int or version < 1:
            raise ValueError()
    if (value["assignment_basis"] == "ACTUAL_DEPLOYMENT") != (value["deployment_period_id"] is not None):
        raise ValueError()
    if value["deployment_period_id"] is not None and value["installation_period_id"] is not None:
        raise ValueError()  # 两类实际期间俱全必须走原ACTUAL分支，不能借计划降低验证要求。
    target = value["config_target"]
    if target is None:
        # RPC另一个已存在分支：实物探头已有安装期，盒子仍使用计划目标。
        if value["installation_period_id"] is None or value["assignment_basis"] == "ACTUAL_DEPLOYMENT":
            raise ValueError()
        return
    if not isinstance(target, dict) or set(target) != _CONFIG_TARGET_KEYS:
        raise ValueError()
    if (
        str(target["gateway_id"]) != str(gateway)
        or any(
            target[key] != value[key]
            for key in (
                "target_id",
                "technical_asset_id",
                "physical_asset_id",
                "config_revision",
                "config_hash",
                "point_id",
            )
        )
        or type(target["config_revision"]) is not int
        or _collection_instant(target["recorded_at"]) > observed
        or _collection_instant(target["recorded_at"]) < _collection_instant(value["target_registered_at"])
        or not isinstance(target["channel_instance_ids"], list)
        or not target["channel_instance_ids"]
        or len(set(target["channel_instance_ids"])) != len(target["channel_instance_ids"])
        or value["channel_instance_id"] not in target["channel_instance_ids"]
    ):
        raise ValueError()
    UUID(target["gateway_id"])
    for identifier in target["channel_instance_ids"]:
        UUID(identifier)


def collection_provenance(cursor, *, gateway, station, packet, frozen, config_hash):
    """技术准入已经通过；业务归属只另附证据，不改原技术标签或资格。"""
    # 未安装 farm 扩展的旧采集角色不需要该 schema 的 USAGE，先只查公开系统目录。
    cursor.execute(
        "SELECT (SELECT p.oid FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n "
        "ON n.oid=p.pronamespace WHERE n.nspname='farm' AND p.proname='resolve_collection_source' "
        "AND p.proargtypes=%s::oidvector),(SELECT c.oid FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname='farm' AND c.relname='collection_resources')",
        (_COLLECTION_ARGUMENT_TYPES,),
    )
    available, resources = cursor.fetchone()
    if not available:
        if resources:
            raise MQTTStoreRejected("COLLECTION_RESOLVER_UNAVAILABLE")
        return None
    sample = packet.envelope.payload
    observed = datetime.fromtimestamp(sample.observed_at_ms / 1000, UTC)
    cursor.execute(
        "SELECT farm.resolve_collection_source(%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            gateway,
            sample.config_epoch,
            sample.config_revision,
            config_hash,
            frozen["asset_id"],
            sample.channel_id,
            sample.binding_revision,
            observed,
            sample.metric_code,
        ),
    )
    value = cursor.fetchone()[0]
    if not isinstance(value, dict) or type(value.get("managed")) is not bool:
        raise MQTTStoreRejected("COLLECTION_PROVENANCE_INVALID")
    if not value["managed"]:
        return None
    try:
        if (
            value["resolution_state"] not in {"RESOLVED", "UNPROVEN", "CONFLICT"}
            or str(value["technical_station_id"]) != str(station)
            or value["node_id"] != sample.node_id
            or type(value["is_current"]) is not bool
            or any(key in value for key in ("quality", "source_type", "calibration_state"))
            or "control_eligible" in value
            and value["control_eligible"] is not False
        ):
            raise ValueError()
        UUID(value["organization_id"])
        if value["resolution_state"] == "RESOLVED":
            for key in (
                "business_station_id",
                "unit_id",
                "physical_asset_id",
                "channel_instance_id",
            ):
                UUID(value[key])
            if value.get("basis") == "REGISTERED_PLAN":
                _planned_collection(
                    value,
                    gateway=gateway,
                    sample=sample,
                    frozen=frozen,
                    config_hash=config_hash,
                    observed=observed,
                )
            else:
                if value.get("basis") not in {None, "ACTUAL_DEPLOYMENT"} or "control_eligible" in value:
                    raise ValueError()
                for key in ("deployment_period_id", "installation_period_id"):
                    UUID(value[key])
                for key in (
                    "deployment_version",
                    "installation_version",
                    "control_generation",
                    "attribution_revision",
                ):
                    if type(value[key]) is not int or value[key] < 1:
                        raise ValueError()
            start = datetime.fromisoformat(value["effective_from"].replace("Z", "+00:00"))
            end = (
                datetime.fromisoformat(value["effective_until"].replace("Z", "+00:00"))
                if value["effective_until"] is not None
                else None
            )
            if (
                start.tzinfo is None
                or start > observed
                or (end is not None and (end.tzinfo is None or observed >= end))
            ):
                raise ValueError()
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise MQTTStoreRejected("COLLECTION_PROVENANCE_INVALID") from error
    keys = _COLLECTION_KEYS
    if value["resolution_state"] == "RESOLVED" and value.get("basis") == "REGISTERED_PLAN":
        keys += _COLLECTION_PLAN_KEYS
    elif "control_eligible" in value:
        keys += ("control_eligible",)
    return {key: value[key] for key in keys if key in value}


def metric_admitted_for_frozen_sample(metric, *, source, metric_code, frozen):
    """Keep unverified field EC visible without declaring its protocol active.

    This is a narrow pilot for the already registered water EC code.  A
    published immutable device template and authenticated DEVICE identity
    still gate ingress; raw decoding always forces SUSPECT/UNVERIFIED and
    disables control. Other pending protocol metrics remain unavailable.
    """
    if metric is None or len(metric) not in (3, 4) or metric[0] != frozen["unit"]:
        return False
    _, registry_status, station_truth = metric[:3]
    if registry_status == "ACTIVE":
        return True
    if registry_status == "TEST_ONLY" and source == "TEST_GENERATOR":
        return True
    return (
        registry_status == "PENDING_CONFIRMATION"
        and source == "DEVICE"
        and station_truth == "FIELD_UNVERIFIED"
        and metric_code == 41204
        and frozen["quality"] == "SUSPECT"
        and frozen["calibration_state"] == "UNVERIFIED"
        and frozen["control_eligible"] is False
    )


class ChannelMQTTStore(PostgresMQTTStore):
    def __init__(
        self, factory, *, authorize_offer, allow_device=False, allow_test=True, metric_catalog_loader=None
    ):
        super().__init__(factory, allow_device=allow_device, allow_test=allow_test,
                         metric_catalog_loader=metric_catalog_loader)
        if not callable(authorize_offer):
            raise ValueError("trusted offered-configuration validator required")
        self.authorize_offer = authorize_offer

    def _source(self, cursor, node):
        cursor.execute(
            """SELECT i.source_policy,i.node_id,g.node_id,i.status,i.sync_status,
          i.expires_at,g.auth_status,s.status,o.status,s.data_truth,s.source_type,
          s.field_telemetry_verified,o.data_truth,i.credential_version,i.gateway_id::text,s.station_id::text
          FROM iot.mqtt_identities i JOIN iot.gateways g USING(gateway_id)
          JOIN iot.stations s USING(station_id) JOIN iot.organizations o USING(organization_id)
          WHERE i.node_id=%s FOR SHARE OF i,g,s,o""",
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
            cursor.execute(
                """SELECT a.request_id,a.approved_at,a.revoked_at,a.credential_version
              FROM iot.mqtt_device_admissions a JOIN iot.mqtt_identities i USING(gateway_id)
              JOIN iot.gateways g ON g.gateway_id=i.gateway_id
              JOIN iot.stations s ON s.station_id=g.station_id
              WHERE i.node_id=%s AND a.node_id=i.node_id AND a.request_id=i.approval_id
                AND a.credential_version=i.credential_version AND a.station_id=g.station_id
                AND a.organization_id=s.organization_id AND a.expires_at=i.expires_at FOR SHARE OF a""",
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
            return row[14], row[15], resolve_source(snapshot, node_id=node, now=datetime.now(UTC)).value
        except AdmissionRejected as error:
            raise MQTTStoreRejected("SOURCE_ADMISSION_DENIED") from error

    @staticmethod
    def _channel_calibration(cursor, gateway, frozen, attribution):
        if attribution and attribution.get("resolution_state") == "RESOLVED" and frozen.get("channel_id"):
            cursor.execute("SELECT to_regclass('iot.channel_calibrations')")
            if cursor.fetchone()[0]:
                observed = datetime.fromtimestamp(frozen["observed_at_ms"] / 1000, UTC)
                cursor.execute(
                    """SELECT calibration_id::text,version,outcome,performed_at,due_at,
                    binding=(iot.channel_calibration_binding(%s::jsonb)||jsonb_build_object('binding_revision',%s::bigint)) AND metric_code=%s AS matches
                    FROM iot.channel_calibrations WHERE gateway_id=%s AND channel_id=%s AND created_at<=%s
                    ORDER BY version DESC LIMIT 1""",
                    (json.dumps(attribution), frozen.get("binding_revision"), frozen["metric_code"], gateway, frozen["channel_id"], observed),
                )
                latest = cursor.fetchone()
                if latest is not None:
                    if latest[2] == "PASS" and latest[3] <= observed and (latest[4] is None or latest[4] > observed) and latest[5]:
                        return {"state": "VERIFIED", "id": latest[0], "version": "通道校准第" + str(latest[1]) + "版"}
                    if latest[5] and latest[3] <= observed and latest[2] == "FAIL":
                        return {"state": "REJECTED"}
                    return None
        # 标定审批记录必须指向实际通道及安装位置；型号、地址或同指标不能代替实物证明。
        fields = ("channel_instance_id", "deployment_period_id", "installation_period_id")
        if (
            not attribution
            or attribution["resolution_state"] != "RESOLVED"
            or attribution.get("basis") == "REGISTERED_PLAN"
            or not all(attribution.get(field) for field in fields)
        ):
            return None
        cursor.execute("SELECT to_regclass('iot.sensor_calibration_evidence')")
        if not cursor.fetchone()[0]:
            return None
        observed = datetime.fromtimestamp(frozen["observed_at_ms"] / 1000, UTC)
        cursor.execute(
            """SELECT c.calibration_id::text,c.version_label FROM iot.sensor_calibrations c
            JOIN iot.sensors s USING(sensor_id)
            JOIN iot.sensor_calibration_evidence e ON e.request_id=c.change_request_id
              AND e.sha256=c.evidence_hash AND e.binding=c.parameters->'v2_binding'
            WHERE s.gateway_id=%s AND s.metric_code=%s
              AND c.calibration_purpose='SENSOR_MEASUREMENT' AND c.quality_status='VERIFIED'
              AND c.source_type IN ('LAB','MANUAL') AND c.change_request_id IS NOT NULL
              AND c.revoked_at IS NULL AND c.created_at<=%s AND c.valid_from<=%s AND c.due_at>%s
              AND c.parameters->'v2_binding'=%s::jsonb
            LIMIT 2 FOR SHARE OF s,c""",
            (gateway, frozen["metric_code"], observed, observed, observed,
             json.dumps({field: attribution[field] for field in fields})),
        )
        rows = cursor.fetchall()
        if len(rows) == 1:
            return {"state": "VERIFIED", "id": rows[0][0], "version": rows[0][1]}
        return {"state": "CONFLICT"} if rows else None

    def accept_raw(self, topic, raw):
        packet = parse_v2(topic, raw)
        sample = packet.envelope.payload
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mqtt-node:" + sample.node_id,)
            )
            gateway, station, source = self._source(cursor, sample.node_id)
            # A revoked credential never succeeds by replaying an old message.
            cursor.execute(
                "SELECT event_id::text,payload_hash,state,frozen->>'archive_reason' FROM iot.channel_ingest "
                "WHERE gateway_id=%s AND message_id=%s",
                (gateway, packet.envelope.message_id),
            )
            existing = cursor.fetchone()
            if existing:
                if existing[1] != packet.payload_hash:
                    raise MQTTStoreRejected("MESSAGE_ID_CONFLICT")
                if existing[2] == "DEAD" and existing[3] == "OFFLINE_WINDOW_EXPIRED":
                    return self._channel_receipt(
                        cursor, existing[0], sample.node_id, packet.envelope.message_id,
                        "ARCHIVED", observed_at_ms=sample.observed_at_ms,
                    )
                return self._channel_receipt(
                    cursor, existing[0], sample.node_id, packet.envelope.message_id,
                    "STORED" if existing[2] == "STORED" else "QUEUED",
                )
            cursor.execute(
                "SELECT 1 FROM iot.mqtt_received WHERE gateway_id=%s AND message_id=%s",
                (gateway, packet.envelope.message_id),
            )
            if cursor.fetchone():
                raise MQTTStoreRejected("MESSAGE_ID_CONFLICT")
            cursor.execute(
                "SELECT canonical_payload,payload_hash,station_id::text,node_id "
                "FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=%s",
                (gateway, sample.config_revision),
            )
            version = cursor.fetchone()
            if version is None or version[2] != station or version[3] != sample.node_id:
                raise MQTTStoreRejected("V2_CONFIGURATION_UNKNOWN")
            if (
                self.authorize_offer(cursor, gateway, sample.config_epoch, sample.config_revision, version[1])
                is not True
            ):
                raise MQTTStoreRejected("V2_CONFIGURATION_NOT_OFFERED")
            body = json.loads(version[0])
            body.pop("schema")
            body.pop("revision")
            catalog = self._catalog(cursor)
            now_ms = int(datetime.now(UTC).timestamp() * 1000)
            archived = sample.observed_at_ms < now_ms - HISTORY_WINDOW_MS
            try:
                frozen = resolve_sample(
                    packet,
                    GatewayConfiguration.model_validate(body, context={"metric_catalog": catalog,
                                                                      "catalog_archive": True}),
                    now_ms=now_ms,
                    history_window_ms=None,
                    metric_catalog=catalog,
                    preserve_invalid=True,
                )
                binding = catalog.require_binding(sample.metric_code, source_type=source)
            except ConfigurationError as error:
                raise MQTTStoreRejected(error.reason_code) from error
            except (MetricCatalogError, ValueError) as error:
                raise MQTTStoreRejected(getattr(error, "reason_code", "V2_METRIC_UNAVAILABLE")) from error
            # Registry availability and units remain server decisions. Station
            # category describes the business, not which sensors it can collect.
            cursor.execute(
                """SELECT d.unit,d.registry_status,s.data_truth,d.current_version_id::text
              FROM iot.metric_definitions d
              JOIN iot.stations s ON s.station_id=%s
              WHERE d.code=%s
              FOR SHARE OF d""",
                (station, sample.metric_code),
            )
            metric = cursor.fetchone()
            if (self._metric_catalog_loader is not None and metric and len(metric) == 4
                    and metric[3] != binding.version_id):
                raise MetricCatalogError("V2_METRIC_CATALOG_CHANGED")
            if not metric_admitted_for_frozen_sample(
                metric, source=source, metric_code=sample.metric_code, frozen=frozen
            ):
                raise MQTTStoreRejected("V2_METRIC_UNAVAILABLE")
            frozen.update(
                gateway_id=gateway,
                station_id=station,
                node_id=sample.node_id,
                source_type=source,
                raw_frame_hex=sample.raw_frame_hex,
                message_id=packet.envelope.message_id,
            )
            if archived:
                # 只归档已验身份、配置与原始帧的过期证据，跳过实时与时序入库。
                frozen["archive_reason"] = "OFFLINE_WINDOW_EXPIRED"
            else:
                attribution = collection_provenance(
                    cursor, gateway=gateway, station=station, packet=packet, frozen=frozen, config_hash=version[1]
                )
                if attribution is not None:
                    frozen["collection_provenance"] = attribution
                if source == "DEVICE" and metric[1] == "ACTIVE" and frozen["quality"] != "BAD":
                    # 自动检查只证明报文、换算和物理范围可用，保留人工校准的独立来源。
                    if attribution is None or attribution.get("resolution_state") == "RESOLVED":
                        frozen.update(quality="GOOD", calibration_state="AUTO_CHECKED")
                    calibration = self._channel_calibration(cursor, gateway, frozen, attribution)
                    if calibration is not None:
                        if calibration["state"] == "VERIFIED":
                            frozen.update(quality="GOOD", calibration_state="VERIFIED",
                                          calibration_id=calibration["id"], calibration_version=calibration["version"])
                        else:
                            frozen.update(quality="SUSPECT", calibration_state=calibration["state"])
            stream = hashlib.sha256(
                f"{gateway}:{sample.channel_id}:{sample.binding_revision}".encode()
            ).hexdigest()
            if archived:
                stream = hashlib.sha256(("offline-archive:" + stream).encode()).hexdigest()
            cursor.execute(
                """INSERT INTO iot.channel_stream_clock(stream_key,last_storage_ts_ms) VALUES(%s,%s)
              ON CONFLICT(stream_key) DO UPDATE SET last_storage_ts_ms=
              greatest(iot.channel_stream_clock.last_storage_ts_ms+1,EXCLUDED.last_storage_ts_ms)
              RETURNING last_storage_ts_ms""",
                (stream, sample.observed_at_ms),
            )
            storage_ts = cursor.fetchone()[0]
            cursor.execute(
                """INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,
              canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state)
              VALUES(%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s) RETURNING event_id::text""",
                (
                    gateway,
                    station,
                    packet.envelope.message_id,
                    packet.payload_hash,
                    packet.canonical,
                    json.dumps(frozen),
                    stream,
                    storage_ts,
                    sample.observed_at_ms,
                    "DEAD" if archived else "QUEUED",
                ),
            )
            return self._channel_receipt(
                cursor, cursor.fetchone()[0], sample.node_id, packet.envelope.message_id,
                "ARCHIVED" if archived else "QUEUED", observed_at_ms=sample.observed_at_ms if archived else None,
            )

    @staticmethod
    def _channel_receipt(cursor, event_id, node, message_id, status, *, observed_at_ms=None):
        payload = {"message_id": message_id, "status": status, "trace_id": event_id}
        if status == "ARCHIVED":
            payload.update(reason_code="OFFLINE_WINDOW_EXPIRED", observed_at_ms=observed_at_ms)
        cursor.execute(
            """INSERT INTO iot.channel_receipts(event_id,topic,payload) VALUES(%s,%s,%s::jsonb)
          ON CONFLICT(event_id) DO UPDATE SET payload=EXCLUDED.payload,sent_at=NULL,
          generation=iot.channel_receipts.generation+1""",
            (event_id, f"huahai/v1/devices/{node}/receipts", json.dumps(payload)),
        )
        return payload

    def pending_receipts(self, limit=20):
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT outbox_id::text,topic,payload,generation FROM iot.channel_receipts "
                "WHERE sent_at IS NULL ORDER BY outbox_id LIMIT %s",
                (min(100, limit),),
            )
            return [
                dict(zip(("outbox_id", "topic", "payload", "generation"), row, strict=True))
                for row in cursor.fetchall()
            ]

    def mark_receipt_sent(self, outbox_id, generation):
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE iot.channel_receipts SET sent_at=now() WHERE outbox_id=%s AND generation=%s",
                (outbox_id, generation),
            )

    def claim(self):
        with self._transaction() as cursor:
            cursor.execute("""WITH candidate AS (SELECT event_id FROM iot.channel_ingest
              WHERE state IN ('QUEUED','RETRY','PROCESSING') AND (lease_until IS NULL OR lease_until<now())
              ORDER BY received_at FOR UPDATE SKIP LOCKED LIMIT 1)
              UPDATE iot.channel_ingest SET state='PROCESSING',attempts=attempts+1,
              lease_until=now()+interval '60 seconds' WHERE event_id IN (SELECT event_id FROM candidate)
              RETURNING event_id::text,frozen,stream_key,storage_ts_ms,attempts""")
            row = cursor.fetchone()
            return (
                dict(zip(("event_id", "frozen", "stream_key", "storage_ts_ms", "attempt"), row, strict=True))
                if row
                else None
            )

    def complete(self, job, *, stored):
        with self._transaction() as cursor:
            cursor.execute(
                """UPDATE iot.channel_ingest SET state=%s,
              stored_at=CASE WHEN %s THEN now() ELSE NULL END,
              lease_until=CASE WHEN %s THEN NULL ELSE now()+interval '30 seconds' END
              WHERE event_id=%s AND state='PROCESSING' AND attempts=%s AND lease_until>now()
              RETURNING event_id::text""",
                ("STORED" if stored else "RETRY", stored, stored, job["event_id"], job["attempt"]),
            )
            if not cursor.fetchone():
                raise RuntimeError("V2_WORKER_LEASE_LOST")
            if stored:
                sample = job["frozen"]
                self._channel_receipt(
                    cursor, job["event_id"], sample["node_id"], sample["message_id"], "STORED"
                )


class ChannelTDWriter(TDengineRestWriter):
    def write_channel(self, job):
        data = job["frozen"]
        child = "c_" + job["stream_key"][:48]
        if not re_full_hash(job["stream_key"]) or type(job["storage_ts_ms"]) is not int:
            raise ValueError("invalid persisted stream identity")
        tags = [
            data["channel_id"],
            data["binding_revision"],
            data["station_id"],
            data["gateway_id"],
            data["asset_id"],
            data["point_id"],
        ]
        values = [
            job["storage_ts_ms"],
            data["observed_at_ms"],
            data["value"],
            data["message_id"],
            data["node_id"],
            data["metric_code"],
            data["source_type"],
            data["quality"],
            data["config_epoch"],
            data["config_revision"],
            data["raw_frame_hex"],
            data["unit"],
        ]

        def literal(value):
            return _sql_literal(value) if isinstance(value, str) else str(value)

        statement = (
            f"INSERT INTO `{child}` USING `telemetry_channels` TAGS ("
            + ",".join(map(literal, tags))
            + ") VALUES ("
            + ",".join(map(literal, values))
            + ")"
        )
        response = self._transport.post(
            self._url,
            statement.encode(),
            headers={"Content-Type": "text/plain; charset=utf-8"},
            auth=self._auth,
            timeout=self._timeout,
        )
        try:
            accepted = 200 <= response.status_code < 300 and json.loads(response.body).get("code") == 0
        except (ValueError, AttributeError):
            accepted = False
        if not accepted:
            raise TDengineWriteError("v2 channel insert unconfirmed", retryable=True)


def re_full_hash(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def process_channel_once(store, writer):
    job = store.claim()
    if job is None:
        return False
    try:
        writer.write_channel(job)
    except Exception:
        store.complete(job, stored=False)
        raise
    store.complete(job, stored=True)
    return True
