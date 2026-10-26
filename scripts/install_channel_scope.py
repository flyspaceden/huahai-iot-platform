"""Apply one equivalent read-policy InitPlan; keep RLS, grants and auth locks."""

import fcntl
import hashlib
import json
import os
import sys
from pathlib import Path

BASE = Path("/data/releases/huahai-channel-scope-20261026-r3")
BACKUP = Path("/data/backups/huahai-channel-scope-20261026-r3")
MANIFEST_SHA = "@MANIFEST_SHA@"
BEFORE = "29a224c72c01528a07be169817a5f6b810dda2280731f5807c602372c5942e43"
AFTER = "f18bead76d7ef2f06dc9720c2389c25ec101b86ee0dcb95ba09e1f0570796c3c"
assert os.geteuid() == 0 and len(sys.argv) == 2 and sys.argv[1] in ("--check", "--apply", "--rollback")
os.umask(0o077)
lock = open("/run/huahai-aquaculture-release.lock", "a+")  # noqa: SIM115 -- held until process exit
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
helper = Path("/data/backups/huahai-screen-trend-stream-20261014/installer.py")
assert (
    hashlib.sha256(helper.read_bytes()).hexdigest()
    == "a7b6f7c88c2a2ae18e8fa0da39d4c9f7ea8bce68d6a646d4a9efe82646ac07a7"
)
# Reuse the pinned deployed connection/snapshot helper without its install entrypoint.
helper_state = {}
exec(compile(helper.read_text().split("\nimport os,fcntl,sys")[0], str(helper), "exec"), helper_state)
psycopg = helper_state["psycopg"]
owner_dsn, owner_password, snapshot = (
    helper_state[key] for key in ("owner_dsn", "owner_password", "snapshot")
)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def policy_state(conn):
    row = conn.execute(
        "SELECT pg_get_expr(polqual,polrelid),polcmd,polpermissive,polroles::text,polwithcheck::text "
        "FROM pg_policy WHERE polrelid='iot.channel_ingest'::regclass AND polname='scoped_channel_read'"
    ).fetchone()
    return {
        "expression": row[0],
        "sha256": sha(row[0].encode()),
        "attributes": row[1:],
        "table": conn.execute(
            "SELECT relowner,relacl::text,relrowsecurity,relforcerowsecurity FROM pg_class "
            "WHERE oid='iot.channel_ingest'::regclass"
        ).fetchone(),
        "other_policies": conn.execute(
            "SELECT polname,polcmd,polpermissive,polroles::text,pg_get_expr(polqual,polrelid),"
            "pg_get_expr(polwithcheck,polrelid) FROM pg_policy WHERE polrelid='iot.channel_ingest'::regclass "
            "AND polname<>'scoped_channel_read' ORDER BY polname"
        ).fetchall(),
    }


for path in (BASE, BASE / "manifest.json", BASE / "candidate.sql"):
    for part in (path, *path.parents):
        assert not part.is_symlink()
        if part.exists():
            assert part.stat().st_uid == 0 and not part.stat().st_mode & 0o022
raw = (BASE / "manifest.json").read_bytes()
assert sha(raw) == MANIFEST_SHA
manifest = json.loads(raw)
candidate = (BASE / "candidate.sql").read_bytes()
assert sha(candidate) == manifest["sql_sha256"]
with psycopg.connect(owner_dsn, password=owner_password) as conn:
    conn.execute("SET LOCAL lock_timeout='1s'")
    conn.execute("SET LOCAL statement_timeout='5s'")
    if sys.argv[1] != "--check":
        conn.execute("LOCK TABLE iot.channel_ingest IN ACCESS EXCLUSIVE MODE")
    before = policy_state(conn)
    facts = snapshot(conn)
    assert facts["definition_sha256"] == "0605e6ee86b049567122995780038233567573264b6e2b26a2f0ac1d142812d5"
    assert before["sha256"] == (AFTER if sys.argv[1] == "--rollback" else BEFORE), "Policy drift"
    assert before["table"][2:] == (True, True), "RLS must remain enabled and forced"
    if sys.argv[1] == "--check":
        print(json.dumps({"status": "DRY_RUN_READY", "policy_count": 1, "commit": manifest["commit"]}))
        sys.exit(0)
    if sys.argv[1] == "--apply":
        assert not BACKUP.exists() and not BACKUP.is_symlink()
        BACKUP.mkdir(mode=0o700)
        (BACKUP / "before.json").write_text(json.dumps(before))
        (BACKUP / "manifest.json").write_bytes(raw)
        (BACKUP / "installer.py").write_bytes(Path(__file__).read_bytes())
        statement = "\n".join(
            line
            for line in candidate.decode().splitlines()
            if not line.startswith("\\") and line.strip() not in ("BEGIN;", "COMMIT;")
        )
    else:
        assert not BACKUP.is_symlink() and not (BACKUP / "before.json").is_symlink()
        saved = json.loads((BACKUP / "before.json").read_text())
        assert sha(saved["expression"].encode()) == BEFORE
        statement = (
            "ALTER POLICY scoped_channel_read ON iot.channel_ingest USING (" + saved["expression"] + ");"
        )
    conn.execute(statement)
    after = policy_state(conn)
    assert after["sha256"] == (BEFORE if sys.argv[1] == "--rollback" else AFTER)
    for key in ("attributes", "table", "other_policies"):
        assert after[key] == before[key], key
    assert snapshot(conn) == facts, "Function, indexes or screen metadata drift"
    conn.commit()
receipt = {
    "status": "ROLLED_BACK" if sys.argv[1] == "--rollback" else "APPLIED",
    "policy_sha256": after["sha256"],
    "commit": manifest["commit"],
    "rls_forced": True,
    "grants_unchanged": True,
    "function_unchanged": True,
}
(BACKUP / ("rollback-receipt.json" if sys.argv[1] == "--rollback" else "receipt.json")).write_text(
    json.dumps(receipt)
)
print(json.dumps(receipt))
