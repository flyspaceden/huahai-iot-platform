"""Bounded Stage B private-listener switch. No certificate transfer/public ports.

Each mutating phase is one-shot. After interruption inspect durable evidence and
use explicit rollback; never repeat prepare/create or guess a container ID.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import socket
import ssl
import stat
import subprocess
import time
import types
import urllib.request
from pathlib import Path

STAGE = Path("/root/huahai-mqtt-stage-b-256798b")
HELPER_SHA = "8868a925eed550b204584fb1e8efd290c19bc51a9fc1e11fe8c96ce6cc48c115"
TRANSPORT_SHA = "95dccfcd84dbab090738eed276b7cf7099f0374563697b153a035560d9225d9a"
CONF_SHA = "3778fa237fa3a10206434ff11ca98463423f17d28431c018f512e0e92b0f928e"
OLD_ID = "6e559155a21db0b25605f81166af1322bf1b12ac9f4760fc55b063fc66651e93"
IMAGE = "sha256:fea15f5ae5618af61bdc660d0b498b51012ee11c55272bcf47a52494d7730273"
LOG_VOLUME = "5e1836cc08318f48e3a451525b7fdac7f53c0ce8d2810631493860c3ae007bc6"
NAME = "huahai-mqtt-broker"
ETC = Path("/etc/huahai-mqtt")
CERTS = Path("/data/huahai-mqtt/certificates")
RECEIVER = Path("/opt/huahai-mqtt-certificate")
STATE = Path("/data/backups/huahai-mqtt-stage-b-switch")
LOCK = Path("/run/huahai-mqtt-certificate-receiver.lock")
HOSTS = Path("/etc/hosts")
ENVFILES = ("ingest.env", "approval-provisioner.env", "provisioner.env")
TIMERS = ("huahai-mqtt-provision.timer", "huahai-mqtt-expiry.timer")
SERVICES = ("huahai-mqtt-ingest.service", "huahai-mqtt-provision.service", "huahai-mqtt-expiry.service")


class Refused(Exception):
    pass


def need(condition, code):
    if not condition:
        raise Refused(code)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def secure_bytes(path, expected=None, certificate_chain=False):
    """Bootstrap before importing reviewed helpers; no symlink or group writes."""
    path = Path(path)
    need(path.is_absolute() and ".." not in path.parts, "UNSAFE_PATH")
    for p in [*reversed(path.parents), path]:
        s = p.lstat()
        owner_ok = (
            (
                s.st_uid == 1883
                and s.st_gid == 1883
                and stat.S_IMODE(s.st_mode) == 0o400
                and p.name == "fullchain.pem"
            )
            if certificate_chain and p == path
            else s.st_uid == 0
        )
        need(owner_ok and not stat.S_ISLNK(s.st_mode) and not s.st_mode & 0o022, "UNTRUSTED_PATH")
        if p != path:
            need(stat.S_ISDIR(s.st_mode), "UNTRUSTED_PARENT")
    need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size <= 1024 * 1024, "UNSAFE_FILE")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        need(os.fstat(stream.fileno()) == s, "READ_RACE")
        raw = stream.read(1024 * 1024 + 1)
        after = os.fstat(stream.fileno())
        fields = (
            "st_dev",
            "st_ino",
            "st_uid",
            "st_gid",
            "st_mode",
            "st_nlink",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        need(all(getattr(after, k) == getattr(s, k) for k in fields), "READ_RACE")
    need(len(raw) <= 1024 * 1024 and (expected is None or digest(raw) == expected), "FILE_DIGEST")
    return raw


def module(path, expected):
    raw = secure_bytes(path, expected)
    value = types.ModuleType("approved_" + Path(path).stem)
    exec(compile(raw, str(path), "exec"), value.__dict__)
    return value


def dependencies():
    return module(STAGE / "mqtt_stage_b_receiver_update.py", HELPER_SHA), module(
        STAGE / "mqtt_stage_b_transport.py", TRANSPORT_SHA
    )


def run(argv, timeout=30, optional=False):
    result = subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        check=False,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
        cwd="/",
    )
    if optional and result.returncode:
        return None
    need(result.returncode == 0 and len(result.stdout) <= 1024 * 1024, "COMMAND_FAILED")
    return result.stdout


def container(ref, optional=False):
    # Deliberately omit Env; only required identity/security/transport fields.
    template = (
        '{"Id":{{json .Id}},"Name":{{json .Name}},"Image":{{json .Image}},'
        '"User":{{json .Config.User}},"ConfigImage":{{json .Config.Image}},'
        '"Labels":{{json .Config.Labels}},"HostConfig":{{json .HostConfig}},'
        '"Mounts":{{json .Mounts}},"State":{{json .State}}}'
    )
    raw = run(["docker", "inspect", "--format", template, ref], optional=optional)
    return None if raw is None else json.loads(raw)


def validate_container(info, *, new, attempt, expected_id=None, running=None):
    need(isinstance(info, dict) and re.fullmatch("[a-f0-9]{64}", info.get("Id", "")), "INVALID_CONTAINER_ID")
    need(expected_id is None or info["Id"] == expected_id, "CONTAINER_REPLACED")
    h = info["HostConfig"]
    labels = info["Labels"] or {}
    need(
        info["Image"] == IMAGE and info["ConfigImage"] == IMAGE and info["User"] == "1883:1883",
        "IMAGE_OR_USER",
    )
    need(labels.get("com.huahai.service") == "mqtt-broker", "BROKER_LABEL")
    if new:
        need(
            labels.get("com.huahai.deployment-stage") == "stage-b-private"
            and labels.get("com.huahai.stage-b-attempt") == attempt,
            "ATTEMPT_LABEL",
        )
    else:
        need(labels.get("com.huahai.deployment-stage") == "step1-loopback", "OLD_STAGE_LABEL")
    address = ("172.17.228.115", "8883") if new else ("127.0.0.1", "18883")
    need(h["PortBindings"] == {"8883/tcp": [{"HostIp": address[0], "HostPort": address[1]}]}, "PORT_MAPPING")
    need(
        h["Memory"] == 128 * 1024**2
        and h["NanoCpus"] == 500000000
        and h["PidsLimit"] == 64
        and not h["Privileged"]
        and h["SecurityOpt"] == ["no-new-privileges:true"]
        and h["RestartPolicy"] == {"Name": "unless-stopped", "MaximumRetryCount": 0},
        "RESOURCE_SECURITY",
    )
    networks = ("default", "bridge") if new else ("default", "bridge", "huahai-mqtt-step1_default")
    need(
        not h.get("Devices")
        and not h.get("CapAdd")
        and h.get("NetworkMode") in networks
        and not h.get("PidMode")
        and h.get("IpcMode") != "host",
        "EXTRA_HOST_ACCESS",
    )
    mounts = info["Mounts"]
    need(len(mounts) == 4 and len({x["Destination"] for x in mounts}) == 4, "MOUNT_COUNT")
    mapped = {x["Destination"]: x for x in mounts}
    conf = str(ETC / ("mosquitto-stage-b.conf" if new else "mosquitto-step1.conf"))
    for dest, src, rw in [
        ("/mosquitto/config/mosquitto.conf", conf, False),
        ("/mosquitto/certs", str(CERTS), False),
        ("/mosquitto/data", "/data/huahai-mqtt/broker-data", True),
    ]:
        m = mapped.get(dest, {})
        need(m.get("Type") == "bind" and m.get("Source") == src and m.get("RW") is rw, "BIND_MISMATCH")
    log = mapped.get("/mosquitto/log", {})
    need(
        log.get("Type") == "volume"
        and log.get("Driver") == "local"
        and log.get("Name") == LOG_VOLUME
        and log.get("Source") == "/var/lib/docker/volumes/" + LOG_VOLUME + "/_data"
        and log.get("RW") is True,
        "LOG_VOLUME_MISMATCH",
    )
    if running is not None:
        need(info["State"]["Running"] is running, "RUNNING_STATE")
    return info["Id"]


def tls_fingerprint(host, port, hostname, ca):
    context = ssl.create_default_context(cafile=str(ca))
    with (
        socket.create_connection((host, port), timeout=5) as raw,
        context.wrap_socket(raw, server_hostname=hostname) as tls,
    ):
        return digest(tls.getpeercert(binary_form=True))


class Switch:
    def __init__(self, attempt, fs, transport):
        need(bool(re.fullmatch(r"\d{8}T\d{6}Z-[a-f0-9]{8}", attempt)), "ATTEMPT")
        self.attempt = attempt
        self.fs = fs
        self.transport = transport
        self.journal = STATE / attempt
        self.oldname = NAME + "-pre-stage-b-" + attempt
        self.failedname = NAME + "-failed-stage-b-" + attempt

    def write(self, name, value):
        self.fs.exclusive(self.journal / name, json.dumps(value, sort_keys=True).encode(), 0o600)

    def read(self, name):
        return self.fs.strict_json(self.fs.snapshot(self.journal / name)["data"])

    def units(self):
        return {
            u: run(["systemctl", "is-active", u], optional=True) == b"active\n" for u in (*TIMERS, *SERVICES)
        }

    def healthy(self):
        for u in ("huahai-iot", "huahai-iot-admin"):
            need(run(["systemctl", "is-active", u]) == b"active\n", "ORIGINAL_SERVICE_UNHEALTHY")
        for port in (8080, 8081):
            with urllib.request.urlopen("http://127.0.0.1:" + str(port) + "/readyz", timeout=5) as response:
                need(response.status == 200, "ORIGINAL_READY_FAILED")

    def check(self):
        f = self.fs
        f.trusted(ETC, directory=True)
        f.trusted(STATE.parent, directory=True)
        if os.path.lexists(STATE):
            need(not f.trusted(STATE, directory=True).st_mode & 0o077, "JOURNAL_ROOT_MODE")
        need(not os.path.lexists(self.journal), "ATTEMPT_EXISTS")
        need(
            not os.path.lexists(CERTS / "current") and not os.path.lexists(CERTS / "state.json"),
            "NOT_FIRST_DELIVERY",
        )
        for directory in (CERTS, CERTS / "local"):
            s = directory.lstat()
            need(
                stat.S_ISDIR(s.st_mode)
                and s.st_uid == 0
                and s.st_gid == 1883
                and stat.S_IMODE(s.st_mode) == 0o750,
                "CERTIFICATE_DIRECTORY_LAYOUT",
            )
        for name, expected in f.NEW.items():
            need(digest(f.snapshot(RECEIVER / name)["data"]) == expected, "RECEIVER_SOURCE_DRIFT")
        config = f.snapshot(ETC / "certificate-receiver.json", 4096)
        need(
            stat.S_IMODE(config["stat"].st_mode) == 0o600 and f.valid_config(config["data"]),
            "RECEIVER_CONFIG",
        )
        secure_bytes(STAGE / "mosquitto-stage-b.conf", CONF_SHA)
        need(not os.path.lexists(ETC / "mosquitto-stage-b.conf"), "CONFIG_ALREADY_STAGED")
        before = {}
        for path in [*(ETC / n for n in ENVFILES), HOSTS]:
            value = f.snapshot(path, 65536 if path != HOSTS else 1024 * 1024)
            need(
                stat.S_IMODE(value["stat"].st_mode) == (0o600 if path != HOSTS else 0o644),
                "TRANSPORT_FILE_MODE",
            )
            before[path] = value
            if path == HOSTS:
                self.transport.prepare_hosts(value["data"])
            else:
                self.transport.prepare_service_environment(value["data"])
        validate_container(
            container(OLD_ID), new=False, attempt=self.attempt, expected_id=OLD_ID, running=True
        )
        need(container(NAME)["Id"] == OLD_ID, "OLD_NAME_DRIFT")
        need(
            container(self.oldname, optional=True) is None
            and container(self.failedname, optional=True) is None,
            "BACKUP_NAME_OCCUPIED",
        )
        volume = json.loads(run(["docker", "volume", "inspect", LOG_VOLUME]))
        need(
            len(volume) == 1
            and volume[0]["Name"] == LOG_VOLUME
            and volume[0]["Driver"] == "local"
            and volume[0]["Scope"] == "local"
            and volume[0].get("Options") in (None, {})
            and volume[0]["Mountpoint"] == "/var/lib/docker/volumes/" + LOG_VOLUME + "/_data",
            "VOLUME_DRIVER",
        )
        secure_bytes("/etc/ssl/certs/ca-certificates.crt")
        old_leaf = tls_fingerprint("127.0.0.1", 18883, "localhost", ETC / "TEST_ONLY-ca.crt")
        units = self.units()
        need(units[SERVICES[0]] and all(units[t] for t in TIMERS), "MQTT_NOT_RUNNING")
        self.healthy()
        return before, units, old_leaf

    def stop_mqtt(self):
        for unit in (*TIMERS, *SERVICES):
            run(["systemctl", "stop", unit], timeout=210)
        need(not any(self.units().values()), "MQTT_STOP_FAILED")

    def prepare(self):
        before, units, old_leaf = self.check()
        f = self.fs
        if not STATE.exists():
            STATE.mkdir(mode=0o700)
            f.syncdir(STATE.parent)
        self.journal.mkdir(mode=0o700)
        f.syncdir(STATE)
        self.write(
            "prepare-started.json", {"attempt": self.attempt, "nonce": os.urandom(16).hex(), "old_id": OLD_ID}
        )
        record = {}
        for index, (path, value) in enumerate(before.items()):
            f.exclusive(self.journal / ("before-" + str(index)), value["data"], 0o600)
            record[str(path)] = {"backup": "before-" + str(index), "proof": f.proof(value)}
        self.write("backup.json", {"files": record, "units": units, "old_leaf": old_leaf})
        for path, value in before.items():
            f.same(path, value)
        raw = secure_bytes(STAGE / "mosquitto-stage-b.conf", CONF_SHA)
        self.write("config-intent.json", {"sha256": CONF_SHA})
        f.exclusive(ETC / "mosquitto-stage-b.conf", raw, 0o644)
        self.write("stop-intent.json", {"old_id": OLD_ID})
        self.stop_mqtt()
        validate_container(container(OLD_ID), new=False, attempt=self.attempt, expected_id=OLD_ID)
        run(["docker", "stop", "--time", "15", OLD_ID])
        validate_container(
            container(OLD_ID), new=False, attempt=self.attempt, expected_id=OLD_ID, running=False
        )
        self.write("rename-intent.json", {"old_id": OLD_ID, "backup_name": self.oldname})
        run(["docker", "rename", OLD_ID, self.oldname])
        need(
            container(self.oldname)["Id"] == OLD_ID and container(NAME, optional=True) is None,
            "RENAME_FAILED",
        )
        self.write("create-intent.json", {"attempt": self.attempt, "image": IMAGE})
        run(self.create_argv())
        info = container(NAME)
        identifier = validate_container(info, new=True, attempt=self.attempt, running=False)
        need(info["State"]["Status"] == "created" and info["State"]["Pid"] == 0, "NEW_ALREADY_STARTED")
        self.write("new-container.json", {"id": identifier})
        self.write("prepared.json", {"status": "PRIVATE_BROKER_PREPARED", "id": identifier})
        return {"status": "PRIVATE_BROKER_PREPARED", "services_started": False}

    def create_argv(self):
        return [
            "docker",
            "create",
            "--pull",
            "never",
            "--platform",
            "linux/amd64",
            "--name",
            NAME,
            "--user",
            "1883:1883",
            "--label",
            "com.huahai.service=mqtt-broker",
            "--label",
            "com.huahai.deployment-stage=stage-b-private",
            "--label",
            "com.huahai.stage-b-attempt=" + self.attempt,
            "--publish",
            "172.17.228.115:8883:8883",
            "--mount",
            "type=bind,src="
            + str(ETC / "mosquitto-stage-b.conf")
            + ",dst=/mosquitto/config/mosquitto.conf,readonly",
            "--mount",
            "type=bind,src=" + str(CERTS) + ",dst=/mosquitto/certs,readonly",
            "--mount",
            "type=bind,src=/data/huahai-mqtt/broker-data,dst=/mosquitto/data",
            "--mount",
            "type=volume,src=" + LOG_VOLUME + ",dst=/mosquitto/log",
            "--memory",
            "128m",
            "--cpus",
            "0.5",
            "--pids-limit",
            "64",
            "--security-opt",
            "no-new-privileges:true",
            "--restart",
            "unless-stopped",
            IMAGE,
        ]

    def new_id(self):
        if (self.journal / "new-container.json").exists():
            record = self.read("new-container.json")
            need(set(record) == {"id"}, "NEW_RECORD")
            identifier = record["id"]
            validate_container(container(identifier), new=True, attempt=self.attempt, expected_id=identifier)
            return identifier
        # Only resolve an uncertain create once by exact server-owned labels;
        # never issue docker create a second time.
        need((self.journal / "create-intent.json").exists(), "NO_CREATE_INTENT")
        info = container(NAME, optional=True)
        if info is None:
            return None
        return validate_container(info, new=True, attempt=self.attempt)

    def read_backup(self):
        need(not self.fs.trusted(self.journal, directory=True).st_mode & 0o077, "JOURNAL_MODE")
        source = self.read("prepare-started.json")
        need(
            set(source) == {"attempt", "nonce", "old_id"}
            and source["attempt"] == self.attempt
            and source["old_id"] == OLD_ID
            and re.fullmatch("[a-f0-9]{32}", source["nonce"]),
            "SOURCE_RECORD",
        )
        backup = self.read("backup.json")
        paths = [*(ETC / n for n in ENVFILES), HOSTS]
        need(
            set(backup) == {"files", "units", "old_leaf"} and set(backup["files"]) == {str(p) for p in paths},
            "BACKUP_SCHEMA",
        )
        values = {}
        for i, p in enumerate(paths):
            meta = backup["files"][str(p)]
            need(set(meta) == {"backup", "proof"} and meta["backup"] == "before-" + str(i), "BACKUP_PATH")
            self.validate_proof(meta["proof"], 0o644 if p == HOSTS else 0o600)
            raw = self.fs.snapshot(self.journal / meta["backup"])["data"]
            need(digest(raw) == meta["proof"]["sha256"] and len(raw) == meta["proof"]["size"], "BACKUP_HASH")
            post = (
                self.transport.prepare_hosts(raw)
                if p == HOSTS
                else self.transport.prepare_service_environment(raw)
            )
            values[p] = (raw, post, meta["proof"])
        need(
            set(backup["units"]) == set((*TIMERS, *SERVICES))
            and all(type(x) is bool for x in backup["units"].values()),
            "UNIT_BACKUP",
        )
        need(bool(re.fullmatch("[a-f0-9]{64}", backup["old_leaf"])), "OLD_LEAF")
        return backup, values

    def validate_proof(self, value, mode):
        need(
            isinstance(value, dict)
            and set(value) == {"dev", "inode", "mode", "uid", "gid", "size", "mtime_ns", "sha256"},
            "FILE_PROOF_SCHEMA",
        )
        need(
            all(type(v) is int and v >= 0 for k, v in value.items() if k != "sha256")
            and value["mode"] == mode
            and value["uid"] == 0
            and value["gid"] == 0
            and isinstance(value["sha256"], str)
            and re.fullmatch("[a-f0-9]{64}", value["sha256"]),
            "FILE_PROOF_INVALID",
        )

    def formal_fingerprint(self, identifier):
        validate_container(
            container(identifier), new=True, attempt=self.attempt, expected_id=identifier, running=True
        )
        state = json.loads(secure_bytes(CERTS / "state.json"))
        need(
            set(state) == {"phase", "target", "previous"}
            and state["phase"] == "VERIFIED"
            and state["previous"] is None
            and re.fullmatch("[a-f0-9]{64}", state["target"]),
            "CERTIFICATE_NOT_VERIFIED",
        )
        need(os.readlink(CERTS / "current") == "generations/" + state["target"], "CERTIFICATE_LINK")
        generation = CERTS / "generations" / state["target"]
        for directory in (CERTS, CERTS / "generations", generation):
            s = directory.lstat()
            need(
                stat.S_ISDIR(s.st_mode)
                and s.st_uid == 0
                and s.st_gid == 1883
                and stat.S_IMODE(s.st_mode) == 0o750,
                "GENERATION_DIRECTORY_LAYOUT",
            )
        chain = secure_bytes(generation / "fullchain.pem", certificate_chain=True)
        need(digest(chain) == state["target"], "GENERATION_HASH")
        metadata = json.loads(secure_bytes(generation / "metadata.json"))
        first = re.search(b"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", chain, re.S)
        need(first is not None, "LEAF_MISSING")
        leaf = digest(ssl.PEM_cert_to_DER_cert(first.group().decode()))
        need(metadata["fingerprint_sha256"].replace(":", "").lower() == leaf, "METADATA_FINGERPRINT")
        live = tls_fingerprint(
            "172.17.228.115", 8883, "iot-admin.huahainongke.com", "/etc/ssl/certs/ca-certificates.crt"
        )
        need(live == leaf, "LIVE_FINGERPRINT")
        return leaf

    def start_mqtt(self):
        run(["systemctl", "start", SERVICES[0]], timeout=210)
        # One invocation per control identity, while both schedulers remain off.
        # Never create a separate client connection with a live fixed client ID.
        for service in SERVICES[1:]:
            run(["systemctl", "start", service], timeout=210)
            result = run(["systemctl", "show", service, "-p", "Result", "-p", "ExecMainStatus"])
            values = dict(line.split("=", 1) for line in result.decode().splitlines())
            need(values == {"Result": "success", "ExecMainStatus": "0"}, "MQTT_CONTROL_FAILED")
        run(["systemctl", "start", *TIMERS], timeout=210)
        first = self.ingest_process()
        for _ in range(17):
            time.sleep(1)
            need(self.ingest_process() == first, "INGEST_RESTART_OR_EXIT")
        units = self.units()
        need(units[SERVICES[0]] and all(units[t] for t in TIMERS), "MQTT_START_FAILED")

    def ingest_process(self):
        raw = run(["systemctl", "show", SERVICES[0], "-p", "MainPID", "-p", "NRestarts", "-p", "ActiveState"])
        values = dict(line.split("=", 1) for line in raw.decode().splitlines())
        need(
            set(values) == {"MainPID", "NRestarts", "ActiveState"}
            and values["ActiveState"] == "active"
            and values["MainPID"].isdigit()
            and int(values["MainPID"]) > 0
            and values["NRestarts"].isdigit(),
            "INGEST_NOT_ACTIVE",
        )
        return values

    def ensure_stopped(self):
        for unit in (*TIMERS, *SERVICES):
            fields = ["LoadState", "ActiveState"]
            if unit in SERVICES:
                fields += ["MainPID", "ControlPID"]
            argv = ["systemctl", "show", unit]
            for field in fields:
                argv += ["-p", field]
            values = dict(line.split("=", 1) for line in run(argv).decode().splitlines())
            need(set(values) == set(fields) and values["LoadState"] == "loaded", "MQTT_UNIT_UNAVAILABLE")
            need(values["ActiveState"] in {"inactive", "failed"}, "MQTT_UNEXPECTED_RUNNING")
            if unit in SERVICES:
                need(values["MainPID"] == values["ControlPID"] == "0", "MQTT_UNEXPECTED_RUNNING")

    def finish(self):
        backup, values = self.read_backup()
        need(
            (self.journal / "prepared.json").exists() and not (self.journal / "finish-started.json").exists(),
            "FINISH_PHASE",
        )
        identifier = self.new_id()
        need(identifier is not None, "NO_NEW_CONTAINER")
        leaf = self.formal_fingerprint(identifier)
        self.ensure_stopped()
        self.write("finish-started.json", {"id": identifier, "fingerprint": leaf})
        for i, (path, (old, post, beforeproof)) in enumerate(values.items()):
            current = self.fs.snapshot(path)
            need(current["data"] == old and self.fs.proof(current) == beforeproof, "TRANSPORT_DRIFT")

            def record(value, i=i, path=path, beforeproof=beforeproof):
                self.write(
                    "transport-intent-" + str(i) + ".json",
                    {"path": str(path), "before": beforeproof, "post": self.fs.proof(value)},
                )

            self.fs.Update(self.attempt).install_one(path, post, beforeproof["mode"], current, record)
        need(socket.gethostbyname("iot-admin.huahainongke.com") == "172.17.228.115", "HOST_RESOLUTION")
        need(self.formal_fingerprint(identifier) == leaf, "CERTIFICATE_CHANGED")
        self.start_mqtt()
        self.healthy()
        self.write("finished.json", {"status": "PRIVATE_MQTT_VERIFIED", "fingerprint": leaf})
        return {"status": "PRIVATE_MQTT_VERIFIED", "fingerprint_sha256": leaf, "real_device_verified": False}

    def rollback(self):
        backup, values = self.read_backup()
        need(not (self.journal / "rollback-started.json").exists(), "ROLLBACK_ALREADY_ATTEMPTED")
        self.write("rollback-started.json", {"nonce": os.urandom(16).hex()})
        self.stop_mqtt()
        if (self.journal / "create-intent.json").exists():
            identifier = self.new_id()
            if identifier is not None:
                run(["docker", "stop", "--time", "15", identifier])
                validate_container(
                    container(identifier),
                    new=True,
                    attempt=self.attempt,
                    expected_id=identifier,
                    running=False,
                )
                need(container(self.failedname, optional=True) is None, "FAILED_NAME_OCCUPIED")
                self.write("preserve-new-intent.json", {"id": identifier, "name": self.failedname})
                run(["docker", "rename", identifier, self.failedname])
        for i, (path, (old, post, beforeproof)) in enumerate(values.items()):
            current = self.fs.snapshot(path)
            if self.fs.proof(current) == beforeproof:
                continue
            intent = self.read("transport-intent-" + str(i) + ".json")
            need(
                set(intent) == {"path", "before", "post"}
                and intent["path"] == str(path)
                and intent["before"] == beforeproof,
                "TRANSPORT_INTENT",
            )
            self.validate_proof(intent["post"], beforeproof["mode"])
            need(
                intent["post"]["sha256"] == digest(post)
                and self.fs.proof(current) == intent["post"]
                and current["data"] == post,
                "ROLLBACK_TRANSPORT_DRIFT",
            )
            self.fs.Update(self.attempt).install_one(path, old, beforeproof["mode"], current)
        old = container(OLD_ID)
        validate_container(old, new=False, attempt=self.attempt, expected_id=OLD_ID)
        named = container(NAME, optional=True)
        need(named is None or named["Id"] == OLD_ID, "ORIGINAL_NAME_OCCUPIED")
        if named is None:
            run(["docker", "rename", OLD_ID, NAME])
        run(["docker", "start", OLD_ID])
        validate_container(
            container(OLD_ID), new=False, attempt=self.attempt, expected_id=OLD_ID, running=True
        )
        need(
            tls_fingerprint("127.0.0.1", 18883, "localhost", ETC / "TEST_ONLY-ca.crt") == backup["old_leaf"],
            "OLD_TLS_RESTORE",
        )
        self.start_mqtt()
        self.healthy()
        self.write("rolled-back.json", {"status": "PRIVATE_SWITCH_ROLLED_BACK"})
        return {"status": "PRIVATE_SWITCH_ROLLED_BACK", "real_device_verified": False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase", choices=("check", "prepare", "finish", "rollback"))
    p.add_argument("--attempt", required=True)
    a = p.parse_args()
    try:
        need(os.geteuid() == 0, "ROOT_REQUIRED")
        secure_bytes(Path(__file__).absolute())
        os.umask(0o077)
        fs, transport = dependencies()
        switch = Switch(a.attempt, fs, transport)
        if a.phase == "check":
            switch.check()
            result = {"status": "PRIVATE_SWITCH_CHECKED", "services_started": False}
        else:
            fs.trusted(LOCK.parent, directory=True)
            fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                s = fs.trusted(LOCK)
                need(stat.S_IMODE(s.st_mode) == 0o600 and os.fstat(fd) == s, "LOCK_UNTRUSTED")
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = getattr(switch, a.phase)()
            finally:
                os.close(fd)
        print(json.dumps(result))
        return 0
    except Exception as error:
        code = (
            str(error)
            if isinstance(error, Refused) and re.fullmatch("[A-Z_]+", str(error))
            else "SWITCH_FAILED"
        )
        print(json.dumps({"status": "FAILED", "code": code}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
