"""保险公司查看授权（SQL 072 / 073）：farm.current_insurer / insurer_visible_units /
insurer_can_read_unit，以及 farm.can_read_unit 的保险查看分支。
前提：本地专用测试库（已执行到 next/070）。每个用例在一个事务内先执行 072（可重复执行），用 070 的平台函数
造保险公司、人员和授权，再切到 huahai_farm_runtime、设置 farm.actor_id / farm.organization_id /
farm.insurer_id 调用；结束回滚。"""

from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from test_insurers_070_postgres import (
    _act_as,
    _add_member,
    _admin_user,
    _body,
    _cmd,
    _company,
    _create,
    _save_grant,
    _strip,
)

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
UP = ROOT / "sql/baseline/next/072_insurer_read_access.sql"
DOWN = ROOT / "sql/baseline/next/rollback/072_insurer_read_access_down.sql"
UP_073 = ROOT / "sql/baseline/next/073_history_contract_reapprove_insurer.sql"
DOWN_073 = ROOT / "sql/baseline/next/rollback/073_history_contract_reapprove_insurer_down.sql"
# 076 的 farm.insurer_me() 依赖 072 的 farm.current_insurer()（072 的回退在它还在时拒绝执行）：先回退 076
DOWN_076 = ROOT / "sql/baseline/next/rollback/076_insurer_alert_push_down.sql"
DOWN_077 = ROOT / "sql/baseline/next/rollback/077_insurer_display_accounts_down.sql"
BASIC = ["PROFILE", "READINGS", "DEVICES", "WEATHER"]
ALL = ["PROFILE", "READINGS", "DEVICES", "ALERTS", "AI", "RECORDS", "PHOTOS", "DOCUMENTS", "WEATHER"]


@contextmanager
def _owner_tx():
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
def world():
    """两家养殖公司（甲：一个基地两口塘；乙：一个基地一口塘）、保险公司 I（一个人）和保险公司乙（一个人）。"""
    with _owner_tx() as c:
        a = _company(c, "保险读甲", units=2)
        b = _company(c, "保险读乙", units=1)
        admin, session = _admin_user(c, "保险读平台超管", platform=True)
        _act_as(c, admin, session)
        insurer = _create(c, "保险读I")
        other = _create(c, "保险读乙保险")
        person = _add_member(c, insurer["insurer_id"], "+8613911110001")
        stranger = _add_member(c, other["insurer_id"], "+8613911110002")
        w = SimpleNamespace(
            c=c,
            a=a,
            b=b,
            admin=admin,
            session=session,
            insurer=insurer["insurer_id"],
            other=other["insurer_id"],
            person=str(person["user_id"]),
            member=person["insurer_member_id"],
            stranger=str(stranger["user_id"]),
        )

        def grant(company, **kw):
            _act_as(c, admin, session)
            return _save_grant(c, w.insurer, _body(company, **kw))

        def run(sql, params=(), *, actor=None, org=None, insurer=None):
            """以 huahai_farm_runtime 身份、设好会话设置后执行一条查询，返回第一列。"""
            c.execute("RESET ROLE")
            c.execute("SET LOCAL ROLE huahai_farm_runtime")
            c.execute(
                "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true),"
                "set_config('farm.insurer_id',%s,true)",
                (actor or w.person, org or "", w.insurer if insurer is None else insurer),
            )
            try:
                return c.execute(sql, params).fetchone()[0]
            finally:
                c.execute("RESET ROLE")

        def can_read(unit, company, **kw):
            return run("SELECT farm.can_read_unit(%s)", (unit,), org=company.org, **kw)

        def visible():
            return run("SELECT farm.insurer_visible_units()")

        w.grant, w.run, w.can_read, w.visible = grant, run, can_read, visible
        yield w


def _past_grant(c, grant_id):
    c.execute("RESET ROLE")
    c.execute(
        "UPDATE farm.insurer_grants SET valid_from=now()-interval '10 days', "
        "valid_until=now()-interval '1 second' WHERE grant_id=%s",
        (grant_id,),
    )


def _new_unit_beside(c, unit, name):
    """在 unit 所在的基地、塘组里新建一口塘。"""
    c.execute("RESET ROLE")
    return str(
        c.execute(
            "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
            "SELECT organization_id,station_id,group_id,'POND',%s FROM farm.production_units "
            "WHERE unit_id=%s RETURNING unit_id",
            (name, unit),
        ).fetchone()[0]
    )


def test_can_read_unit_only_for_granted_units_with_insurer_context(world):
    w = world
    w.grant(w.a, units=[w.a.units[0]])
    assert w.can_read(w.a.units[0], w.a) is True
    assert w.can_read(w.a.units[1], w.a) is False
    assert w.can_read(w.a.units[0], w.a, insurer="") is False


def test_other_insurers_person_cannot_borrow_context(world):
    w = world
    w.grant(w.a, units=[w.a.units[0]])
    assert w.can_read(w.a.units[0], w.a, actor=w.stranger) is False


def test_revoked_or_expired_grant_reads_nothing(world):
    w, c = world, world.c
    first = w.grant(w.a, units=[w.a.units[0]])
    assert w.can_read(w.a.units[0], w.a) is True
    _act_as(c, w.admin, w.session)
    c.execute(
        "SELECT admin_rpc.insurer_grant_revoke(%s,%s,%s::jsonb)",
        (first["grant_id"], first["version"], _cmd()),
    )
    assert w.can_read(w.a.units[0], w.a) is False
    assert w.visible() == []

    second = w.grant(w.a, units=[w.a.units[1]])
    assert w.can_read(w.a.units[1], w.a) is True
    _past_grant(c, second["grant_id"])
    assert w.can_read(w.a.units[1], w.a) is False
    assert w.visible() == []


def test_overlapping_grants_union_only_live(world):
    w, c = world, world.c
    w.grant(w.a, units=[w.a.units[0]], categories=BASIC)
    everything = w.grant(w.a, units=[w.a.units[0]], categories=ALL)
    _past_grant(c, everything["grant_id"])
    [unit] = w.visible()
    assert unit["unit_id"] == w.a.units[0] and unit["categories"] == BASIC


def test_station_grant_follows_new_units_and_status(world):
    w, c = world, world.c
    w.grant(w.a, mode="STATIONS", stations=[w.a.station])
    w.grant(w.b, units=w.b.units)
    new_unit, new_b = _new_unit_beside(c, w.a.units[0], "新塘"), _new_unit_beside(c, w.b.units[0], "乙新塘")
    ids = {u["unit_id"] for u in w.visible()}
    assert new_unit in ids and set(w.a.units) <= ids
    assert new_b not in ids and w.b.units[0] in ids  # 指定塘的授权不跟新塘

    c.execute("RESET ROLE")
    c.execute("UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (new_unit,))
    assert new_unit not in {u["unit_id"] for u in w.visible()}
    c.execute("RESET ROLE")
    c.execute("UPDATE iot.stations SET status='INACTIVE' WHERE station_id=%s", (w.a.station,))
    assert not ({u["unit_id"] for u in w.visible()} & set(w.a.units))
    c.execute("RESET ROLE")
    c.execute("UPDATE iot.organizations SET status='SUSPENDED' WHERE organization_id=%s", (w.b.org,))
    assert w.visible() == []


def test_visible_units_spans_companies_and_current_insurer_identity(world):
    w, c = world, world.c
    w.grant(w.a, units=[w.a.units[0]])
    w.grant(w.b, units=w.b.units)
    units = {u["unit_id"]: u for u in w.visible()}
    assert set(units) == {w.a.units[0], w.b.units[0]}
    c.execute("RESET ROLE")
    names = dict(
        c.execute(
            "SELECT organization_id::text,name FROM iot.organizations WHERE organization_id=ANY(%s)",
            ([w.a.org, w.b.org],),
        ).fetchall()
    )
    assert units[w.a.units[0]]["organization_name"] == names[w.a.org]
    assert units[w.b.units[0]]["organization_name"] == names[w.b.org]
    end = (date.today() + timedelta(days=364)).isoformat()
    assert units[w.a.units[0]]["valid_until"] == end and units[w.a.units[0]]["categories"] == BASIC

    me = w.run("SELECT farm.current_insurer()")
    assert (me["insurer_id"], me["name"], me["insurer_member_id"]) == (w.insurer, "保险读I", w.member)
    _act_as(c, w.admin, w.session)
    c.execute(
        'SELECT admin_rpc.insurer_member_update(%s,\'{"status":"SUSPENDED"}\'::jsonb,%s::jsonb)',
        (w.member, _cmd()),
    )
    assert w.run("SELECT farm.current_insurer()") is None
    assert w.visible() == []


def test_migrations_072_073_round_trip_locally():
    with _owner_tx() as c:

        def can_read_unit_src():
            return c.execute(
                "SELECT prosrc FROM pg_proc WHERE oid='farm.can_read_unit(uuid)'::regprocedure"
            ).fetchone()[0]

        assert "insurer_can_read_unit" in can_read_unit_src()
        if c.execute("SELECT to_regclass('iam.insurer_display_accounts') IS NOT NULL").fetchone()[0]:
            c.execute(_strip(DOWN_077.read_text()))
        if c.execute("SELECT to_regprocedure('farm.insurer_alert_reserve(uuid,text,text,text)') IS NOT NULL").fetchone()[0]:
            c.execute(_strip(DOWN_076.read_text()))
        c.execute(_strip(DOWN.read_text()))
        c.execute(_strip(DOWN.read_text()))  # 可重复执行
        assert "insurer_can_read_unit" not in can_read_unit_src()
        assert c.execute(
            "SELECT to_regprocedure('farm.insurer_can_read_unit(uuid)'),"
            "to_regprocedure('farm.current_insurer()'),"
            "to_regprocedure('farm.insurer_visible_units()')"
        ).fetchone() == (None, None, None)
        c.execute(_strip(UP.read_text()))
        c.execute(_strip(UP.read_text()))  # 可重复执行
        assert "insurer_can_read_unit" in can_read_unit_src()
        # 本机契约表为空：073 与它的回退都只出 NOTICE、不改任何东西
        notices = []
        c.add_notice_handler(lambda d: notices.append(d.message_primary))
        hash_src = c.execute(
            "SELECT prosrc FROM pg_proc WHERE oid='farm._history_contract_hash()'::regprocedure"
        ).fetchone()[0]
        c.execute(_strip(UP_073.read_text()))
        c.execute(_strip(DOWN_073.read_text()))
        assert any(m.startswith("073:") for m in notices) and any(m.startswith("073 回退:") for m in notices)
        assert (
            c.execute(
                "SELECT prosrc FROM pg_proc WHERE oid='farm._history_contract_hash()'::regprocedure"
            ).fetchone()[0]
            == hash_src
        )


def test_update_keeps_inactive_units_already_in_grant(world):
    """设计 §7：塘停用期间从列表消失、重新启用后恢复——修改 / 延期不会把原授权里停用的塘删掉。"""
    w, c = world, world.c
    first, second = w.a.units
    saved = w.grant(w.a, units=[first, second])
    c.execute("RESET ROLE")
    c.execute("UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (first,))
    _act_as(c, w.admin, w.session)
    later = (date.today() + timedelta(days=700)).isoformat()
    updated = _save_grant(c, w.insurer, _body(w.a, units=[first, second], valid_until=later),
                          saved["grant_id"], saved["version"])
    assert {u["unit_id"] for u in updated["scope"]["units"]} == {first, second}
    assert updated["valid_until"] == later
    assert {u["unit_id"] for u in w.visible()} == {second}
    c.execute("RESET ROLE")
    c.execute("UPDATE farm.production_units SET status='ACTIVE' WHERE unit_id=%s", (first,))
    assert {u["unit_id"] for u in w.visible()} == {first, second}

    # 新建授权选停用的塘 → 拒绝
    c.execute("UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (first,))
    _act_as(c, w.admin, w.session)
    with pytest.raises(psycopg.Error, match="GRANT_SCOPE_INVALID"), c.transaction():
        _save_grant(c, w.insurer, _body(w.a, units=[first]))
