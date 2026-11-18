#!/usr/bin/env python3
"""清理测试人员与业务数据，保留基地/塘结构、塘图、盒子与探头、传感器与预警数据、各类配置。

用法（必须用数据库属主/超级用户连接）：
  cleanup_test_data.py --dsn-file <owner-dsn> --dry-run     只预览：逐表列出将删除/保留的行数，最后回滚
  cleanup_test_data.py --dsn-file <owner-dsn> --execute     执行：同一事务内完成并核对外键，任何孤儿行即整体回滚

规则：
- KEEP 表一行不删；其余 farm 表为 CLEAR 表。
- CLEAR 表按“没有任何其他行引用它”循环删除，直到不再变化；仍被保留数据引用的行会留下并在报告中列出。
- admin 后台账号对应的业务身份、后台定时任务使用的系统身份、--keep-user 指定的人员，及其成员关系与权限不动。
- 仍被保留数据引用、无法删除的人员：改名“已清理人员”、停用、清空手机号，无法再登录。
- 清理期间临时关闭历史不可改触发器（session_replication_role=replica），结束前对全库外键逐条核对。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import psycopg

KEEP = {
    # 基地/塘结构与塘图
    "production_units", "management_groups", "unit_area_revisions", "unit_geometry_versions", "unit_profile_revisions",
    "unit_group_history", "unit_point_bindings", "pond_measurement_points", "pond_map_decisions", "pond_map_documents",
    "pond_map_items", "pond_map_jobs", "legacy_pond_imports", "legacy_pond_import_items", "site_settings",
    "company_directory_settings", "overview_settings",
    # 盒子、探头、安装与采集
    "physical_sensor_assets", "sensor_channel_instances", "sensor_installation_periods", "gateway_deployment_periods",
    "gateway_pond_targets", "sensor_config_pond_targets", "sensor_initializations", "sensor_initial_submissions",
    "sensor_initial_completions", "collection_changes", "collection_reviews", "collection_resources",
    "collection_control_targets", "collection_control_confirmations", "pond_operation_targets",
    # 传感器历史投影
    "history_projection_contract", "history_projection_coverage", "history_projection_heads", "history_projection_tasks",
    "history_sample_projection", "history_source_buckets",
    # 预警配置与预警记录（由传感器数据产生）
    "alert_baselines", "alert_baseline_versions", "alert_point_profiles", "alert_point_profile_versions",
    "alert_point_profile_changes", "company_alert_rules", "company_alert_rule_versions", "company_alert_rule_states",
    "alert_weather_sources", "alert_weather_source_versions", "alert_weather_batches", "alert_weather_refreshes",
    "alert_rule_source_references", "pond_alert_settings", "pond_alert_setting_audits", "pond_alert_states",
    "pond_alert_events", "pond_alert_evaluations", "pond_alert_consumed_observations", "pond_alert_deliveries",
    "pond_alert_outbox", "pond_alert_mutes", "pond_alert_subscriptions",
    # 目录与配置
    "species", "species_alert_standards", "species_alert_standard_versions", "form_templates", "form_template_versions",
    "report_standards", "report_standard_versions", "feed_products", "warehouses", "lab_external_settings",
    "lab_external_setting_versions", "history_projection_contract",
    # 后台定时任务（预警扫描、塘图识别、报告等）使用的系统身份登记
    "runtime_task_actors",
}
ADMIN_LOGIN = "admin"


def fks(conn):
    """所有引用 farm 表、或由 farm 表发出的外键：(子表, 子列[], 父表, 父列[])。"""
    rows = conn.execute(
        """SELECT conrelid::regclass::text, confrelid::regclass::text,
             (SELECT array_agg(a.attname ORDER BY k.n) FROM unnest(c.conkey) WITH ORDINALITY k(attnum,n)
              JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.attnum),
             (SELECT array_agg(a.attname ORDER BY k.n) FROM unnest(c.confkey) WITH ORDINALITY k(attnum,n)
              JOIN pg_attribute a ON a.attrelid=c.confrelid AND a.attnum=k.attnum)
           FROM pg_constraint c WHERE c.contype='f'"""
    ).fetchall()
    return [(child, cols, parent, pcols) for child, parent, cols, pcols in rows]


def qualified(name):
    schema, table = name.split(".", 1) if "." in name else ("public", name)
    return f'"{schema}"."{table}"'


def run(dsn, execute, keep_users=()):
    report = {"deleted": {}, "retained": {}, "anonymized_people": 0, "kept_admin_identity": None}
    with psycopg.connect(dsn, autocommit=False) as conn:
        if not conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]:
            sys.exit("必须使用数据库属主/超级用户连接")
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("SET LOCAL statement_timeout = '30min'")
        tables = [r[0] for r in conn.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='farm' AND c.relkind IN ('r','p') ORDER BY 1").fetchall()]
        unknown_keep = sorted(KEEP - set(tables))
        clear = [t for t in tables if t not in KEEP]
        admin_ids = [r[0] for r in conn.execute(
            "SELECT b.user_id FROM farm.business_users b JOIN iam.admin_users a ON a.user_id=b.linked_admin_user_id "
            "WHERE a.login_name=%s", (ADMIN_LOGIN,)).fetchall()]
        report["kept_admin_identity"] = [str(i) for i in admin_ids]
        # 系统任务身份与 admin 一样保护：不删、不匿名，保留其成员关系与权限。
        system_ids = [r[0] for r in conn.execute("SELECT DISTINCT actor_id FROM farm.runtime_task_actors").fetchall()]
        report["kept_system_task_identities"] = [str(i) for i in system_ids]
        # 用户指定保留的人（如公司负责人）：身份、成员关系、负责人登记、微信登录全部保留，名下测试业务记录照常清理。
        keep_rows = conn.execute("SELECT user_id, display_name FROM farm.business_users WHERE user_id = ANY(%s::uuid[])",
                                 (list(keep_users),)).fetchall()
        if len(keep_rows) != len(set(keep_users)):
            sys.exit("指定保留的人员不存在，已停止")
        report["kept_named_people"] = [f"{name}:{uid}" for uid, name in keep_rows]
        admin_ids = list(dict.fromkeys(admin_ids + system_ids + [r[0] for r in keep_rows]))
        admin_memberships = [r[0] for r in conn.execute(
            "SELECT membership_id FROM farm.company_memberships WHERE user_id=ANY(%s) "
            "UNION SELECT membership_id FROM farm.runtime_task_actors", (admin_ids,)).fetchall()]
        before = {t: conn.execute(f"SELECT count(*) FROM farm.{t}").fetchone()[0] for t in tables}
        graph = fks(conn)

        def protect(table):
            cols = {r[0] for r in conn.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped",
                (f"farm.{table}",)).fetchall()}
            clauses, params = [], []
            if table == "business_users":
                clauses.append("t.user_id = ANY(%s)")
                params.append(admin_ids)
            elif "user_id" in cols:
                clauses.append("t.user_id = ANY(%s)")
                params.append(admin_ids)
            if "membership_id" in cols:
                clauses.append("t.membership_id = ANY(%s)")
                params.append(admin_memberships)
            return clauses, params

        # 标记：被保留数据（或被已标记行）引用的 CLEAR 行必须留下；admin 自己的行也留下。其余整批删除。
        clear_set = {f"farm.{t}" for t in clear}
        for t in clear:
            conn.execute(f'CREATE TEMP TABLE "keep_{t}" (row_ctid tid PRIMARY KEY) ON COMMIT DROP')
            clauses, params = protect(t)
            if clauses:
                conn.execute(f'INSERT INTO "keep_{t}" SELECT t.ctid FROM farm.{t} t WHERE ' + " OR ".join(clauses)
                             + " ON CONFLICT DO NOTHING", params)
        grew, rounds = True, 0
        while grew and rounds < 100:
            grew, rounds = False, rounds + 1
            for child, cols, parent, pcols in graph:
                if parent not in clear_set:
                    continue
                pt = parent.split(".", 1)[1]
                cond = " AND ".join(f'r."{c}" = p."{x}"' for c, x in zip(cols, pcols))
                if child in clear_set:
                    ct = child.split(".", 1)[1]
                    source = f'{qualified(child)} r JOIN "keep_{ct}" k ON k.row_ctid = r.ctid'
                elif child.startswith("farm.") or child.startswith("iam.") or child.startswith("iot."):
                    source = f"{qualified(child)} r"
                else:
                    continue
                added = conn.execute(
                    f'INSERT INTO "keep_{pt}" SELECT p.ctid FROM farm.{pt} p WHERE EXISTS(SELECT 1 FROM {source} WHERE {cond}) '
                    f'ON CONFLICT DO NOTHING'
                ).rowcount
                if added:
                    grew = True
        for t in clear:
            count = conn.execute(f'DELETE FROM farm.{t} t WHERE t.ctid NOT IN (SELECT row_ctid FROM "keep_{t}")').rowcount
            if count:
                report["deleted"][t] = count

        # 仍被保留数据引用的人员：匿名、停用、清空手机号。
        has_phone = conn.execute(
            "SELECT count(*)=2 FROM pg_attribute WHERE attrelid='farm.business_users'::regclass "
            "AND attname IN ('phone','phone_verified_at') AND NOT attisdropped").fetchone()[0]
        phone_reset = ", phone=NULL, phone_verified_at=NULL" if has_phone else ""  # 手机号列随新版迁移才有
        report["anonymized_people"] = conn.execute(
            f"""UPDATE farm.business_users SET display_name='已清理人员', status='DISABLED'{phone_reset},
               version=version+1 WHERE NOT (user_id = ANY(%s))""", (admin_ids,)).rowcount
        after = {t: conn.execute(f"SELECT count(*) FROM farm.{t}").fetchone()[0] for t in tables}
        report["retained"] = {t: after[t] for t in clear if after[t]}
        report["kept_tables_unchanged"] = all(before[t] == after[t] for t in KEEP if t in before)
        report["rounds"] = rounds
        report["unknown_keep_tables"] = unknown_keep

        # 外键完整性：全库逐条核对，有孤儿行即回滚。
        orphans = {}
        for child, cols, parent, pcols in graph:
            if not (child.startswith("farm.") or parent.startswith("farm.")):
                continue
            notnull = " AND ".join(f'c."{x}" IS NOT NULL' for x in cols)
            cond = " AND ".join(f'p."{y}" = c."{x}"' for x, y in zip(cols, pcols))
            n = conn.execute(
                f"SELECT count(*) FROM {qualified(child)} c WHERE {notnull} AND NOT EXISTS(SELECT 1 FROM {qualified(parent)} p WHERE {cond})"
            ).fetchone()[0]
            if n:
                orphans[f"{child}({','.join(cols)})->{parent}"] = n
        report["orphans"] = orphans
        if orphans or not report["kept_tables_unchanged"]:
            conn.rollback()
            report["result"] = "ROLLED_BACK_INTEGRITY"
        elif execute:
            conn.commit()
            report["result"] = "COMMITTED"
        else:
            conn.rollback()
            report["result"] = "DRY_RUN_ROLLED_BACK"
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn-file", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--execute", action="store_true")
    parser.add_argument("--keep-user", action="append", default=[], help="额外保留的人员 user_id，可重复")
    args = parser.parse_args()
    report = run(Path(args.dsn_file).read_text().strip(), args.execute, tuple(args.keep_user))
    print(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True))
    sys.exit(0 if report["result"] in {"COMMITTED", "DRY_RUN_ROLLED_BACK"} else 2)


if __name__ == "__main__":
    main()
