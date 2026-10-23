"""动态目录仅是合成指标，不提供真实鱼种阈值或硬件验收。"""

from copy import deepcopy
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_species_standard_authorization import StandardsTx

from huahai_iot.metric_catalog import build_snapshot, catalog_scope
from huahai_iot_farm import species_alerts as s
from huahai_iot_farm.repository import FarmError

CODE = 41255


def metric(code=CODE, *, status="ACTIVE", contract=True):
    return {
        "code": code,
        "name": "合成目录指标" if code == CODE else "合成旧指标",
        "unit": "mg/L" if code == 41206 else "synthetic-unit",
        "value_type": "NUMBER",
        "registry_status": status,
        "version_id": str(uuid4()),
        "version_no": 2,
        "metadata": {
            "execution_contract": {
                "measurement_object": "SYNTHETIC_TEST_ONLY",
                "measurement_basis": "SYNTHETIC_BASIS",
                "source_family": "WATER",
                "wire_schema": "HH-MQTT-v2",
                "decoder": "MODBUS_RTU_NUMERIC_V1",
            }
        }
        if contract
        else {},
    }


def seeded_tx():
    tx = StandardsTx()
    existing = tx.body().standards[0].model_dump(mode="json")
    existing["limits"] = [{"metric_code": CODE, "lower": "4.0", "upper": None}]
    existing.update(species_name="合成鱼", version=1)
    tx.row["standards"] = [existing]
    return tx, existing


def test_new_executable_metric_can_be_selected_and_saved_without_static_registry(monkeypatch):
    snapshot = build_snapshot([metric()])
    with catalog_scope(snapshot):
        assert next(row for row in s.metric_options() if row["code"] == CODE)["unit"] == "synthetic-unit"
        tx = StandardsTx()
        monkeypatch.setattr(s, "compile_settings", lambda *_: None)
        body = tx.body(
            standards=[
                {
                    "standard_id": uuid4(),
                    "species_id": tx.fish,
                    "stage_name": "合成阶段",
                    "limits": [{"metric_code": CODE, "lower": "4"}],
                }
            ]
        )
        value = s.save_catalog(tx, body)
        assert value["standards"][0]["limits"][0]["metric_code"] == CODE
        assert value["version"] == 4 and value["review_state"] == "NONE"


@pytest.mark.parametrize("status,contract", [("DEPRECATED", True), ("ACTIVE", False)])
def test_known_unavailable_metric_shape_is_preserved_but_cannot_be_new_or_changed(status, contract):
    with catalog_scope(build_snapshot([metric(status=status, contract=contract)])):
        assert all(row["code"] != CODE for row in s.metric_options())
        assert s.SpeciesLimit(metric_code=CODE, lower="4")
        tx = StandardsTx()
        body = tx.body(
            standards=[
                {
                    "standard_id": uuid4(),
                    "species_id": tx.fish,
                    "stage_name": "合成阶段",
                    "limits": [{"metric_code": CODE, "lower": "4"}],
                }
            ]
        )
        with pytest.raises(FarmError) as denied:
            s.save_catalog(tx, body)
        assert denied.value.code == "DEPENDENCY_NOT_READY"
        assert all(table.startswith("SELECT ") for table, _ in tx.writes)
        tx, existing = seeded_tx()
        changed = {key: existing[key] for key in ("standard_id", "species_id", "stage_name", "limits")}
        changed["limits"] = [{"metric_code": CODE, "lower": "5"}]
        with pytest.raises(FarmError, match="当前可执行"):
            s.save_catalog(tx, tx.body(standards=[changed]))
        assert all(table.startswith("SELECT ") for table, _ in tx.writes)


def test_unchanged_disabled_limit_can_accompany_other_standard_edit_with_numeric_equivalence(monkeypatch):
    with catalog_scope(build_snapshot([metric(status="DEPRECATED"), metric(41256)])):
        tx, existing = seeded_tx()
        retained = {
            key: deepcopy(existing[key]) for key in ("standard_id", "species_id", "stage_name", "limits")
        }
        retained["limits"][0]["lower"] = "4"
        other = {
            "standard_id": uuid4(),
            "species_id": tx.fish,
            "stage_name": "另一个阶段",
            "limits": [{"metric_code": 41256, "lower": "7"}],
        }
        monkeypatch.setattr(s, "compile_settings", lambda *_: None)
        value = s.save_catalog(tx, tx.body(standards=[retained, other]))
        assert len(value["standards"]) == 2 and value["version"] == 4
        assert value["standards"][0]["limits"][0]["lower"] == "4"


def test_missing_or_disabled_metric_keeps_bounds_and_evidence_without_crashing_other_metrics():
    profile = {
        "standard_id": str(uuid4()),
        "species_id": "fish",
        "species_name": "合成鱼",
        "stage_name": "合成阶段",
        "version": 3,
        "limits": [
            {"metric_code": CODE, "lower": "4", "upper": None},
            {"metric_code": 41206, "lower": "7", "upper": None},
            {"metric_code": 49999, "lower": "9", "upper": None},
        ],
    }
    entry = {
        "entry_id": "source",
        "species_id": "fish",
        "species_name": "合成鱼",
        "standard_id": profile["standard_id"],
        "active": True,
    }
    with catalog_scope(build_snapshot([metric(status="DEPRECATED"), metric(41206)])):
        value = s.ranges([entry], [profile])
        by_code = {row["metric_code"]: row for row in value["effective_ranges"]}
        assert value["state"] == "INCOMPLETE"
        assert by_code[CODE]["lower"] == "4" and by_code[CODE]["metric_available"] is False
        assert by_code[CODE]["lower_basis"][0]["standard_version"] == 3
        assert by_code[49999]["label"] == "指标目录待核对"
        assert by_code[41206]["metric_available"] is True and by_code[41206]["lower"] == "7"
        rules = [
            {
                "rule_id": str(uuid4()),
                "metric_code": code,
                "enabled": True,
                "lower": "1",
                "upper": None,
                "recovery_lower": None,
                "recovery_upper": None,
                "severity": "WARNING",
                "sustain_seconds": 0,
                "recovery_seconds": 0,
                "stale_after_seconds": 60,
            }
            for code in (CODE, 41206, 49999)
        ]
        assert [row["metric_code"] for row in s.compose_rules(rules, value)] == [41206]


def test_unknown_and_nonnumeric_codes_remain_invalid_even_at_shape_boundary():
    with pytest.raises(ValidationError):
        s.SpeciesLimit(metric_code=49999, lower="4")
    with (
        catalog_scope(build_snapshot([{**metric(), "value_type": "STRING"}])),
        pytest.raises(ValidationError),
    ):
        s.SpeciesLimit(metric_code=CODE, lower="4")
