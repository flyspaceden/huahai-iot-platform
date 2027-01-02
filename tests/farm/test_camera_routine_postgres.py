"""果园摄像头第 1 期 Task 7：例行任务 camera-routine（迁移 122）。

前提：本机任务专用测试库已执行 120–122。任务用运行账号自己开连接，所以造的数据要提交；
公司、人员都是本用例新建的，结束时按公司编号清掉。
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from test_farm_postgres import database  # noqa: F401
from test_koi_summary import task_service
from test_orchard_camera_120_postgres import OWNER_DSN, _camera, _company, _insert, _view

from huahai_iot_farm import task_scopes
from huahai_iot_farm.camera_routine import camera_routine_once

BEIJING = timezone(timedelta(hours=8))
TODAY = datetime.now(BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)


def _owner():
    return psycopg.connect(OWNER_DSN.read_text().strip(), row_factory=dict_row)


def _clean(orgs, user):
    with _owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")  # 视角、轮次只追加，只有测试清理绕过
        actors = [r["actor_id"] for r in c.execute(
            "SELECT actor_id FROM farm.runtime_task_actors WHERE organization_id=ANY(%s)", (orgs,))]
        c.execute("DELETE FROM iot.gateway_credentials WHERE gateway_id IN (SELECT gateway_id "
                  "FROM iot.gateways JOIN iot.stations USING(station_id) WHERE organization_id=ANY(%s))",
                  (orgs,))
        c.execute("DELETE FROM iot.gateways WHERE station_id IN "
                  "(SELECT station_id FROM iot.stations WHERE organization_id=ANY(%s))", (orgs,))
        for row in c.execute(
            "SELECT format('%%I.%%I',n.nspname,t.relname) AS name FROM pg_class t "
            "JOIN pg_namespace n ON n.oid=t.relnamespace JOIN pg_attribute a ON a.attrelid=t.oid "
            "WHERE n.nspname IN('farm','iot') AND t.relkind='r' AND a.attname='organization_id' "
            "AND a.atttypid='uuid'::regtype", ()).fetchall():
            c.execute(f"DELETE FROM {row['name']} WHERE organization_id=ANY(%s)", (orgs,))
        c.execute("DELETE FROM farm.business_users WHERE user_id=ANY(%s)", ([*actors, user],))


@pytest.fixture
def scene(database, tmp_path):  # noqa: F811
    user = uuid4()
    with _owner() as c:
        _insert(c, "farm.business_users", user_id=user, display_name="摄像头用例")
        farm, koi = _company(c, user, "示例果园"), _company(c, user, "示例鱼场")
        orgs = [farm.org, koi.org]
        c.execute("UPDATE iot.organizations SET business_type='KOI' WHERE organization_id=%s", (koi.org,))
        for company in (farm, koi):
            _insert(c, "farm.site_settings", station_id=company.station, organization_id=company.org,
                    business_timezone="Asia/Shanghai", farm_enabled_at=TODAY)
        since = TODAY - timedelta(days=3)
        bullet, ptz = _camera(c, farm), _camera(c, farm, slot_no=4, kind="PTZ")
        c.execute("UPDATE farm.cameras SET activated_at=%s WHERE gateway_id=%s", (since, farm.gateway))
        for camera, preset in ((bullet, None), (ptz, 1), (ptz, 2)):
            _view(c, farm, camera, preset_no=preset, created_at=since)
    try:
        yield SimpleNamespace(farm=farm, koi=koi, service=task_service(database, tmp_path))
    finally:
        _clean(orgs, user)


def test_creates_due_rounds_once(scene):
    org, now = scene.farm.org, TODAY + timedelta(hours=10, minutes=5)

    def run(now=now):
        return task_scopes.execute(
            scene.service, {"organization_id": org, "station_id": None},
            lambda actor, company, station: camera_routine_once(
                scene.service, {"user_id": actor, "_independent_runtime_task": True}, company, now=now))

    assert run() == {"rounds_created": 8, "days_sealed": 0}
    assert run() == {"rounds_created": 0, "days_sealed": 0}
    with _owner() as c:
        rounds = c.execute("SELECT scheduled_at,ai_round,expected_views FROM farm.camera_rounds "
                           "WHERE organization_id=%s ORDER BY scheduled_at", (org,)).fetchall()
    yesterday = TODAY - timedelta(days=1)
    assert [r["scheduled_at"] for r in rounds] == [
        *(yesterday + timedelta(hours=h) for h in (7, 9, 11, 13, 15, 17)),
        TODAY + timedelta(hours=7), TODAY + timedelta(hours=9),  # 11:00 还没到点，不建
    ]
    assert [r["ai_round"] for r in rounds] == [False, False, True, False, True, False, False, False]
    assert len(rounds[-1]["expected_views"]) == 3

    # 10:05 把计划改成多一个 8 点：不补昨天和今天的 8 点，之后的照建
    with _owner() as c:
        _insert(c, "farm.camera_schedules", gateway_id=scene.farm.gateway, organization_id=org,
                capture_hours=[7, 8, 9, 11, 13, 15, 17], updated_by=scene.farm.user, updated_at=now)
    assert run()["rounds_created"] == 0
    assert run(now + timedelta(hours=1))["rounds_created"] == 1


def test_sun_times_follow_what_the_box_last_fetched(scene):
    org, gateway, base = scene.farm.org, scene.farm.gateway, (21.9, 110.8)

    def run(now):
        task_scopes.execute(
            scene.service, {"organization_id": org, "station_id": None},
            lambda actor, company, station: camera_routine_once(
                scene.service, {"user_id": actor, "_independent_runtime_task": True}, company, now=now))
        with _owner() as c:
            return [r["scheduled_at"] for r in c.execute(
                "SELECT scheduled_at FROM farm.camera_rounds WHERE gateway_id=%s ORDER BY scheduled_at", (gateway,))]

    def sun(day):
        with _owner() as c:
            return c.execute("SELECT * FROM farm._camera_sun(%s::float8,%s::float8,%s)", (*base, day)).fetchone()

    def base_changed(at):
        with _owner() as c:
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute("UPDATE iot.stations SET updated_at=%s WHERE station_id=%s", (at, scene.farm.station))

    with _owner() as c:
        c.execute("UPDATE iot.stations SET latitude=%s,longitude=%s WHERE station_id=%s", (*base, scene.farm.station))
        _insert(c, "farm.camera_schedules", gateway_id=gateway, organization_id=org, capture_minutes=[], ai_minutes=[],
                at_sunrise=True, at_sunset=True, updated_by=scene.farm.user, updated_at=TODAY - timedelta(days=2))
        # 盒子 60 天前取过清单，之后一直断网：照那天的日出日落拍
        _insert(c, "farm.camera_plan_fetches", gateway_id=gateway, fetched_at=TODAY - timedelta(days=60) + timedelta(hours=12))
    base_changed(TODAY + timedelta(hours=22))
    assert run(TODAY + timedelta(hours=23)) == []  # 基地刚改过位置，今天已经过去的不补
    base_changed(TODAY - timedelta(days=1))
    old = sun((TODAY - timedelta(days=60)).date())
    assert old != sun(TODAY.date())
    assert run(TODAY + timedelta(hours=23)) == [TODAY + timedelta(minutes=old[k]) for k in ("sunrise", "sunset")]


def test_scope_only_companies_with_cameras(scene):
    def listed(org):
        # 从紧挨着这家公司之前的位置读一页，不受库里别的公司多少影响
        rows = task_scopes.page(scene.service, "camera-routine", (str(UUID(int=org.int - 1)), None))
        return org in {UUID(str(r["organization_id"])) for r in rows}

    assert listed(scene.farm.org) and not listed(scene.koi.org)
    with _owner() as c:
        c.execute("UPDATE farm.cameras SET status='REMOVED',removed_at=now() WHERE organization_id=%s",
                  (scene.farm.org,))
    assert not listed(scene.farm.org)
