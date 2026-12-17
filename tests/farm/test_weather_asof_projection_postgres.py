"""仅本轮精确双DSN审计库：实际采集归属→移动→两个天气RPC→adapter→实时门。"""

# ruff: noqa: F401 -- pytest显式导入的受控基础fixture。

import hashlib
import json
import os
import stat
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_collection_postgres import activate_synthetic_gateway
from test_pond_maps_postgres import isolated_scene, maps_scene

from huahai_iot.metric_catalog import catalog_scope
from huahai_iot_admin.runtime_metric_catalog import load_farm_metric_catalog
from huahai_iot_farm import alert_weather, collection_models, collection_repository, collection_service
from huahai_iot_farm.alert_rule_worker import _live_result
from huahai_iot_farm.alert_weather_observed import observed_inputs
from huahai_iot_farm.permissions import PERMISSION_CODES
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository
from huahai_iot_farm.rule_engine import instant, validate_definition


def checked_connections():
    names = ("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE")
    if not any(os.environ.get(name) for name in names):
        pytest.skip("仅连接本轮显式双DSN审计库")
    assert all(os.environ.get(name) for name in names)
    assert os.environ.get("HUAI_FARM_REHEARSAL_PORT") == "53425"
    assert not os.environ.get("PGSERVICE") and os.environ.get("PGHOSTADDR") in {None, "127.0.0.1"}
    dsns = []
    for name in names:
        path = Path(os.environ[name])
        info = path.lstat()
        assert stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077
        dsn = path.read_text().strip()
        settings = conninfo_to_dict(dsn)
        assert settings.get("host") == "127.0.0.1" and settings.get("port") == "53425"
        assert settings.get("dbname") == "huahai_farm_audit_20261031_f8f0bead"
        assert not settings.get("service") and settings.get("hostaddr") in {None, "", "127.0.0.1"}
        dsns.append(dsn)
    assert conninfo_to_dict(dsns[1]).get("user") == "huahai_farm_runtime"
    return [lambda dsn=dsn: psycopg.connect(dsn, hostaddr="127.0.0.1") for dsn in dsns]


@pytest.fixture
def weather_scene(request):
    owner, runtime = checked_connections()  # 必须在任何旧fixture可选fallback之前。
    scene = request.getfixturevalue("maps_scene")
    ids = scene.ids
    creator, gateway, source_unit, reader, point = [str(uuid4()) for _ in range(5)]
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    config = {
        "schema": "HH-CONFIG-v1",
        "revision": 1,
        "node_id": "weather-" + gateway,
        "buses": [{"bus_id": "rs485-1", "kind": "MODBUS_RTU", "port": "UART1", "baudrate": 9600}],
        "devices": [{
            "asset_id": "weather-probe-" + gateway,
            "point_id": point,
            "bus_id": "rs485-1",
            "modbus_address": 1,
            "enabled": True,
            "channels": [{"channel_id": "weather-" + gateway, "channel_key": "air",
                          "binding_revision": 1, "enabled": True}],
            "template": {"template_id": "synthetic-weather-asof", "version": 1,
                         "outputs": [{"channel_key": "air", "metric_code": 41101, "unit": "℃"}]},
        }],
    }
    raw = json.dumps(config, ensure_ascii=False, separators=(",", ":"))
    config_hash = hashlib.sha256(raw.encode()).hexdigest()
    with owner() as connection:
        assert connection.info.dbname == "huahai_farm_audit_20261031_f8f0bead"
        connection.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
            "VALUES(%s,%s,'隔离气象配置作者','$argon2id$synthetic-only','ACTIVE','NOT_ENROLLED')",
            (creator, "weather-" + creator),
        )
        connection.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status) "
            "VALUES(%s,%s,%s,%s,'PENDING')", (gateway, ids["a"], "WEATHER-" + gateway, config["node_id"]),
        )
        activate_synthetic_gateway(connection, gateway, creator)
        connection.execute(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,"
            "canonical_payload,payload_hash,created_by) VALUES(%s,1,%s,%s,%s,%s,%s)",
            (gateway, config["node_id"], ids["a"], raw, config_hash, creator),
        )
        connection.execute(
            "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,"
            "reported_hash,sync_status) VALUES(%s,1,1,%s,'APPLIED')", (gateway, config_hash),
        )
        connection.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
            (point, ids["a"], "明确登记的合成气象测点", creator),
        )
        connection.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND','共享气象源塘')", (source_unit, ids["org"], ids["a"], ids["ga"]),
        )
        for code in ("iot.weather.configure", "iot.weather.read"):
            connection.execute(
                "INSERT INTO farm.member_permission_overrides "
                "(organization_id,membership_id,permission_code,allowed,updated_by) "
                "SELECT organization_id,membership_id,%s,true,user_id FROM farm.company_memberships "
                "WHERE organization_id=%s AND user_id=%s "
                "ON CONFLICT(membership_id,permission_code) DO UPDATE SET allowed=true",
                (code, ids["org"], ids["user"]),
            )
        connection.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'仅目标塘气象读取者')",
            (reader,),
        )
        member = connection.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id", (ids["org"], reader),
        ).fetchone()[0]
        for code in PERMISSION_CODES:
            connection.execute(
                "INSERT INTO farm.member_permission_overrides "
                "(organization_id,membership_id,permission_code,allowed,updated_by) VALUES(%s,%s,%s,%s,%s)",
                (ids["org"], member, code, code == "iot.weather.read", ids["user"]),
            )
        connection.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "VALUES(%s,%s,%s,%s)", (ids["org"], member, ids["ua"], ids["user"]),
        )
    with runtime() as connection:
        assert connection.execute(
            "SELECT current_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
        ).fetchone() == ("huahai_farm_runtime", False, False)
        snapshot = load_farm_metric_catalog(connection)
    repository = PostgresFarmRepository(runtime)

    def run(operation, actor=None):
        with catalog_scope(snapshot):
            return repository.run(UUID(actor or ids["user"]), UUID(ids["org"]), operation)

    def command(model, **values):
        expected = run(lambda tx: collection_repository.expected(tx, {("GATEWAY", gateway)}))
        return model(client_command_id=uuid4(), reason="独立气象真实归属验证", expected=expected, **values)

    def deploy(unit, occurred_at):
        body = command(collection_models.DeploymentMove, target_unit_id=unit, occurred_at=occurred_at)
        return run(lambda tx: collection_service.deploy(tx, gateway, body))

    deploy(source_unit, start)
    registration = command(
        collection_models.SensorRegistration, gateway_id=gateway, config_revision=1,
        technical_asset_id=config["devices"][0]["asset_id"], occurred_at=start, name="合成气象探头",
    )
    run(lambda tx: collection_service.register(tx, registration))

    def store(when, value, received):
        event = str(uuid4())
        frozen = {
            **snapshot.get(41101).freeze(), "gateway_id": gateway, "station_id": ids["a"],
            "node_id": config["node_id"], "config_epoch": 1, "config_revision": 1,
            "binding_revision": 1, "asset_id": config["devices"][0]["asset_id"], "point_id": point,
            "channel_id": config["devices"][0]["channels"][0]["channel_id"], "metric_code": 41101,
            "unit": "℃", "value": value, "quality": "GOOD", "calibration_state": "VERIFIED",
            "control_eligible": False, "source_type": "DEVICE", "interval_seconds": 30,
        }
        observed = int(when.timestamp() * 1000)
        with owner() as connection:
            connection.execute(
                "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
                "canonical_payload,frozen,stream_key,storage_ts_ms,"
                "observed_at_ms,state,received_at,stored_at) "
                "VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',%s,now())",
                (event, gateway, ids["a"], event, "a" * 64, Jsonb(frozen),
                 hashlib.sha256((gateway + frozen["channel_id"]).encode()).hexdigest(),
                 observed, observed, received),
            )
        return event

    return SimpleNamespace(
        ids=ids, owner=owner, run=run, deploy=deploy, store=store, snapshot=snapshot,
        gateway=gateway, config=config, config_hash=config_hash, source_unit=source_unit,
        reader=reader, point=point, start=start,
    )


@pytest.mark.parametrize("timely", [True, False])
@pytest.mark.parametrize("source_version", [None, 1])
def test_both_real_weather_rpcs_preserve_asof_proof_through_restricted_adapter_and_live_gate(
    weather_scene, timely, source_version,
):
    scene, ids = weather_scene, weather_scene.ids
    start, moved, checked = (
        scene.start,
        scene.start + timedelta(seconds=40),
        scene.start + timedelta(seconds=60),
    )
    first = scene.store(start, 30, start if timely else checked)
    normal_at = start + timedelta(seconds=20)
    second = scene.store(normal_at, 20, normal_at if timely else checked)
    selected = scene.run(lambda tx: alert_weather.save(
        tx, ids["a"], alert_weather.SourceSave(client_command_id=uuid4(), expected_version=0,
            observed_point_ids=[scene.point], reason="明确同基地共享气象测点"), {},
    ))
    assert selected["version"] == 1
    with pytest.MonkeyPatch.context() as patch:  # 造以前的跨基地历史
        patch.setattr(collection_service, "_require_same_base", lambda *_: None)
        scene.deploy(ids["ub"], moved)
    boundary = scene.store(moved, 35, checked)
    with scene.owner() as connection:
        connection.row_factory = dict_row
        before = connection.execute(
            "SELECT event_id,frozen,payload_hash FROM iot.channel_ingest WHERE event_id=ANY(%s::uuid[]) "
            "ORDER BY event_id", ([first, second, boundary],),
        ).fetchall()
    original = deepcopy(before)
    definition = validate_definition({
        "title": "实际共享气象异常", "severity": "WARNING", "sustain_seconds": 0,
        "recovery_seconds": 0, "stale_after_seconds": 120, "unit_ids": [ids["ua"]],
        "condition": {"op": "compare", "source": "WEATHER_OBSERVED", "metric_code": 41101,
                      "statistic": "LATEST", "comparison": "GT", "value": "25"},
    })
    for version in (source_version,):
        values = scene.run(
            lambda tx, version=version: observed_inputs(
                tx, ids["a"], ids["ua"], start, checked, source_version=version,
            ), actor=scene.reader,
        )
        assert {row["event_id"] for row in values["items"]} == {first, second}
        for row in values["items"]:
            proof = row["collection_provenance"]
            assert set(proof) == {"managed", "resolution_state", "organization_id",
                "business_station_id", "effective_from", "effective_until", "is_current"}
            assert proof["organization_id"] == ids["org"] and proof["business_station_id"] == ids["a"]
            assert instant(proof["effective_from"]) == start and instant(proof["effective_until"]) == moved
            assert row["current_source"] is False and proof["is_current"] is False
        with catalog_scope(scene.snapshot):
            state, result, emissions = _live_result(
                definition, values["items"], {}, now=checked, effective=start, window_start=start,
                unit_id=ids["ua"], organization_id=ids["org"], baselines={}, unavailable=set(),
                truncated=False, applicable=True,
            )
        assert [event[1] for event in emissions] == ["OPEN", "RECOVER"]
        assert all(event[3]["notify"] is timely for event in emissions)
        assert result["truth"] == "UNKNOWN" and not state.get("active")
    with pytest.raises(FarmError):
        scene.run(lambda tx: tx.resource("unit", scene.source_unit), actor=scene.reader)
    with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"):
        scene.run(lambda tx: tx.one(
            "SELECT farm.alert_weather_observations(%s,%s,%s,%s,2000)",
            (ids["b"], ids["ua"], start, checked),
        ), actor=scene.reader)
    with scene.owner() as connection:
        connection.row_factory = dict_row
        after = connection.execute(
            "SELECT event_id,frozen,payload_hash FROM iot.channel_ingest WHERE event_id=ANY(%s::uuid[]) "
            "ORDER BY event_id", ([first, second, boundary],),
        ).fetchall()
    assert after == original
