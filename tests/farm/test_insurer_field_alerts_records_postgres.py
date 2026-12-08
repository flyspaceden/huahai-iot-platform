"""第 4 期 Task 6：保险公司看地块的土壤预警、基地天气预警和种植记录，并收天气预警提醒。

只测主流程和权限安全：地块开了“预警”才看得到土壤预警和所在基地的天气预警（别的基地的看不到）；
天气项的跳转单元和 place、详情不给曲线；地块的种植记录不带照片、不含作废的；塘口记录多 planting: null；
天气预警按“预警”开关给保险人员排提醒，没开“预警”的不排；提醒文字（土壤 pH 不再出现“—”和括号套括号）。
前提：本机专用测试库（已执行到 next/101，含 100）。公司名、人名、手机号都是每次随机的假值。"""

# ruff: noqa: F811 -- pytest 显式导入的受控fixture。

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from field_scene import make_field
from insurer_scene import grant, ins, revoke  # noqa: F401
from people_scene import PREFIX, data, owner, scene  # noqa: F401
from weather_scene import weather_metrics, weather_station  # noqa: F401

from huahai_iot_farm import alert_cases, alert_delivery, insurer_notify

WEATHER = {
    "RAIN": (41117, "近 24 小时雨量 ≥ 50 mm（暴雨，参照 GB/T 28592-2012）", "62.0"),
    "WIND": (41104, "瞬时风速 ≥ 17.2 m/s（参照 8 级，GB/T 28591-2012）", "18.3"),
}
PH_TEXT = "低于 4.5（中度及以上酸化，参照 HJ 964-2018）"


def _insert(ins, **row):
    now = datetime.now(UTC)
    values = {
        "organization_id": ins.org, "severity": "WARNING", "condition": "ACTIVE", "handling": "NONE",
        "opened_at": now - timedelta(minutes=20), **row,
    }
    columns = ",".join(values)
    with owner() as c:
        return str(c.execute(
            f"INSERT INTO farm.alerts({columns}) VALUES({','.join(['%s'] * len(values))}) RETURNING alert_id",
            list(values.values()),
        ).fetchone()["alert_id"])


def open_soil_alert(ins, field):
    return _insert(ins, unit_id=field, station_id=ins.station, kind="WATER", metric_code=41304,
                   last_value="4.4", peak_value="4.3", threshold_text=PH_TEXT)


def open_weather_alert(ins, hazard, *, station=None):
    code, text, value = WEATHER[hazard]
    return _insert(ins, unit_id=None, station_id=str(station or ins.station), kind="WEATHER", hazard=hazard,
                   metric_code=code, last_value=value, peak_value=value, threshold_text=text)


def other_station(ins):
    """同一家公司的西平基地（有在用的塘，保险公司没有它的授权）。"""
    return ins.s.ids.west


def add_planting(ins, field, *, record_type, material_name=None, photos=0, voided=False):
    author = ins.s.ids.people["超管"]
    with owner() as c:
        return str(c.execute(
            """INSERT INTO farm.planting_records(organization_id,station_id,unit_id,record_type,occurred_at,
            note,material_name,material_amount,photo_ids,client_command_id,created_by,voided_at,voided_by)
            VALUES(%s,%s,%s,%s,now()-interval '1 hour','测试记录',%s,%s,%s::uuid[],%s,%s,%s,%s)
            RETURNING record_id""",
            (ins.org, ins.station, field, record_type, material_name, "2 公斤" if material_name else None,
             [str(uuid4()) for _ in range(photos)], str(uuid4()), author,
             datetime.now(UTC) if voided else None, author if voided else None),
        ).fetchone()["record_id"])


def planned_insurer_deliveries(ins, alert):
    """写 OPENED 处理记录 → 跑一轮通知规划 → 这条预警给这家保险公司排了哪些（单元, 通道）。"""
    with owner() as c:
        c.execute(
            "INSERT INTO farm.alert_logs(organization_id,alert_id,at,kind,payload) "
            "VALUES(%s,%s,now(),'OPENED','{\"severity\":\"WARNING\"}'::jsonb)",
            (ins.org, alert),
        )
    ins.repository().run(
        UUID(ins.s.ids.people["超管"]), UUID(ins.org),
        lambda tx: alert_delivery.plan(tx, now=datetime.now(UTC), channels={}),
    )
    with owner() as c:
        rows = c.execute(
            "SELECT unit_id::text AS unit_id,channel FROM farm.insurer_alert_deliveries "
            "WHERE alert_id=%s AND insurer_id=%s AND purpose='OPEN'",
            (alert, ins.insurer["insurer_id"]),
        ).fetchall()
    return {(r["unit_id"], r["channel"]) for r in rows}


def test_field_alerts_and_base_weather_visible_only_with_alerts(ins, weather_metrics):
    field = make_field(ins)
    weather_station(ins)
    soil = open_soil_alert(ins, field)
    weather = open_weather_alert(ins, "RAIN")
    gid = grant(ins, [field], ["READINGS"])
    assert ins.client.get(f"{PREFIX}/insurer/units/{field}/alerts").status_code == 404  # 没开“预警”
    assert ins.client.get(f"{PREFIX}/insurer/units/{field}/alerts/{weather}").status_code == 404
    assert data(ins.client.get(f"{PREFIX}/insurer/alerts"))["items"] == []
    revoke(ins, gid)
    grant(ins, [field], ["ALERTS"])
    got = data(ins.client.get(f"{PREFIX}/insurer/units/{field}/alerts"))["items"]
    assert {i["alert_id"] for i in got} == {soil, weather}
    item = next(i for i in got if i["alert_id"] == weather)
    assert item["unit_id"] == str(field) and item["place"].endswith("（全基地）")
    assert item["title"] == "暴雨预警" and item["unit_name"] is None
    assert (item["kind"], item["unit_type"]) == ("WEATHER", None)
    soil_item = next(i for i in got if i["alert_id"] == soil)
    assert soil_item["title"] == "土壤预警" and (soil_item["kind"], soil_item["unit_type"]) == ("WATER", "FIELD")
    across = data(ins.client.get(f"{PREFIX}/insurer/alerts"))["items"]
    assert {i["alert_id"] for i in across} == {soil, weather}
    assert next(i for i in across if i["alert_id"] == weather)["unit_id"] == str(field)
    detail = data(ins.client.get(f"{PREFIX}/insurer/units/{field}/alerts/{weather}"))
    assert detail["series"] is None and detail["unit_id"] == str(field)
    # kind / unit_type 是给页面分“养殖方 / 种植方”的代码字段；其余字段里不出现内部代码
    plain = [{k: v for k, v in row.items() if k not in {"kind", "unit_type"}} for row in [*got, detail]]
    for text in ("WEATHER", "WATER", "FIELD", "设备", "threshold"):
        assert text not in str(plain)


def test_weather_of_other_base_not_visible(ins):
    field = make_field(ins)
    grant(ins, [field], ["ALERTS"])
    other = open_weather_alert(ins, "WIND", station=other_station(ins))
    assert other not in {i["alert_id"] for i in data(ins.client.get(f"{PREFIX}/insurer/alerts"))["items"]}
    assert other not in {
        i["alert_id"] for i in data(ins.client.get(f"{PREFIX}/insurer/units/{field}/alerts"))["items"]
    }
    assert ins.client.get(f"{PREFIX}/insurer/units/{field}/alerts/{other}").status_code == 404


def test_field_records_show_planting_without_photos_and_voided(ins):
    field = make_field(ins)
    grant(ins, [field], ["RECORDS"])
    kept = add_planting(ins, field, record_type="SPRAY", material_name="波尔多液", photos=2)
    add_planting(ins, field, record_type="PATROL", voided=True)
    got = data(ins.client.get(f"{PREFIX}/insurer/units/{field}/records"))
    assert got["available"] is True and got["events"] == {"items": [], "next_cursor": None}
    assert [i["record_id"] for i in got["planting"]["items"]] == [kept]
    first = got["planting"]["items"][0]
    assert first["photo_count"] == 2 and "photos" not in first
    assert "can_void" not in first and "voided" not in first  # 保险侧白名单不含作废相关字段
    assert (first["type_label"], first["material_name"]) == ("打药", "波尔多液")


def test_pond_records_unchanged_except_planting_null(ins):
    grant(ins, [ins.pond_a], ["RECORDS"])
    got = data(ins.client.get(f"{PREFIX}/insurer/units/{ins.pond_a}/records"))
    assert got["planting"] is None and got["available"] is True


def test_weather_push_planned_for_insurer_with_alerts_on_base(ins):
    field = make_field(ins)
    gid = grant(ins, [field], ["READINGS"])  # 只开读数：天气预警不排提醒
    assert planned_insurer_deliveries(ins, open_weather_alert(ins, "RAIN")) == set()
    revoke(ins, gid)
    grant(ins, [field], ["ALERTS"])
    alert = open_weather_alert(ins, "WIND")
    assert planned_insurer_deliveries(ins, alert) == {(str(field), "MINIAPP"), (str(field), "WECHAT_OA")}


def test_message_texts():
    now = datetime.now(UTC)
    base = {"alert_id": str(uuid4()), "unit_id": str(uuid4()), "organization_name": "测试公司",
            "station_name": "东平基地", "severity": "WARNING", "opened_at": now}
    weather = {**base, "kind": "WEATHER", "hazard": "RAIN", "metric_code": 41117, "unit_name": "1号塘",
               "last_value": 62.0}
    msg = insurer_notify.build_message({"purpose": "OPEN", "alert": weather})
    assert msg["title"] == "东平基地 暴雨预警" and "1号塘" not in msg["location"] + msg["title"]
    assert msg["value_text"] == "雨量 62mm"
    soil = {**base, "metric_code": 41304, "unit_name": "荔枝一区", "unit_type": "FIELD", "last_value": 4.4}
    msg = insurer_notify.build_message({"purpose": "OPEN", "alert": soil})
    assert msg["title"] == "土壤预警" and msg["value_text"] == "土壤pH 4.4"
    assert insurer_notify.build_message({"purpose": "RECOVER", "alert": soil})["title"] == "土壤预警已解除"
    # 养殖公司这边
    row = {**base, "organization_id": str(uuid4()), "condition": "ACTIVE", "handling": "NONE",
           "recovered_at": None, "claimed_by_name": None}
    field = {**row, "kind": "WATER", "unit_type": "FIELD", "hazard": None, "metric_code": 41304,
             "unit_name": "荔枝一区", "last_value": "4.4", "threshold_text": PH_TEXT}
    assert alert_delivery.build_message(field, "OPEN")["value_text"] == "4.4，" + PH_TEXT
    hot = {**row, "kind": "WEATHER", "unit_type": None, "hazard": "HEAT", "metric_code": 41101,
           "unit_name": None, "last_value": "36.2", "threshold_text": "气温 ≥ 35 ℃（参照 QX/T 595-2021）"}
    cold = {**hot, "hazard": "COLD"}
    assert alert_delivery.build_message(hot, "OPEN")["title"] == "东平基地 高温预警"
    assert alert_delivery.build_message(cold, "OPEN")["title"] == "东平基地 低温预警"
    assert alert_delivery.build_message(hot, "OPEN")["location"] == "东平基地·全基地"
    # 发送前取消：按种类给“无权查看”的文字，塘口照旧
    assert alert_cases.cancel_reason("NO_ACCESS", hot) == "已无权查看这个基地"
    assert alert_cases.cancel_reason("NO_ACCESS", field) == "已无权查看这块地"
    assert alert_cases.cancel_reason("NO_ACCESS", {**field, "unit_type": "POND"}) == "已无权查看这口塘"


def _coop(ins, name="0号棚舍"):
    """东平基地里一个名字排在最前面的棚舍（没有“预警”这一类）。"""
    with owner() as c:
        return str(c.execute(
            "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
            "SELECT organization_id,station_id,group_id,'COOP',%s FROM farm.production_units "
            "WHERE unit_id=%s RETURNING unit_id",
            (name, ins.pond_a),
        ).fetchone()["unit_id"])


def test_weather_jump_and_push_skip_other_unit_types(ins):
    coop = _coop(ins)
    field = make_field(ins)
    grant(ins, [ins.station], ["ALERTS"], mode="STATIONS")  # 整个基地：塘口、地块、棚舍都在授权里
    weather = open_weather_alert(ins, "WIND")
    items = data(ins.client.get(f"{PREFIX}/insurer/alerts"))["items"]
    item = next(i for i in items if i["alert_id"] == weather)
    assert item["unit_id"] != coop and item["unit_id"] in {ins.pond_a, ins.pond_b, field}
    assert ins.client.get(f"{PREFIX}/insurer/units/{item['unit_id']}/alerts/{weather}").status_code == 200
    planned = planned_insurer_deliveries(ins, weather)
    assert planned and all(unit != coop for unit, _ in planned)


def test_alerts_only_on_other_unit_type_sees_no_weather(ins):
    coop = _coop(ins)
    grant(ins, [coop], ["ALERTS"])
    weather = open_weather_alert(ins, "RAIN")
    assert data(ins.client.get(f"{PREFIX}/insurer/alerts"))["items"] == []
    assert planned_insurer_deliveries(ins, weather) == set()
