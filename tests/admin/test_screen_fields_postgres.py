"""公司大屏的地块画面（第 5 期 Task 1）：目录放进地块、地块快照、权限范围、塘口专用接口对地块仍 404
（2026-12-19 起历史来源 / 历史趋势 / 气象走势对地块放行，见下方断言）。

真实电脑登录（大屏幕账号 / 只看大屏的人）走 /screens/{slug}/ponds…，连本机任务专用测试库。
只测主流程与权限安全；数据都是随机假值。"""

import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot_admin import screen_ponds

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))

from field_scene import make_field, soil_probe  # noqa: E402
from people_scene import command, data, new_phone, owner, scene, standard_people  # noqa: E402,F401
from soil_lab_scene import R, soil_lab  # noqa: E402
from test_screen_accounts_postgres import (  # noqa: E402,F401
    ADMIN,
    admin_app,
    computer,
    create,
    login,
    new_login,
    publish_revision,
    sms_computer,
)
from test_soil_entries_postgres import change  # noqa: E402
from weather_scene import weather_metrics, weather_rows, weather_station  # noqa: E402,F401

# 改动前的塘口快照顶层键（选塘口时结构一个字不变）
POND_SNAPSHOT_KEYS = {
    "viewer_id", "organization_id", "station_id", "revision_id", "membership_version", "scope_checked_at",
    "data_truth", "source_type", "test_only", "synthetic_observations_allowed", "truth_label",
    "scope_fingerprint", "unit_id", "unit", "retrieved_at", "observations", "channels", "history_channels",
    "legacy_observations", "legacy_alerts", "inspections", "advice", "aeration_advice", "water_analysis",
    "devices", "metrics", "alerts", "alert_page", "module_status", "module_messages", "summary",
    "unassigned_policy", "read_only", "station", "screen", "revision", "config",
}


# 时间类和指纹字段：两次读取本来就不同，比较塘口快照时去掉
VOLATILE = {"scope_fingerprint", "scope_checked_at", "retrieved_at", "as_of", "last_evaluated_at"}


def _stable(value):
    if isinstance(value, dict):
        return {k: _stable(v) for k, v in value.items() if k not in VOLATILE}
    if isinstance(value, list):
        return [_stable(v) for v in value]
    return value


def _context_before_phase5(tx, user, station, revision_id, unit_id=None, unit_types=("POND",)):
    """改前（89e0379）的 screen_ponds._context 原样抄录：只查塘口、指纹只按塘口算（unit_types 忽略）。"""
    from huahai_iot_admin.screen_ponds import digest, fail, point_profiles

    member, permissions = tx.membership(), tx.permissions()
    scope, params = tx.scope_sql("unit", "u")
    rows = tx.all(
        "SELECT u.unit_id,u.station_id,u.code,u.name,u.unit_type,u.status,u.area_value,u.area_unit "
        "FROM farm.production_units u JOIN iot.stations s USING(organization_id,station_id) "
        f"WHERE u.organization_id=%s AND u.station_id=%s AND ({scope}) "
        "AND u.unit_type='POND' AND s.status='ACTIVE' "
        "ORDER BY u.code,u.unit_id LIMIT 10001",
        [tx.org, station.station_id, *params],
    )
    chosen = None
    if unit_id is not None:
        chosen = next((row for row in rows if str(row["unit_id"]) == str(unit_id)), None)
        if chosen is None:
            fail()
        current = tx.resource("unit", unit_id)
        if str(current["station_id"]) != str(station.station_id):
            fail()
        chosen = {**chosen, "organization_id": str(station.organization_id)}
    data_truth = str(getattr(station, "data_truth", "UNKNOWN"))
    source_type = str(getattr(station, "source_type", "UNKNOWN"))
    test_only = data_truth == "TEST_ONLY"
    synthetic = test_only and source_type == "TEST_GENERATOR"
    scope = {
        "viewer_id": str(user.user_id),
        "organization_id": str(station.organization_id),
        "station_id": str(station.station_id),
        "revision_id": str(revision_id),
        "membership_version": member["version"],
        "scope_checked_at": point_profiles._database_now(tx),
        "data_truth": data_truth,
        "source_type": source_type,
        "test_only": test_only,
        "synthetic_observations_allowed": synthetic,
        "truth_label": "本地合成数据，不代表现场测量"
        if synthetic
        else getattr(station, "truth_label", "数据来源待核实"),
        "scope_fingerprint": digest([
            str(user.user_id), str(tx.org), str(station.station_id), str(revision_id),
            member["membership_id"], member["version"], sorted(permissions), rows, data_truth, source_type,
        ]),
    }
    return scope, rows, chosen, permissions


def screen_pc(s, admin_app):  # noqa: F811
    """东平基地的大屏幕账号（不是人），已登录的电脑。"""
    login_name = new_login()
    data(create(s.client("超管"), s, login_name, {"mode": "STATIONS", "station_ids": [s.ids.east]}), 201)
    pc = computer(admin_app)
    assert login(pc, login_name) == 200
    return pc


def ponds(pc, s):
    response = pc.get(ADMIN + f"/screens/{s.ids.east}/ponds")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def snap(pc, s, unit, slug=None):
    return pc.get(ADMIN + f"/screens/{slug or s.ids.east}/ponds/{unit}/snapshot",
                  params={"include_history": "false"})  # 本机库没有历史索引


def test_screen_account_catalog_and_field_snapshot(scene, admin_app):  # noqa: F811
    s = scene
    standard_people(s)
    publish_revision(s.ids.east, s.ids.west)
    pond = s.ids.units["east"][0]
    with screen_pc(s, admin_app) as pc:
        before = data(snap(pc, s, pond))
        assert set(before) == POND_SNAPSHOT_KEYS
        empty = make_field(s, name="龙眼一区")
        field = make_field(s, name="荔枝一区", crop="lychee")
        other_base = make_field(s, name="西平地块", station=s.ids.west)

        catalog = ponds(pc, s)
        items = catalog["items"]
        assert [i["unit_type"] for i in items] == ["POND"] * len(s.ids.units["east"]) + ["FIELD", "FIELD"]
        assert {i["unit_id"] for i in items if i["unit_type"] == "FIELD"} == {empty, field}

        # 选塘口：结构不变；指纹与目录一致（目录里多了地块，指纹跟着变）
        after = data(snap(pc, s, pond))
        assert set(after) == POND_SNAPSHOT_KEYS
        assert after["scope_fingerprint"] == catalog["scope_fingerprint"] != before["scope_fingerprint"]
        assert after["unit"]["unit_id"] == pond and after["unit"]["unit_type"] == "POND"
        # 同一份数据下，用改前的 _context 再读一次：去掉指纹和时间类字段后完全相等
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(screen_ponds, "_context", _context_before_phase5)
            old = data(snap(pc, s, pond))
        assert _stable(after) == _stable(old)

        # 空地块：三块各自无数据，不报错
        got = data(snap(pc, s, empty))
        assert got["unit_type"] == "FIELD" and got["unit_id"] == empty and got["crop"] is None
        assert got["scope_fingerprint"] == catalog["scope_fingerprint"]
        assert got["nutrients"] == {"available": False, "items": []}
        weather = got["weather"]
        assert weather == {"configured": False, "station_name": weather["station_name"], "items": []}
        assert [r["code"] for r in got["readings"]] == [41301, 41302, 41303, 41304]
        assert all(r["state"] == "NO_DATA" and r["value_text"] is None for r in got["readings"])
        assert got["alerts"]["items"] == [] and got["alerts"]["module_status"] == "OK"

        # 有探头、化验、气象站的地块
        soil_probe(SimpleNamespace(station=s.ids.east, admin=s.ids.platform_admin, org=str(s.ids.org)),
                   field, {41301: "22.4", 41304: "5.8"})
        doc = soil_lab(s, field, sample_date="2026-11-05", results=[R("碱解氮", "96"), R("有效磷", "18.5")])
        weather_station(s)
        got = data(snap(pc, s, field))
        assert got["unit_type"] == "FIELD" and got["crop"]["name"] == "荔枝" and got["name"] == "荔枝一区"
        readings = {r["code"]: r for r in got["readings"]}
        assert [r["code"] for r in got["readings"]] == [41301, 41302, 41303, 41304]
        assert (readings[41301]["value_text"], readings[41301]["state"]) == ("22.4", "AVAILABLE")
        assert readings[41301]["observed_at"].endswith("+08:00") and readings[41304]["unit"] is None
        assert readings[41302]["state"] == "NO_DATA"
        nutrients = got["nutrients"]
        assert nutrients["available"] is True and nutrients["document_id"] == doc.document_id
        assert nutrients["version"] == 1 and nutrients["sampled_on"] == "2026-11-05"
        assert nutrients["items"][0]["range_text"] == "90–120 为中等"
        assert nutrients["items"][2]["value_text"] is None and nutrients["items"][2]["range_text"] is None
        # 按目录顺序列本基地地块，别的基地的地块不列
        listed = [i["unit_id"] for i in items if i["unit_type"] == "FIELD"]
        assert [f["unit_id"] for f in got["base_fields"]] == listed
        rows = {f["unit_id"]: f for f in got["base_fields"]}
        mine = rows[field]
        assert mine["selected"] is True and mine["crop_name"] == "荔枝"
        assert mine["N"] == {"value_text": "96", "grade_short": "中等"} and mine["K"] is None
        assert rows[empty]["selected"] is False
        assert (rows[empty]["N"], rows[empty]["P"], rows[empty]["K"]) == (None, None, None)
        assert got["base_fields_more"] == 0
        assert got["weather"]["configured"] is True and len(got["weather"]["items"]) == 7
        assert got["as_of"].endswith("+08:00")
        # 资料目录对地块可用（化验单挂在地块上）
        docs = pc.get(ADMIN + f"/screens/{s.ids.east}/ponds/{field}/documents")
        assert docs.status_code == 200, docs.text
        assert [r["document_id"] for r in docs.json()["data"]["items"]] == [doc.document_id]

        # 别的基地的地块：本基地大屏里不存在，别的基地大屏看不到
        assert snap(pc, s, other_base).status_code == 404
        assert snap(pc, s, other_base, slug=s.ids.west).status_code == 404

        # 2026-12-19 地块点读数看走势：历史来源、气象走势对本基地地块放行，别的基地的地块仍 404
        base = ADMIN + f"/screens/{s.ids.east}"
        window = {"time_from": "2026-12-01T00:00:00Z", "time_to": "2026-12-02T00:00:00Z"}
        channels = pc.get(base + f"/ponds/{field}/history-channels", params=window)
        assert channels.status_code == 200, channels.text
        weather = pc.get(base + f"/ponds/{field}/weather-series", params={**window, "item": "air_temp"})
        assert weather.status_code == 200, weather.text
        assert weather.json()["data"]["item"] == "air_temp"
        assert pc.get(base + f"/ponds/{other_base}/history-channels", params=window).status_code == 404
        assert pc.get(base + f"/ponds/{other_base}/weather-series",
                      params={**window, "item": "air_temp"}).status_code == 404
        # 其余塘口专用接口传地块仍 404
        assert pc.get(base + f"/ponds/{field}/alerts/{uuid4()}/explanation").status_code == 404
        assert pc.get(base + "/pond-critical-alerts", params={"exclude_unit_id": field}).status_code == 404
        series = pc.get(base + f"/ponds/{other_base}/series", params={
            **window, "gateway_id": str(uuid4()), "point_id": str(uuid4()), "channel_id": "c1", "metric_code": 41301})
        assert series.status_code == 404, series.text


def cell(value, grade):
    return {"value_text": value, "grade_short": grade}


def test_directly_filled_soil_values_show_without_a_document(scene, admin_app):  # noqa: F811
    """直接填写的化验值：大屏地块画面照常显示，没有原件编号和版本；修改记录不出现。"""
    s = scene
    standard_people(s)
    publish_revision(s.ids.east, s.ids.west)
    field = make_field(s, name="示例地块1号")
    data(s.client("超管").post(s.path(f"/units/{field}/soil-nutrient-entries"), json=command(
        sampled_on="2026-12-18", n_value="96", p_value="18.50", k_value=None, institution="示例检测中心")))
    with screen_pc(s, admin_app) as pc:
        got = data(snap(pc, s, field))
        nutrients = got["nutrients"]
        assert (nutrients["available"], nutrients["sampled_on"]) == (True, "2026-12-18")
        assert nutrients["document_id"] is None and nutrients["version"] is None
        assert [i["value_text"] for i in nutrients["items"]] == ["96", "18.5", None]
        assert "history" not in nutrients
        [row] = [f for f in got["base_fields"] if f["unit_id"] == field]
        assert row["N"] == {"value_text": "96", "grade_short": "中等"} and row["K"] is None
        assert nutrients["trend"] == [
            {"sampled_on": "2026-12-18", "N": cell("96", "中等"), "P": cell("18.5", "中等"), "K": None}]

        # 历次化验值：日期早的在前；同一天化验单优先、不拼数；停用的不算
        fill = s.path(f"/units/{field}/soil-nutrient-entries")
        for day, n in (("2026-04-10", "72.5"), ("2026-08-01", "50"), ("2026-11-05", "20")):
            entry = data(s.client("超管").post(fill, json=command(
                sampled_on=day, n_value=n, p_value=None, k_value=None, institution=None)))
            if day == "2026-08-01":
                off = change(entry, status="INACTIVE")
                data(s.client("超管").patch(f"{fill}/{entry['entry_id']}", json=off))
        soil_lab(s, field, sample_date="2026-11-05", results=[R("有效磷", "4")])
        trend = data(snap(pc, s, field))["nutrients"]["trend"]
        assert [row["sampled_on"] for row in trend] == ["2026-04-10", "2026-11-05", "2026-12-18"]
        assert trend[0]["N"] == cell("72.5", "偏低")
        assert (trend[1]["N"], trend[1]["P"]) == (None, cell("4", "缺乏"))


def test_member_with_one_field_sees_only_it(scene, admin_app):  # noqa: F811
    s = scene
    standard_people(s)
    publish_revision(s.ids.east)
    a, b = make_field(s, name="荔枝一区"), make_field(s, name="龙眼一区")
    phone = new_phone()
    s.person("一块地看屏人", "SCREEN_VIEWER", phone=phone, scopes=[("unit", a)])
    with sms_computer(admin_app, phone) as pc:
        assert [i["unit_id"] for i in ponds(pc, s)["items"]] == [a]
        got = data(snap(pc, s, a))
        assert [f["unit_id"] for f in got["base_fields"]] == [a]
        assert snap(pc, s, b).status_code == 404


def _field_only_station(s):
    """同公司另建一个只有地块、没有塘口的基地，返回 station_id 字符串。"""
    from people_scene import owner as connect

    station = uuid4()
    with connect() as c:
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,%s,'AQUACULTURE')",
            (station, s.ids.org, "P5F-" + station.hex[:12], "南平种植基地"),
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
        c.execute(
            "INSERT INTO farm.management_groups(organization_id,station_id,name) VALUES(%s,%s,%s)",
            (s.ids.org, station, "南平一组"),
        )
    return str(station)


def test_field_only_station_lists_other_critical(scene, admin_app):  # noqa: F811
    """纯地块基地：严重预警接口不带排除参数时，列出另一块地的严重土壤预警；带地块编号排除仍 404。"""
    from datetime import UTC, datetime, timedelta

    from people_scene import owner as connect

    s = scene
    standard_people(s)
    south = _field_only_station(s)
    publish_revision(south)
    a, b = make_field(s, name="荔枝一区", station=south), make_field(s, name="龙眼一区", station=south)
    login_name = new_login()
    data(create(s.client("超管"), s, login_name, {"mode": "STATIONS", "station_ids": [south]}), 201)
    with computer(admin_app) as pc:
        assert login(pc, login_name) == 200
        base = ADMIN + f"/screens/{south}/pond-critical-alerts"
        empty = pc.get(base)
        assert empty.status_code == 200, empty.text
        assert empty.json()["data"]["module_status"] == "NO_DATA" and empty.json()["data"]["items"] == []
        with connect() as c:
            alert = str(c.execute(
                "INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,"
                "condition,handling,opened_at,last_value,peak_value,threshold_text) "
                "VALUES(%s,%s,%s,'WATER',41304,'CRITICAL','ACTIVE','NONE',%s,'4.0','3.9','低于 4.5') "
                "RETURNING alert_id",
                (s.ids.org, b, south, datetime.now(UTC) - timedelta(minutes=20)),
            ).fetchone()["alert_id"])
        got = pc.get(base)
        assert got.status_code == 200, got.text
        value = got.json()["data"]
        assert value["module_status"] == "OK" and value["excluded_unit_id"] is None
        assert [(i["alert_id"], i["unit_id"]) for i in value["items"]] == [(alert, b)]
        assert "塘" not in value["items"][0]["location_label"]
        # 地块没有塘口编号：网页端按 null 收（admin-web screenPondData.alerts）
        assert value["items"][0]["pond_code"] is None
        # 带排除参数时仍只认塘口：地块编号 404
        assert pc.get(base, params={"exclude_unit_id": a}).status_code == 404


def test_mixed_base_pond_screen_other_critical_excludes_fields(scene, admin_app):  # noqa: F811
    """混合基地：塘口画面的“其他塘紧急”只列别的塘口，不含地块的严重土壤预警；地块画面（不带排除）照旧含地块。"""
    from datetime import UTC, datetime, timedelta

    from people_scene import owner as connect

    s = scene
    standard_people(s)
    publish_revision(s.ids.east)
    pond, other = s.ids.units["east"][0], s.ids.units["east"][1]
    field = make_field(s, name="荔枝一区")
    with connect() as c:
        def critical(unit, code):
            return str(c.execute(
                "INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,"
                "condition,handling,opened_at,last_value,peak_value,threshold_text) "
                "VALUES(%s,%s,%s,'WATER',%s,'CRITICAL','ACTIVE','NONE',%s,'1','1','低于 2') RETURNING alert_id",
                (s.ids.org, unit, s.ids.east, code, datetime.now(UTC) - timedelta(minutes=10)),
            ).fetchone()["alert_id"])

        pond_alert, field_alert = critical(other, 41206), critical(field, 41304)
    with screen_pc(s, admin_app) as pc:
        base = ADMIN + f"/screens/{s.ids.east}/pond-critical-alerts"
        got = pc.get(base, params={"exclude_unit_id": pond})
        assert got.status_code == 200, got.text
        ids = [i["alert_id"] for i in got.json()["data"]["items"]]
        assert pond_alert in ids and field_alert not in ids
        everything = [i["alert_id"] for i in data(pc.get(base))["items"]]
        assert {pond_alert, field_alert} <= set(everything)


def test_screen_weather_adds_co2_only_when_the_station_reports_it(scene, admin_app, weather_metrics):  # noqa: F811
    """气象站有二氧化碳读数时，公司大屏和公司侧“气象实测”（小程序用）都多一项。"""
    s = scene
    standard_people(s)
    publish_revision(s.ids.east)
    field = make_field(s, name="龙眼一区")
    weather_station(s)
    weather_rows(s, 41101, [(2, "23.4")])
    with screen_pc(s, admin_app) as pc:
        seven = [i["code"] for i in data(snap(pc, s, field))["weather"]["items"]]
        assert len(seven) == 7 and "co2" not in seven
        weather_rows(s, 41107, [(2, "757")])
        items = data(snap(pc, s, field))["weather"]["items"]
    assert [i["code"] for i in items] == [*seven, "co2"]
    co2 = {key: items[-1][key] for key in ("label", "value_text", "unit", "state")}
    assert co2 == {"label": "二氧化碳", "value_text": "757", "unit": "ppm", "state": "AVAILABLE"}
    company = data(s.client("超管").get(s.path(f"/stations/{s.ids.east}/weather-observed")))
    assert [i["code"] for i in company["items"]] == [*seven, "co2"]
