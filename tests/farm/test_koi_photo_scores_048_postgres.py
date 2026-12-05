"""锦鲤品相评分 Task 3：迁移 048（评分表、评分进程状态表、四个函数）。

只连本机任务专用测试库（.local/farm-dev/owner-dsn、runtime-dsn）。评分函数要求系统任务身份
（会话用户就是 huahai_farm_runtime），所以用例数据由属主连接提交，评分函数用运行账号连接调用；
每个用例开始和结束都清空评分表与评分进程状态表。重跑 / 回退用例结束时库停在 048。
只测主要约定。
"""

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from huahai_iot_farm.local_fixture import LOCAL_IDS, seed_local_fixture

ROOT = Path(__file__).resolve().parents[2]
OWNER_DSN = ROOT / ".local/farm-dev/owner-dsn"
RUNTIME_DSN = ROOT / ".local/farm-dev/runtime-dsn"
UP = ROOT / "sql/baseline/next/048_koi_photo_scores.sql"
DOWN = ROOT / "sql/baseline/next/rollback/048_koi_photo_scores_down.sql"
ORG_A = LOCAL_IDS["organization_id"]
ORG_B = LOCAL_IDS["other_organization_id"]
MODEL = "koi-rank-20261205"
ALL_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
RUNTIME_INSERT_COLUMNS = {
    "organization_id", "photo_id", "fish_id", "model_version", "variety", "length_cm", "requested_by",
}


def _connect(path, row_factory=dict_row):
    if not path.exists():
        pytest.skip("未起本机专用测试库")
    dsn = path.read_text().strip()
    info = psycopg.conninfo.conninfo_to_dict(dsn)
    assert info["host"] == "127.0.0.1" and info["dbname"] == "huahai_farm_local_20261015"
    return psycopg.connect(dsn, autocommit=True, row_factory=row_factory)


def _clean(c):
    if c.execute("SELECT to_regclass('farm.koi_photo_scores') IS NOT NULL AS ok").fetchone()["ok"]:
        c.execute("DELETE FROM farm.koi_photo_scores")
        c.execute("DELETE FROM farm.koi_score_worker")


def _unit(c, org):
    """该公司已有的一口塘；没有就在它的基地里建塘组和塘（隔离公司默认没有塘）。"""
    row = c.execute(
        "SELECT unit_id FROM farm.production_units WHERE organization_id=%s ORDER BY unit_id LIMIT 1", (org,)
    ).fetchone()
    if row:
        return row["unit_id"]
    station = c.execute(
        "SELECT station_id FROM iot.stations WHERE organization_id=%s LIMIT 1", (org,)
    ).fetchone()
    group = c.execute(
        "INSERT INTO farm.management_groups(organization_id,station_id,name) VALUES(%s,%s,'评分用例塘组') "
        "RETURNING group_id",
        (org, station["station_id"]),
    ).fetchone()["group_id"]
    return c.execute(
        "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
        "VALUES(%s,%s,%s,'POND','评分用例塘') RETURNING unit_id",
        (org, station["station_id"], group),
    ).fetchone()["unit_id"]


def _photo(c, org, user, fish, unit):
    asset = c.execute(
        "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,sha256,content_type,"
        "byte_size,upload_state) VALUES(%s,%s,%s,%s,'image/jpeg',1000,'VERIFIED') RETURNING asset_id",
        (org, user, uuid4(), "0" * 64),
    ).fetchone()["asset_id"]
    photo = c.execute(
        "INSERT INTO farm.koi_fish_photos(organization_id,fish_id,asset_id,unit_id,taken_at,time_source,"
        "length_cm,recorded_by) VALUES(%s,%s,%s,%s,clock_timestamp(),'DEVICE',45.0,%s) RETURNING photo_id",
        (org, fish, asset, unit, user),
    ).fetchone()["photo_id"]
    return SimpleNamespace(org=org, user=user, fish=fish, unit=unit, photo=photo, asset=asset)


def _fish_photo(c, org, user):
    unit = _unit(c, org)
    fish = c.execute(
        "INSERT INTO farm.koi_fish(organization_id,code,variety,unit_id,created_by) "
        "VALUES(%s,%s,'KOHAKU',%s,%s) RETURNING fish_id",
        (org, "S-" + uuid4().hex[:8], unit, user),
    ).fetchone()["fish_id"]
    return _photo(c, org, user, fish, unit)


@pytest.fixture
def world():
    with _connect(OWNER_DSN, row_factory=psycopg.rows.tuple_row) as plain:
        seed_local_fixture(plain)  # 本地演练公司（可重复执行）
    with _connect(OWNER_DSN) as owner, _connect(RUNTIME_DSN) as runtime:
        if UP.exists():
            owner.execute(UP.read_text())
        _clean(owner)
        user = owner.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'评分用例') RETURNING user_id",
            (uuid4(),),
        ).fetchone()["user_id"]
        try:
            yield SimpleNamespace(
                owner=owner,
                runtime=runtime,
                user=user,
                a=_fish_photo(owner, ORG_A, user),
                b=_fish_photo(owner, ORG_B, user),
            )
        finally:
            _clean(owner)


def _insert(c, p, *, as_company=None, model=MODEL, length=45.0, state=None, **extra):
    """插一条评分记录；as_company 给出时在该公司上下文里插（运行账号走 RLS），否则属主直插。

    state 不给时不写这一列，取默认 QUEUED（运行账号只能插发起评分那几列）。"""
    columns = {
        "organization_id": p.org,
        "photo_id": p.photo,
        "fish_id": p.fish,
        "model_version": model,
        "variety": "KOHAKU",
        "length_cm": length,
        "requested_by": p.user,
        **({"state": state} if state else {}),
        **extra,
    }
    sql = (
        f"INSERT INTO farm.koi_photo_scores({','.join(columns)}) VALUES({','.join(['%s'] * len(columns))}) "
        "RETURNING score_id"
    )
    if as_company is None:
        return c.execute(sql, tuple(columns.values())).fetchone()["score_id"]
    with c.transaction():
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (as_company,))
        return c.execute(sql, tuple(columns.values())).fetchone()["score_id"]


def _insert_columns(c, role):
    rows = c.execute(
        "SELECT attname FROM pg_attribute WHERE attrelid='farm.koi_photo_scores'::regclass AND attnum>0 "
        "AND NOT attisdropped AND has_column_privilege(%s,attrelid,attnum,'INSERT')",
        (role,),
    ).fetchall()
    return {r["attname"] for r in rows}


def _privileges(c, role, table):
    return {
        p
        for p in ALL_PRIVILEGES
        if c.execute("SELECT has_table_privilege(%s,%s,%s) AS ok", (role, table, p)).fetchone()["ok"]
    }


def _rls_forced(c, table):
    row = c.execute(
        "SELECT relrowsecurity AND relforcerowsecurity AS ok FROM pg_class WHERE oid=%s::regclass", (table,)
    ).fetchone()
    return row["ok"]


def _claim(rt, fresh=False, model=MODEL):
    return rt.execute("SELECT farm.koi_score_claim(%s,%s) AS r", (model, fresh)).fetchone()["r"]


def _finish(rt, score_id, token, result):
    return rt.execute(
        "SELECT farm.koi_score_finish(%s,%s,%s) AS r", (score_id, token, Jsonb(result))
    ).fetchone()["r"]


def _state(c, score_id):
    row = c.execute(
        "SELECT state,failure_code FROM farm.koi_photo_scores WHERE score_id=%s", (score_id,)
    ).fetchone()
    return row["state"], row["failure_code"]


def _visible_orgs(rt, as_company):
    with rt.transaction():
        rt.execute("SELECT set_config('farm.organization_id',%s,true)", (as_company,))
        rows = rt.execute(
            "SELECT DISTINCT organization_id::text AS org FROM farm.koi_photo_scores"
        ).fetchall()
    return {r["org"] for r in rows}


def _service(rt):
    return rt.execute("SELECT farm.koi_score_service() AS r").fetchone()["r"]


def _beat(rt, model, supported):
    rt.execute("SELECT farm.koi_score_beat(%s,%s)", (model, Jsonb(supported)))


def _contract(c):
    return c.execute("SELECT farm._history_contract_ok() AS ok,farm._history_contract_hash() AS h").fetchone()


def test_table_rls_and_grants(world):
    c = world.owner
    # 运行角色：表级只有 SELECT；INSERT 只给发起评分那几列；UPDATE、DELETE 没有；koi_score_worker 无任何表权限
    assert _privileges(c, "huahai_farm_runtime", "farm.koi_photo_scores") == {"SELECT"}
    assert _insert_columns(c, "huahai_farm_runtime") == RUNTIME_INSERT_COLUMNS
    assert _privileges(c, "huahai_farm_runtime", "farm.koi_score_worker") == set()
    assert _rls_forced(c, "farm.koi_photo_scores")
    # 运行账号插状态 / 分数列被拒，只插那几列可以（状态取默认 QUEUED）
    for extra in ({"state": "SUCCEEDED"}, {"score": 99}, {"band": "TOP10"}, {"raw_score": 0.9}):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _insert(world.runtime, world.a, as_company=ORG_A, **extra)
    queued = _insert(world.runtime, world.a, as_company=ORG_A)
    assert _state(c, queued) == ("QUEUED", None)


def test_claim_finish_roundtrip_across_companies(world):
    rt = world.runtime
    # 两家公司各插一条 QUEUED（用各自公司上下文）；以运行角色、不带公司上下文调用
    ids = {_insert(rt, world.a, as_company=ORG_A), _insert(rt, world.b, as_company=ORG_B)}
    first = _claim(rt)
    assert first["organization_id"] in (ORG_A, ORG_B) and first["asset_id"] and first["length_cm"]
    assert first["score_id"] in {str(i) for i in ids} and first["variety"] == "KOHAKU"
    assert (
        _finish(
            rt,
            first["score_id"],
            first["lease_token"],
            {
                "state": "SUCCEEDED",
                "score": 82,
                "band": "TOP25",
                "reference_count": 153,
                "raw_score": 0.91,
                "elapsed_ms": 30000,
            },
        )
        is True
    )
    assert _state(world.owner, first["score_id"]) == ("SUCCEEDED", None)
    # 已结束：再交结果返回 false、不改
    assert (
        _finish(rt, first["score_id"], first["lease_token"], {"state": "FAILED", "failure_code": "X"})
        is False
    )
    # 另一家公司的那条；令牌不对返回 false；分数越界 → FAILED SCORER_ERROR
    second = _claim(rt)
    assert {first["organization_id"], second["organization_id"]} == {ORG_A, ORG_B}
    assert _finish(rt, second["score_id"], str(uuid4()), {"state": "FAILED", "failure_code": "X"}) is False
    assert (
        _finish(
            rt,
            second["score_id"],
            second["lease_token"],
            {
                "state": "SUCCEEDED",
                "score": 120,
                "band": "TOP10",
                "reference_count": 40,
                "raw_score": 0.99,
                "elapsed_ms": 100,
            },
        )
        is True
    )
    assert _state(world.owner, second["score_id"]) == ("FAILED", "SCORER_ERROR")
    assert _claim(rt) is None
    # 运行角色在公司 A 的上下文里直接 SELECT，看不到公司 B 的行
    assert _visible_orgs(rt, as_company=ORG_A) == {ORG_A}


def test_claim_sweeps(world):
    c, rt, a = world.owner, world.runtime, world.a
    running = _insert(
        c,
        a,
        length=40.0,
        state="RUNNING",
        lease_token=uuid4(),
        lease_until="2999-01-01T00:00:00Z",
        started_at="2026-12-05T00:00:00Z",
    )
    expired = _insert(
        c,
        a,
        length=41.0,
        state="RUNNING",
        lease_token=uuid4(),
        lease_until="2026-12-05T00:00:00Z",
        started_at="2026-12-05T00:00:00Z",
    )
    old_model = _insert(c, a, length=42.0, model="koi-rank-old")
    gone = _photo(c, ORG_A, world.user, a.fish, a.unit)
    c.execute(
        "UPDATE farm.koi_fish_photos SET voided_at=clock_timestamp(),voided_by=%s WHERE photo_id=%s",
        (world.user, gone.photo),
    )
    gone_score = _insert(c, gone)
    assert _claim(rt) is None
    assert _state(c, expired) == ("FAILED", "TIMEOUT")
    assert _state(c, old_model) == ("FAILED", "MODEL_CHANGED")
    assert _state(c, gone_score) == ("FAILED", "PHOTO_GONE")
    assert _state(c, running) == ("RUNNING", None)  # 租约没过期的不动
    # p_fresh：评分进程刚启动，在跑的都是上次遗留的
    assert _claim(rt, fresh=True) is None
    assert _state(c, running) == ("FAILED", "INTERRUPTED")


def test_once_index_allows_retry_after_failed(world):
    c, a = world.owner, world.a
    # 同照片、同模型、同体长：第二条非 FAILED 报唯一冲突；第一条改 FAILED 后可再插
    first = _insert(c, a)
    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert(c, a)
    c.execute(
        "UPDATE farm.koi_photo_scores SET state='FAILED',failure_code='TIMEOUT' WHERE score_id=%s", (first,)
    )
    assert _insert(c, a)


def test_service_ready_follows_heartbeat(world):
    rt = world.runtime
    assert _service(rt) is None
    _beat(rt, MODEL, {"KOHAKU": [[8, 95]]})
    assert _service(rt) == {"model_version": MODEL, "supported": {"KOHAKU": [[8, 95]]}, "ready": True}
    world.owner.execute("UPDATE farm.koi_score_worker SET beat_at=clock_timestamp()-interval '121 seconds'")
    assert _service(rt)["ready"] is False


def test_rerun_and_down_guard(world):
    c = world.owner
    # 重复执行 048 不报错，不碰历史投影契约
    before = _contract(c)
    c.execute(UP.read_text())
    c.execute(UP.read_text())
    assert _contract(c) == before
    # 表里有行时回退脚本拒绝（安全闸在 COMMIT 之前报错，整个事务回滚）
    _insert(c, world.b)
    with pytest.raises(psycopg.errors.RaiseException, match="拒绝回退 048"):
        c.execute(DOWN.read_text())
    c.execute("ROLLBACK")
    assert c.execute("SELECT count(*) AS n FROM farm.koi_photo_scores").fetchone()["n"] == 1
    # 清空后回退成功，再执行 048 恢复（结束时库停在 048）
    _clean(c)
    c.execute(DOWN.read_text())
    gone = c.execute(
        "SELECT to_regclass('farm.koi_photo_scores') AS s,to_regclass('farm.koi_score_worker') AS w,"
        "to_regprocedure('farm.koi_score_claim(text,boolean)') AS f"
    ).fetchone()
    assert gone == {"s": None, "w": None, "f": None}
    c.execute(DOWN.read_text())  # 回退可重复执行
    c.execute(UP.read_text())
    assert _privileges(c, "huahai_farm_runtime", "farm.koi_photo_scores") == {"SELECT"}
    assert _insert_columns(c, "huahai_farm_runtime") == RUNTIME_INSERT_COLUMNS
