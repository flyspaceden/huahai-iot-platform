import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "sensor_identity", Path(__file__).resolve().parents[1] / "scripts/bootstrap_sensor_control_identity.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Broker:
    def __init__(self):
        self.roles = {}
        self.clients = {}
        self.mutations = []

    def request(self, command, **kwargs):
        if command == "getDefaultACLAccess":
            return {
                "data": {
                    "acls": [
                        {"acltype": name, "allow": False}
                        for name in ("publishClientSend", "publishClientReceive", "subscribe", "unsubscribe")
                    ]
                }
            }
        if command == "listRoles":
            return {"data": {"roles": list(self.roles)}}
        if command == "listClients":
            return {"data": {"clients": list(self.clients)}}
        if command == "getRole":
            return {"data": {"role": self.roles[kwargs["rolename"]]}}
        if command == "getClient":
            return {"data": {"client": self.clients[kwargs["username"]]}}
        if command == "createRole":
            self.roles[kwargs["rolename"]] = kwargs
        elif command == "createClient":
            self.clients[kwargs["username"]] = kwargs
        else:
            raise AssertionError("unapproved mutation")
        self.mutations.append(command)


def test_new_control_identity_is_separate_exact_and_dry_run_first():
    broker = Broker()
    broker.roles["existing-device"] = {"acls": []}
    broker.clients["existing-device"] = {"clientid": "existing-device"}
    assert module.reconcile(broker, "x" * 43)["status"] == "READY_NOT_APPLIED"
    assert not broker.mutations
    result = module.reconcile(broker, "x" * 43, apply=True)
    assert result["status"] == "CONFIGURED_NOT_STARTED"
    assert result["credential_tested"] is False
    assert broker.mutations == ["createRole", "createClient"]
    assert all("$CONTROL" not in acl["topic"] and "telemetry" not in acl["topic"] for acl in module.acls())
    module.reconcile(broker, "changed-password-not-applied", apply=True)
    assert broker.mutations == ["createRole", "createClient"]
    assert broker.clients[module.SERVICE]["password"] == "x" * 43


def test_existing_conflicting_role_is_not_overwritten_and_secret_files_are_private(tmp_path):
    broker = Broker()
    broker.roles[module.SERVICE] = {"acls": [{"acltype": "publishClientSend", "topic": "#", "allow": True}]}
    with pytest.raises(ValueError, match="ROLE_CONFLICT"):
        module.reconcile(broker, "x" * 43, apply=True)
    assert not broker.mutations
    path = tmp_path / "secret"
    path.write_text("x" * 43)
    path.chmod(0o600)
    assert module.secret(path) == "x" * 43
    path.chmod(0o644)
    with pytest.raises(ValueError):
        module.secret(path)
