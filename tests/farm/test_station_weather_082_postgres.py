"""地块底座第 2 期（SQL 082）：farm.station_weather_rows 按基地读气象站读数，以及回退。
前提：本地专用测试库（已执行到 next/077）。每个用例在一个事务内执行 082（去掉 BEGIN/COMMIT）、造数，
结束整体回滚。读数的造法照 test_insurer_monitor_postgres._probe：合成盒子 + 直接写 iot.channel_ingest。
名称都是随机假值。"""

import hashlib
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from test_insurers_070_postgres import DSN_FILE, ROOT, _admin_user, _company, _strip
from test_koi_fast_series_045_postgres import gateway, store

NEXT = ROOT / "sql/baseline/next"
UP = NEXT / "082_station_weather_rows.sql"
DOWN = NEXT / "rollback/082_station_weather_rows_down.sql"
FN = "farm.station_weather_rows"
WEATHER = {41101: ("air", "℃"), 41117: ("rain", "mm")}


@contextmanager
def _tx():
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            c.execute(_strip(UP.read_text()))
            yield c
        finally:
            c.rollback()


@pytest.fixture
def scene():
    with _tx() as c:
        # 本机测试库的指标目录是空表：补两个气象指标
        # （照 test_ai_report_end_to_end_postgres，replica 跳过触发器）
        c.execute("SET LOCAL session_replication_role=replica")
        for code, (_, unit) in WEATHER.items():
            if c.execute("SELECT 1 FROM iot.metric_definitions WHERE code=%s", (code,)).fetchone():
                continue
            version = c.execute(
                "INSERT INTO iot.metric_definition_versions(code,version_no,direction_domain,name,unit,"
                "value_type,registry_status,protocol_version,source_document_ref,snapshot_hash,status,"
                "approved_at,effective_at) VALUES(%s,1,'STATION_REPORT',%s,%s,'NUMBER','ACTIVE','v2.1',"
                "'pre-004 runtime snapshot; requires source reconciliation',%s,'EFFECTIVE',now(),now()) "
                "RETURNING version_id",
                (code, f"气象{code}", unit, hashlib.sha256(f"082-{code}".encode()).hexdigest()),
            ).fetchone()[0]
            c.execute(
                "INSERT INTO iot.metric_definitions(code,name,unit,value_type,registry_status,"
                "current_version_id) VALUES(%s,%s,%s,'NUMBER','ACTIVE',%s)",
                (code, f"气象{code}", unit, version),
            )
        c.execute("SET LOCAL session_replication_role=origin")
        admin = _admin_user(c, "气象测试", platform=False)[0]
        yield SimpleNamespace(c=c, admin=admin, now=datetime.now(UTC))


def MS(seconds):  # noqa: N802
    return int(datetime.now(UTC).timestamp() * 1000) + seconds * 1000


def field_only_station(s):
    """一家公司、一个基地，基地里只有一块地块（没有塘）。返回 (station, field)。"""
    farm = _company(s.c, "地块气象" + uuid4().hex[:6], units=0)
    field = s.c.execute(
        "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
        "SELECT organization_id,station_id,group_id,'FIELD','荔枝一区' FROM farm.management_groups "
        "WHERE station_id=%s RETURNING unit_id",
        (farm.station,),
    ).fetchone()[0]
    s.org = farm.org
    return farm.station, str(field)


def weather_point(s, station, readings):
    """一个合成气象盒子：readings = {指标: [值…]}，每个指标按 5 分钟一条写在最近半小时内。返回测点。"""
    point = str(uuid4())
    s.c.execute(
        "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,'气象站',%s)",
        (point, station, s.admin),
    )
    extra = [
        (f"{WEATHER[code][0]}-{point[:8]}", WEATHER[code][0], code, WEATHER[code][1]) for code in readings
    ]
    gw, configs = gateway(
        s.c,
        None,
        station,
        s.admin,
        "w" + uuid4().hex[:6],
        "do-" + point[:8],
        [(1, point, s.now - timedelta(days=3))],
        extra=extra,
    )
    for index, values in enumerate(readings.values(), start=1):
        for n, value in enumerate(values):
            store(
                s.c,
                gw,
                station,
                configs[1]["config"],
                1,
                s.now - timedelta(minutes=5 * (n + 1)),
                value,
                channel=index,
            )
    return point


def set_weather_source(s, station, points):
    s.c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过修订记录外键
    s.c.execute(
        "INSERT INTO farm.alert_weather_sources(organization_id,station_id,version,observed_point_ids,"
        "location_proof,station_snapshot,record_id,updated_by) "
        "VALUES(%s,%s,1,%s::uuid[],'{}','{}',gen_random_uuid(),gen_random_uuid())",
        (s.org, station, points),
    )
    s.c.execute("SET LOCAL session_replication_role=origin")


def as_member(s, can_read):
    """建一名公司成员，范围只含 can_read 里的单元（空表示什么都读不到）。"""
    user = s.c.execute(
        "INSERT INTO farm.business_users(display_name,phone) VALUES('成员',%s) RETURNING user_id",
        ("+86139" + str(uuid4().int)[:8],),
    ).fetchone()[0]
    membership = s.c.execute(
        "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
        "VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id",
        (s.org, user),
    ).fetchone()[0]
    for unit in can_read:
        s.c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "VALUES(%s,%s,%s,%s)",
            (s.org, membership, unit, user),
        )
    s.actor = str(user)


def call_rows(s, fn, *args):
    c = s.c
    with c.transaction():
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        c.execute(
            "SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id',%s,true)",
            (s.org, s.actor),
        )
        cur = c.cursor(row_factory=dict_row)
        rows = cur.execute(f"SELECT * FROM {fn}({','.join(['%s'] * len(args))})", args).fetchall()
        c.execute("RESET ROLE")  # 出错时整个保存点回滚，角色和会话设置随之还原
        return rows


def test_rows_for_a_station_that_has_only_fields(scene):
    station, field = field_only_station(scene)  # 没有塘
    point = weather_point(scene, station, readings={41101: ["23.4"], 41117: ["1.2", "1.5"]})
    set_weather_source(scene, station, [point])
    as_member(scene, can_read=[field])
    rows = call_rows(scene, FN, station, MS(-3600), MS(0))
    assert sorted({r["frozen"]["metric_code"] for r in rows}) == [41101, 41117]
    assert len(rows) == 3 and [r["observed_at_ms"] for r in rows] == sorted(r["observed_at_ms"] for r in rows)
    assert rows[0]["source_context"]["source_version"] == 1


def test_metric_codes_filter_keeps_only_requested_whitelisted_metrics(scene):
    station, field = field_only_station(scene)
    point = weather_point(scene, station, readings={41101: ["23.4"], 41117: ["1.2", "1.5"]})
    set_weather_source(scene, station, [point])
    as_member(scene, can_read=[field])
    rows = call_rows(scene, FN, station, MS(-3600), MS(0), [41117])
    assert [r["frozen"]["metric_code"] for r in rows] == [41117, 41117]
    air = call_rows(scene, FN, station, MS(-3600), MS(0), [41101])
    assert [r["frozen"]["metric_code"] for r in air] == [41101]
    assert len(call_rows(scene, FN, station, MS(-3600), MS(0), None)) == 3


def test_nothing_without_configuration_and_404_without_any_readable_unit(scene):
    station, field = field_only_station(scene)
    as_member(scene, can_read=[field])
    assert call_rows(scene, FN, station, MS(-3600), MS(0)) == []
    as_member(scene, can_read=[])
    with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"):
        call_rows(scene, FN, station, MS(-3600), MS(0))


def test_window_is_capped(scene):
    station, field = field_only_station(scene)
    as_member(scene, can_read=[field])
    with pytest.raises(psycopg.Error, match="VALIDATION_FAILED"):
        call_rows(scene, FN, station, MS(-9 * 86400), MS(0))


def test_only_runtime_may_call_and_rollback_reapplies(scene):
    c = scene.c
    sig = "farm.station_weather_rows(uuid,bigint,bigint,integer[])"
    grantees = {
        r[0]
        for r in c.execute(
            "SELECT grantee::regrole::text FROM pg_proc p, aclexplode(p.proacl) a "
            "WHERE p.oid=%s::regprocedure AND a.privilege_type='EXECUTE'",
            (sig,),
        ).fetchall()
    }
    assert grantees == {"huahai_farm_iot_read_owner", "huahai_farm_runtime"}
    c.execute(_strip(DOWN.read_text()))
    c.execute(_strip(DOWN.read_text()))  # 可重复执行
    assert c.execute("SELECT to_regprocedure(%s)", (sig,)).fetchone()[0] is None
    c.execute(_strip(UP.read_text()))
    assert c.execute("SELECT to_regprocedure(%s)", (sig,)).fetchone()[0] is not None
