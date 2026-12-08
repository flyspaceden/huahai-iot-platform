"""锦鲤月度报告：鱼群取数——例行任务的系统账号（没有看鱼 / 管鱼权限）能读出原始行并算出加减式。

用例自己经接口建的鱼、流水、照片和上传的素材在结束时按编号删掉，不动同公司别的数据。
建完后把这几行的建档 / 录入 / 拍摄时间改成固定的 2026 年 10 月，统计区间也固定，结果不随跑测试的时刻变。
"""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from koi_fixtures import koi_clients, koi_company, koi_unit, owner  # noqa: F401
from test_farm_postgres import clients, database  # noqa: F401
from test_koi_fish_photos_postgres import jpeg, register, upload
from test_koi_fish_postgres import FISH, create
from test_koi_fish_records_postgres import post, today
from test_koi_summary import task_actor, task_service

from huahai_iot_farm.koi_monthly_fish import build, read

TZ = ZoneInfo("Asia/Shanghai")
START = datetime(2026, 10, 1, tzinfo=TZ)
END = datetime(2026, 11, 1, tzinfo=TZ)


@pytest.fixture
def made():
    """记下本用例建的鱼和素材，结束时只删这些。"""
    mine = {"fish": [], "assets": []}
    yield mine
    with owner() as c:
        for table in ("koi_fish_photos", "koi_fish_events", "koi_fish_shows"):
            c.execute(f"DELETE FROM farm.{table} WHERE fish_id=ANY(%s::uuid[])", (mine["fish"],))
        c.execute("DELETE FROM farm.koi_fish WHERE fish_id=ANY(%s::uuid[])", (mine["fish"],))
        c.execute("DELETE FROM farm.media_assets WHERE asset_id=ANY(%s::uuid[])", (mine["assets"],))


def test_read_as_task_actor_without_fish_permissions(database, tmp_path, koi_clients, koi_unit, made):  # noqa: F811
    admin = koi_clients.admin
    for code in ("月报-A", "月报-B"):
        made["fish"].append(create(admin, koi_unit, code=code + "-" + made_suffix(made))["data"]["fish_id"])
    post(admin, f"{FISH}/{made['fish'][1]}/status", status="SOLD", status_date=str(today()))
    taken = (datetime.now(UTC) - timedelta(minutes=1)).astimezone(TZ).isoformat()
    register(admin, made["fish"][0], [upload(admin, made, jpeg(300, 300))], taken_at=taken, length_cm=30.5)

    # 固定到 10 月：建档 10-05、卖出录入 10-06、拍照 10-07（经接口写入时用的是当时的钟点）
    with owner() as c:
        c.execute("UPDATE farm.koi_fish SET created_at=%s WHERE fish_id=ANY(%s::uuid[])",
                  (datetime(2026, 10, 5, 9, tzinfo=TZ), made["fish"]))
        c.execute("UPDATE farm.koi_fish_events SET recorded_at=%s, effective_date=%s"
                  " WHERE fish_id=ANY(%s::uuid[])",
                  (datetime(2026, 10, 6, 9, tzinfo=TZ), date(2026, 10, 6), made["fish"]))
        c.execute("UPDATE farm.koi_fish_photos SET taken_at=%s WHERE fish_id=ANY(%s::uuid[])",
                  (datetime(2026, 10, 7, 9, tzinfo=TZ), made["fish"]))
    start, end = START, END
    actor = {"user_id": str(task_actor(database)), "_independent_runtime_task": True}
    mine = {str(f) for f in made["fish"]}

    def operation(tx):
        # service.run 会把返回值转成 JSON 形状（时间变字符串），所以 build 也放在事务里调
        raw = read(tx, start, end)
        rows = {k: (v if k in ("ponds", "service") else [r for r in v if str(r["fish_id"]) in mine])
                for k, v in raw.items()}
        return {"rows": rows, "out": build(rows, start, end, opening=None)}

    result = task_service(database, tmp_path).run(actor, koi_company_id(), operation)
    rows, out = result["rows"], result["out"]
    assert len(rows["fish"]) == 2
    assert [e["kind"] for e in rows["events"]] == ["STATUS"]
    assert len(rows["photos"]) == 1
    assert out["stock"]["created"] == 2 and out["stock"]["sold"] == 1 and out["stock"]["closing"] == 1
    assert out["media"]["photos"] == 1 and [a["status"] for a in out["appendix"]].count("SOLD") == 1


def made_suffix(made):
    return str(len(made["fish"])) + datetime.now(UTC).strftime("%H%M%S%f")[-8:]


def koi_company_id():
    from test_farm_postgres import I

    return I["organization_id"]
