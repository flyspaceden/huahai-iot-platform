"""设备中心：探头的数据状态按这只探头自己的通道算，不借盒子的最后数据时间（不连数据库）。"""

from datetime import UTC, datetime, timedelta

import pytest

from huahai_iot_farm import device_board

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
GATEWAY = "07ffd967-6a57-4649-b0dc-1875e2823121"
OTHER_GATEWAY = "11111111-2222-4333-8444-555555555555"
WEATHER_PHYSICAL = "9920046c-0000-4000-8000-000000000006"
WEATHER_TECHNICAL = "713e006d-0000-4000-8000-000000000006"
WATER_PHYSICAL = "aaaa0001-0000-4000-8000-000000000001"
WATER_TECHNICAL = "bbbb0001-0000-4000-8000-000000000001"
INSTALLED_AT = NOW - timedelta(days=3)
DEPLOYMENT = {"unit_id": "unit-1", "unit_name": "1 号塘", "station_id": "station-1",
              "valid_from": (NOW - timedelta(days=5)).isoformat()}


def gateway_row(gateway=GATEWAY):
    return {"kind": "GATEWAY", "equipment_id": gateway, "gateway_id": gateway, "name": "新盒子",
            "current_deployment": DEPLOYMENT, "current_installation": None}


def sensor_row(physical, technical, address, gateway=GATEWAY):
    return {
        "kind": "SENSOR", "equipment_id": physical, "gateway_id": gateway, "name": f"探头{address}",
        "physical_asset_id": physical, "current_deployment": DEPLOYMENT,
        "current_installation": {"gateway_id": gateway, "technical_asset_id": technical,
                                 "modbus_address": address, "bus_id": "rs485", "valid_from": INSTALLED_AT},
    }


class FakeTx:
    org = "org-1"

    def __init__(self, gateway_last, probe_last):
        self.gateway_last, self.probe_last, self.queries = gateway_last, probe_last, []

    def permissions(self):
        return {device_board.COMPANY_VIEW}

    def all(self, sql, params=()):
        self.queries.append(sql)
        if "farm.device_probe_last_data" in sql:
            return [r for r in self.probe_last if r["gateway_id"] in params[0]]
        if "farm.device_last_data" in sql:
            return [r for r in self.gateway_last if r["gateway_id"] in params[0]]
        if "farm.device_work_orders" in sql:
            return []
        raise AssertionError(sql)


@pytest.fixture
def scene(monkeypatch):
    rows = {"GATEWAY": [gateway_row()], "SENSOR": [
        sensor_row(WATER_PHYSICAL, WATER_TECHNICAL, 1), sensor_row(WEATHER_PHYSICAL, WEATHER_TECHNICAL, 6),
    ]}
    monkeypatch.setattr(device_board.collection, "equipment", lambda tx, kind: {"items": rows[kind]})
    monkeypatch.setattr(device_board, "_pending_changes", lambda tx, sensors: {})
    monkeypatch.setattr(device_board, "_sensor_name", lambda tx, row, models: row["name"])
    return rows


def board(gateway_last, probe_last, now=NOW):
    tx = FakeTx(gateway_last, probe_last)
    return {i["device_id"]: i for i in device_board.devices(tx, now=now)["items"]}, tx


def fresh_gateway(age=timedelta(minutes=1)):
    return [{"gateway_id": GATEWAY, "last_seen_at": NOW - age, "last_observed_at": NOW - age}]


def probe(technical, age, physical=None, gateway=GATEWAY):
    return {"gateway_id": gateway, "technical_asset_id": technical, "physical_asset_id": physical,
            "last_observed_at": NOW - age}


def test_probe_without_own_data_is_no_data_even_if_box_and_sibling_are_fresh(scene):
    items, _ = board(fresh_gateway(), [probe(WATER_TECHNICAL, timedelta(minutes=2), WATER_PHYSICAL)])
    weather = items[WEATHER_PHYSICAL]
    assert weather["data_status"] == "NO_DATA" and weather["last_data_at"] is None
    assert weather["data_status_label"] == "从未收到数据"
    assert items[WATER_PHYSICAL]["data_status"] == "NORMAL"
    assert items[GATEWAY]["data_status"] == "NORMAL"  # 盒子行照旧按盒子算


def test_probe_does_not_fall_back_to_box_last_seen(scene):
    # 盒子只有心跳（last_seen_at 很新）、从没有数据：探头仍是“从未收到数据”，盒子按 last_seen_at 正常
    items, _ = board([{"gateway_id": GATEWAY, "last_seen_at": NOW, "last_observed_at": None}], [])
    assert items[GATEWAY]["data_status"] == "NORMAL" and items[GATEWAY]["last_data_at"] == NOW
    assert items[WEATHER_PHYSICAL]["data_status"] == "NO_DATA"
    assert items[WATER_PHYSICAL]["data_status"] == "NO_DATA"


@pytest.mark.parametrize(
    ("age", "status"),
    [(timedelta(minutes=5), "NORMAL"), (timedelta(hours=2), "DELAYED"), (timedelta(hours=7), "OFFLINE")],
)
def test_probe_status_follows_its_own_last_data(scene, age, status):
    items, _ = board(fresh_gateway(), [probe(WEATHER_TECHNICAL, age, WEATHER_PHYSICAL)])
    assert items[WEATHER_PHYSICAL]["data_status"] == status
    assert items[WEATHER_PHYSICAL]["last_data_at"] == NOW - age
    assert items[GATEWAY]["data_status"] == "NORMAL"


def test_probe_matches_current_gateway_technical_and_physical_id(scene):
    rows = [
        # 换盒前在别的盒子上的旧数据（同一技术编号）：不算
        probe(WEATHER_TECHNICAL, timedelta(minutes=1), WEATHER_PHYSICAL, gateway=OTHER_GATEWAY),
        # 同盒同技术编号，但冻结的实物编号是另一只探头（之前占过这个位置）：不算
        probe(WEATHER_TECHNICAL, timedelta(minutes=1), "cccc0000-0000-4000-8000-000000000000"),
    ]
    scene["GATEWAY"].append(gateway_row(OTHER_GATEWAY))
    items, _ = board(fresh_gateway(), rows)
    assert items[WEATHER_PHYSICAL]["data_status"] == "NO_DATA"
    # 读数没带实物编号（未纳管的旧数据）时按盒子 + 技术编号认；多行取最新
    rows += [probe(WEATHER_TECHNICAL, timedelta(hours=3)), probe(WEATHER_TECHNICAL, timedelta(minutes=10),
                                                                 WEATHER_PHYSICAL)]
    items, _ = board(fresh_gateway(), rows)
    assert items[WEATHER_PHYSICAL]["data_status"] == "NORMAL"
    assert items[WEATHER_PHYSICAL]["last_data_at"] == NOW - timedelta(minutes=10)


def test_summary_counts_follow_probe_status(scene):
    tx = FakeTx(fresh_gateway(), [probe(WATER_TECHNICAL, timedelta(minutes=2), WATER_PHYSICAL)])
    summary = device_board.devices(tx, now=NOW)["summary"]
    assert summary["NORMAL"] == 2 and summary["NO_DATA"] == 1
    # 盒子一次、探头一次，与探头数无关
    assert sum("device_probe_last_data" in q for q in tx.queries) == 1
    assert sum("farm.device_last_data" in q for q in tx.queries) == 1


def test_no_probe_query_without_sensors(scene):
    scene["SENSOR"].clear()
    items, tx = board(fresh_gateway(), [])
    assert items[GATEWAY]["data_status"] == "NORMAL"
    assert not any("device_probe_last_data" in q for q in tx.queries)


def statuses(items):
    return {key: item["data_status"] for key, item in items.items()}


def test_readings_before_installation_do_not_count(scene):
    """同盒同位置换了新探头 / 拆下再装回：安装之前的读数（即使冻结的是这只探头）不算，安装后没有读数 → 从未收到数据。"""
    before = NOW - INSTALLED_AT + timedelta(minutes=1)
    rows = [probe(WEATHER_TECHNICAL, before), probe(WATER_TECHNICAL, before, WATER_PHYSICAL)]
    items, _ = board(fresh_gateway(), rows)
    assert statuses(items) == {GATEWAY: "NORMAL", WATER_PHYSICAL: "NO_DATA", WEATHER_PHYSICAL: "NO_DATA"}
    # 安装之后有一条读数 → 按它算
    rows.append(probe(WEATHER_TECHNICAL, timedelta(minutes=4), WEATHER_PHYSICAL))
    items, _ = board(fresh_gateway(), rows)
    assert statuses(items) == {GATEWAY: "NORMAL", WATER_PHYSICAL: "NO_DATA", WEATHER_PHYSICAL: "NORMAL"}
    assert items[WEATHER_PHYSICAL]["last_data_at"] == NOW - timedelta(minutes=4)


def test_box_moved_pond_readings_only_before_move_are_no_data(scene):
    """盒子整体换塘（探头安装记录不变）：换塘前在旧塘的读数不算到新塘。"""
    moved_at = NOW - timedelta(hours=1)
    for row in scene["GATEWAY"] + scene["SENSOR"]:
        row["current_deployment"] = {**DEPLOYMENT, "unit_id": "unit-2", "valid_from": moved_at}
    rows = [probe(WEATHER_TECHNICAL, timedelta(hours=1, minutes=5), WEATHER_PHYSICAL),
            probe(WATER_TECHNICAL, timedelta(hours=2))]
    items, _ = board(fresh_gateway(), rows)
    assert statuses(items) == {GATEWAY: "NORMAL", WATER_PHYSICAL: "NO_DATA", WEATHER_PHYSICAL: "NO_DATA"}
    rows.append(probe(WATER_TECHNICAL, timedelta(minutes=50)))  # 换塘后的读数照常算
    items, _ = board(fresh_gateway(), rows)
    assert statuses(items) == {GATEWAY: "NORMAL", WATER_PHYSICAL: "DELAYED", WEATHER_PHYSICAL: "NO_DATA"}


def test_physical_id_compared_as_uuid_regardless_of_case(scene):
    rows = [probe(WEATHER_TECHNICAL, timedelta(minutes=1), "{" + WEATHER_PHYSICAL.upper() + "}")]
    items, _ = board(fresh_gateway(), rows)
    assert items[WEATHER_PHYSICAL]["data_status"] == "NORMAL"
    scene["SENSOR"][1]["equipment_id"] = WEATHER_PHYSICAL.upper()
    items, _ = board(fresh_gateway(), [probe(WEATHER_TECHNICAL, timedelta(minutes=1), WEATHER_PHYSICAL)])
    assert items[WEATHER_PHYSICAL.upper()]["data_status"] == "NORMAL"
