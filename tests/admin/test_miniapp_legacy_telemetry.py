"""仅55240自有微型库：真实066序列化/094分桶/140桥；来源行与权限资料为stub，不代替086实库证明。"""

import os
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_farm.repository import FarmError

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "sql/postgresql/farm/140_miniapp_legacy_pond_telemetry.sql"
ORG, UNIT, GATEWAY, POINT, ACTOR = (str(UUID(int=n)) for n in range(1, 6))
SIGNATURE = "farm.iot_unit_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,integer)"


@pytest.fixture(scope="module")
def database():
    dsn = os.environ.get("HUAI_MINI140_TEST_DSN")
    if not dsn:
        pytest.skip("需要显式55240自有微型测试库")
    options = conninfo_to_dict(dsn)
    assert options["host"] == "127.0.0.1" and options["port"] == "55240"
    assert options["dbname"] == "huahai_mini_140_test"
    assert not any(options.get(key) for key in ("hostaddr", "service", "options"))
    with psycopg.connect(dsn, autocommit=True, hostaddr="127.0.0.1") as c:
        assert c.info.server_version // 10000 == 16
        c.execute("""
        CREATE ROLE huahai_farm_iot_read_owner NOLOGIN;
        CREATE ROLE huahai_farm_runtime NOLOGIN;
        CREATE SCHEMA farm; CREATE SCHEMA iot;
        CREATE TABLE farm.production_units(unit_id uuid,organization_id uuid,station_id uuid);
        CREATE TABLE iot.gateways(gateway_id uuid,station_id uuid,gateway_code text,display_name text);
        CREATE TABLE iot.measurement_points(point_id uuid,station_id uuid,name text);
        CREATE TABLE iot.sensor_configuration_versions(gateway_id uuid,revision bigint,
          canonical_payload text);
        CREATE TABLE farm.synthetic_rows(event_id uuid,observed_at_ms bigint,received_at timestamptz,
          frozen jsonb,provenance jsonb,channel jsonb);
        CREATE FUNCTION farm.company() RETURNS uuid LANGUAGE sql AS
          'SELECT nullif(current_setting(''farm.organization_id'',true),'''')::uuid';
        CREATE FUNCTION farm.can_read_unit(target uuid) RETURNS boolean LANGUAGE sql AS
          $$SELECT current_setting('farm.actor_id',true)='00000000-0000-0000-0000-000000000005'
            AND EXISTS(SELECT 1 FROM farm.production_units WHERE unit_id=target
              AND organization_id=farm.company())$$;
        CREATE FUNCTION farm.screen_pond_channel_rows(selected_unit uuid,since_ms bigint,until_ms bigint,
          latest_only boolean,selected_gateway uuid,selected_channel text,selected_metric integer)
        RETURNS SETOF farm.synthetic_rows LANGUAGE sql AS
          $$SELECT * FROM farm.synthetic_rows r
            WHERE (since_ms IS NULL OR observed_at_ms>=since_ms)
              AND (until_ms IS NULL OR observed_at_ms<until_ms)
              AND (selected_gateway IS NULL OR r.channel->>'gateway_id'=selected_gateway::text)
              AND (selected_channel IS NULL OR r.channel->>'channel_id'=selected_channel)
              AND (selected_metric IS NULL OR r.channel->>'metric_code'=selected_metric::text)$$;
        ALTER FUNCTION farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)
          OWNER TO huahai_farm_iot_read_owner;
        REVOKE ALL ON FUNCTION farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)
          FROM PUBLIC;
        CREATE FUNCTION iot.runtime_metric_catalog() RETURNS jsonb LANGUAGE sql AS
          $$SELECT '[{"code":41206,"name":"已登记溶解氧"}]'::jsonb$$;
        REVOKE ALL ON FUNCTION iot.runtime_metric_catalog() FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION iot.runtime_metric_catalog() TO huahai_farm_runtime;
        GRANT USAGE ON SCHEMA farm,iot TO huahai_farm_runtime;
        GRANT USAGE ON SCHEMA farm,iot TO huahai_farm_iot_read_owner;
        GRANT SELECT ON ALL TABLES IN SCHEMA farm,iot TO huahai_farm_iot_read_owner;
        """)
        source = (ROOT / "sql/postgresql/farm/066_collection_relocation_controls.sql").read_text()
        c.execute(
            source[
                source.index("CREATE FUNCTION farm.collection_telemetry_item(") : source.index(
                    "CREATE FUNCTION farm.collection_attribution_revision("
                )
            ]
        )
        c.execute(
            source[
                source.index("CREATE FUNCTION farm.iot_unit_telemetry(") : source.index("-- 下列只有安全外层")
            ]
        )
        c.execute((ROOT / "sql/postgresql/farm/094_screen_nullable_source.sql").read_text())
        signature = (
            "farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,"
            "uuid,text,uuid,uuid,text,integer,text)"
        )
        c.execute(f"ALTER FUNCTION {signature} OWNER TO huahai_farm_iot_read_owner")
        c.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        c.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO huahai_farm_runtime")
        original_acl = c.execute(
            "SELECT proacl::text FROM pg_proc WHERE oid=%s::regprocedure", (SIGNATURE,)
        ).fetchone()[0]
        c.execute(MIGRATION.read_text())
        assert (
            c.execute("SELECT proacl::text FROM pg_proc WHERE oid=%s::regprocedure", (SIGNATURE,)).fetchone()[
                0
            ]
            == original_acl
        )
        c.execute("INSERT INTO farm.production_units VALUES(%s,%s,%s)", (UNIT, ORG, ORG))
        c.execute("INSERT INTO iot.gateways VALUES(%s,%s,'gateway-code','现行盒子名称')", (GATEWAY, ORG))
        c.execute("INSERT INTO iot.measurement_points VALUES(%s,%s,'现行测点名称')", (POINT, ORG))
        c.execute(
            "INSERT INTO iot.sensor_configuration_versions VALUES(%s,1,%s)",
            (GATEWAY, Jsonb({"devices": [{"asset_id": "probe", "point_id": POINT, "modbus_address": 17}]})),
        )
        yield dsn, c


@pytest.fixture
def db(database):
    dsn, c = database
    c.execute("RESET ROLE")
    c.execute("TRUNCATE farm.synthetic_rows")
    c.execute(
        "SELECT set_config('farm.actor_id',%s,false),set_config('farm.organization_id',%s,false)",
        (ACTOR, ORG),
    )
    return dsn, c


def sample(c, number, when, *, basis="LEGACY_CONFIRMED", physical=None, address=None):
    channel = {
        "gateway_id": GATEWAY,
        "gateway_code": "gateway-code",
        "gateway_name": "历史盒子",
        "channel_id": "do",
        "asset_id": "probe",
        "point_id": POINT,
        "metric_code": 41206,
        "unit": "mg/L",
        "config_revision": 1,
        "binding_revision": 1,
        "bus_id": "rs485",
    }
    if address is not None:
        channel["modbus_address"] = address
    c.execute(
        "INSERT INTO farm.synthetic_rows VALUES(%s,%s,to_timestamp(%s/1000.0),%s,%s,%s)",
        (
            str(UUID(int=number)),
            when,
            when,
            Jsonb(
                {
                    "value": str(number),
                    "source_type": "DEVICE",
                    "quality": "SUSPECT",
                    "calibration_state": "UNVERIFIED",
                    "control_eligible": True,
                }
            ),
            Jsonb({"basis": basis, "physical_asset_id": physical, "control_eligible": False}),
            Jsonb(channel),
        ),
    )


def rpc(c, *, latest=False, buckets=2):
    c.execute("SET ROLE huahai_farm_runtime")
    return c.execute(
        "SELECT farm.iot_unit_telemetry(%s,NULL,%s,%s,%s,%s,'do',%s)",
        (UNIT, None if latest else 0, None if latest else 1000, latest, GATEWAY, buckets),
    ).fetchone()[0]


def test_actual_094_bucket_and_140_fields_control_and_private_permissions(db):
    _, c = db
    for number, when in ((10, 100), (11, 200), (12, 200), (13, 900)):
        sample(c, number, when)
    rows = rpc(c)
    assert [row["original"]["value_text"] for row in rows] == ["12", "13"]
    assert all(row["modbus_address"] == 17 and row["point_name"] is None for row in rows)
    assert all(row["gateway_name"] == "历史盒子" and not row["original"]["control_eligible"] for row in rows)
    assert rows[0]["original"]["quality"] == "SUSPECT" and rows[0]["corrections_applied"] is False
    assert rows[0]["storage_source"] == "CHANNEL_DURABLE_PROJECTION" and not rows[0]["tdengine_queried"]
    assert c.execute(
        "SELECT has_function_privilege(current_user,"
        "'farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)','EXECUTE')"
    ).fetchone() == (False,)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM iot.sensor_configuration_versions")


def test_explicit_binding_keeps_old_names_and_managed_address_is_not_replaced(db):
    _, c = db
    sample(c, 10, 100, basis="EXPLICIT_POINT_BINDING", address=23)
    row = rpc(c)[0]
    assert row["point_name"] == "现行测点名称" and row["gateway_name"] == "现行盒子名称"
    assert row["modbus_address"] == 23


def test_missing_archive_address_stays_unknown(db):
    _, c = db
    sample(c, 10, 100)
    c.execute("UPDATE farm.synthetic_rows SET channel=jsonb_set(channel,'{config_revision}','999')")
    assert rpc(c)[0]["modbus_address"] is None


def test_reader_returns_chinese_409_for_real_094_mixed_identity_error(db):
    dsn, c = db
    sample(c, 10, 100)
    sample(c, 11, 900, physical=str(UUID(int=99)))

    def connect():
        connection = psycopg.connect(dsn, hostaddr="127.0.0.1")
        connection.execute("SET ROLE huahai_farm_runtime")
        return connection

    reader = FarmIotReader(connect)
    with pytest.raises(FarmError) as error:
        reader(
            {"user_id": ACTOR},
            ORG,
            {"unit_id": UNIT, "organization_id": ORG, "station_id": ORG},
            "series",
            {
                "gateway_id": GATEWAY,
                "channel_id": "do",
                "buckets": 2,
                "time_from": "1970-01-01T00:00:00+00:00",
                "time_to": "1970-01-01T00:00:01+00:00",
            },
        )
    assert error.value.code == "SCREEN_SOURCE_IDENTITY_REQUIRED" and error.value.status == 409
    assert error.value.message == "该通道在所选时段有多个历史来源，暂不能合并显示趋势"


def test_reader_preserves_snapshot_and_series_response_contract(db):
    dsn, c = db
    sample(c, 10, 100)

    def connect():
        connection = psycopg.connect(dsn, hostaddr="127.0.0.1")
        connection.execute("SET ROLE huahai_farm_runtime")
        return connection

    reader = FarmIotReader(connect)
    for kind in ("snapshot", "series"):
        result = reader(
            {"user_id": ACTOR},
            ORG,
            {"unit_id": UNIT, "organization_id": ORG, "station_id": ORG},
            kind,
            {
                "gateway_id": GATEWAY,
                "channel_id": "do",
                "buckets": 2,
                "time_from": "1970-01-01T00:00:00+00:00",
                "time_to": "1970-01-01T00:00:01+00:00",
            },
        )
        assert result["sampling"] == ("LAST_OBSERVATION_PER_BUCKET" if kind == "series" else None)
        assert result["next_cursor"] is None and result["has_more"] is False and not result["truncated"]
        assert result["unit_id"] == UNIT and result["station_id"] == ORG and result["read_only"]
        row = result["items"][0]
        assert row["value"] == row["original"]["value_text"] == "10"
        assert row["source_type"] == "DEVICE" and row["quality"] == "SUSPECT"
        assert row["calibration_state"] == "UNVERIFIED" and not row["control_eligible"]
        assert row["freshness_seconds"] >= 0 and row["modbus_address"] == 17
        if kind == "snapshot":
            assert row["metric_name"] == "已登记溶解氧"


@pytest.mark.parametrize(
    "setting,value", [("farm.actor_id", str(UUID(int=98))), ("farm.organization_id", str(UUID(int=99)))]
)
def test_runtime_unit_scope_is_still_checked(db, setting, value):
    _, c = db
    sample(c, 10, 100)
    c.execute("SELECT set_config(%s,%s,false)", (setting, value))
    with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"):
        rpc(c)


@pytest.mark.parametrize("buckets", [None, 0, 501])
def test_original_validation_remains(db, buckets):
    with pytest.raises(psycopg.errors.RaiseException, match="VALIDATION_FAILED"):
        rpc(db[1], buckets=buckets)


def test_migration_refuses_changed_complete_function_source(db):
    _, c = db
    # 已安装140后的函数与066摘要不同，重复应用必须拒绝，不能覆盖未知版本。
    with pytest.raises(psycopg.errors.RaiseException, match="基线不匹配"):
        c.execute(MIGRATION.read_text())
    c.execute("ROLLBACK")
