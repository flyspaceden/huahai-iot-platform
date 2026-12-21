"""Release candidates fail closed, remain dry-run, and do not rotate passwords."""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import pytest

from huahai_iot.control_acl import enable_device_control
from huahai_iot.mqtt_identity import device_acls

ROOT = Path(__file__).resolve().parents[1]


def migration_module():
    spec = importlib.util.spec_from_file_location(
        "sensor_migration_test", ROOT / "scripts/apply_sensor_config_migrations.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_manifest_is_exact_and_hash_pinned(tmp_path):
    module = migration_module()
    directory = ROOT / "sql/postgresql/sensor_config"
    manifest = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in module.FILES}
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    bundle = module.load_bundle(directory, path)
    assert tuple(row[0] for row in bundle) == module.FILES
    assert all("\\set" not in row[2] for row in bundle)
    manifest[module.FILES[0]] = "0" * 64
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        module.load_bundle(directory, path)
    manifest.pop(module.FILES[0])
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="MEMBERS_INVALID"):
        module.load_bundle(directory, path)


class Broker:
    def __init__(self, gateway):
        self.role = "hh-device-" + gateway.hex + "-v1"
        self.acls = device_acls("node-1")
        self.calls = []
        self.fail_at = None

    def request(self, command, **fields):
        self.calls.append(command)
        if command == "getClient":
            return {
                "data": {
                    "client": {"clientid": "client-1", "disabled": False, "roles": [{"rolename": self.role}]}
                }
            }
        if command == "getRole":
            return {"data": {"role": {"acls": copy.deepcopy(self.acls)}}}
        if command == "addRoleACL":
            if len(self.acls) == self.fail_at:
                raise RuntimeError("broker unavailable")
            self.acls.append({key: value for key, value in fields.items() if key != "rolename"})
        if command == "removeRoleACL":
            self.acls = [
                item
                for item in self.acls
                if (item["acltype"], item["topic"]) != (fields["acltype"], fields["topic"])
            ]


def run(broker, gateway, **options):
    return enable_device_control(
        broker,
        gateway_id=gateway,
        node_id="node-1",
        username="user-1",
        client_id="client-1",
        credential_version=1,
        **options,
    )


def test_acl_dry_run_then_exact_expansion_without_password_change():
    gateway = uuid4()
    broker = Broker(gateway)
    assert run(broker, gateway)["status"] == "READY_NOT_APPLIED"
    assert set(broker.calls) == {"getClient", "getRole"}
    assert run(broker, gateway, apply=True)["status"] == "ENABLED"
    assert broker.acls == device_acls("node-1", control_enabled=True)
    assert run(broker, gateway, apply=True)["status"] == "ALREADY_ENABLED"
    assert not {"setClientPassword", "disableClient", "deleteClient"}.intersection(broker.calls)


def test_acl_failure_restores_only_added_permissions_and_drift_is_rejected():
    gateway = uuid4()
    broker = Broker(gateway)
    broker.fail_at = len(broker.acls) + 1
    with pytest.raises(RuntimeError):
        run(broker, gateway, apply=True)
    assert broker.acls == device_acls("node-1")
    broker.acls.append({"acltype": "publishClientSend", "topic": "#", "allow": True})
    with pytest.raises(ValueError, match="drift"):
        run(broker, gateway, apply=True)


def test_upload_body_exception_is_exact_in_both_hops():
    for name in ("edge", "relay"):
        text = (ROOT / f"deploy/nginx-admin-{name}-vhost.conf.example").read_text()
        large_upload_routes = []
        location = None
        for line in map(str.strip, text.splitlines()):
            if line.startswith("location ") and line.endswith(" {"):
                location = line.removesuffix(" {")
            elif line == "client_max_body_size 12m;":
                large_upload_routes.append(location)
        assert sorted(large_upload_routes) == sorted([
            "location = /api/iot/admin/v1/sensor-documents",
            'location ~ "^/api/iot/admin/v1/gateways/[A-Za-z0-9_.:-]{1,128}/channel-calibrations/[A-Za-z0-9_.:-]{1,128}$"',
            'location ~ "^/api/iot/admin/v1/sensors/[A-Za-z0-9_.:-]{1,128}/calibrations$"',
            'location ~ "^/api/iot/admin/v1/stock/documents/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/files$"',
        ])
        start = text.index("location = /api/iot/admin/v1/sensor-documents {")
        end = text.index("location ^~ /api/iot/admin/v1/", start)
        assert "client_max_body_size 12m;" in text[start:end]
        assert "$huahai_admin_route_allowed" in text[start:end]
        assert "client_max_body_size 256k;" in text[end:]
        assert "location /api/iot/control/ { return 404; }" in text
        assert "access_log off;" in text
        assert 'proxy_set_header Accept-Encoding "";' in text
        assert 'gzip off;' in text and 'chunked_transfer_encoding off;' in text
