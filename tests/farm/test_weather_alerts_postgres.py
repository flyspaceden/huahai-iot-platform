"""第 4 期 Task 4：基地天气预警（暴雨、大风、高温、作物低温）。

只测主流程和权限安全：判断表（纯函数）、低温线按作物和月份、暴雨开—升—每基地一条、
能看基地里任一单元的人才看得到、接收人取基地各单元接收人的并集、天气措施和标题（不出现“设备”）、
处理照片须属本基地单元。
前提：本机专用测试库（已执行到 next/101，含 100）。公司名、人名、手机号都是每次随机的假值。"""

# ruff: noqa: F811 -- pytest 显式导入的受控fixture。

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from field_scene import make_field, member_with
from insurer_scene import ins  # noqa: F401
from people_scene import PREFIX, command, data, error, owner, scene  # noqa: F401
from test_weather_observed import weather_row
from weather_scene import weather_metrics, weather_rows, weather_station  # noqa: F401

from huahai_iot_farm import alert_delivery, alert_engine
from huahai_iot_farm.weather_alert_rules import cold_line, judge


def at(text):
    return datetime.fromisoformat(text)


def rows(code, values, now):
    """[(几分钟前, 值文本)] → farm.station_weather_rows 形状的合格读数。"""
    return [weather_row(code, value, now - timedelta(minutes=m)) for m, value in values]


def test_judge_table():
    now = at("2026-12-10T12:00:00+08:00")
    assert judge("WIND", rows(41104, [(3, "17.2")], now), now=now)[0] == "OPEN_WARNING"
    assert judge("WIND", rows(41104, [(3, "24.5")], now), now=now)[0] == "OPEN_CRITICAL"
    # 30 分钟内还有一次到线
    assert judge("WIND", rows(41104, [(25, "18.0"), (5, "9.0")], now), now=now)[0] is None
    assert judge("WIND", rows(41104, [(25, "16.0"), (5, "9.0")], now), now=now)[0] == "RECOVER"
    assert judge("HEAT", rows(41101, [(8, "35.1"), (2, "34.9")], now), now=now)[0] is None  # 不是全部到线
    assert judge("HEAT", rows(41101, [(8, "35.0"), (2, "36.2")], now), now=now)[0] == "OPEN_WARNING"
    assert judge("HEAT", rows(41101, [(2, "36.2")], now), now=now)[0] is None  # 不到 2 条
    cold = rows(41101, [(8, "-0.1"), (2, "-0.5")], now)
    assert judge("COLD", cold, now=now, line=Decimal("1.0"), tomato=True)[0] == "OPEN_CRITICAL"
    assert judge("COLD", cold, now=now, line=Decimal("5.0"), tomato=False)[0] == "OPEN_WARNING"
    # 暴雨：累计读数相邻相减；合格读数不到 2 条不动
    rain = rows(41117, [(600, "0.0"), (300, "30.0"), (60, "52.0")], now)
    assert judge("RAIN", rain, now=now)[:2] == ("OPEN_WARNING", Decimal("52.0"))
    assert judge("RAIN", rows(41117, [(1, "80.0")], now), now=now)[0] is None
    assert judge("RAIN", rows(41117, [(600, "0.0"), (1, "10.0")], now), now=now)[0] == "RECOVER"
    # 测试发生器的读数不算
    fake = [weather_row(41104, "30.0", now - timedelta(minutes=2), source_type="TEST_GENERATOR")]
    assert judge("WIND", fake, now=now)[0] is None


def test_cold_line_by_crop_and_month():
    assert cold_line({"lychee", "agarwood"}, date(2026, 12, 10)) == (Decimal("5.0"), ["荔枝"])
    assert cold_line({"lychee"}, date(2026, 5, 10)) is None
    # 取最高的线
    assert cold_line({"lychee", "cherry_tomato"}, date(2026, 1, 10)) == (Decimal("5.0"), ["荔枝"])
    assert cold_line({"lychee", "longan"}, date(2026, 3, 1)) == (Decimal("5.0"), ["荔枝", "龙眼"])
    assert cold_line({"cherry_tomato"}, date(2026, 7, 1)) == (Decimal("1.0"), ["圣女果"])
    assert cold_line({"agarwood"}, date(2026, 1, 10)) is None


# ---------------------------------------------------------------- 评价器（真实气象读数）


def run_evaluate(ins, seconds=5):
    # 同一秒内连评两轮时 now 相同，日志 at 相同、排序不定：需要先后顺序的用例传更大的 seconds
    now = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=seconds)
    return ins.repository().run(
        UUID(ins.s.ids.people["超管"]), UUID(ins.org), lambda tx: alert_engine.evaluate(tx, now=now)
    )


def weather_active(ins):
    with owner() as c:
        return c.execute(
            "SELECT * FROM farm.alerts WHERE organization_id=%s AND kind='WEATHER' AND condition='ACTIVE' "
            "ORDER BY hazard",
            (ins.org,),
        ).fetchall()


def test_rain_alert_opens_escalates_recovers_once_per_base(ins, weather_metrics):
    weather_station(ins)
    make_field(ins, crop="agarwood")
    # 累计雨量：0 → 30 → 52，近 24 小时 52 mm
    weather_rows(ins, 41117, [(600, "0.0"), (300, "30.0"), (60, "52.0")])
    counts = run_evaluate(ins)
    assert counts["weather_opened"] == 1
    [alert] = weather_active(ins)
    assert alert["hazard"] == "RAIN" and alert["unit_id"] is None and alert["severity"] == "WARNING"
    assert alert["metric_code"] == 41117 and str(alert["station_id"]) == ins.station
    assert alert["threshold_text"] == "近 24 小时雨量 ≥ 50 mm（暴雨，参照 GB/T 28592-2012）"
    weather_rows(ins, 41117, [(0, "101.0")])
    run_evaluate(ins, seconds=6)
    [alert] = weather_active(ins)
    assert alert["severity"] == "CRITICAL" and alert["peak_value"] == Decimal("101.0")
    assert alert["threshold_text"] == "近 24 小时雨量 ≥ 100 mm（大暴雨，参照 GB/T 28592-2012）"
    run_evaluate(ins, seconds=7)
    assert len(weather_active(ins)) == 1  # 每个基地每种灾害只有一条
    with owner() as c:
        logs = c.execute(
            "SELECT kind FROM farm.alert_logs WHERE alert_id=%s ORDER BY at", (alert["alert_id"],)
        ).fetchall()
    kinds = [r["kind"] for r in logs]
    assert kinds == ["OPENED", "ESCALATED"]
    # 取消气象站配置：进行中的天气预警按“基地气象站已取消”关闭
    with owner() as c:
        c.execute(
            "UPDATE farm.alert_weather_sources SET observed_point_ids='{}' WHERE organization_id=%s",
            (ins.org,),
        )
    run_evaluate(ins)
    assert weather_active(ins) == []
    shown = data(ins.farm.get(f"{PREFIX}/organizations/{ins.org}/alerts/{alert['alert_id']}"))
    assert shown["condition"] == "CLOSED" and shown["closed_reason_text"] == "基地气象站已取消"


# ---------------------------------------------------------------- 查看、接收人、处理


def open_weather_alert(ins, hazard, *, station=None):
    code = {"RAIN": 41117, "WIND": 41104, "HEAT": 41101, "COLD": 41101}[hazard]
    with owner() as c:
        return str(
            c.execute(
                "INSERT INTO farm.alerts(organization_id,station_id,kind,hazard,metric_code,severity,"
                "peak_value,last_value,threshold_text,opened_at) VALUES(%s,%s,'WEATHER',%s,%s,'WARNING',"
                "1,1,'测试线',now()-interval '5 minutes') RETURNING alert_id",
                (ins.org, station or ins.station, hazard, code),
            ).fetchone()["alert_id"]
        )


def alerts_path(ins, suffix=""):
    return f"{PREFIX}/organizations/{ins.org}/alerts{suffix}"


def alert_list(client, ins, **params):
    return data(client.get(alerts_path(ins), params=params))["items"]


def test_weather_visibility_follows_any_unit_in_base(ins, weather_metrics):
    weather_station(ins)
    alert = open_weather_alert(ins, "WIND")
    field = make_field(ins)  # 这个基地里一块地
    member = member_with(ins, ["iot.alerts.read"], units=[field])
    outsider = member_with(ins, ["iot.alerts.read"], units=[make_field(ins, station=ins.s.ids.west)])
    assert [i["alert_id"] for i in alert_list(member, ins)] == [alert]
    assert alert_list(outsider, ins) == []
    error(outsider.get(alerts_path(ins, f"/{alert}")), 404)
    # 按种类筛选认 WEATHER；按单元筛时并上所在基地的天气预警
    assert [i["alert_id"] for i in alert_list(member, ins, kind="WEATHER")] == [alert]
    assert alert_list(member, ins, kind="WATER") == []
    assert [i["alert_id"] for i in alert_list(member, ins, unit_id=field)] == [alert]
    assert [i["alert_id"] for i in alert_list(ins.farm, ins, unit_id=ins.pond_a)] == [alert]
    west_pond = ins.s.ids.units["west"][0]
    assert alert_list(ins.farm, ins, unit_id=west_pond) == []
    item = alert_list(member, ins)[0]
    assert item["unit_id"] is None and item["unit_type"] is None and item["hazard"] == "WIND"
    assert item["station_name"] == "东平基地" and item["title"] == "大风预警"
    assert item["station_id"] == str(ins.station)  # 小程序按它挑本基地单元挂现场照片


def set_recipients(ins, unit, people):
    with owner() as c:
        for user in people:
            c.execute(
                "INSERT INTO farm.alert_recipients(organization_id,unit_id,user_id,source,created_by) "
                "VALUES(%s,%s,%s,'MANUAL',%s)",
                (ins.org, unit, user, ins.s.ids.people["超管"]),
            )


def planned_recipients(ins, alert):
    def go(tx):
        row = alert_delivery._alert_rows(tx, [alert])[alert]
        return {str(u) for u in alert_delivery._recipients(tx, row)}

    return ins.repository().run(UUID(ins.s.ids.people["超管"]), UUID(ins.org), go)


def test_weather_recipients_union_of_base_units(ins, weather_metrics):
    weather_station(ins)
    a, b = make_field(ins), make_field(ins, name="荔枝二区")
    first = member_with(ins, ["iot.alerts.read"], units=[a, b])
    second = member_with(ins, ["iot.alerts.read"], units=[b])
    jia, yi = (ins.s.ids.people[m.member_name] for m in (first, second))
    set_recipients(ins, a, [jia])
    set_recipients(ins, b, [jia, yi])
    assert planned_recipients(ins, open_weather_alert(ins, "HEAT")) == {str(jia), str(yi)}
    # 基地里一个接收人都没有：发给公司负责人
    lonely = open_weather_alert(ins, "HEAT", station=ins.s.ids.west)
    assert str(ins.s.ids.people["超管"]) in planned_recipients(ins, lonely)


def handle(ins, alert, measures, photo_ids=()):
    path = alerts_path(ins, f"/{alert}")
    revision = data(ins.farm.get(path))["revision"]
    return ins.farm.post(
        path + "/handle", json=command(revision=revision, measures=measures, photo_ids=list(photo_ids))
    )


def test_weather_measures_and_never_shown_as_device(ins, weather_metrics):
    weather_station(ins)
    alert = open_weather_alert(ins, "COLD")
    assert error(handle(ins, alert, ["IRRIGATE"]), 422) == "VALIDATION_FAILED"
    assert data(handle(ins, alert, ["COLD_PROTECT"]))["handling"] == "HANDLED"
    shown = data(ins.farm.get(alerts_path(ins, f"/{alert}")))
    assert shown["title"] == "低温预警" and "设备" not in json.dumps(shown, ensure_ascii=False)


def test_weather_photos_must_belong_to_base(ins, weather_metrics, monkeypatch):
    from huahai_iot_farm.repository import Tx

    weather_station(ins)
    alert = open_weather_alert(ins, "RAIN")
    west = make_field(ins, station=ins.s.ids.west)
    monkeypatch.setattr(Tx, "photo", lambda self, photo_id=None, record_id=None: {"unit_id": west})
    assert error(handle(ins, alert, ["DRAIN"], [str(uuid4())]), 422) == "PHOTO_INVALID"
    monkeypatch.setattr(Tx, "photo", lambda self, photo_id=None, record_id=None: {"unit_id": None})
    assert error(handle(ins, alert, ["DRAIN"], [str(uuid4())]), 422) == "PHOTO_INVALID"
    east = make_field(ins)
    monkeypatch.setattr(Tx, "photo", lambda self, photo_id=None, record_id=None: {"unit_id": east})
    assert data(handle(ins, alert, ["DRAIN"], [str(uuid4())]))["handling"] == "HANDLED"


def test_rain_suggestion_names_ridges_of_the_base(ins, weather_metrics):
    """暴雨建议按基地里在用单元写埂：东平基地有塘口也有地块；西平只有地块时不出现“塘”。"""
    weather_station(ins)
    make_field(ins)
    east = data(ins.farm.get(alerts_path(ins, f"/{open_weather_alert(ins, 'RAIN')}")))
    assert east["suggestion"] == "疏通沟渠及时排水，检查棚架、塘埂和田埂"
    assert east["station_id"] == str(ins.station)
    with owner() as c:  # 西平基地的塘口停用，只剩地块
        c.execute(
            "UPDATE farm.production_units SET status='INACTIVE' WHERE organization_id=%s AND station_id=%s "
            "AND unit_type='POND'",
            (ins.org, ins.s.ids.west),
        )
    make_field(ins, station=ins.s.ids.west)
    west = data(ins.farm.get(alerts_path(ins, f"/{open_weather_alert(ins, 'RAIN', station=ins.s.ids.west)}")))
    assert west["suggestion"] == "疏通沟渠及时排水，检查棚架和田埂" and "塘" not in west["suggestion"]


# ---------------------------------------------------------------- 基地停用（用户 12-08 定）


def open_unit_alert(ins, unit, code):
    """塘口水质 / 地块土壤预警（都记 kind=WATER，挂单元）。"""
    with owner() as c:
        return str(
            c.execute(
                "INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,"
                "peak_value,last_value,threshold_text,opened_at) VALUES(%s,%s,%s,'WATER',%s,'WARNING',"
                "1,1,'测试线',now()-interval '5 minutes') RETURNING alert_id",
                (ins.org, unit, ins.station, code),
            ).fetchone()["alert_id"]
        )


def alert_row(alert):
    with owner() as c:
        return c.execute("SELECT * FROM farm.alerts WHERE alert_id=%s", (alert,)).fetchone()


def closed_log_note(alert):
    with owner() as c:
        rows = c.execute(
            "SELECT note,payload FROM farm.alert_logs WHERE alert_id=%s AND kind='CLOSED'", (alert,)
        ).fetchall()
    return [(r["note"], r["payload"].get("reason")) for r in rows]


def test_weather_alert_closes_when_base_inactive(ins, weather_metrics):
    """基地停用：进行中的天气预警关闭，原因“基地已停用”；同基地塘口和地块自己的预警不动；别的基地不受影响。"""
    from huahai_iot_farm.alert_cases import CLOSE_REASONS

    weather_station(ins)
    field = make_field(ins)
    rain = open_weather_alert(ins, "RAIN")
    west = open_weather_alert(ins, "RAIN", station=ins.s.ids.west)  # 西平基地没配气象站，按原规矩关
    run_evaluate(ins)
    assert alert_row(rain)["condition"] == "ACTIVE"  # 基地在用：照常评价，没有读数就不动
    assert alert_row(west)["closed_reason"] == "WEATHER_SOURCE_REMOVED"
    # 停用后才有的单元预警（停用的单元不评价，进行中的保持原样）
    pond_alert = open_unit_alert(ins, ins.pond_a, 41101)
    soil_alert = open_unit_alert(ins, field, 41302)
    with owner() as c:
        c.execute("UPDATE iot.stations SET status='INACTIVE' WHERE station_id=%s", (ins.station,))
    try:
        run_evaluate(ins, seconds=6)
        row = alert_row(rain)
        assert row["condition"] == "CLOSED" and row["closed_reason"] == "STATION_INACTIVE"
        assert CLOSE_REASONS["STATION_INACTIVE"] == "基地已停用"
        assert closed_log_note(rain) == [("基地已停用", "STATION_INACTIVE")]
        assert alert_row(west)["closed_reason"] == "WEATHER_SOURCE_REMOVED"  # 已关闭的不再改
        for alert in (pond_alert, soil_alert):
            assert alert_row(alert)["condition"] == "ACTIVE" and alert_row(alert)["closed_reason"] is None
        run_evaluate(ins, seconds=7)
        assert closed_log_note(rain) == [("基地已停用", "STATION_INACTIVE")]  # 只关一次
    finally:
        with owner() as c:
            c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (ins.station,))
    shown = data(ins.farm.get(alerts_path(ins, f"/{rain}")))
    assert shown["condition"] == "CLOSED" and shown["closed_reason_text"] == "基地已停用"


def test_weather_alert_closes_when_all_units_of_base_inactive(ins, weather_metrics):
    """基地还在用，但基地里在用的塘口 / 地块（及其他单元）全部停用：同样关闭，原因“基地已停用”；
    这些单元自己进行中的预警不动。"""
    weather_station(ins)
    field = make_field(ins)
    wind = open_weather_alert(ins, "WIND")
    with owner() as c:
        c.execute(
            "UPDATE farm.production_units SET status='INACTIVE' WHERE organization_id=%s AND station_id=%s "
            "AND unit_type<>'POND'",
            (ins.org, ins.station),
        )
    run_evaluate(ins)
    assert alert_row(wind)["condition"] == "ACTIVE"  # 还有在用的塘口：照常评价
    with owner() as c:
        c.execute(
            "UPDATE farm.production_units SET status='INACTIVE' WHERE organization_id=%s AND station_id=%s",
            (ins.org, ins.station),
        )
    pond_alert = open_unit_alert(ins, ins.pond_a, 41101)
    soil_alert = open_unit_alert(ins, field, 41302)
    run_evaluate(ins, seconds=6)
    row = alert_row(wind)
    assert row["condition"] == "CLOSED" and row["closed_reason"] == "STATION_INACTIVE"
    assert closed_log_note(wind) == [("基地已停用", "STATION_INACTIVE")]
    for alert in (pond_alert, soil_alert):
        assert alert_row(alert)["condition"] == "ACTIVE" and alert_row(alert)["closed_reason"] is None
