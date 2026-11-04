"""混养合成使用合成数值，不提供实际鱼种的安全指标。"""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm import pond_alerts as p
from huahai_iot_farm import species_alerts as s
from huahai_iot_farm.permissions import FARMER_BASE, baseline, route_permission
from huahai_iot_farm.repository import FarmError


def standard(species, lower=None, upper=None, *, stage="合成阶段", code=41206):
    return {
        "standard_id": str(uuid4()),
        "species_id": species,
        "species_name": "合成鱼",
        "stage_name": stage,
        "version": 1,
        "limits": [{"metric_code": code, "lower": lower, "upper": upper}],
    }


def entry(profile, **changes):
    return {
        "entry_id": str(uuid4()),
        "species_id": profile["species_id"],
        "species_name": profile["species_name"],
        "standard_id": profile["standard_id"],
        "active": True,
        **changes,
    }


def base(**changes):
    return (
        p.AlertRule(
            rule_id=uuid4(),
            metric_code=41206,
            lower="1",
            severity="CRITICAL",
            sustain_seconds=7,
            recovery_seconds=9,
            stale_after_seconds=31,
        ).model_dump(mode="json")
        | changes
    )


def test_new_write_permissions_never_inherit_old_roles_or_wildcards():
    for allowed in (FARMER_BASE, baseline("COMPANY_ADMIN"), baseline("MANAGER"), baseline("PHOTO_MANAGER")):
        assert not {s.STANDARD_PERMISSION, s.SPECIES_PERMISSION} & allowed
    assert route_permission("/organizations/x/species-alert-standards", "GET") is None
    assert route_permission("/organizations/x/units/y/species-alerts", "PUT") is None


@pytest.mark.parametrize(
    "limits",
    [
        {"metric_code": 999999, "lower": "1"},
        {"metric_code": 41206},
        {"metric_code": 41206, "lower": "2", "upper": "1"},
        {"metric_code": 41206, "lower": 1.2},
    ],
)
def test_standard_limits_validate_at_trust_boundary(limits):
    with pytest.raises(ValidationError):
        s.SpeciesLimit(**limits)


def test_mix_uses_highest_lower_lowest_upper_and_preserves_both_stage_sources():
    first = standard("same-fish", "4", "9", stage="合成小阶段")
    second = standard("same-fish", "6", "8", stage="合成大阶段")
    value = s.ranges([entry(first), entry(second)], [first, second], [base()])
    assert value["state"] == "COMPLETE"
    result = value["effective_ranges"][0]
    assert (result["lower"], result["upper"]) == ("6", "8")
    assert result["lower_basis"][0]["stage_name"] == "合成大阶段"
    compiled = s.compose_rules([base()], value)[0]
    assert (compiled["lower"], compiled["upper"]) == ("6", "8")
    assert (compiled["sustain_seconds"], compiled["recovery_seconds"], compiled["stale_after_seconds"]) == (
        7,
        9,
        31,
    )


def test_conflict_keeps_both_boundaries_in_two_formal_rules():
    first, second = standard("a", "8", None), standard("b", None, "3")
    value = s.ranges([entry(first), entry(second)], [first, second], [base()])
    assert value["state"] == "CONFLICT"
    original = base()
    compiled = s.compose_rules([original], value)
    assert len(compiled) == 2
    assert {(r["lower"], r["upper"]) for r in compiled} == {("8", None), (None, "3")}
    assert len({r["rule_id"] for r in compiled}) == 2
    assert all(r["severity"] == original["severity"] for r in compiled)


def test_missing_stage_keeps_known_bounds_but_never_claims_all_fish_safe():
    first = standard("a", "4", None)
    value = s.ranges([entry(first), entry(first, standard_id=None)], [first], [base()])
    assert value["state"] == "INCOMPLETE" and value["missing"]
    assert value["effective_ranges"][0]["lower"] == "4"
    assert s.compose_rules([base()], value)[0]["lower"] == "4"
    no_parameters = s.ranges([entry(first)], [first])
    assert any(issue["code"] == "PARAMETERS_MISSING" for issue in no_parameters["missing"])
    assert s.compose_rules([], no_parameters) == []


def test_metadata_change_does_not_change_numeric_rule_semantics():
    original = base(lower="4")
    profile = standard("a", "4", None)
    before = s.compose_rules([original], s.ranges([entry(profile)], [profile], [original]))
    profile = {**profile, "species_name": "重命名合成鱼", "stage_name": "新阶段名称", "version": 2}
    after = s.compose_rules([original], s.ranges([entry(profile)], [profile], [original]))
    assert before == after == [original]


def test_tightening_rejects_new_relaxation_but_preserves_old_pond_constraint_after_company_change():
    profile = standard("a", "6", "8")
    old = base(lower="4")
    value = s.ranges([entry(profile)], [profile], [old])
    s.validate_tightening([old], [old], value)
    s.validate_tightening([old | {"lower": "4.0"}], [old], value)
    for candidate in [old | {"lower": "3"}, old | {"upper": "9"}]:
        with pytest.raises(FarmError) as error:
            s.validate_tightening([candidate], [old], value)
        assert error.value.code == "SPECIES_STANDARD_RELAXATION_FORBIDDEN"
    s.validate_tightening([old | {"lower": None, "upper": "7"}], [old], value)


def test_remerged_source_stage_conflict_keeps_each_stage_boundary_until_manual_resolution():
    first, second = standard("a", "4", None), standard("a", "7", None)
    value = s.ranges(
        [entry(first, inherited_standard_ids=[second["standard_id"]], source_issue="SOURCE_STAGE_CONFLICT")],
        [first, second],
        [base()],
    )
    assert value["state"] == "INCOMPLETE"
    assert value["effective_ranges"][0]["lower"] == "7"
    assert any(issue["code"] == "SOURCE_STAGE_CONFLICT" for issue in value["missing"])


def test_base_rule_can_fully_inherit_but_execution_rule_cannot_have_no_limits():
    inherited = base(lower=None, upper=None)
    assert p.BaseAlertRule.model_validate(inherited).lower is None
    with pytest.raises(ValidationError):
        p.AlertRule.model_validate(inherited)
    profile = standard("a", "5", None)
    compiled = s.compose_rules([inherited], s.ranges([entry(profile)], [profile], [inherited]))
    assert compiled[0]["lower"] == "5"


@pytest.mark.parametrize(
    "extra",
    [
        {"recovery_lower": "11", "recovery_upper": None},
        {"recovery_lower": None, "recovery_upper": "3"},
        {"recovery_lower": "9", "recovery_upper": "8"},
    ],
)
def test_new_recovery_line_must_fit_implicit_or_explicit_final_range(extra):
    profile = standard("a", "5", "10")
    original = base(lower=None)
    protection = s.ranges([entry(profile)], [profile], [original])
    with pytest.raises(FarmError) as error:
        s.validate_tightening([original | extra], [], protection)
    assert error.value.code == "RECOVERY_RANGE_INVALID"


def test_tiny_decimal_limits_are_plain_strings_and_still_pass_formal_rule_validation():
    profile = standard("a", "0.00000001", "0.00000009")
    inherited = base(lower=None)
    result = s.ranges([entry(profile)], [profile], [inherited])
    assert result["effective_ranges"][0]["lower"] == "0.00000001"
    compiled = s.compose_rules([inherited], result)
    assert compiled[0]["lower"] == "0.00000001"
    assert compiled[0]["recovery_upper"] == "0.00000009"
    assert p.AlertRule.model_validate(compiled[0])
    assert s.number_text("123456789012345678.123456789012") == "123456789012345678.123456789012"


def test_equal_numeric_format_does_not_rewrite_existing_rule_snapshot():
    original = base(lower="5.0")
    compiled = s.compose_rules([original], {"effective_ranges": []})
    assert compiled[0]["lower"] == "5"
    assert s.stabilize_rules(compiled, [original]) == [original]


def test_existing_recovery_value_equal_after_decimal_format_change_is_not_a_new_relaxation():
    profile = standard("a", "6", "10")
    old = base(lower="4.0", recovery_lower="5.0")
    value = s.ranges([entry(profile)], [profile], [old])
    s.validate_tightening([old | {"lower": "4", "recovery_lower": "5"}], [old], value)


def test_repeated_same_primary_phase_transfer_cannot_erase_stricter_existing_candidates():
    low, high = standard("fish", "4"), standard("fish", "8")
    prior = entry(
        low,
        inherited_standard_ids=[high["standard_id"]],
        source_issue="SOURCE_STAGE_CONFLICT",
        origin="PRODUCTION",
    )
    incoming = entry(low, origin="PRODUCTION")
    merged = s.merge_destination(prior, incoming, uuid4(), uuid4(), uuid4())
    result = s.ranges([merged], [low, high], [base()])
    assert set(merged["inherited_standard_ids"]) == {low["standard_id"], high["standard_id"]}
    assert result["effective_ranges"][0]["lower"] == "8" and result["state"] == "INCOMPLETE"


def test_manually_corrected_species_return_keeps_other_proven_species_boundary_until_confirmed():
    old_fish, corrected_fish = standard("a", "9"), standard("b", "3")
    prior, incoming = entry(old_fish, origin="MANUAL"), entry(corrected_fish, origin="MANUAL")
    merged = s.merge_destination(prior, incoming, uuid4(), "manual:" + str(uuid4()), uuid4())
    result = s.ranges([merged], [old_fish, corrected_fish], [base()])
    assert result["effective_ranges"][0]["lower"] == "9" and result["state"] == "INCOMPLETE"
    assert result["effective_ranges"][0]["lower_basis"][0]["species_id"] == "a"
