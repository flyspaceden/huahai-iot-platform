"""读旧预警的地方改读新预警：大屏列表/详情/严重预警、报告期间预警清单（真实 PostgreSQL）。"""

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from test_alert_cases_postgres import NOW, add_log, make_alert, owner
from test_farm_postgres import I, clients, database, unit  # noqa: F401

from huahai_iot_admin import screen_ponds
from huahai_iot_farm import alert_presentation, alert_view, quality_report_facts
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.repository import PostgresFarmRepository

ADMIN = LOCAL_PROFILES["admin"]


def read(database, fn):  # noqa: F811
    return PostgresFarmRepository(database).run(UUID(str(ADMIN)), UUID(I["organization_id"]), fn)


def test_screen_alert_list_reads_v2(database, clients):  # noqa: F811
    u = unit(clients)
    other = unit(clients)
    warn = make_alert(u, metric=41206, severity="WARNING")
    crit = make_alert(u, metric=41201, severity="CRITICAL")
    device = make_alert(
        u, kind="DEVICE", gateway_id=uuid4(), severity="WARNING", threshold="超过 30 分钟没有数据"
    )
    ended = make_alert(u, metric=41202, condition="RECOVERED", recovered_at=NOW)
    elsewhere = make_alert(other, metric=41206, severity="CRITICAL")

    def page(tx):
        return alert_presentation.present(tx, alert_view.center(tx, unit_id=u, status="ACTIVE"))

    result = read(database, page)
    ids = [str(row["alert_id"]) for row in result["items"]]
    assert set(ids) == {warn, crit, device} and ended not in ids and elsewhere not in ids
    assert ids[0] == crit  # 严重优先
    top = result["items"][0]
    assert top["title"].endswith("严重预警") and top["type_label"] == "水质预警" and top["unit"]
    assert top["location_label"] and top["test_only"] is False and top["status"] == "ACTIVE"
    assert next(r for r in result["items"] if str(r["alert_id"]) == device)["title"] == "设备离线"
    assert result["health"]["evaluation_state"] in {"RUNNING", "NOT_STARTED"} and result["has_more"] is False

    # 大屏塘页用的 _alert_page：校验范围、过滤字段后仍能通过
    def screen(tx):
        station = tx.one("SELECT station_id FROM farm.production_units WHERE unit_id=%s", (u,))["station_id"]
        return screen_ponds._alert_page(tx, unit_id=u, station_id=station)

    page_value = read(database, screen)
    assert {str(r["alert_id"]) for r in page_value["items"]} == {warn, crit, device}
    assert all(r["kind"] in {"WATER", "DEVICE"} for r in page_value["items"])
    # 大屏行带塘名、位置标签和与管理端列表同一取值集合的处理状态，不带处理人与备注
    by_id = {str(r["alert_id"]): r for r in page_value["items"]}
    assert by_id[warn]["display_state"] == "OPEN" and by_id[device]["display_state"] == "OPEN"
    assert by_id[warn]["pond_name"] and by_id[warn]["location_label"]
    assert not {"claimed_by_name", "handled_by_name", "note"} & set(by_id[warn])

    # 严重预警（排除当前塘）
    def critical_only(tx):
        return alert_view.center(tx, severity="CRITICAL", exclude_unit_id=u)["items"]

    criticals = read(database, critical_only)
    assert elsewhere in {str(r["alert_id"]) for r in criticals} and crit not in {
        str(r["alert_id"]) for r in criticals
    }


def test_quality_report_lists_period_alerts_from_database(database, clients):  # noqa: F811
    u = unit(clients)
    inside = make_alert(
        u,
        metric=41206,
        severity="CRITICAL",
        condition="RECOVERED",
        handling="HANDLED",
        opened_ago=timedelta(hours=3),
        recovered_at=NOW - timedelta(hours=2),
        peak="2.5",
    )
    with owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (I["organization_id"],))
        c.execute(
            "UPDATE farm.alerts SET handled_by=%s,handled_at=%s WHERE alert_id=%s",
            (ADMIN, NOW - timedelta(hours=2, minutes=30), inside),
        )
        c.execute(
            "INSERT INTO farm.alert_logs(organization_id,alert_id,at,kind,actor_id,measures,note) "
            "VALUES(%s,%s,%s,'HANDLED',%s,%s,'已开增氧机')",
            (
                I["organization_id"],
                inside,
                NOW - timedelta(hours=2, minutes=30),
                ADMIN,
                ["AERATOR_ON", "STOP_FEED"],
            ),
        )
    before = make_alert(
        u,
        metric=41201,
        condition="RECOVERED",
        opened_ago=timedelta(days=40),
        recovered_at=NOW - timedelta(days=39),
    )
    closed = make_alert(u, metric=41202, condition="CLOSED", opened_ago=timedelta(hours=5))
    add_log(closed, "RULE_CHANGED", at=NOW - timedelta(hours=4), note="因修改提醒设置关闭")
    still = make_alert(u, metric=41207, opened_ago=timedelta(hours=1))
    unbounded = [(NOW - timedelta(days=400), NOW + timedelta(days=1))]

    def facts(tx):
        return quality_report_facts.period_alerts(tx, [u], NOW - timedelta(days=1), NOW, {str(u): unbounded})

    rows = {str(r["event_id"]): r for r in read(database, facts)}
    assert set(rows) == {inside, closed, still} and before not in rows
    done = rows[inside]
    assert done["measures"] == ["AERATOR_ON", "STOP_FEED"] and done["handle_note"] == "已开增氧机"
    assert done["handled_by_name"] and done["peak_value"] == "2.5" and done["end_kind"] == "RECOVERED"
    assert done["threshold_text"] == "低于 4 mg/L" and done["metric_name"]
    assert rows[closed]["end_kind"] == "CLOSED" and datetime.fromisoformat(
        rows[closed]["recovered_at"]
    ) == NOW - timedelta(hours=4)
    assert rows[still]["end_kind"] is None and rows[still]["status"] == "ACTIVE"


def test_measure_label_table_matches_the_measure_enum():
    from typing import get_args

    from huahai_iot_farm.models import MEASURE_LABELS, AlertMeasure, measure_labels

    assert set(MEASURE_LABELS) == set(get_args(AlertMeasure))
    assert measure_labels(["AERATOR_ON", "WHATEVER"]) == ["开增氧机", "其他"]


OLD_ALERT_TABLES = [
    "pond_species_alerts",
    "pond_species_alert_versions",
    "pond_alert_settings",
    "pond_alert_setting_audits",
    "pond_alert_events",
    "pond_source_stage_versions",
    "pond_source_stage_changes",
]


def _old_counts():
    with owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (I["organization_id"],))
        return {
            t: c.execute(f"SELECT count(*) FROM farm.{t}").fetchone()[0]
            for t in OLD_ALERT_TABLES
            if c.execute("SELECT to_regclass(%s)", (f"farm.{t}",)).fetchone()[0]
        }


def test_production_records_do_not_write_frozen_old_alert_tables(clients):  # noqa: F811
    """放养/补苗/结束轮次不再同步旧鱼种保护、旧塘规则与旧事件（也就不会触发旧的报告失效）。"""
    from test_farm_postgres import event as production_event
    from test_farm_postgres import stock

    before = _old_counts()
    assert before  # 至少有几张旧表可核对
    first, _ = stock(clients)
    production_event(clients, "SUPPLEMENT", first["cycle_id"], count="10", batch_id=first["batch_id"])
    production_event(clients, "CLOSE_CYCLE", first["cycle_id"])
    assert _old_counts() == before


def test_period_list_includes_alert_opened_before_period_and_recovered_inside(database, clients):  # noqa: F811
    u = unit(clients)
    spanning = make_alert(
        u,
        metric=41206,
        condition="RECOVERED",
        opened_ago=timedelta(days=5),
        recovered_at=NOW - timedelta(hours=1),
    )
    ended_before = make_alert(
        u,
        metric=41201,
        condition="RECOVERED",
        opened_ago=timedelta(days=5),
        recovered_at=NOW - timedelta(days=2),
    )
    unbounded = [(NOW - timedelta(days=400), NOW + timedelta(days=1))]

    def facts(tx):
        return quality_report_facts.period_alerts(tx, [u], NOW - timedelta(hours=6), NOW, {str(u): unbounded})

    ids = {str(r["event_id"]) for r in read(database, facts)}
    assert spanning in ids and ended_before not in ids
