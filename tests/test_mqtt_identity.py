"""Identity lifecycle tests: fake broker plus opt-in disposable real PostgreSQL."""

import os
import secrets
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from test_mqtt_storage import database  # noqa: F401

from huahai_iot.mqtt_identity import (
    ApprovedIdentity,
    Credential,
    IdentitySyncError,
    MqttIdentityLifecycle,
    device_acls,
)


def desired():
    return ApprovedIdentity(
        UUID("00000000-0000-0000-0000-000000000101"),
        uuid4(),
        "mqtt-node",
        "mqtt-user",
        "mqtt-client",
        2,
        datetime.now(UTC) + timedelta(hours=1),
    )


class Broker:
    def __init__(self):
        self.clients = {}
        self.roles = {}
        self.calls = []
        self.fail = None
        self.probed = False

    def request(self, command, **args):
        self.calls.append(command)
        if self.fail == command:
            raise RuntimeError("broker failure with secret payload must not escape")
        username = args.get("username")
        if command == "listClients":
            return {"data": {"clients": list(self.clients)}}
        if command == "listRoles":
            return {"data": {"roles": list(self.roles)}}
        if command == "getDefaultACLAccess":
            return {
                "data": {
                    "acls": [
                        {"acltype": x, "allow": False}
                        for x in ("publishClientSend", "publishClientReceive", "subscribe", "unsubscribe")
                    ]
                }
            }
        if command == "createClient":
            self.clients[username] = dict(clientid=args["clientid"], roles=[], groups=[], disabled=False)
        elif command == "deleteClient":
            del self.clients[username]
        elif command in ("disableClient", "enableClient"):
            self.clients[username]["disabled"] = command == "disableClient"
        elif command == "getClient":
            return {"data": {"client": self.clients[username]}}
        elif command == "createRole":
            self.roles[args["rolename"]] = {"acls": args["acls"]}
        elif command == "getRole":
            return {"data": {"role": self.roles[args["rolename"]]}}
        elif command == "addClientRole":
            self.clients[username]["roles"].append({"rolename": args["rolename"]})
        return {}

    def verify_login(self, username, password, client_id):
        self.probed = True
        assert self.clients[username]["clientid"] == client_id


def test_strict_identity_validation_and_secret_repr():
    d = desired()
    for bad in (
        replace(d, node_id="x/#"),
        replace(d, credential_version=True),
        replace(d, expires_at=datetime.now()),
        replace(d, approval_id="not-approved"),
    ):
        with pytest.raises(ValueError):
            bad.validate()
    secret = Credential.generate()
    assert secret.value not in repr(secret)
    with pytest.raises(ValueError):
        MqttIdentityLifecycle(lambda: pytest.fail("no database"), Broker()).apply(d, Credential("short"))


def test_broker_acl_and_password_verified():
    b = Broker()
    service = MqttIdentityLifecycle(None, b)
    d = desired()
    service._broker_apply(d, Credential.generate(), True)
    assert b.probed
    assert b.calls.index("disableClient") < b.calls.index("setClientPassword") < b.calls.index("enableClient")
    assert list(b.roles.values())[0]["acls"] == device_acls(d.node_id)


def test_role_drift_does_not_enable():
    b = Broker()
    d = desired()
    b.roles["hh-device-" + d.gateway_id.hex + "-v2"] = {
        "acls": [{"acltype": "publishClientSend", "topic": "#", "allow": True}]
    }
    with pytest.raises(IdentitySyncError):
        MqttIdentityLifecycle(None, b)._broker_apply(d, Credential.generate(), True)
    assert "enableClient" not in b.calls


def test_expiry_before_enable_keeps_disabled():
    b = Broker()
    d = replace(desired(), expires_at=datetime.now(UTC) - timedelta(seconds=1))
    with pytest.raises(IdentitySyncError):
        MqttIdentityLifecycle(None, b)._broker_apply(d, Credential.generate(), True)
    assert "enableClient" not in b.calls


def test_shared_broker_identity_is_never_disabled_or_replaced():
    b = Broker()
    d = desired()
    b.clients[d.username] = {
        "clientid": d.client_id,
        "groups": [],
        "roles": [{"rolename": "admin"}],
        "disabled": False,
    }
    with pytest.raises(IdentitySyncError):
        MqttIdentityLifecycle(None, b)._broker_apply(d, Credential.generate(), True)
    assert "disableClient" not in b.calls
    assert "deleteClient" not in b.calls


def test_pg_expired_during_probe_is_not_activated(identity_db, monkeypatch):
    import huahai_iot.mqtt_identity as module

    d = desired()

    class Clock:
        expired = False

        @classmethod
        def now(cls, zone):
            return d.expires_at + timedelta(seconds=1) if cls.expired else datetime.now(zone)

    class ExpiringBroker(Broker):
        def verify_login(self, *args):
            super().verify_login(*args)
            Clock.expired = True

    monkeypatch.setattr(module, "datetime", Clock)
    b = ExpiringBroker()
    with pytest.raises(IdentitySyncError):
        MqttIdentityLifecycle(identity_db, b).apply(d, Credential.generate())
    assert b.clients[d.username]["disabled"]
    with identity_db() as c:
        assert c.execute("SELECT status,sync_status FROM iot.mqtt_identities").fetchone() == (
            "PENDING",
            "FAILED",
        )


def test_pg_ineligible_gateway_never_touches_broker(database, identity_db):  # noqa: F811
    with database() as c:
        c.execute("UPDATE iot.gateways SET auth_status='REVOKED'")
    b = Broker()
    with pytest.raises(ValueError):
        MqttIdentityLifecycle(identity_db, b).apply(desired(), Credential.generate())
    assert not b.calls


def test_pg_expiry_failure_is_retryable(identity_db):
    d = desired()
    b = Broker()
    service = MqttIdentityLifecycle(identity_db, b)
    service.apply(d, Credential.generate())
    with identity_db() as c:
        c.execute("UPDATE iot.mqtt_identities SET expires_at=now()-interval '1 second'")
    b.fail = "disableClient"
    assert service.expire() == [str(d.gateway_id)]
    with identity_db() as c:
        assert c.execute("SELECT status,sync_status FROM iot.mqtt_identities").fetchone() == (
            "REVOKED",
            "FAILED",
        )
    b.fail = None
    assert service.expire() == []
    assert b.clients[d.username]["disabled"]


def test_expiry_never_disables_shared_broker_identity(identity_db):
    d = desired()
    b = Broker()
    service = MqttIdentityLifecycle(identity_db, b)
    service.apply(d, Credential.generate())
    b.clients[d.username]["roles"] = [{"rolename": "admin"}]
    b.calls.clear()
    with identity_db() as c:
        c.execute("UPDATE iot.mqtt_identities SET expires_at=now()-interval '1 second'")
    assert service.expire() == [str(d.gateway_id)]
    assert "disableClient" not in b.calls
    assert b.clients[d.username]["disabled"] is False


@pytest.mark.skipif(os.getenv("HUAI_MQTT_BROKER_TEST") != "1", reason="opt-in disposable Docker broker")
def test_real_dynamic_security_lifecycle():
    from huahai_iot.mqtt_identity import DynamicSecurityBroker

    sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
    from test_mqtt_broker import Client, main

    def hook(port, ca, **kwargs):
        control = kwargs["control"]
        password = secrets.token_urlsafe(32)
        control(
            {
                "command": "createRole",
                "rolename": "lifecycle-control",
                "acls": [
                    {"acltype": "publishClientSend", "topic": "$CONTROL/dynamic-security/v1", "allow": True},
                    {
                        "acltype": "publishClientReceive",
                        "topic": "$CONTROL/dynamic-security/v1/response",
                        "allow": True,
                    },
                    {
                        "acltype": "subscribeLiteral",
                        "topic": "$CONTROL/dynamic-security/v1/response",
                        "allow": True,
                    },
                ],
            }
        )
        control(
            {
                "command": "createClient",
                "username": "lifecycle-control",
                "clientid": "lifecycle-control",
                "password": password,
                "roles": [{"rolename": "lifecycle-control"}],
            }
        )
        b = DynamicSecurityBroker("localhost", port, ca, "lifecycle-control", password, "lifecycle-control")
        clients = []
        try:
            d = desired()
            service = MqttIdentityLifecycle(None, b)
            old, new = Credential.generate(), Credential.generate()
            service._broker_apply(d, old, True)
            live = Client(port, ca, d.username, old.value, d.client_id)
            clients.append(live)
            assert live.reason == 0
            service._broker_apply(replace(d, credential_version=3), new, True)
            assert live.disconnected.wait(8)
            with pytest.raises(IdentitySyncError):
                b.verify_login(d.username, old.value, d.client_id)
            with pytest.raises(IdentitySyncError):
                b.verify_login(d.username, new.value, "wrong-client-id")
            b.verify_login(d.username, new.value, d.client_id)
            service._broker_apply(d, None, False)
            with pytest.raises(IdentitySyncError):
                b.verify_login(d.username, new.value, d.client_id)
        finally:
            for client in clients:
                client.close()
            b.close()

    main(hook)


@pytest.fixture
def identity_db(database):  # noqa: F811
    def connect():
        c = database()
        c.execute("SET ROLE huahai_mqtt_provisioner")
        return c

    return connect


def test_pg_success_retry_and_stale_generation(identity_db):
    b = Broker()
    service = MqttIdentityLifecycle(identity_db, b)
    d, secret = desired(), Credential.generate()
    service.apply(d, secret)
    service.apply(d, secret)
    with identity_db() as c:
        assert c.execute("SELECT status,sync_status FROM iot.mqtt_identities").fetchone() == (
            "ACTIVE",
            "SYNCED",
        )
    before = len(b.calls)
    for invalid in (
        replace(d, credential_version=1),
        replace(d, node_id="other"),
        replace(d, approval_id=uuid4()),
    ):
        with pytest.raises(ValueError):
            service.apply(invalid, secret)
    with pytest.raises(ValueError):
        service.apply(d, Credential.generate())
    assert len(b.calls) == before


def test_pg_committed_block_before_broker_and_failure_sanitized(identity_db):
    class CheckedBroker(Broker):
        def request(self, command, **args):
            with identity_db() as c:
                assert c.execute("SELECT status,sync_status FROM iot.mqtt_identities").fetchone() == (
                    "PENDING",
                    "PENDING",
                )
            raise RuntimeError("SECRET_SHOULD_NOT_ESCAPE")

    with pytest.raises(IdentitySyncError) as error:
        MqttIdentityLifecycle(identity_db, CheckedBroker()).apply(desired(), Credential.generate())
    assert "SECRET" not in str(error.value)
    with identity_db() as c:
        assert c.execute("SELECT status,sync_status FROM iot.mqtt_identities").fetchone() == (
            "PENDING",
            "FAILED",
        )


def test_pg_revocation_and_expiry(identity_db):
    b = Broker()
    service = MqttIdentityLifecycle(identity_db, b)
    d, secret = desired(), Credential.generate()
    service.apply(d, secret)
    service.apply(replace(d, active=False, approval_id=uuid4()))
    assert b.clients[d.username]["disabled"]
    service.apply(
        replace(
            d,
            credential_version=3,
            approval_id=uuid4(),
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
    )
    with identity_db() as c:
        c.execute("UPDATE iot.mqtt_identities SET status='ACTIVE',sync_status='PENDING'")
    assert service.expire() == []
    with identity_db() as c:
        assert c.execute("SELECT status,sync_status FROM iot.mqtt_identities").fetchone() == (
            "REVOKED",
            "SYNCED",
        )
