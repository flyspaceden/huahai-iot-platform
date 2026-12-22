"""果园摄像头第 2 期 Task 1：迁移 153（AI 占位和结论、物候日记、每日存证摘要、任务范围）。

前提：本机专用测试库已执行 153（.local/farm-dev/owner-dsn）。每个用例一个不提交的事务，结束整体回滚。
属主造公司、相机、轮次和照片；占位、结论、摘要照线上用运行账号写。只测主流程和权限安全。
"""

import hashlib
import re
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_orchard_camera_120_postgres import OWNER_DSN, _camera, _company, _insert, _view

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "153_orchard_camera_ai.sql"
DOWN = NEXT / "rollback/153_orchard_camera_ai_down.sql"
RUNTIME = "huahai_farm_runtime"
BEIJING = timezone(timedelta(hours=8))
TODAY = datetime.now(BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
JUDGMENTS, DAYS = "farm.camera_ai_judgments", "farm.camera_evidence_days"


def _at(days_ago, hour):
    return TODAY - timedelta(days=days_ago) + timedelta(hours=hour)


@pytest.fixture
def s():
    if not OWNER_DSN.exists():
        pytest.skip("未起本机专用测试库")
    with psycopg.connect(OWNER_DSN.read_text().strip(), row_factory=dict_row) as c:
        assert c.info.host == "127.0.0.1" and c.info.dbname == "huahai_farm_local_20261015"
        try:
            user = _insert(c, "farm.business_users", user_id=uuid4(), display_name="AI 看图用例")["user_id"]
            mine, other = _company(c, user, "示例果园"), _company(c, user, "示例果园二")
            for farm in (mine, other):
                farm.camera = _camera(c, farm)
                farm.view = _view(c, farm, farm.camera)
            yield SimpleNamespace(c=c, mine=mine, other=other, user=user)
        finally:
            c.rollback()


def _photo(s, captured, received=None, farm=None, ai=True, kind="DAY_ROUND"):
    """属主造一张照片；同一整点、同样交不交 AI 的共用一轮。"""
    c, farm = s.c, farm or s.mine
    round_id = None
    if kind == "DAY_ROUND":
        slot = captured.replace(minute=0, second=0, microsecond=0)
        found = c.execute(
            "SELECT round_id FROM farm.camera_rounds WHERE gateway_id=%s AND scheduled_at=%s",
            (farm.gateway, slot),
        ).fetchone()
        round_id = (found or _insert(
            c, "farm.camera_rounds", organization_id=farm.org, gateway_id=farm.gateway, scheduled_at=slot,
            ai_round=ai, expected_views=Jsonb([]),
        ))["round_id"]  # fmt: skip
    asset = _insert(
        c, "farm.media_assets", organization_id=farm.org, uploaded_by=s.user, client_asset_id=uuid4(),
        content_type="image/jpeg", byte_size=1000, upload_purpose="CAMERA_PHOTO",
    )["asset_id"]  # fmt: skip
    return _insert(
        c, "farm.camera_photos", organization_id=farm.org, gateway_id=farm.gateway,
        camera_id=farm.camera["camera_id"], view_id=farm.view["view_id"], unit_id=farm.field,
        round_id=round_id, kind=kind,
        captured_at=captured, received_at=received or captured + timedelta(minutes=1),
        asset_id=asset, sha256=uuid4().hex * 2, width=2560, height=1440,
    )  # fmt: skip


def _run(s, sql, params=(), org=None):
    """以运行账号执行一句；报错只退这一句。"""
    c = s.c
    with c.transaction():
        c.execute("SET LOCAL ROLE " + RUNTIME)
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(org or s.mine.org),))
        cursor = c.execute(sql, params)
        rows = cursor.fetchall() if cursor.description else []
        c.execute("RESET ROLE")
        c.execute("SELECT set_config('farm.organization_id','',true)")
    return rows


def _claim(s, photo, pass_no=1, org=None):
    org = org or s.mine.org
    _run(s, "INSERT INTO farm.camera_ai_claims(photo_id,pass_no,organization_id) VALUES(%s,%s,%s)",
         (photo["photo_id"], pass_no, org), org=org)  # fmt: skip


def _result(phenology="GREEN_FRUIT", usable=True):
    return Jsonb({"usable": usable, "phenology": phenology if usable else None, "flower": None,
                  "fruit": "MEDIUM" if usable else None})  # fmt: skip


def _judge(s, photo, pass_no=1, org=None, claim=True, **extra):
    """运行账号先占位再写一行成功的结论。"""
    org = org or s.mine.org
    if claim:
        _claim(s, photo, pass_no, org)
    values = {
        "organization_id": org, "photo_id": photo["photo_id"], "pass_no": pass_no,
        "role": "SCREEN" if pass_no == 1 else "REVIEW", "status": "SUCCEEDED", "model": "qwen3.8-flash",
        "prompt_version": "camera-ai-v1", "knowledge_version": "crop:1", "params": Jsonb({"temperature": 0}),
        "raw_text": "{}", "result": _result(), "cost_yuan": "0.0012", **extra,
    }  # fmt: skip
    marks = ",".join(["%s"] * len(values))
    (row,) = _run(s, f"INSERT INTO {JUDGMENTS}({','.join(values)}) VALUES({marks}) RETURNING *",
                  list(values.values()), org=org)  # fmt: skip
    return row


def _tamper(s, sql, params=()):
    """属主绕过触发器改数据：模拟有人直接动库，也用来把写入时间拨到以前。"""
    with s.c.transaction():
        s.c.execute("SET LOCAL session_replication_role=replica")
        assert s.c.execute(sql, params).rowcount == 1
        s.c.execute("SET LOCAL session_replication_role=origin")


def _judged_at(s, row, at):
    _tamper(s, f"UPDATE {JUDGMENTS} SET created_at=%s WHERE judgment_id=%s", (at, row["judgment_id"]))


def _seal(s, limit=31):
    return _run(s, "SELECT farm.camera_evidence_seal(%s) AS n", (limit,))[0]["n"]


def _check(s, day):
    return _run(s, "SELECT farm.camera_evidence_check(%s) AS v", (day,))[0]["v"]


def _days(s):
    return s.c.execute(
        f"SELECT * FROM {DAYS} WHERE organization_id=%s ORDER BY day", (s.mine.org,)
    ).fetchall()


def test_judgment_copies_photo_and_cannot_change(s):
    photo = _photo(s, _at(1, 11))
    with pytest.raises(psycopg.errors.CheckViolation, match="CAMERA_AI_NOT_ELIGIBLE"):
        _judge(s, photo, claim=False)  # 没占位
    row = _judge(s, photo)
    assert (row["unit_id"], row["captured_at"], row["photo_sha256"], row["view_id"]) == (
        photo["unit_id"], photo["captured_at"], photo["sha256"], photo["view_id"],
    )  # fmt: skip
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _judge(s, _photo(s, _at(1, 11)), unit_id=s.mine.field)
    for sql in (f"UPDATE {JUDGMENTS} SET raw_text='x'", f"DELETE FROM {JUDGMENTS}"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _run(s, sql)
        with pytest.raises(psycopg.errors.RaiseException, match="immutable history"), s.c.transaction():
            s.c.execute(sql)


def test_one_claim_per_pass(s):
    photo = _photo(s, _at(1, 11))
    _claim(s, photo)
    with pytest.raises(psycopg.errors.UniqueViolation):
        _claim(s, photo)
    _judge(s, photo, claim=False)  # 没问题，不用复核
    with pytest.raises(psycopg.errors.CheckViolation, match="CAMERA_AI_NOT_ELIGIBLE"):
        _claim(s, photo, 2)


def test_judged_step_cannot_be_claimed_again(s):
    """另一个进程刚记了“未分析”：再占位会白花一次钱，结论也写不进去。"""
    photo = _photo(s, _at(1, 11))
    _judge(s, photo, claim=False, status="NOT_RUN", error_code="CAMERA_AI_QUOTA_EXHAUSTED", result=None)
    with pytest.raises(psycopg.errors.UniqueViolation, match="CAMERA_AI_ALREADY_JUDGED"):
        _claim(s, photo)


def test_failed_screening_must_go_to_review(s):
    """第 1 步没成又漏写下一步，这张照片就永远没人复核，而且结论改不了。"""
    photo = _photo(s, _at(1, 11))
    _claim(s, photo)
    for step in (None, "SPOT"):
        with pytest.raises(psycopg.errors.CheckViolation, match="next_check"):
            _judge(s, photo, claim=False, status="FAILED", error_code="CAMERA_AI_INTERRUPTED", result=None,
                   next_step=step)  # fmt: skip
    with pytest.raises(psycopg.errors.CheckViolation, match="usage_check"):
        _judge(s, photo, claim=False, cost_yuan="NaN")
    _judge(s, photo, claim=False, status="FAILED", error_code="CAMERA_AI_INTERRUPTED", result=None,
           next_step="REVIEW")  # fmt: skip


def test_only_ai_round_day_photos(s):
    for photo in (_photo(s, _at(1, 9), ai=False), _photo(s, _at(1, 22), kind="INTRUSION")):
        with pytest.raises(psycopg.errors.CheckViolation, match="CAMERA_AI_NOT_ELIGIBLE"):
            _claim(s, photo)
        with pytest.raises(psycopg.errors.CheckViolation, match="CAMERA_AI_NOT_ELIGIBLE"):
            _judge(s, photo, claim=False, status="NOT_RUN", error_code="CAMERA_AI_EXPIRED", result=None)


def test_company_boundary(s):
    _judge(s, _photo(s, _at(3, 11)))
    assert _seal(s, 1) == 1
    for table in (JUDGMENTS, "farm.camera_ai_claims", "farm.orchard_phenology_days", DAYS):
        count = f"SELECT count(*) AS n FROM {table} WHERE organization_id=%s"
        assert _run(s, count, (s.mine.org,))[0]["n"] == 1, table
        assert _run(s, count, (s.mine.org,), org=s.other.org)[0]["n"] == 0, table
    fresh = _photo(s, _at(1, 11))
    with pytest.raises(psycopg.errors.CheckViolation, match="CAMERA_AI_NOT_ELIGIBLE"):
        _claim(s, fresh, org=s.other.org)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # 冒用别家的公司编号
        _run(s, "INSERT INTO farm.camera_ai_claims(photo_id,pass_no,organization_id) VALUES(%s,1,%s)",
             (fresh["photo_id"], s.mine.org), org=s.other.org)  # fmt: skip


def test_phenology_day_picks_final_usable(s):
    def diary():
        return _run(s, "SELECT day,purpose,phenology,photo_id FROM farm.orchard_phenology_days")

    morning, afternoon, foggy = _photo(s, _at(1, 11)), _photo(s, _at(1, 15)), _photo(s, _at(1, 16))
    _judge(s, morning, next_step="REVIEW")
    _judge(s, afternoon, result=_result("UNKNOWN"))
    _judge(s, foggy, result=_result(usable=False))
    day = {"day": _at(1, 0).date(), "purpose": "PANORAMA", "photo_id": morning["photo_id"]}
    assert diary() == [{**day, "phenology": "GREEN_FRUIT"}]
    _judge(s, morning, 2, result=_result("YOUNG_FRUIT"))
    assert diary() == [{**day, "phenology": "YOUNG_FRUIT"}]


def test_last_day_waits_until_two(s):
    for hour, minute, expected in ((1, 59, date(2026, 12, 19)), (2, 0, date(2026, 12, 20))):
        at = datetime(2026, 12, 21, hour, minute, tzinfo=BEIJING)
        row = s.c.execute("SELECT farm._camera_evidence_last_day(%s) AS d", (at,)).fetchone()
        assert row["d"] == expected


def test_seal_chains_days(s):
    # 从 4 天前数起：凌晨 2 点前跑，昨天也还不能算
    for days_ago in (4, 2, 0):
        _photo(s, _at(days_ago, 0), received=_at(days_ago, 0))
    last = s.c.execute("SELECT farm._camera_evidence_last_day(clock_timestamp()) AS d").fetchone()["d"]
    expected = [(4, 1), (3, 0), (2, 1)] + ([(1, 0)] if last == _at(1, 0).date() else [])
    assert _seal(s, 1) == 1
    assert _seal(s) == len(expected) - 1
    rows = _days(s)
    assert [(r["day"], r["photo_count"], r["judgment_count"]) for r in rows] == [
        (_at(ago, 0).date(), photos, 0) for ago, photos in expected
    ]
    assert (rows[0]["prev_day"], rows[0]["prev_digest"]) == (None, None)
    for before, after in zip(rows, rows[1:], strict=False):
        assert (after["prev_day"], after["prev_digest"]) == (before["day"], before["digest"])
    empty = f"HH-CAMERA-EVIDENCE-v1|{s.mine.org}|{rows[1]['day']}|{rows[0]['digest']}"
    assert rows[1]["digest"] == hashlib.sha256(empty.encode()).hexdigest()
    assert _seal(s) == 0
    assert _check(s, _at(0, 0).date())["state"] == "NOT_SEALED"


def test_check_finds_any_change(s):
    first = _photo(s, _at(4, 11))
    kept = _judge(s, first, model_reported="qwen3.8-flash")
    _judged_at(s, kept, _at(4, 12))
    _seal(s)
    day, next_day = _at(4, 0).date(), _at(3, 0).date()
    with s.c.transaction():  # 换会话设置不影响结果
        for setting in ("TimeZone='America/New_York'", "DateStyle='German'", "extra_float_digits=-5"):
            s.c.execute("SET LOCAL " + setting)
        assert _check(s, day)["state"] == "MATCH"
        for setting in ("TimeZone", "DateStyle", "extra_float_digits"):
            s.c.execute(f"SET LOCAL {setting} TO DEFAULT")
    result = _check(s, day)
    assert result["digest"] == result["recomputed"] and result["judgment_count"] == 1

    photo_sql = "UPDATE farm.camera_photos SET {} WHERE photo_id=%s"
    judgment_sql = f"UPDATE {JUDGMENTS} SET {{}} WHERE judgment_id=%s"
    changes = [
        (photo_sql.format("captured_at=captured_at+interval '1 microsecond'"), first["photo_id"]),
        (photo_sql.format("asset_id=gen_random_uuid()"), first["photo_id"]),
        (judgment_sql.format("raw_text='改过'"), kept["judgment_id"]),
        (judgment_sql.format("unit_id=gen_random_uuid()"), kept["judgment_id"]),
        (f"DELETE FROM {JUDGMENTS} WHERE judgment_id=%s", kept["judgment_id"]),
    ]
    for sql, key in changes:
        with s.c.transaction(force_rollback=True):
            _tamper(s, sql, (key,))
            assert _check(s, day)["state"] == "CHANGED", sql
        assert _check(s, day)["state"] == "MATCH"

    # 连摘要一起改成对得上的：这天重算看不出，要靠后面的日子；往后多改几天，也只是把断口往后挪
    _tamper(s, changes[2][0], (kept["judgment_id"],))
    _tamper(s, f"UPDATE {DAYS} SET digest=%s WHERE organization_id=%s AND day=%s",
            (_check(s, day)["recomputed"], s.mine.org, day))  # fmt: skip
    broken = {"state": "CHAIN_BROKEN", "broken_day": next_day.isoformat()}
    assert _check(s, day).items() >= broken.items()
    assert _check(s, next_day).items() >= broken.items()
    _tamper(s, f"UPDATE {DAYS} SET prev_digest=%s WHERE organization_id=%s AND day=%s",
            (_check(s, day)["digest"], s.mine.org, next_day))  # fmt: skip
    assert _check(s, day).items() >= broken.items()
    assert _check(s, next_day)["state"] == "CHANGED"
    _tamper(s, f"UPDATE {DAYS} SET digest=%s WHERE organization_id=%s AND day=%s",
            (_check(s, next_day)["recomputed"], s.mine.org, next_day))  # fmt: skip
    for asked in (day, next_day):
        found = _check(s, asked)
        assert (found["state"], found["broken_day"]) == ("CHAIN_BROKEN", _at(2, 0).date().isoformat())


def test_check_finds_a_missing_day(s):
    _photo(s, _at(5, 9))
    _seal(s)
    days = [_at(n, 0).date() for n in (5, 4, 3)]
    assert [_check(s, day)["state"] for day in days] == ["MATCH"] * 3
    _tamper(s, f"DELETE FROM {DAYS} WHERE organization_id=%s AND day=%s", (s.mine.org, days[1]))
    found = [_check(s, day) for day in days]
    assert [f["state"] for f in found] == ["CHAIN_BROKEN", "NOT_SEALED", "CHAIN_BROKEN"]
    assert [f["broken_day"] for f in found] == [days[2].isoformat(), None, days[2].isoformat()]


def test_digest_covers_every_column(s):
    body = s.c.execute("SELECT prosrc FROM pg_proc WHERE proname='_camera_evidence_digest'").fetchone()[
        "prosrc"
    ]
    for alias, table in (("p", "camera_photos"), ("j", "camera_ai_judgments")):
        columns = s.c.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='farm' AND table_name=%s",
            (table,),
        ).fetchall()
        assert len(columns) > 10
        for column in columns:
            # 要整个词对上：不然漏了 model，也会被 model_reported 蒙混过去
            assert re.search(rf"\b{alias}\.{column['column_name']}\b", body), column


def test_late_photo_belongs_to_received_day(s):
    _photo(s, _at(5, 9))
    _seal(s)
    day = _at(5, 0).date()
    before = _check(s, day)
    _photo(s, _at(5, 11), received=datetime.now(UTC))
    assert _check(s, day) == before and before["state"] == "MATCH"


def test_third_party_columns_fill_once(s):
    _photo(s, _at(3, 9))
    _seal(s, 1)
    fill = f"UPDATE {DAYS} SET tsa_token=%s,tsa_provider='示例服务商' WHERE organization_id=%s"
    assert s.c.execute(fill, ("凭证一", s.mine.org)).rowcount == 1
    for sql, params in (
        (fill, ("凭证二", s.mine.org)),
        (f"UPDATE {DAYS} SET digest=%s WHERE organization_id=%s", ("a" * 64, s.mine.org)),
        (f"DELETE FROM {DAYS} WHERE organization_id=%s", (s.mine.org,)),
    ):
        with (
            pytest.raises(psycopg.errors.CheckViolation, match="CAMERA_EVIDENCE_IMMUTABLE"),
            s.c.transaction(),
        ):
            s.c.execute(sql, params)


def test_task_scopes(s):
    c = s.c
    for farm in (s.mine, s.other):
        _insert(c, "farm.site_settings", station_id=farm.station, organization_id=farm.org,
                business_timezone="Asia/Shanghai", farm_enabled_at=TODAY)  # fmt: skip

    def listed(task, farm):
        # 任务函数核对登录身份：事务里临时换成运行账号，从紧挨着这家公司之前的位置读一条
        with c.transaction():
            c.execute("SET LOCAL SESSION AUTHORIZATION " + RUNTIME)
            rows = c.execute("SELECT organization_id FROM farm.runtime_task_scopes(%s,%s,NULL,1)",
                             (task, UUID(int=farm.org.int - 1))).fetchall()  # fmt: skip
            c.execute("RESET SESSION AUTHORIZATION")
        return farm.org in {r["organization_id"] for r in rows}

    old = _photo(s, _at(8, 9), received=_at(8, 10))
    _judge(s, old, next_step="REVIEW")
    assert not listed("camera-ai", s.mine)  # 8 天前收到，还在等第 2 步
    fresh = _photo(s, _at(1, 11))
    assert listed("camera-ai", s.mine) and not listed("camera-ai", s.other)
    _judge(s, fresh, next_step="REVIEW")
    assert listed("camera-ai", s.mine)
    _judge(s, fresh, 2)
    assert not listed("camera-ai", s.mine)

    c.execute("UPDATE farm.cameras SET status='REMOVED',removed_at=now() WHERE organization_id=ANY(%s)",
              ([s.mine.org, s.other.org],))  # fmt: skip
    # 照片都进了摘要，只剩今天写的结论没进
    _insert(c, DAYS, organization_id=s.mine.org, day=_at(1, 0).date(), format=1, photo_count=1,
            judgment_count=0, digest="a" * 64)  # fmt: skip
    assert listed("camera-routine", s.mine) and not listed("camera-routine", s.other)
    _insert(c, DAYS, organization_id=s.mine.org, day=_at(0, 0).date(), format=1, photo_count=0,
            judgment_count=3, prev_day=_at(1, 0).date(), prev_digest="a" * 64, digest="b" * 64)  # fmt: skip
    assert not listed("camera-routine", s.mine)


def run_file(c, path):
    """在本用例事务里执行迁移文件（去掉它自己的 BEGIN / COMMIT）。"""
    c.execute("DROP TABLE IF EXISTS _m153_contract")  # 正式执行时随提交消失
    lines = [line for line in path.read_text().splitlines() if line not in ("BEGIN;", "COMMIT;")]
    with c.transaction():
        c.execute("\n".join(lines))


def test_up_down_up(s):
    c = s.c

    def contract():
        return c.execute(
            "SELECT farm._history_contract_ok() AS ok,farm._history_contract_hash() AS h"
        ).fetchone()

    def scopes_body():
        return c.execute("SELECT prosrc FROM pg_proc WHERE proname='runtime_task_scopes'").fetchone()[
            "prosrc"
        ]

    def empty():
        # 共用测试库里可能有别的用例留下的数据：本事务里一起清掉（用例结束回滚）
        c.execute(f"TRUNCATE farm.camera_ai_claims,{JUDGMENTS},{DAYS}")

    before = contract()
    run_file(c, UP)
    empty()
    photo = _photo(s, _at(3, 11))
    _judge(s, photo, status="NOT_RUN", claim=False, error_code="CAMERA_AI_EXPIRED", result=None)
    with pytest.raises(psycopg.Error, match="153 回退被拒绝"):
        run_file(c, DOWN)
    empty()
    _seal(s, 1)
    with pytest.raises(psycopg.Error, match="153 回退被拒绝"):
        run_file(c, DOWN)
    empty()
    run_file(c, DOWN)
    run_file(c, DOWN)
    assert scopes_body() in (NEXT / "122_camera_routine_scope.sql").read_text()
    assert c.execute(
        "SELECT to_regclass('farm.camera_ai_judgments') IS NULL"
        " AND to_regclass('farm.camera_evidence_days') IS NULL"
        " AND to_regclass('farm.orchard_phenology_days') IS NULL AND NOT EXISTS (SELECT 1 FROM pg_proc"
        " WHERE proname LIKE '%%camera_ai%%' OR proname LIKE '%%camera_evidence%%') AS gone",
        (),
    ).fetchone()["gone"]
    assert contract() == before
    run_file(c, UP)
    assert contract() == before and "'camera-ai'" in scopes_body()
