"""迁移 160：拍照时间到分钟。旧后端只写整点仍能用；盒子按非整点轮次传照片；回退拒绝与恢复。

本机专用测试库，每个用例一个不提交的事务。接口、马上拍一次见 test_camera_registry_postgres.py。
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from test_camera_small_fixes_150_postgres import NEXT, owner  # noqa: F401
from test_orchard_camera_120_postgres import _camera, _company, _insert, _view

UP, DOWN = NEXT / "160_camera_custom_times.sql", NEXT / "rollback/160_camera_custom_times_down.sql"


def run_file(c, path):
    c.execute("DROP TABLE IF EXISTS _m160_contract")
    with c.transaction():
        c.execute("\n".join(x for x in path.read_text().splitlines() if x not in ("BEGIN;", "COMMIT;")))


@pytest.fixture
def s(owner):  # noqa: F811
    user = _insert(owner, "farm.business_users", user_id=uuid4(), display_name="拍照时间用例")["user_id"]
    farm = _company(owner, user, "示例果园")
    farm.c, farm.user = owner, user
    return farm


def save(s, **values):
    return _insert(s.c, "farm.camera_schedules", gateway_id=s.gateway, organization_id=s.org,
                   updated_by=s.user, **values)


def row(s):
    return s.c.execute("SELECT capture_minutes,ai_minutes,capture_hours,ai_hours,updated_at "
                       "FROM farm.camera_schedules WHERE gateway_id=%s", (s.gateway,)).fetchone()


def test_old_backend_writing_hours_keeps_minutes_in_step(s):
    save(s, capture_hours=[7, 9], ai_hours=[9])
    assert (row(s)["capture_minutes"], row(s)["ai_minutes"]) == ([420, 540], [540])
    s.c.execute("UPDATE farm.camera_schedules SET capture_hours='{8}',ai_hours='{}' WHERE gateway_id=%s", (s.gateway,))
    assert (row(s)["capture_minutes"], row(s)["ai_minutes"]) == ([480], [])
    s.c.execute("UPDATE farm.camera_schedules SET capture_minutes='{495,480}' WHERE gateway_id=%s", (s.gateway,))
    # 旧后端存别的项、整点没改：8:15 不丢
    s.c.execute("UPDATE farm.camera_schedules SET capture_hours='{8}',night_start='20:00' WHERE gateway_id=%s",
                (s.gateway,))
    assert row(s)["capture_minutes"] == [480, 495] and row(s)["capture_hours"] == [8]
    s.c.execute("UPDATE farm.camera_schedules SET capture_hours='{8,10}' WHERE gateway_id=%s", (s.gateway,))
    assert row(s)["capture_minutes"] == [480, 495, 600]
    for bad in ("{480,489}", "{1435,0}", "{}", "{1440}", "{NULL}"):
        with pytest.raises(psycopg.errors.CheckViolation), s.c.transaction():
            s.c.execute("UPDATE farm.camera_schedules SET capture_minutes=%s WHERE gateway_id=%s", (bad, s.gateway))


def test_minute_round_accepts_photos_and_marks_ai(s):
    at = (datetime.now(UTC) - timedelta(hours=3)).replace(minute=15, second=0, microsecond=0)
    local = at + timedelta(hours=8)
    save(s, capture_minutes=[local.hour * 60 + 15], ai_minutes=[local.hour * 60 + 15])
    camera = _camera(s.c, s)
    s.c.execute("UPDATE farm.cameras SET activated_at=%s WHERE gateway_id=%s", (at - timedelta(days=1), s.gateway))
    _view(s.c, s, camera, created_at=at - timedelta(days=1))
    create = "SELECT farm._camera_round_create(%s,%s,%s,false) AS id"
    found = s.c.execute(create, (s.gateway, s.org, at)).fetchone()["id"]
    assert s.c.execute("SELECT ai_round FROM farm.camera_rounds WHERE round_id=%s", (found,)).fetchone()["ai_round"]
    with pytest.raises(psycopg.Error, match="BAD_ROUND"), s.c.transaction():
        s.c.execute(create, (s.gateway, s.org, at + timedelta(seconds=30)))


def test_rollback_refuses_minutes_then_restores_hours(s):
    s.c.execute("SET LOCAL session_replication_role=replica")  # 别的用例提交过的“马上拍一次”，只在本事务里清掉
    s.c.execute("DELETE FROM farm.camera_capture_requests")
    s.c.execute("SET LOCAL session_replication_role=origin")
    before = save(s, capture_hours=[7, 9], ai_hours=[9])["updated_at"]
    s.c.execute("UPDATE farm.camera_schedules SET capture_minutes='{420,555}',ai_minutes='{}' WHERE gateway_id=%s",
                (s.gateway,))
    with pytest.raises(psycopg.Error, match="CAMERA_SCHEDULE_HAS_MINUTES"):
        run_file(s.c, DOWN)
    s.c.execute("UPDATE farm.camera_schedules SET capture_minutes='{420,540}',ai_minutes='{540}' WHERE gateway_id=%s",
                (s.gateway,))
    for _ in range(2):
        run_file(s.c, DOWN)
    old = s.c.execute("SELECT * FROM farm.camera_schedules WHERE gateway_id=%s", (s.gateway,)).fetchone()
    assert old["capture_hours"] == [7, 9] and "capture_minutes" not in old
    for _ in range(2):
        run_file(s.c, UP)
    assert row(s)["capture_minutes"] == [420, 540] and row(s)["updated_at"] == before
