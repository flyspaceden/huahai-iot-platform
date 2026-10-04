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
        elif command == "addRoleACL":
            self.roles[kwargs["rolename"]]["acls"].append(
                {key: kwargs[key] for key in ("acltype", "topic", "allow", "priority")}
            )
        elif command == "removeRoleACL":
            role = self.roles[kwargs["rolename"]]
            role["acls"] = [
                acl
                for acl in role["acls"]
                if (acl["acltype"], acl["topic"]) != (kwargs["acltype"], kwargs["topic"])
            ]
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


def test_existing_control_identity_gains_only_diagnostic_result_acl():
    broker = Broker()
    broker.roles[module.SERVICE] = {"acls": module.acls(diagnostic=False)}
    broker.clients[module.SERVICE] = {
        "clientid": module.SERVICE,
        "groups": [],
        "disabled": False,
        "roles": [{"rolename": module.SERVICE}],
        "password": "existing-secret",
    }
    assert module.reconcile(broker, "ignored")["status"] == "DIAGNOSTIC_ACL_READY_NOT_APPLIED"
    assert not broker.mutations
    assert module.reconcile(broker, "ignored", apply=True)["status"] == "DIAGNOSTIC_ACL_ENABLED"
    assert broker.mutations == ["addRoleACL", "addRoleACL"]
    assert module.normalized(broker.roles[module.SERVICE]["acls"]) == module.normalized(module.acls())
    assert broker.clients[module.SERVICE]["password"] == "existing-secret"


def test_legacy_role_without_client_is_upgraded_during_initial_client_creation():
    broker = Broker()
    broker.roles[module.SERVICE] = {"acls": module.acls(diagnostic=False)}
    assert module.reconcile(broker, "x" * 43, apply=True)["status"] == "CONFIGURED_NOT_STARTED"
    assert module.normalized(broker.roles[module.SERVICE]["acls"]) == module.normalized(module.acls())


def test_migration_acl_extension_is_explicit_and_preserves_service_password():
    broker = Broker()
    module.reconcile(broker, "x" * 43, apply=True)
    before = broker.clients[module.SERVICE]["password"]
    assert (
        module.reconcile(broker, "never-used", credential_migration=True)["status"]
        == "MIGRATION_ACL_READY_NOT_APPLIED"
    )
    assert (
        module.reconcile(broker, "never-used", apply=True, credential_migration=True)["status"]
        == "MIGRATION_ACL_ENABLED"
    )
    assert broker.clients[module.SERVICE]["password"] == before
    added = set(module.normalized(module.acls(credential_migration=True))) - set(
        module.normalized(module.acls())
    )
    assert len(added) == 3
    assert all("huahai/identity/v1/devices/+/+/" in entry[1] for entry in added)
