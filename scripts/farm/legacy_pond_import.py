"""显式本地演练：冻结一基地未分塘资料，核对清单后归入测试1塘。"""

import argparse
import json
import os
import re
import stat
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from huahai_iot_admin.postgres_phase3 import PostgresPhase3Mixin
from huahai_iot_admin.postgres_phase4 import PostgresPhase4Mixin
from huahai_iot_admin.screen_pond_legacy import advice_identity, inspection_identity
from huahai_iot_admin.security import canonical_json_hash
from huahai_iot_farm.repository import serializable


def complete_source(cursor):
    """10001表示资料未扫描完整；被排除项也不能让后续合法资料静默丢失。"""
    for number, item in enumerate(cursor, 1):
        if number > 10000:
            raise ValueError("本地演练原资料超过10000项，未截断或写入，请另行准备分批迁移方案")
        yield item


def candidates(c, station, cutoff, *, include_events=True):
    rows = []

    def add(kind, identifier, identity, sql_hash=False):
        digest = (
            c.execute(
                "SELECT encode(public.digest(convert_to(%s::jsonb::text,'UTF8'),'sha256'),'hex')",
                (Jsonb(identity),),
            ).fetchone()[0]
            if sql_hash
            else canonical_json_hash(identity)
        )
        rows.append(
            {
                "kind": kind,
                "resource_id": str(identifier),
                "original_identity": identity,
                "original_identity_hash": digest,
            }
        )

    gateways = c.execute(
        "SELECT g.gateway_id,g.station_id,g.node_id,g.gateway_code,cs.desired_revision,cs.reported_revision "
        "FROM iot.gateways g "
        "LEFT JOIN iot.sensor_configuration_state cs USING(gateway_id) WHERE g.station_id=%s "
        "AND NOT EXISTS(SELECT 1 FROM farm.gateway_pond_targets t WHERE t.gateway_id=g.gateway_id) "
        "AND NOT EXISTS(SELECT 1 FROM farm.collection_resources r "
        "WHERE r.kind='GATEWAY' AND r.id=g.gateway_id) "
        "AND NOT EXISTS(SELECT 1 FROM iot.sensor_configuration_versions v "
        "CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d "
        "JOIN farm.unit_point_bindings b ON b.point_id::text=d->>'point_id' WHERE v.gateway_id=g.gateway_id) "
        "ORDER BY g.gateway_id",
        (station,),
    ).fetchall()
    gateway_ids = [row[0] for row in gateways]
    for gateway, base, node, code, desired, reported in gateways:
        revisions = [
            row[0]
            for row in c.execute(
                "SELECT jsonb_build_object('revision',revision::text,'payload_hash',payload_hash::text) "
                "FROM iot.sensor_configuration_versions WHERE gateway_id=%s "
                "AND revision=ANY(%s::bigint[]) AND created_at<=%s ORDER BY revision",
                (gateway, list({value for value in (desired, reported) if value is not None}), cutoff),
            )
        ]
        add(
            "GATEWAY",
            gateway,
            {
                "gateway_id": str(gateway),
                "station_id": str(base),
                "node_id": node,
                "gateway_code": code,
                "config_revisions": revisions,
            },
        )
    for point, base, name in c.execute(
        "SELECT point_id,station_id,name FROM iot.measurement_points p WHERE station_id=%s "
        "AND NOT EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.point_id=p.point_id) "
        "AND NOT EXISTS(SELECT 1 FROM farm.pond_measurement_points b WHERE b.point_id=p.point_id) "
        "ORDER BY point_id",
        (station,),
    ):
        add("POINT", point, {"point_id": str(point), "station_id": str(base), "name": name})
    if include_events:
        for event, identity in complete_source(
            c.execute(
                "SELECT e.event_id,farm.screen_pond_channel_identity(e.event_id) FROM iot.channel_ingest e "
                "WHERE e.station_id=%s AND e.gateway_id=ANY(%s::uuid[]) "
                "AND e.state='STORED' AND e.stored_at<=%s "
                "AND e.observed_at_ms<=extract(epoch FROM %s::timestamptz)*1000 "
                "ORDER BY e.event_id LIMIT 10001",
                (station, gateway_ids, cutoff, cutoff),
            )
        ):
            if identity:
                add("CHANNEL_EVENT", event, identity, True)
        for event, identity in complete_source(
            c.execute(
                "SELECT e.event_id,jsonb_build_object('schema_version',1,'kind','LEGACY_OBSERVATION',"
                "'observation',to_jsonb(e),'ingest',to_jsonb(i)) FROM iot.observation_events e "
                "JOIN iot.ingest_messages i ON i.message_id=e.ingest_message_id WHERE e.station_id=%s "
                "AND (i.gateway_id IS NULL OR i.gateway_id=ANY(%s::uuid[])) AND i.status='PROCESSED' "
                "AND i.processed_at<=%s AND e.created_at<=%s AND e.observed_at<=%s "
                "AND e.metadata->>'unit_id' IS NULL AND e.metadata->>'point_id' IS NULL "
                "AND NOT EXISTS(SELECT 1 FROM farm.batch_profiles b WHERE b.batch_id=e.batch_id) "
                "ORDER BY e.event_id LIMIT 10001",
                (station, gateway_ids, cutoff, cutoff, cutoff),
            )
        ):
            add("LEGACY_OBSERVATION", event, identity, True)
    batches = {
        str(row["batch_id"]): PostgresPhase3Mixin._batch(row)
        for (row,) in c.execute(
            "SELECT admin_rpc.batch_json(b) FROM iot.production_batches b WHERE b.station_id=%s "
            "AND NOT EXISTS(SELECT 1 FROM farm.batch_profiles p WHERE p.batch_id=b.batch_id)",
            (station,),
        )
    }
    for (raw,) in complete_source(
        c.execute(
            "SELECT admin_rpc.inspection_json(i) FROM iot.inspection_records i "
            "JOIN iot.production_batches b USING(batch_id) WHERE b.station_id=%s "
            "AND i.result_status IN('PASS','FAIL','INCONCLUSIVE') AND i.cancelled_at IS NULL "
            "AND i.created_at<=%s AND i.reported_at<=%s ORDER BY i.inspection_id LIMIT 10001",
            (station, cutoff, cutoff),
        )
    ):
        record = PostgresPhase3Mixin._inspection(raw)
        if record.batch_id in batches:
            add("INSPECTION", record.inspection_id, inspection_identity(record, batches[record.batch_id]))
    for (raw,) in complete_source(
        c.execute(
            "SELECT admin_rpc.phase4_advice_json(a) FROM iot.decision_advice a WHERE station_id=%s "
            "AND review_status='APPROVED' AND generated_at<=%s ORDER BY advice_id LIMIT 10001",
            (station, cutoff),
        )
    ):
        record = PostgresPhase4Mixin._advice(raw)
        if (
            record.reviewed_at
            and record.reviewed_at <= cutoff
            and (not record.batch_id or record.batch_id in batches)
        ):
            add("ADVICE", record.advice_id, advice_identity(record, batches.get(record.batch_id)))
    for alert, identity in complete_source(
        c.execute(
            "WITH eligible AS MATERIALIZED ("
            "SELECT a.alert_id,farm.legacy_alert_identity(a.alert_id,%s) identity FROM iot.alerts a "
            "WHERE a.station_id=%s AND a.created_at<=%s AND a.triggered_at<=%s) "
            "SELECT alert_id,identity FROM eligible WHERE identity IS NOT NULL ORDER BY alert_id LIMIT 10001",
            (cutoff, station, cutoff, cutoff),
        )
    ):
        if identity:
            add("LEGACY_ALERT", alert, identity, True)
    if len(rows) > 10000:
        raise ValueError("本地演练清单超过10000项，未截断或写入，请另行准备分批迁移方案")
    return sorted(rows, key=lambda row: (row["kind"], row["resource_id"])), gateways


def destination(c, station, group, actor):
    base = c.execute("SELECT organization_id FROM iot.stations WHERE station_id=%s", (station,)).fetchone()
    if (
        not base
        or not c.execute(
            "SELECT 1 FROM farm.management_groups WHERE group_id=%s AND station_id=%s AND organization_id=%s",
            (group, station, base[0]),
        ).fetchone()
    ):
        raise ValueError("请选择该基地明确的管理组")
    if not c.execute(
        "SELECT 1 FROM iam.admin_users WHERE user_id=%s AND status='ACTIVE'", (actor,)
    ).fetchone():
        raise ValueError("操作人不是有效后台账号")
    return base[0]


def plan(c, station, group, actor):
    organization = destination(c, station, group, actor)
    c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(organization),))
    cutoff = c.execute("SELECT clock_timestamp()").fetchone()[0]
    items, _ = candidates(c, station, cutoff)
    return serializable(
        {
            "schema_version": 1,
            "organization_id": organization,
            "station_id": station,
            "group_id": group,
            "unit_id": uuid4(),
            "manifest_id": uuid4(),
            "actor_id": actor,
            "cutoff_at": cutoff,
            "items": items,
        }
    )


def apply(c, document, expected_hash):
    if document.get("schema_version") != 1 or canonical_json_hash(document) != expected_hash:
        raise ValueError("清单版本或核对摘要不一致，未执行")
    for identifier in ("organization_id", "station_id", "group_id", "unit_id", "manifest_id", "actor_id"):
        UUID(document[identifier])
    organization = destination(c, document["station_id"], document["group_id"], document["actor_id"])
    if str(organization) != document["organization_id"]:
        raise ValueError("基地或管理组的当前公司与清单不一致，未执行")
    c.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended('farm-collection:'||%s,0))",
        (document["organization_id"],),
    )
    previous = c.execute(
        "SELECT unit_id FROM farm.legacy_pond_imports WHERE station_id=%s AND manifest_hash=%s",
        (document["station_id"], expected_hash),
    ).fetchone()
    if previous:
        return {"unit_id": str(previous[0]), "replayed": True}
    if not document["items"]:
        return {"created": False, "reason": "NO_UNASSIGNED_DATA"}
    c.execute("SELECT set_config('farm.organization_id',%s,true)", (document["organization_id"],))
    cutoff = c.execute("SELECT %s::timestamptz", (document["cutoff_at"],)).fetchone()[0]
    items, gateways = candidates(c, document["station_id"], cutoff)
    if items != document["items"]:
        raise ValueError("原资料或归属已改变，请重新生成并核对清单")
    if c.execute(
        "SELECT 1 FROM farm.production_units WHERE station_id=%s AND (name='测试1塘' OR code='测试1')",
        (document["station_id"],),
    ).fetchone():
        raise ValueError("该基地已存在同名或同编号塘，保留原档案，不自动合并")
    c.execute(
        "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,code,name) "
        "VALUES(%s,%s,%s,%s,'POND','测试1','测试1塘')",
        tuple(document[key] for key in ("unit_id", "organization_id", "station_id", "group_id")),
    )
    c.execute(
        "INSERT INTO farm.legacy_pond_imports(manifest_id,organization_id,station_id,unit_id,"
        "cutoff_at,manifest_hash,manifest,"
        "imported_by_admin_id,reason) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'本地旧数据分塘清单确认')",
        (
            document["manifest_id"],
            document["organization_id"],
            document["station_id"],
            document["unit_id"],
            cutoff,
            expected_hash,
            Jsonb(document["items"]),
            document["actor_id"],
        ),
    )
    for item in items:
        c.execute(
            "INSERT INTO farm.legacy_pond_import_items(manifest_id,organization_id,station_id,unit_id,"
            "kind,resource_id,"
            "original_identity_hash,original_identity) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                document["manifest_id"],
                document["organization_id"],
                document["station_id"],
                document["unit_id"],
                item["kind"],
                item["resource_id"],
                item["original_identity_hash"],
                Jsonb(item["original_identity"]),
            ),
        )
    for gateway, _, _, _, _, _ in gateways:
        c.execute(
            "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,"
            "gateway_id,recorded_at,recorded_by,basis) "
            "VALUES(%s,%s,%s,%s,%s,%s,'LEGACY_CONFIRMED')",
            (
                document["organization_id"],
                document["station_id"],
                document["unit_id"],
                gateway,
                cutoff,
                document["actor_id"],
            ),
        )
        entry = next(
            item for item in items if item["kind"] == "GATEWAY" and item["resource_id"] == str(gateway)
        )
        for revision in entry["original_identity"]["config_revisions"]:
            c.execute(
                "SELECT admin_rpc.pond_declare_legacy_configuration(%s,%s,%s,%s)",
                (gateway, document["unit_id"], int(revision["revision"]), document["manifest_id"]),
            )
    return {"unit_id": document["unit_id"], "items": len(items), "replayed": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-dsn-file", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--station", type=UUID)
    parser.add_argument("--group", type=UUID)
    parser.add_argument("--actor", type=UUID)
    parser.add_argument("--apply-sha256")
    args = parser.parse_args()
    info = args.owner_dsn_file.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("连接文件必须为本人所有的私密普通文件")
    dsn = args.owner_dsn_file.read_text().strip()
    settings = conninfo_to_dict(dsn)
    if (
        settings.get("host") != "127.0.0.1"
        or settings.get("port") != "55461"
        or not re.fullmatch(r"huahai_farm_audit_pond_context_[0-9a-f]{10}", settings.get("dbname", ""))
        or settings.get("service")
        or settings.get("servicefile")
        or settings.get("options")
        or settings.get("hostaddr", "127.0.0.1") != "127.0.0.1"
        or os.environ.get("PGHOSTADDR", "127.0.0.1") != "127.0.0.1"
        or os.environ.get("PGSERVICE")
    ):
        raise ValueError("仅允许专用本机审计库")
    with psycopg.connect(dsn) as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        if args.apply_sha256:
            document = json.loads(args.manifest.read_text())
            result = apply(c, document, args.apply_sha256)
        else:
            if not all((args.station, args.group, args.actor)):
                raise ValueError("生成清单需要明确基地、管理组和操作人")
            document = plan(c, args.station, args.group, args.actor)
            fd = os.open(args.manifest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as output:
                json.dump(document, output, ensure_ascii=False, indent=2)
            result = {
                "sha256": canonical_json_hash(document),
                "items": len(document["items"]),
                "database_written": False,
            }
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
