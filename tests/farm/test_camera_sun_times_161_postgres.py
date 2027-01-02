"""迁移 161：日出日落。算得准不准、回退拒绝与恢复。接口见 test_camera_registry_postgres.py。"""

from datetime import date

import psycopg
import pytest
from test_camera_custom_times_160_postgres import run_file, s, save  # noqa: F401
from test_camera_small_fixes_150_postgres import NEXT, owner  # noqa: F401

UP, DOWN = NEXT / "161_camera_sun_times.sql", NEXT / "rollback/161_camera_sun_times_down.sql"


@pytest.mark.parametrize("place,day,sunrise,sunset", [
    # 北京、广州的公开天文数据（北京时间），允许差 5 分钟
    ((39.90, 116.41), date(2026, 6, 21), 4 * 60 + 46, 19 * 60 + 46),
    ((39.90, 116.41), date(2026, 12, 22), 7 * 60 + 33, 16 * 60 + 53),
    ((23.13, 113.26), date(2026, 3, 20), 6 * 60 + 31, 18 * 60 + 38),
])
def test_sun_matches_almanac(s, place, day, sunrise, sunset):  # noqa: F811
    got = s.c.execute("SELECT * FROM farm._camera_sun(%s::float8,%s::float8,%s)", (*place, day)).fetchone()
    assert abs(got["sunrise"] - sunrise) <= 5 and abs(got["sunset"] - sunset) <= 5


def test_rollback_refuses_sun_only_then_restores(s):  # noqa: F811
    save(s, capture_minutes=[], ai_minutes=[], at_sunrise=True)
    s.c.execute("DROP TABLE IF EXISTS _m161_contract")
    with pytest.raises(psycopg.Error, match="CAMERA_SCHEDULE_ONLY_SUN"):
        run_file(s.c, DOWN)
    s.c.execute("UPDATE farm.camera_schedules SET capture_minutes='{420}' WHERE cardinality(capture_minutes)=0")
    for _ in range(2):
        run_file(s.c, DOWN)
    old = s.c.execute("SELECT * FROM farm.camera_schedules WHERE gateway_id=%s", (s.gateway,)).fetchone()
    assert old["capture_minutes"] == [420] and "at_sunrise" not in old
    for _ in range(2):
        s.c.execute("DROP TABLE IF EXISTS _m161_contract")
        run_file(s.c, UP)
    again = s.c.execute("SELECT at_sunrise FROM farm.camera_schedules WHERE gateway_id=%s", (s.gateway,)).fetchone()
    assert again["at_sunrise"] is False
