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


def test_rollback_and_reapply():
    with owner() as c:
        c.execute(strip(DOWN.read_text()))
        for f in FUNCTIONS:
            assert c.execute("SELECT to_regprocedure(%s)", (f,)).fetchone()[0] is None, f
        c.execute(strip(UP.read_text()))
        c.execute(strip(UP.read_text()))  # 可重复执行
        for f in FUNCTIONS:
            assert c.execute("SELECT to_regprocedure(%s)", (f,)).fetchone()[0] is not None, f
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
