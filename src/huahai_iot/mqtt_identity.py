"""Operator-approved MQTT identity reconciliation. Never logs broker/password payloads.

The caller must obtain an approval before constructing desired state. This module
does not expose an API or mint approvals. DEVICE needs persisted review. Crashes leave
PG non-SYNCED; rerunning the same approved generation repairs the broker.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import ssl
import threading
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4


class IdentitySyncError(RuntimeError):
    """Sanitized failure; callers must not log the underlying broker response."""


@dataclass(frozen=True)
class ApprovedIdentity:
    gateway_id: UUID
    approval_id: UUID
    node_id: str
    username: str
    client_id: str
    credential_version: int
    expires_at: datetime
    active: bool = True
    source_policy: str = "TEST_ONLY"

    def validate(self):
        if self.source_policy not in ("TEST_ONLY", "DEVICE"):
            raise ValueError("Invalid source policy")
        if not isinstance(self.gateway_id, UUID) or not isinstance(self.approval_id, UUID):
            raise ValueError("UUID identities required")
        for value in (self.node_id, self.username, self.client_id):
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
                raise ValueError("Invalid MQTT identity")
        if type(self.credential_version) is not int or self.credential_version < 1:
            raise ValueError("Invalid credential generation")
        if self.expires_at.tzinfo is None or type(self.active) is not bool:
            raise ValueError("Timezone-aware expiry and boolean desired state required")


@dataclass(frozen=True)
class Credential:
    # Generated locally, not a user-selected short password. Entropy is supplied
    # by the CSPRNG rather than inferred from a password length check.
    value: str = field(repr=False)

    @classmethod
    def generate(cls):
        return cls(secrets.token_urlsafe(32))


def device_acls(node, *, control_enabled=False):
    if type(control_enabled) is not bool:
        raise ValueError("control_enabled must be boolean")
    root = f"huahai/v1/devices/{node}"
    result = [
        {"acltype": "publishClientSend", "topic": root + "/telemetry", "allow": True},
        {"acltype": "publishClientSend", "topic": root + "/status", "allow": True},
        {"acltype": "subscribeLiteral", "topic": root + "/receipts", "allow": True},
        {"acltype": "publishClientReceive", "topic": root + "/receipts", "allow": True},
    ]
    if control_enabled:
        from .config_dispatch import control_acls

        result.extend(control_acls(node))
    return result


def broker_has_client(broker, username):
    """账号在不在；回包不完整就报错，不能把“没问到”当成“没有”。"""
    clients = broker.request("listClients", count=-1)["data"]["clients"]
    return any((c if isinstance(c, str) else c["username"]) == username for c in clients)


class MqttIdentityLifecycle:
    _ELIGIBLE = """SELECT 1 FROM iot.gateways g
        JOIN iot.stations s ON s.station_id=g.station_id
        JOIN iot.organizations o ON o.organization_id=s.organization_id
        WHERE g.gateway_id=%s AND g.node_id=%s AND g.auth_status='ACTIVE'
        AND s.status='ACTIVE' AND o.status='ACTIVE' AND s.data_truth='TEST_ONLY'
        AND s.source_type='TEST_GENERATOR' AND NOT s.field_telemetry_verified"""

    def __init__(self, connect, broker, *, control_enabled=False):
        if type(control_enabled) is not bool:
            raise ValueError("control_enabled must be boolean")
        self.connect, self.broker = connect, broker
        self.control_enabled = control_enabled

    def _eligible(self, connection, desired):
        if desired.source_policy == "TEST_ONLY":
            return connection.execute(self._ELIGIBLE, (desired.gateway_id, desired.node_id)).fetchone()
        return connection.execute(
            """SELECT 1 FROM iot.mqtt_admin_requests q
            JOIN iot.gateways g ON g.gateway_id=q.gateway_id
            JOIN iot.stations s ON s.station_id=g.station_id
            JOIN iot.organizations o ON o.organization_id=s.organization_id
            WHERE q.id=%s AND q.gateway_id=%s AND g.node_id=%s
              AND q.station_id=g.station_id AND q.source_policy='DEVICE'
              AND q.status='APPLYING' AND q.action IN ('ENROLL','ROTATE')
              AND q.expected_version+1=%s AND q.approved_expires_at=%s
              AND iot.mqtt_request_review_valid(q.id)
              AND q.reviewed_at<=clock_timestamp() AND q.approved_expires_at>clock_timestamp()
              AND g.auth_status='ACTIVE' AND s.status='ACTIVE' AND o.status='ACTIVE'
              AND s.source_type='DEVICE' AND o.data_truth IN ('FIELD_UNVERIFIED','FIELD_VERIFIED')
              AND ((s.data_truth='FIELD_UNVERIFIED' AND NOT s.field_telemetry_verified)
                OR (s.data_truth='FIELD_VERIFIED' AND s.field_telemetry_verified))""",
            (
                desired.approval_id,
                desired.gateway_id,
                desired.node_id,
                desired.credential_version,
                desired.expires_at,
            ),
        ).fetchone()

    def apply(self, desired: ApprovedIdentity, credential: Credential | None = None):
        desired.validate()
        active = desired.active and desired.expires_at > datetime.now(UTC)
        if active:
            device_acls(desired.node_id, control_enabled=self.control_enabled)
        if active and (
            not isinstance(credential, Credential) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", credential.value)
        ):
            raise ValueError("A generated 256-bit credential is required")
        desired_hash = hashlib.sha256(
            json.dumps(
                {
                    "gateway": str(desired.gateway_id),
                    "node": desired.node_id,
                    "username": desired.username,
                    "client": desired.client_id,
                    "version": desired.credential_version,
                    "expires": desired.expires_at.isoformat(),
                    "active": desired.active,
                    **({"control_enabled": True} if self.control_enabled else {}),
                    "credential_hash": hashlib.sha256(credential.value.encode()).hexdigest()
                    if credential
                    else None,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        with self.connect() as connection:
            # Session lock is retained across the deliberate PG/Broker boundary.
            connection.execute(
                "SELECT pg_advisory_lock(hashtextextended(%s, 73211))", (str(desired.gateway_id),)
            )
            try:
                row = connection.execute(
                    """SELECT node_id,username,client_id,credential_version,
                    approval_id,desired_hash FROM iot.mqtt_identities WHERE gateway_id=%s FOR UPDATE""",
                    (desired.gateway_id,),
                ).fetchone()
                if row and (
                    (row[0], row[1], row[2]) != (desired.node_id, desired.username, desired.client_id)
                ):
                    raise ValueError("Binding is immutable; separately approve a new identity")
                if row and (
                    desired.credential_version < row[3]
                    or (active and desired.credential_version == row[3] and row[4] != desired.approval_id)
                ):
                    raise ValueError("Stale generation or conflicting approval")
                if row and row[4] == desired.approval_id and row[5] and row[5] != desired_hash:
                    raise ValueError("Approval already bound to a different desired state")
                gateway = connection.execute(
                    "SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (desired.gateway_id,)
                ).fetchone()
                if not gateway or gateway[0] != desired.node_id:
                    raise ValueError("Approved gateway/node binding does not match")
                if active and not self._eligible(connection, desired):
                    raise ValueError("Gateway/base is not eligible for approved MQTT source policy")
                connection.execute(
                    """INSERT INTO iot.mqtt_identities
                    (gateway_id,node_id,username,client_id,credential_version,status,sync_status,
                     expires_at,approval_id,desired_hash,source_policy)
                     VALUES(%s,%s,%s,%s,%s,%s,'PENDING',%s,%s,%s,%s)
                    ON CONFLICT(gateway_id) DO UPDATE SET status=EXCLUDED.status,
                     sync_status='PENDING',credential_version=EXCLUDED.credential_version,
                     expires_at=EXCLUDED.expires_at,approval_id=EXCLUDED.approval_id,
                     last_sync_error=NULL,synced_at=NULL,desired_hash=EXCLUDED.desired_hash,
                     source_policy=EXCLUDED.source_policy""",
                    (
                        desired.gateway_id,
                        desired.node_id,
                        desired.username,
                        desired.client_id,
                        desired.credential_version,
                        "PENDING" if active else "REVOKED",
                        desired.expires_at,
                        desired.approval_id,
                        desired_hash,
                        desired.source_policy,
                    ),
                )
                connection.commit()  # New ingress denied BEFORE touching the broker.
                try:
                    self._broker_apply(desired, credential, active)
                    if active and (
                        desired.expires_at <= datetime.now(UTC) or not self._eligible(connection, desired)
                    ):
                        raise IdentitySyncError("Identity expired or binding disabled during reconciliation")
                    connection.execute(
                        """UPDATE iot.mqtt_identities SET status=%s,
                        sync_status='SYNCED',synced_at=now() WHERE gateway_id=%s""",
                        ("ACTIVE" if active else "REVOKED", desired.gateway_id),
                    )
                    connection.commit()
                except Exception:
                    connection.rollback()
                    # A post-enable probe/PG failure must not leave a live broker identity.
                    with suppress(Exception):
                        self._disable_owned(desired.gateway_id, desired.username, desired.client_id)
                    connection.execute(
                        """UPDATE iot.mqtt_identities SET sync_status='FAILED',
                        last_sync_error='BROKER_RECONCILIATION_FAILED' WHERE gateway_id=%s""",
                        (desired.gateway_id,),
                    )
                    connection.commit()
                    raise IdentitySyncError("Broker reconciliation failed; ingress remains blocked") from None
            finally:
                connection.rollback()
                connection.execute(
                    "SELECT pg_advisory_unlock(hashtextextended(%s, 73211))", (str(desired.gateway_id),)
                )
                connection.commit()

    def renew(self):
        """到期前自动续一年（迁移 146）。能不能续全由数据库函数判断，这里只挑出快到期的逐台去问。

        不用连 MQTT 服务器：密码、账号、权限都不变。
        """
        with self.connect() as connection:
            if not connection.execute(
                "SELECT to_regprocedure('iot.mqtt_extend_identity_auto(uuid)') IS NOT NULL"
            ).fetchone()[0]:
                return [], []  # 代码先发、迁移还没执行，或者迁移已经回退
            rows = connection.execute("""SELECT gateway_id FROM iot.mqtt_identities
                WHERE source_policy='DEVICE' AND status='ACTIVE' AND sync_status='SYNCED'
                AND expires_at>now() AND expires_at<now()+interval '30 days'
                ORDER BY expires_at""").fetchall()
        renewed, failed = [], []
        for (gateway_id,) in rows:
            try:
                with self.connect() as connection:
                    outcome = connection.execute(
                        "SELECT iot.mqtt_extend_identity_auto(%s)", (gateway_id,)
                    ).fetchone()[0]
                if outcome == "EXTENDED":
                    renewed.append(str(gateway_id))
            except Exception:  # 一台出错不能耽误别的盒子
                failed.append(str(gateway_id))
        return renewed, failed

    # 续好以后账号还停着、而且现在仍然有效的；换过凭据、撤销（提交了还没做成也算）、隔离的都对不上，不会被启用
    _RECOVERED = """SELECT r.renewal_id,i.gateway_id,i.username,i.client_id,i.credential_version
        FROM iot.mqtt_credential_renewals r
        JOIN iot.mqtt_identities i ON i.gateway_id=r.gateway_id AND i.approval_id=r.approval_id
          AND i.expires_at=r.new_expires_at
        JOIN iot.gateways g ON g.gateway_id=i.gateway_id
        JOIN iot.stations s ON s.station_id=g.station_id
        JOIN iot.organizations o ON o.organization_id=s.organization_id
        WHERE r.broker_enable_needed AND r.broker_enabled_at IS NULL
          AND i.status='ACTIVE' AND i.sync_status='SYNCED' AND i.source_policy='DEVICE'
          AND i.expires_at>clock_timestamp()
          AND g.auth_status='ACTIVE' AND s.status='ACTIVE' AND o.status='ACTIVE'
          AND NOT iot.mqtt_revoke_requested(i.gateway_id)"""

    def enable_recovered(self):
        """到期后又延长的盒子：数据库已经提交，这里把停掉的 MQTT 账号重新启用，失败下一轮再来。"""
        with self.connect() as connection:
            if not connection.execute(
                "SELECT to_regclass('iot.mqtt_credential_renewals') IS NOT NULL "
                "AND to_regprocedure('iot.mqtt_revoke_requested(uuid)') IS NOT NULL"
            ).fetchone()[0]:
                return []
            rows = connection.execute(self._RECOVERED).fetchall()
        failed = []
        for renewal_id, gateway_id, *_ in rows:
            try:
                self._enable_recovered(renewal_id, gateway_id)
            except Exception:
                failed.append(str(gateway_id))
        return failed

    def _enable_recovered(self, renewal_id, gateway_id):
        with self.connect() as connection:
            # 和撤销、换密码、到期处理用同一把锁：核对完到启用之间不会有人撤销
            connection.execute("SELECT pg_advisory_lock(hashtextextended(%s, 73211))", (str(gateway_id),))
            try:
                row = connection.execute(
                    self._RECOVERED + " AND r.renewal_id=%s", (renewal_id,)
                ).fetchone()
                connection.commit()
                if row:
                    self._enable_owned(*row[1:])
                    connection.execute(
                        "UPDATE iot.mqtt_credential_renewals SET broker_enabled_at=clock_timestamp() "
                        "WHERE renewal_id=%s",
                        (renewal_id,),
                    )
                    connection.commit()
            finally:
                connection.rollback()
                connection.execute(
                    "SELECT pg_advisory_unlock(hashtextextended(%s, 73211))", (str(gateway_id),)
                )
                connection.commit()

    def _enable_owned(self, gateway_id, username, client_id, credential_version):
        info = self.broker.request("getClient", username=username)["data"]["client"]
        role = "hh-device-" + gateway_id.hex + "-v" + str(credential_version)
        if (
            info.get("clientid") != client_id
            or info.get("groups", [])
            or [r["rolename"] for r in info.get("roles", [])] != [role]
        ):
            raise IdentitySyncError("Existing broker identity is not owned by this gateway")
        self.broker.request("enableClient", username=username)
        if self.broker.request("getClient", username=username)["data"]["client"].get("disabled", False):
            raise IdentitySyncError("Enable not verified")

    def expire(self):
        """Reconcile expired rows without issuing new approval or extending validity.

        Must be invoked by the dedicated operator service/scheduler. Even while
        the broker is unavailable existing ingress expiry checks already deny it.
        """
        with self.connect() as connection:
            rows = connection.execute("""SELECT gateway_id FROM iot.mqtt_identities
                WHERE expires_at<=now() AND (status!='REVOKED' OR sync_status!='SYNCED')""").fetchall()
        failed = []
        for (gateway_id,) in rows:
            with self.connect() as connection:
                connection.execute("SELECT pg_advisory_lock(hashtextextended(%s, 73211))", (str(gateway_id),))
                try:
                    row = connection.execute(
                        """SELECT username,client_id FROM iot.mqtt_identities
                        WHERE gateway_id=%s AND expires_at<=now() FOR UPDATE""",
                        (gateway_id,),
                    ).fetchone()
                    if not row:
                        continue
                    connection.execute(
                        """UPDATE iot.mqtt_identities SET status='REVOKED',
                        sync_status='PENDING',synced_at=NULL WHERE gateway_id=%s""",
                        (gateway_id,),
                    )
                    connection.commit()
                    try:
                        self._disable_owned(gateway_id, row[0], row[1])
                        connection.execute(
                            """UPDATE iot.mqtt_identities SET sync_status='SYNCED',
                            last_sync_error=NULL,synced_at=now() WHERE gateway_id=%s""",
                            (gateway_id,),
                        )
                    except Exception:
                        failed.append(str(gateway_id))
                        connection.execute(
                            """UPDATE iot.mqtt_identities SET sync_status='FAILED',
                            last_sync_error='BROKER_RECONCILIATION_FAILED' WHERE gateway_id=%s""",
                            (gateway_id,),
                        )
                    connection.commit()
                finally:
                    connection.rollback()
                    connection.execute(
                        "SELECT pg_advisory_unlock(hashtextextended(%s, 73211))", (str(gateway_id),)
                    )
                    connection.commit()
        return failed

    def _disable_owned(self, gateway_id, username, client_id):
        info = self.broker.request("getClient", username=username)["data"]["client"]
        prefix = "hh-device-" + gateway_id.hex + "-v"
        if (
            info.get("clientid") != client_id
            or info.get("groups", [])
            or any(not r["rolename"].startswith(prefix) for r in info.get("roles", []))
        ):
            raise IdentitySyncError("Existing broker identity is not owned by this gateway")
        self.broker.request("disableClient", username=username)
        if self.broker.request("getClient", username=username)["data"]["client"].get("disabled") is not True:
            raise IdentitySyncError("Disable not verified")

    def _broker_apply(self, d, credential, active, *, extra_acls=()):
        b = self.broker
        acls = list(device_acls(d.node_id, control_enabled=self.control_enabled)) + list(extra_acls)
        # listClients returns only configured usernames, not password hashes.
        clients = b.request("listClients", count=-1).get("data", {}).get("clients", [])
        exists = any((c if isinstance(c, str) else c.get("username")) == d.username for c in clients)
        if exists:
            self._disable_owned(d.gateway_id, d.username, d.client_id)
        if not active:
            return
        defaults = b.request("getDefaultACLAccess")["data"]["acls"]
        required = {"publishClientSend", "publishClientReceive", "subscribe", "unsubscribe"}
        if {a.get("acltype") for a in defaults} != required or any(
            a.get("allow") is not False for a in defaults
        ):
            raise IdentitySyncError("Broker must deny by default")
        if exists:
            b.request("deleteClient", username=d.username)
        # Bootstrap with unknowable random secret and NO roles, then disable.
        b.request(
            "createClient", username=d.username, clientid=d.client_id, password=secrets.token_urlsafe(32)
        )
        b.request("disableClient", username=d.username)
        role = "hh-device-" + d.gateway_id.hex + "-v" + str(d.credential_version)
        roles = b.request("listRoles", count=-1).get("data", {}).get("roles", [])
        if role not in [r if isinstance(r, str) else r.get("rolename") for r in roles]:
            b.request(
                "createRole", rolename=role, acls=acls
            )
        role_info = b.request("getRole", rolename=role)["data"]["role"]

        def norm(acls):
            return {(x["acltype"], x["topic"], x["allow"], x.get("priority", 0)) for x in acls}

        if norm(role_info["acls"]) != norm(acls):
            raise IdentitySyncError("Role ACL mismatch")
        b.request("addClientRole", username=d.username, rolename=role)
        b.request("setClientPassword", username=d.username, password=credential.value)
        info = b.request("getClient", username=d.username)["data"]["client"]
        if (
            info.get("clientid") != d.client_id
            or info.get("groups", [])
            or [r["rolename"] for r in info.get("roles", [])] != [role]
            or info.get("disabled") is not True
        ):
            raise IdentitySyncError("Client identity/ACL binding mismatch")
        if d.expires_at <= datetime.now(UTC):
            raise IdentitySyncError("Credential expired before broker activation")
        b.request("enableClient", username=d.username)
        try:
            b.verify_login(d.username, credential.value, d.client_id)
            info = b.request("getClient", username=d.username)["data"]["client"]
            if info.get("disabled", False):
                raise IdentitySyncError("Enable not verified")
        except Exception:
            b.request("disableClient", username=d.username)
            raise


class DynamicSecurityBroker:
    """One authenticated TLS MQTT request at a time, correlated response required."""

    def __init__(self, host, port, ca_file, username, password, client_id, timeout=8):
        import paho.mqtt.client as mqtt

        if not 0 < timeout <= 60:
            raise ValueError("Invalid broker timeout")
        self.host, self.port, self.ca_file, self.timeout = host, port, ca_file, timeout
        self._lock = threading.Lock()
        self._connected, self._subscribed, self._reply = (threading.Event() for _ in range(3))
        self._expected = None
        self._response = None
        self._client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            protocol=mqtt.MQTTv311,
            reconnect_on_failure=False,
        )
        self._client.tls_set(ca_certs=str(ca_file), cert_reqs=ssl.CERT_REQUIRED)
        self._client.username_pw_set(username, password)

        def connected(c, u, f, reason, properties):
            if reason.value == 0:
                self._connected.set()
                c.subscribe("$CONTROL/dynamic-security/v1/response", qos=1)

        def subscribed(c, u, mid, reasons, properties):
            if [r.value for r in reasons] == [1]:
                self._subscribed.set()

        def message(c, u, msg):
            if len(msg.payload) > 1024 * 1024:
                return
            try:
                for response in json.loads(msg.payload)["responses"]:
                    if response.get("correlationData") == self._expected:
                        self._response = response
                        self._reply.set()
            except (ValueError, KeyError, TypeError, AttributeError):
                return

        self._client.on_connect = connected
        self._client.on_subscribe = subscribed
        self._client.on_message = message
        self._client.connect_timeout = timeout
        self._client.connect(host, port)
        self._client.loop_start()
        if not self._subscribed.wait(timeout):
            self.close()
            raise IdentitySyncError("Broker control TLS connection failed")

    def request(self, command, **arguments):
        with self._lock:
            self._expected = uuid4().hex
            self._reply.clear()
            self._response = None
            packet = dict(arguments, command=command, correlationData=self._expected)
            result = self._client.publish(
                "$CONTROL/dynamic-security/v1", json.dumps({"commands": [packet]}), qos=1
            )
            if result.rc != 0 or not self._reply.wait(self.timeout):
                raise IdentitySyncError("Broker control request timed out")
            if self._response.get("command") != command or "error" in self._response:
                raise IdentitySyncError("Broker control command rejected")
            return self._response

    def verify_login(self, username, password, client_id):
        import paho.mqtt.client as mqtt

        ready = threading.Event()
        outcome = []
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            protocol=mqtt.MQTTv311,
            reconnect_on_failure=False,
        )
        client.tls_set(ca_certs=str(self.ca_file), cert_reqs=ssl.CERT_REQUIRED)
        client.username_pw_set(username, password)

        def connected(c, u, f, reason, properties):
            outcome.append(reason.value)
            ready.set()

        client.on_connect = connected
        client.connect_timeout = self.timeout
        try:
            client.connect(self.host, self.port)
            client.loop_start()
            if not ready.wait(self.timeout) or outcome != [0]:
                raise IdentitySyncError("Device credential verification failed")
        finally:
            client.disconnect()
            client.loop_stop()

    def close(self):
        self._client.disconnect()
        self._client.loop_stop()
