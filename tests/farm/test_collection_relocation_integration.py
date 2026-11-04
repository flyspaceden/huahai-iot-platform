"""采集归属证据的纯合同；不连接数据库、MQTT、HTTP或设备。"""

import re
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot.mqtt_storage import MQTTStoreRejected
from huahai_iot.mqtt_v2_storage import collection_provenance
from huahai_iot_admin.screens_channels import ScreenChannelReader
from huahai_iot_farm import iot_history


def test_current_channel_cte_has_unique_names_and_checks_the_archived_configuration_hash():
    root = Path(__file__).resolve().parents[2]
    sql = (root / "sql/postgresql/farm/066_collection_relocation_controls.sql").read_text()
    channel_rows = sql.split("CREATE FUNCTION farm.collection_channel_rows(", 1)[1].split("$$;", 1)[0]
    projection = channel_rows.split("SELECT e.*,", 1)[1].split("farm.resolve_collection_source(", 1)[0]
    table = (root / "sql/postgresql/sensor_config/004_channel_telemetry.sql").read_text()
    ingest = table.split("CREATE TABLE iot.channel_ingest (", 1)[1].split(");", 1)[0]
    names = re.findall(
        r"^\s*([a-z_]+)\s+(?:uuid|varchar|char|text|jsonb|bigint|integer|timestamptz)\b",
        ingest, re.MULTILINE,
    )
    assert "payload_hash" in names  # 已有的是单条上行消息hash，不是设备配置hash。
    for expression in projection.strip().rstrip(",").split(","):
        expression = expression.strip()
        alias = re.search(r"\s+AS\s+([a-z_]+)$", expression, re.IGNORECASE)
        name = alias[1] if alias else expression.rsplit(".", 1)[-1]
        assert name not in names, f"CTE column collides with ingest or another projection: {name}"
        names.append(name)
    assert "v.payload_hash AS archived_payload_hash" in projection
    resolved = channel_rows.split("), resolved AS (", 1)[1].split("), chosen AS (", 1)[0]
    assert "reported_hash=archived_payload_hash" in resolved
    assert re.search(r"reported_hash\s*=\s*payload_hash\b", resolved) is None


@pytest.mark.parametrize("name", ["collection_channel_rows", "collection_current_channels"])
def test_collection_read_resolver_only_consumes_materialized_company_and_technical_proof(name):
    root = Path(__file__).resolve().parents[2]
    sql = (root / "sql/postgresql/farm/067_collection_read_scope_materialization.sql").read_text()
    body = sql.split("CREATE OR REPLACE FUNCTION farm." + name + "(", 1)[1].split("$$;", 1)[0]
    eligible, attributed = re.split(
        r"\), (?:candidates|attributed) AS MATERIALIZED \(", body, maxsplit=1
    )
    assert "WITH eligible AS MATERIALIZED" in eligible
    assert "farm.resolve_collection_source(" not in eligible
    assert "business.organization_id=farm.company()" in eligible
    assert "farm.company() IS NULL" in eligible and "session_user<>'huahai_farm_runtime'" in eligible
    assert "current_setting('role',true) IS DISTINCT FROM 'huahai_farm_runtime'" in eligible
    assert "business.organization_id=technical.organization_id" in eligible
    assert "cs.reported_hash=v.payload_hash" in eligible and "g.auth_status='ACTIVE'" in eligible
    assert "d->>'enabled'='true'" in eligible and "c->>'enabled'='true'" in eligible
    assert "farm.resolve_collection_source(" in attributed and "FROM eligible e" in attributed
    assert "technical.station_id=target" not in body  # 跨基地按公司筛，不把技术站硬绑业务塘。
    assert "EXCEPTION WHEN" not in body  # 不把解析器拒绝吞成空结果。


def test_overview_materializes_selected_company_resources_before_private_source_projection():
    root = Path(__file__).resolve().parents[2]
    sql = (root / "sql/postgresql/farm/067_collection_read_scope_materialization.sql").read_text()
    body = sql.split("CREATE OR REPLACE FUNCTION farm.overview_iot(", 1)[1].split("$$;", 1)[0]
    assert body.index("overview_iot_pre_collection_066(") < body.index("WITH eligible_units AS MATERIALIZED")
    assert "WHERE organization_id=farm.company() AND unit_id=ANY(selected_units)" in body
    assert "FROM eligible_units u" in body
    alerts = body.split("WITH eligible_alerts AS MATERIALIZED", 1)[1]
    eligible, attributed = alerts.split("), candidates AS MATERIALIZED", 1)
    assert "st.organization_id=farm.company()" in eligible
    assert "collection_evidence_target" not in eligible
    assert "collection_evidence_target(a.evidence)" in attributed and "FROM eligible_alerts a" in attributed
    assert "GRANT SELECT" not in sql and "CREATE POLICY" not in sql


class Cursor:
    def __init__(self, result, *, available=True, resources=True):
        self.result, self.available, self.resources, self.queries = result, available, resources, []

    def execute(self, query, parameters):
        self.queries.append((query, parameters))

    def fetchone(self):
        return (
            (("rpc" if self.available else None), ("resources" if self.resources else None))
            if len(self.queries) == 1
            else (self.result,)
        )


@pytest.fixture
def source():
    now = datetime(2026, 10, 19, 12, tzinfo=UTC)
    ids = {
        key: str(uuid4())
        for key in (
            "gateway",
            "station",
            "organization_id",
            "business_station_id",
            "unit_id",
            "physical_asset_id",
            "deployment_period_id",
            "installation_period_id",
            "channel_instance_id",
        )
    }
    sample = SimpleNamespace(
        node_id="test-node",
        config_epoch=2,
        config_revision=3,
        channel_id="channel-a",
        binding_revision=4,
        observed_at_ms=int(now.timestamp() * 1000),
        metric_code=41206,
    )
    packet = SimpleNamespace(envelope=SimpleNamespace(payload=sample))
    frozen = {
        "asset_id": "probe-a",
        "station_id": ids["station"],
        "point_id": "old-point",
        "quality": "SUSPECT",
        "calibration_state": "UNVERIFIED",
        "control_eligible": False,
    }
    resolution = {key: value for key, value in ids.items() if key not in {"gateway", "station"}}
    resolution.update(
        managed=True,
        resolution_state="RESOLVED",
        reason_code="COLLECTION_PERIOD_PROVEN",
        technical_station_id=ids["station"],
        node_id=sample.node_id,
        deployment_version=2,
        installation_version=3,
        effective_from=(now - timedelta(hours=1)).isoformat(),
        effective_until=(now + timedelta(hours=1)).isoformat(),
        is_current=False,
        control_generation=4,
        attribution_revision=5,
    )
    return ids, sample, packet, frozen, resolution


def resolve(source, cursor):
    ids, _, packet, frozen, _ = source
    return collection_provenance(
        cursor,
        gateway=ids["gateway"],
        station=ids["station"],
        packet=packet,
        frozen=frozen,
        config_hash="a" * 64,
    )


def test_late_sample_gets_separate_historical_business_provenance_without_changing_technical_or_quality(
    source,
):
    _, sample, _, frozen, result = source
    before = deepcopy(frozen)
    cursor = Cursor(result)
    projected = resolve(source, cursor)
    assert projected["business_station_id"] != frozen["station_id"] and projected["is_current"] is False
    assert frozen == before and projected["technical_station_id"] == frozen["station_id"]
    parameters = cursor.queries[-1][1]
    assert parameters[1:4] == (sample.config_epoch, sample.config_revision, "a" * 64)
    assert parameters[4:7] == ("probe-a", sample.channel_id, sample.binding_revision)
    assert parameters[-1] == sample.metric_code
    assert all(
        key not in projected for key in ("quality", "source_type", "calibration_state", "control_eligible")
    )


def test_business_station_observation_rpc_does_not_grant_technical_gateway_workspace_access():
    calls = []

    class Repository:
        def _protected_rpc(self, action, sql, parameters, **scope):
            calls.append((action, sql, parameters, scope))
            return []

        def get_gateway(self, *_):
            raise AssertionError("业务读不应要求技术基地设备管理权限")

    station = SimpleNamespace(station_id=str(uuid4()), organization_id=str(uuid4()))
    gateway = str(uuid4())
    assert ScreenChannelReader(Repository()).observations(gateway, "channel", limit=1, station=station) == []
    assert calls[0][0] == "station.read" and "collection_channel_observations" in calls[0][1]
    assert calls[0][2] == (station.station_id, gateway, "channel", None, None, 1)
    assert calls[0][3] == {"organization_id": station.organization_id, "station_id": station.station_id}


def test_history_cursor_binding_includes_authoritative_attribution_revision_not_user_value(monkeypatch):
    bindings = []

    class Transaction:
        def require(self, permission):
            assert permission == "iot.alerts.read"

        def resource(self, kind, identifier):
            assert (kind, identifier) == ("unit", "unit")

        def one(self, sql):
            assert sql == "SELECT farm.collection_attribution_revision() AS revision"
            return {"revision": 17}

        def rpc_page(self, sql, values):
            bindings.append(self.pagination[3])
            return []

    class Repository:
        def __init__(self, connect):
            assert connect is None

        def run(self, actor, org, callback, **context):
            return callback(Transaction())

    monkeypatch.setattr(iot_history, "PostgresFarmRepository", Repository)
    assert iot_history.read_history(
        None, b"synthetic", {"user_id": "actor"}, "org", {"unit_id": "unit", "station_id": "station"},
        "alerts", {"collection_attribution_revision": 1},
    )["items"] == []
    assert bindings == [{"collection_attribution_revision": 17}]


@pytest.mark.parametrize("state", ["UNPROVEN", "CONFLICT"])
def test_managed_missing_evidence_is_not_legacy_or_a_guessed_point(source, state):
    result = source[-1]
    result.update(resolution_state=state, unit_id=None, business_station_id=None)
    projected = resolve(source, Cursor(result))
    assert projected["managed"] is True and projected["resolution_state"] == state
    assert projected["unit_id"] is None


def test_unmanaged_device_and_uninstalled_extension_keep_the_legacy_path(source):
    assert resolve(source, Cursor({"managed": False})) is None
    absent = Cursor(None, available=False, resources=False)
    assert resolve(source, absent) is None and len(absent.queries) == 1
    with pytest.raises(MQTTStoreRejected, match="COLLECTION_RESOLVER_UNAVAILABLE"):
        resolve(source, Cursor(None, available=False, resources=True))


@pytest.mark.parametrize(
    "changes",
    [
        {"managed": "true"},
        {"technical_station_id": str(uuid4())},
        {"node_id": "another-node"},
        {"unit_id": None},
        {"is_current": 1},
        {"deployment_version": True},
        {"control_eligible": True},
        {"quality": "GOOD"},
        {"effective_from": "2026-10-20T00:00:00Z"},
        {"effective_until": "2026-10-19T12:00:00Z"},
        {"effective_from": "2026-10-19T00:00:00"},
    ],
)
def test_mapping_cannot_change_trusted_source_bypass_half_open_time_or_promote_qualification(source, changes):
    source[-1].update(changes)
    with pytest.raises(MQTTStoreRejected, match="COLLECTION_PROVENANCE_INVALID"):
        resolve(source, Cursor(source[-1]))
