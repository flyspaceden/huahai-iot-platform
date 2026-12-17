"""Approved, durable two-identity migration; never replaces a live password.

Delivery is a private signed maintenance package. Only a proof published on
the new identity's exclusive MQTT topic permits cutover. A Broker login probe
by this service is preparation, never device confirmation.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .mqtt_identity import ApprovedIdentity, MqttIdentityLifecycle, device_acls

SCHEMA = "HH-CREDENTIAL-MIGRATION-v1"
PROOF_SCHEMA = "HH-CREDENTIAL-PROOF-v1"
RESULT_SCHEMA = "HH-CREDENTIAL-RESULT-v1"


class MigrationError(ValueError):
    pass


def canonical(body, fields):
    return "\n".join(str(body[field]) for field in fields).encode("ascii")


PACKAGE_FIELDS = (
    "schema",
    "request_id",
    "node_id",
    "hardware_sha256",
    "control_epoch",
    "sequence",
    "previous_version",
    "previous_sha256",
    "username",
    "client_id",
    "credential_version",
    "credential_sha256",
    "deadline_ms",
    "challenge",
    "supersedes_request_id",
)
PROOF_FIELDS = (
    "schema",
    "request_id",
    "node_id",
    "hardware_sha256",
    "control_epoch",
    "sequence",
    "credential_version",
    "credential_sha256",
    "challenge",
    "boot_id",
    "observed_at_ms",
)
RESULT_FIELDS = ("schema", "request_id", "node_id", "credential_version", "challenge", "status")


def migration_topic(node, version, channel):
    if type(node) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", node):
        raise MigrationError("INVALID_NODE")
    if type(version) is not int or not 1 <= version <= 2**31 - 1 or channel not in ("proof", "result"):
        raise MigrationError("INVALID_MIGRATION_TOPIC")
    return f"huahai/identity/v1/devices/{node}/{version}/{channel}"


def migration_acls(node, version):
    return [
        {"acltype": "publishClientSend", "topic": migration_topic(node, version, "proof"), "allow": True},
        {"acltype": "subscribeLiteral", "topic": migration_topic(node, version, "result"), "allow": True},
        {"acltype": "publishClientReceive", "topic": migration_topic(node, version, "result"), "allow": True},
    ]


def _identity(data):
    return ApprovedIdentity(
        UUID(data["gateway_id"]),
        UUID(data["approval_id"]),
        data["node_id"],
        data["username"],
        data["client_id"],
        data["credential_version"],
        datetime.fromisoformat(data["expires_at"]),
        source_policy=data["source_policy"],
    )


def _as_first_approved(c, identity):
    """密码文件按批准时的到期时间核对。续期只改到期时间（迁移 146），核对时换回最初那个，其余照核。"""
    if not c.execute("SELECT to_regclass('iot.mqtt_credential_renewals') IS NOT NULL").fetchone()[0]:
        return identity
    first = c.execute(
        "SELECT old_expires_at FROM iot.mqtt_credential_renewals WHERE approval_id=%s AND gateway_id=%s "
        "ORDER BY created_at LIMIT 1",
        (identity.approval_id, identity.gateway_id),
    ).fetchone()
    if first is None:
        return identity
    # 核对用的是时间的文字写法，时区写法要和原来一致
    return replace(identity, expires_at=first[0].astimezone(identity.expires_at.tzinfo))


class CredentialMigration:
    def __init__(self, connect, broker, vault, *, control_enabled=True):
        self.connect, self.broker, self.vault = connect, broker, vault
        self.lifecycle = MqttIdentityLifecycle(connect, broker, control_enabled=control_enabled)
        self.control_enabled = control_enabled

    @contextmanager
    def locked(self, gateway):
        with self.connect() as c:
            c.execute("SELECT pg_advisory_lock(hashtextextended(%s,73211))", (str(gateway),))
            c.commit()
            try:
                yield c
            finally:
                c.rollback()
                c.execute("SELECT pg_advisory_unlock(hashtextextended(%s,73211))", (str(gateway),))
                c.commit()

    @staticmethod
    def get(c, request):
        with c.cursor(row_factory=dict_row) as cursor:
            return cursor.execute(
                "SELECT * FROM iot.mqtt_credential_migrations WHERE request_id=%s FOR UPDATE", (request,)
            ).fetchone()

    def stage(self, request, *, hardware_sha256, control_epoch):
        if (
            not re.fullmatch(r"[0-9a-f]{64}", hardware_sha256)
            or type(control_epoch) is not int
            or control_epoch < 1
        ):
            raise MigrationError("DEVICE_BINDING_REQUIRED")
        with self.connect() as c:
            gateway = c.execute(
                "SELECT gateway_id FROM iot.mqtt_admin_requests WHERE id=%s", (request,)
            ).fetchone()
        if not gateway:
            raise MigrationError("APPROVED_ROTATION_REQUIRED")
        with self.locked(gateway[0]) as c:
            with c.cursor(row_factory=dict_row) as cursor:
                q = cursor.execute(
                    "SELECT *,iot.mqtt_request_review_valid(id) AS review_valid "
                    "FROM iot.mqtt_admin_requests WHERE id=%s FOR UPDATE",
                    (request,),
                ).fetchone()
                old = cursor.execute(
                    "SELECT * FROM iot.mqtt_identities WHERE gateway_id=%s FOR UPDATE", (gateway[0],)
                ).fetchone()
            renewable = (
                old
                and old["expires_at"] <= datetime.now(UTC)
                and c.execute(
                    "SELECT 1 FROM iot.mqtt_admin_requests WHERE id=%s AND status='APPLIED' "
                    "AND action IN ('ENROLL','ROTATE')",
                    (old["approval_id"],),
                ).fetchone()
            )
            if (
                q["action"] != "ROTATE"
                or q["source_policy"] != "DEVICE"
                or not q["review_valid"]
                or q["status"] not in ("APPROVED", "APPLYING")
                or not old
                or old["source_policy"] != "DEVICE"
                or (old["status"] == "REVOKED" and not renewable)
                or old["sync_status"] != "SYNCED"
                or old["credential_version"] != q["expected_version"]
                or q["approved_expires_at"] <= datetime.now(UTC)
            ):
                raise MigrationError("APPROVED_ROTATION_REQUIRED")
            row = self.get(c, request)
            if row is None:
                username = "hh-" + gateway[0].hex + "-v" + str(q["expected_version"] + 1)
                desired = ApprovedIdentity(
                    gateway[0],
                    UUID(str(request)),
                    old["node_id"],
                    username,
                    username,
                    q["expected_version"] + 1,
                    q["approved_expires_at"],
                    source_policy="DEVICE",
                )
                desired.validate()
                credential = self.vault.get_or_create(desired)
                target = json.loads(json.dumps(asdict(desired), default=str))
                snapshot = {
                    key: old[key]
                    for key in (
                        "gateway_id",
                        "node_id",
                        "username",
                        "client_id",
                        "credential_version",
                        "approval_id",
                        "expires_at",
                        "source_policy",
                        "desired_hash",
                    )
                }
                snapshot = json.loads(json.dumps(snapshot, default=str))
                c.execute(
                    "INSERT INTO iot.mqtt_credential_migrations(request_id,gateway_id,node_id,old_identity,"
                    "target_identity,credential_sha256,hardware_sha256,control_epoch,challenge,deadline) "
                    "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        request,
                        gateway[0],
                        old["node_id"],
                        Jsonb(snapshot),
                        Jsonb(target),
                        hashlib.sha256(credential.value.encode()).hexdigest(),
                        hardware_sha256,
                        control_epoch,
                        secrets.token_hex(32),
                        min(q["approved_expires_at"], datetime.now(UTC) + timedelta(minutes=30)),
                    ),
                )
                row = self.get(c, request)
            if row["hardware_sha256"] != hardware_sha256 or row["control_epoch"] != control_epoch:
                raise MigrationError("DEVICE_BINDING_CHANGED")
            if row["phase"] != "PREPARING":
                c.commit()
                return {"request_id": str(request), "status": row["phase"]}
            if row["deadline"] <= datetime.now(UTC):
                raise MigrationError("MIGRATION_EXPIRED")
            c.execute(
                "UPDATE iot.mqtt_admin_requests SET status='APPLYING',version=version+1,"
                "apply_started_at=coalesce(apply_started_at,now()),last_error=NULL,"
                "next_attempt_at=now()+interval '30 seconds' WHERE id=%s",
                (request,),
            )
            c.commit()
            desired = _identity(row["target_identity"])
            credential = self.vault.get_or_create(desired)
            if hashlib.sha256(credential.value.encode()).hexdigest() != row["credential_sha256"]:
                raise MigrationError("CREDENTIAL_BINDING_CHANGED")
            if not self.lifecycle._eligible(c, desired):
                raise MigrationError("SOURCE_BINDING_CHANGED")
            # Only the NEW username is reconciled. The old client is untouched.
            self.lifecycle._broker_apply(
                desired,
                credential,
                True,
                extra_acls=migration_acls(desired.node_id, desired.credential_version),
            )
            if not self.lifecycle._eligible(c, desired) or row["deadline"] <= datetime.now(UTC):
                self.lifecycle._disable_owned(desired.gateway_id, desired.username, desired.client_id)
                c.execute(
                    "UPDATE iot.mqtt_credential_migrations SET phase='EXPIRED',"
                    "last_error='MIGRATION_BINDING_CHANGED',updated_at=clock_timestamp() WHERE request_id=%s",
                    (request,),
                )
                c.execute(
                    "UPDATE iot.mqtt_admin_requests SET status='FAILED',version=version+1,"
                    "last_error='DEVICE_MIGRATION_BINDING_CHANGED',next_attempt_at=NULL WHERE id=%s",
                    (request,),
                )
                c.commit()
                return {"request_id": str(request), "status": "EXPIRED"}
            role = "hh-device-" + desired.gateway_id.hex + "-v" + str(desired.credential_version)
            actual = self.broker.request("getRole", rolename=role)["data"]["role"]["acls"]
            expected = list(device_acls(desired.node_id, control_enabled=self.control_enabled))
            expected += migration_acls(desired.node_id, desired.credential_version)
            if {(a["acltype"], a["topic"], a["allow"]) for a in actual} != {
                (a["acltype"], a["topic"], a["allow"]) for a in expected
            }:
                raise MigrationError("MIGRATION_ACL_DRIFT")
            c.execute(
                "UPDATE iot.mqtt_credential_migrations SET phase='WAITING_DEVICE',"
                "updated_at=clock_timestamp() WHERE request_id=%s AND phase='PREPARING'",
                (request,),
            )
            c.commit()
            return {"request_id": str(request), "status": "WAITING_DEVICE"}

    def package(self, request, key, *, supersedes_request_id=None):
        """Private caller only; this return value MUST NOT enter logs/API/chat."""
        with self.connect() as c:
            row = self.get(c, request)
            if not row or row["phase"] != "WAITING_DEVICE" or row["deadline"] <= datetime.now(UTC):
                raise MigrationError("DELIVERY_UNAVAILABLE")
            old, target = row["old_identity"], row["target_identity"]
            if not self.lifecycle._eligible(c, _identity(target)):
                raise MigrationError("DELIVERY_BINDING_CHANGED")
            credential = self.vault.get_or_create(_identity(target))
            previous = self.vault.get_or_create(_as_first_approved(c, _identity(old)))
            body = dict(
                schema=SCHEMA,
                request_id=str(request),
                node_id=row["node_id"],
                hardware_sha256=row["hardware_sha256"],
                control_epoch=row["control_epoch"],
                sequence=target["credential_version"],
                previous_version=old["credential_version"],
                previous_sha256=hashlib.sha256(previous.value.encode()).hexdigest(),
                username=target["username"],
                client_id=target["client_id"],
                credential_version=target["credential_version"],
                credential_sha256=row["credential_sha256"],
                deadline_ms=int(row["deadline"].timestamp() * 1000),
                challenge=row["challenge"],
                password=credential.value,
                supersedes_request_id="",
            )
            prior = c.execute(
                "SELECT request_id FROM iot.mqtt_credential_migrations WHERE gateway_id=%s "
                "AND phase='EXPIRED' AND request_id<>%s AND hardware_sha256=%s AND control_epoch=%s "
                "AND (old_identity->>'credential_version')::int=%s "
                "AND (%s::uuid IS NULL OR request_id=%s::uuid) ORDER BY created_at DESC LIMIT 1",
                (
                    row["gateway_id"],
                    request,
                    row["hardware_sha256"],
                    row["control_epoch"],
                    old["credential_version"],
                    supersedes_request_id,
                    supersedes_request_id,
                ),
            ).fetchone()
            if supersedes_request_id is not None and prior is None:
                raise MigrationError("SUPERSEDING_BINDING_REQUIRED")
            if prior:
                body["supersedes_request_id"] = str(prior[0])
            body["signature"] = hmac.new(key, canonical(body, PACKAGE_FIELDS), hashlib.sha256).hexdigest()
            return body

    def reconcile(self, request):
        with self.connect() as c:
            initial = self.get(c, request)
        if not initial:
            return None
        with self.locked(initial["gateway_id"]) as c:
            row = self.get(c, request)
            desired = _identity(row["target_identity"])
            if row["phase"] in ("PREPARING", "WAITING_DEVICE"):
                if row["deadline"] > datetime.now(UTC):
                    return {"request_id": str(request), "status": row["phase"]}
                # A failed disable leaves this task retryable. Old identity is
                # never disabled or renewed by a timed-out migration.
                clients = self.broker.request("listClients", count=-1).get("data", {}).get("clients", [])
                names = [v if isinstance(v, str) else v.get("username") for v in clients]
                if desired.username in names:
                    self.lifecycle._disable_owned(desired.gateway_id, desired.username, desired.client_id)
                c.execute(
                    "UPDATE iot.mqtt_credential_migrations SET phase='EXPIRED',"
                    "updated_at=clock_timestamp() WHERE request_id=%s",
                    (request,),
                )
                c.execute(
                    "UPDATE iot.mqtt_admin_requests SET status='FAILED',version=version+1,"
                    "last_error='DEVICE_MIGRATION_EXPIRED',next_attempt_at=NULL WHERE id=%s",
                    (request,),
                )
                c.commit()
                return {"request_id": str(request), "status": "EXPIRED"}
            if row["phase"] == "DEVICE_CONFIRMED":
                if not self.lifecycle._eligible(c, desired):
                    self.lifecycle._disable_owned(desired.gateway_id, desired.username, desired.client_id)
                    c.execute(
                        "UPDATE iot.mqtt_credential_migrations SET phase='EXPIRED',"
                        "last_error='MIGRATION_BINDING_CHANGED',updated_at=clock_timestamp() "
                        "WHERE request_id=%s",
                        (request,),
                    )
                    c.execute(
                        "UPDATE iot.mqtt_admin_requests SET status='FAILED',version=version+1,"
                        "last_error='DEVICE_MIGRATION_BINDING_CHANGED',next_attempt_at=NULL "
                        "WHERE id=%s AND status='APPLYING'",
                        (request,),
                    )
                    c.commit()
                    return {"request_id": str(request), "status": "EXPIRED"}
                with c.cursor(row_factory=dict_row) as cursor:
                    current = cursor.execute(
                        "SELECT * FROM iot.mqtt_identities WHERE gateway_id=%s FOR UPDATE",
                        (desired.gateway_id,),
                    ).fetchone()
                old = row["old_identity"]
                if any(str(current[k]) != str(old[k]) for k in old):
                    raise MigrationError("IDENTITY_CHANGED")
                c.execute(
                    "UPDATE iot.mqtt_identities SET username=%s,client_id=%s,credential_version=%s,"
                    "approval_id=%s,expires_at=%s,desired_hash=%s,status='ACTIVE',sync_status='SYNCED',"
                    "synced_at=clock_timestamp(),last_sync_error=NULL WHERE gateway_id=%s",
                    (
                        desired.username,
                        desired.client_id,
                        desired.credential_version,
                        request,
                        desired.expires_at,
                        row["credential_sha256"],
                        desired.gateway_id,
                    ),
                )
                c.execute(
                    "UPDATE iot.mqtt_admin_requests SET status='APPLIED',version=version+1,"
                    "applied_at=now(),last_error=NULL,next_attempt_at=NULL WHERE id=%s",
                    (request,),
                )
                c.execute("SELECT iot.mqtt_finalize_device_admission(%s)", (request,))
                c.execute(
                    "UPDATE iot.mqtt_credential_migrations SET phase='COMMITTED',"
                    "updated_at=clock_timestamp() WHERE request_id=%s",
                    (request,),
                )
                c.commit()  # New ingress/admission durable BEFORE old retirement.
                row = self.get(c, request)
            if row["phase"] == "COMMITTED":
                current = c.execute(
                    "SELECT username,client_id,credential_version,approval_id,status,sync_status "
                    "FROM iot.mqtt_identities WHERE gateway_id=%s FOR UPDATE",
                    (desired.gateway_id,),
                ).fetchone()
                if current != (
                    desired.username,
                    desired.client_id,
                    desired.credential_version,
                    desired.approval_id,
                    "ACTIVE",
                    "SYNCED",
                ):
                    # A later revoke/expiry/new generation must not be rolled
                    # back. Retire this migration's old client regardless.
                    if not current or current[2] < desired.credential_version:
                        raise MigrationError("IDENTITY_CHANGED")
                    if current[0] != desired.username or current[4] == "REVOKED":
                        self.lifecycle._disable_owned(desired.gateway_id, desired.username, desired.client_id)
                old = row["old_identity"]
                self.lifecycle._disable_owned(desired.gateway_id, old["username"], old["client_id"])
                c.execute(
                    "UPDATE iot.mqtt_credential_migrations SET phase='COMPLETE',"
                    "updated_at=clock_timestamp() WHERE request_id=%s",
                    (request,),
                )
                c.commit()
                return {"request_id": str(request), "status": "COMPLETE"}
            return {"request_id": str(request), "status": row["phase"]}

    def process(self, request):
        with self.connect() as c:
            row = self.get(c, request)
            if row is None:
                profile = c.execute(
                    "SELECT service_rpc.credential_migration_profile(%s)", (request,)
                ).fetchone()[0]
                if not profile:
                    raise MigrationError("DEVICE_MIGRATION_UPGRADE_REQUIRED")
                c.commit()
        if row is None or row["phase"] == "PREPARING":
            if row is not None:
                if row["deadline"] <= datetime.now(UTC):
                    return self.reconcile(request)
                profile = {"hardware_sha256": row["hardware_sha256"], "control_epoch": row["control_epoch"]}
            return self.stage(
                request, hardware_sha256=profile["hardware_sha256"], control_epoch=profile["control_epoch"]
            )
        return self.reconcile(request)

    def process_on_connection(self, connection, request):
        @contextmanager
        def same_connection():
            yield connection

        return CredentialMigration(
            same_connection, self.broker, self.vault, control_enabled=self.control_enabled
        ).process(request)

    def sweep_one(self):
        with self.connect() as c:
            rows = c.execute(
                "SELECT request_id FROM iot.mqtt_credential_migrations WHERE "
                "(next_retry_at IS NULL OR next_retry_at<=clock_timestamp()) AND ("
                "phase IN ('DEVICE_CONFIRMED','COMMITTED') OR "
                "(phase IN ('PREPARING','WAITING_DEVICE') AND deadline<=clock_timestamp())) "
                "ORDER BY updated_at LIMIT 20"
            ).fetchall()
        for (request,) in rows:
            try:
                return self.reconcile(request)
            except Exception:
                # One poison task cannot starve other gateways or revocations.
                with self.connect() as c:
                    c.execute(
                        "UPDATE iot.mqtt_credential_migrations SET next_retry_at=clock_timestamp()+"
                        "interval '30 seconds',last_error='MIGRATION_RETRY',updated_at=clock_timestamp() "
                        "WHERE request_id=%s AND phase NOT IN ('COMPLETE','EXPIRED')",
                        (request,),
                    )
        return None


class CredentialProofHandler:
    """Dispatcher attestation, not Broker provisioning or admin approval."""

    def __init__(self, connect, key_vault, publisher):
        self.connect, self.key_vault, self.publisher = connect, key_vault, publisher

    def handle(self, topic, body):
        counters = {"control_epoch", "sequence", "credential_version", "observed_at_ms"}
        if type(body) is not dict or any(type(body.get(f)) is not str for f in set(PROOF_FIELDS) - counters):
            raise MigrationError("INVALID_DEVICE_PROOF")
        try:
            if type(body.get("request_id")) is not str:
                raise ValueError
            UUID(body["request_id"])
        except (ValueError, TypeError, AttributeError):
            raise MigrationError("INVALID_DEVICE_PROOF") from None
        if (
            set(body) != set(PROOF_FIELDS) | {"signature"}
            or body.get("schema") != PROOF_SCHEMA
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", str(body.get("boot_id", "")))
            or any(
                type(body.get(f)) is not int
                for f in ("control_epoch", "sequence", "credential_version", "observed_at_ms")
            )
        ):
            raise MigrationError("INVALID_DEVICE_PROOF")
        if topic != migration_topic(body["node_id"], body["credential_version"], "proof"):
            raise MigrationError("WRONG_DEVICE_PROOF_TOPIC")
        with self.connect() as c:
            row_data = c.execute(
                "SELECT iot.mqtt_credential_proof_candidate(%s)", (body["request_id"],)
            ).fetchone()[0]
            if not row_data:
                raise MigrationError("DEVICE_PROOF_NOT_AUTHORIZED")
            for field in (
                "request_id",
                "node_id",
                "hardware_sha256",
                "control_epoch",
                "challenge",
                "credential_version",
                "credential_sha256",
                "sequence",
            ):
                if body[field] != row_data[field]:
                    raise MigrationError("DEVICE_PROOF_BINDING_MISMATCH")
            key = self.key_vault.get_control_key(body["node_id"])
            signature = hmac.new(key, canonical(body, PROOF_FIELDS), hashlib.sha256).hexdigest()
            if type(body["signature"]) is not str or not hmac.compare_digest(signature, body["signature"]):
                raise MigrationError("DEVICE_PROOF_SIGNATURE_INVALID")
            # First proof is time bounded; accepted/completed proofs can be
            # replayed to recover a lost application result after reboot.
            if (
                row_data["phase"] == "WAITING_DEVICE"
                and abs(int(datetime.now(UTC).timestamp() * 1000) - body["observed_at_ms"]) > 120000
            ):
                raise MigrationError("DEVICE_PROOF_STALE")
            phase = c.execute(
                "SELECT iot.mqtt_record_credential_proof(%s,%s)",
                (body["request_id"], hashlib.sha256(canonical(body, PROOF_FIELDS)).hexdigest()),
            ).fetchone()[0]
            c.commit()
        if phase not in ("DEVICE_CONFIRMED", "COMMITTED", "COMPLETE"):
            raise MigrationError("DEVICE_PROOF_NOT_AUTHORIZED")
        result = dict(
            schema=RESULT_SCHEMA,
            request_id=body["request_id"],
            node_id=body["node_id"],
            credential_version=body["credential_version"],
            challenge=body["challenge"],
            status="COMMITTED" if phase in ("COMMITTED", "COMPLETE") else phase,
        )
        result["signature"] = hmac.new(key, canonical(result, RESULT_FIELDS), hashlib.sha256).hexdigest()
        self.publisher.publish(
            migration_topic(body["node_id"], body["credential_version"], "result"),
            json.dumps(result).encode(),
            qos=1,
            retain=False,
        )
        return phase
