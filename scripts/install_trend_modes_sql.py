"""Guarded single-function trend update; no telemetry/configuration writes."""

import fcntl
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import psycopg

BASE = Path("/data/releases/huahai-trend-modes-20261023-r1/sql")
BACKUP = Path("/data/backups/huahai-trend-modes-20261023-r1/sql")
BEFORE = "f168e637e38367144b304ba2b984e50481f8805efb3b8c0aaa023ad5249e1ac0"
AFTER = "9be5a8e498072204bc5379759e651abcc8166c6628a7e12ad2bb6b20d94f2db1"
MANIFEST_SHA = "@MANIFEST_SHA@"
SIGNATURE = "admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def snapshot(conn):
    row = conn.execute(
        "SELECT pg_get_functiondef(oid),proowner::regrole::text,proacl::text,prosecdef,proconfig "
        "FROM pg_proc WHERE oid=%s::regprocedure",
        (SIGNATURE,),
    ).fetchone()
    return {
        "definition": row[0],
        "definition_sha256": sha(row[0].encode()),
        "owner": row[1],
        "acl": row[2],
        "security_definer": row[3],
        "settings": row[4],
        "indexes": conn.execute(
            "SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='iot' "
            "AND tablename='channel_ingest' ORDER BY indexname"
        ).fetchall(),
        "screens": conn.execute(
            "SELECT md5(coalesce(string_agg(to_jsonb(s)::text,E'\\n' "
            "ORDER BY kind,target_id),'')) FROM iot.screen_configuration_state s"
        ).fetchone()[0],
        "collection": conn.execute(
            "SELECT md5(coalesce(string_agg(to_jsonb(s)::text,E'\\n' "
            "ORDER BY gateway_id),'')) FROM iot.sensor_configuration_state s"
        ).fetchone()[0],
        "counts": conn.execute(
            "SELECT jsonb_build_object('stations',(SELECT count(*) FROM iot.stations),"
            "'gateways',(SELECT count(*) FROM iot.gateways),"
            "'sensors',(SELECT count(*) FROM iot.sensors))"
        ).fetchone()[0],
    }


assert os.geteuid() == 0
assert len(sys.argv) == 2 and sys.argv[1] in ("--check", "--apply", "--rollback")
os.umask(0o077)
lock = open("/run/huahai-aquaculture-release.lock", "a+")  # noqa: SIM115 -- hold until process exit
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
for path in (BASE, BASE / "manifest.json", BASE / "candidate.sql"):
    assert not path.is_symlink() and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022
manifest_raw = (BASE / "manifest.json").read_bytes()
assert sha(manifest_raw) == MANIFEST_SHA
manifest = json.loads(manifest_raw)
candidate = (BASE / "candidate.sql").read_bytes()
assert sha(candidate) == manifest["candidate_sha256"]
pid = subprocess.check_output(
    ["systemctl", "show", "-p", "MainPID", "--value", "huahai-iot-admin.service"], text=True
).strip()
env = dict(
    x.decode().split("=", 1) for x in Path("/proc/" + pid + "/environ").read_bytes().split(b"\0") if b"=" in x
)
dsn = psycopg.conninfo.make_conninfo(
    Path(env["HUAI_ADMIN_POSTGRES_DSN_FILE"]).read_text().strip(), user="huahai_owner"
)
password = subprocess.check_output(
    ["docker", "exec", "huahai-iot-postgres-1", "sh", "-c", 'cat "$POSTGRES_PASSWORD_FILE"'], text=True
).strip()
with psycopg.connect(dsn, password=password) as conn:
    conn.execute("SET LOCAL statement_timeout='30s'")
    conn.execute("SET LOCAL lock_timeout='5s'")
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('huahai-screen-trend-modes',0))")
    before = snapshot(conn)
    assert before["definition_sha256"] == (AFTER if sys.argv[1] == "--rollback" else BEFORE), "Function drift"
    if sys.argv[1] == "--check":
        print(json.dumps({"status": "DRY_RUN_READY", "commit": manifest["commit"], "function_count": 1}))
        sys.exit(0)
    if sys.argv[1] == "--apply":
        assert not BACKUP.exists() and not BACKUP.is_symlink()
        BACKUP.mkdir(parents=True, mode=0o700)
        (BACKUP / "before.sql").write_text(before["definition"])
        (BACKUP / "before.json").write_text(json.dumps(before, sort_keys=True))
        (BACKUP / "manifest.json").write_bytes(manifest_raw)
        (BACKUP / "installer.py").write_bytes(Path(__file__).read_bytes())
        # Keep DDL and all postconditions in this transaction, not the file's standalone transaction.
        conn.execute(
            "\n".join(
                line
                for line in candidate.decode().splitlines()
                if not line.startswith("\\") and line.strip() not in ("BEGIN;", "COMMIT;")
            )
        )
    else:
        assert not BACKUP.is_symlink() and not (BACKUP / "before.sql").is_symlink()
        old = (BACKUP / "before.sql").read_bytes()
        assert sha(old) == BEFORE
        conn.execute(old.decode())
    after = snapshot(conn)
    assert after["definition_sha256"] == (BEFORE if sys.argv[1] == "--rollback" else AFTER)
    for key in ("owner", "acl", "security_definer", "settings", "indexes", "screens", "collection", "counts"):
        assert after[key] == before[key], key
    conn.commit()
receipt = {
    "status": "ROLLED_BACK" if sys.argv[1] == "--rollback" else "APPLIED",
    "commit": manifest["commit"],
    "definition_sha256": after["definition_sha256"],
    "unchanged": [
        "owner",
        "acl",
        "security_definer",
        "settings",
        "indexes",
        "screens",
        "collection",
        "counts",
    ],
}
(BACKUP / ("rollback-receipt.json" if sys.argv[1] == "--rollback" else "receipt.json")).write_text(
    json.dumps(receipt)
)
print(json.dumps(receipt))
