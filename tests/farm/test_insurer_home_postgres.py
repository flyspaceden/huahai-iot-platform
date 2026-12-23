"""保险首页汇总 GET /insurer/home（第 2 期 Task 7）：分组、状态（预警 / 离线）、三项主要读数，只算开了的种类。
读数函数 market_export.read_latest 用替身：先照常执行真实查询（证明替身事务里能跑），再补上本用例造的读数。
前提：本地专用测试库（已执行 070–074、155）。场景用 insurer_scene 的 ins。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from field_scene import make_field
from insurer_scene import grant, ins, scene  # noqa: F401
from people_scene import PREFIX, data, error, owner

HOME = PREFIX + "/insurer/home"


@pytest.fixture
def readings(monkeypatch):
    """{unit_id: [(metric_code, value_text, 多久以前[, 其余字段])]}；测试里往里填。"""
    from huahai_iot_farm import market_export

    fake: dict[str, list] = {}
    calls = []
    real = market_export.read_latest

    def read_latest(tx, unit_ids, metric_codes, *limit):
        calls.append((sorted(str(u) for u in unit_ids), sorted(metric_codes)))
        rows = list(real(tx, unit_ids, metric_codes, *limit))
        now = datetime.now(UTC)
        for unit in unit_ids:
            for code, value, ago, *extra in fake.get(str(unit), []):
                if code in metric_codes:
                    rows.append(
                        {
                            "unit_id": str(unit),
                            "metric_code": code,
                            "value_text": value,
                            "unit": None,
                            "observed_at": (now - ago).isoformat(),
                            **(extra[0] if extra else {}),
                        }
                    )
        return rows

    monkeypatch.setattr(market_export, "read_latest", read_latest)
    return SimpleNamespace(fake=fake, calls=calls)


def water_alert(org, unit, *, kind="WATER", condition="ACTIVE"):
    with owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (str(org),))
        station = c.execute(
            "SELECT station_id FROM farm.production_units WHERE unit_id=%s", (unit,)
        ).fetchone()
        c.execute(
            "INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,condition,handling,"
            "peak_value,last_value,threshold_text,opened_at) "
            "VALUES(%s,%s,%s,%s,41206,'WARNING',%s,'NONE','2.8','3.2','低于 4 mg/L',now()-interval '30 minutes')",
            (str(org), unit, station["station_id"], kind, condition),
        )


def other_company():
    """另一家养殖公司（一个基地一口塘），返回 (organization_id, unit_id)。"""
    org, station = uuid4(), uuid4()
    with owner() as c:
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
            (org, "保险首页乙" + org.hex[:6]),
        )
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'乙基地','AQUACULTURE')",
            (station, org, "INSH-" + station.hex[:12]),
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
        group = c.execute(
            "INSERT INTO farm.management_groups(organization_id,station_id,name) VALUES(%s,%s,'乙一组') "
            "RETURNING group_id",
            (org, station),
        ).fetchone()["group_id"]
        unit = c.execute(
            "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,'POND','乙1号塘') RETURNING unit_id",
            (org, station, group),
        ).fetchone()["unit_id"]
    return str(org), str(unit)


def units_of(home):
    return {str(u["unit_id"]): u for g in home["groups"] for u in g["units"]}


def test_home_groups_units_with_status_and_readings(ins, readings):  # noqa: F811
    grant(ins, [ins.pond_a], ["PROFILE", "READINGS", "DEVICES", "ALERTS"])
    grant(ins, [ins.pond_b], ["PROFILE"])
    water_alert(ins.org, ins.pond_a)
    readings.fake[ins.pond_a] = [
        (41202, "7.6", timedelta(minutes=5)),
        (41206, "5.0", timedelta(hours=2)),  # 同一指标较早的一路，不取
        (41206, "6.8", timedelta(minutes=3)),
        (41201, "25.1", timedelta(minutes=4)),
        (41207, "0.2", timedelta(minutes=4)),  # 不在三项里
    ]
    readings.fake[ins.pond_b] = [(41206, "9.9", timedelta(minutes=1))]  # 没开读数，不能出现

    home = data(ins.client.get(HOME))
    assert home["insurer"] == {"insurer_id": ins.insurer["insurer_id"], "name": ins.insurer["name"]}
    assert home["stats"] == {"units": 2, "alerting": 1, "offline": 0}
    assert len(home["groups"]) == 1
    group = home["groups"][0]
    assert str(group["organization"]["id"]) == ins.org and str(group["station"]["station_id"]) == ins.station
    a, b = units_of(home)[ins.pond_a], units_of(home)[ins.pond_b]
    assert a["status"] == "ALERTING" and a["offline"] is False
    assert [(r["metric_code"], r["value_text"]) for r in a["readings"]] == [
        (41206, "6.8"),
        (41201, "25.1"),
        (41202, "7.6"),
    ]
    assert [r["metric_name"] for r in a["readings"]] == ["溶解氧", "水温", "pH"]
    assert set(a["readings"][0]) == {"metric_code", "metric_name", "value_text", "unit"}
    assert b["status"] is None and b["offline"] is None and b["readings"] is None
    assert set(a) == {
        "unit_id",
        "name",
        "code",
        "unit_type",
        "categories",
        "valid_until",
        "status",
        "offline",
        "readings",
        "has_cameras",
    }
    # 读数只对开了“读数”/“设备状态”的塘查
    assert all(units == [ins.pond_a] for units, _ in readings.calls)


def test_home_counts_only_open_categories(ins, readings):  # noqa: F811
    west = ins.s.ids.units["west"][0]
    grant(ins, [ins.pond_a], ["PROFILE", "READINGS", "DEVICES", "ALERTS"])
    grant(ins, [ins.pond_b], ["PROFILE", "READINGS"])
    grant(ins, [west], ["PROFILE", "DEVICES", "ALERTS"])
    water_alert(ins.org, ins.pond_b)  # 没开“预警”，不算
    water_alert(ins.org, west)
    water_alert(ins.org, ins.pond_a, condition="RECOVERED")  # 已结束，不算
    readings.fake[ins.pond_a] = [(41206, "6.8", timedelta(hours=7)), (41207, "0.1", timedelta(hours=8))]
    readings.fake[west] = [(41201, "20.0", timedelta(hours=9))]

    home = data(ins.client.get(HOME))
    found = units_of(home)
    # 同时预警和离线：status 是 ALERTING，offline 仍为真，两个数都计入
    assert home["stats"] == {"units": 3, "alerting": 1, "offline": 2}
    assert found[ins.pond_a]["status"] == "OFFLINE" and found[ins.pond_a]["offline"] is True
    assert found[ins.pond_b]["status"] is None and found[ins.pond_b]["offline"] is None
    assert found[west]["status"] == "ALERTING" and found[west]["offline"] is True
    assert found[west]["readings"] is None  # 没开“读数”
    assert [r["metric_code"] for r in found[ins.pond_a]["readings"]] == [41206]  # 没有读数的那项不出现


def test_home_uses_only_good_device_readings(ins, readings):  # noqa: F811
    """与单塘读数接口同口径：只认来源为空或 DEVICE、质量为空或 GOOD、能转成有限数字的读数。"""
    grant(ins, [ins.pond_a, ins.pond_b], ["PROFILE", "READINGS", "DEVICES"])
    readings.fake[ins.pond_a] = [
        (41206, "0.0", timedelta(minutes=1), {"quality": "SUSPECT"}),  # 最新但不合格（探头脱水）
        (41206, "6.80", timedelta(minutes=20), {"quality": "GOOD", "source_type": "DEVICE"}),
        (41201, "NaN", timedelta(minutes=1)),
    ]
    readings.fake[ins.pond_b] = [(41206, "7.0", timedelta(minutes=1), {"source_type": "TEST_GENERATOR"})]

    found = units_of(data(ins.client.get(HOME)))
    assert [(r["metric_code"], r["value_text"]) for r in found[ins.pond_a]["readings"]] == [(41206, "6.8")]
    assert found[ins.pond_a]["offline"] is False and found[ins.pond_a]["status"] is None
    # 只有测试数据：不算有读数；一条合格读数都没有的塘不算离线（offline=false）
    assert found[ins.pond_b]["readings"] == []
    assert found[ins.pond_b]["offline"] is False and found[ins.pond_b]["status"] is None


def test_home_lists_every_company(ins, readings):  # noqa: F811
    """两家公司都有塘：两家都出现，各自的预警和读数都在（某家 operation 出错被吞成“跳过这家”会在这里暴露）。"""
    org_b, pond_c = other_company()
    grant(ins, [ins.pond_a], ["PROFILE", "READINGS", "DEVICES", "ALERTS"])
    grant(
        SimpleNamespace(**{**vars(ins), "org": org_b}), [pond_c], ["PROFILE", "READINGS", "DEVICES", "ALERTS"]
    )
    water_alert(ins.org, ins.pond_a)
    water_alert(org_b, pond_c)
    readings.fake[ins.pond_a] = [(41206, "6.8", timedelta(minutes=3))]
    readings.fake[pond_c] = [(41201, "22.0", timedelta(hours=7))]

    home = data(ins.client.get(HOME))
    listed = data(ins.client.get(PREFIX + "/insurer/units"))
    assert [str(g["organization"]["id"]) for g in home["groups"]] == [
        str(g["organization"]["id"]) for g in listed["groups"]
    ]
    assert {str(g["organization"]["id"]) for g in home["groups"]} == {ins.org, org_b}
    found = units_of(home)
    assert (
        found[ins.pond_a]["status"] == "ALERTING" and found[ins.pond_a]["readings"][0]["value_text"] == "6.8"
    )
    assert found[pond_c]["status"] == "ALERTING" and found[pond_c]["offline"] is True
    assert found[pond_c]["readings"][0]["value_text"] == "22"  # 经 _num 规范化
    assert home["stats"] == {"units": 2, "alerting": 2, "offline": 1}


def test_home_asks_once_per_category_and_keeps_categories_apart(ins, readings):  # noqa: F811
    """塘口和地块一起查，读数、设备状态各查一次；只授权了一类的单元，不会出现在另一类的查询里。"""
    from huahai_iot_farm import alert_settings

    field, other = make_field(ins), make_field(ins, name="荔枝二区")
    grant(ins, [ins.pond_a, field], ["PROFILE", "READINGS"])
    grant(ins, [ins.pond_b, other], ["PROFILE", "DEVICES"])
    for unit in (ins.pond_a, field):  # 两种指标都有：各自只显示自己那一类的
        readings.fake[unit] = [(41206, "6.8", timedelta(minutes=3)), (41302, "24.6", timedelta(minutes=3))]
    for unit in (ins.pond_b, other):  # 只有探头换算的氮：塘口照算，地块不算
        readings.fake[unit] = [(41307, "88", timedelta(hours=7))]

    found = units_of(data(ins.client.get(HOME)))
    assert [r["metric_code"] for r in found[ins.pond_a]["readings"]] == [41206]
    assert [r["metric_code"] for r in found[field]["readings"]] == [41302]
    assert found[ins.pond_a]["offline"] is None and found[field]["offline"] is None
    assert found[ins.pond_b]["offline"] is True and found[other]["offline"] is False
    assert found[ins.pond_b]["readings"] is None and found[other]["readings"] is None
    assert readings.calls == [
        (sorted([ins.pond_a, field]), [41201, 41202, 41206, 41301, 41302, 41303, 41304]),
        (sorted([ins.pond_b, other]), sorted(alert_settings._metric_lookup())),
    ]


def test_home_falls_back_to_batches_when_database_refuses(ins, readings, monkeypatch):  # noqa: F811
    """数据库不许一次查这么多指标（没执行过迁移 155 就是这样）：退回分批查，不会变成“一口离线的塘都没有”。"""
    from huahai_iot_farm import alert_settings, market_export

    many = {**alert_settings._metric_lookup(), **{90000 + n: {} for n in range(100)}}
    monkeypatch.setattr(alert_settings, "_metric_lookup", lambda: many)
    monkeypatch.setattr(market_export, "OVERVIEW_METRIC_LIMIT_155", 1000)  # 超过库里的上限，真被拒绝
    grant(ins, [ins.pond_a], ["PROFILE", "READINGS", "DEVICES"])
    readings.fake[ins.pond_a] = [(41206, "6.8", timedelta(hours=7))]

    found = units_of(data(ins.client.get(HOME)))
    assert found[ins.pond_a]["offline"] is True
    assert [r["value_text"] for r in found[ins.pond_a]["readings"]] == ["6.8"]
    assert [len(codes) for _, codes in readings.calls] == [3, len(many), len(many)]


def test_home_without_grants_is_empty_not_404(ins):  # noqa: F811
    home = data(ins.client.get(HOME))
    assert home["groups"] == [] and home["stats"] == {"units": 0, "alerting": 0, "offline": 0}
    assert home["insurer"]["insurer_id"] == ins.insurer["insurer_id"]
    assert error(ins.farm.get(HOME), 404) == "RESOURCE_NOT_FOUND"
