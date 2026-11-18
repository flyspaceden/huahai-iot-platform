"""大屏内部canonical来源复用；外部回调、历史和水层接口保持原验证。"""

from copy import deepcopy

import pytest
from test_screen_ponds import (
    ASSET,
    CONFIG,
    ORG,
    OTHER_BASE,
    OTHER_POINT,
    OTHER_UNIT,
    POINT,
    STATION,
    UNIT,
    USER,
    Tx,
    channel,
    metadata,
    planned_channel,
    proof,
    reading,
    service,
)

from huahai_iot_admin import screen_ponds as p

METRICS = {**CONFIG, "modules": ["metrics"]}


class CanonicalTx(Tx):
    def __init__(self, rows):
        super().__init__()
        self.current_channels = lambda: deepcopy(rows)
        self.point_names = {POINT: "共有测点"}
        self.metadata = [
            metadata(
                name="共有测点",
                attribution_state="CONFLICT",
                attribution=None,
                channel_options=[
                    {"channel_id": row["channel_id"], "metric_code": row["metric_code"]} for row in rows
                ],
            )
        ]
        self.canonical_channels = {row["channel_id"]: deepcopy(row["collection_provenance"]) for row in rows}
        self.readings = [
            reading(
                **{
                    key: row[key]
                    for key in [
                        "gateway_id",
                        "channel_id",
                        "asset_id",
                        "point_id",
                        "metric_code",
                        "config_revision",
                        "binding_revision",
                        "unit",
                    ]
                },
                collection_provenance=deepcopy(row["collection_provenance"]),
                original={
                    "value_text": str(4.2 + index),
                    "quality": "SUSPECT",
                    "calibration_state": "UNVERIFIED",
                    "source_type": "TEST_GENERATOR",
                },
            )
            for index, row in enumerate(rows)
        ]

    def all(self, sql, params=()):
        if "iot.measurement_points" in sql:
            self.queries.append((sql, params))
            assert "organization_id=%s" in sql and "point_id=ANY(%s::uuid[])" in sql
            assert params[0] == ORG
            assert "p.station_id=%s" not in sql, "跨基地移动保留原技术测点，不能强制新基地"
            return [
                {"point_id": point, "name": self.point_names[point]}
                for point in params[1]
                if point in self.point_names
            ]
        return super().all(sql, params)


def planned(**patch):
    row = planned_channel()
    row["collection_provenance"]["organization_id"] = ORG
    row.update(patch)
    return row


def test_internal_canonical_reuses_full_proof_and_preserves_complete_snapshot():
    row = planned()
    tx = CanonicalTx([row])
    expected = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT, tx.current_channels)
    assert len(expected["observations"]) == len(expected["channels"]) == 1
    tx.queries.clear()
    actual = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT)
    assert actual == expected
    assert actual["channels"][0]["point_name"] == "共有测点"
    assert not any(
        "alert_point_metadata" in sql or "resolve_collection_source" in sql for sql, _ in tx.queries
    )
    names = [item for item in tx.queries if "iot.measurement_points" in item[0]]
    assert len(names) == 1 and list(names[0][1][1]) == [POINT]


def test_shared_point_keeps_two_independent_canonical_probes_without_changing_conflict():
    first, second = planned(), planned()
    second.update(channel_id="temperature", metric_code=41201, asset_id="second-probe")
    second["collection_provenance"].update(
        channel_id="temperature",
        metric_code=41201,
        technical_asset_id="second-probe",
        physical_asset_id=OTHER_POINT,
    )
    second["collection_provenance"]["config_target"].update(
        technical_asset_id="second-probe", physical_asset_id=OTHER_POINT
    )
    tx = CanonicalTx([first, second])
    result = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT)
    assert len(result["observations"]) == len(result["channels"]) == 2
    assert {row["physical_asset_id"] for row in result["channels"]} == {ASSET, OTHER_POINT}
    assert tx.metadata[0]["attribution_state"] == "CONFLICT" and tx.metadata[0]["attribution"] is None
    assert not any(
        "alert_point_metadata" in sql or "resolve_collection_source" in sql for sql, _ in tx.queries
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"unit_id": OTHER_UNIT},
        {"business_station_id": OTHER_BASE},
        {"organization_id": "foreign"},
        {"resolution_state": "UNPROVEN"},
        {"is_current": False},
        {"point_id": OTHER_POINT},
        {"binding_revision": 99},
        {"physical_asset_id": None},
        {"control_eligible": True},
    ],
)
@pytest.mark.parametrize("callback", [False, True])
def test_internal_canonical_does_not_accept_wrong_identity_or_scope(patch, callback):
    row = planned()
    row["collection_provenance"].update(patch)
    tx = CanonicalTx([row])
    result = p.snapshot(
        service(tx),
        USER,
        STATION,
        "published",
        METRICS,
        UNIT,
        tx.current_channels if callback else None,
    )
    assert result["channels"] == result["observations"] == []


def test_callback_cannot_claim_canonical_trust_even_when_proof_shape_is_valid():
    row = planned()
    tx = CanonicalTx([row])
    forged = deepcopy(row)
    forged["collection_provenance"]["target_id"] = "forged-target"
    forged["collection_provenance"]["config_target"]["target_id"] = "forged-target"
    result = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT, lambda: [forged])
    assert result["channels"] == result["observations"] == []
    assert any("alert_point_metadata" in sql for sql, _ in tx.queries)
    assert any("resolve_collection_source" in sql for sql, _ in tx.queries)


def test_actual_deployment_and_original_technical_point_name_survive_base_move():
    row = channel(
        collection_provenance=proof(
            basis="ACTUAL_DEPLOYMENT",
            organization_id=ORG,
            point_id=POINT,
            channel_instance_id=OTHER_POINT,
            deployment_version=3,
            installation_version=2,
            technical_station_id=OTHER_BASE,
        )
    )
    tx = CanonicalTx([row])
    tx.point_names[POINT] = "原基地技术测点"
    result = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT)
    assert len(result["channels"]) == len(result["observations"]) == 1
    assert result["channels"][0]["point_name"] == "原基地技术测点"
    assert not any(
        "alert_point_metadata" in sql or "resolve_collection_source" in sql for sql, _ in tx.queries
    )


def test_legacy_rows_keep_explicit_binding_validation():
    row = channel(collection_provenance=None)
    tx = Tx()
    tx.current_channels = lambda: [row]
    tx.metadata = [metadata(attribution={"managed": False, "unit_id": UNIT, "binding_id": "binding"})]
    result = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT)
    assert len(result["channels"]) == 1
    assert any("alert_point_metadata" in sql for sql, _ in tx.queries)


def test_mixed_legacy_keeps_old_validation_without_revalidating_managed_rows():
    managed = planned()
    legacy = channel(
        point_id=OTHER_POINT, channel_id="legacy", asset_id="legacy-asset", collection_provenance=None
    )
    tx = CanonicalTx([managed, legacy])
    tx.metadata.append(
        metadata(
            point_id=OTHER_POINT,
            name="旧测点",
            attribution_state="RESOLVED",
            attribution={"managed": False, "unit_id": UNIT, "binding_id": "legacy-binding"},
            channel_options=[{"channel_id": "legacy", "metric_code": 41206}],
        )
    )
    expected = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT, tx.current_channels)
    tx.queries.clear()
    actual = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT)
    assert len(actual["channels"]) == len(actual["observations"]) == 2
    assert actual == expected
    assert sum("alert_point_metadata" in sql for sql, _ in tx.queries) == 1
    assert not any("resolve_collection_source" in sql for sql, _ in tx.queries)


def test_canonical_point_without_same_company_name_evidence_is_not_shown():
    tx = CanonicalTx([planned()])
    tx.point_names = {}
    result = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT)
    assert result["channels"] == result["observations"] == []
    assert not any("alert_point_metadata" in sql for sql, _ in tx.queries)


def test_canonical_source_does_not_bypass_telemetry_permission():
    tx = CanonicalTx([planned()])
    tx.allowed.remove("iot.telemetry.read")
    result = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT)
    assert result["channels"] == result["observations"] == []
    assert result["module_status"]["metrics"] == "FORBIDDEN"
    assert not any("iot.measurement_points" in sql for sql, _ in tx.queries)


def compatibility_first():
    row = planned(channel_id="compatibility")
    row["collection_provenance"]["channel_id"] = "compatibility"
    row["collection_provenance"].pop("organization_id")
    return row


def test_callback_missing_fallback_proof_does_not_break_later_valid_channel():
    first, second = compatibility_first(), planned()
    tx = CanonicalTx([first, second])
    tx.canonical_channels["compatibility"] = None
    result = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT, tx.current_channels)
    assert len(result["channels"]) == len(result["observations"]) == 1
    assert result["channels"][0]["channel_id"] == second["channel_id"]


@pytest.mark.parametrize("fallback_found", [False, True])
def test_fallback_proof_cannot_overwrite_later_canonical_channel_map(fallback_found):
    first, second = compatibility_first(), planned()
    tx = CanonicalTx([first, second])
    if not fallback_found:
        tx.canonical_channels["compatibility"] = None
    result = p.snapshot(service(tx), USER, STATION, "published", METRICS, UNIT)
    assert len(result["channels"]) == len(result["observations"]) == 1 + int(fallback_found)
    assert result["channels"][-1]["channel_id"] == second["channel_id"]
    assert sum("resolve_collection_source" in sql for sql, _ in tx.queries) == 1
    assert sum("iot.measurement_points" in sql for sql, _ in tx.queries) == 1
