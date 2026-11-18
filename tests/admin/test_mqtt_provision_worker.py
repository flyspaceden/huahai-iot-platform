"""Real approval/identity transactions, fake Broker, and recoverable fault injection.

The full-chain disposable PG fixture is shared with approval RPC tests. These
tests intentionally exercise the restricted provisioner role, not owner DML.
"""

from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
from test_mqtt_approval_postgres import actor_repo, cancel, review, submit
from test_mqtt_admin_postgres import mqtt_admin_db as db, mqtt_legacy_db  # noqa: F401

from huahai_iot.mqtt_provision_worker import FileCredentialVault, MQTTProvisionWorker


class FakeBroker:
    def __init__(self):
        self.clients = {}
        self.roles = {}
        self.commands = []
        self.disable_failures = 0
        self.passwords_applied = []

    def request(self, command, **args):
        self.commands.append(command)
        username = args.get("username")
        if command == "disableClient" and self.disable_failures:
            self.disable_failures -= 1
            raise RuntimeError("temporary broker outage")
        if command == "listClients":
            return {"data": {"clients": list(self.clients)}}
        if command == "listRoles":
            return {"data": {"roles": list(self.roles)}}
        if command == "getDefaultACLAccess":
            return {
                "data": {
                    "acls": [
                        {"acltype": item, "allow": False}
                        for item in ("publishClientSend", "publishClientReceive", "subscribe", "unsubscribe")
                    ]
                }
            }
        if command == "createClient":
            self.clients[username] = dict(
                clientid=args["clientid"], password=args["password"], disabled=False, roles=[], groups=[]
            )
        elif command == "deleteClient":
            del self.clients[username]
        elif command == "getClient":
            return {"data": {"client": self.clients[username]}}
        elif command in ("disableClient", "enableClient"):
            self.clients[username]["disabled"] = command == "disableClient"
        elif command == "createRole":
            self.roles[args["rolename"]] = {"acls": args["acls"]}
        elif command == "getRole":
            return {"data": {"role": self.roles[args["rolename"]]}}
        elif command == "addClientRole":
            self.clients[username]["roles"].append({"rolename": args["rolename"]})
        elif command == "setClientPassword":
            self.clients[username]["password"] = args["password"]
            self.passwords_applied.append(args["password"])
        else:
            raise AssertionError(f"Unexpected Broker command: {command}")
        return {}

    def verify_login(self, username, password, client_id):
        client = self.clients[username]
        assert client["clientid"] == client_id
        assert not client["disabled"]
        # Avoid putting the secret into pytest assertion diagnostics.
        if client["password"] != password:
            raise AssertionError("Credential verification mismatch")


class FailFinalApplyOnce:
    """Inject after lifecycle has committed its ACTIVE/SYNCED identity."""

    def __init__(self, connection, failure):
        self.connection = connection
        self.failure = failure

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def execute(self, statement, *args, **kwargs):
        if "SET status='APPLIED'" in str(statement) and not self.failure[0]:
            self.failure[0] = True
            raise psycopg.OperationalError("injected final request update failure")
        return self.connection.execute(statement, *args, **kwargs)


def connect_worker(owner_dsn, fail_final=None):
    @contextmanager
    def connect():
        with psycopg.connect(owner_dsn) as connection:
            connection.execute("SET ROLE huahai_mqtt_provisioner")
            connection.commit()
            yield FailFinalApplyOnce(connection, fail_final) if fail_final is not None else connection

    return connect


def approved_enrollment(db):
    applicant, station, gateway = actor_repo(db)
    requested = submit(applicant, station, gateway)
    reviewer, _, _ = actor_repo(db, "ORG_ADMIN")
    assert review(reviewer, station, requested["id"])["status"] == "APPROVED"
    return applicant, reviewer, station, gateway, requested["id"]


def request_state(db, request_id):
    with psycopg.connect(db[0]) as connection:
        return connection.execute(
            "SELECT status,last_error,next_attempt_at FROM iot.mqtt_admin_requests WHERE id=%s",
            (request_id,),
        ).fetchone()


def identity_state(db, gateway):
    with psycopg.connect(db[0]) as connection:
        return connection.execute(
            "SELECT status,sync_status,credential_version,approval_id,username,desired_hash "
            "FROM iot.mqtt_identities WHERE gateway_id=%s",
            (gateway,),
        ).fetchone()


def make_due(db, request_id):
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.mqtt_admin_requests SET next_attempt_at=now()-interval '1 second' WHERE id=%s",
            (request_id,),
        )


def test_enroll_uses_independently_approved_request_and_restricted_worker(db, tmp_path):
    _, _, _, gateway, request_id = approved_enrollment(db)
    broker = FakeBroker()
    vault = FileCredentialVault(tmp_path / "credentials")
    worker = MQTTProvisionWorker(connect_worker(db[0]), broker, vault)

    assert worker.process_once() == {"request_id": request_id, "status": "APPLIED"}
    assert request_state(db, request_id) == ("APPLIED", None, None)
    identity = identity_state(db, gateway)
    assert identity[:3] == ("ACTIVE", "SYNCED", 1)
    assert str(identity[3]) == request_id
    assert not broker.clients[identity[4]]["disabled"]
    assert (vault.directory / f"{request_id}.json").is_file()
    commands = len(broker.commands)
    assert worker.process_once() is None
    assert len(broker.commands) == commands


def test_revoke_outage_is_retryable_and_eventually_disables_same_generation(db, tmp_path):
    applicant, reviewer, station, gateway, _ = approved_enrollment(db)
    broker = FakeBroker()
    vault = FileCredentialVault(tmp_path / "credentials")
    worker = MQTTProvisionWorker(connect_worker(db[0]), broker, vault)
    assert worker.process_once()["status"] == "APPLIED"
    request = applicant.request(
        dict(station_id=station, gateway_id=gateway, action="REVOKE", expected_version=1, reason="撤销"),
        "c" * 64,
        str(uuid4()),
    )
    review(reviewer, station, request["id"], key="d")
    # Both the first disable and lifecycle's defensive cleanup encounter the
    # same outage, leaving the Broker live so recovery really has work to do.
    broker.disable_failures = 2
    assert worker.process_once()["status"] == "RETRY"
    state = request_state(db, request["id"])
    assert state[:2] == ("APPLYING", "PROVISIONING_RETRY") and state[2] is not None
    before = identity_state(db, gateway)
    assert before[:3] == ("REVOKED", "FAILED", 2)
    assert not broker.clients[before[4]]["disabled"]
    assert worker.process_once() is None  # Retry backoff is enforced.

    make_due(db, request["id"])
    assert worker.process_once()["status"] == "APPLIED"
    after = identity_state(db, gateway)
    assert after[:3] == ("REVOKED", "SYNCED", 2)
    assert after[3:] == before[3:]
    assert broker.clients[after[4]]["disabled"]
    assert not (vault.directory / f"{request['id']}.json").exists()
    assert request_state(db, request["id"]) == ("APPLIED", None, None)


def test_final_request_write_failure_recovers_without_changing_credential(db, tmp_path):
    _, _, _, gateway, request_id = approved_enrollment(db)
    broker = FakeBroker()
    vault = FileCredentialVault(tmp_path / "credentials")
    failure = [False]
    worker = MQTTProvisionWorker(connect_worker(db[0], failure), broker, vault)
    assert worker.process_once()["status"] == "RETRY"
    assert failure[0]
    before = identity_state(db, gateway)
    assert before[:3] == ("ACTIVE", "SYNCED", 1)
    assert request_state(db, request_id)[:2] == ("APPLYING", "PROVISIONING_RETRY")
    credential_path = Path(vault.directory) / f"{request_id}.json"
    frozen_credential = credential_path.read_bytes()
    assert len(broker.passwords_applied) == 1

    make_due(db, request_id)
    assert worker.process_once()["status"] == "APPLIED"
    assert identity_state(db, gateway) == before
    if credential_path.read_bytes() != frozen_credential:
        raise AssertionError("Retry replaced frozen credential file")
    if len(set(broker.passwords_applied)) != 1:
        raise AssertionError("Retry changed Broker credential")
    assert request_state(db, request_id) == ("APPLIED", None, None)


def test_stale_identity_version_fails_before_vault_or_broker_mutation(db, tmp_path):
    _, _, _, gateway, request_id = approved_enrollment(db)
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,credential_version,"
            "status,sync_status,expires_at) SELECT gateway_id,node_id,'newer-user','newer-client',2,"
            "'ACTIVE','SYNCED',now()+interval '1 day' FROM iot.gateways WHERE gateway_id=%s",
            (gateway,),
        )
    broker = FakeBroker()
    vault = FileCredentialVault(tmp_path / "credentials")
    worker = MQTTProvisionWorker(connect_worker(db[0]), broker, vault)
    assert worker.process_once() == {"request_id": request_id, "status": "FAILED"}
    assert request_state(db, request_id)[:2] == ("FAILED", "PROVISIONING_FAILED")
    assert identity_state(db, gateway)[:3] == ("ACTIVE", "SYNCED", 2)
    assert not broker.commands
    assert not list(vault.directory.iterdir())


def test_gateway_lock_prevents_second_worker_then_cancel_prevents_apply(db, tmp_path):
    applicant, _, station, gateway, request_id = approved_enrollment(db)
    broker = FakeBroker()
    worker = MQTTProvisionWorker(connect_worker(db[0]), broker, FileCredentialVault(tmp_path / "vault"))
    with psycopg.connect(db[0]) as connection:
        connection.execute("SELECT pg_advisory_lock(hashtextextended(%s,73211))", (gateway,))
        connection.commit()
        assert worker.process_once() is None
        assert not broker.commands
        connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s,73211))", (gateway,))
    assert cancel(applicant, station, request_id, version=2)["status"] == "CANCELLED"
    assert worker.process_once() is None
    assert not broker.commands
