"""55242独立微型库：真实086目录/094/140/142 SQL；原采样证明及账号范围为合成夹具。"""

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import route_permission
from huahai_iot_farm.repository import FarmError

ROOT = Path(__file__).resolve().parents[2]
ORG, UNIT, ACTOR, STATION = (str(UUID(int=n)) for n in (1, 2, 5, 8))
GATEWAY = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
POINT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
PHYSICAL = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
FIELDS = ("gateway_id", "channel_id", "point_id", "metric_code", "physical_asset_id", "asset_id", "unit")
WINDOW = {"time_from": "1970-01-01T00:00:00+00:00", "time_to": "1970-01-01T00:00:01+00:00"}
OLD = (
    "farm.iot_unit_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,integer)",
    "farm.screen_pond_history_channels(uuid,bigint,bigint)",
)
NEW = (
    "farm.iot_unit_source_telemetry(uuid,jsonb,bigint,bigint,integer)",
    "farm.screen_pond_history_channels(uuid,bigint,bigint,uuid,text)",
)


def properties(c, signature):
    return c.execute(
        "SELECT prosrc,proowner,proacl,prosecdef,provolatile,proconfig FROM pg_proc "
        "WHERE oid=%s::regprocedure",
        (signature,),
    ).fetchone()


@pytest.fixture(scope="module")
def database():
    filename = os.environ.get("HUAI_IOT_SOURCES_TEST_DSN_FILE")
    if not filename:
        pytest.skip("需要显式55242自有微型库连接文件")
    path = Path(filename)
    info = path.lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
    dsn = path.read_text().strip()
    settings = conninfo_to_dict(dsn)
    assert settings["host"] == "127.0.0.1" and settings["port"] == "55242"
    assert settings["dbname"] == "huahai_mini_sources_test_7b14c8a093"
    assert not any(settings.get(key) for key in ("hostaddr", "service", "servicefile", "options"))
    with psycopg.connect(dsn, autocommit=True, hostaddr="127.0.0.1") as c:
        assert c.info.dbname == settings["dbname"] and c.info.server_version // 10000 == 16
        c.execute("DROP SCHEMA IF EXISTS farm,iot CASCADE")
        c.execute("""
        DO $$ BEGIN
         IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_farm_iot_read_owner') THEN
          CREATE ROLE huahai_farm_iot_read_owner NOLOGIN NOINHERIT NOBYPASSRLS;
          CREATE ROLE huahai_farm_runtime NOLOGIN NOINHERIT NOBYPASSRLS;
          CREATE ROLE huahai_admin_login NOLOGIN NOINHERIT NOBYPASSRLS;
         END IF;
        END $$;
        CREATE SCHEMA farm; CREATE SCHEMA iot;
        CREATE TABLE farm.production_units(unit_id uuid,organization_id uuid,station_id uuid);
        CREATE TABLE farm.synthetic_scopes(actor_id uuid,unit_id uuid);
        CREATE TABLE iot.gateways(gateway_id uuid,station_id uuid,gateway_code text,display_name text);
        CREATE TABLE iot.measurement_points(point_id uuid,station_id uuid,name text);
        CREATE TABLE iot.metric_definitions(code integer,name text);
        CREATE TABLE iot.sensor_configuration_versions(gateway_id uuid,revision bigint,
          canonical_payload text);
        CREATE TABLE farm.synthetic_rows(unit_id uuid,organization_id uuid,event_id uuid,
          observed_at_ms bigint,received_at timestamptz,frozen jsonb,provenance jsonb,channel jsonb);
        CREATE FUNCTION farm.company() RETURNS uuid LANGUAGE sql AS
          'SELECT nullif(current_setting(''farm.organization_id'',true),'''')::uuid';
        CREATE FUNCTION farm.can_read_unit(target uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS
          $$SELECT EXISTS(SELECT 1 FROM farm.production_units u JOIN farm.synthetic_scopes s USING(unit_id)
            WHERE u.unit_id=target AND u.organization_id=farm.company()
              AND s.actor_id::text=current_setting('farm.actor_id',true))$$;
        ALTER FUNCTION farm.can_read_unit(uuid) OWNER TO huahai_farm_iot_read_owner;
        REVOKE ALL ON FUNCTION farm.can_read_unit(uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION farm.can_read_unit(uuid) TO huahai_farm_runtime;
        CREATE FUNCTION farm.screen_pond_channel_rows(selected_unit uuid,since_ms bigint,until_ms bigint,
          latest_only boolean,selected_gateway uuid DEFAULT NULL,selected_channel text DEFAULT NULL,
          selected_metric integer DEFAULT NULL)
        RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,
          frozen jsonb,provenance jsonb,channel jsonb)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS
          $$SELECT r.event_id,r.observed_at_ms,r.received_at,r.frozen,r.provenance,r.channel
            FROM farm.synthetic_rows r WHERE r.unit_id=selected_unit AND r.organization_id=farm.company()
              AND (since_ms IS NULL OR r.observed_at_ms>=since_ms)
              AND (until_ms IS NULL OR r.observed_at_ms<until_ms)
              AND (selected_gateway IS NULL OR r.channel->>'gateway_id'=selected_gateway::text)
              AND (selected_channel IS NULL OR r.channel->>'channel_id'=selected_channel)
              AND (selected_metric IS NULL OR r.channel->>'metric_code'=selected_metric::text)$$;
        ALTER FUNCTION farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)
          OWNER TO huahai_farm_iot_read_owner;
        REVOKE ALL ON FUNCTION farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)
          FROM PUBLIC;
        GRANT USAGE ON SCHEMA farm TO huahai_farm_runtime;
        GRANT USAGE ON SCHEMA farm,iot TO huahai_farm_iot_read_owner;
        GRANT SELECT ON ALL TABLES IN SCHEMA farm,iot TO huahai_farm_iot_read_owner;
        ALTER TABLE farm.production_units ENABLE ROW LEVEL SECURITY;
        ALTER TABLE farm.production_units FORCE ROW LEVEL SECURITY;
        CREATE POLICY private_units ON farm.production_units
          FOR SELECT TO huahai_farm_iot_read_owner USING(true);
        ALTER TABLE farm.synthetic_rows ENABLE ROW LEVEL SECURITY;
        ALTER TABLE farm.synthetic_rows FORCE ROW LEVEL SECURITY;
        CREATE POLICY private_rows ON farm.synthetic_rows
          FOR SELECT TO huahai_farm_iot_read_owner USING(true);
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
        c.execute("ALTER FUNCTION " + signature + " OWNER TO huahai_farm_iot_read_owner")
        c.execute("REVOKE ALL ON FUNCTION " + signature + " FROM PUBLIC")
        c.execute("GRANT EXECUTE ON FUNCTION " + signature + " TO huahai_farm_runtime")
        source = (ROOT / "sql/postgresql/farm/086_screen_pond_reads.sql").read_text()
        c.execute(
            source[
                source.index("CREATE FUNCTION farm.screen_pond_history_channels(") : source.index(
                    "ALTER FUNCTION farm.screen_pond_channel_rows(",
                    source.index("CREATE FUNCTION farm.screen_pond_history_channels("),
                )
            ]
        )
        c.execute((ROOT / "sql/postgresql/farm/140_miniapp_legacy_pond_telemetry.sql").read_text())
        original = [properties(c, signature) for signature in OLD]
        rls_query = (
            "SELECT c.relname,c.relrowsecurity,c.relforcerowsecurity,c.relacl,p.polname,p.polroles,"
            "pg_get_expr(p.polqual,p.polrelid),pg_get_expr(p.polwithcheck,p.polrelid) "
            "FROM pg_class c LEFT JOIN pg_policy p ON p.polrelid=c.oid "
            "WHERE c.relnamespace IN('farm'::regnamespace,'iot'::regnamespace) AND c.relkind='r' "
            "ORDER BY c.relname,p.polname"
        )
        original_rls = c.execute(rls_query).fetchall()
        c.execute((ROOT / "sql/postgresql/farm/142_iot_history_sources.sql").read_text())
        assert original == [properties(c, signature) for signature in OLD]
        assert original_rls == c.execute(rls_query).fetchall()
        c.execute("INSERT INTO farm.production_units VALUES(%s,%s,%s)", (UNIT, ORG, STATION))
        c.execute("INSERT INTO farm.synthetic_scopes VALUES(%s,%s)", (ACTOR, UNIT))
        c.execute("INSERT INTO iot.gateways VALUES(%s,%s,'盒子编号','现行盒子名称')", (GATEWAY, STATION))
        c.execute("INSERT INTO iot.measurement_points VALUES(%s,%s,'现行测点名称')", (POINT, STATION))
        c.execute("INSERT INTO iot.metric_definitions VALUES(41206,'溶解氧')")
        c.execute(
            "INSERT INTO iot.sensor_configuration_versions VALUES(%s,1,%s)",
            (
                GATEWAY,
                json.dumps({"devices": [{"asset_id": "probe", "point_id": POINT, "modbus_address": 17}]}),
            ),
        )
        yield dsn, c


@pytest.fixture
def scene(database):
    dsn, c = database
    c.execute("RESET ROLE; TRUNCATE farm.synthetic_rows")

    def connect():
        connection = psycopg.connect(dsn, hostaddr="127.0.0.1")
        connection.execute("SET ROLE huahai_farm_runtime")
        return connection

    return SimpleNamespace(c=c, connect=connect, reader=FarmIotReader(connect))


def identity(**changes):
    return (
        dict(
            gateway_id=GATEWAY,
            channel_id="do",
            point_id=POINT,
            metric_code=41206,
            physical_asset_id=None,
            asset_id="probe",
            unit="mg/L",
        )
        | changes
    )


def sample(scene, number, when, source=None, *, basis="LEGACY_CONFIRMED", address=None, unit=UNIT):
    source = source or identity()
    channel = {key: value for key, value in source.items() if key != "physical_asset_id"}
    channel |= {
        "gateway_code": "盒子编号",
        "gateway_name": "历史盒子",
        "point_name": None,
        "config_revision": 1,
        "binding_revision": 1,
        "bus_id": "rs485",
    }
    if address is not None:
        channel["modbus_address"] = address
    scene.c.execute(
        "INSERT INTO farm.synthetic_rows VALUES(%s,%s,%s,%s,to_timestamp(%s/1000.0),%s,%s,%s)",
        (
            unit,
            ORG,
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
            Jsonb(
                {"basis": basis, "physical_asset_id": source["physical_asset_id"], "control_eligible": False}
            ),
            Jsonb(channel),
        ),
    )


def reader(scene, kind, params=None, actor=ACTOR, unit=UNIT, organization=ORG):
    return scene.reader(
        {"user_id": actor},
        organization,
        {"unit_id": unit, "organization_id": ORG, "station_id": STATION},
        kind,
        WINDOW | (params or {}),
    )


def test_directory_is_complete_scoped_and_narrowed_without_losing_sources(scene):
    sample(scene, 10, 100)
    sample(scene, 11, 200, identity(physical_asset_id=PHYSICAL))
    sample(scene, 12, 300, identity(channel_id="other"))
    sample(scene, 13, 400, unit=str(uuid4()))
    whole = reader(scene, "history_channels")
    narrow = reader(scene, "history_channels", {"gateway_id": GATEWAY, "channel_id": "do"})
    assert len(whole["items"]) == 3 and len(narrow["items"]) == 2
    assert (
        narrow["unit_id"] == UNIT
        and narrow["station_id"] == STATION
        and narrow["complete"]
        and narrow["read_only"]
    )
    assert {item["physical_asset_id"] for item in narrow["items"]} == {None, PHYSICAL}
    assert all(
        item["name"] == "溶解氧" and item["first_observed_at"] and item["last_observed_at"]
        for item in narrow["items"]
    )


def test_complete_source_is_filtered_before_buckets_and_old_call_stays_compatible(scene):
    sample(scene, 10, 100)
    sample(scene, 11, 200, identity(physical_asset_id=PHYSICAL))
    sample(scene, 12, 900)
    with pytest.raises(FarmError) as error:
        reader(scene, "series", {"gateway_id": GATEWAY, "channel_id": "do", "buckets": 2})
    assert error.value.code == "SCREEN_SOURCE_IDENTITY_REQUIRED" and error.value.status == 409
    result = reader(
        scene,
        "series",
        {"source": json.dumps(identity()), "gateway_id": GATEWAY, "channel_id": "do", "buckets": 2},
    )
    assert [item["value"] for item in result["items"]] == ["10", "12"]
    assert (
        result["sampling"] == "LAST_OBSERVATION_PER_BUCKET" and result["read_only"] and not result["has_more"]
    )
    assert all(
        item["physical_asset_id"] is None
        and item["modbus_address"] == 17
        and not item["control_eligible"]
        and item["original"]["value_text"] == item["value"]
        for item in result["items"]
    )


@pytest.mark.parametrize("field", ["unit", "asset_id"])
def test_null_empty_and_literal_null_sources_remain_distinct(scene, field):
    for number, value in enumerate((None, "", "null"), 10):
        sample(scene, number, 100 + (number - 10) * 100, identity(**{field: value}))
    for number, value in enumerate((None, "", "null"), 10):
        result = reader(scene, "series", {"source": json.dumps(identity(**{field: value})), "buckets": 1})
        assert [row["value"] for row in result["items"]] == [str(number)]
        assert result["items"][0][field] == value


def test_null_point_and_canonical_uuid_handling_are_exact(scene):
    sample(scene, 10, 100, identity(point_id=None))
    sample(scene, 11, 200)
    assert (
        reader(scene, "series", {"source": json.dumps(identity(point_id=None)), "buckets": 1})["items"][0][
            "value"
        ]
        == "10"
    )
    source = identity(gateway_id=GATEWAY.upper(), point_id=POINT.upper())
    assert reader(scene, "series", {"source": json.dumps(source), "buckets": 1})["items"][0]["value"] == "11"
    with scene.connect() as c:
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (ACTOR, ORG),
        )
        raw = c.execute(
            "SELECT farm.iot_unit_source_telemetry(%s,%s,0,1000,1)", (UNIT, Jsonb(source))
        ).fetchone()[0]
        assert raw[0]["original"]["value_text"] == "11"


def test_140_explicit_binding_names_and_address_are_preserved(scene):
    sample(scene, 10, 100, basis="EXPLICIT_POINT_BINDING", address=23)
    old = reader(scene, "series", {"gateway_id": GATEWAY, "channel_id": "do", "buckets": 1})
    new = reader(scene, "series", {"source": json.dumps(identity()), "buckets": 1})
    for key in (
        "original",
        "value",
        "point_name",
        "gateway_name",
        "modbus_address",
        "quality",
        "source_type",
    ):
        assert old["items"][0][key] == new["items"][0][key]
    assert new["items"][0]["point_name"] == "现行测点名称" and new["items"][0]["modbus_address"] == 23


@pytest.mark.parametrize(
    "source",
    [
        {},
        identity(metric_code=True),
        identity(point_id="bad"),
        identity(unit=2),
        identity() | {"extra": 1},
        identity(asset_id="x" * 129),
    ],
)
def test_invalid_source_has_chinese_validation_error(scene, source):
    with pytest.raises(FarmError) as error:
        reader(scene, "series", {"source": json.dumps(source)})
    assert error.value.status == 422 and error.value.message == "历史来源信息无效，请刷新来源列表后重新选择"


def test_outer_conflict_and_scope_fail_closed(scene):
    sample(scene, 10, 100)
    with pytest.raises(FarmError) as error:
        reader(scene, "series", {"source": json.dumps(identity()), "channel_id": "other"})
    assert error.value.status == 422
    for kind, params in (("history_channels", {}), ("series", {"source": json.dumps(identity())})):
        with pytest.raises(FarmError) as error:
            reader(scene, kind, params, actor=str(uuid4()))
        assert error.value.code == "RESOURCE_NOT_FOUND" and error.value.status == 404


@pytest.mark.parametrize(
    "source",
    [
        None,
        {},
        identity(metric_code=True),
        identity(point_id="bad"),
        identity(unit=[]),
        identity() | {"extra": 1},
    ],
)
def test_direct_rpc_validates_complete_source_at_trust_boundary(scene, source):
    with scene.connect() as c:
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (ACTOR, ORG),
        )
        with pytest.raises(psycopg.errors.RaiseException, match="VALIDATION_FAILED"), c.transaction():
            c.execute("SELECT farm.iot_unit_source_telemetry(%s,%s,0,1000,2)", (UNIT, Jsonb(source)))


def test_unknown_exact_source_is_empty_and_does_not_fall_back_to_channel(scene):
    sample(scene, 10, 100)
    result = reader(scene, "series", {"source": json.dumps(identity(point_id=str(uuid4())))})
    assert result["items"] == [] and not result["truncated"]


def test_runtime_rpc_acl_owner_search_path_and_private_rls_remain_closed(scene):
    for signature in NEW:
        row = scene.c.execute(
            "SELECT p.prosecdef,p.proconfig,r.rolname FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner "
            "WHERE p.oid=%s::regprocedure",
            (signature,),
        ).fetchone()
        assert (
            row[0]
            and row[2] == "huahai_farm_iot_read_owner"
            and "search_path=pg_catalog, farm, iot" in row[1]
        )
        assert scene.c.execute(
            "SELECT has_function_privilege('huahai_farm_runtime',%s,'EXECUTE'),"
            "has_function_privilege('huahai_admin_login',%s,'EXECUTE')",
            (signature, signature),
        ).fetchone() == (True, False)
        assert not scene.c.execute(
            "SELECT EXISTS(SELECT 1 FROM pg_proc p CROSS JOIN LATERAL "
            "aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a "
            "WHERE p.oid=%s::regprocedure AND a.grantee=0 AND a.privilege_type='EXECUTE')",
            (signature,),
        ).fetchone()[0]
    assert scene.c.execute(
        "SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid='farm.synthetic_rows'::regclass"
    ).fetchone() == (True, True)
    with scene.connect() as c:
        assert not c.execute(
            "SELECT has_function_privilege(current_user,"
            "'farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)','EXECUTE')"
        ).fetchone()[0]
        with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
            c.execute("SELECT * FROM farm.synthetic_rows")


def test_unit_route_uses_iot_permission_without_structure_read_and_ignores_query_scope(scene):
    sample(scene, 10, 100)

    def context(request, organization_id, write=False):
        assert not write and route_permission(request.url.path, request.method) == "iot.telemetry.read"
        if request.headers.get("x-denied") == "yes":
            raise FarmError("SCOPE_FORBIDDEN", "无物联网读数权限", 403)
        assert str(organization_id) == ORG
        return {"user_id": ACTOR}

    def resource(kind, identifier):
        if kind != "unit" or str(identifier) != UNIT:
            raise FarmError("RESOURCE_NOT_FOUND", "资源不存在或当前不可访问", 404)
        return {"unit_id": UNIT, "organization_id": ORG, "station_id": STATION}

    service = SimpleNamespace(
        context=context,
        run=lambda actor, org, callback: callback(SimpleNamespace(resource=resource)),
        iot_reader=scene.reader,
    )
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    base = f"/api/iot/farm/v1/organizations/{ORG}/units/{UNIT}/iot"
    response = client.get(
        base + "/channels",
        params=WINDOW | {"gateway_id": GATEWAY, "channel_id": "do", "station_id": str(uuid4())},
    )
    assert response.status_code == 200 and response.json()["data"]["station_id"] == STATION
    response = client.get(base + "/series", params=WINDOW | {"source": json.dumps(identity()), "buckets": 2})
    assert response.status_code == 200 and response.json()["data"]["items"][0]["value"] == "10"
    assert client.get(base + "/channels", params=WINDOW, headers={"x-denied": "yes"}).status_code == 403
    assert client.get(base.replace(UNIT, str(uuid4())) + "/channels", params=WINDOW).status_code == 404
    bad = client.get(base + "/series", params=WINDOW | {"source": "{}"})
    assert bad.status_code == 422 and "刷新来源列表" in bad.json()["error"]["message"]
    assert client.post(base + "/channels").status_code == 405
