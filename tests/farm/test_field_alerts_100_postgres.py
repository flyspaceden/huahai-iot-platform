"""第 4 期 Task 1（SQL 100）：基地天气预警种类（farm.alerts 的 WEATHER + hazard）、保险提醒接受天气预警、
后台评价进程挑上只有地块或只有气象站的公司；另验 field_scene.member_with 能按权限建成员。
只测主流程：天气预警的形状与“每个基地每种灾害一条进行中”、保险提醒发给这个基地里任一单元开了“预警”的人、
塘口水质预警的保险提醒迁移前后一致、评价范围、回退后恢复原样。
前提：本地专用测试库（已执行到 next/099）。每个用例在一个事务内执行 100（去掉 BEGIN/COMMIT）、造数，
结束整体回滚，不把 100 提交进库。member_with 用例走真实 HTTP（people_scene），数据提交在一家新公司里。"""

from uuid import uuid4

import psycopg
import pytest
from field_scene import make_field, member_with
from people_scene import scene  # noqa: F401
from test_insurers_070_postgres import (
    DSN_FILE,
    ROOT,
    _act_as,
    _add_member,
    _admin_user,
    _body,
    _company,
    _create,
    _save_grant,
    _strip,
)

NEXT = ROOT / "sql/baseline/next"
UP = "100_field_weather_alerts.sql"
DOWN = "rollback/100_field_weather_alerts_down.sql"


def run_migration(c, name):
    c.execute(_strip((NEXT / name).read_text()))


@pytest.fixture
def tx():
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            c.farm = _company(c, "天气预警养殖", units=1)
            # 一个事务只建一个平台超管（会话令牌摘要是固定值，建两个会撞唯一键）
            c.admin = _admin_user(c, "天气提醒平台超管", platform=True)
            yield c
        finally:
            c.rollback()


def _owner(c):
    c.execute("RESET ROLE")
    c.execute("SELECT set_config('farm.organization_id','',true),set_config('farm.actor_id','',true)")


def _one(c, sql, params=()):
    return c.execute(sql, params).fetchone()[0]


def make_station(c, org=None):
    """本公司（默认 tx 的公司）再建一个在用基地，带一个塘组；返回 station_id。"""
    org = org or c.farm.org
    station = _one(
        c,
        "INSERT INTO iot.stations(organization_id,station_code,name,station_type) "
        "VALUES(%s,%s,%s,'AQUACULTURE') RETURNING station_id",
        (org, "W100-" + uuid4().hex[:12], "天气基地" + uuid4().hex[:4]),
    )
    c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
    c.execute(
        "INSERT INTO farm.management_groups(organization_id,station_id,name) VALUES(%s,%s,'一组')",
        (org, station),
    )
    return str(station)


def make_unit(c, unit_type, *, station=None, org=None):
    org = org or c.farm.org
    station = station or (c.farm.station if org == c.farm.org else make_station(c, org))
    group = _one(c, "SELECT group_id FROM farm.management_groups WHERE station_id=%s LIMIT 1", (station,))
    return str(
        _one(
            c,
            "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,%s) RETURNING unit_id",
            (org, station, group, unit_type, unit_type + uuid4().hex[:4]),
        )
    )


def insert_alert(c, *, kind, station=None, unit=None, hazard=None, metric_code=None):
    """属主直接插一条进行中的预警（照 test_insurer_076_postgres._alert）。"""
    if unit and not station:
        station = _one(c, "SELECT station_id FROM farm.production_units WHERE unit_id=%s", (unit,))
    with c.transaction():  # 保存点：违反约束时只撤这一条
        return str(
            _one(
                c,
                """INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,
 hazard,peak_value,last_value,threshold_text,opened_at)
 VALUES(%s,%s,%s,%s,%s,'WARNING',%s,60,60,'测试线',now()-interval '5 minutes') RETURNING alert_id""",
                (c.farm.org, unit, station, kind, metric_code, hazard),
            )
        )


def _insurer(c, units, *, categories=("ALERTS",)):
    """平台超管建一家保险公司、一个人，按单元授权（照 test_insurer_076_postgres 的 scene）。返回 user_id。"""
    _act_as(c, *c.admin)
    insurer = _create(c, "天气提醒" + uuid4().hex[:6])
    person = _add_member(c, insurer["insurer_id"], "+86139" + str(uuid4().int)[:8])
    _save_grant(c, insurer["insurer_id"], _body(c.farm, units=units, categories=categories))
    _owner(c)
    return person["user_id"]


def grant_alerts(c, *, units):
    return _insurer(c, units)


def call_enqueue(c, alert, purpose):
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true)", (c.farm.org,))
    try:
        return _one(c, "SELECT farm.insurer_alert_enqueue(%s,%s)", (alert, purpose))
    finally:
        _owner(c)


def delivery_units(c, alert):
    return {
        str(r[0])
        for r in c.execute(
            "SELECT unit_id FROM farm.insurer_alert_deliveries WHERE alert_id=%s", (alert,)
        ).fetchall()
    }


OA = "wx-oa-test"
STEADY = ("organization_name", "station_name", "unit_name", "metric_code", "severity", "last_value")


def bind_oa(c, user):
    """给保险人员绑服务号（属主直接写，照 076 的 insurer_oa_bind 结果）。"""
    c.execute(
        "INSERT INTO farm.insurer_channel_bindings(user_id,channel,appid,external_id) "
        "VALUES(%s,'WECHAT_OA',%s,%s)",
        (user, OA, "oa-" + uuid4().hex[:8]),
    )


def reserve_oa(c, alert, purpose="OPEN"):
    """取这条预警的服务号发送记录并预约（运行账号、公司身份），返回 reserve 的结果。"""
    delivery = _one(
        c,
        "SELECT delivery_id FROM farm.insurer_alert_deliveries WHERE alert_id=%s AND channel='WECHAT_OA' "
        "AND purpose=%s",
        (alert, purpose),
    )
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true)", (c.farm.org,))
    try:
        return _one(c, "SELECT farm.insurer_alert_reserve(%s,NULL,%s,NULL)", (delivery, OA))
    finally:
        _owner(c)


def pond_water_enqueue_result(c):
    """同一口塘、同一个授权了它的保险人员：一条水质预警 OPEN 后 RECOVER 的结果（保存点里做，结束撤回）。"""
    with c.transaction(force_rollback=True):
        pond = c.farm.units[0]
        bind_oa(c, _insurer(c, [pond]))
        alert = str(
            _one(
                c,
                """INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,
 condition,peak_value,last_value,threshold_text,opened_at)
 VALUES(%s,%s,%s,'WATER',41206,'WARNING','ACTIVE',2.8,3.2,'低于 4 mg/L',now()-interval '30 minutes')
 RETURNING alert_id""",
                (c.farm.org, pond, c.farm.station),
            )
        )
        opened = call_enqueue(c, alert, "OPEN")
        again = call_enqueue(c, alert, "OPEN")
        reserved = reserve_oa(c, alert)
        assert reserved["alert"]["alert_id"] == alert and reserved["alert"]["unit_id"] == pond
        reserve = (
            reserved["channel"],
            reserved["purpose"],
            sorted(reserved["alert"]),
            {k: reserved["alert"][k] for k in STEADY},
        )
        c.execute(
            "UPDATE farm.insurer_alert_deliveries SET status='SENT' WHERE alert_id=%s AND purpose='OPEN'",
            (alert,),
        )
        recovered = call_enqueue(c, alert, "RECOVER")
        device = str(
            _one(
                c,
                """INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,severity,gateway_id)
 VALUES(%s,%s,%s,'DEVICE','WARNING',gen_random_uuid()) RETURNING alert_id""",
                (c.farm.org, pond, c.farm.station),
            )
        )
        rows = c.execute(
            "SELECT unit_id::text=%s,channel,purpose,status FROM farm.insurer_alert_deliveries "
            "WHERE alert_id=%s ORDER BY channel,purpose",
            (pond, alert),
        ).fetchall()
        return opened, again, recovered, call_enqueue(c, device, "OPEN"), rows, reserve


def _enable(c, org):
    c.execute(
        "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone,farm_enabled_at) "
        "SELECT station_id,organization_id,'Asia/Shanghai',clock_timestamp() FROM iot.stations "
        "WHERE organization_id=%s ON CONFLICT DO NOTHING",
        (org,),
    )


def org_with_only_field(c):
    """一家只有地块（没有塘、没有提醒项、没有进行中预警）的公司。"""
    farm = _company(c, "只有地块", units=0)
    make_unit(c, "FIELD", station=farm.station, org=farm.org)
    _enable(c, farm.org)
    return farm.org


def org_with_only_weather_source(c):
    """一家只配了气象站测点（没有在用单元）的公司。"""
    farm = _company(c, "只有气象站", units=0)
    c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过修订记录外键
    c.execute(
        "INSERT INTO farm.alert_weather_sources(organization_id,station_id,version,observed_point_ids,"
        "location_proof,station_snapshot,record_id,updated_by) "
        "VALUES(%s,%s,1,ARRAY[gen_random_uuid()],'{}','{}',gen_random_uuid(),gen_random_uuid())",
        (farm.org, farm.station),
    )
    c.execute("SET LOCAL session_replication_role=origin")
    _enable(c, farm.org)
    return farm.org


def scoped_orgs(c, task):
    c.execute("RESET ROLE")
    c.execute(
        "SET LOCAL SESSION AUTHORIZATION huahai_farm_runtime"
    )  # runtime_task_session 要求会话账号是运行账号
    try:
        found, after = set(), None
        while True:
            rows = c.execute(
                "SELECT organization_id FROM farm.runtime_task_scopes(%s,%s,NULL,32)", (task, after)
            ).fetchall()
            found |= {str(r[0]) for r in rows}
            if len(rows) < 32:
                return found
            after = rows[-1][0]
    finally:
        c.execute("RESET SESSION AUTHORIZATION")


# ── 用例 ────────────────────────────────────────────────────────────────────────────


def test_weather_alert_shape_and_one_active_per_hazard(tx):
    run_migration(tx, UP)
    station = make_station(tx)
    insert_alert(tx, kind="WEATHER", station=station, hazard="RAIN", metric_code=41117)
    with pytest.raises(psycopg.errors.UniqueViolation):
        insert_alert(tx, kind="WEATHER", station=station, hazard="RAIN", metric_code=41117)
    insert_alert(tx, kind="WEATHER", station=station, hazard="WIND", metric_code=41104)  # 另一种灾害可以
    with pytest.raises(psycopg.errors.CheckViolation):
        insert_alert(tx, kind="WEATHER", station=station, hazard=None, metric_code=41117)
    with pytest.raises(psycopg.errors.CheckViolation):
        insert_alert(tx, kind="WATER", unit=make_unit(tx, "POND"), metric_code=41206, hazard="RAIN")


def test_insurer_enqueue_weather_goes_to_people_with_alerts_on_any_unit_of_the_base(tx):
    run_migration(tx, UP)
    station = make_station(tx)
    a, b = make_unit(tx, "FIELD", station=station), make_unit(tx, "FIELD", station=station)
    grant_alerts(tx, units=[b])  # 只给 b 开了“预警”
    alert = insert_alert(tx, kind="WEATHER", station=station, hazard="WIND", metric_code=41104)
    assert call_enqueue(tx, alert, "OPEN") == 2  # 一个人 × 两个渠道
    assert delivery_units(tx, alert) == {str(b)}
    other = insert_alert(tx, kind="WEATHER", station=make_station(tx), hazard="RAIN", metric_code=41117)
    assert call_enqueue(tx, other, "OPEN") == 0  # 别的基地一个单元都没授权
    assert a not in delivery_units(tx, alert)


def test_weather_enqueue_picks_smallest_unit_and_recover_goes_to_sent_open(tx):
    run_migration(tx, UP)
    station = make_station(tx)
    units = sorted([make_unit(tx, "FIELD", station=station) for _ in range(2)])
    user = grant_alerts(tx, units=units)
    _insurer(tx, units, categories=("READINGS",))  # 没开“预警”的保险公司：收不到
    alert = insert_alert(tx, kind="WEATHER", station=station, hazard="HEAT", metric_code=41101)
    assert call_enqueue(tx, alert, "OPEN") == 2
    assert delivery_units(tx, alert) == {units[0]}  # 能收提醒的单元里 unit_id 最小的
    assert call_enqueue(tx, alert, "OPEN") == 0  # 幂等
    assert call_enqueue(tx, alert, "RECOVER") == 0  # 还没发出去：不发恢复
    tx.execute(
        "UPDATE farm.insurer_alert_deliveries SET status='SENT' WHERE alert_id=%s AND channel='WECHAT_OA'",
        (alert,),
    )
    assert call_enqueue(tx, alert, "RECOVER") == 2
    assert tx.execute(
        "SELECT DISTINCT user_id::text,unit_id::text FROM farm.insurer_alert_deliveries "
        "WHERE alert_id=%s AND purpose='RECOVER'",
        (alert,),
    ).fetchall() == [(user, units[0])]


def test_reserve_weather_alert_returns_base_name_and_hazard(tx):
    run_migration(tx, UP)
    station = make_station(tx)
    unit = make_unit(tx, "FIELD", station=station)
    bind_oa(tx, grant_alerts(tx, units=[unit]))
    alert = insert_alert(tx, kind="WEATHER", station=station, hazard="WIND", metric_code=41104)
    assert call_enqueue(tx, alert, "OPEN") == 2
    got = reserve_oa(tx, alert)
    assert (got["channel"], got["purpose"]) == ("WECHAT_OA", "OPEN") and got["alert"] is not None
    names = tx.execute(
        "SELECT s.name,u.name FROM farm.production_units u JOIN iot.stations s USING(station_id) "
        "WHERE u.unit_id=%s",
        (unit,),
    ).fetchone()
    a = got["alert"]
    assert (a["alert_id"], a["unit_id"], a["kind"], a["hazard"]) == (alert, unit, "WEATHER", "WIND")
    assert (
        (a["station_name"], a["unit_name"]) == names and a["organization_name"] and a["metric_code"] == 41104
    )


def test_pond_water_enqueue_unchanged(tx):
    before = pond_water_enqueue_result(tx)  # 迁移前后对同一条塘口预警的结果一致
    run_migration(tx, UP)
    assert pond_water_enqueue_result(tx) == before
    assert before[:4] == (2, 0, 2, 0)  # OPEN 两个渠道、重复不再记、恢复两个渠道、设备预警不发


def test_evaluate_scope_picks_field_only_and_weather_only_companies(tx):
    field_org, weather_org = org_with_only_field(tx), org_with_only_weather_source(tx)
    assert not ({field_org, weather_org} & scoped_orgs(tx, "evaluate"))  # 迁移前：两家都不挑
    run_migration(tx, UP)
    assert {field_org, weather_org} <= scoped_orgs(tx, "evaluate")


def _body_of(c, signature):
    return _one(c, "SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", (signature,))


def _original(path, head):
    text = (ROOT / path).read_text()
    return text[text.index(head) :].split("AS $$", 1)[1].split("$$;", 1)[0]


def _constraints(c):
    return c.execute(
        "SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid='farm.alerts'::regclass ORDER BY 1"
    ).fetchall()


def test_round_trip_and_refuse_rollback_with_weather_rows(tx):
    before = _constraints(tx)
    run_migration(tx, UP)
    run_migration(tx, UP)  # 可重复执行
    station = make_station(tx)
    insert_alert(tx, kind="WEATHER", station=station, hazard="COLD", metric_code=41101)
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="天气预警"), tx.transaction():
        run_migration(tx, DOWN)
    tx.execute("DELETE FROM farm.alerts WHERE kind='WEATHER'")
    run_migration(tx, DOWN)
    run_migration(tx, DOWN)  # 可重复执行
    assert _constraints(tx) == before
    assert _one(tx, "SELECT to_regclass('farm.alerts_one_active_weather')") is None
    assert (
        _one(
            tx,
            "SELECT count(*) FROM information_schema.columns WHERE table_schema='farm' "
            "AND table_name='alerts' AND column_name='hazard'",
        )
        == 0
    )
    assert _body_of(tx, "farm.insurer_alert_enqueue(uuid,text)") == _original(
        "sql/baseline/next/076_insurer_alert_push.sql",
        "CREATE OR REPLACE FUNCTION farm.insurer_alert_enqueue(",
    )
    assert _body_of(tx, "farm.insurer_alert_reserve(uuid,text,text,text)") == _original(
        "sql/baseline/next/076_insurer_alert_push.sql",
        "CREATE OR REPLACE FUNCTION farm.insurer_alert_reserve(",
    )
    assert _body_of(tx, "farm.runtime_task_scopes(text,uuid,uuid,integer)") == _original(
        "sql/baseline/next/095_ai_report_worker.sql", "CREATE OR REPLACE FUNCTION farm.runtime_task_scopes("
    )
    run_migration(tx, UP)
    assert "WEATHER" in _body_of(tx, "farm.insurer_alert_enqueue(uuid,text)")
    assert _one(
        tx,
        "SELECT has_function_privilege('huahai_farm_runtime','farm.insurer_alert_enqueue(uuid,text)',"
        "'EXECUTE') AND NOT has_function_privilege('public','farm.insurer_alert_enqueue(uuid,text)',"
        "'EXECUTE')",
    )
    assert _one(
        tx,
        "SELECT prosecdef AND pg_get_userbyid(proowner)='huahai_owner' FROM pg_proc "
        "WHERE oid='farm.insurer_alert_enqueue(uuid,text)'::regprocedure",
    )


# ── field_scene.member_with（给 Task 4、5 用）────────────────────────────────────────────


def _effective(scene, client_name):  # noqa: F811
    membership = scene.ids.members[client_name]
    got = scene.client("platform").get(scene.path(f"/members/{membership}/permissions"))
    assert got.status_code == 200, got.text
    return set(got.json()["data"]["effective_permissions"])


def test_member_with_has_only_the_given_permissions_on_the_given_units(scene):  # noqa: F811
    from huahai_iot_farm.permission_items import BASE_FARM_CODES

    field = make_field(scene)
    reader = member_with(scene, ["iot.alerts.read"], units=[field])
    recorder = member_with(scene, ["production.observation"], units=[field])
    assert _effective(scene, reader.member_name) == BASE_FARM_CODES | {"iot.alerts.read"}
    # 隐含的读码跟着带上（记观察 → 看养殖记录）
    assert _effective(scene, recorder.member_name) == BASE_FARM_CODES | {
        "production.observation",
        "production.read",
    }
    assert reader.get(scene.path("/alerts")).status_code == 200
    assert recorder.get(scene.path("/alerts")).status_code == 403
    # 只管给定的单元：同基地的塘看不到
    assert reader.get(scene.path(f"/units/{field}")).status_code == 200
    assert reader.get(scene.path(f"/units/{scene.ids.units['east'][0]}")).status_code in (403, 404)
