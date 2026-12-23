"""只使用任务库内独立UUID目录；不seed canonical，不迁移，不访问真实设备。"""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401

from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_farm.permissions import PERMISSION_CODES


def get(client, base, path, **params):
    response = client.get(base + path, params=params)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def put(client, base, path, version, **values):
    body = {"client_command_id": str(uuid4()), "expected_version": version, **values}
    response = client.put(base + path, json=body)
    assert response.status_code == 200, response.text
    return response.json()["data"], body


def member(c, org, user):
    return str(
        c.execute(
            "SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (org, user),
        ).fetchone()[0]
    )


def scope_a(c, ids, membership):
    c.execute(
        "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) VALUES(%s,%s,%s,%s)",
        (ids["org"], membership, ids["ua"], ids["user"]),
    )


def only(c, ids, membership, permissions):
    for permission in PERMISSION_CODES:
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by) VALUES(%s,%s,%s,%s,%s) ON CONFLICT(membership_id,permission_code) DO UPDATE SET allowed=excluded.allowed",
            (ids["org"], membership, permission, permission in permissions, ids["user"]),
        )
    c.execute("UPDATE farm.company_memberships SET version=version+1 WHERE membership_id=%s", (membership,))


def test_responsibilities_follows_cas_replay_scope_revocation_and_cross_company(request):
    ids, owner_path, _, clients, base, _, _ = request.getfixturevalue("isolated_scene")
    admin, peer = clients
    with psycopg.connect(owner_path.read_text()) as c:
        membership = member(c, ids["org"], ids["peer"])
    path = "/members/" + membership + "/responsibilities"
    assigned, command = put(admin, base, path, 0, unit_ids=[ids["ua"], ids["ub"]])
    assert assigned["version"] == 1
    replay = admin.put(base + path, json=command)
    assert replay.status_code == 200 and replay.json()["data"]["replayed"]
    stale = admin.put(base + path, json={**command, "client_command_id": str(uuid4())})
    assert stale.status_code == 409
    assert peer.get(base + path).status_code == 403
    assert get(peer, base, "/overview", scope="RESPONSIBLE")["coverage"]["selected_unit_count"] == 0, (
        "responsibility never grants viewing scope"
    )
    with psycopg.connect(owner_path.read_text()) as c:
        scope_a(c, ids, membership)
    assert get(peer, base, "/overview", scope="RESPONSIBLE")["coverage"]["selected_unit_count"] == 1
    followed, _ = put(peer, base, "/me/follows", 0, unit_ids=[ids["ua"]])
    assert followed["version"] == 1
    denied = peer.put(
        base + "/me/follows",
        json={"client_command_id": str(uuid4()), "expected_version": 1, "unit_ids": [ids["ub"]]},
    )
    assert denied.status_code == 404
    assert peer.get(base + "/overview", params={"unit_id": ids["ub"]}).status_code == 404
    assert peer.get(base.replace(ids["org"], str(uuid4())) + "/overview").status_code == 403
    with psycopg.connect(owner_path.read_text()) as c:
        c.execute("UPDATE farm.member_scopes SET valid_until=now() WHERE membership_id=%s", (membership,))
    assert get(peer, base, "/me/follows")["unit_ids"] == []
    assert get(peer, base, "/overview", scope="FOLLOWING")["coverage"]["selected_unit_count"] == 0
    with psycopg.connect(owner_path.read_text()) as c:
        assert c.execute(
            "SELECT unit_ids FROM farm.member_follows WHERE membership_id=%s", (membership,)
        ).fetchone()[0] == [UUID(ids["ua"])], "revocation hides, does not destroy the saved preference"


def test_overview_settings_order_and_photo_only_counts_are_independent_of_pond_scope(request):
    ids, owner_path, _, clients, base, _, photo = request.getfixturevalue("isolated_scene")
    admin, peer = clients
    initial = get(admin, base, "/overview-settings")
    assert initial["version"] == 0 and initial["metric_codes"] == [41206, 41201, 41202, 41207]
    configured, command = put(admin, base, "/overview-settings", 0, metric_codes=[41207, 41206])
    assert configured["metric_codes"] == [41207, 41206] and configured["version"] == 1
    assert admin.put(base + "/overview-settings", json=command).json()["data"]["replayed"]
    today = datetime.now(UTC).isoformat()
    photo(today, "a")
    photo(today)
    with psycopg.connect(owner_path.read_text()) as c:
        membership = member(c, ids["org"], ids["peer"])
        only(c, ids, membership, {"photos.read"})
    response = get(peer, base, "/overview", limit=1)
    assert response["modules"]["photos"]["today_count"] == 1
    assert response["modules"]["photos"]["unarchived_count"] == 1
    assert response["coverage"]["selected_unit_count"] == 0 and response["units"]["items"] == []
    assert response["modules"]["production"]["state"] == "FORBIDDEN"
    assert response["modules"]["production"]["today_feed_kg"] is None
    assert response["modules"]["alerts"]["total"] is None
    assert (
        peer.put(
            base + "/overview-settings",
            json={**command, "client_command_id": str(uuid4()), "expected_version": 1},
        ).status_code
        == 403
    )


def test_set_read_keeps_each_probe_and_preserves_legacy_alerts_outside_current_counts(request):
    ids, owner_path, connect, clients, base, _, _ = request.getfixturevalue("isolated_scene")
    admin, peer = clients
    admin.app.state.farm_service.iot_reader = FarmIotReader(connect)
    key = uuid4().hex
    operator, gateway, point1, point2, extra_unit = [uuid4() for _ in range(5)]
    now = datetime.now(UTC)
    with psycopg.connect(owner_path.read_text()) as c:
        c.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash) VALUES(%s,%s,'Independent overview fixture','$argon2id$unusable-fixture')",
            (operator, key),
        )
        c.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no) VALUES(%s,%s,%s,%s,%s)",
            (gateway, ids["a"], key, key, key),
        )
        c.execute(
            "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version,valid_from,created_by) VALUES(%s,1,%s,'independent-test',now()-interval '1 day',%s)",
            (gateway, uuid4().hex + uuid4().hex, operator),
        )
        c.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) VALUES(%s,%s,%s,%s,'POND','Independent shared-binding pond')",
            (extra_unit, ids["org"], ids["a"], ids["ga"]),
        )
        devices = []
        for index, point in enumerate([point1, point2], 1):
            c.execute(
                "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
                (point, ids["a"], key + str(index), operator),
            )
            c.execute(
                "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from) VALUES(%s,%s,%s,%s,%s)",
                (ids["org"], ids["a"], ids["ua"], point, now - timedelta(days=1)),
            )
            devices.append(
                {
                    "asset_id": key + str(index),
                    "point_id": str(point),
                    "enabled": True,
                    "bus_id": "rs485-1",
                    "modbus_address": index,
                    "channels": [
                        {
                            "channel_id": "do" + str(index),
                            "channel_key": "do",
                            "binding_revision": 1,
                            "enabled": True,
                        }
                    ],
                    "template": {"outputs": [{"channel_key": "do", "metric_code": 41206, "unit": "mg/L"}]},
                }
            )
        c.execute(
            "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from) VALUES(%s,%s,%s,%s,%s)",
            (ids["org"], ids["a"], extra_unit, point1, now - timedelta(days=1)),
        )
        c.execute(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by) VALUES(%s,1,%s,%s,%s,%s,%s)",
            (
                gateway,
                key,
                ids["a"],
                json.dumps({"buses": [{"bus_id": "rs485-1"}], "devices": devices}),
                "1" * 64,
                operator,
            ),
        )
        c.execute(
            "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,reported_hash,sync_status) VALUES(%s,1,1,%s,'APPLIED')",
            (gateway, "1" * 64),
        )
        for index, (point, value) in enumerate([(point1, "4.2"), (point2, "7.1")], 1):
            milliseconds = int((now - timedelta(seconds=30)).timestamp() * 1000)
            frozen = {
                "asset_id": key + str(index),
                "point_id": str(point),
                "channel_id": "do" + str(index),
                "binding_revision": 1,
                "config_revision": 1,
                "metric_code": 41206,
                "unit": "mg/L",
                "value": value,
                "source_type": "TEST_GENERATOR",
                "quality": "SUSPECT",
                "calibration_state": "UNVERIFIED",
                "control_eligible": False,
            }
            c.execute(
                "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',%s)",
                (
                    gateway,
                    ids["a"],
                    uuid4().hex,
                    "3" * 64,
                    Jsonb(frozen),
                    (key + str(index)).ljust(64, "0"),
                    milliseconds,
                    milliseconds,
                    now,
                ),
            )
        for evidence in [{"point_id": str(point1)}, {"point_id": str(point2)}, {}]:
            c.execute(
                "INSERT INTO iot.alerts(station_id,alert_type,severity,title,message,evidence,triggered_at) VALUES(%s,'TEST','INFO','Independent overview alert','Synthetic local only',%s,%s)",
                (ids["a"], Jsonb(evidence), now),
            )
        membership = member(c, ids["org"], ids["peer"])
        scope_a(c, ids, membership)
        only(c, ids, membership, {"iot.telemetry.read"})
    response = get(admin, base, "/overview", limit=1)
    assert (
        response["coverage"]["selected_unit_count"] == 3 and response["coverage"]["returned_unit_count"] == 1
    )
    assert response["modules"]["alerts"]["total"] == 0, "legacy IoT rows are not current pond events"
    assert response["modules"]["telemetry"]["point_count"] == 2
    assert response["units"]["has_more"] and response["units"]["next_cursor"]
    single = get(admin, base, "/overview", unit_id=ids["ua"])
    readings = [r for r in single["units"]["items"][0]["telemetry"]["items"] if r["metric_code"] == 41206]
    assert [r["value_text"] for r in sorted(readings, key=lambda r: r["channel_id"])] == ["4.2", "7.1"]
    assert all(r["quality"] == "SUSPECT" and r["calibration_state"] == "UNVERIFIED" for r in readings)
    assert single["modules"]["alerts"]["total"] == 0
    # 按页码取只查这一页的读数，塘卡上看到的和单独看这口塘一样
    paged = get(admin, base, "/overview", offset=0, limit=50)
    card = next(u for u in paged["units"]["items"] if u["unit_id"] == ids["ua"])
    stable = lambda items: [{k: v for k, v in r.items() if k != "freshness_seconds"} for r in items]  # noqa: E731
    assert stable(card["telemetry"]["items"]) == stable(single["units"]["items"][0]["telemetry"]["items"])
    assert paged["modules"]["telemetry"]["aggregation_basis"] == "PAGE_UNITS"
    assert "aggregation_basis" not in response["modules"]["telemetry"]
    with psycopg.connect(owner_path.read_text()) as c:
        assert c.execute(
            "SELECT count(*) FROM iot.alerts WHERE station_id=%s AND title='Independent overview alert'",
            (ids["a"],),
        ).fetchone()[0] == 3, "changing the current projection must not delete legacy facts"
    telemetry_only = get(peer, base, "/overview")
    assert (
        telemetry_only["modules"]["alerts"]["state"] == "FORBIDDEN"
        and telemetry_only["modules"]["alerts"]["total"] is None
    )
    assert telemetry_only["modules"]["production"]["today_feed_kg"] is None
    assert telemetry_only["coverage"]["selected_unit_count"] == 1
    # 真实反例：投影与保存事件各自有FK，却不保证同一基地/网关。
    # 这些完全独立的合成行只能产生NO_DATA，不能把错归属的99读入A塘。
    for attack in ["station", "gateway"]:
        with psycopg.connect(owner_path.read_text()) as c:
            wrong_gateway = gateway
            wrong_station = ids["b"] if attack == "station" else ids["a"]
            if attack == "gateway":
                wrong_gateway = uuid4()
                wrong_key = uuid4().hex
                c.execute(
                    "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no) VALUES(%s,%s,%s,%s,%s)",
                    (wrong_gateway, ids["a"], wrong_key, wrong_key, wrong_key),
                )
            frozen = {
                "asset_id": key + "1",
                "point_id": str(point1),
                "channel_id": "do1",
                "binding_revision": 1,
                "config_revision": 1,
                "metric_code": 41206,
                "unit": "mg/L",
                "value": "99",
                "source_type": "TEST_GENERATOR",
                "quality": "SUSPECT",
                "calibration_state": "UNVERIFIED",
                "control_eligible": False,
            }
            bad_time = int((now + timedelta(seconds=10 if attack == "station" else 20)).timestamp() * 1000)
            bad = c.execute(
                "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',%s) RETURNING event_id",
                (
                    wrong_gateway,
                    wrong_station,
                    uuid4().hex,
                    "4" * 64,
                    Jsonb(frozen),
                    uuid4().hex.ljust(64, "0"),
                    bad_time,
                    bad_time,
                    now,
                ),
            ).fetchone()[0]
            if attack == "gateway":
                c.execute("DELETE FROM iot.channel_public_latest WHERE event_id=%s", (bad,))
                c.execute(
                    "UPDATE iot.channel_public_latest SET station_id=%s,event_id=%s WHERE gateway_id=%s AND channel_id='do1'",
                    (ids["a"], bad, gateway),
                )
        invalid = get(admin, base, "/overview", unit_id=ids["ua"])
        channel = next(
            r for r in invalid["units"]["items"][0]["telemetry"]["items"] if r.get("channel_id") == "do1"
        )
        assert channel["state"] == "NO_DATA" and channel["value_text"] is None, attack


def test_current_pond_alert_counts_use_exact_authorized_alerts_without_telemetry_adapter(request):
    ids, owner_path, _, clients, base, _, _ = request.getfixturevalue("isolated_scene")
    admin, peer = clients
    now = datetime.now(UTC)
    insert = (
        "INSERT INTO farm.alerts(alert_id,organization_id,unit_id,station_id,kind,metric_code,severity,"
        "condition,threshold_text,last_value,opened_at) "
        "VALUES(%s,%s,%s,%s,'WATER',%s,%s,%s,'低于 4 mg/L',3.2,%s)"
    )
    events = []
    metric = [41200]

    def event(unit, station, *, condition="ACTIVE", severity="WARNING"):
        event_id = uuid4()
        metric[0] += 1  # 同塘同指标同时只能有一条进行中的预警，所以每条换一个指标编号
        row = (event_id, ids["org"], unit, station, metric[0], severity, condition, now)
        assert insert.count("%s") == len(row)
        events.append(row)
        return event_id

    active_a = event(ids["ua"], ids["a"], severity="CRITICAL")
    for _ in range(222):
        event(ids["ua"], ids["a"])
    for _ in range(17):
        event(ids["ub"], ids["b"])
    event(ids["ua"], ids["a"], condition="RECOVERED")
    event(ids["ua"], ids["a"], condition="CLOSED")
    with psycopg.connect(owner_path.read_text()) as c:
        c.cursor().executemany(insert, events)
        membership = member(c, ids["org"], ids["peer"])
        scope_a(c, ids, membership)
        only(c, ids, membership, {"iot.alerts.read"})
    assert admin.app.state.farm_service.iot_reader is None
    value = get(admin, base, "/overview", limit=1)
    assert value["modules"]["alerts"]["state"] == "AVAILABLE"
    assert value["modules"]["alerts"]["total"] == 240
    assert len(value["modules"]["alerts"]["items"]) == 5
    assert value["units"]["has_more"] and value["coverage"]["returned_unit_count"] == 1
    assert str(value["modules"]["alerts"]["items"][0]["alert_id"]) == str(active_a)
    unit_counts = {ids["ua"]: 223, ids["ub"]: 17}
    card = value["units"]["items"][0]
    assert card["alerts"]["total"] == unit_counts[card["unit_id"]]
    single = get(peer, base, "/overview")
    assert single["coverage"]["selected_unit_count"] == 1
    assert single["modules"]["alerts"]["total"] == 223
    assert single["units"]["items"][0]["alerts"]["total"] == 223
    assert single["modules"]["telemetry"]["state"] == "FORBIDDEN"
    assert peer.get(base + "/overview", params={"unit_id": ids["ub"]}).status_code == 404
    assert peer.get(base.replace(ids["org"], str(uuid4())) + "/overview").status_code == 403
    assert get(peer, base, "/overview")["modules"]["alerts"]["total"] == 223
    with psycopg.connect(owner_path.read_text()) as c:
        only(c, ids, membership, {"iot.telemetry.read"})
    denied = get(peer, base, "/overview")
    assert denied["modules"]["alerts"]["state"] == "FORBIDDEN"
    assert denied["modules"]["alerts"]["total"] is None
    assert denied["units"]["items"][0]["alerts"]["total"] is None


def test_company_filters_limit_inventory_and_review_and_keep_empty_base_warehouse(request):
    ids, owner_path, _, clients, base, post, _ = request.getfixturevalue("isolated_scene")
    admin = clients[0]
    empty_base = str(uuid4())
    with psycopg.connect(owner_path.read_text()) as c:
        c.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (ids["org"], ids["user"], ids["user"]),
        )
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) VALUES(%s,%s,%s,'Independent base without ponds','AQUACULTURE')",
            (empty_base, ids["org"], uuid4().hex),
        )
        c.execute(
            "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',data_truth='TEST_ONLY' WHERE station_id=%s",
            (empty_base,),
        )
        c.execute(
            "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone) VALUES(%s,%s,'Asia/Shanghai')",
            (empty_base, ids["org"]),
        )
    product = post("/feed-products", {"name": "Independent scope feed", "brand": "Synthetic"})
    lot = post("/feed-lots", {"product_id": product["product_id"], "lot_number": uuid4().hex})
    purchases = {}
    for station, amount in [(ids["a"], "100"), (ids["b"], "200"), (empty_base, "30")]:
        warehouse = post(
            "/warehouses",
            {"name": "Independent scope warehouse", "warehouse_type": "BASE", "station_id": station},
        )
        purchases[station] = post(
            "/inventory/documents",
            {
                "document_type": "PURCHASE",
                "occurred_at": datetime.now(UTC).isoformat(),
                "lines": [
                    {
                        "lot_id": lot["lot_id"],
                        "quantity_kg": amount,
                        "to_warehouse_id": warehouse["warehouse_id"],
                    }
                ],
            },
        )
    with psycopg.connect(owner_path.read_text()) as c:
        source_records = c.execute(
            "SELECT b.record_id,b.current_revision_id,u.unit_id FROM farm.business_records b JOIN farm.production_events e ON e.revision_id=b.current_revision_id JOIN farm.unit_cycles u ON u.cycle_id=e.primary_cycle_id WHERE b.organization_id=%s AND b.record_kind='STOCK'",
            (ids["org"],),
        ).fetchall()
        source_records.append(
            (purchases[empty_base]["record_id"], purchases[empty_base]["revision_id"], empty_base)
        )
        for record, revision, resource in source_records:
            c.execute(
                "INSERT INTO farm.record_discrepancies(organization_id,record_id,revision_id,resource_kind,resource_id,reason_code) VALUES(%s,%s,%s,'UNIT',%s,'INDEPENDENT_SCOPE_TEST')",
                (ids["org"], record, revision, resource),
            )
    company = get(admin, base, "/overview")
    assert company["modules"]["inventory"]["quantity_kg"] == "330.000"
    assert company["modules"]["review"]["pending_count"] == 2
    assert company["modules"]["review"]["discrepancy_count"] == 3
    a = get(admin, base, "/overview", unit_id=ids["ua"])
    b = get(admin, base, "/overview", group_id=ids["gb"])
    assert a["modules"]["inventory"]["quantity_kg"] == "100.000"
    assert b["modules"]["inventory"]["quantity_kg"] == "200.000"
    assert a["modules"]["review"]["pending_count"] == 1
    assert a["modules"]["review"]["discrepancy_count"] == 1
    # 该fixture的首放发生在可证明组区间之前；单塘保留，组统计不猜归属。
    assert b["modules"]["review"]["pending_count"] == b["modules"]["review"]["discrepancy_count"] == 0
    assert b["modules"]["review"]["unproven_group_excluded"]
    empty = get(admin, base, "/overview", station_id=empty_base)
    assert empty["coverage"]["selected_unit_count"] == 0
    assert empty["modules"]["inventory"]["warehouse_count"] == 1
    assert empty["modules"]["inventory"]["quantity_kg"] == "30.000"
    assert empty["modules"]["review"]["pending_count"] == 0
    assert empty["modules"]["review"]["discrepancy_count"] == 1


def test_void_keeps_original_pond_pending_review_and_discrepancy_in_responsible_view(request):
    ids, owner_path, _, clients, base, _, _ = request.getfixturevalue("isolated_scene")
    admin, peer = clients
    with psycopg.connect(owner_path.read_text()) as c:
        admin_membership = member(c, ids["org"], ids["user"])
        peer_membership = member(c, ids["org"], ids["peer"])
        scope_a(c, ids, peer_membership)
        c.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (ids["org"], ids["user"], ids["user"]),
        )
    put(admin, base, "/members/" + admin_membership + "/responsibilities", 0, unit_ids=[ids["ua"]])
    before = get(admin, base, "/overview", scope="RESPONSIBLE")["modules"]["review"]
    created = peer.post(
        base + "/production/events",
        json={
            "client_command_id": str(uuid4()),
            "event_type": "OBSERVATION",
            "unit_id": ids["ua"],
            "occurred_at": datetime.now(UTC).isoformat(),
        },
    )
    assert created.status_code == 201, created.text
    record = created.json()["data"]["record_id"]
    cancelled = peer.post(
        base + "/records/" + record + "/voids",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "reason": "Independent local wrong record",
        },
    )
    assert cancelled.status_code == 200, cancelled.text
    with psycopg.connect(owner_path.read_text()) as c:
        revision = c.execute(
            "SELECT current_revision_id FROM farm.business_records WHERE record_id=%s", (record,)
        ).fetchone()[0]
        assert (
            c.execute(
                "SELECT count(*) FROM farm.production_event_lines WHERE revision_id=%s", (revision,)
            ).fetchone()[0]
            == 0
        )
        c.execute(
            "INSERT INTO farm.record_discrepancies(organization_id,record_id,revision_id,resource_kind,resource_id,reason_code) VALUES(%s,%s,%s,'UNIT',%s,'INDEPENDENT_VOID_SCOPE_TEST')",
            (ids["org"], record, revision, ids["ua"]),
        )
    after = get(admin, base, "/overview", scope="RESPONSIBLE")["modules"]["review"]
    assert after["pending_count"] == before["pending_count"] + 1
    assert after["discrepancy_count"] == before["discrepancy_count"] + 1
    a = get(admin, base, "/overview", unit_id=ids["ua"])["modules"]["review"]
    b = get(admin, base, "/overview", unit_id=ids["ub"])["modules"]["review"]
    assert a == after
    assert b["pending_count"] == 1 and b["discrepancy_count"] == 0
