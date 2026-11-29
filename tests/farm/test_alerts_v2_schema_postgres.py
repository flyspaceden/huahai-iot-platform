"""预警重做：新预警表、默认值与旧规则迁移（SQL 005）。只连任务专用本地 PostgreSQL。"""

import json
import re
import uuid
from pathlib import Path

import psycopg
import pytest
from test_farm_postgres import I, database  # noqa: F401

from huahai_iot_farm.local_fixture import LOCAL_PROFILES

ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "sql/baseline/next/005_farm_alerts_v2.sql"
DOWN = ROOT / "sql/baseline/next/rollback/005_farm_alerts_v2_down.sql"
# 076 的 farm.insurer_alert_deliveries 外键引用 farm.alerts（005 的回退删表时会被挡住）：先回退 076
DOWN_076 = ROOT / "sql/baseline/next/rollback/076_insurer_alert_push_down.sql"
DOWN_077 = ROOT / "sql/baseline/next/rollback/077_insurer_display_accounts_down.sql"
TABLES = ["alert_defaults", "alert_items", "alert_recipients", "alerts", "alert_logs",
          "alert_deliveries", "alert_channel_bindings", "alert_evaluation_state", "alert_test_sends",
          "alert_evaluator_heartbeat"]
ORG_A, ORG_B = I["organization_id"], I["other_organization_id"]
UNIT = I["unit_a_id"]
FARMER = LOCAL_PROFILES["farmer"]


def owner():
    return psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text().strip(), autocommit=True)


def as_runtime(database, org):  # noqa: F811
    connection = database()
    connection.execute("SELECT set_config('farm.organization_id',%s,false)", (org,))
    return connection


@pytest.fixture(autouse=True)
def clean(database):  # noqa: F811
    def wipe():
        with owner() as c:
            # 处理记录只增不改（006 触发器）：测试清场与运维清理脚本一样临时关触发器
            c.execute("SET session_replication_role = replica")
            for t in ["alert_deliveries", "alert_logs", "alerts", "alert_evaluation_state", "alert_channel_bindings",
                      "alert_recipients", "alert_items", "alert_defaults"]:
                c.execute(f"DELETE FROM farm.{t} WHERE organization_id IN (%s,%s)", (ORG_A, ORG_B))
            c.execute("DELETE FROM farm.member_permission_overrides WHERE organization_id=%s AND permission_code='iot.alerts.configure' AND updated_by=%s AND membership_id IN (SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s)", (ORG_A, FARMER, ORG_A, FARMER))
    wipe()
    yield
    wipe()


strip = lambda text: re.sub(r"^(BEGIN|COMMIT);\s*$", "", text, flags=re.M)  # noqa: E731


def insert_alert(c, org, **kw):
    row = {"kind": "WATER", "unit_id": UNIT, "metric_code": 41206, "severity": "WARNING", "condition": "ACTIVE", **kw}
    cols = ",".join(row)
    return c.execute(f"INSERT INTO farm.alerts(organization_id,{cols}) VALUES(%s,{','.join(['%s'] * len(row))}) RETURNING alert_id",
                     (org, *row.values())).fetchone()[0]


def test_tables_force_rls():
    with owner() as c:
        for t in TABLES:
            enabled, forced, owner_name = c.execute(
                "SELECT relrowsecurity, relforcerowsecurity, pg_get_userbyid(relowner) FROM pg_class WHERE oid=%s::regclass",
                (f"farm.{t}",)).fetchone()
            assert (enabled, forced, owner_name) == (True, True, "huahai_owner"), t
            assert c.execute("SELECT count(*) FROM pg_policies WHERE schemaname='farm' AND tablename=%s", (t,)).fetchone()[0] == 1


def test_other_org_invisible(database):  # noqa: F811
    with owner() as c:
        c.execute("INSERT INTO farm.alert_items(organization_id,unit_id,metric_code,warn_low,sustain_minutes) VALUES(%s,%s,41206,4,5)", (ORG_A, UNIT))
        insert_alert(c, ORG_A)
    with as_runtime(database, ORG_B) as b:
        assert b.execute("SELECT count(*) FROM farm.alert_items").fetchone()[0] == 0
        assert b.execute("SELECT count(*) FROM farm.alerts").fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            b.execute("INSERT INTO farm.alerts(organization_id,kind,unit_id,metric_code,severity) VALUES(%s,'WATER',%s,41206,'WARNING')", (ORG_A, UNIT))
    with as_runtime(database, ORG_A) as a:
        assert a.execute("SELECT count(*) FROM farm.alert_items").fetchone()[0] == 1
        assert a.execute("SELECT count(*) FROM farm.alerts").fetchone()[0] == 1


def test_one_active_water_alert_per_metric():
    with owner() as c:
        insert_alert(c, ORG_A)
        with pytest.raises(psycopg.errors.UniqueViolation):
            insert_alert(c, ORG_A)
        insert_alert(c, ORG_A, metric_code=41201)          # 另一个指标可以
        insert_alert(c, ORG_A, condition="RECOVERED")      # 已恢复的不占名额


def test_one_active_device_alert_per_gateway():
    gateway = str(uuid.uuid4())
    with owner() as c:
        insert_alert(c, ORG_A, kind="DEVICE", unit_id=None, metric_code=None, gateway_id=gateway)
        with pytest.raises(psycopg.errors.UniqueViolation):
            insert_alert(c, ORG_A, kind="DEVICE", unit_id=None, metric_code=None, gateway_id=gateway)
        with pytest.raises(psycopg.errors.CheckViolation):  # 设备预警必须带网关
            insert_alert(c, ORG_A, kind="DEVICE", unit_id=None, metric_code=None)


def test_delivery_unique_per_seq_and_logs_planned_only(database):  # noqa: F811
    with owner() as c:
        alert = insert_alert(c, ORG_A)
        row = (ORG_A, alert, FARMER, "MINIAPP", "OPEN")
        c.execute("INSERT INTO farm.alert_deliveries(organization_id,alert_id,user_id,channel,purpose,seq) VALUES(%s,%s,%s,%s,%s,1)", row)
        with pytest.raises(psycopg.errors.UniqueViolation):
            c.execute("INSERT INTO farm.alert_deliveries(organization_id,alert_id,user_id,channel,purpose,seq) VALUES(%s,%s,%s,%s,%s,1)", row)
        c.execute("INSERT INTO farm.alert_deliveries(organization_id,alert_id,user_id,channel,purpose,seq) VALUES(%s,%s,%s,%s,%s,2)", row)
        log = c.execute("INSERT INTO farm.alert_logs(organization_id,alert_id,kind) VALUES(%s,%s,'OPENED') RETURNING log_id", (ORG_A, alert)).fetchone()[0]
    with as_runtime(database, ORG_A) as r:
        r.execute("UPDATE farm.alert_logs SET planned_at=now() WHERE log_id=%s", (log,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            r.execute("UPDATE farm.alert_logs SET note='改' WHERE log_id=%s", (log,))
    with as_runtime(database, ORG_A) as r, pytest.raises(psycopg.errors.InsufficientPrivilege):
        r.execute("DELETE FROM farm.alert_logs WHERE log_id=%s", (log,))


def test_seed_defaults(database):  # noqa: F811
    with as_runtime(database, ORG_A) as r:
        assert r.execute("SELECT farm.alert_seed_defaults(%s)", (ORG_A,)).fetchone()[0] == 5
        assert r.execute("SELECT farm.alert_seed_defaults(%s)", (ORG_A,)).fetchone()[0] == 0
        r.commit()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):   # 不能给别的公司写，直接报错
            r.execute("SELECT farm.alert_seed_defaults(%s)", (ORG_B,))
        r.rollback()
        r.execute("SELECT set_config('farm.organization_id',%s,false)", (ORG_A,))
        rows = {m: (lo, hi, cl, ch, s) for m, lo, hi, cl, ch, s in r.execute(
            "SELECT metric_code,warn_low,warn_high,crit_low,crit_high,sustain_minutes FROM farm.alert_defaults")}
        r.commit()
    norm = {m: tuple(None if v is None else float(v) for v in vals) for m, vals in rows.items()}
    assert norm == {
        41206: (4, None, 3, None, 5),
        41201: (15, 32, 12, 34, 15),
        41202: (6.5, 9.0, 6.0, 9.5, 15),
        41207: (None, 0.5, None, 1.0, 30),
        41208: (None, 0.2, None, 0.5, 30),
    }
    with as_runtime(database, ORG_B) as b:
        assert b.execute("SELECT count(*) FROM farm.alert_defaults").fetchone()[0] == 0


def test_company_managers(database):  # noqa: F811
    with owner() as c:
        membership = c.execute("SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
                               (ORG_A, FARMER)).fetchone()[0]
    with as_runtime(database, ORG_A) as r:
        assert uuid.UUID(FARMER) not in set(x[0] for x in r.execute("SELECT * FROM farm.alert_company_managers()"))
    with owner() as c:
        c.execute("INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by) VALUES(%s,%s,'iot.alerts.configure',true,%s)",
                  (ORG_A, membership, FARMER))
    with as_runtime(database, ORG_A) as r:
        assert uuid.UUID(FARMER) in set(x[0] for x in r.execute("SELECT * FROM farm.alert_company_managers()"))
    with as_runtime(database, ORG_B) as r:
        assert uuid.UUID(FARMER) not in set(x[0] for x in r.execute("SELECT * FROM farm.alert_company_managers()"))
    with owner() as c:
        c.execute("UPDATE farm.member_permission_overrides SET allowed=false WHERE membership_id=%s AND permission_code='iot.alerts.configure'", (membership,))
        c.execute("UPDATE farm.company_memberships SET status='SUSPENDED' WHERE membership_id=%s", (membership,))
        c.execute("UPDATE farm.member_permission_overrides SET allowed=true WHERE membership_id=%s AND permission_code='iot.alerts.configure'", (membership,))
    try:
        with as_runtime(database, ORG_A) as r:   # 停用成员即使有授权也不算
            assert uuid.UUID(FARMER) not in set(x[0] for x in r.execute("SELECT * FROM farm.alert_company_managers()"))
    finally:
        with owner() as c:
            c.execute("UPDATE farm.company_memberships SET status='ACTIVE' WHERE membership_id=%s", (membership,))


def test_legacy_rules_migrated():
    rules = [
        {"rule_id": str(uuid.uuid4()), "metric_code": 41206, "enabled": True, "lower": "5", "upper": None, "severity": "WARNING",
         "sustain_seconds": 30, "recovery_seconds": 60, "stale_after_seconds": 600},
        {"rule_id": str(uuid.uuid4()), "metric_code": 41202, "enabled": True, "lower": "6.5", "upper": "8.5", "severity": "WARNING",
         "sustain_seconds": 600, "recovery_seconds": 60, "stale_after_seconds": 600},
        {"rule_id": str(uuid.uuid4()), "metric_code": 41201, "enabled": False, "lower": "10", "upper": None, "severity": "WARNING",
         "sustain_seconds": 60, "recovery_seconds": 60, "stale_after_seconds": 600},
        # 旧规则允许到 86400 秒；新接口/界面只接受 1–240 分钟 → 迁移截到 240
        {"rule_id": str(uuid.uuid4()), "metric_code": 41207, "enabled": True, "lower": None, "upper": "0.4", "severity": "WARNING",
         "sustain_seconds": 86400, "recovery_seconds": 60, "stale_after_seconds": 600},
        {"rule_id": str(uuid.uuid4()), "metric_code": 41208, "enabled": True, "lower": None, "upper": "0.1", "severity": "WARNING",
         "sustain_seconds": 14400, "recovery_seconds": 60, "stale_after_seconds": 600},
    ]
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text().strip()) as c:   # 整个过程在事务里，结束回滚
        c.execute("DELETE FROM farm.pond_alert_settings WHERE organization_id=%s AND unit_id=%s", (ORG_A, UNIT))
        c.execute("INSERT INTO farm.pond_alert_settings(organization_id,unit_id,version,rules,base_rules,notification_policy,updated_by) VALUES(%s,%s,1,'[]'::jsonb,%s,'{}'::jsonb,%s)",
                  (ORG_A, UNIT, json.dumps(rules), FARMER))
        before = c.execute("SELECT count(*) FROM farm.pond_alert_settings").fetchone()[0]
        c.execute(strip(UP.read_text()))     # 迁移可重复执行
        c.execute(strip(UP.read_text()))
        items = {m: (lo, hi, cl, ch, s, en) for m, lo, hi, cl, ch, s, en in c.execute(
            "SELECT metric_code,warn_low,warn_high,crit_low,crit_high,sustain_minutes,enabled FROM farm.alert_items WHERE organization_id=%s AND unit_id=%s",
            (ORG_A, UNIT))}
        assert c.execute("SELECT count(*) FROM farm.pond_alert_settings").fetchone()[0] == before
        assert c.execute("SELECT count(*) FROM farm.alert_defaults WHERE organization_id=%s", (ORG_A,)).fetchone()[0] == 5
        c.rollback()
    assert set(items) == {41206, 41202, 41207, 41208}      # 停用的规则不迁移
    assert items[41207][4] == 240 and items[41208][4] == 240  # 1440 分钟 → 240；恰好 240 分钟保持
    assert items[41206] == (5, None, 3, None, 1, True)     # 下限 5，严重线取默认 3，30 秒→1 分钟
    lo, hi, cl, ch, s, en = items[41202]
    assert (float(lo), float(hi), float(cl), float(ch), s) == (6.5, 8.5, 6.0, 9.5, 10)


def test_rollback_clean_and_reapplies():
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text().strip()) as c:   # 整个过程在事务里，结束回滚，不影响共享库
        old = {t: c.execute(f"SELECT count(*) FROM farm.{t}").fetchone()[0] for t in
               ["pond_alert_settings", "pond_alert_events", "pond_alert_outbox", "pond_alert_states"]}
        if c.execute("SELECT to_regclass('iam.insurer_display_accounts') IS NOT NULL").fetchone()[0]:
            c.execute(strip(DOWN_077.read_text()))
        if c.execute("SELECT to_regprocedure('farm.insurer_alert_reserve(uuid,text,text,text)') IS NOT NULL").fetchone()[0]:
            c.execute(strip(DOWN_076.read_text()))
        c.execute(strip(DOWN.read_text()))
        for t in TABLES:
            assert c.execute("SELECT to_regclass(%s)", (f"farm.{t}",)).fetchone()[0] is None, t
        for f in ["farm.alert_seed_defaults(uuid)", "farm.alert_company_managers()", "farm.invalidate_quality_alerts()",
                  "farm.alert_subscription_remaining(uuid[],text,text)"]:
            assert c.execute("SELECT to_regprocedure(%s)", (f,)).fetchone()[0] is None, f
        assert {t: c.execute(f"SELECT count(*) FROM farm.{t}").fetchone()[0] for t in old} == old
        # 公司范围函数恢复成 154 的原函数体（逐字，取自上线前结构导出）
        live = (ROOT / "sql/baseline/live_schema_before_20261114.sql").read_text()
        head = live.index("CREATE FUNCTION farm.runtime_task_scopes(")
        original = live[head:].split("AS $$", 1)[1].split("$$;", 1)[0]
        body = c.execute("SELECT prosrc FROM pg_proc WHERE oid='farm.runtime_task_scopes(text,uuid,uuid,integer)'::regprocedure").fetchone()[0]
        assert body == original
        c.execute(strip(UP.read_text()))                   # 回退后可以再次升级
        body = c.execute("SELECT prosrc FROM pg_proc WHERE oid='farm.runtime_task_scopes(text,uuid,uuid,integer)'::regprocedure").fetchone()[0]
        assert "farm.alert_logs" in body and "pond_alert_outbox" not in body
        for t in TABLES:
            assert c.execute("SELECT to_regclass(%s)", (f"farm.{t}",)).fetchone()[0] is not None, t
        c.rollback()


def test_company_managers_exclude_system_task_actor():
    task_user = str(uuid.uuid4())
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text().strip()) as c:   # 事务内，结束回滚（任务账号表不可删改）
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'系统任务')", (task_user,))
        membership = c.execute("INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,'FARMER','ALL_COMPANY') RETURNING membership_id",
                               (ORG_A, task_user)).fetchone()[0]
        c.execute("INSERT INTO farm.runtime_task_actors(organization_id,actor_id,membership_id) VALUES(%s,%s,%s)", (ORG_A, task_user, membership))
        c.execute("INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by) VALUES(%s,%s,'iot.alerts.configure',true,%s)",
                  (ORG_A, membership, task_user))
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (ORG_A,))
        assert uuid.UUID(task_user) not in {x[0] for x in c.execute("SELECT * FROM farm.alert_company_managers()")}
        c.rollback()


def test_alert_child_rows_must_match_alert_organization():
    with owner() as c:
        alert = insert_alert(c, ORG_A)
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            c.execute("INSERT INTO farm.alert_logs(organization_id,alert_id,kind) VALUES(%s,%s,'OPENED')", (ORG_B, alert))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            c.execute("INSERT INTO farm.alert_deliveries(organization_id,alert_id,user_id,channel,purpose) VALUES(%s,%s,%s,'MINIAPP','OPEN')", (ORG_B, alert, FARMER))


def _report(c, date_from, date_to):
    return c.execute(
        """INSERT INTO farm.quality_reports(organization_id,report_type,unit_id,unit_ids,title,date_from,date_to,
 time_from,time_to,time_zone,created_by) VALUES(%s,'POND_PERIOD',%s,ARRAY[%s::uuid],'合成报告',%s,%s,%s,%s,'Asia/Shanghai',%s)
 RETURNING report_id""",
        (ORG_A, UNIT, UNIT, date_from, date_to, f"{date_from}T00:00:00+08", f"{date_to}T23:59:59+08", FARMER),
    ).fetchone()[0]


def test_alert_changes_invalidate_overlapping_quality_reports(database):  # noqa: F811
    """期间预警清单依据 farm.alerts：新开、恢复、处理会让重叠的报告重新生成；评价器刷新读数不会。"""
    with owner() as c:
        inside = _report(c, "2026-11-01", "2026-11-30")
        outside = _report(c, "2026-01-01", "2026-01-31")
    try:
        def generation(report):
            with owner() as c:
                return c.execute("SELECT expected_generation FROM farm.quality_reports WHERE report_id=%s", (report,)).fetchone()[0]

        base_in, base_out = generation(inside), generation(outside)
        with as_runtime(database, ORG_A) as r:
            alert = r.execute(
                "INSERT INTO farm.alerts(organization_id,kind,unit_id,metric_code,severity,opened_at) "
                "VALUES(%s,'WATER',%s,41206,'WARNING','2026-11-10T01:00:00Z') RETURNING alert_id", (ORG_A, UNIT)).fetchone()[0]
            r.commit()
            assert generation(inside) == base_in + 1 and generation(outside) == base_out  # 新开：只登记重叠的报告
            r.execute("UPDATE farm.alerts SET last_value=3.1, peak_value=2.9 WHERE alert_id=%s", (alert,))
            r.commit()
            assert generation(inside) == base_in + 1  # 刷新读数不触发，免得每轮评价都重做报告
            r.execute("UPDATE farm.alerts SET handling='HANDLED', handled_by=%s, handled_at=now() WHERE alert_id=%s", (FARMER, alert))
            r.commit()
            assert generation(inside) == base_in + 2  # 处理
            r.execute("UPDATE farm.alerts SET condition='RECOVERED', recovered_at='2026-11-10T02:00:00Z' WHERE alert_id=%s", (alert,))
            r.commit()
            assert generation(inside) == base_in + 3  # 恢复
        assert generation(outside) == base_out
        with owner() as c:
            assert c.execute("SELECT count(*) FROM farm.quality_report_jobs WHERE report_id=%s AND status='PENDING'", (inside,)).fetchone()[0] == 1  # 合并未领取任务
    finally:
        with owner() as c:
            c.execute("DELETE FROM farm.quality_report_jobs WHERE report_id IN (%s,%s)", (inside, outside))
            c.execute("DELETE FROM farm.quality_reports WHERE report_id IN (%s,%s)", (inside, outside))


def test_trigger_boundary_matches_period_facts_and_reattach_invalidates_old_pond(database):  # noqa: F811
    """M2：恰在报告起点恢复的预警，之后的处理变化也要让该报告重做；M3：设备预警改挂到另一口塘，原塘的报告也要重做。"""
    other_unit = I["unit_b_id"]
    with owner() as c:
        edge = _report(c, "2026-11-01", "2026-11-30")
        old_pond = c.execute(
            """INSERT INTO farm.quality_reports(organization_id,report_type,unit_id,unit_ids,title,date_from,date_to,
 time_from,time_to,time_zone,created_by) VALUES(%s,'POND_PERIOD',%s,ARRAY[%s::uuid],'合成报告乙',%s,%s,%s,%s,'Asia/Shanghai',%s)
 RETURNING report_id""",
            (ORG_A, other_unit, other_unit, "2026-11-01", "2026-11-30", "2026-11-01T00:00:00+08", "2026-11-30T23:59:59+08", FARMER),
        ).fetchone()[0]
    try:
        def generation(report):
            with owner() as c:
                return c.execute("SELECT expected_generation FROM farm.quality_reports WHERE report_id=%s", (report,)).fetchone()[0]

        with owner() as c:
            time_from = c.execute("SELECT time_from FROM farm.quality_reports WHERE report_id=%s", (edge,)).fetchone()[0]
        with as_runtime(database, ORG_A) as r:
            alert = r.execute(
                "INSERT INTO farm.alerts(organization_id,kind,unit_id,metric_code,severity,condition,opened_at,recovered_at) "
                "VALUES(%s,'WATER',%s,41206,'WARNING','RECOVERED',%s - interval '3 hours',%s) RETURNING alert_id",
                (ORG_A, UNIT, time_from, time_from)).fetchone()[0]
            r.commit()
            before = generation(edge)
            r.execute("UPDATE farm.alerts SET handling='HANDLED', handled_by=%s, handled_at=now() WHERE alert_id=%s", (FARMER, alert))
            r.commit()
            assert generation(edge) == before + 1  # recovered_at = time_from 仍算重叠
            device = r.execute(
                "INSERT INTO farm.alerts(organization_id,kind,unit_id,gateway_id,severity,opened_at) "
                "VALUES(%s,'DEVICE',%s,gen_random_uuid(),'WARNING','2026-11-10T01:00:00Z') RETURNING alert_id",
                (ORG_A, UNIT)).fetchone()[0]
            r.commit()
            base_old, base_new = generation(old_pond), generation(edge)
            r.execute("UPDATE farm.alerts SET unit_id=%s WHERE alert_id=%s", (other_unit, device))
            r.commit()
            assert generation(old_pond) == base_old + 1 and generation(edge) == base_new + 1  # 新旧两口塘的报告都重做
    finally:
        with owner() as c:
            ids = (edge, old_pond)
            c.execute("DELETE FROM farm.quality_report_jobs WHERE report_id=ANY(%s)", (list(ids),))
            c.execute("DELETE FROM farm.quality_reports WHERE report_id=ANY(%s)", (list(ids),))
