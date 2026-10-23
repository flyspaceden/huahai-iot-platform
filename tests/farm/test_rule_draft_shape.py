from copy import deepcopy
from uuid import uuid4

import pytest

from huahai_iot_farm.rule_engine import validate_draft_shape


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"title": "待核对", "unit_ids": []},
        {"condition": {"op": "compare", "source": "", "value": ""}},
        {"condition": {"op": "all", "conditions": []}},
    ],
)
def test_incomplete_candidates_remain_incomplete(value):
    before = deepcopy(value)
    assert validate_draft_shape(value, allow_rule_id=False) == before
    assert value == before


@pytest.mark.parametrize(
    "value",
    [
        {"condition": {"op": []}},
        {"condition": {"op": {}}},
        {"condition": {"op": "all", "conditions": {"op": "compare"}}},
        {"condition": {"op": "any", "conditions": [None]}},
        {"condition": {"op": "compare", "value": {"value": "4"}}},
        {"condition": {"op": "compare", "metric_code": True}},
        {"condition": {"op": "compare", "metric_code": float("nan")}},
        {"unit_ids": "wrong-type"},
        {"species_ids": ["not-an-id"]},
        {"time_window": {"timezone": {"name": "UTC"}}},
        {"sustain_seconds": "60"},
        {"title": {"name": "wrong-type"}},
        {"condition": {"op": "compare", "script": "not-executed"}},
    ],
)
def test_non_renderable_or_unsafe_fields_cannot_enter_shared_drafts(value):
    with pytest.raises(ValueError):
        validate_draft_shape(value)


def test_depth_and_node_budget_are_checked_before_serialization():
    condition = {"op": "compare"}
    for _ in range(100):
        condition = {"op": "all", "conditions": [condition]}
    with pytest.raises(ValueError, match="层级"):
        validate_draft_shape({"condition": condition})


def test_import_cannot_supply_a_rule_identity():
    with pytest.raises(ValueError):
        validate_draft_shape({"rule_id": str(uuid4())}, allow_rule_id=False)
