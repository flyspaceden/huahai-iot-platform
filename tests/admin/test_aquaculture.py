import pytest

from huahai_iot.aquaculture import evaluate, replay, seed_units, update_rule


def test_all_four_species_and_seven_stages():
    expected = ["normal", "candidate", "active", "critical", "recovering", "recovered", "stale"]
    for unit in seed_units():
        for stage in expected:
            result = replay(unit, stage)
            assert result["evaluation"]["status"] == stage
            assert result["source_type"] == "TEST_GENERATOR"
            assert result["data_truth"] == "TEST_ONLY"


def test_reentry_relapse_quality_direction_and_order():
    rule = seed_units()[0]["rule"]

    def run(values, qualities=None):
        rows = [
            {
                "id": str(i),
                "offset_seconds": i * 300,
                "value": value,
                "unit": "",
                "quality": (qualities or {}).get(i, "GOOD"),
            }
            for i, value in enumerate(values)
        ]
        result = evaluate(rows, rule, (len(rows) - 1) * 300, "test")
        assert result == evaluate(list(reversed(rows)), rule, (len(rows) - 1) * 300, "test")
        return result

    assert run([8.4, 7.5, 8.1])["status"] == "critical"
    a = run([8.4, 7.5, 7.5, 7.5])
    b = run([8.4, 7.5, 7.5, 7.5, 8.1, 8.2])
    assert a["event_id"] != b["event_id"]
    assert b["recovered_at_seconds"] is None
    assert b["opened_at_seconds"] == 1200
    assert run([7.2, 7.2], {1: "BAD"})["status"] == "quality"
    assert run([6.4, 8.1])["status"] == "candidate"
    assert run([8.4, 7.5, 7.5, 7.5], {2: "BAD"})["status"] != "recovered"


def test_rule_validation_and_new_run():
    unit = seed_units()[0]
    for patch in [
        {"min": 9},
        {"ideal_min": 99, "ideal_max": None},
        {"ideal_max": -9, "ideal_min": None},
        {"duration_seconds": -1},
        {"margin": -1},
        {"max": float("nan")},
    ]:
        with pytest.raises(ValueError):
            update_rule(unit, patch)
    for patch in [{}, {"metric_key": "do"}, {"source_type": "DEVICE"}]:
        with pytest.raises(ValueError):
            update_rule(unit, patch)
    result = update_rule(unit, {"max": 8.1})
    assert result["run_id"] != unit["run_id"]
    assert result["rule_version"] == 2
    assert result["ack"] is None
    assert unit["rule"]["max"] == 8


def test_missing_future_duplicate_conflict_and_stale():
    rule = seed_units()[0]["rule"]
    row = {"id": "a", "offset_seconds": 0, "value": 8.1, "quality": "GOOD", "unit": ""}
    assert evaluate([], rule, 0, "a")["status"] == "stale"
    assert evaluate([{**row, "offset_seconds": 300}], rule, 0, "a")["status"] == "stale"
    assert evaluate([row, row], rule, 0, "a")["status"] == "candidate"
    assert evaluate([row, {**row, "value": 7.2}], rule, 0, "a")["status"] == "quality"
    for bad in [float("nan"), -1, "0"]:
        with pytest.raises(ValueError):
            evaluate([{**row, "offset_seconds": bad}], rule, 0, "a")


def test_installation_status_separates_absence_partial_and_rollback():
    from huahai_iot_admin.aquaculture import PostgresAquacultureMixin

    class Store(PostgresAquacultureMixin):
        def __init__(self, values):
            self.values = iter(values)

        def _rpc(self, statement):
            return next(self.values)

    assert not Store([{"contract": False, "tables": 0}]).aquaculture_available()
    with pytest.raises(RuntimeError, match="PARTIAL_INSTALL"):
        Store([{"contract": False, "tables": 3}]).aquaculture_available()
    assert not Store(
        [{"contract": True, "tables": 3}, {"state": "ROLLED_BACK_PRESERVED"}]
    ).aquaculture_available()
    assert Store([{"contract": True, "tables": 3}, {"state": "APPLIED"}]).aquaculture_available()
