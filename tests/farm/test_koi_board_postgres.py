"""锦鲤通道第 6 步：鱼池列表与鱼池看板接口。

前提：本地专用测试库已执行 next/041；夹具把演练公司临时改成锦鲤，结束改回水产养殖。
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from koi_fixtures import koi_clients, koi_company, koi_unit, owner  # noqa: F401
from test_farm_postgres import ORG_PATH, I, clients, command, database, post, unit  # noqa: F401

from huahai_iot_farm import koi_board
from huahai_iot_farm.koi_indicators import GROUP_TITLES, INDICATORS


def board_url(unit_id):
    return f"{ORG_PATH}/units/{unit_id}/koi/board"


def get_board(client, unit_id):
    response = client.get(board_url(unit_id))
    assert response.status_code == 200, response.text
    return response.json()["data"]


def get_pools(client):
    response = client.get(ORG_PATH + "/koi/pools")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def submit(client, unit_id, indicator, value):
    response = client.post(
        f"{ORG_PATH}/units/{unit_id}/koi/manual-readings",
        json={"command_id": str(uuid4()), "indicator": indicator, "value": value,
              "measured_at": datetime.now(UTC).isoformat()},
    )
    assert response.status_code == 201, response.text


def test_pools_and_board(koi_clients, koi_unit):
    pools = get_pools(koi_clients.farmer)
    assert pools["ranges_version"] == "2026-11-25.1"
    mine = next(p for p in pools["items"] if p["unit_id"] == koi_unit)
    assert mine["warn_count"] == 0 and mine["danger_count"] == 0 and mine["station_id"] and mine["name"]

    data = get_board(koi_clients.farmer, koi_unit)
    assert data["unit"]["unit_id"] == koi_unit and data["summary"] is None and data["notices"] == []
    assert [g["key"] for g in data["groups"]] == list(GROUP_TITLES)
    assert [g["title"] for g in data["groups"]] == list(GROUP_TITLES.values())
    keys = [i["key"] for g in data["groups"] for i in g["items"]]
    assert len(keys) == 18 and sorted(keys) == sorted(INDICATORS)
    assert data["can_submit_manual"] is True
    assert set(data["disease_risks"]) == {"version", "watch", "season", "temp_text", "note"}
    # 只看的成员能看看板，但不能填数
    viewer = get_board(koi_clients.viewer, koi_unit)
    assert viewer["can_submit_manual"] is False and viewer["can_configure_alert"] is False


def test_manual_kh_raises_notice_and_pool_count(koi_clients, koi_unit):
    submit(koi_clients.farmer, koi_unit, "kh", 40)
    data = get_board(koi_clients.farmer, koi_unit)
    notice = {"key": "kh", "level": "DANGER", "text": "KH 40 mg/L，偏离建议范围，pH 可能不稳。"}
    assert notice in data["notices"]
    kh = next(i for g in data["groups"] for i in g["items"] if i["key"] == "kh")
    assert kh["source"] == "MANUAL" and kh["state"] == "OK" and kh["level"] == "DANGER"
    mine = next(p for p in get_pools(koi_clients.farmer)["items"] if p["unit_id"] == koi_unit)
    assert mine["danger_count"] == 1 and mine["warn_count"] == 0


def test_probe_readings_reach_board(koi_clients, koi_unit, monkeypatch):
    """探头读数与 24 小时序列经装配进入看板（读数函数用替身，真实查询见上面两条用例）。"""
    now = datetime.now(UTC)

    def reading(value, age=60):
        return {"value": value, "observed_at": now - timedelta(seconds=age), "freshness_seconds": age,
                "display_seconds": 600, "gateway_id": str(uuid4()), "channel_id": "ch1"}

    probe = {41201: [reading(9)], 41202: [reading(8.5)], 41207: [reading(1.0)],
             41206: [reading(6.8, age=9000)]}
    monkeypatch.setattr(koi_board, "_probe_readings", lambda tx, unit_ids, now: {str(koi_unit): probe})
    monkeypatch.setattr(koi_board, "_day_series", lambda tx, unit_id, probe, now: {"ph": [7.6, 8.8]})
    data = get_board(koi_clients.farmer, koi_unit)
    items = {i["key"]: i for g in data["groups"] for i in g["items"]}
    assert items["do"]["state"] == "STALE" and items["do"]["level"] is None
    assert items["temp"]["source"] == "PROBE" and items["temp"]["level"] == "WARN"
    assert items["nh3"]["state"] == "OK" and items["ph_swing"]["level"] == "DANGER"
    assert [n["key"] for n in data["notices"]] == ["temp", "nh3", "ph_swing"]
    mine = next(p for p in get_pools(koi_clients.farmer)["items"] if p["unit_id"] == koi_unit)
    # 水温注意；pH 8.5 正常；非离子氨、氨氮 1.0 危险；日变化两项不计入列表（列表不取 24 小时序列）
    assert mine["warn_count"] == 1 and mine["danger_count"] == 2


def test_pools_reads_no_series_and_counts(koi_clients, koi_unit, monkeypatch):
    """鱼池列表不取 24 小时序列（取了就报错），注意 / 危险项数照最新读数与手工数计算。"""
    now = datetime.now(UTC)

    def reading(value):
        return {"value": value, "observed_at": now - timedelta(seconds=60), "freshness_seconds": 60,
                "display_seconds": 600, "gateway_id": str(uuid4()), "channel_id": "ch1"}

    probe = {41201: [reading(29)], 41202: [reading(7.5)], 41207: [reading(1.0)]}
    monkeypatch.setattr(koi_board, "_probe_readings", lambda tx, unit_ids, now: {str(koi_unit): probe})

    def no_series(*args, **kwargs):
        raise AssertionError("鱼池列表不应取序列")

    monkeypatch.setattr(koi_board, "_telemetry_rows", no_series)
    submit(koi_clients.farmer, koi_unit, "kh", 40)
    submit(koi_clients.farmer, koi_unit, "gh", 50)
    mine = next(p for p in get_pools(koi_clients.farmer)["items"] if p["unit_id"] == koi_unit)
    # 水温 29、GH 50、非离子氨 0.023 注意；氨氮 1.0、KH 40 危险
    assert mine["warn_count"] == 3 and mine["danger_count"] == 2


def test_pools_natural_name_order(clients, koi_clients):
    tag = str(uuid4())[:6]
    names = [f"锦鲤排序{tag}-10号", f"锦鲤排序{tag}-2号", f"锦鲤排序{tag}-1号"]
    for name in names:
        post(clients["admin"], "/units", command(group_id=I["group_id"], unit_type="POND", name=name))
    pools = get_pools(koi_clients.admin)["items"]
    listed = [p["name"] for p in pools if p["name"].startswith(f"锦鲤排序{tag}")]
    assert listed == [f"锦鲤排序{tag}-1号", f"锦鲤排序{tag}-2号", f"锦鲤排序{tag}-10号"]


def test_aquaculture_company_refused(clients):
    unit_id = unit(clients)
    for path in (ORG_PATH + "/koi/pools", board_url(unit_id), board_url(str(uuid4()))):
        response = clients["farmer"].get(path)
        assert response.status_code == 409 and response.json()["error"]["reason_code"] == "KOI_ONLY", path


def test_other_company_pool_not_found(koi_clients):
    group_id, unit_id = str(uuid4()), str(uuid4())
    with owner() as c:
        c.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
            "VALUES(%s,%s,%s,%s)",
            (group_id, I["other_organization_id"], I["other_station_id"], "锦鲤看板别家分组-" + group_id[:8]),
        )
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND',%s)",
            (unit_id, I["other_organization_id"], I["other_station_id"], group_id, "别家鱼池-" + unit_id[:8]),
        )
    response = koi_clients.admin.get(board_url(unit_id))
    assert response.status_code == 404, response.text
    assert all(p["unit_id"] != unit_id for p in get_pools(koi_clients.admin)["items"])


def test_real_series_query_runs(database, koi_clients, koi_unit, caplog):
    """不经替身：24 小时序列在真实库里能执行（没有数据时不给序列，也不记读数失败）。"""
    from huahai_iot_farm.local_fixture import LOCAL_PROFILES
    from huahai_iot_farm.repository import PostgresFarmRepository

    now = datetime.now(UTC)
    probe = {code: [{"value": 1.0, "observed_at": now, "freshness_seconds": 0, "display_seconds": 600,
                     "gateway_id": str(uuid4()), "channel_id": "ch1"}] for code in (41201, 41202)}

    def read(tx):
        return koi_board._day_series(tx, koi_unit, probe, now), koi_board._probe_readings(tx, [koi_unit], now)

    with caplog.at_level("WARNING", logger="huahai_iot_farm.koi_board"):
        repo = PostgresFarmRepository(database)
        series, latest = repo.run(LOCAL_PROFILES["farmer"], I["organization_id"], read)
    assert series == {} and latest == {}
    assert "query failed" not in caplog.text


def test_non_pond_unit_is_not_a_pool(clients, koi_clients):
    """鱼池只算塘（unit_type='POND'）：其他生产单元不进列表，看板 404。"""
    other = post(
        clients["admin"],
        "/units",
        command(group_id=I["group_id"], unit_type="OTHER", name="非塘单元-" + str(uuid4())[:8]),
    )["unit_id"]
    assert all(p["unit_id"] != other for p in get_pools(koi_clients.admin)["items"])
    response = koi_clients.admin.get(board_url(other))
    assert response.status_code == 404, response.text
    assert response.json()["error"]["reason_code"] == "RESOURCE_NOT_FOUND"


def test_non_pond_unit_in_aquaculture_company_still_koi_only(clients):
    other = post(
        clients["admin"],
        "/units",
        command(group_id=I["group_id"], unit_type="OTHER", name="非塘单元-" + str(uuid4())[:8]),
    )["unit_id"]
    response = clients["farmer"].get(board_url(other))
    assert response.status_code == 409 and response.json()["error"]["reason_code"] == "KOI_ONLY"
