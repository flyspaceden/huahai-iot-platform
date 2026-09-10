import copy
import importlib.util
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


m = load("mqtt_stage_b_switch")
ATTEMPT = "20260909T120000Z-1234abcd"


def info(new=False):
    conf = str(m.ETC / ("mosquitto-stage-b.conf" if new else "mosquitto-step1.conf"))
    labels = {
        "com.huahai.service": "mqtt-broker",
        "com.huahai.deployment-stage": "stage-b-private" if new else "step1-loopback",
    }
    if new:
        labels["com.huahai.stage-b-attempt"] = ATTEMPT
    return {
        "Id": "d" * 64 if new else m.OLD_ID,
        "Name": "/" + m.NAME,
        "Image": m.IMAGE,
        "ConfigImage": m.IMAGE,
        "User": "1883:1883",
        "Labels": labels,
        "HostConfig": {
            "PortBindings": {
                "8883/tcp": [
                    {
                        "HostIp": "172.17.228.115" if new else "127.0.0.1",
                        "HostPort": "8883" if new else "18883",
                    }
                ]
            },
            "Memory": 128 * 1024**2,
            "NanoCpus": 500000000,
            "PidsLimit": 64,
            "Privileged": False,
            "SecurityOpt": ["no-new-privileges:true"],
            "RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0},
            "NetworkMode": "bridge",
        },
        "Mounts": [
            {"Destination": dest, "Source": src, "Type": "bind", "RW": rw}
            for dest, src, rw in [
                ("/mosquitto/config/mosquitto.conf", conf, False),
                ("/mosquitto/certs", str(m.CERTS), False),
                ("/mosquitto/data", "/data/huahai-mqtt/broker-data", True),
            ]
        ]
        + [
            {
                "Destination": "/mosquitto/log",
                "Source": "/var/lib/docker/volumes/" + m.LOG_VOLUME + "/_data",
                "Type": "volume",
                "RW": True,
                "Driver": "local",
                "Name": m.LOG_VOLUME,
            }
        ],
        "State": {"Running": not new, "Status": "created" if new else "running", "Pid": 0 if new else 10},
    }


@pytest.mark.parametrize("new", [False, True])
def test_exact_identity(new):
    value = info(new)
    assert m.validate_container(value, new=new, attempt=ATTEMPT, expected_id=value["Id"]) == value["Id"]


@pytest.mark.parametrize(
    "bad",
    [
        "id",
        "image",
        "root",
        "label",
        "public",
        "memory",
        "privileged",
        "extra_mount",
        "writable_certs",
        "log",
        "network",
    ],
)
def test_identity_drift_refused(bad):
    value = info(True)
    if bad == "id":
        value["Id"] = "e" * 64
    elif bad == "image":
        value["Image"] = "another"
    elif bad == "root":
        value["User"] = "0:0"
    elif bad == "label":
        value["Labels"]["com.huahai.stage-b-attempt"] = "another"
    elif bad == "public":
        value["HostConfig"]["PortBindings"]["8883/tcp"][0]["HostIp"] = "0.0.0.0"
    elif bad == "memory":
        value["HostConfig"]["Memory"] = 0
    elif bad == "privileged":
        value["HostConfig"]["Privileged"] = True
    elif bad == "extra_mount":
        value["Mounts"].append(copy.deepcopy(value["Mounts"][0]))
    elif bad == "writable_certs":
        value["Mounts"][1]["RW"] = True
    elif bad == "log":
        value["Mounts"][3]["Name"] = "foreign"
    else:
        value["HostConfig"]["NetworkMode"] = "host"
    with pytest.raises(m.Refused):
        m.validate_container(value, new=True, attempt=ATTEMPT, expected_id="d" * 64)


@pytest.fixture
def scene(tmp_path, monkeypatch):
    for key, rel in [
        ("STAGE", "stage"),
        ("ETC", "etc"),
        ("CERTS", "certs"),
        ("RECEIVER", "receiver"),
        ("STATE", "backups/switch"),
        ("HOSTS", "hosts"),
    ]:
        monkeypatch.setattr(m, key, tmp_path / rel)
    for p in (m.STAGE, m.ETC, m.CERTS, m.RECEIVER, m.STATE.parent):
        p.mkdir(parents=True)
    f = load("mqtt_stage_b_receiver_update")
    t = load("mqtt_stage_b_transport")
    monkeypatch.setattr(f, "trusted", lambda p, directory=False: Path(p).lstat())
    original_proof = f.proof
    monkeypatch.setattr(f, "proof", lambda value: dict(original_proof(value), uid=0, gid=0))
    monkeypatch.setattr(m.time, "sleep", lambda seconds: None)
    old_env = (
        b"HUAI_ENV=test\nHUAI_MQTT_HOST=localhost\nHUAI_MQTT_PORT=18883\n"
        b"HUAI_MQTT_CA_FILE=/etc/huahai-mqtt/TEST_ONLY-ca.crt\n"
    )
    for n in m.ENVFILES:
        (m.ETC / n).write_bytes(old_env)
        (m.ETC / n).chmod(0o600)
    m.HOSTS.write_bytes(b"127.0.0.1 localhost\n")
    m.HOSTS.chmod(0o644)
    (m.STAGE / "mosquitto-stage-b.conf").write_bytes(b"fixed-conf")
    monkeypatch.setattr(m, "secure_bytes", lambda p, *a, **k: Path(p).read_bytes())
    sw = m.Switch(ATTEMPT, f, t)
    before = {p: f.snapshot(p) for p in [*(m.ETC / n for n in m.ENVFILES), m.HOSTS]}
    units = {u: True for u in (*m.TIMERS, *m.SERVICES)}
    monkeypatch.setattr(sw, "check", lambda: (before, units.copy(), "a" * 64))
    containers = {m.OLD_ID: info(False)}
    calls = []

    def lookup(ref, optional=False):
        matches = [v for k, v in containers.items() if k == ref or v["Name"] == "/" + ref]
        if not matches:
            if optional:
                return None
            raise m.Refused("MISSING_CONTAINER")
        return copy.deepcopy(matches[0])

    def run(argv, **kwargs):
        calls.append(argv)
        if argv[:2] == ["docker", "create"]:
            containers["d" * 64] = info(True)
            return b"d" * 64
        if argv[:2] == ["docker", "rename"]:
            containers[argv[2]]["Name"] = "/" + argv[3]
        elif argv[:2] == ["docker", "stop"]:
            containers[argv[-1]]["State"].update(Running=False, Status="exited", Pid=0)
        elif argv[:2] == ["docker", "start"]:
            containers[argv[-1]]["State"].update(Running=True, Status="running", Pid=11)
        elif argv[:2] == ["systemctl", "stop"]:
            units[argv[2]] = False
        elif argv[:2] == ["systemctl", "start"]:
            for unit in argv[2:]:
                units[unit] = True
        elif argv[:2] == ["systemctl", "show"]:
            if "LoadState" in argv:
                state = "active" if units[argv[2]] else "inactive"
                result = f"LoadState=loaded\nActiveState={state}\n".encode()
                if argv[2] in m.SERVICES:
                    result += b"MainPID=0\nControlPID=0\n"
                return result
            return (
                b"MainPID=42\nNRestarts=0\nActiveState=active\n"
                if argv[2] == m.SERVICES[0]
                else b"Result=success\nExecMainStatus=0\n"
            )
        return b""

    monkeypatch.setattr(m, "container", lookup)
    monkeypatch.setattr(m, "run", run)
    monkeypatch.setattr(sw, "units", lambda: units.copy())
    monkeypatch.setattr(sw, "healthy", lambda: None)
    monkeypatch.setattr(sw, "formal_fingerprint", lambda i: "b" * 64)
    monkeypatch.setattr(m, "tls_fingerprint", lambda *a: "a" * 64)
    monkeypatch.setattr(m.socket, "gethostbyname", lambda n: "172.17.228.115")
    return sw, containers, calls, old_env


def test_prepare_preserves_old_without_starting_new(scene):
    sw, containers, calls, _ = scene
    assert sw.prepare()["services_started"] is False
    assert containers[m.OLD_ID]["Name"] == "/" + sw.oldname
    assert containers[m.OLD_ID]["State"]["Running"] is False
    assert containers["d" * 64]["State"]["Status"] == "created"
    assert not any(c[:2] == ["docker", "start"] for c in calls)
    argv = next(c for c in calls if c[:2] == ["docker", "create"])
    assert argv[argv.index("--publish") + 1] == "172.17.228.115:8883:8883"
    assert "--privileged" not in argv and not any("0.0.0.0:" in c for c in argv)
    assert argv[argv.index("--pull") + 1] == "never" and argv[argv.index("--platform") + 1] == "linux/amd64"


def test_finish_changes_only_transport_then_starts_services(scene):
    sw, containers, calls, old_env = scene
    sw.prepare()
    containers["d" * 64]["State"]["Running"] = True
    assert sw.finish()["real_device_verified"] is False
    for n in m.ENVFILES:
        raw = (m.ETC / n).read_bytes()
        assert b"HUAI_ENV=test" in raw and b"HUAI_MQTT_HOST=iot-admin.huahainongke.com" in raw
    assert not any(c[:2] == ["docker", "start"] for c in calls)
    assert not any(
        c[0] == "systemctl" and any(u in ("huahai-iot", "huahai-iot-admin") for u in c[2:]) for c in calls
    )
    with pytest.raises(m.Refused):
        sw.finish()


def test_rollback_preserves_new_and_restores_old(scene):
    sw, containers, calls, old_env = scene
    sw.prepare()
    containers["d" * 64]["State"]["Running"] = True
    sw.finish()
    assert sw.rollback()["status"] == "PRIVATE_SWITCH_ROLLED_BACK"
    assert (
        containers["d" * 64]["Name"] == "/" + sw.failedname and not containers["d" * 64]["State"]["Running"]
    )
    assert containers[m.OLD_ID]["Name"] == "/" + m.NAME and containers[m.OLD_ID]["State"]["Running"]
    for n in m.ENVFILES:
        assert (m.ETC / n).read_bytes() == old_env
    assert not any(c[:2] in (["docker", "rm"], ["docker", "volume"]) for c in calls)


def test_transport_conflict_no_overwrite(scene):
    sw, containers, calls, _ = scene
    sw.prepare()
    target = m.ETC / m.ENVFILES[0]
    target.write_bytes(b"concurrent")
    with pytest.raises(m.Refused, match="TRANSPORT_DRIFT"):
        sw.finish()
    assert target.read_bytes() == b"concurrent"


@pytest.mark.parametrize("state", ["active", "activating", "deactivating", "reloading"])
def test_finish_refuses_services_restarted_between_phases(scene, monkeypatch, state):
    sw, _, _, old_env = scene
    sw.prepare()
    original = m.run

    def run(argv, **kwargs):
        if argv[:3] == ["systemctl", "show", m.SERVICES[0]] and "LoadState" in argv:
            return f"LoadState=loaded\nActiveState={state}\nMainPID=1\nControlPID=0\n".encode()
        return original(argv, **kwargs)

    monkeypatch.setattr(m, "run", run)
    with pytest.raises(m.Refused, match="MQTT_UNEXPECTED_RUNNING"):
        sw.finish()
    assert not (sw.journal / "finish-started.json").exists()
    assert (m.ETC / m.ENVFILES[0]).read_bytes() == old_env


def test_unknown_create_result_resolved_without_recreate(scene):
    sw, containers, calls, _ = scene
    sw.prepare()
    (sw.journal / "new-container.json").unlink()
    count = sum(c[:2] == ["docker", "create"] for c in calls)
    assert sw.new_id() == "d" * 64
    assert sum(c[:2] == ["docker", "create"] for c in calls) == count
    containers["d" * 64]["Labels"]["com.huahai.stage-b-attempt"] = "wrong"
    with pytest.raises(m.Refused):
        sw.new_id()


def test_final_tls_failure_no_transport_write(scene, monkeypatch):
    sw, containers, calls, old = scene
    sw.prepare()
    monkeypatch.setattr(sw, "formal_fingerprint", lambda i: (_ for _ in ()).throw(m.Refused("TLS_FAILURE")))
    with pytest.raises(m.Refused):
        sw.finish()
    assert (m.ETC / m.ENVFILES[0]).read_bytes() == old
    assert not (sw.journal / "finish-started.json").exists()


@pytest.mark.parametrize("phase", ["finish", "rollback"])
@pytest.mark.parametrize("mutation", ["inode", "mode"])
def test_same_bytes_unknown_inode_or_mode_refused(scene, phase, mutation):
    sw, containers, calls, old = scene
    sw.prepare()
    if phase == "rollback":
        sw.finish()
    target = m.ETC / m.ENVFILES[0]
    if mutation == "inode":
        replacement = target.with_suffix(".new")
        replacement.write_bytes(target.read_bytes())
        replacement.chmod(0o600)
        os.replace(replacement, target)
    else:
        target.chmod(0o400)
    with pytest.raises(m.Refused, match="TRANSPORT_DRIFT"):
        getattr(sw, phase)()


def test_oneshots_once_before_timers_and_stability_window(scene):
    sw, containers, calls, _ = scene
    sw.prepare()
    sw.finish()
    starts = [c for c in calls if c[:2] == ["systemctl", "start"]]
    assert starts == [
        ["systemctl", "start", m.SERVICES[0]],
        ["systemctl", "start", m.SERVICES[1]],
        ["systemctl", "start", m.SERVICES[2]],
        ["systemctl", "start", *m.TIMERS],
    ]
    probes = [c for c in calls if c[:3] == ["systemctl", "show", m.SERVICES[0]] and "NRestarts" in c]
    assert len(probes) == 18


def test_ingest_restart_fails_acceptance(scene, monkeypatch):
    sw, containers, calls, _ = scene
    sw.prepare()
    values = iter([{"pid": 1}, {"pid": 2}])
    monkeypatch.setattr(sw, "ingest_process", lambda: next(values))
    with pytest.raises(m.Refused, match="INGEST_RESTART"):
        sw.finish()
    assert not (sw.journal / "finished.json").exists()
