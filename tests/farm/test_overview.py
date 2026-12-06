"""首页授权投影、缺失状态与分页不截断汇总的纯单元检查。"""

import sqlite3
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from pydantic import ValidationError

from huahai_iot_farm import overview as o
from huahai_iot_farm.permissions import OWNER_ONLY, PERMISSION_CODES, route_permission
from huahai_iot_farm.repository import PageRows


def test_new_actions_are_independent_and_list_boundaries_are_strict():
    assert {"members.responsibility_manage", "overview.configure"} <= PERMISSION_CODES
    assert "members.responsibility_manage" in OWNER_ONLY
    base = "/organizations/company"
    assert (
        route_permission(base + "/members/member/responsibilities", "PUT") == "members.responsibility_manage"
    )
    assert route_permission(base + "/responsibility-resources", "GET") == "members.responsibility_manage"
    assert route_permission(base + "/overview-settings", "PUT") == "overview.configure"
    assert route_permission(base + "/overview", "GET") is None
    assert route_permission(base + "/me/follows", "PUT") is None
    for values in [[], [41206, 41206], [99999], [True]]:
        with pytest.raises(ValidationError):
            o.OverviewSettings(client_command_id=uuid4(), expected_version=0, metric_codes=values)
    unit = uuid4()
    with pytest.raises(ValidationError):
        o.UnitList(client_command_id=uuid4(), expected_version=0, unit_ids=[unit, unit])
    assert o.DEFAULT_METRICS == [41206, 41201, 41202, 41207]
    assert all(isinstance(v["unit"], str) for v in o.metric_options())


def test_missing_reading_never_becomes_zero_or_normal_and_no_new_staleness_threshold():
    now = datetime(2026, 10, 16, tzinfo=UTC)
    old = o.reading_view(
        {
            "metric_code": 41206,
            "value_text": "0",
            "observed_at": "2026-01-01T00:00:00Z",
            "quality": "SUSPECT",
            "calibration_state": "UNVERIFIED",
        },
        now,
    )
    assert old["state"] == "AVAILABLE" and old["value_text"] == "0"
    assert old["quality"] == "SUSPECT" and old["calibration_state"] == "UNVERIFIED"
    assert old["freshness_seconds"] > 100000 and old["freshness_policy"] == "UNCONFIGURED"
    missing = o.reading_view({"metric_code": 41206, "value_text": None, "observed_at": None}, now)
    assert missing["state"] == "NO_DATA" and missing["value_text"] is None
    assert missing["observed_at"] is None and missing["freshness_seconds"] is None
    assert o.unavailable(today_count=0) == {"state": "FORBIDDEN", "today_count": None}


def fake_tx(monkeypatch, permissions, readings=()):
    org, user, membership, station, group, unit_a, unit_b = [uuid4() for _ in range(7)]
    units = [
        {
            "unit_id": uid,
            "station_id": station,
            "group_id": group,
            "name": str(i),
            "unit_type": "POND",
            "status": "ACTIVE",
        }
        for i, uid in enumerate([unit_a, unit_b])
    ]
    permission_set = set(permissions)

    def one(sql, params=()):
        if "member_responsibilities" in sql:
            return {"unit_ids": [unit_a]}
        if "member_follows" in sql:
            return {"unit_ids": [unit_b]}
        if "overview_iot" in sql:
            return {"facts": {"readings": [{**r, "unit_id": unit_a} for r in readings], "alerts": []}}
        raise AssertionError(sql)

    tx = SimpleNamespace(
        org=org,
        actor=user,
        permissions=lambda: permission_set,
        membership=lambda: {"membership_id": membership, "scope_mode": "ALL_COMPANY", "is_reviewer": False},
        one=one,
        page=lambda *args, **kwargs: PageRows(units[:1], "next-real-page", True),
        all=lambda *args, **kwargs: [],
        scope_sql=lambda *args: ("TRUE", []),
        connection=SimpleNamespace(transaction=lambda: nullcontext()),
    )
    monkeypatch.setattr(
        o, "visible_units", lambda tx, **_options: units if permission_set & o.UNIT_READ_PERMISSIONS else []
    )
    monkeypatch.setattr(o, "settings", lambda tx: {"metric_codes": [41206]})
    monkeypatch.setattr(
        o,
        "_production",
        lambda *args: {
            str(unit_a): {"active_cycle_count": 1, "today_event_count": 2, "today_feed_kg": 3},
            str(unit_b): {"active_cycle_count": 1, "today_event_count": 4, "today_feed_kg": 5},
        },
    )
    monkeypatch.setattr(o, "_event_count", lambda *args: 5)
    monkeypatch.setattr(
        o, "_photos", lambda *args: ({}, {"state": "AVAILABLE", "today_count": 13, "unarchived_count": 2})
    )
    monkeypatch.setattr(o, "_inventory", lambda *args: o.unavailable(quantity_kg=None))
    monkeypatch.setattr(o, "_review", lambda *args: o.unavailable(pending_count=None, discrepancy_count=None))
    return tx, unit_a, unit_b


def test_page_size_does_not_truncate_authorized_aggregates_and_same_metric_probes_stay_separate(monkeypatch):
    reading = {
        "metric_code": 41206,
        "point_id": "p1",
        "gateway_id": "g",
        "channel_id": "c1",
        "observed_at": "2026-10-16T00:00:00Z",
        "value_text": "4.2",
    }
    tx, _, _ = fake_tx(
        monkeypatch,
        {"production.read", "iot.telemetry.read"},
        [reading, {**reading, "point_id": "p2", "channel_id": "c2", "value_text": "7.1"}],
    )
    response = o.read(tx, iot_enabled=True)
    assert (
        response["coverage"]["selected_unit_count"] == 2 and response["coverage"]["returned_unit_count"] == 1
    )
    assert response["units"]["next_cursor"] == "next-real-page" and response["units"]["has_more"]
    assert response["modules"]["production"]["today_feed_kg"] == 8
    assert response["modules"]["production"]["today_event_count"] == 5
    values = response["units"]["items"][0]["telemetry"]["items"]
    assert [v["value_text"] for v in values] == ["4.2", "7.1"], "no averaging of separate probes"
    assert response["modules"]["alerts"]["state"] == "FORBIDDEN"
    assert response["modules"]["alerts"]["total"] is None


def test_photo_only_company_overview_keeps_company_photo_scope_and_hides_production(monkeypatch):
    tx, _, _ = fake_tx(monkeypatch, {"photos.read"})
    tx.page = lambda *args, **kwargs: PageRows([], None, False)
    response = o.read(tx)
    assert response["coverage"]["authorized_unit_count"] == 0
    assert response["modules"]["photos"]["today_count"] == 13
    assert response["modules"]["production"]["today_feed_kg"] is None
    assert response["modules"]["telemetry"]["state"] == "FORBIDDEN"
    assert response["units"]["items"] == []


@pytest.mark.parametrize("reviewer", [False, True])
def test_discrepancy_count_explicitly_labels_own_or_authorized_records(reviewer):
    # 第三期起不再有指定复核负责人：有“每日确认”（records.review）就看授权范围内的全部记录
    permissions = {"production.read", "records.review"} if reviewer else {"production.read"}
    tx = SimpleNamespace(
        org=uuid4(),
        actor=uuid4(),
        visible_record_sql=lambda *_: ("TRUE", []),
        membership=lambda: {"is_reviewer": False},
        permissions=lambda: permissions,
        one=lambda *_: {"n": 0},
    )
    result = o._review(tx, permissions, [uuid4()], False, [])
    assert result["visibility_scope"] == ("AUTHORIZED_RECORDS" if reviewer else "OWN_RECORDS")
    assert result["discrepancy_count"] == 0
    assert result["pending_count"] == (0 if reviewer else None)


def formal_alert_tx(monkeypatch, permissions=("iot.alerts.read",)):
    tx, a, b = fake_tx(monkeypatch, permissions)
    units = o.visible_units(tx)
    tx.resource = lambda *_: {}
    tx.page = lambda _sql, params, **_kwargs: PageRows(
        [u for u in units if u["unit_id"] in params[1]][:1], "next-real-page", len(params[1]) > 1
    )
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE alerts(alert_id TEXT,organization_id TEXT,unit_id TEXT,station_id TEXT,"
        "metric_code INTEGER,kind TEXT,severity TEXT,condition TEXT,handling TEXT,threshold_text TEXT,"
        "last_value TEXT,opened_at TEXT)"
    )
    queries = []

    def all_rows(sql, params=()):
        if "FROM farm.alerts" not in sql:
            return []
        queries.append((sql, params))
        org, ids = params
        query = sql.replace("farm.alerts", "alerts").replace(
            "unit_id=ANY(%s::uuid[])", "unit_id IN (" + ",".join("?" for _ in ids) + ")"
        ).replace("%s", "?")
        return [dict(row) for row in db.execute(query, [str(org), *map(str, ids)])]

    def add(uid, *, condition="ACTIVE", org=None, severity="WARNING", kind="WATER"):
        event = uuid4()
        db.execute(
            "INSERT INTO alerts VALUES(?,?,?,?,41206,?,?,?,'NONE',?,?,?)",
            (str(event), str(org or tx.org), str(uid), str(units[0]["station_id"]), kind, severity, condition,
             "低于 4 mg/L", "3.2", "2026-10-27T00:00:00Z"),
        )
        return event

    tx.all = all_rows
    return tx, a, b, db, add, queries


@pytest.mark.parametrize("iot_enabled", [False, True])
def test_formal_active_alerts_match_pond_cards_without_legacy_adapter(monkeypatch, iot_enabled):
    tx, a, b, db, add, queries = formal_alert_tx(monkeypatch)
    try:
        add(a)
        add(a, severity="CRITICAL")
        add(b)
        add(a, condition="RECOVERED")
        add(a, condition="CLOSED")
        add(b, kind="DEVICE")
        add(a, org=uuid4())
        add(uuid4())
        value = o.read(tx, iot_enabled=iot_enabled)
        assert value["modules"]["alerts"]["state"] == "AVAILABLE"
        assert value["modules"]["alerts"]["total"] == 4
        assert value["units"]["items"][0]["alerts"] == {"state": "AVAILABLE", "total": 2}
        assert value["modules"]["alerts"]["items"][0]["severity"] == "CRITICAL"
        assert all(row["status"] == "ACTIVE" for row in value["modules"]["alerts"]["items"])
        assert len(queries) == 2
    finally:
        db.close()


def test_overview_reads_v2(monkeypatch):
    """总览只读新预警表 farm.alerts：只数进行中的，设备预警也算；字段保持旧形状并带上新字段。"""
    tx, a, b, db, add, queries = formal_alert_tx(monkeypatch)
    try:
        add(a, severity="CRITICAL")
        add(b, kind="DEVICE")
        add(a, condition="RECOVERED")
        value = o.read(tx)
        assert value["modules"]["alerts"]["total"] == 2
        assert queries and all("pond_alert_events" not in sql for sql, _ in queries)
        top, device = value["modules"]["alerts"]["items"]
        assert top["severity"] == "CRITICAL" and top["status"] == "ACTIVE" and top["alert_type"] == "WATER"
        assert top["handling"] == "NONE" and top["message"] == "低于 4 mg/L" and top["last_value"] == "3.2"
        assert "严重预警" in top["title"] and top["unit_ids"] == [top["unit_id"]]
        assert device["alert_type"] == "DEVICE" and device["title"] == "设备离线"
        assert value["modules"]["alerts"]["evaluator"]["state"] == "NOT_STARTED"  # 没有心跳记录 = 评价器未启动
    finally:
        db.close()


def test_formal_alert_totals_cover_all_selected_units_not_summary_or_page_limit(monkeypatch):
    tx, a, b, db, add, queries = formal_alert_tx(monkeypatch)
    try:
        for _ in range(223):
            add(a)
        for _ in range(17):
            add(b)
        all_units = o.read(tx)
        assert all_units["modules"]["alerts"]["total"] == 240
        assert len(all_units["modules"]["alerts"]["items"]) == 5
        assert all_units["units"]["has_more"] and len(all_units["units"]["items"]) == 1
        assert all_units["units"]["items"][0]["alerts"]["total"] == 223
        assert o.read(tx, scope="RESPONSIBLE")["modules"]["alerts"]["total"] == 223
        followed = o.read(tx, scope="FOLLOWING")
        assert followed["modules"]["alerts"]["total"] == 17
        assert followed["units"]["items"][0]["unit_id"] == b
        assert o.read(tx, unit_id=a)["modules"]["alerts"]["total"] == 223
        assert o.read(tx, group_id=uuid4())["modules"]["alerts"]["total"] == 0
        assert all(set(map(str, params[1])) <= {str(a), str(b)} for _, params in queries)
    finally:
        db.close()


def test_formal_alert_read_requires_its_function_permission(monkeypatch):
    tx, a, _, db, add, queries = formal_alert_tx(monkeypatch, {"iot.telemetry.read"})
    try:
        add(a)
        value = o.read(tx, iot_enabled=True)
        assert value["modules"]["alerts"]["state"] == "FORBIDDEN"
        assert value["modules"]["alerts"]["total"] is None
        assert value["modules"]["alerts"]["items"] == []
        assert value["units"]["items"][0]["alerts"]["total"] is None
        assert not queries
    finally:
        db.close()


def test_failed_formal_alert_read_is_unknown_and_does_not_erase_other_modules(monkeypatch):
    tx, _, _, db, _, _ = formal_alert_tx(monkeypatch, {"production.read", "iot.alerts.read"})
    original = tx.all

    def broken(sql, params=()):
        if "FROM farm.alerts" in sql:
            raise psycopg.DatabaseError("合成读取失败")
        return original(sql, params)

    tx.all = broken
    try:
        value = o.read(tx)
        assert value["modules"]["alerts"]["state"] == "ERROR"
        assert value["modules"]["alerts"]["total"] is None
        assert value["units"]["items"][0]["alerts"]["total"] is None
        assert value["modules"]["production"]["today_feed_kg"] == 8
        assert value["modules"]["inventory"]["state"] == "FORBIDDEN"
    finally:
        db.close()


def test_readings_get_gateway_and_point_labels_with_name_fallback_order():
    gateway, other, asset, physical = str(uuid4()), str(uuid4()), "asset-1", str(uuid4())
    template_uuid = str(uuid4())
    devices = [
        {"asset_id": asset, "template": {"template_id": template_uuid}},  # 配置里没有型号名，UUID 型 id
        {"asset_id": "asset-2", "template": {"template_id": "RS-PHEC5", "model_name": "RS-PHEC5"}},
    ]

    def tx_with(physical_name, catalog_name):
        def all_(sql, params=()):
            if "collection_gateway_evidence" in sql:
                return [
                    {"gateway_id": gateway, "e": {"name": "2号盒子", "config": {"devices": devices}}},
                    {"gateway_id": other, "e": {"name": "3号盒子", "config": {"devices": devices}}},
                ]
            if "sensor_template_model_names" in sql:
                return [{"template_id": template_uuid, "model_name": catalog_name}] if catalog_name else []
            return [{"physical_asset_id": physical, "name": physical_name}]

        return SimpleNamespace(org=uuid4(), all=all_, connection=SimpleNamespace(transaction=lambda: nullcontext()))

    def reading(**extra):
        return {
            "unit_id": "u1",
            "gateway_id": gateway,
            "asset_id": asset,
            "modbus_address": 20,
            "collection_provenance": {"physical_asset_id": physical},
            **extra,
        }

    # 目录查名并整理（去“使用说明书”和结尾“(1)”）；同塘只有一个盒子 -> 不加盒子前缀
    [item] = o.label_readings(tx_with(physical, "小型超声波一体式气象站使用说明书（485型）(1)"), [reading()])
    assert item["gateway_name"] == "2号盒子"
    assert item["point_name"] == "小型超声波一体式气象站（485型） · 地址20"
    # 目录也查不到：UUID 型 template_id 不给人看，退到“探头 · 地址N”；用户起的名最优先
    [bare] = o.label_readings(tx_with(physical, None), [reading()])
    assert bare["point_name"] == "探头 · 地址20"
    [named] = o.label_readings(tx_with("溶氧探头A", None), [reading()])
    assert named["point_name"] == "溶氧探头A"
    # 同一口塘的读数来自两个盒子：前缀盒子名；gateway_name 始终单独给
    a, b = o.label_readings(tx_with(physical, "溶氧仪"), [reading(), reading(gateway_id=other)])
    assert (a["point_name"], b["point_name"]) == ("2号盒子 · 溶氧仪 · 地址20", "3号盒子 · 溶氧仪 · 地址20")
    assert (a["gateway_name"], b["gateway_name"]) == ("2号盒子", "3号盒子")
    c, d = o.label_readings(tx_with(physical, "溶氧仪"), [reading(), reading(gateway_id=None, modbus_address=1)])
    assert c["point_name"] == "溶氧仪 · 地址20"  # 没有盒子的读数不算第二个盒子，不加前缀
    [plain] = o.label_readings(tx_with(physical, None), [reading(gateway_id="not-a-uuid")])
    assert "point_name" not in plain  # 无法解析的盒子不写字段，小程序走原回退


def test_label_failure_never_breaks_overview_readings(monkeypatch):
    # 配置里 template 不是 dict：标签步骤失败，/overview 读数仍原样返回
    gateway = str(uuid4())

    def all_(sql, params=()):
        return [{"gateway_id": gateway, "e": {"name": "盒", "config": {"devices": [{"asset_id": "a", "template": "坏"}]}}}]

    broken = SimpleNamespace(org=uuid4(), all=all_, connection=SimpleNamespace(transaction=lambda: nullcontext()))
    readings = [{"unit_id": "u", "gateway_id": gateway, "asset_id": "a", "metric_code": 41206}]
    assert o.label_readings(broken, readings) == readings and "point_name" not in readings[0]
    full = [{**readings[0], "point_id": "p1", "channel_id": "c1", "observed_at": "2026-10-16T00:00:00Z", "value_text": "4"}]
    tx, _, _ = fake_tx(monkeypatch, {"production.read", "iot.telemetry.read"}, full)
    monkeypatch.setattr(o, "_label_readings", lambda *a: 1 / 0)
    items = o.read(tx, iot_enabled=True)["units"]["items"][0]["telemetry"]["items"]
    assert items[0]["metric_code"] == 41206 and items[0]["gateway_id"] == gateway


def test_overview_gives_soil_metrics_to_fields_and_keeps_ponds(monkeypatch):
    """二期 Task 3：地块卡片固定土壤四项、不带塘口预警；塘口卡片和只有塘时的查询不变。"""
    tx, pond, field = fake_tx(monkeypatch, {"iot.telemetry.read", "iot.alerts.read"})
    units = o.visible_units(tx)
    units[1]["unit_type"] = "FIELD"
    monkeypatch.setattr(o, "settings", lambda tx: {"metric_codes": list(o.DEFAULT_METRICS)})
    tx.page = lambda _sql, params, **_kw: PageRows(
        [u for u in units if u["unit_id"] in params[1]], None, False
    )
    tx.resource = lambda *_: {}
    stored = [
        {"unit_id": field, "metric_code": 41302, "value_text": "24.6"},
        {"unit_id": field, "metric_code": 41206, "value_text": "9.9"},  # 地块上不该出现的水质项
        {"unit_id": pond, "metric_code": 41206, "value_text": "6.5"},
        {"unit_id": pond, "metric_code": 41301, "value_text": "1.1"},  # 塘上不该出现的土壤项
    ]
    calls = []

    def one(sql, params=()):
        if "overview_iot" in sql:
            calls.append(params)
            ids, _, codes = params
            return {"facts": {"readings": [
                {"point_id": f"p{i}", "channel_id": f"c{i}", "observed_at": "2026-12-05T00:00:00Z", **r}
                for i, r in enumerate(stored) if r["unit_id"] in ids and r["metric_code"] in codes
            ], "alerts": []}}
        return {"unit_ids": []}

    tx.one = one
    result = o.read(tx, iot_enabled=True, now=datetime(2026, 12, 5, 1, tzinfo=UTC))
    by = {u["unit_type"]: u for u in result["units"]["items"]}
    assert [i["metric_code"] for i in by["POND"]["telemetry"]["items"]] == [41206, 41201, 41202, 41207]
    assert [i["metric_code"] for i in by["FIELD"]["telemetry"]["items"]] == [41302, 41301, 41303, 41304]
    assert [i["value_text"] for i in by["POND"]["telemetry"]["items"]][0] == "6.5"
    assert [i["value_text"] for i in by["FIELD"]["telemetry"]["items"]][0] == "24.6"
    assert result["field_metric_codes"] == [41302, 41301, 41303, 41304]
    assert by["POND"]["alerts"] == {"state": "AVAILABLE", "total": 0}
    assert "alerts" not in by["FIELD"]
    assert len(calls) == 2 and all(len(codes) <= 12 for _, _, codes in calls)
    # 只有塘时：只查一次，参数和改动前一样
    calls.clear()
    pond_only = o.read(tx, unit_id=pond, iot_enabled=True, now=datetime(2026, 12, 5, 1, tzinfo=UTC))
    assert calls == [([pond], [], [41206, 41201, 41202, 41207])]
    assert [i["metric_code"] for i in pond_only["units"]["items"][0]["telemetry"]["items"]] == [
        41206, 41201, 41202, 41207]



def _field_overview(monkeypatch):
    """一口塘 + 一块地块的首页；fail["on"] 给了单元编号时，查到这个单元的 overview_iot 抛数据库错误。"""
    tx, pond, field = fake_tx(monkeypatch, {"iot.telemetry.read"})
    units = o.visible_units(tx)
    units[1]["unit_type"] = "FIELD"
    tx.page = lambda _sql, params, **_kw: PageRows(
        [u for u in units if u["unit_id"] in params[1]], None, False
    )
    tx.resource = lambda *_: {}
    calls, savepoints, fail = [], [], {"on": None}
    tx.connection = SimpleNamespace(transaction=lambda: savepoints.append(1) or nullcontext())

    def one(sql, params=()):
        if "overview_iot" not in sql:
            return {"unit_ids": []}
        ids = [str(u) for u in params[0]]
        calls.append(ids)
        if fail["on"] in ids:
            raise psycopg.errors.RaiseException("boom")
        rows = [
            {"unit_id": u, "metric_code": 41302 if u == str(field) else 41206, "value_text": "1.0",
             "point_id": f"p-{u}", "channel_id": "c", "observed_at": "2026-12-05T00:00:00Z"}
            for u in ids
        ]
        return {"facts": {"readings": rows, "alerts": []}}

    tx.one = one
    return tx, str(pond), str(field), calls, savepoints, fail


NOW = datetime(2026, 12, 5, 1, tzinfo=UTC)


def test_overview_skips_empty_pond_query_when_only_fields_are_selected(monkeypatch):
    tx, _pond, field, calls, _, _ = _field_overview(monkeypatch)
    result = o.read(tx, unit_id=field, iot_enabled=True, now=NOW)
    assert calls == [[field]]
    assert result["modules"]["telemetry"]["state"] == "AVAILABLE"


def test_field_query_error_does_not_turn_pond_readings_into_error(monkeypatch):
    """塘口和地块各用一个保存点：地块那一查出错，塘口读数照常（和没有地块时一样）；只选地块时才是 ERROR。"""
    tx, pond, field, _calls, savepoints, fail = _field_overview(monkeypatch)
    fail["on"] = field
    result = o.read(tx, iot_enabled=True, now=NOW)
    assert result["modules"]["telemetry"]["state"] == "AVAILABLE" and len(savepoints) == 2
    by = {u["unit_type"]: u for u in result["units"]["items"]}
    assert by["POND"]["telemetry"]["items"][0]["value_text"] == "1.0"
    assert o.read(tx, unit_id=field, iot_enabled=True, now=NOW)["modules"]["telemetry"]["state"] == "ERROR"
    # 塘口那一查出错：照旧整张读数卡为 ERROR
    fail["on"] = pond
    assert o.read(tx, iot_enabled=True, now=NOW)["modules"]["telemetry"]["state"] == "ERROR"
