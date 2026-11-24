"""设备中心探头最后数据时间（SQL 009）：只读函数的属主 / 权限 / 本公司边界 / 回退重放。
只连任务专用本地 PostgreSQL；事务内执行、结束回滚。
前提：本地测试库已执行 next/009（scripts/dev/live_test_db.sh 建库时自动执行 next/*.sql）；
干净库没执行 009 时第一条用例会因“函数不存在”失败，那是环境没准备好，不是回归。"""

import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb
from test_farm_postgres import I

from huahai_iot_farm.local_fixture import LOCAL_PROFILES

ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "sql/baseline/next/009_farm_device_probe_last_data.sql"
DOWN = ROOT / "sql/baseline/next/rollback/009_farm_device_probe_last_data_down.sql"
FUNCTION = "farm.device_probe_last_data(uuid[])"
ORG_A, ORG_B = I["organization_id"], I["other_organization_id"]
FARMER = LOCAL_PROFILES["farmer"]

strip = lambda text: re.sub(r"^(BEGIN|COMMIT);\s*$", "", text, flags=re.M)  # noqa: E731


def owner():
    return psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text().strip())


def _contract(c):
    return c.execute(
        "SELECT r.rolname,p.prosecdef,p.provolatile,"
        "has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE'),"
        "has_function_privilege('public',p.oid,'EXECUTE') "
        "FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner WHERE p.oid=to_regprocedure(%s)",
        (FUNCTION,),
    ).fetchone()


def test_owner_grants_rollback_and_reapply():
    with owner() as c:
        assert _contract(c) == ("huahai_farm_iot_read_owner", True, "s", True, False)
        c.execute(strip(DOWN.read_text()))
        assert c.execute("SELECT to_regprocedure(%s)", (FUNCTION,)).fetchone()[0] is None
        c.execute(strip(DOWN.read_text()))  # 回退可重复执行
        c.execute(strip(UP.read_text()))
        c.execute(strip(UP.read_text()))  # 可重复执行
        assert _contract(c) == ("huahai_farm_iot_read_owner", True, "s", True, False)
        c.rollback()


def test_only_own_company_rows_grouped_by_box_technical_and_physical():
    physical = str(uuid.uuid4())
    with owner() as c:
        found = c.execute(
            "SELECT g.gateway_id::text,g.station_id::text FROM iot.gateways g JOIN iot.stations s"
            " ON s.station_id=g.station_id WHERE s.organization_id=%s LIMIT 1",
            (ORG_A,),
        ).fetchone()
        assert found, "本地库应有本公司的盒子"
        gateway, station = found
        elsewhere = c.execute(
            "SELECT station_id::text FROM iot.stations WHERE station_id<>%s LIMIT 1", (station,)
        ).fetchone()[0]
        now = datetime.now(UTC).replace(microsecond=0)
        technical = "probe-009-" + physical[:8]
        for channel, age, provenance, at_station in (
            ("p009-a-" + physical[:8], timedelta(minutes=5), {"physical_asset_id": physical}, station),
            # 只有计划目标、没有已解析编号：不当作实物编号（归到“没带实物编号”那组）
            ("p009-b-" + physical[:8], timedelta(minutes=1),
             {"config_target": {"physical_asset_id": physical}}, station),
            ("p009-c-" + physical[:8], timedelta(minutes=2), None, station),
            # 盒子以前所在的别的站点的读数（更新）：不返回
            ("p009-d-" + physical[:8], timedelta(seconds=0), {"physical_asset_id": physical}, elsewhere),
        ):
            event = str(uuid.uuid4())
            at = int((now - age).timestamp() * 1000)
            frozen = {"gateway_id": gateway, "station_id": at_station, "channel_id": channel,
                      "config_revision": 1, "asset_id": technical, "metric_code": 41206, "value": 1.0}
            if provenance:
                frozen["collection_provenance"] = provenance
            c.execute(
                "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
                "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) "
                "VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",
                (event, gateway, at_station, event, "a" * 64, Jsonb(frozen),
                 hashlib.sha256((gateway + channel).encode()).hexdigest(), at, at),
            )
        query = (
            "SELECT physical_asset_id,last_observed_at FROM farm.device_probe_last_data(%s::uuid[])"
            " WHERE technical_asset_id=%s ORDER BY physical_asset_id NULLS FIRST"
        )
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        c.execute("SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id',%s,true)",
                  (ORG_A, FARMER))
        mine = c.execute(query, ([gateway], technical)).fetchall()
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (ORG_B,))
        other = c.execute(query, ([gateway], technical)).fetchall()
        c.execute("SELECT set_config('farm.organization_id','',true)")
        nobody = c.execute(query, ([gateway], technical)).fetchall()
        c.rollback()
    # 只认顶层已解析的实物编号；没带的（含只有计划目标的）一组取最新；别的站点的读数不返回
    assert mine == [(None, now - timedelta(minutes=1)), (physical, now - timedelta(minutes=5))]
    assert other == [] and nobody == []
