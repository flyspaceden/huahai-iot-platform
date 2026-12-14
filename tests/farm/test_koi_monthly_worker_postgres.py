"""锦鲤月度养殖报告 Task 6：生成任务（排期、领任务、生成、登记、失败重试）和挂进 koi-routine。

全部用例以例行任务的系统账号（farm.ensure_runtime_task_actor，与 test_koi_summary.task_actor 同一取法）执行。
为不和同库真实数据、其他用例撞上，用 1998 年的月份（鱼和手工读数用属主账号直接插，建档时间写在 1998 年）；
结束时只删本用例插的报告行、文件登记、鱼和读数。
"""

from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest
from koi_fixtures import koi_company, koi_unit, owner  # noqa: F401
from test_farm_postgres import I, clients, database  # noqa: F401
from test_koi_summary import task_actor, task_service

from huahai_iot_farm import koi_board, koi_monthly_water, koi_monthly_worker, runtime_tasks
from huahai_iot_farm.koi_monthly_worker import due_month, run_once
from huahai_iot_farm.local_fixture import LOCAL_PROFILES

MONTHS = ("1998-09-01", "1998-10-01", "1998-11-01")
NOW = datetime.fromisoformat("1998-12-01T06:05:00+08:00")
RETRY = "月度报告生成暂未完成，将自动重试"
FINAL = "月度报告生成失败，请检查服务端诊断"


def dt(text):
    return datetime.fromisoformat(text)


def raise_(error):
    def fail(*args, **kwargs):
        raise error
    return fail


def report_row(org, month):
    with owner() as c:
        cur = c.execute(
            "SELECT * FROM farm.koi_monthly_reports WHERE organization_id=%s AND month=%s", (org, month))
        row = cur.fetchone()
        return None if row is None else dict(zip([d.name for d in cur.description], row, strict=True))


def media_row(asset_id):
    with owner() as c:
        cur = c.execute("SELECT * FROM farm.media_assets WHERE asset_id=%s", (asset_id,))
        return dict(zip([d.name for d in cur.description], cur.fetchone(), strict=True))


def db_now():
    with owner() as c:
        return c.execute("SELECT clock_timestamp()").fetchone()[0]


def _clean(org, fish, unit=None):
    with owner() as c:
        assets = [r[0] for r in c.execute(
            "SELECT asset_id FROM farm.koi_monthly_reports "
            "WHERE organization_id=%s AND month=ANY(%s::date[]) "
            "AND asset_id IS NOT NULL", (org, list(MONTHS))).fetchall()]
        c.execute("DELETE FROM farm.koi_monthly_reports WHERE organization_id=%s AND month=ANY(%s::date[])",
                  (org, list(MONTHS)))
        c.execute("DELETE FROM farm.media_assets WHERE asset_id=ANY(%s::uuid[])", (assets,))
        c.execute("DELETE FROM farm.koi_manual_readings WHERE organization_id=%s AND unit_id=%s "
                  "AND measured_at < '1999-01-01'", (org, unit))
        c.execute("DELETE FROM farm.koi_fish WHERE fish_id=ANY(%s::uuid[])", (fish,))


@pytest.fixture
def scene(database, tmp_path, koi_company, koi_unit):  # noqa: F811
    org = I["organization_id"]
    fish = []
    _clean(org, fish, koi_unit)
    actor = {"user_id": str(task_actor(database)), "_independent_runtime_task": True}
    service = task_service(database, tmp_path)

    def add_fish(created_at):
        with owner() as c:
            fish.append(c.execute(
                "INSERT INTO farm.koi_fish(organization_id,code,variety,unit_id,created_by,created_at) "
                "VALUES(%s,%s,'KOHAKU',%s,%s,%s) RETURNING fish_id",
                (org, "月报-" + uuid4().hex[:6], koi_unit, LOCAL_PROFILES["admin"], created_at),
            ).fetchone()[0])

    try:
        yield {"org": org, "actor": actor, "service": service, "unit": koi_unit, "add_fish": add_fish}
    finally:
        _clean(org, fish, koi_unit)


def test_due_month():
    assert due_month(dt("2026-12-01T05:59:00+08:00")) is None
    assert due_month(dt("2026-12-01T06:00:00+08:00")) == date(2026, 11, 1)
    assert due_month(dt("2026-12-20T12:00:00+08:00")) == date(2026, 11, 1)
    assert due_month(dt("2026-01-01T06:00:00+08:00")) == date(2025, 12, 1)
    assert due_month(dt("2026-11-30T21:30:00+00:00")) is None  # 北京时间 12 月 1 日 05:30


def test_generates_once_and_registers_file(scene, tmp_path):
    s = scene
    s["add_fish"](dt("1998-11-10T09:00:00+08:00"))
    with owner() as c:  # 一条 11 月的手工读数：证明系统账号读得到本公司鱼池的水质记录
        c.execute(
            "INSERT INTO farm.koi_manual_readings"
            "(organization_id,unit_id,indicator,value,measured_at,recorded_by) "
            "VALUES(%s,%s,'kh',90,%s,%s)",
            (s["org"], s["unit"], dt("1998-11-03T08:00:00+08:00"), LOCAL_PROFILES["admin"]),
        )
    assert run_once(s["service"], s["actor"], s["org"], now=dt("1998-12-01T06:05:00+08:00")) == "ready"
    row = report_row(s["org"], "1998-11-01")
    assert row["state"] == "READY" and row["closing_keeping"] == 1 and row["lease_token"] is None
    assert row["lease_until"] is None and row["attempts"] == 0 and row["error"] is None
    path = tmp_path / str(row["asset_id"])
    assert path.stat().st_size > 1000 and (path.stat().st_mode & 0o777) == 0o600
    media = media_row(row["asset_id"])
    assert media["upload_purpose"] == "KOI_MONTHLY_REPORT" and media["upload_state"] == "VERIFIED"
    assert media["object_key"] == str(row["asset_id"]) and media["sha256"] == row["pdf_sha256"]
    pond = next(p for p in row["payload"]["ponds"] if p["unit_id"] == str(s["unit"]))
    assert [r["value"] for i in pond["indicators"] if i["key"] == "kh" for r in i["readings"]] == [90.0]
    # 不重出
    assert run_once(s["service"], s["actor"], s["org"], now=dt("1998-12-01T06:15:00+08:00")) == "none"
    with owner() as c:
        count = c.execute(
            "SELECT count(*) FROM farm.koi_monthly_reports r "
            "JOIN farm.media_assets m USING(organization_id,asset_id) "
            "WHERE r.organization_id=%s AND r.month='1998-11-01'", (s["org"],)).fetchone()[0]
    assert count == 1 and [p.name for p in tmp_path.iterdir()] == [str(row["asset_id"])]


def test_running_lease_blocks_second_worker(scene):
    """另一个进程正在做（租约未到期）：这一轮不领、不动行。"""
    s = scene
    with owner() as c:
        c.execute(
            "INSERT INTO farm.koi_monthly_reports(organization_id,month,state,lease_token,lease_until) "
            "VALUES(%s,'1998-11-01','RUNNING',gen_random_uuid(),clock_timestamp()+interval '10 minutes')",
            (s["org"],))
    before = report_row(s["org"], "1998-11-01")
    assert run_once(s["service"], s["actor"], s["org"], now=NOW) == "none"
    assert report_row(s["org"], "1998-11-01") == before


def test_read_failure_is_failed_not_empty_and_retries_later(scene, tmp_path, monkeypatch):
    s = scene
    s["add_fish"](dt("1998-11-10T09:00:00+08:00"))
    monkeypatch.setattr(koi_monthly_water, "read", raise_(koi_monthly_water.WaterReadFailed("temp")))
    assert run_once(s["service"], s["actor"], s["org"], now=NOW) == "failed"
    row = report_row(s["org"], "1998-11-01")
    assert row["state"] == "QUEUED" and row["attempts"] == 1 and row["error"] == RETRY
    assert row["lease_token"] is None and row["asset_id"] is None
    assert row["next_attempt_at"] - db_now() > timedelta(minutes=29)
    assert run_once(s["service"], s["actor"], s["org"], now=NOW) == "none"  # 没到重试时间
    assert list(tmp_path.iterdir()) == []  # 没留半成品


def test_render_failure_leaves_no_file(scene, tmp_path, monkeypatch):
    """排版中途出错：半成品删掉，算一次失败。"""
    s = scene
    s["add_fish"](dt("1998-11-10T09:00:00+08:00"))

    def broken(payload, path, **kwargs):
        path.write_bytes(b"%PDF half")
        raise ValueError("layout")

    monkeypatch.setattr(koi_monthly_worker.koi_monthly_pdf, "render", broken)
    assert run_once(s["service"], s["actor"], s["org"], now=NOW) == "failed"
    assert list(tmp_path.iterdir()) == [] and report_row(s["org"], "1998-11-01")["attempts"] == 1


def test_fifth_failure_stops(scene, monkeypatch):
    s = scene
    with owner() as c:
        c.execute(
            "INSERT INTO farm.koi_monthly_reports"
            "(organization_id,month,state,attempts,next_attempt_at,error) "
            "VALUES(%s,'1998-11-01','QUEUED',4,clock_timestamp()-interval '1 minute',%s)", (s["org"], RETRY))
    monkeypatch.setattr(koi_monthly_water, "read", raise_(koi_monthly_water.WaterReadFailed("temp")))
    assert run_once(s["service"], s["actor"], s["org"], now=NOW) == "failed"
    row = report_row(s["org"], "1998-11-01")
    assert row["state"] == "FAILED" and row["attempts"] == 5 and row["error"] == FINAL
    assert row["lease_token"] is None and row["lease_until"] is None
    assert run_once(s["service"], s["actor"], s["org"], now=NOW) == "none"


def test_empty_month(scene, tmp_path):
    s = scene  # 1998-09：没有鱼、没有读数
    assert run_once(s["service"], s["actor"], s["org"], now=dt("1998-10-01T06:05:00+08:00")) == "empty"
    row = report_row(s["org"], "1998-09-01")
    assert row["state"] == "EMPTY" and row["asset_id"] is None and row["closing_keeping"] == 0
    assert row["generated_at"] is not None and row["lease_token"] is None
    assert list(tmp_path.iterdir()) == []


def test_routine_survives_monthly_error(scene, monkeypatch):
    s = scene
    monkeypatch.setattr(runtime_tasks.koi_alerts, "seed_unit_items", lambda tx: 0)
    monkeypatch.setattr(runtime_tasks.koi_summary, "run_once", lambda *a, **k: 0)
    monkeypatch.setattr(koi_monthly_worker, "run_once", raise_(RuntimeError("boom")))
    out = runtime_tasks.koi_routine_once(s["service"], s["actor"], s["org"], now=NOW)
    assert "seeded" in out and "summaries" in out and "purged" in out and out["monthly"] == "failed"


def test_task_actor_passes_telemetry_read_gate(scene):
    """系统账号对本公司鱼池过得了探头序列函数的读权限（不会被当成没有数据）；
    读不了时 _telemetry_rows 返回 None，月报据此抛 WaterReadFailed，记失败而不是空报告。"""
    s = scene
    since = koi_board.to_ms(dt("1998-11-01T00:00:00+08:00"))

    def series(tx, unit):
        return koi_board._telemetry_rows(tx, str(unit), 41206, since, since + 3_600_000, uuid4(), "ch-1", 2)

    assert s["service"].run(s["actor"], s["org"], lambda tx: series(tx, s["unit"])) is not None
    assert s["service"].run(s["actor"], s["org"], lambda tx: series(tx, uuid4())) is None


def test_lease_taken_during_render_discards_result(scene, tmp_path, monkeypatch):
    """排版期间租约被别人接走：登记回滚、文件删掉、行不被改成 READY，返回 none。"""
    s = scene
    s["add_fish"](dt("1998-11-10T09:00:00+08:00"))
    real = koi_monthly_worker.koi_monthly_pdf.render

    def stolen(payload, path, **kwargs):
        with owner() as c:
            c.execute("UPDATE farm.koi_monthly_reports SET lease_token=gen_random_uuid() "
                      "WHERE organization_id=%s AND month='1998-11-01'", (s["org"],))
        real(payload, path, **kwargs)

    monkeypatch.setattr(koi_monthly_worker.koi_monthly_pdf, "render", stolen)
    assert run_once(s["service"], s["actor"], s["org"], now=NOW) == "none"
    row = report_row(s["org"], "1998-11-01")
    assert row["state"] == "RUNNING" and row["asset_id"] is None and row["attempts"] == 0
    assert list(tmp_path.iterdir()) == []
    with owner() as c:
        assert c.execute("SELECT count(*) FROM farm.media_assets WHERE organization_id=%s "
                         "AND upload_purpose='KOI_MONTHLY_REPORT'", (s["org"],)).fetchone()[0] == 0


def test_expired_lease_takeover_counts_as_failure(scene, tmp_path):
    """过期租约被接管算一次失败：attempts=4 的过期 RUNNING 行直接停在 FAILED，不再生成。"""
    s = scene
    with owner() as c:
        c.execute(
            "INSERT INTO farm.koi_monthly_reports"
            "(organization_id,month,state,attempts,lease_token,lease_until) "
            "VALUES(%s,'1998-11-01','RUNNING',4,gen_random_uuid(),clock_timestamp()-interval '1 minute')",
            (s["org"],))
    assert run_once(s["service"], s["actor"], s["org"], now=NOW) == "failed"
    row = report_row(s["org"], "1998-11-01")
    assert row["state"] == "FAILED" and row["attempts"] == 5 and row["error"] == FINAL
    assert row["lease_token"] is None and row["lease_until"] is None
    assert list(tmp_path.iterdir()) == []
