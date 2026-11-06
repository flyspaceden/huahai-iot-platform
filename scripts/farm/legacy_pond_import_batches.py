"""仅离线本机副本：冻结原连接时区及块摘要，分块导入；不支持跨数据库时区迁移。"""

import argparse
import importlib.util
import json
import os
import re
import stat
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

SPEC = importlib.util.spec_from_file_location(
    "legacy_pond_single", Path(__file__).with_name("legacy_pond_import.py")
)
legacy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(legacy)
digest = legacy.canonical_json_hash
KINDS = ("CHANNEL_EVENT", "LEGACY_OBSERVATION")
MAX_PAGE = 5000
MAX_PAGE_BYTES = 32 * 1024 * 1024


def private_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("文件必须为本人所有的私密普通文件")
    return path.read_text()


def guarded_dsn(path):
    dsn = private_file(path).strip()
    options = conninfo_to_dict(dsn)
    audit = re.fullmatch(r"huahai_farm_audit_pond_context_[0-9a-f]{10}", options.get("dbname", ""))
    allowed = (
        options.get("port") == "55238"
        and options.get("dbname") == "huahai_live_restore_20261105"
        or options.get("port") in {"55461", "55239"}
        and audit
    )
    if (
        not allowed
        or options.get("host") != "127.0.0.1"
        or options.get("hostaddr", "127.0.0.1") != "127.0.0.1"
        or any(options.get(key) for key in ("service", "servicefile", "options"))
        or any(os.environ.get(key) for key in ("PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"))
        or os.environ.get("PGHOSTADDR", "127.0.0.1") != "127.0.0.1"
    ):
        raise ValueError("仅允许明确白名单中的本机独立副本")
    return dsn


def database_identity(c):
    return list(
        c.execute("SELECT current_database(),system_identifier::text FROM pg_control_system()").fetchone()
    )


def offline(c):
    if c.execute(
        "SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE datname=current_database() "
        "AND pid<>pg_backend_pid() AND backend_type='client backend')"
    ).fetchone()[0]:
        raise ValueError("目标库有其他客户端连接，请保持应用和外发worker停用")


def scope(c, root):
    if c.execute("SHOW TimeZone").fetchone()[0] != root["database_timezone"]:
        raise ValueError("连接时区与根清单不一致，未执行；本工具不迁移数据库时区")
    organization = legacy.destination(c, root["station_id"], root["group_id"], root["actor_id"])
    if str(organization) != root["organization_id"] or database_identity(c) != root["database"]:
        raise ValueError("目标数据库或基地公司已变化")
    c.execute("SELECT set_config('farm.organization_id',%s,true)", (root["organization_id"],))
    c.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended('farm-collection:'||%s,0))", (root["organization_id"],)
    )
    offline(c)


def event_page(c, root, kind, after):
    """SQL保留jsonb精度；翻页游标覆盖身份缺失行，不能把稀疏页当作结束。"""
    gateways = [item["resource_id"] for item in root["small_items"] if item["kind"] == "GATEWAY"]
    params = (root["station_id"], gateways, root["cutoff_at"], root["cutoff_at"])
    if kind == "CHANNEL_EVENT":
        query = (
            "SELECT e.event_id FROM iot.channel_ingest e WHERE e.station_id=%s "
            "AND e.gateway_id=ANY(%s::uuid[]) AND e.state='STORED' AND e.stored_at<=%s "
            "AND e.observed_at_ms<=extract(epoch FROM %s::timestamptz)*1000 "
        )
        identity = "SELECT p.event_id,farm.screen_pond_channel_identity(p.event_id) identity FROM page p"
    elif kind == "LEGACY_OBSERVATION":
        query = (
            "SELECT e.event_id FROM iot.observation_events e JOIN iot.ingest_messages i "
            "ON i.message_id=e.ingest_message_id WHERE e.station_id=%s "
            "AND (i.gateway_id IS NULL OR i.gateway_id=ANY(%s::uuid[])) AND i.status='PROCESSED' "
            "AND i.processed_at<=%s AND e.created_at<=%s AND e.observed_at<=%s "
            "AND e.metadata->>'unit_id' IS NULL AND e.metadata->>'point_id' IS NULL "
            "AND NOT EXISTS(SELECT 1 FROM farm.batch_profiles b WHERE b.batch_id=e.batch_id) "
        )
        params += (root["cutoff_at"],)
        identity = (
            "SELECT p.event_id,jsonb_build_object('schema_version',1,'kind','LEGACY_OBSERVATION',"
            "'observation',to_jsonb(e),'ingest',to_jsonb(i)) identity FROM page p "
            "JOIN iot.observation_events e USING(event_id) JOIN iot.ingest_messages i "
            "ON i.message_id=e.ingest_message_id"
        )
    else:
        raise ValueError("未知批量资料类型")
    query += "AND (%s::uuid IS NULL OR e.event_id>%s::uuid) ORDER BY e.event_id LIMIT %s"
    rows = c.execute(
        "WITH page AS MATERIALIZED (" + query + "), identities AS MATERIALIZED (" + identity + ") "
        ", encoded AS MATERIALIZED (SELECT event_id,identity::text identity_text FROM identities), "
        "measured AS (SELECT *,sum(coalesce(octet_length(identity_text),0)) OVER() payload_bytes "
        "FROM encoded) "
        "SELECT event_id::text,CASE WHEN payload_bytes<=%s THEN identity_text END,"
        "CASE WHEN payload_bytes<=%s THEN "
        "encode(public.digest(convert_to(identity_text,'UTF8'),'sha256'),'hex') "
        "END,payload_bytes FROM measured ORDER BY event_id",
        params + (after, after, root["page_size"], MAX_PAGE_BYTES, MAX_PAGE_BYTES),
    ).fetchall()
    if rows and rows[0][3] > MAX_PAGE_BYTES:
        raise ValueError("单块身份超过32MiB，请以更小page-size重新生成计划")
    return [row[:3] for row in rows]


def describe(kind, after, rows):
    return {
        "kind": kind,
        "after": after,
        "last": rows[-1][0],
        "scanned": len(rows),
        "count": sum(row[1] is not None for row in rows),
        "scan_sha256": digest([(row[0], row[2]) for row in rows]),
        "items_sha256": digest([(row[0], row[2]) for row in rows if row[1] is not None]),
    }


def plan(c, station, group, actor, source_sha256, page_size=MAX_PAGE):
    if not 1 <= page_size <= MAX_PAGE or not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
        raise ValueError("需要备份sha256及1至5000的page-size")
    with c.transaction():
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        offline(c)
        organization = legacy.destination(c, station, group, actor)
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(organization),))
        cutoff = c.execute("SELECT clock_timestamp()").fetchone()[0]
        small, _ = legacy.candidates(c, station, cutoff, include_events=False)
        root = legacy.serializable(
            {
                "schema_version": 2,
                "mode": "OFFLINE_CLONE_ONLY",
                "database": database_identity(c),
                "database_timezone": c.execute("SHOW TimeZone").fetchone()[0],
                "source_sha256": source_sha256,
                "organization_id": organization,
                "station_id": station,
                "group_id": group,
                "actor_id": actor,
                "unit_id": uuid4(),
                "manifest_id": uuid4(),
                "cutoff_at": cutoff,
                "page_size": page_size,
                "small_items": small,
                "chunks": [],
            }
        )
        for kind in KINDS:
            after = None
            while rows := event_page(c, root, kind, after):
                root["chunks"].append(describe(kind, after, rows) | {"manifest_id": str(uuid4())})
                after = rows[-1][0]
        return root


def validate(root, expected_hash):
    if (
        root.get("schema_version") != 2
        or root.get("mode") != "OFFLINE_CLONE_ONLY"
        or digest(root) != expected_hash
        or not isinstance(root.get("database_timezone"), str)
        or not root["database_timezone"]
        or not 1 <= root["page_size"] <= MAX_PAGE
    ):
        raise ValueError("根清单版本、摘要、时区或块大小不一致")
    for key in ("organization_id", "station_id", "group_id", "actor_id", "unit_id", "manifest_id"):
        UUID(root[key])
    prior, ids = dict.fromkeys(KINDS), {root["manifest_id"]}
    for chunk in root["chunks"]:
        kind = chunk["kind"]
        if (
            kind not in prior
            or chunk["after"] != prior[kind]
            or chunk["after"] is not None
            and UUID(chunk["last"]) <= UUID(chunk["after"])
            or not 0 <= chunk["count"] <= chunk["scanned"] <= root["page_size"]
            or chunk["manifest_id"] in ids
        ):
            raise ValueError("块清单范围或身份冲突")
        UUID(chunk["manifest_id"])
        ids.add(chunk["manifest_id"])
        prior[kind] = chunk["last"]


def receipt(root_hash, descriptor, phase):
    return [{"schema_version": 2, "root_sha256": root_hash, "phase": phase, "chunk": descriptor}]


def existing(c, root, manifest_id, summary):
    row = c.execute(
        "SELECT organization_id::text,station_id::text,unit_id::text,manifest_hash,manifest "
        ",cutoff_at=%s::timestamptz,imported_by_admin_id::text "
        "FROM farm.legacy_pond_imports WHERE manifest_id=%s",
        (root["cutoff_at"], manifest_id),
    ).fetchone()
    if row is not None and row != (
        root["organization_id"],
        root["station_id"],
        root["unit_id"],
        digest(summary),
        summary,
        True,
        root["actor_id"],
    ):
        raise ValueError("数据库块回执与根清单冲突")
    return row is not None


def ensure_unit(c, root, root_hash):
    unit = c.execute(
        "SELECT unit_id::text,organization_id::text,group_id::text,name,code "
        "FROM farm.production_units WHERE station_id=%s AND (unit_id=%s OR name='测试1塘' OR code='测试1')",
        (root["station_id"], root["unit_id"]),
    ).fetchall()
    if unit:
        expected = [(root["unit_id"], root["organization_id"], root["group_id"], "测试1塘", "测试1")]
        own = c.execute(
            "SELECT 1 FROM farm.legacy_pond_imports WHERE unit_id=%s "
            "AND manifest->0->>'root_sha256'=%s LIMIT 1",
            (root["unit_id"], root_hash),
        ).fetchone()
        if unit != expected or not own:
            raise ValueError("同名塘或现有塘不属于本次根清单，不自动合并")
        return
    c.execute(
        "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,code,name) "
        "VALUES(%s,%s,%s,%s,'POND','测试1','测试1塘')",
        tuple(root[key] for key in ("unit_id", "organization_id", "station_id", "group_id")),
    )


def insert(c, root, manifest_id, summary, rows):
    c.execute(
        "INSERT INTO farm.legacy_pond_imports(manifest_id,organization_id,station_id,unit_id,cutoff_at,"
        "manifest_hash,manifest,imported_by_admin_id,reason) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            manifest_id,
            root["organization_id"],
            root["station_id"],
            root["unit_id"],
            root["cutoff_at"],
            digest(summary),
            Jsonb(summary),
            root["actor_id"],
            "仅本地离线副本分块确认；完整身份仅存子表",
        ),
    )
    c.execute(
        "CREATE TEMP TABLE legacy_batch_items(kind text,resource_id text,identity_hash text,"
        "identity jsonb) ON COMMIT DROP"
    )
    with c.cursor().copy("COPY legacy_batch_items FROM STDIN") as writer:
        for row in rows:
            writer.write_row(row)
    c.execute(
        "INSERT INTO farm.legacy_pond_import_items(manifest_id,organization_id,station_id,unit_id,"
        "kind,resource_id,original_identity_hash,original_identity) "
        "SELECT %s,%s,%s,%s,kind,resource_id,identity_hash,identity FROM legacy_batch_items",
        (manifest_id, root["organization_id"], root["station_id"], root["unit_id"]),
    )


def verify_chunk(c, root, chunk):
    rows = c.execute(
        "SELECT resource_id,original_identity_hash FROM farm.legacy_pond_import_items "
        "WHERE organization_id=%s AND kind=%s AND resource_id>%s AND resource_id<=%s "
        "AND manifest_id=%s ORDER BY resource_id",
        (root["organization_id"], chunk["kind"], chunk["after"] or "", chunk["last"], chunk["manifest_id"]),
    ).fetchall()
    if len(rows) != chunk["count"] or digest(rows) != chunk["items_sha256"]:
        raise ValueError("已提交块的身份数量或摘要不一致")


def apply_chunk(c, root, root_hash, chunk):
    summary = receipt(root_hash, chunk, "INCOMPLETE_OFFLINE_PARTIAL_VISIBLE")
    with c.transaction():
        c.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        scope(c, root)
        if existing(c, root, chunk["manifest_id"], summary):
            verify_chunk(c, root, chunk)
            return True
        rows = event_page(c, root, chunk["kind"], chunk["after"])
        if not rows or describe(chunk["kind"], chunk["after"], rows) != {
            key: value for key, value in chunk.items() if key != "manifest_id"
        }:
            raise ValueError("原资料或块范围已改变，未写入本块")
        ensure_unit(c, root, root_hash)
        insert(
            c,
            root,
            chunk["manifest_id"],
            summary,
            ((chunk["kind"], identifier, sha, raw) for identifier, raw, sha in rows if raw is not None),
        )
    return False


def final_summary(root, root_hash):
    return receipt(
        root_hash,
        {"chunks": len(root["chunks"]), "small_items_sha256": digest(root["small_items"])},
        "COMPLETE_LOCAL_IMPORT_ONLY",
    )


def verify_small(c, root):
    kinds = sorted({item["kind"] for item in root["small_items"]})
    rows = c.execute(
        "SELECT kind,resource_id,original_identity_hash FROM farm.legacy_pond_import_items "
        "WHERE organization_id=%s AND kind=ANY(%s::text[]) AND manifest_id=%s ORDER BY kind,resource_id",
        (root["organization_id"], kinds, root["manifest_id"]),
    ).fetchall()
    expected = [
        (item["kind"], item["resource_id"], item["original_identity_hash"]) for item in root["small_items"]
    ]
    if rows != expected:
        raise ValueError("最终回执的小型资料数量或摘要不一致")


def finalize(c, root, root_hash):
    with c.transaction():
        c.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        scope(c, root)
        for chunk in root["chunks"]:
            if not existing(
                c, root, chunk["manifest_id"], receipt(root_hash, chunk, "INCOMPLETE_OFFLINE_PARTIAL_VISIBLE")
            ):
                raise ValueError("尚有未提交块，不能标记完成或绑定设备")
            verify_chunk(c, root, chunk)
        summary = final_summary(root, root_hash)
        if existing(c, root, root["manifest_id"], summary):
            verify_small(c, root)
            return True
        for kind in KINDS:
            chunks = [chunk for chunk in root["chunks"] if chunk["kind"] == kind]
            if event_page(c, root, kind, chunks[-1]["last"] if chunks else None):
                raise ValueError("冻结范围尾部出现未核对资料，保留未完成状态")
        cutoff = c.execute("SELECT %s::timestamptz", (root["cutoff_at"],)).fetchone()[0]
        small, gateways = legacy.candidates(c, root["station_id"], cutoff, include_events=False)
        if small != root["small_items"]:
            raise ValueError("小型资料或当前归属已改变，保留未完成状态")
        ensure_unit(c, root, root_hash)
        insert(
            c,
            root,
            root["manifest_id"],
            summary,
            (
                (
                    item["kind"],
                    item["resource_id"],
                    item["original_identity_hash"],
                    json.dumps(item["original_identity"], ensure_ascii=False),
                )
                for item in small
            ),
        )
        for gateway, *_ in gateways:
            c.execute(
                "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,"
                "recorded_at,recorded_by,basis) VALUES(%s,%s,%s,%s,%s,%s,'LEGACY_CONFIRMED')",
                (
                    root["organization_id"],
                    root["station_id"],
                    root["unit_id"],
                    gateway,
                    root["cutoff_at"],
                    root["actor_id"],
                ),
            )
            entry = next(
                item for item in small if item["kind"] == "GATEWAY" and item["resource_id"] == str(gateway)
            )
            for revision in entry["original_identity"]["config_revisions"]:
                c.execute(
                    "SELECT admin_rpc.pond_declare_legacy_configuration(%s,%s,%s,%s)",
                    (gateway, root["unit_id"], int(revision["revision"]), root["manifest_id"]),
                )
    return False


def apply(c, root, root_hash, progress=print):
    validate(root, root_hash)
    with c.transaction():
        c.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        scope(c, root)
        if not existing(c, root, root["manifest_id"], final_summary(root, root_hash)):
            cutoff = c.execute("SELECT %s::timestamptz", (root["cutoff_at"],)).fetchone()[0]
            small, _ = legacy.candidates(c, root["station_id"], cutoff, include_events=False)
            if small != root["small_items"]:
                raise ValueError("小型资料或当前归属已改变，未开始新块")
    if not root["small_items"] and not any(chunk["count"] for chunk in root["chunks"]):
        return {"status": "NO_UNASSIGNED_DATA", "created": False}
    for index, chunk in enumerate(root["chunks"], 1):
        replayed = apply_chunk(c, root, root_hash, chunk)
        progress(
            json.dumps(
                {
                    "status": "INCOMPLETE_OFFLINE_PARTIAL_VISIBLE",
                    "chunk": index,
                    "chunks": len(root["chunks"]),
                    "replayed": replayed,
                },
                ensure_ascii=False,
            )
        )
    replayed = finalize(c, root, root_hash)
    return {
        "status": "COMPLETE_LOCAL_IMPORT_ONLY",
        "unit_id": root["unit_id"],
        "replayed": replayed,
        "items": len(root["small_items"]) + sum(chunk["count"] for chunk in root["chunks"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-dsn-file", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--application-and-workers-stopped", action="store_true", required=True)
    parser.add_argument("--station", type=UUID)
    parser.add_argument("--group", type=UUID)
    parser.add_argument("--actor", type=UUID)
    parser.add_argument("--source-sha256")
    parser.add_argument("--page-size", type=int, default=MAX_PAGE)
    parser.add_argument("--apply-sha256")
    args = parser.parse_args()
    dsn = guarded_dsn(args.owner_dsn_file)
    with psycopg.connect(
        dsn, autocommit=True, hostaddr="127.0.0.1", application_name="huahai_legacy_offline_import"
    ) as c:
        if args.apply_sha256:
            result = apply(c, json.loads(private_file(args.manifest)), args.apply_sha256)
        else:
            if not all((args.station, args.group, args.actor, args.source_sha256)):
                raise ValueError("生成清单需要基地、管理组、操作人及源备份sha256")
            root = plan(c, args.station, args.group, args.actor, args.source_sha256, args.page_size)
            fd = os.open(args.manifest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as output:
                json.dump(root, output, ensure_ascii=False, indent=2)
            result = {
                "status": "PLANNED_OFFLINE_NOT_IMPORTED",
                "sha256": digest(root),
                "chunks": len(root["chunks"]),
                "small_items": len(root["small_items"]),
                "events": sum(chunk["count"] for chunk in root["chunks"]),
                "scanned_events": sum(chunk["scanned"] for chunk in root["chunks"]),
                "database_written": False,
            }
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, psycopg.Error) as error:
        print(
            json.dumps(
                {
                    "status": "INCOMPLETE_OFFLINE_CHECK_DATABASE_RECEIPTS",
                    "reason": str(error) if isinstance(error, ValueError) else type(error).__name__,
                },
                ensure_ascii=False,
            )
        )
        raise SystemExit(1) from None
