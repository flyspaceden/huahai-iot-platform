"""Independent admin review -> restricted worker -> real TLS Mosquitto."""

import json
import os
import secrets
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from test_mqtt_admin_postgres import mqtt_admin_db as db, mqtt_legacy_db  # noqa: F401
from test_mqtt_approval_postgres import review
from test_mqtt_provision_worker import approved_enrollment, connect_worker, identity_state, request_state

from huahai_iot.mqtt_identity import DynamicSecurityBroker, IdentitySyncError
from huahai_iot.mqtt_provision_worker import FileCredentialVault, MQTTProvisionWorker


@pytest.mark.skipif(os.getenv("HUAI_MQTT_BROKER_TEST") != "1", reason="opt-in disposable TLS Broker")
def test_review_to_real_broker_enroll_rotate_revoke(db, tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    from test_mqtt_broker import Client, main

    applicant, reviewer, station, gateway, enrollment = approved_enrollment(db)
    vault = FileCredentialVault(tmp_path / "credentials")

    def hook(port, ca, **kwargs):
        control = kwargs["control"]
        password = secrets.token_urlsafe(32)
        name = "approval-control"
        control(
            {
                "command": "createRole",
                "rolename": name,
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
                "username": name,
                "clientid": name,
                "password": password,
                "roles": [{"rolename": name}],
            }
        )
        broker = DynamicSecurityBroker("localhost", port, ca, name, password, name)
        worker = MQTTProvisionWorker(connect_worker(db[0]), broker, vault)
        clients = []
        try:
            assert worker.process_once() == {"request_id": enrollment, "status": "APPLIED"}
            assert request_state(db, enrollment)[0] == "APPLIED"
            identity = identity_state(db, gateway)
            assert identity[:3] == ("ACTIVE", "SYNCED", 1)
            username = identity[4]
            old = json.loads((vault.directory / f"{enrollment}.json").read_text())["credential"]
            live = Client(port, ca, username, old, username)
            clients.append(live)
            assert live.reason == 0
            with pytest.raises(IdentitySyncError):
                broker.verify_login(username, old, "wrong-client-id")
            assert not live.disconnected.is_set()

            def approve_action(action, expected):
                request = applicant.request(
                    dict(
                        station_id=station,
                        gateway_id=gateway,
                        action=action,
                        expected_version=expected,
                        reason="隔离联调验收",
                    ),
                    uuid4().hex * 2,
                    str(uuid4()),
                )
                review(reviewer, station, request["id"], key="c" if action == "ROTATE" else "d")
                return request["id"]

            rotated = approve_action("ROTATE", 1)
            assert worker.process_once()["status"] == "APPLIED"
            assert live.disconnected.wait(8)
            new = json.loads((vault.directory / f"{rotated}.json").read_text())["credential"]
            if new == old:
                raise AssertionError("Rotation did not replace credential")
            with pytest.raises(IdentitySyncError):
                broker.verify_login(username, old, username)
            broker.verify_login(username, new, username)
            assert identity_state(db, gateway)[:3] == ("ACTIVE", "SYNCED", 2)
            new_live = Client(port, ca, username, new, username)
            clients.append(new_live)
            assert new_live.reason == 0
            assert not new_live.disconnected.is_set()

            revoked = approve_action("REVOKE", 2)
            assert worker.process_once()["status"] == "APPLIED"
            assert new_live.disconnected.wait(8)
            assert request_state(db, revoked)[0] == "APPLIED"
            assert identity_state(db, gateway)[:3] == ("REVOKED", "SYNCED", 3)
            with pytest.raises(IdentitySyncError):
                broker.verify_login(username, new, username)
            assert not (vault.directory / f"{revoked}.json").exists()
            snapshot = applicant.station(station)
            assert all(row["status"] == "APPLIED" for row in snapshot["requests"])
        finally:
            for client in clients:
                client.close()
            broker.close()

    main(hook)
