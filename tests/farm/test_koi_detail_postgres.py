"""锦鲤通道第 7 步：指标详情接口。

前提：本地专用测试库已执行 next/041；夹具把演练公司临时改成锦鲤，结束改回水产养殖。
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from koi_fixtures import koi_clients, koi_company, koi_unit, owner  # noqa: F401
from test_farm_postgres import ORG_PATH, I, clients, database, unit  # noqa: F401

from huahai_iot_farm import koi_board

GATEWAY = str(uuid4())


def detail_url(unit_id, key, range_key=None):
    url = f"{ORG_PATH}/units/{unit_id}/koi/indicators/{key}"
    return url + (f"?range={range_key}" if range_key else "")


def get_detail(client, unit_id, key, range_key=None):
    response = client.get(detail_url(unit_id, key, range_key))
    assert response.status_code == 200, response.text
    return response.json()["data"]


def submit(client, unit_id, indicator, value, measured_at=None):
    response = client.post(
        f"{ORG_PATH}/units/{unit_id}/koi/manual-readings",
        json={"command_id": str(uuid4()), "indicator": indicator, "value": value,
              "measured_at": (measured_at or datetime.now(UTC)).isoformat()},
    )
    assert response.status_code == 201, response.text


def fake_probe(monkeypatch, unit_id, codes=(41206,)):
    """探头最新读数用替身：各指标一路探头，1 分钟前采到。"""
    now = datetime.now(UTC)
    probe = {code: [{"value": 7.0, "observed_at": now - timedelta(minutes=1), "freshness_seconds": 60,
                     "display_seconds": 600, "gateway_id": GATEWAY, "channel_id": f"ch-{code}"}]
             for code in codes}
    monkeypatch.setattr(koi_board, "_probe_readings", lambda tx, unit_ids, now: {str(unit_id): probe})


def fake_rows(monkeypatch, value=7.0):
    """分段序列用替身：照 farm.iot_unit_telemetry 的行格式，每段一个读数（落在段中间）。

    返回的列表记下每次调用的参数。
    """
    calls = []

    def rows(tx, unit_id, code, since_ms, until_ms, gateway_id, channel_id, buckets):
        calls.append({"code": code, "since": since_ms, "until": until_ms, "buckets": buckets,
                      "gateway_id": gateway_id, "channel_id": channel_id})
        step = (until_ms - since_ms) / buckets
        return [
            {"metric_code": code, "gateway_id": gateway_id, "channel_id": channel_id,
             "observed_at": datetime.fromtimestamp((since_ms + step * (i + 0.5)) / 1000, UTC).isoformat(),
             "original": {"value_text": str(value), "quality": "GOOD", "source_type": "DEVICE"}}
            for i in range(buckets)
        ]

    monkeypatch.setattr(koi_board, "_telemetry_rows", rows)
    return calls


def test_probe_indicator_detail(koi_clients, koi_unit, monkeypatch):
    fake_probe(monkeypatch, koi_unit)
    calls = fake_rows(monkeypatch)
    data = get_detail(koi_clients.farmer, koi_unit, "do", "7d")
    indicator = {"key": "do", "name": "溶解氧", "unit": "mg/L", "group": "core", "kind": "PROBE"}
    assert data["indicator"] == indicator
    assert data["range"] == "7d" and data["current"]["source"] == "PROBE"
    assert 0 < len(data["series"]) <= 84 and data["manual_points"] == []
    assert calls[0]["buckets"] == 84 and calls[0]["code"] == 41206
    assert data["alert_target"] == {"gateway_id": GATEWAY, "channel_id": "ch-41206"}
    stats = data["day_stats"]
    assert stats["mean"] == 7.0 and stats["spread"] == 0
    assert stats["vs_prev_hour"] == 0 and stats["vs_yesterday"] == 0 and stats["vs_last_week"] == 0
    assert [i["key"] for i in data["related"]] == ["temp", "ph", "tan", "nitrite"]
    assert set(data["texts"]) == {"intro", "effect", "action"} and all(data["texts"].values())
    assert data["alert_line"] is None
    assert data["bands"][0] == {"level": "GREAT", "low": 8, "high": None}
    assert data["can_submit_manual"] is True


def test_range_and_key_validation(koi_clients, koi_unit):
    response = koi_clients.farmer.get(detail_url(koi_unit, "do", "2d"))
    assert response.status_code == 422 and response.json()["error"]["reason_code"] == "VALIDATION_FAILED"
    response = koi_clients.farmer.get(detail_url(koi_unit, "nope"))
    assert response.status_code == 404 and response.json()["error"]["reason_code"] == "RESOURCE_NOT_FOUND"
    data = get_detail(koi_clients.farmer, koi_unit, "do")
    assert data["range"] == "1d" and data["bands"][0] == {"level": "GREAT", "low": 8, "high": None}
    # 没接探头：没有曲线、没有当天分析、没有跳转目标
    assert data["series"] == [] and data["day_stats"] is None and data["alert_target"] is None
    assert data["current"]["state"] == "NOT_CONNECTED"


def test_manual_indicator_points(koi_clients, koi_unit):
    now = datetime.now(UTC)
    submit(koi_clients.farmer, koi_unit, "kh", 120, now - timedelta(hours=3))
    submit(koi_clients.farmer, koi_unit, "kh", 40, now - timedelta(minutes=5))
    data = get_detail(koi_clients.farmer, koi_unit, "kh")
    assert [p["v"] for p in data["manual_points"]] == [120, 40]
    assert data["series"] == [] and data["day_stats"] is None and data["alert_target"] is None
    assert data["current"]["source"] == "MANUAL" and data["current"]["level"] == "DANGER"
    assert data["alert_line"] is None
    # 只看的成员能看详情，但不能填数、不能改预警线
    viewer = get_detail(koi_clients.viewer, koi_unit, "kh")
    assert viewer["can_submit_manual"] is False and viewer["can_configure_alert"] is False


def test_alert_line_from_unit_alert_items(koi_clients, koi_unit):
    with owner() as c:
        c.execute(
            "INSERT INTO farm.alert_items(organization_id,unit_id,metric_code,enabled,warn_low,warn_high,"
            "sustain_minutes)"
            " VALUES(%s,%s,41206,true,5,NULL,10)",
            (I["organization_id"], koi_unit),
        )
        c.execute(
            "INSERT INTO farm.alert_items(organization_id,unit_id,metric_code,enabled,warn_low,warn_high,"
            "sustain_minutes)"
            " VALUES(%s,%s,41201,false,4,30,10)",
            (I["organization_id"], koi_unit),
        )
    assert get_detail(koi_clients.farmer, koi_unit, "do")["alert_line"] == {"low": 5.0, "high": None}
    # 没开启的预警不画线
    assert get_detail(koi_clients.farmer, koi_unit, "temp")["alert_line"] is None


def test_nh3_and_swing_series(koi_clients, koi_unit, monkeypatch):
    fake_probe(monkeypatch, koi_unit, codes=(41201, 41202, 41207))
    calls = fake_rows(monkeypatch, value=1.0)
    nh3 = get_detail(koi_clients.farmer, koi_unit, "nh3", "3d")
    assert 0 < len(nh3["series"]) <= 72 and nh3["alert_target"] is None and nh3["alert_line"] is None
    assert nh3["day_stats"] is not None
    assert {c["code"] for c in calls} == {41201, 41202, 41207}
    calls.clear()
    swing = get_detail(koi_clients.farmer, koi_unit, "ph_swing", "7d")
    # 每天一个点（值都一样，波动为 0），不超过 7 天 + 跨日的 1 天
    assert 6 <= len(swing["series"]) <= 8 and all(p["v"] == 0 for p in swing["series"])
    assert swing["day_stats"] is None
    assert get_detail(koi_clients.farmer, koi_unit, "ph_swing", "1d")["series"] == []


def test_aquaculture_company_refused(clients):
    unit_id = unit(clients)
    paths = (detail_url(unit_id, "do"), detail_url(unit_id, "nope"), detail_url(str(uuid4()), "do", "2d"))
    for path in paths:
        response = clients["farmer"].get(path)
        assert response.status_code == 409 and response.json()["error"]["reason_code"] == "KOI_ONLY", path


def test_real_series_queries_run(koi_clients, koi_unit, monkeypatch, caplog):
    """不经序列替身：各时间范围、非离子氨与日波动的取数在真实库里能执行（没有数据时为空，也不记读数失败）。"""
    fake_probe(monkeypatch, koi_unit, codes=(41201, 41202, 41206, 41207))
    with caplog.at_level("WARNING", logger="huahai_iot_farm.koi_board"):
        for key, range_key in (("do", "1d"), ("do", "30d"), ("nh3", "7d"), ("temp_swing", "30d")):
            data = get_detail(koi_clients.farmer, koi_unit, key, range_key)
            assert data["series"] == [] and data["day_stats"] is None, (key, range_key)
    assert "query failed" not in caplog.text


def test_one_day_detail_reads_series_once(koi_clients, koi_unit, monkeypatch):
    """1 天范围：曲线由当天分析的 294 段重新分段得到。溶解氧 2 次取数（当天 + 上周同一时刻），
    非离子氨 6 次（三路 × 2）；非日变化指标不取水温 / pH 的 24 小时序列。"""
    fake_probe(monkeypatch, koi_unit, codes=(41201, 41202, 41206, 41207))
    calls = fake_rows(monkeypatch, value=1.0)
    data = get_detail(koi_clients.farmer, koi_unit, "do", "1d")
    assert len(calls) == 2 and [c["buckets"] for c in calls] == [294, 12]
    assert 40 <= len(data["series"]) <= 48 and data["day_stats"] is not None
    assert [i["key"] for i in data["related"]] == ["temp", "ph", "tan", "nitrite"]
    calls.clear()
    nh3 = get_detail(koi_clients.farmer, koi_unit, "nh3", "1d")
    assert len(calls) == 6 and sorted(c["buckets"] for c in calls) == [12, 12, 12, 294, 294, 294]
    assert 40 <= len(nh3["series"]) <= 48 and nh3["day_stats"] is not None
    calls.clear()
    # 日变化指标本身仍要 24 小时序列（水温、pH 各一次）
    swing = get_detail(koi_clients.farmer, koi_unit, "temp_swing", "1d")
    assert len(calls) == 2 and swing["current"]["state"] == "OK"
