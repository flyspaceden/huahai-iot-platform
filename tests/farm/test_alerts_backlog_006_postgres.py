"""预警遗留项迁移（SQL 006）：测试短信计数函数等。只连任务专用本地 PostgreSQL；事务内执行、结束回滚。"""

import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb
from test_farm_postgres import I

from huahai_iot_farm.local_fixture import LOCAL_PROFILES

ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "sql/baseline/next/006_farm_alerts_backlog.sql"
DOWN = ROOT / "sql/baseline/next/rollback/006_farm_alerts_backlog_down.sql"
ORG_A, ORG_B = I["organization_id"], I["other_organization_id"]
FARMER = LOCAL_PROFILES["farmer"]
ADMIN = LOCAL_PROFILES["admin"]
FUNCTIONS = [
    "farm.alert_test_sms_used(timestamp with time zone,timestamp with time zone)",
    "farm.alert_logs_append_only()",
]

strip = lambda text: re.sub(r"^(BEGIN|COMMIT);\s*$", "", text, flags=re.M)  # noqa: E731


def owner():
    return psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text().strip())


def as_runtime(c, org, actor):
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id',%s,true)", (org, actor))


def _installed(c):
    functions = [c.execute("SELECT to_regprocedure(%s)", (f,)).fetchone()[0] is not None for f in FUNCTIONS]
    trigger = c.execute(
        "SELECT count(*) FROM pg_trigger WHERE tgrelid='farm.alert_logs'::regclass AND tgname='alert_logs_append_only'"
    ).fetchone()[0]
    column = c.execute(
        "SELECT count(*) FROM pg_attribute WHERE attrelid='farm.device_work_orders'::regclass"
        " AND attname='photo_ids' AND NOT attisdropped"
    ).fetchone()[0]
    return functions, trigger, column


def test_rollback_and_reapply():
    with owner() as c:
        assert _installed(c) == ([True] * len(FUNCTIONS), 1, 1)
        c.execute(strip(DOWN.read_text()))
        assert _installed(c) == ([False] * len(FUNCTIONS), 0, 0)
        c.execute(strip(UP.read_text()))
        c.execute(strip(UP.read_text()))  # 可重复执行
        assert _installed(c) == ([True] * len(FUNCTIONS), 1, 1)
        c.rollback()


def test_test_sms_used_counts_company_wide_without_details():
    now = datetime.now(UTC)
    window = (now - timedelta(minutes=1), now + timedelta(minutes=1))
    count = "SELECT farm.alert_test_sms_used(%s,%s)"
    with owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (ORG_A,))
        base = c.execute(count, window).fetchone()[0]
        for org, user, status in ((ORG_A, FARMER, "SENT"), (ORG_A, ADMIN, "FAILED"), (ORG_A, ADMIN, "SKIPPED"),
                                  (ORG_B, ADMIN, "SENT")):
            c.execute(
                "INSERT INTO farm.alert_test_sends(organization_id,user_id,client_command_id,results,created_at)"
                " VALUES(%s,%s,%s,%s,%s)",
                (org, user, uuid.uuid4(),
                 Jsonb([{"channel": "MINIAPP", "status": "SENT"}, {"channel": "SMS", "status": status}]), now),
            )
        as_runtime(c, ORG_A, FARMER)
        # 农户本人只看得到自己的测试记录，但计数函数给出全公司的测试短信条数（SENT + FAILED；不含跳过、别家）
        mine = c.execute("SELECT count(*) FROM farm.alert_test_sends WHERE created_at>=%s", (window[0],)).fetchone()[0]
        used = c.execute(count, window).fetchone()[0]
        earlier = c.execute(count, (window[0] - timedelta(days=1), window[0])).fetchone()[0]
        c.rollback()
    assert used == base + 2 and mine >= 1 and earlier >= 0


def test_alert_logs_append_only_even_for_owner():
    """处理记录只增不改：连属主也不能改内容 / 删除；只允许 planned_at 从空标成时间一次。"""
    with owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (ORG_A,))
        alert = c.execute(
            "INSERT INTO farm.alerts(organization_id,kind,unit_id,metric_code,severity,condition)"
            " VALUES(%s,'WATER',%s,41206,'WARNING','RECOVERED') RETURNING alert_id", (ORG_A, I["unit_a_id"]),
        ).fetchone()[0]
        log = c.execute(
            "INSERT INTO farm.alert_logs(organization_id,alert_id,kind,note) VALUES(%s,%s,'NOTE','原文')"
            " RETURNING log_id", (ORG_A, alert),
        ).fetchone()[0]

        def rejected(sql):
            c.execute("SAVEPOINT s")
            try:
                c.execute(sql, (log,))
            except psycopg.errors.InsufficientPrivilege as error:
                assert "ALERT_LOG_IMMUTABLE" in str(error)
                c.execute("ROLLBACK TO SAVEPOINT s")
                return True
            c.execute("RELEASE SAVEPOINT s")
            return False

        assert rejected("UPDATE farm.alert_logs SET note='改过' WHERE log_id=%s")
        assert rejected("UPDATE farm.alert_logs SET kind='HANDLED' WHERE log_id=%s")
        assert rejected("UPDATE farm.alert_logs SET payload='{}'::jsonb WHERE log_id=%s")
        assert rejected("DELETE FROM farm.alert_logs WHERE log_id=%s")
        assert not rejected("UPDATE farm.alert_logs SET planned_at=now() WHERE log_id=%s")
        assert rejected("UPDATE farm.alert_logs SET planned_at=now()+interval '1 minute' WHERE log_id=%s")
        assert rejected("UPDATE farm.alert_logs SET planned_at=NULL WHERE log_id=%s")
        c.execute("SET LOCAL session_replication_role = replica")  # 运维清理口径
        c.execute("DELETE FROM farm.alert_logs WHERE log_id=%s", (log,))
        c.rollback()


def _in_notifications_scope(org):
    with psycopg.connect((ROOT / ".local/farm-dev/runtime-dsn").read_text().strip()) as c:
        after = None
        while True:
            rows = c.execute(
                "SELECT organization_id FROM farm.runtime_task_scopes('notifications',%s,NULL,32)", (after,)
            ).fetchall()
            if any(str(r[0]) == str(org) for r in rows):
                return True
            if len(rows) < 32:
                return False
            after = rows[-1][0]


def test_notifications_scope_only_selects_due_critical_alerts():
    """未认领的严重预警：30 分钟提醒 / 升级到管理者都还没到期时，公司不进通知任务范围。"""
    org, station, group, unit = (uuid.uuid4() for _ in range(4))
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text().strip(), autocommit=True) as c:
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'006合成公司')", (org,))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'006合成基地','AQUACULTURE')", (station, org, "A006-" + str(station)),
        )
        c.execute(
            "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_ONLY',data_truth='TEST_ONLY' "
            "WHERE station_id=%s", (station,),
        )
        c.execute(
            "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone,farm_enabled_at) "
            "VALUES(%s,%s,'Asia/Shanghai',clock_timestamp())", (station, org),
        )
        c.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,'组')",
            (group, org, station),
        )
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND','006合成塘')", (unit, org, station, group),
        )
        alert = c.execute(
            "INSERT INTO farm.alerts(organization_id,kind,unit_id,metric_code,severity,opened_at,critical_since)"
            " VALUES(%s,'WATER',%s,41206,'CRITICAL',now()-interval '1 minute',now()-interval '1 minute')"
            " RETURNING alert_id", (org, unit),
        ).fetchone()[0]
        assert not _in_notifications_scope(org)  # 刚开、提醒与升级都没到期：不空跑
        c.execute("UPDATE farm.alerts SET opened_at=now()-interval '31 minutes' WHERE alert_id=%s", (alert,))
        assert _in_notifications_scope(org)  # 30 分钟提醒到期
        c.execute(
            "UPDATE farm.alerts SET remind_count=1,last_remind_at=now()-interval '5 minutes' WHERE alert_id=%s",
            (alert,),
        )
        assert not _in_notifications_scope(org)  # 刚提醒过；变成严重才 1 分钟，升级管理者未到期
        c.execute(
            "UPDATE farm.alerts SET critical_since=now()-interval '31 minutes' WHERE alert_id=%s", (alert,)
        )
        assert _in_notifications_scope(org)  # 升级到管理者到期
        c.execute(
            "UPDATE farm.alerts SET notified_manager_at=now(),remind_count=3 WHERE alert_id=%s", (alert,)
        )
        assert not _in_notifications_scope(org)
        c.execute("UPDATE farm.alerts SET condition='CLOSED',closed_reason='TEST' WHERE alert_id=%s", (alert,))


def test_scope_function_rollback_restores_005_body():
    original = (ROOT / "sql/baseline/next/005_farm_alerts_v2.sql").read_text()
    original = original[original.index("CREATE OR REPLACE FUNCTION farm.runtime_task_scopes("):]
    original = original.split("AS $$", 1)[1].split("$$;", 1)[0]
    body = "SELECT prosrc FROM pg_proc WHERE oid='farm.runtime_task_scopes(text,uuid,uuid,integer)'::regprocedure"
    with owner() as c:
        assert "interval '30 minutes'" in c.execute(body).fetchone()[0]
        c.execute(strip(DOWN.read_text()))
        assert c.execute(body).fetchone()[0] == original
        c.execute(strip(UP.read_text()))
        assert "interval '30 minutes'" in c.execute(body).fetchone()[0]
        c.rollback()


def test_006_takes_table_locks_first_in_live_transaction_order():
    """M1：迁移与回退都在最前面按 device_work_orders → alert_logs 的顺序一次拿齐表锁（与“处理 + 报修”事务同序）。"""
    for path in (UP, DOWN):
        code = [
            line.split("--")[0].strip()
            for line in strip(path.read_text()).splitlines()
            if line.strip() and not line.strip().startswith("--")
        ]
        assert code[:2] == [
            "LOCK TABLE farm.device_work_orders IN ACCESS EXCLUSIVE MODE;",
            "LOCK TABLE farm.alert_logs IN ACCESS EXCLUSIVE MODE;",
        ], (path.name, code[:2])
