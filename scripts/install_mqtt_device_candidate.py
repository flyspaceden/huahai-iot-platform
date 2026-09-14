"""One-shot reviewed IoT ECS upgrade; fixed artifact and live CAS baseline.

Run only on the approved ECS after uploading the two package parts. Failures
after quiescing leave MQTT stopped for inspection; never downgrade new schema.
"""

import fcntl
import hashlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

import psycopg

ROOT = Path("/opt/huahai-iot-platform")
STAGE = Path("/data/releases/huahai-mqtt-device-4b4b54c")
BACKUP = Path("/data/backups/huahai-mqtt-device-4b4b54c")
PACKAGE_SHA = "39e5e570b68880dd36f8e5a265d66f68ac0751b06dad714f144220012cbd565c"
BEFORE = {
    "mqtt_admission.py": None,
    "mqtt_identity.py": "4df6ac1023fcc7131af8d6dc743cacf68f9f32bf884326c3eac5ea6ea11e0fc3",
    "mqtt_ingest.py": "4bb40408606180d1d80ef9722b444106569e1a15eee5f3be2d593917a8a89170",
    "mqtt_provision_worker.py": "8f32f776db617c5072cabe509fe7726f47cc9439cd0411cf5feda77fe578dd46",
    "mqtt_storage.py": "a550d9481e9726240c617051dd5dd4492eb9dacf99bb3652031e39541c41d20b",
}
TIMERS = ["huahai-mqtt-provision.timer", "huahai-mqtt-expiry.timer"]
SERVICES = ["huahai-mqtt-ingest.service", "huahai-mqtt-provision.service", "huahai-mqtt-expiry.service"]


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def run(argv, **kwargs):
    result = subprocess.run(argv, capture_output=True, timeout=120, **kwargs)
    if result.returncode:
        raise RuntimeError("COMMAND_FAILED:" + Path(argv[0]).name)
    return result.stdout


def save(path, data, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def unpack(raw):
    if digest(raw) != PACKAGE_SHA:
        raise ValueError("PACKAGE_HASH_MISMATCH")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        entries = archive.getmembers()
        if (
            len(entries) != 19
            or len({entry.name for entry in entries}) != 19
            or sum(entry.size for entry in entries) > 1000000
            or any(
                not entry.isfile()
                or entry.linkname
                or entry.name.startswith("/")
                or ".." in Path(entry.name).parts
                for entry in entries
            )
        ):
            raise ValueError("PACKAGE_MEMBERS_INVALID")
        data = {entry.name: archive.extractfile(entry).read() for entry in entries}
    manifest = json.loads(data["manifest.json"])
    if manifest["commit"] != "4b4b54cb04961af4f5de7d76cd07911d526e64d6":
        raise ValueError("PACKAGE_COMMIT_MISMATCH")
    if set(manifest["files"]) != set(data) - {"manifest.json"}:
        raise ValueError("MANIFEST_MEMBERS_MISMATCH")
    if any(digest(data[name]) != expected for name, expected in manifest["files"].items()):
        raise ValueError("MANIFEST_HASH_MISMATCH")
    return data


def active(unit):
    return subprocess.run(["systemctl", "is-active", "--quiet", unit], timeout=10).returncode == 0


def device_gate_effective():
    pid = int(run(["systemctl", "show", "huahai-mqtt-ingest.service", "-p", "MainPID", "--value"]))
    try:
        process = Path("/proc") / str(pid)
        return (
            pid > 0
            and b"huahai_iot.mqtt_ingest" in (process / "cmdline").read_bytes()
            and b"HUAI_MQTT_ALLOW_DEVICE_SOURCE=false" in (process / "environ").read_bytes().split(b"\0")
        )
    except OSError:
        return False


def wait_for_device_gate():
    # Type=simple returns before execve; wait for the actual Python process.
    for _ in range(40):
        if device_gate_effective():
            return
        time.sleep(0.25)
    raise RuntimeError("DEVICE_GATE_NOT_EFFECTIVE_AFTER_EXEC")


def main():
    if os.geteuid() != 0 or sys.platform != "linux":
        raise RuntimeError("APPROVED_LINUX_ROOT_REQUIRED")
    os.umask(0o077)
    network = json.loads(run(["ip", "-json", "address", "show"]))
    if not any(a.get("local") == "172.17.228.115" for n in network for a in n.get("addr_info", [])):
        raise RuntimeError("WRONG_HOST")
    lock = os.open("/run/huahai-aquaculture-release.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    data = unpack(
        Path("/root/mqtt-device-4b4b54c.part-aa").read_bytes()
        + Path("/root/mqtt-device-4b4b54c.part-ab").read_bytes()
    )
    source = ROOT / "src/huahai_iot"
    original = {}
    for name, expected in BEFORE.items():
        path = source / name
        if expected is None:
            if os.path.lexists(path):
                raise RuntimeError("NEW_FILE_ALREADY_EXISTS")
        else:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or digest(path.read_bytes()) != expected:
                raise RuntimeError("LIVE_SOURCE_DRIFT:" + name)
            original[name] = info
    if STAGE.exists() or BACKUP.exists():
        raise RuntimeError("EXISTING_DEPLOYMENT_REQUIRES_INSPECTION")
    states = {unit: active(unit) for unit in TIMERS + SERVICES}
    if not states["huahai-mqtt-ingest.service"] or not all(states[t] for t in TIMERS):
        raise RuntimeError("UNEXPECTED_SERVICE_BASELINE")
    for unit in ["huahai-iot.service", "huahai-iot-admin.service"]:
        if not active(unit):
            raise RuntimeError("BUSINESS_SERVICE_UNHEALTHY")
    password = Path("/opt/huahai-iot/container-secrets/postgres_superuser_password").read_text().strip()

    def connect():
        return psycopg.connect(
            host="127.0.0.1", dbname="huahai_iot", user="huahai_owner", password=password, connect_timeout=10
        )

    with connect() as db:
        db.execute("SET TRANSACTION READ ONLY")
        if db.execute("SELECT count(*) FROM iot.mqtt_identities").fetchone()[0] != 0:
            raise RuntimeError("IDENTITY_BASELINE_CHANGED")
        if db.execute(
            "SELECT count(*) FROM iot.mqtt_admin_requests WHERE status IN ('APPROVED','APPLYING')"
        ).fetchone()[0]:
            raise RuntimeError("PENDING_PROVISIONING")
    STAGE.mkdir(parents=True, mode=0o700)
    BACKUP.mkdir(parents=True, mode=0o700)
    for name, raw in data.items():
        target = STAGE / name
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        save(target, raw)
        if name.endswith(".py"):
            compile(raw, name, "exec")
    sys.path.insert(0, str(ROOT / "src"))
    spec = importlib.util.spec_from_file_location(
        "device_upgrade", STAGE / "scripts/upgrade_mqtt_device_schema.py"
    )
    upgrade = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(upgrade)
    bundle = upgrade.load_bundle(STAGE / "sql/postgresql/mqtt", STAGE / "sql-manifest.json")
    with connect() as db:
        if upgrade.upgrade(db, bundle, "huahai_iot")["status"] != "READY_NOT_APPLIED":
            raise RuntimeError("SCHEMA_PREFLIGHT_FAILED")
    for name in original:
        save(BACKUP / name, (source / name).read_bytes())
    save(
        BACKUP / "source-metadata.json",
        json.dumps(
            {
                name: {"uid": s.st_uid, "gid": s.st_gid, "mode": stat.S_IMODE(s.st_mode)}
                for name, s in original.items()
            }
        ).encode(),
    )
    save(BACKUP / "services-before.json", json.dumps(states).encode())
    # Database password stays inside its existing container; never output it.
    dump = run(
        [
            "docker",
            "exec",
            "huahai-iot-postgres-1",
            "sh",
            "-c",
            'export PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")"; '
            'exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
        ]
    )
    if len(dump) < 1024:
        raise RuntimeError("EMPTY_DATABASE_BACKUP")
    save(BACKUP / "database.dump", dump)
    run(["docker", "exec", "-i", "huahai-iot-postgres-1", "pg_restore", "-l"], input=dump)
    save(BACKUP / "backup-verified.json", json.dumps({"sha256": digest(dump), "bytes": len(dump)}).encode())
    run(["systemctl", "stop", *TIMERS, *SERVICES])
    save(BACKUP / "quiesced.json", b"{}")
    try:
        with connect() as db:
            if db.execute("SELECT count(*) FROM iot.mqtt_identities").fetchone()[0] != 0:
                raise RuntimeError("IDENTITY_BASELINE_CHANGED")
            db.commit()
            result = upgrade.upgrade(db, bundle, "huahai_iot", apply=True)
        save(BACKUP / "schema-applied.json", json.dumps(result).encode())
        for name in BEFORE:
            target = source / name
            expected = BEFORE[name]
            if (expected is None and os.path.lexists(target)) or (
                expected is not None and digest(target.read_bytes()) != expected
            ):
                raise RuntimeError("SOURCE_CHANGED_DURING_DEPLOYMENT")
            info = original.get(name, original["mqtt_storage.py"])
            temporary = source / (name + ".mqtt-device-new")
            save(temporary, data["src/huahai_iot/" + name], stat.S_IMODE(info.st_mode))
            os.chmod(temporary, stat.S_IMODE(info.st_mode))
            os.chown(temporary, info.st_uid, info.st_gid)
            os.replace(temporary, target)
        save(STAGE / "device-disabled.env", b"HUAI_MQTT_ALLOW_DEVICE_SOURCE=false\n")
        drop = Path("/etc/systemd/system/huahai-mqtt-ingest.service.d")
        drop.mkdir(exist_ok=True)
        save(
            drop / "zzzz-device-gate-4b4b54c.conf",
            ("[Service]\nEnvironmentFile=" + str(STAGE / "device-disabled.env") + "\n").encode(),
        )
        run(["systemctl", "daemon-reload"])
        envfiles = run(
            ["systemctl", "show", "huahai-mqtt-ingest.service", "-p", "EnvironmentFiles", "--value"]
        ).decode()
        if not envfiles.strip().endswith(str(STAGE / "device-disabled.env") + " (ignore_errors=no)"):
            raise RuntimeError("DEVICE_GATE_PRECEDENCE_NOT_VERIFIED")
        run(["systemctl", "start", "huahai-mqtt-ingest.service"])
        wait_for_device_gate()
        run(["systemctl", "start", *TIMERS])
        for unit in TIMERS + ["huahai-mqtt-ingest.service", "huahai-iot.service", "huahai-iot-admin.service"]:
            if not active(unit):
                raise RuntimeError("SERVICE_POSTCHECK_FAILED")
        for port in (8080, 8081):
            with urllib.request.urlopen("http://127.0.0.1:" + str(port) + "/readyz", timeout=10) as response:
                if response.status != 200:
                    raise RuntimeError("API_POSTCHECK_FAILED")
        with connect() as db:
            if upgrade.upgrade(db, bundle, "huahai_iot")["status"] != "ALREADY_UPGRADED":
                raise RuntimeError("SCHEMA_POSTCHECK_FAILED")
        if any(
            digest((source / name).read_bytes()) != digest(data["src/huahai_iot/" + name]) for name in BEFORE
        ):
            raise RuntimeError("SOURCE_POSTCHECK_FAILED")
        answer = {
            "status": "MQTT_DEVICE_CODE_DEPLOYED",
            "device_enabled": False,
            "public_port_changed": False,
            "backup": str(BACKUP),
            "package_sha256": PACKAGE_SHA,
        }
        save(BACKUP / "verified.json", json.dumps(answer).encode())
        print(json.dumps(answer))
    except Exception as error:
        subprocess.run(["systemctl", "stop", *TIMERS, *SERVICES], capture_output=True, timeout=30)
        save(
            BACKUP / "failed.json",
            json.dumps(
                {
                    "status": "STOPPED_FOR_INSPECTION",
                    "error_type": type(error).__name__,
                    "reason": str(error)[:160],
                }
            ).encode(),
        )
        print(json.dumps({"status": "STOPPED_FOR_INSPECTION", "error_type": type(error).__name__}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
