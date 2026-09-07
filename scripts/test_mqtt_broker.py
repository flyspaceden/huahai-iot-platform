"""Real loopback TLS/Dynamic Security tests. Never operates a cloud broker."""

from __future__ import annotations

import json
import secrets
import ssl
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "eclipse-mosquitto:2.0.22@sha256:212f89e1eaeb2c322d6441b64396e3346026674db8fa9c27beac293405c32b3c"


def run(*args, input=None):
    return subprocess.run(args, input=input, text=True, capture_output=True, check=True).stdout


class Client:
    def __init__(self, port, ca, username, password, client_id, protocol=mqtt.MQTTv5):
        self.connected = threading.Event()
        self.disconnected = threading.Event()
        self.messages = []
        self.pubs = {}
        self.subs = {}
        self.reason = None
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            protocol=protocol,
            reconnect_on_failure=False,
        )
        self.client.tls_set(ca_certs=str(ca), cert_reqs=ssl.CERT_REQUIRED)
        if username is not None:
            self.client.username_pw_set(username, password)
        self.client.on_connect = self.on_connect
        self.client.on_disconnect = lambda *args: self.disconnected.set()
        self.client.on_publish = lambda c, u, mid, reason, props: self.pubs.update({mid: reason.value})
        self.client.on_subscribe = lambda c, u, mid, reasons, props: self.subs.update(
            {mid: [r.value for r in reasons]}
        )
        self.client.on_message = lambda c, u, msg: self.messages.append((msg.topic, msg.payload))
        self.client.connect("localhost", port, keepalive=10)
        self.client.loop_start()
        assert self.connected.wait(8), "No CONNACK"

    def on_connect(self, c, u, flags, reason, props):
        self.reason = reason.value
        self.connected.set()

    def publish(self, topic, payload):
        info = self.client.publish(topic, payload, qos=1)
        wait(lambda: info.mid in self.pubs)
        return self.pubs[info.mid]

    def subscribe(self, topic):
        _, mid = self.client.subscribe(topic, qos=1)
        wait(lambda: mid in self.subs)
        return self.subs[mid]

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()


def wait(predicate):
    deadline = time.monotonic() + 8
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("Timed out waiting for explicit protocol evidence")
        time.sleep(0.02)


def main(integration_hook=None):
    name = "huahai-mqtt-test-" + secrets.token_hex(5)
    clients = []
    with tempfile.TemporaryDirectory(prefix="huahai-mqtt-") as directory:
        base = Path(directory)
        certs = base / "certs"
        data = base / "data"
        certs.mkdir()
        data.mkdir()
        test_conf = base / "mosquitto.conf"
        test_conf.write_text((ROOT / "deploy/mqtt/mosquitto.conf").read_text() + "\nlog_type debug\n")
        password = secrets.token_urlsafe(32)
        try:
            run(
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=DNS:localhost,IP:127.0.0.1",
                "-keyout",
                str(certs / "server.key"),
                "-out",
                str(certs / "server.crt"),
            )
            (certs / "ca.crt").write_bytes((certs / "server.crt").read_bytes())
            # Password goes through stdin, not argv. Suppress initialization output.
            run(
                "docker",
                "run",
                "--rm",
                "-i",
                "-v",
                f"{data}:/mosquitto/data",
                IMAGE,
                "mosquitto_ctrl",
                "dynsec",
                "init",
                "/mosquitto/data/dynamic-security.json",
                "provisioner",
                input=password + "\n" + password + "\n",
            )
            run(
                "docker",
                "run",
                "--rm",
                "-v",
                f"{base}:/state",
                IMAGE,
                "sh",
                "-c",
                "chown -R mosquitto:mosquitto /state/data /state/certs; "
                "chmod 700 /state/data; chmod 600 /state/certs/server.key",
            )
            run(
                "docker",
                "run",
                "-d",
                "--name",
                name,
                "--memory",
                "128m",
                "--cpus",
                "0.5",
                "--pids-limit",
                "64",
                "--security-opt",
                "no-new-privileges:true",
                "-p",
                "127.0.0.1::8883",
                "-v",
                f"{certs}:/mosquitto/certs:ro",
                "-v",
                f"{data}:/mosquitto/data",
                "-v",
                f"{test_conf}:/mosquitto/config/mosquitto.conf:ro",
                IMAGE,
            )
            port = int(run("docker", "port", name, "8883/tcp").strip().rsplit(":", 1)[1])
            deadline = time.monotonic() + 10
            while True:
                try:
                    admin = Client(port, certs / "ca.crt", "provisioner", password, "provisioner-test")
                    clients.append(admin)
                    break
                except ConnectionRefusedError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.1)
            assert admin.reason == 0
            assert admin.subscribe("$CONTROL/dynamic-security/v1/response") == [1]

            def control(command):
                before = len(admin.messages)
                assert (
                    admin.publish("$CONTROL/dynamic-security/v1", json.dumps({"commands": [command]})) < 128
                )
                wait(lambda: len(admin.messages) > before)
                response = json.loads(admin.messages[-1][1])["responses"][0]
                assert "error" not in response, "Dynamic security command failed"

            control(
                {
                    "command": "setDefaultACLAccess",
                    "acls": [
                        {"acltype": kind, "allow": False}
                        for kind in ("publishClientSend", "publishClientReceive", "subscribe", "unsubscribe")
                    ],
                }
            )
            passwords = {}
            for node in ("node-a", "node-b"):
                passwords[node] = secrets.token_urlsafe(32)
                topic = f"huahai/v1/devices/{node}"
                control(
                    {
                        "command": "createRole",
                        "rolename": node,
                        "acls": [
                            {"acltype": "publishClientSend", "topic": topic + "/telemetry", "allow": True},
                            {"acltype": "publishClientSend", "topic": topic + "/status", "allow": True},
                            {"acltype": "subscribeLiteral", "topic": topic + "/receipts", "allow": True},
                            {"acltype": "publishClientReceive", "topic": topic + "/receipts", "allow": True},
                        ],
                    }
                )
                control(
                    {
                        "command": "createClient",
                        "username": node,
                        "clientid": node,
                        "password": passwords[node],
                        "roles": [{"rolename": node}],
                    }
                )
            a = Client(port, certs / "ca.crt", "node-a", passwords["node-a"], "node-a")
            clients.append(a)
            assert a.reason == 0
            assert a.publish("huahai/v1/devices/node-a/telemetry", "{}") < 128
            assert a.subscribe("huahai/v1/devices/node-a/receipts") == [1]
            assert a.publish("huahai/v1/devices/node-b/telemetry", "{}") == 135
            assert a.subscribe("huahai/v1/devices/node-b/receipts") == [135]
            assert a.subscribe("huahai/#") == [135]
            assert a.publish("$CONTROL/dynamic-security/v1", "{}") == 135
            for username, secret, client_id in (
                (None, None, "anonymous"),
                ("node-a", "wrong-password", "node-a"),
                ("node-b", passwords["node-b"], "node-a"),
            ):
                denied = Client(port, certs / "ca.crt", username, secret, client_id)
                clients.append(denied)
                assert denied.reason >= 128
            assert not a.disconnected.is_set(), "Impersonation disconnected legitimate client"
            assert a.publish("huahai/v1/devices/node-a/telemetry", "{}") < 128
            # Separate application identity: no provisioning authority, exact topic scope.
            receipt_topic = "huahai/v1/devices/node-a/receipts"
            telemetry_topic = "huahai/v1/devices/node-a/telemetry"
            control(
                {
                    "command": "createRole",
                    "rolename": "adapter",
                    "acls": [
                        {"acltype": "publishClientSend", "topic": receipt_topic, "allow": True},
                        {
                            "acltype": "subscribePattern",
                            "topic": "huahai/v1/devices/+/telemetry",
                            "allow": True,
                        },
                        {
                            "acltype": "publishClientReceive",
                            "topic": "huahai/v1/devices/+/telemetry",
                            "allow": True,
                        },
                    ],
                }
            )
            adapter_password = secrets.token_urlsafe(32)
            control(
                {
                    "command": "createClient",
                    "username": "adapter",
                    "clientid": "adapter",
                    "password": adapter_password,
                    "roles": [{"rolename": "adapter"}],
                }
            )
            adapter = Client(port, certs / "ca.crt", "adapter", adapter_password, "adapter")
            clients.append(adapter)
            assert adapter.subscribe(telemetry_topic) == [1]
            marker = secrets.token_hex(8).encode()
            assert a.publish(telemetry_topic, marker) < 128
            wait(lambda: (telemetry_topic, marker) in adapter.messages)
            assert adapter.publish(receipt_topic, marker) < 128
            wait(lambda: (receipt_topic, marker) in a.messages)
            assert adapter.publish("$CONTROL/dynamic-security/v1", "{}") == 135
            if integration_hook is not None:
                adapter.close()
                clients.remove(adapter)
                integration_hook(
                    port,
                    certs / "ca.crt",
                    device_client=a,
                    adapter_username="adapter",
                    adapter_password=adapter_password,
                    control=control,
                )
                # Hooks must stop their runner before returning; restore the probe
                # for the subsequent MQTT 3.1.1 delivery/revocation checks.
                adapter = Client(port, certs / "ca.crt", "adapter", adapter_password, "adapter")
                clients.append(adapter)
                assert adapter.subscribe(telemetry_topic) == [1]
            control({"command": "disableClient", "username": "node-a"})
            assert a.disconnected.wait(8), "Revocation did not disconnect existing session"
            denied = Client(port, certs / "ca.crt", "node-a", passwords["node-a"], "node-a")
            clients.append(denied)
            assert denied.reason >= 128
            control({"command": "enableClient", "username": "node-a"})
            legacy = Client(port, certs / "ca.crt", "node-a", passwords["node-a"], "node-a", mqtt.MQTTv311)
            clients.append(legacy)
            assert legacy.reason == 0
            assert legacy.subscribe(receipt_topic) == [1]
            assert legacy.subscribe("huahai/v1/devices/node-b/receipts") == [128]
            assert legacy.subscribe("huahai/#") == [128]
            marker311 = secrets.token_hex(8).encode()
            assert legacy.publish(telemetry_topic, marker311) == 0
            wait(lambda: (telemetry_topic, marker311) in adapter.messages)
            assert adapter.publish(receipt_topic, marker311) < 128
            wait(lambda: (receipt_topic, marker311) in legacy.messages)
            # MQTT 3.1.1 PUBACK has no denial reason. Require explicit Broker deny log.
            before_logs = subprocess.run(["docker", "logs", name], text=True, capture_output=True, check=True)
            denied_before = (before_logs.stdout + before_logs.stderr).count("Denied PUBLISH from node-a")
            legacy.publish("huahai/v1/devices/node-b/telemetry", marker311)
            logs = subprocess.run(["docker", "logs", name], text=True, capture_output=True, check=True)
            assert (logs.stdout + logs.stderr).count("Denied PUBLISH from node-a") > denied_before
            impostor311 = Client(
                port, certs / "ca.crt", "node-b", passwords["node-b"], "node-a", mqtt.MQTTv311
            )
            clients.append(impostor311)
            assert impostor311.reason >= 128
            assert not legacy.disconnected.is_set()
            assert legacy.publish(telemetry_topic, marker311) == 0
            control({"command": "disableClient", "username": "node-a"})
            assert legacy.disconnected.wait(8)
            revoked311 = Client(
                port, certs / "ca.crt", "node-a", passwords["node-a"], "node-a", mqtt.MQTTv311
            )
            clients.append(revoked311)
            assert revoked311.reason >= 128
            print(
                "PASS TLS verified; authenticated own-topic publish/subscribe; "
                "explicit PUBACK/SUBACK ACL denials; anonymous/wrong-password/client-ID rejected; "
                "victim stays connected; bidirectional adapter/device delivery; "
                "revoke disconnects and blocks reconnect; MQTT 3.1.1 positive delivery, "
                "SUBACK denial, publish Broker-deny log, Client-ID binding and revocation"
            )
        finally:
            for client in clients:
                client.close()
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


if __name__ == "__main__":
    main()
