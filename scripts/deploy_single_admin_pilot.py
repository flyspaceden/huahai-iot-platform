"""Fixed Yangjiang admin pilot rollout; creates pending metadata, not credentials."""

import argparse
import fcntl
import hashlib
import io
import json
import os
import stat
import subprocess
import tarfile
from pathlib import Path

MEMBERS = (
    "src/huahai_iot/mqtt_identity.py",
    "src/huahai_iot/mqtt_provision_worker.py",
    "sql/postgresql/mqtt/010_single_admin_pilot.sql",
)
ROOT = Path("/opt/huahai-iot-platform")
BACKUP = Path("/data/backups/huahai-yangjiang-admin-pilot-20260914")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def build(output):
    root = Path(__file__).resolve().parents[1]
    with tarfile.open(root / "release/mqtt-device-4b4b54c.tar.gz") as archive:
        old = json.load(archive.extractfile("manifest.json"))
        sql = json.load(archive.extractfile("sql-manifest.json"))
    files = {name: (root / name).read_bytes() for name in MEMBERS}
    files["installer.py"] = Path(__file__).read_bytes()
    files["manifest.json"] = json.dumps(
        {
            "files": {n: digest(b) for n, b in files.items()},
            "before": {n: old["files"][n] for n in MEMBERS if n.startswith("src/")},
            "baseline_sql": sql,
        },
        sort_keys=True,
    ).encode()
    with tarfile.open(output, "x:gz") as archive:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            entry.mode = 0o600
            archive.addfile(entry, io.BytesIO(data))
    print(
        json.dumps(
            {
                "path": output,
                "sha256": digest(Path(output).read_bytes()),
                "bytes": Path(output).stat().st_size,
            }
        )
    )


def run(args, **kwargs):
    r = subprocess.run(args, capture_output=True, timeout=120, **kwargs)
    if r.returncode:
        raise RuntimeError("COMMAND_FAILED:" + Path(args[0]).name)
    return r.stdout


def save(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def create_pending_pilot(c):
    admin = c.execute(
        "SELECT user_id FROM iam.admin_users WHERE login_name='admin' AND status='ACTIVE'"
    ).fetchone()[0]
    org = c.execute(
        "SELECT organization_id FROM iot.organizations "
        "WHERE organization_id='00000000-0000-0000-0000-000000000001' "
        "AND status='ACTIVE' AND data_truth='FIELD_UNVERIFIED'"
    ).fetchone()[0]
    station = c.execute(
        """INSERT INTO iot.stations(organization_id,station_code,name,station_type,
        province,city,source_type,data_truth,truth_label,field_telemetry_verified)
        VALUES(%s,'yangjiang_field_01','阳江设备联调点','MIXED','广东','阳江','DEVICE',
          'FIELD_UNVERIFIED','阳江现场设备联调，尚未实机验收',false) RETURNING station_id""",
        (org,),
    ).fetchone()[0]
    gateway = c.execute(
        """INSERT INTO iot.gateways(station_id,gateway_code,node_id,auth_status)
        VALUES(%s,'ed1-yangjiang-01','ed1-yangjiang-01','PENDING') RETURNING gateway_id""",
        (station,),
    ).fetchone()[0]
    for code, label in [(41301, "temperature"), (41302, "moisture")]:
        c.execute(
            """INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,
            modbus_address,install_position,status)
            VALUES(%s,%s,%s,1,'USR-SS010-TH；实机与标定待核验','INACTIVE')""",
            (gateway, "yj-ed1-soil-" + label, code),
        )
    c.execute(
        """INSERT INTO iot.mqtt_single_admin_pilots
        (gateway_id,station_id,admin_id,node_id,reason,expires_at)
        VALUES(%s,%s,%s,'ed1-yangjiang-01',
          '用户明确确认测试阶段使用admin单人办理',now()+interval '30 days')""",
        (gateway, station, admin),
    )
    context = json.dumps(
        {
            "source": "user-confirmed deployment",
            "gateway_status": "PENDING",
            "credentials_created": False,
            "sensors_active": False,
            "days": 30,
        }
    )
    c.execute(
        """INSERT INTO iot.audit_logs
        (trace_id,actor_type,actor_id,action,object_type,object_id,context)
        VALUES(gen_random_uuid(),'ADMIN',%s,'mqtt.pilot.configure','gateway',%s,%s::jsonb)""",
        (str(admin), str(gateway), context),
    )
    return station, gateway


def install(package):
    import psycopg

    assert os.geteuid() == 0
    os.umask(0o077)
    network = json.loads(run(["ip", "-json", "address", "show"]))
    assert any(a.get("local") == "172.17.228.115" for n in network for a in n.get("addr_info", []))
    lock = os.open("/run/huahai-aquaculture-release.lock", os.O_RDWR | os.O_NOFOLLOW)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert not BACKUP.exists()
    with tarfile.open(package) as archive:
        entries = archive.getmembers()
        assert len(entries) == 5 and {e.name for e in entries} == set(MEMBERS) | {
            "installer.py",
            "manifest.json",
        }
        assert all(e.isfile() for e in entries)
        files = {e.name: archive.extractfile(e).read() for e in entries}
    manifest = json.loads(files["manifest.json"])
    assert set(manifest["files"]) == set(files) - {"manifest.json"}
    assert all(digest(files[n]) == h for n, h in manifest["files"].items())
    before = {}
    for name, h in manifest["before"].items():
        p = ROOT / name
        info = p.lstat()
        assert stat.S_ISREG(info.st_mode) and digest(p.read_bytes()) == h
        before[name] = info
        compile(files[name], name, "exec")
    password = Path("/opt/huahai-iot/container-secrets/postgres_superuser_password").read_text().strip()

    def connect():
        return psycopg.connect(host="127.0.0.1", dbname="huahai_iot", user="huahai_owner", password=password)

    expected = {"mqtt_" + Path(n).stem: (h, "APPLIED") for n, h in manifest["baseline_sql"].items()}
    with connect() as c:
        c.execute("SET TRANSACTION READ ONLY")
        actual = {
            r[0]: (r[1], r[2])
            for r in c.execute(
                "SELECT migration_key,contract_checksum,status FROM iam.schema_migrations "
                "WHERE migration_key LIKE 'mqtt_%'"
            ).fetchall()
        }
        assert actual == expected
        assert c.execute("SELECT count(*) FROM iot.mqtt_identities").fetchone()[0] == 0
        assert (
            c.execute("SELECT count(*) FROM iot.stations WHERE station_code='yangjiang_field_01'").fetchone()[
                0
            ]
            == 0
        )
    BACKUP.mkdir(mode=0o700)
    for name in before:
        save(BACKUP / Path(name).name, (ROOT / name).read_bytes())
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
    save(BACKUP / "database.dump", dump)
    run(["docker", "exec", "-i", "huahai-iot-postgres-1", "pg_restore", "-l"], input=dump)
    units = ["huahai-mqtt-provision.timer", "huahai-mqtt-expiry.timer"]
    run(["systemctl", "stop", *units, "huahai-mqtt-provision.service", "huahai-mqtt-expiry.service"])
    try:
        with connect() as c:
            c.execute("SET LOCAL lock_timeout='5s'")
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended('huahai-mqtt-schema-v1',73215))")
            sqlname = MEMBERS[2]
            sql = "\n".join(
                line
                for line in files[sqlname].decode().splitlines()
                if line.strip() not in ("BEGIN;", "COMMIT;")
            )
            c.execute(sql)
            c.execute(
                "INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,details) "
                "VALUES('mqtt_010_single_admin_pilot',%s,'APPLIED','{\"scope\":\"yangjiang-admin-pilot\"}')",
                (digest(files[sqlname]),),
            )
            station, gateway = create_pending_pilot(c)
        save(
            BACKUP / "schema-applied.json",
            json.dumps({"station_id": str(station), "gateway_id": str(gateway)}).encode(),
        )
        for name, info in before.items():
            target = ROOT / name
            assert digest(target.read_bytes()) == manifest["before"][name]
            temporary = target.with_name(target.name + ".pilot-new")
            save(temporary, files[name])
            os.chmod(temporary, stat.S_IMODE(info.st_mode))
            os.chown(temporary, info.st_uid, info.st_gid)
            os.replace(temporary, target)
        run(["systemctl", "start", *units])
        for unit in units + ["huahai-mqtt-ingest", "huahai-iot", "huahai-iot-admin"]:
            assert run(["systemctl", "is-active", unit]).strip() == b"active"
        answer = {
            "status": "SINGLE_ADMIN_PILOT_CONFIGURED",
            "station_id": str(station),
            "gateway_id": str(gateway),
            "node_id": "ed1-yangjiang-01",
            "gateway_status": "PENDING",
            "credentials_created": False,
        }
        save(BACKUP / "verified.json", json.dumps(answer).encode())
        print(json.dumps(answer))
    except Exception:
        subprocess.run(["systemctl", "stop", *units], capture_output=True, timeout=30)
        print("PILOT_DEPLOY_REQUIRES_INSPECTION")
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build")
    parser.add_argument("--package")
    args = parser.parse_args()
    if args.build:
        build(args.build)
    elif args.package:
        install(args.package)
    else:
        parser.error("build or package required")
