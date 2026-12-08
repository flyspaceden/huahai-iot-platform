"""第 4 期 Task 3：地块土壤预警（国标默认线、自设线、显示文字和处理措施）。

只测主流程：国标干旱线 60 分钟后开、重旱升级；没填质地 / 持水量不判干旱但 pH 照报；
自设线覆盖国标线、自设线停用就不报；地块提醒设置只给土壤四项；土壤预警只能选土壤措施、标题“土壤预警”；
塘口预警的开始、升级、恢复和文字与改动前完全一样。
读数照现有评价器用例替换读数函数（Feed），评价器直接在运行账号事务里跑。
前提：本机专用测试库（已执行到 next/099）。公司名、人名、手机号都是每次随机的假值。"""

# ruff: noqa: F811 -- pytest 显式导入的受控fixture。

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from field_scene import SOIL_UNITS, make_field
from insurer_scene import ins  # noqa: F401
from people_scene import PREFIX, command, data, error, owner, scene  # noqa: F401
from test_alert_engine_postgres import Feed, synthetic
from weather_scene import weather_metrics, weather_rows, weather_station  # noqa: F401

from huahai_iot_farm import alert_engine, alert_view
from huahai_iot_farm import soil_alert_rules as rules

# ---------------------------------------------------------------- 塘口预警不变（改代码前跑一次记下来）

# 东平 1 号塘溶解氧：预警线 4、严重线 3、持续 5 分钟；
# 3.5 六分钟 → 开预警，2.8 六分钟 → 升严重，5.0 回到线内 → 恢复。
POND_TRACE_BEFORE = {
    "rounds": [{"units": 1}] * 5 + [{"units": 1, "opened": 1}] + [{"units": 1}] * 5
    + [{"units": 1, "escalated": 1}] + [{"units": 1}] * 3
    + [{"units": 1, "recovered": 1}] + [{"units": 1}] * 2,
    "alert": {
        "severity": "CRITICAL",
        "condition": "RECOVERED",
        "threshold_text": "低于 3 mg/L",
        "peak_value": "2.8",
        "last_value": "5.0",
    },
    "logs": [
        ("OPENED", "WARNING", "低于 4 mg/L"),
        ("ESCALATED", "CRITICAL", "低于 3 mg/L"),
        ("RECOVERED", "CRITICAL", None),
    ],
}


def run_evaluate(scene, *, minutes_later=0, at=None):
    """以公司负责人身份在运行账号事务里跑一轮评价（后台评价进程用的同一个函数）。"""
    now = at or datetime.now(UTC).replace(microsecond=0) + timedelta(minutes=minutes_later)
    return scene.repository().run(
        UUID(scene.s.ids.people["超管"]), UUID(scene.org), lambda tx: alert_engine.evaluate(tx, now=now)
    )


def rows(scene, sql, params=()):
    with owner() as c:
        return c.execute(sql, params).fetchall()


def pond_alert_trace(scene, monkeypatch):
    """东平 1 号塘溶解氧：预警线 4、严重线 3、持续 5 分钟；3.5 六分钟 → 开预警，2.8 六分钟 → 升严重，
    5.0 回到线内 → 恢复。读数用 test_alert_engine_postgres.Feed 替换
    （照现有评价器用例 test_escalate_and_recover_write_logs）。"""
    feed = Feed(monkeypatch)
    pond, gateway = scene.pond_a, str(uuid4())
    with owner() as c:
        c.execute(
            "INSERT INTO farm.alert_items(organization_id,unit_id,metric_code,warn_low,crit_low,"
            "sustain_minutes) VALUES(%s,%s,41206,4,3,5)",
            (scene.org, pond),
        )
    start = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(hours=1)
    series = [(m, "3.5") for m in range(6)] + [(m, "2.8") for m in range(6, 12)]
    series += [(m, "5.0") for m in range(12, 18)]
    rounds = []
    for minute, value in series:
        at = start + timedelta(minutes=minute)
        feed.readings[pond] = [synthetic(None, pond, gateway, at, value)]
        feed.now = at + timedelta(seconds=10)
        counts = run_evaluate(scene, at=feed.now)
        rounds.append({k: v for k, v in counts.items() if v})
    [alert] = rows(scene, "SELECT * FROM farm.alerts WHERE organization_id=%s AND kind='WATER'", (scene.org,))
    keys = ("severity", "condition", "threshold_text", "peak_value", "last_value")
    shape = {k: str(alert[k]) for k in keys}
    trail = [
        (r["kind"], (r["payload"] or {}).get("severity"), (r["payload"] or {}).get("threshold_text"))
        for r in rows(
            scene, "SELECT * FROM farm.alert_logs WHERE alert_id=%s ORDER BY at,kind", (alert["alert_id"],)
        )
    ]
    return {"rounds": rounds, "alert": shape, "logs": trail}


def test_pond_alerts_unchanged(ins, monkeypatch):
    assert pond_alert_trace(ins, monkeypatch) == POND_TRACE_BEFORE


# ---------------------------------------------------------------- 地块土壤预警


class Soil:
    """地块的土壤读数：照现有评价器用例（test_alert_engine_postgres.Feed）替换读数函数，
    读数形状与真实读数函数一致（设备来源、质量合格、探头已确认归属）。"""

    def __init__(self, scene, field, monkeypatch):
        self.scene, self.field, self.gateway = scene, field, str(uuid4())
        self.feed = Feed(monkeypatch)

    def hold(self, values, offsets):
        """按 offsets（几分钟前，从早到晚）逐条给读数，每条跑一轮评价（评价时刻 = 读数时刻 + 10 秒）。"""
        base = datetime.now(UTC).replace(second=0, microsecond=0)
        for minutes_ago in offsets:
            at = base - timedelta(minutes=minutes_ago)
            self.feed.readings[self.field] = [
                {**synthetic(None, self.field, self.gateway, at, value, code), "unit": SOIL_UNITS[code]}
                for code, value in values.items()
            ]
            self.feed.now = at + timedelta(seconds=10)
            run_evaluate(self.scene, at=self.feed.now)


# 61 分钟里每 20 分钟左右一条（间隔不超过 30 分钟，不算断档）
SPAN = [140, 120, 100, 79]


def active(scene, field):
    return rows(
        scene,
        "SELECT * FROM farm.alerts WHERE organization_id=%s AND unit_id=%s AND kind='WATER' "
        "AND condition='ACTIVE' ORDER BY metric_code",
        (scene.org, field),
    )


def only_active(scene, field):
    [alert] = active(scene, field)
    return alert


def save_profile(scene, field, *, texture, capacity):
    with owner() as c:
        actor = c.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(gen_random_uuid(),'档案测试') "
            "RETURNING user_id"
        ).fetchone()["user_id"]
        c.execute(
            "INSERT INTO farm.field_profiles(organization_id,unit_id,crop_code,soil_texture,"
            "field_capacity_pct,updated_by) VALUES(%s,%s,'lychee',%s,%s,%s) "
            "ON CONFLICT (organization_id,unit_id) DO UPDATE SET "
            "soil_texture=excluded.soil_texture,field_capacity_pct=excluded.field_capacity_pct,"
            "version=farm.field_profiles.version+1,updated_at=clock_timestamp()",
            (scene.org, field, texture, capacity, actor),
        )


def settings_path(scene, field):
    return f"{PREFIX}/organizations/{scene.org}/units/{field}/alert-items"


def items_body(scene, field, items):
    version = data(scene.farm.get(settings_path(scene, field)))["version"]
    full = [
        {"warn_low": None, "warn_high": None, "crit_low": None, "crit_high": None, "sustain_minutes": 10,
         "enabled": True, **i}
        for i in items
    ]
    return command(expected_version=version, items=full)


def save_items(scene, field, items):
    return data(scene.farm.put(settings_path(scene, field), json=items_body(scene, field, items)))


def test_default_lines_follow_profile():
    """国标默认线（C1）：干旱线按质地和田间持水量折算，pH 所有地块都有，持续 60 分钟。"""
    unit = {"unit_id": "u", "organization_id": "o", "created_at": datetime(2026, 12, 1, tzinfo=UTC)}

    def lines(texture, capacity):
        profile = {"soil_texture": texture, "field_capacity_pct": capacity,
                   "updated_at": datetime(2026, 12, 2, tzinfo=UTC)}
        item = rules.default_items(unit, profile)[41302]
        return str(item["warn_low"]), str(item["crit_low"])

    assert lines("LOAM", "32.0") == ("16.00", "12.80")
    assert lines("SAND", "20.0") == ("9.00", "7.00")
    assert lines("CLAY", "40.0") == ("22.00", "18.00")
    bare = rules.default_items(unit, None)
    assert list(bare) == [41304] and bare[41304]["source"] == "STANDARD"
    assert (str(bare[41304]["warn_low"]), str(bare[41304]["warn_high"])) == ("4.5", "9.0")
    assert bare[41304]["sustain_minutes"] == 60 and bare[41304]["crit_low"] is None
    custom = {41304: {"metric_code": 41304, "enabled": False}}
    assert rules.merge(custom, bare)[41304]["enabled"] is False


def test_drought_default_opens_after_60_minutes_and_escalates(ins, monkeypatch):
    field = make_field(ins, crop="lychee")
    save_profile(ins, field, texture="LOAM", capacity="32.0")
    soil = Soil(ins, field, monkeypatch)
    soil.hold({41302: "15.9"}, [150, 130, 110])
    assert active(ins, field) == []  # 越线 40 分钟，不到 60 分钟
    soil.hold({41302: "15.9"}, [89])
    alert = only_active(ins, field)
    assert alert["severity"] == "WARNING"
    assert alert["threshold_text"] == "低于 16 %VWC（中旱，参照 GB/T 32136-2015）"
    soil.hold({41302: "12.7"}, [75, 55, 35, 14])
    alert = only_active(ins, field)
    assert alert["severity"] == "CRITICAL"
    assert alert["threshold_text"] == "低于 12.8 %VWC（重旱，参照 GB/T 32136-2015）"


def test_no_drought_line_without_texture_and_capacity_but_ph_always(ins, monkeypatch):
    field = make_field(ins, crop="longan")
    Soil(ins, field, monkeypatch).hold({41302: "1.0", 41304: "4.4"}, SPAN)
    [alert] = active(ins, field)
    assert alert["metric_code"] == 41304
    assert alert["threshold_text"] == "低于 4.5（中度及以上酸化，参照 HJ 964-2018）"


def test_custom_item_overrides_standard_and_disabled_means_silent(ins, monkeypatch):
    field = make_field(ins)
    save_profile(ins, field, texture="LOAM", capacity="32.0")
    custom = {"metric_code": 41302, "warn_low": "20", "sustain_minutes": 10}
    save_items(ins, field, [{**custom, "enabled": False}])
    soil = Soil(ins, field, monkeypatch)
    soil.hold({41302: "5.0"}, SPAN)
    assert active(ins, field) == []  # 停用自设线 = 不报，不退回国标线
    save_items(ins, field, [{**custom, "enabled": True}])
    soil.hold({41302: "5.0"}, [40, 29])
    alert = only_active(ins, field)
    assert alert["threshold_text"] == "自设线：低于 20 %VWC"


def test_field_settings_offer_soil_metrics_only(ins):
    field = make_field(ins)
    got = data(ins.farm.get(settings_path(ins, field)))
    assert sorted(i["metric_code"] for i in got["items"]) == [41301, 41302, 41303, 41304]
    assert sorted(o["code"] for o in got["metric_options"]) == [41301, 41302, 41303, 41304]
    source = {i["metric_code"]: i["source"] for i in got["items"]}
    assert source == {41301: None, 41302: None, 41303: None, 41304: "STANDARD"}
    ph = next(i for i in got["items"] if i["metric_code"] == 41304)
    assert "HJ 964-2018" in ph["standard_text"] and ph["name"] == "土壤pH"
    assert error(ins.farm.put(settings_path(ins, field), json=items_body(ins, field, [
        {"metric_code": 41206, "warn_low": "4"}])), 422)
    saved = save_items(ins, field, [{"metric_code": 41302, "warn_low": "20"}])
    source = {i["metric_code"]: i["source"] for i in saved["items"]}
    assert source[41302] == "CUSTOM" and source[41304] == "STANDARD"
    # 塘口的设置页照旧：没有 source 为 STANDARD 的项
    pond = data(ins.farm.get(settings_path(ins, ins.pond_a)))
    assert all(i["source"] != "STANDARD" for i in pond["items"])


def open_soil_alert(scene, field):
    with owner() as c:
        return str(
            c.execute(
                "INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,"
                "peak_value,last_value,threshold_text,opened_at) VALUES(%s,%s,%s,'WATER',41304,'WARNING',"
                "4.4,4.4,'低于 4.5（中度及以上酸化，参照 HJ 964-2018）',now()-interval '5 minutes') "
                "RETURNING alert_id",
                (scene.org, field, scene.station),
            ).fetchone()["alert_id"]
        )


def handle(scene, alert, measures):
    path = f"{PREFIX}/organizations/{scene.org}/alerts/{alert}"
    revision = data(scene.farm.get(path))["revision"]
    return scene.farm.post(path + "/handle", json=command(revision=revision, measures=measures))


def alert_item(scene, field, alert):
    got = data(scene.farm.get(f"{PREFIX}/organizations/{scene.org}/alerts",
                              params={"unit_id": field, "status": "handling"}))
    got = got["items"] or data(scene.farm.get(f"{PREFIX}/organizations/{scene.org}/alerts",
                                              params={"unit_id": field}))["items"]
    return next(i for i in got if i["alert_id"] == alert)


def test_soil_measures_checked_and_label(ins):
    field = make_field(ins)
    alert = open_soil_alert(ins, field)
    item = alert_item(ins, field, alert)
    assert item["unit_type"] == "FIELD" and item["hazard"] is None and item["metric_name"] == "土壤pH"
    assert alert_view.type_label(item["kind"], item["unit_type"], item["hazard"]) == "土壤预警"
    assert error(handle(ins, alert, ["AERATOR_ON"]), 422) == "VALIDATION_FAILED"
    assert data(handle(ins, alert, ["IRRIGATE", "ADJUST_PH"]))["handling"] == "HANDLED"
    assert alert_view.type_label("WATER", "POND", None) == "水质预警"
    assert alert_view.type_label("WEATHER", None, "RAIN") == "暴雨预警"
    assert alert_view.type_label("DEVICE", "FIELD", None) == "设备离线"


def test_weather_measures_checked():
    """天气预警（Task 4 才会产生）处理时只能选天气措施；塘口水质预警照旧不校验。"""
    from huahai_iot_farm import alert_cases
    from huahai_iot_farm.repository import FarmError

    with pytest.raises(FarmError) as caught:
        alert_cases._check_measures({"kind": "WEATHER", "unit_type": None}, ["IRRIGATE"])
    assert caught.value.code == "VALIDATION_FAILED" and caught.value.status == 422
    alert_cases._check_measures({"kind": "WEATHER", "unit_type": None}, ["DRAIN", "REINFORCE"])
    alert_cases._check_measures({"kind": "WATER", "unit_type": "POND"}, ["IRRIGATE", "AERATOR_ON"])
    assert [alert_view.type_label("WEATHER", None, h) for h in ("RAIN", "WIND", "HEAT", "COLD")] == [
        "暴雨预警", "大风预警", "高温预警", "低温预警"]


def test_weather_scene_feeds_station_rows(ins, weather_metrics):
    """weather_scene（给 Task 4 用）：配好的气象站读数能经 farm.station_weather_rows 按基地读到。"""
    weather_station(ins)
    weather_rows(ins, 41104, [(6, "18.0"), (3, "12.5")])
    weather_rows(ins, 41101, [(4, "35.6")])
    now_ms = int(datetime.now(UTC).timestamp() * 1000)

    def read(tx):
        return tx.all(
            "SELECT frozen FROM farm.station_weather_rows(%s,%s,%s,%s::integer[]) ORDER BY observed_at_ms",
            (ins.station, now_ms - 3600_000, now_ms + 60_000, [41101, 41104]),
        )

    got = ins.repository().run(UUID(ins.s.ids.people["超管"]), UUID(ins.org), read)
    assert [(r["frozen"]["metric_code"], str(r["frozen"]["value"])) for r in got] == [
        (41104, "18.0"), (41101, "35.6"), (41104, "12.5")]
