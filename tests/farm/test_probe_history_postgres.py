"""探头换过盒子，历史仍是一条：后台、小程序、大屏、锦鲤和保险用的读取都接得上。

只在显式指定的本机审计库运行；换盒走真接口，读数按盒子当时的设置写进去。"""
# ruff: noqa: F401,F811

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import test_box_configuration_gap_143_postgres as boxes
from psycopg.types.json import Jsonb
from test_box_configuration_gap_143_postgres import FARM, Person
from test_box_configuration_gap_143_postgres import b as plain_boxes
from test_device_operations_postgres import DO, online, request, send, two_ports
from test_device_replacements_postgres import fresh, start
from test_koi_fast_series_045_postgres import store
from test_pond_maps_postgres import isolated_scene, maps_scene
from test_sensor_initialization_postgres import PREFIX, data

from huahai_iot.sensor_configuration import Template
from huahai_iot_admin import screen_ponds
from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_admin.sensor_catalog import canonical_template, template_sha256
from huahai_iot_farm import alert_cases, history_projection, koi_board, probe_history
from huahai_iot_farm import collection_repository as repo
from huahai_iot_farm.repository import Tx

MINUTE = timedelta(minutes=1)
SOURCE = ("gateway_id", "channel_id", "point_id", "metric_code", "physical_asset_id", "asset_id", "unit")


@pytest.fixture
def may_read(monkeypatch):
    monkeypatch.setattr(boxes, "BACKEND", [*boxes.BACKEND, "telemetry:read"])


@pytest.fixture
def b(may_read, plain_boxes):
    service = plain_boxes.s.service
    service.iot_reader = FarmIotReader(service.repository.connect_factory)
    return plain_boxes


def device(b, gateway, sensor=None, revision=None):
    """盒子设置里这只探头那一段（不给 sensor 就取第一只）。"""
    config = b.config(gateway, revision)
    devices = config["devices"]
    if sensor:
        asset = str(
            b.run(
                lambda tx: tx.one(
                    "SELECT technical_asset_id AS a FROM farm.sensor_channel_instances WHERE physical_asset_id=%s "
                    "AND gateway_id=%s ORDER BY created_at DESC LIMIT 1",
                    (sensor, gateway),
                )
            )["a"]
        )
        devices = [d for d in devices if d["asset_id"] == asset]
    return {**config, "devices": devices}


def put(b, gateway, at, value, sensor=None, revision=None, channel=0):
    config = device(b, gateway, sensor, revision)
    with b.owner() as c:
        return store(c, gateway, b.s.ids["a"], config, config["revision"], at, value, channel=channel)


def saved_at(b, gateway, at, revision=None):
    """盒子和它的设置在 at 就有了（读数要晚于设置才算数）。"""
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE farm.gateway_pond_targets SET recorded_at=least(recorded_at,%s) "
            "WHERE gateway_id=%s",
            (at, gateway),
        )
        for table, column, number in (
            ("farm.sensor_config_pond_targets", "recorded_at", "config_revision"),
            ("farm.sensor_channel_instances", "created_at", "config_revision"),
            ("iot.sensor_configuration_versions", "created_at", "revision"),
        ):
            c.execute(
                f"UPDATE {table} SET {column}=%s WHERE gateway_id=%s AND {number}=coalesce(%s,{number})",
                (at, gateway, revision),
            )


def move(b, sensor, target, at):
    """在 at 那一刻（过去）换到另一台盒子，两台盒子的设置也在那时存好。"""
    source = str(b.run(lambda tx: repo.current(tx, "SENSOR", sensor))["gateway_id"])
    b.move(sensor, target, late=(at - datetime.now(UTC)).total_seconds() / 60)
    for gateway in (target, source):
        assert data(b.resend(gateway), 201)["boxes"][0]["saved"]
        saved_at(b, gateway, at, b.config(gateway)["revision"])


@pytest.fixture
def swapped(b):
    """探头前半段在 source，后半段在 target；base 是两小时前。"""
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    source, [sensor] = b.filled(1)
    target, _ = b.filled(5)
    saved_at(b, source, base - MINUTE)
    saved_at(b, target, base - MINUTE)
    put(b, source, base, "6.1")
    put(b, source, base + 10 * MINUTE, "6.2")
    move(b, sensor, target, base + 30 * MINUTE)
    put(b, target, base + 40 * MINUTE, "6.3", sensor)
    put(b, target, base + 50 * MINUTE, "6.4", sensor)
    return SimpleNamespace(
        b=b,
        base=base,
        source=source,
        target=target,
        sensor=sensor,
        unit=b.ua,
        window={"time_from": (base - MINUTE).isoformat(), "time_to": (base + 60 * MINUTE).isoformat()},
    )


def admin_catalog(s, window=None, person=None):
    person = person or s.b.boss
    got = data(
        person.http.get(
            PREFIX + "/telemetry/channels",
            params={"station_id": s.b.s.ids["a"], "unit_id": s.unit, **(window or s.window)},
        )
    )
    return [row for row in got["items"] if row["physical_asset_id"] == s.sensor]


def admin_page(s, row, window=None, **more):
    return s.b.boss.http.get(
        PREFIX + "/telemetry/series",
        params={
            "station_id": s.b.s.ids["a"],
            "unit_id": s.unit,
            **(window or s.window),
            "metric_code": row["metric_code"],
            **{k: row[k] for k in ("gateway_id", "channel_id", "point_id", "physical_asset_id", "asset_id")},
            "output_unit": row["unit"],
            "unregistered_source": "false",
            "limit": 20,
            **more,
        },
    )


def values(rows):
    return [row["original"]["value_text"] for row in rows]


def same_source(rows, source):
    return all(all(row[k] == source[k] for k in SOURCE) for row in rows)


def test_admin_history_is_one_line_before_and_after_the_move(swapped):
    s = swapped
    [row] = admin_catalog(s)
    assert row["gateway_id"] == s.target
    first, last = (datetime.fromisoformat(row[k + "_observed_at"]) for k in ("first", "last"))
    assert (first, last) == (s.base, s.base + 50 * MINUTE)
    rows = data(admin_page(s, row))
    assert values(rows) == ["6.1", "6.2", "6.3", "6.4"] and same_source(rows, row)
    assert [r.get("recorded_gateway_id") for r in rows] == [s.source, s.source, None, None]
    # 只看换盒之前、只看换盒之后
    early = {"time_from": s.window["time_from"], "time_to": (s.base + 20 * MINUTE).isoformat()}
    [old] = admin_catalog(s, early)
    assert old["gateway_id"] == s.source and values(data(admin_page(s, old, early))) == ["6.1", "6.2"]
    late = {"time_from": (s.base + 35 * MINUTE).isoformat(), "time_to": s.window["time_to"]}
    assert values(data(admin_page(s, row, late))) == ["6.3", "6.4"]
    # 拿旧编号来查，也接得上
    assert values(data(admin_page(s, old))) == ["6.1", "6.2", "6.3", "6.4"]


def test_pages_cross_the_move_without_gap_or_repeat(swapped):
    s = swapped
    [row] = admin_catalog(s)
    seen, cursor = [], None
    while True:
        response = admin_page(s, row, limit=1, **({"cursor": cursor} if cursor else {}))
        seen += values(data(response))
        cursor = response.headers.get("X-Next-Cursor")
        if not cursor:
            break
    assert seen == ["6.1", "6.2", "6.3", "6.4"]


def test_miniapp_history_is_one_line_and_rows_match_the_source_asked(swapped):
    s = swapped
    path = f"{FARM}{s.b.org}/units/{s.unit}/iot/"
    got = data(s.b.boss.http.get(path + "channels", params=s.window))
    [row] = [r for r in got["items"] if r["physical_asset_id"] == s.sensor]
    source = {k: row[k] for k in SOURCE}
    pair = {"gateway_id": row["gateway_id"], "channel_id": row["channel_id"]}
    rows = data(
        s.b.boss.http.get(
            path + "series", params={**s.window, **pair, "source": json.dumps(source), "buckets": 48}
        )
    )["items"]
    assert [r["value"] for r in rows] == ["6.1", "6.2", "6.3", "6.4"]
    assert same_source(rows, row)  # 小程序逐条核对，有一条对不上就整条不显示
    # 地块页不带 source
    rows = data(s.b.boss.http.get(path + "series", params={**s.window, **pair, "buckets": 48}))["items"]
    assert [r["value"] for r in rows] == ["6.1", "6.2", "6.3", "6.4"]


def test_a_bucket_keeps_only_its_last_reading_across_the_move(swapped):
    s = swapped
    since, until = koi_board.to_ms(s.base), koi_board.to_ms(s.base + 60 * MINUTE)
    channel = device(s.b, s.target, s.sensor)["devices"][0]["channels"][0]["channel_id"]
    got = s.b.run(lambda tx: probe_history.unit_rows(tx, s.unit, DO, since, until, s.target, channel, 1))
    assert values(got) == ["6.4"]
    points = s.b.run(
        lambda tx: koi_board._telemetry_rows(tx, s.unit, DO, since, until, s.target, channel, 60)
    )
    assert values(points) == ["6.1", "6.2", "6.3", "6.4"]
    # 预警详情不知道是哪只探头：只有一只就接着画
    got = s.b.run(lambda tx: alert_cases._telemetry_rows(tx, s.unit, DO, since, until))
    assert values(got) == ["6.1", "6.2", "6.3", "6.4"]


def test_twice_moved_then_taken_off(swapped):
    s, b = swapped, swapped.b
    third, _ = b.filled(7)
    saved_at(b, third, s.base - MINUTE)
    move(b, s.sensor, third, s.base + 60 * MINUTE)
    put(b, third, s.base + 70 * MINUTE, "6.5", s.sensor)
    window = {**s.window, "time_to": (s.base + 100 * MINUTE).isoformat()}
    [row] = admin_catalog(s, window)
    assert row["gateway_id"] == third
    assert values(data(admin_page(s, row, window))) == ["6.1", "6.2", "6.3", "6.4", "6.5"]
    data(send(b, s.sensor, request(b, s.sensor)), 201)
    [row] = admin_catalog(s, window)
    assert values(data(admin_page(s, row, window))) == ["6.1", "6.2", "6.3", "6.4", "6.5"]


def test_a_different_probe_stays_its_own_line(swapped):
    s, b = swapped, swapped.b
    other = str(
        b.run(
            lambda tx: tx.one(
                "SELECT physical_asset_id AS p FROM farm.physical_sensor_assets WHERE origin_gateway_id=%s",
                (s.target,),
            )
        )["p"]
    )
    put(b, s.target, s.base + 45 * MINUTE, "9.9", other)
    got = data(
        b.boss.http.get(
            PREFIX + "/telemetry/channels", params={"station_id": b.s.ids["a"], "unit_id": s.unit, **s.window}
        )
    )["items"]
    assert sorted(r["physical_asset_id"] for r in got) == sorted([s.sensor, other])
    [row] = admin_catalog(s)
    assert "9.9" not in values(data(admin_page(s, row)))


def test_whoever_sees_one_pond_never_gets_the_other_ponds_part(b):
    """探头从 1 塘的盒子换到 2 塘的盒子：只管 2 塘的人只看到在 2 塘的那段，读数归塘不变。"""
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    source, [sensor] = b.filled(1)
    target, _ = b.filled(5, unit=b.ua2)
    saved_at(b, source, base - MINUTE)
    saved_at(b, target, base - MINUTE)
    put(b, source, base, "6.1")
    move(b, sensor, target, base + 30 * MINUTE)
    put(b, target, base + 40 * MINUTE, "6.3", sensor)
    window = {"time_from": (base - MINUTE).isoformat(), "time_to": (base + 60 * MINUTE).isoformat()}
    keeper = Person(b, "FARMER", unit=b.ua2)
    for person, unit, expected in (
        (b.boss, b.ua, ["6.1"]),
        (b.boss, b.ua2, ["6.3"]),
        (keeper, b.ua2, ["6.3"]),
    ):
        path = f"{FARM}{b.org}/units/{unit}/iot/"
        [row] = [
            r
            for r in data(person.http.get(path + "channels", params=window))["items"]
            if r["physical_asset_id"] == sensor
        ]
        assert row["gateway_id"] == (source if unit == b.ua else target)
        pair = {"gateway_id": row["gateway_id"], "channel_id": row["channel_id"], "buckets": 48}
        source = {k: row[k] for k in SOURCE}
        for exact in ({}, {"source": json.dumps(source)}):
            rows = data(person.http.get(path + "series", params={**window, **pair, **exact}))["items"]
            assert [r["value"] for r in rows] == expected
    path = f"{FARM}{b.org}/units/{b.ua}/iot/"
    assert keeper.http.get(path + "channels", params=window).status_code == 404


def test_replacing_the_box_keeps_the_line(b):
    old, [sensor] = b.filled(1)
    new = fresh(b)
    online(b, new)
    saved_at(b, old, datetime.now(UTC) - 2 * MINUTE)
    put(b, old, datetime.now(UTC) - timedelta(milliseconds=200), "6.1")
    data(start(b, old, new), 201)
    put(b, new, datetime.now(UTC), "6.2", sensor)
    s = SimpleNamespace(b=b, sensor=sensor, unit=b.ua)
    now = datetime.now(UTC)
    window = {"time_from": (now - timedelta(hours=1)).isoformat(), "time_to": (now + MINUTE).isoformat()}
    [row] = admin_catalog(s, window)
    assert row["gateway_id"] == new
    got = b.run(
        lambda tx: probe_history.unit_rows(
            tx,
            b.ua,
            DO,
            koi_board.to_ms(now - MINUTE),
            koi_board.to_ms(now + MINUTE),
            new,
            row["channel_id"],
            500,
        )
    )
    assert values(got) == ["6.1", "6.2"]


@pytest.mark.parametrize("state", ["BUILDING", "STALE", "UNAVAILABLE"])
def test_index_rebuilding_draws_only_the_box_asked(swapped, monkeypatch, state):
    """索引重算时，保险公司和大屏账号只画所查那台盒子的一段，不去扫整个基地的原始读数。"""
    s, b = swapped, swapped.b
    monkeypatch.setattr(
        history_projection,
        "read_catalog",
        lambda *args: {"state": state, "items": [], "reason_code": "HISTORY_INDEX_" + state},
    )
    asked, one = [], Tx.one

    def watched(tx, sql, params=()):
        asked.append(sql)
        return {"member": False} if "pond_map_member" in sql else one(tx, sql, params)

    channel = device(b, s.target, s.sensor)["devices"][0]["channels"][0]["channel_id"]
    since, until = koi_board.to_ms(s.base), koi_board.to_ms(s.base + 60 * MINUTE)

    def draw(tx):
        monkeypatch.setattr(Tx, "one", watched)
        return probe_history.unit_rows(tx, s.unit, DO, since, until, s.target, channel, 60)

    assert values(b.run(draw)) == ["6.3", "6.4"]
    assert not any("screen_pond_history_channels" in sql for sql in asked)


@pytest.mark.parametrize("member", [True, False], ids=["公司成员", "大屏幕账号"])
def test_screen_draws_one_line_but_never_an_unpublished_box(swapped, monkeypatch, member):
    s, b = swapped, swapped.b
    # 审计库没建历史索引，直接查原始读数
    missing = {"state": "UNAVAILABLE", "items": [], "reason_code": "HISTORY_INDEX_NOT_INSTALLED"}
    for name in ("read_catalog", "read_series"):
        monkeypatch.setattr(history_projection, name, lambda *args, **kwargs: missing)
    if not member:  # 大屏幕账号读不到探头登记，只能从历史目录里认
        one = Tx.one
        monkeypatch.setattr(probe_history, "_outputs", lambda tx, rows: {})
        monkeypatch.setattr(
            Tx,
            "one",
            lambda tx, sql, params=(): (
                {"member": False} if "pond_map_member" in sql else one(tx, sql, params)
            ),
        )
    station = SimpleNamespace(
        station_id=b.s.ids["a"], organization_id=b.org, data_truth="FIELD_UNVERIFIED", source_type="DEVICE"
    )
    who = (b.s.service, SimpleNamespace(user_id=b.boss.user), station, "published")
    window = {
        "start": datetime.fromisoformat(s.window["time_from"]),
        "end": datetime.fromisoformat(s.window["time_to"]),
    }

    def draw(refs):
        config = {"modules": ["trends"], "metric_codes": [], "channel_refs": refs}
        [row] = screen_ponds.history_channels(*who, config, s.unit, **window)["items"]
        got = screen_ponds.series(
            *who,
            config,
            s.unit,
            **window,
            gateway=row["gateway_id"],
            channel=row["channel_id"],
            point=row["point_id"],
            metric=DO,
            buckets=96,
            physical=row["physical_asset_id"],
            asset=row["asset_id"],
            output_unit=row["unit"],
        )
        return row, [item["value"] for item in got["items"]]

    row, drawn = draw([])
    assert row["gateway_id"] == s.target and drawn == ["6.1", "6.2", "6.3", "6.4"]
    row, drawn = draw([{"gateway_id": s.target, "channel_id": row["channel_id"]}])
    assert row["gateway_id"] == s.target and drawn == ["6.3", "6.4"]


def screen(b, unit, refs):
    """只发布了 refs 这几条通道的大屏：(塘口快照里的读数, 历史来源, 设备所在的盒子)。"""
    with b.owner() as c:  # 盒子都在线、设置都收到了
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE station_id=%s", (b.s.ids["a"],))
        c.execute(
            "UPDATE iot.sensor_configuration_state s SET sync_status='APPLIED',reported_revision=v.revision,"
            "reported_hash=v.payload_hash FROM iot.sensor_configuration_versions v "
            "WHERE v.gateway_id=s.gateway_id AND v.revision=s.desired_revision"
        )
    station = SimpleNamespace(
        station_id=b.s.ids["a"], organization_id=b.org, data_truth="FIELD_UNVERIFIED", source_type="DEVICE"
    )
    who = (b.s.service, SimpleNamespace(user_id=b.boss.user), station, "published")
    config = {"modules": ["metrics", "trends", "devices"], "metric_codes": [], "channel_refs": refs}
    got = screen_ponds.snapshot(*who, config, unit)
    return (
        {(row["gateway_id"], row["value"]) for row in got["observations"]},
        {row["gateway_id"] for row in got["history_channels"]},
        {row["gateway_id"] for row in got["devices"]},
    )


def ref(b, gateway, sensor):
    [one] = device(b, gateway, sensor)["devices"]
    return {"gateway_id": gateway, "channel_id": one["channels"][0]["channel_id"]}


@pytest.fixture
def no_index(monkeypatch):
    missing = {"state": "UNAVAILABLE", "items": [], "reason_code": "HISTORY_INDEX_NOT_INSTALLED"}
    for name in ("read_catalog", "read_series"):
        monkeypatch.setattr(history_projection, name, lambda *args, **kwargs: missing)


def test_published_channel_follows_the_probe_to_its_new_box(b, no_index):
    """大屏只发布了这一条：换盒后不用重新选，新读数照样显示；同盒子上没发布的仍不显示。"""
    old, [sensor, hidden] = b.filled(1, 2)
    new = fresh(b)
    online(b, new)
    refs = [ref(b, old, sensor)]
    data(start(b, old, new), 201)
    put(b, new, datetime.now(UTC), "6.2", sensor)
    put(b, new, datetime.now(UTC), "9.9", hidden)
    assert screen(b, b.ua, refs) == ({(new, "6.2")}, {new}, {new})
    assert refs == [{"gateway_id": old, "channel_id": refs[0]["channel_id"]}]  # 发布的配置不动


def test_published_channel_follows_the_probe_back_to_its_first_box(swapped, no_index):
    """甲 → 乙 → 甲：回到甲以后是新的通道编号，仍接着显示。"""
    s, b = swapped, swapped.b
    refs = [{"gateway_id": s.source, "channel_id": ref_of(b, s.source, s.sensor)}]
    move(b, s.sensor, s.source, s.base + 70 * MINUTE)
    assert ref(b, s.source, s.sensor) != refs[0]
    put(b, s.source, datetime.now(UTC), "6.5", s.sensor)
    assert (s.source, "6.5") in screen(b, b.ua, refs)[0]


def test_two_depths_of_one_probe_never_follow_each_other(b):
    """一只探头两个深度测同一项：只发布了浅的，换不换盒都不带出深的。"""
    first = canonical_template(b.template)
    [output] = first["outputs"]
    deep = {**first, "template_id": "depth-" + uuid4().hex[:8], "outputs": [output, {**output, "channel_key": "deep"}]}
    with b.owner() as c:
        model = Template.model_validate(deep)
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "INSERT INTO iot.sensor_template_versions(organization_id,template_id,version,manufacturer,model_name,"
            "protocol_type,canonical_template,template_hash,evidence_snapshot,sample_frames_snapshot,"
            "source_draft_id,published_by) SELECT organization_id,%s,version,manufacturer,'两个深度',protocol_type,"
            "%s,%s,evidence_snapshot,sample_frames_snapshot,source_draft_id,published_by "
            "FROM iot.sensor_template_versions WHERE organization_id=%s AND template_id=%s",
            (deep["template_id"], Jsonb(canonical_template(model)), template_sha256(model), b.org,
             b.template.template_id),
        )
    probe = b.probe(b.ua, 1, template=canonical_template(model))
    [shallow] = probe["channels"]
    probe["channels"] = [shallow, {**shallow, "channel_id": "ch-" + uuid4().hex, "channel_key": "deep"}]
    old = b.add()
    data(b.save(old, [probe]))
    sensor = b.physical(old, probe["asset_id"])
    refs = Jsonb([{"gateway_id": old, "channel_id": shallow["channel_id"]}])

    def followed():
        sql = "SELECT channel_id FROM farm.screen_followed_channels(%s,%s)"
        return [row["channel_id"] for row in b.run(lambda tx: tx.all(sql, (b.ua, refs)))]

    assert followed() == []
    new = fresh(b)
    online(b, new)
    data(start(b, old, new), 201)
    channels = {c["channel_key"]: c["channel_id"] for c in device(b, new, sensor)["devices"][0]["channels"]}
    assert len(channels) == 2 and followed() == [channels[shallow["channel_key"]]]


def test_published_channel_does_not_follow_to_another_pond(b, no_index):
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    source, [sensor] = b.filled(1)
    target, _ = b.filled(5, unit=b.ua2)
    for gateway in (source, target):
        saved_at(b, gateway, base - MINUTE)
    refs = [ref(b, source, sensor)]
    move(b, sensor, target, base + 30 * MINUTE)
    put(b, target, datetime.now(UTC), "6.3", sensor)
    assert screen(b, b.ua2, [])[0] == {(target, "6.3")}  # 全部通道都显示的大屏看得到
    for unit in (b.ua, b.ua2):
        readings, _, devices = screen(b, unit, refs)
        assert readings == set() and target not in devices


def test_published_channel_does_not_follow_to_a_different_probe(swapped, no_index):
    s, b = swapped, swapped.b
    refs = [ref(b, s.target, s.sensor)]
    data(send(b, s.sensor, request(b, s.sensor)), 201)  # 坏了取下，换上一只新的
    devices = b.config(s.target)["devices"]
    data(b.save(s.target, [*devices, b.probe(b.ua, 9)]))
    newer = b.config(s.target)["devices"][-1]
    put(b, s.target, datetime.now(UTC), "7.7", b.physical(s.target, newer["asset_id"]))
    assert "7.7" in {value for _, value in screen(b, b.ua, [])[0]}
    assert "7.7" not in {value for _, value in screen(b, b.ua, refs)[0]}


def test_following_needs_the_right_to_see_the_pond(swapped):
    s, b = swapped, swapped.b
    old = [{"gateway_id": s.source, "channel_id": ref_of(b, s.source, s.sensor)}]
    sql = "SELECT gateway_id::text AS g FROM farm.screen_followed_channels(%s,%s)"
    keeper = Person(b, "FARMER", unit=b.ua2)

    def ask(person=None):
        return [row["g"] for row in b.run(lambda tx: tx.all(sql, (b.ua, Jsonb(old))), person)]

    assert ask() == [s.target]
    assert ask(keeper) == []


def ref_of(b, gateway, sensor):
    return b.sql(
        "SELECT channel_id FROM farm.sensor_channel_instances WHERE gateway_id=%s AND physical_asset_id=%s "
        "ORDER BY created_at LIMIT 1",
        (gateway, sensor),
    )[0]["channel_id"]
