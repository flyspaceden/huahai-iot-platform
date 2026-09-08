"""Service identity bootstrap: fake Broker unit tests and opt-in real TLS Broker."""

import importlib
import os
import secrets
import shutil
import subprocess
import time
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest

IMAGE = "eclipse-mosquitto:2.0.22@sha256:212f89e1eaeb2c322d6441b64396e3346026674db8fa9c27beac293405c32b3c"


@pytest.fixture
def module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("bootstrap_mqtt_service_identities")


def password_files(module, tmp_path):
    files = {}
    for name in (module.BOOTSTRAP, *module.SERVICES):
        path = tmp_path / (name + ".secret")
        path.write_text(secrets.token_urlsafe(32))
        path.chmod(0o600)
        files[name] = path
    return files


class FakeBroker:
    def __init__(self, state, username):
        self.state, self.username = state, username
        self.closed = False
        state["connections"].append(self)

    def request(self, command, **args):
        state = self.state
        state["events"].append((self.username, command))
        if command == "listClients":
            return {"data": {"clients": list(state["clients"])}}
        if command == "listRoles":
            return {"data": {"roles": list(state["roles"])}}
        if command == "listGroups":
            return {"data": {"groups": []}}
        if command == "getClient":
            return {"data": {"client": deepcopy(state["clients"][args["username"]])}}
        if command == "getRole":
            return {"data": {"role": deepcopy(state["roles"][args["rolename"]])}}
        if command == "createRole":
            assert args["rolename"] not in state["roles"]
            state["roles"][args["rolename"]] = deepcopy(args)
        elif command == "createClient":
            assert args["username"] not in state["clients"]
            state["passwords"][args["username"]] = args["password"]
            state["clients"][args["username"]] = {k: deepcopy(v) for k, v in args.items() if k != "password"}
        elif command == "setDefaultACLAccess":
            state["defaults"] = deepcopy(args["acls"])
        elif command == "getDefaultACLAccess":
            return {"data": {"acls": deepcopy(state["defaults"])}}
        elif command == "disableClient":
            assert args["username"] != self.username
            state["clients"][args["username"]]["disabled"] = True
        else:
            raise AssertionError("Unexpected Broker operation")
        return {}

    def verify_login(self, username, password, client_id):
        assert self.state["passwords"][username] == password
        assert self.state["clients"][username]["clientid"] == client_id
        self.state["probes"].append(username)

    def close(self):
        self.closed = True


@pytest.fixture
def fake(module, tmp_path):
    files = password_files(module, tmp_path)
    state = {
        "clients": {module.BOOTSTRAP: {"username": module.BOOTSTRAP, "roles": [{"rolename": "admin"}]}},
        "roles": {"admin": {"rolename": "admin", "acls": []}},
        "defaults": [],
        "passwords": {module.BOOTSTRAP: files[module.BOOTSTRAP].read_text()},
        "events": [],
        "probes": [],
        "connections": [],
    }

    def factory(host, port, ca, username, password, client_id):
        if state["clients"][username].get("disabled") or state["passwords"][username] != password:
            raise RuntimeError("Authentication failed PRIVATE-TEST-SECRET")
        return FakeBroker(state, username)

    return files, state, factory


def test_bootstrap_exact_acl_and_disable_from_new_provision(module, fake):
    files, state, factory = fake
    result = module.bootstrap_services("localhost", 18883, "test-ca", files, broker_factory=factory)
    assert result == {"status": "VERIFIED", "services": list(module.SERVICES), "bootstrap_disabled": True}
    assert set(state["probes"]) == set(module.SERVICES)
    assert (module.SERVICES[1], "disableClient") in state["events"]
    assert all(c.closed for c in state["connections"])
    assert all(a["allow"] is False for a in state["defaults"])
    for name in module.SERVICES:
        assert state["roles"][name]["acls"] == module.service_acls(name)
    assert all(
        command not in {"setClientPassword", "deleteClient", "deleteRole"} for _, command in state["events"]
    )
    assert module.bootstrap_services("127.0.0.1", 18883, "test-ca", files, broker_factory=factory) == result


@pytest.mark.parametrize("conflict", ["unknown-client", "unknown-role", "wrong-service-acl"])
def test_conflicts_fail_before_any_mutation(module, fake, conflict):
    files, state, factory = fake
    if conflict == "unknown-client":
        state["clients"]["unexpected"] = {"username": "unexpected"}
    elif conflict == "unknown-role":
        state["roles"]["unexpected"] = {"rolename": "unexpected"}
    else:
        state["roles"][module.SERVICES[0]] = {"rolename": module.SERVICES[0], "acls": []}
    with pytest.raises(module.ServiceBootstrapError):
        module.bootstrap_services("localhost", 18883, "test-ca", files, broker_factory=factory)
    assert all(name.startswith(("list", "get")) for _, name in state["events"])
    assert all(c.closed for c in state["connections"])


def test_password_restrictions_and_no_remote_host(module, fake):
    files, _, factory = fake
    with pytest.raises(module.ServiceBootstrapError, match="LOOPBACK"):
        module.bootstrap_services("public.example", 18883, "ca", files, broker_factory=factory)
    files[module.SERVICES[0]].write_text("short")
    with pytest.raises(module.ServiceBootstrapError, match="INVALID_SERVICE_PASSWORD"):
        module.bootstrap_services("localhost", 18883, "ca", files, broker_factory=factory)
    files[module.SERVICES[0]].write_text(files[module.SERVICES[1]].read_text())
    with pytest.raises(module.ServiceBootstrapError, match="MUST_DIFFER"):
        module.bootstrap_services("localhost", 18883, "ca", files, broker_factory=factory)
    files[module.SERVICES[0]].chmod(0o644)
    with pytest.raises(module.ServiceBootstrapError, match="UNSAFE_PASSWORD_FILE"):
        module.bootstrap_services("localhost", 18883, "ca", files, broker_factory=factory)


def test_untrusted_broker_exception_is_sanitized(module, fake):
    files, _, _ = fake

    def failing(*args):
        raise RuntimeError("PRIVATE-TEST-SECRET")

    with pytest.raises(module.ServiceBootstrapError, match="^BROKER_SERVICE_BOOTSTRAP_FAILED$"):
        module.bootstrap_services("localhost", 18883, "ca", files, broker_factory=failing)


def run(*args, input=None):
    result = subprocess.run(args, input=input, capture_output=True, check=False, timeout=120)
    if result.returncode:
        raise RuntimeError("Local test command failed")
    return result.stdout.decode().strip()


@pytest.mark.skipif(os.environ.get("HUAI_MQTT_BROKER_TEST") != "1", reason="requires HUAI_MQTT_BROKER_TEST=1")
def test_real_fixed_tls_broker_service_bootstrap(module, tmp_path, monkeypatch):
    if not shutil.which("docker") or not shutil.which("openssl"):
        pytest.skip("requires Docker and OpenSSL")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    helpers = importlib.import_module("test_mqtt_broker")
    base = tmp_path.resolve()
    certs, data = base / "certs", base / "data"
    certs.mkdir()
    data.mkdir()
    key, cert = certs / "key.pem", certs / "cert.pem"
    run(
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-days",
        "30",
        "-subj",
        "/CN=localhost",
        "-addext",
        "subjectAltName=DNS:localhost,IP:127.0.0.1",
        "-keyout",
        str(key),
        "-out",
        str(cert),
    )
    key.chmod(0o600)
    files = password_files(module, base)
    password = files[module.BOOTSTRAP].read_text()
    user = f"{os.getuid()}:{os.getgid()}"
    run(
        "docker",
        "run",
        "--rm",
        "--user",
        user,
        "-i",
        "-v",
        str(data) + ":/mosquitto/data",
        IMAGE,
        "mosquitto_ctrl",
        "dynsec",
        "init",
        "/mosquitto/data/dynamic-security.json",
        module.BOOTSTRAP,
        input=(password + "\n" + password + "\n").encode(),
    )
    config = base / "mosquitto.conf"
    config.write_text(
        "listener 8883\nallow_anonymous false\ncertfile /state/certs/cert.pem\n"
        "keyfile /state/certs/key.pem\nplugin /usr/lib/mosquitto_dynamic_security.so\n"
        "plugin_opt_config_file /state/data/dynamic-security.json\nlog_dest stdout\n"
    )
    name = "huahai-mqtt-service-test-" + uuid4().hex[:10]
    clients = []
    try:
        run(
            "docker",
            "run",
            "-d",
            "--name",
            name,
            "--user",
            user,
            "-p",
            "127.0.0.1::8883",
            "-v",
            str(base) + ":/state",
            IMAGE,
            "mosquitto",
            "-c",
            "/state/mosquitto.conf",
        )
        port = int(run("docker", "port", name, "8883/tcp").rsplit(":", 1)[1])
        deadline = time.monotonic() + 10
        while True:
            try:
                result = module.bootstrap_services("localhost", port, cert, files)
                break
            except module.ServiceBootstrapError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        assert result["bootstrap_disabled"] is True
        # Provision a strictly scoped throwaway publisher inside this disposable
        # Broker to prove ingest receive + receipt send, not just ACL metadata.
        control = module.DynamicSecurityBroker(
            "localhost",
            port,
            cert,
            module.SERVICES[1],
            files[module.SERVICES[1]].read_text(),
            module.SERVICES[1],
        )
        device_password = secrets.token_urlsafe(32)
        try:
            control.request(
                "createRole",
                rolename="test-device",
                acls=[
                    {
                        "acltype": "publishClientSend",
                        "topic": "huahai/v1/devices/test/telemetry",
                        "allow": True,
                    },
                    {
                        "acltype": "subscribeLiteral",
                        "topic": "huahai/v1/devices/test/receipts",
                        "allow": True,
                    },
                    {
                        "acltype": "publishClientReceive",
                        "topic": "huahai/v1/devices/test/receipts",
                        "allow": True,
                    },
                ],
            )
            control.request(
                "createClient",
                username="test-device",
                clientid="test-device",
                password=device_password,
                roles=[{"rolename": "test-device"}],
            )
        finally:
            control.close()
        for service in module.SERVICES:
            client = helpers.Client(port, cert, service, files[service].read_text(), service)
            clients.append(client)
            assert client.reason == 0
        ingest, provision, expiry = clients
        assert ingest.subscribe("huahai/v1/devices/+/telemetry") == [1]
        assert ingest.subscribe("$CONTROL/dynamic-security/v1/response") == [135]
        assert ingest.publish("$CONTROL/dynamic-security/v1", "{}") == 135
        assert ingest.publish("huahai/v1/devices/any-node/receipts", "{}") < 128
        for control in (provision, expiry):
            assert control.subscribe("$CONTROL/dynamic-security/v1/response") == [1]
            assert control.subscribe("huahai/v1/devices/+/telemetry") == [135]
            assert control.publish("huahai/v1/devices/any-node/telemetry", "{}") == 135
        device = helpers.Client(port, cert, "test-device", device_password, "test-device")
        clients.append(device)
        assert device.subscribe("huahai/v1/devices/test/receipts") == [1]
        assert device.publish("huahai/v1/devices/test/telemetry", '{"test":1}') < 128
        helpers.wait(lambda: ("huahai/v1/devices/test/telemetry", b'{"test":1}') in ingest.messages)
        assert ingest.publish("huahai/v1/devices/test/receipts", '{"stored":true}') < 128
        helpers.wait(lambda: ("huahai/v1/devices/test/receipts", b'{"stored":true}') in device.messages)
        disabled = helpers.Client(port, cert, module.BOOTSTRAP, password, module.BOOTSTRAP)
        clients.append(disabled)
        assert disabled.reason != 0
    finally:
        for client in clients:
            client.close()
        try:
            subprocess.run(["docker", "logs", name], capture_output=True, timeout=20, check=False)
        finally:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=20, check=False)
