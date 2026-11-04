from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from huahai_iot_farm import formulas as f
from huahai_iot_farm.models import FormulaCompute, TemplateField
from huahai_iot_farm.repository import FarmError


def field(key="result", expression="a+b", scope="RECORD", inputs=None, unit="kg"):
    return {
        "key": key,
        "label": key,
        "value_type": "NUMBER",
        "unit": unit,
        "compute": {
            "expression": expression,
            "scope": scope,
            "inputs": inputs
            if inputs is not None
            else [
                {"name": "a", "source": "EXTRA_VALUE", "field_key": "a"},
                {"name": "b", "source": "EXTRA_VALUE", "field_key": "b"},
            ],
            "precision": 3,
        },
    }


def inputs():
    return [{"key": key, "label": key, "unit": "kg", "value_type": "NUMBER"} for key in ["a", "b"]]


def test_decimal_operations_conditions_and_reference_correction_are_separate():
    assert f.evaluate(f.compile_expression("a+b", ("a", "b")), {"a": "0.1", "b": "0.2"}, 3) == "0.300"
    assert f.evaluate(f.compile_expression("round(x, 2)", ("x",)), {"x": "2.675"}, 2) == "2.68"
    assert (
        f.evaluate(
            f.compile_expression("max(abs(x), 3) if x < 0 and not x == -1 else 1 / 0", ("x",)), {"x": "-5"}
        )
        == "5.000"
    )
    with pytest.raises(f.FormulaError, match="分母"):
        f.evaluate(f.compile_expression("1 / x", ("x",)), {"x": "0"})
    fields = inputs() + [field()]
    calculated = f.calculate(
        fields,
        {"a": "0.1", "b": "0.2"},
        {"source_intakes": [], "source_context": {"state": "EMPTY"}},
        "template",
        1,
        [{"field_key": "result", "intake_id": None, "corrected_value": "0.4", "reason": "现场参考校正"}],
    )
    row = calculated["calculation_snapshots"][0]
    assert row["calculated_value"] == "0.300" and row["corrected_value"] == "0.400"
    assert row["effective_value"] == "0.400" and row["correction_reason"] == "现场参考校正"
    assert row["inputs"][0]["value"] == "0.1" and calculated["reference_only"]
    assert row["formula_version"]["template_version"] == 1


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('id')",
        "open('x')",
        "x.__class__",
        "[x][0]",
        "2 ** 10",
        "x // 2",
        "lambda: 1",
        "[a for a in []]",
        "f'{x}'",
        "x | 1",
        "x=1",
        "round(x, ndigits=2)",
        "round(x,7)",
        "x if x else 2",
        "x > 1",
        "True",
        "float('nan')",
    ],
)
def test_unsafe_or_untyped_syntax_is_rejected(expression):
    with pytest.raises(f.FormulaError):
        f.compile_expression(expression, ("x",))


@pytest.mark.parametrize("value", ["NaN", "Infinity", "1e999", True, "1" * 40, [], None])
def test_input_ranges_and_types_are_bounded(value):
    with pytest.raises(f.FormulaError):
        f.evaluate(f.compile_expression("x+1", ("x",)), {"x": value})


def test_literal_depth_nodes_ranges_and_schema_precision_limits():
    for expression in ["1e999", "1" * 80, "+" * 30 + "1", "+".join(["1"] * 90)]:
        with pytest.raises(f.FormulaError):
            f.compile_expression(expression, ())
    with pytest.raises(ValidationError):
        FormulaCompute(expression="1", scope="RECORD", precision=True)
    with pytest.raises(ValidationError):
        TemplateField.model_validate({**field(), "value_type": "STRING"})


def test_configuration_validation_samples_units_sources_and_no_formula_chaining():
    assert (
        f.validate(inputs() + [field()], {"result": {"a": "800", "b": "30"}})["samples"][0][
            "calculated_value"
        ]
        == "830.000"
    )
    bad = inputs() + [field()]
    bad[1]["unit"] = "g"
    assert f.definition_errors(bad)[0]["reason_code"] == "FORMULA_UNIT_MISMATCH"
    missing = field(inputs=[{"name": "a", "source": "EXTRA_VALUE", "field_key": "absent"}], expression="a")
    assert f.definition_errors([missing])[0]["reason_code"] == "FORMULA_INPUT_INVALID"
    source = field(scope="RECORD", expression="a", inputs=[{"name": "a", "source": "SOURCE_AGE_DAYS"}])
    assert f.definition_errors([source])[0]["reason_code"] == "FORMULA_SCOPE_MISMATCH"
    cycle = field(key="x", expression="a", inputs=[{"name": "a", "source": "EXTRA_VALUE", "field_key": "x"}])
    codes = {error["reason_code"] for error in f.definition_errors([cycle])}
    assert {"FORMULA_COMPUTED_INPUT_FORBIDDEN", "FORMULA_CYCLE"} <= codes
    example = f.validate(inputs() + [field(expression="a/b")], {"result": {"a": "1", "b": "0"}})
    assert not example["valid"] and example["samples"][0]["error_code"] == "FORMULA_DIVISION_BY_ZERO"


def fact(kind, day, *, origin="A", target="B", identity="first", batch="same-batch"):
    when = datetime(2026, 10, day, 8, tzinfo=UTC)
    result = {
        "event_type": kind,
        "occurred_at": when,
        "received_at": when,
        "record_id": identity + "-record",
        "revision_id": identity + "-revision",
        "business_date": when.date(),
    }
    result["intakes"] = (
        []
        if kind == "TRANSFER"
        else [
            {
                "cycle_id": origin,
                "intake_id": identity,
                "batch_id": batch,
                "arrival_at": when,
                "initial_count": Decimal("100"),
                "initial_weight_kg": Decimal("2"),
            }
        ]
    )
    result["edges"] = [{"from_cycle_id": origin, "to_cycle_id": target}] if kind == "TRANSFER" else []
    return result


def test_intake_replay_transfer_before_supplement_does_not_leak_later_intake():
    first, transfer, later = (
        fact("STOCK", 1),
        fact("TRANSFER", 2, identity="transfer"),
        fact("SUPPLEMENT", 3, identity="later"),
    )
    when = datetime(2026, 10, 4, 8, tzinfo=UTC)
    b = f.replay_intakes([first, transfer, later], "B", when, ZoneInfo("Asia/Shanghai"))
    a = f.replay_intakes([first, transfer, later], "A", when, ZoneInfo("Asia/Shanghai"))
    assert [row["intake_id"] for row in b["source_intakes"]] == ["first"]
    assert [row["age_days"] for row in b["source_intakes"]] == [4]
    assert {row["intake_id"] for row in a["source_intakes"]} == {"first", "later"}
    assert {row["age_days"] for row in a["source_intakes"]} == {2, 4}
    assert not any("current_count" in row for row in a["source_intakes"])
    before = f.replay_intakes(
        [first, transfer, later], "A", datetime(2026, 10, 2, 12, tzinfo=UTC), ZoneInfo("Asia/Shanghai")
    )
    assert len(before["source_intakes"]) == 1
    voided = f.replay_intakes([transfer, later], "B", when, ZoneInfo("Asia/Shanghai"))
    assert voided["source_context"]["state"] == "UNKNOWN" and not voided["source_intakes"]
    corrected = fact("STOCK", 3, identity="first-corrected")
    assert (
        f.replay_intakes([transfer, corrected, later], "B", when, ZoneInfo("Asia/Shanghai"))[
            "source_context"
        ]["state"]
        == "UNKNOWN"
    )


def test_frozen_source_business_date_day_one_and_no_auto_source_totals():
    first = fact("STOCK", 1)
    first["business_date"] = date(2026, 9, 30)  # 原记录已冻结的基地日期，不能按今天时区改为10月1日。
    when = first["occurred_at"] + timedelta(hours=1)
    bundle = f.replay_intakes([first], "A", when, ZoneInfo("Pacific/Honolulu"), date(2026, 9, 30))
    assert bundle["source_intakes"][0]["age_days"] == 1
    second = fact("SUPPLEMENT", 2, identity="second")
    bundle = f.replay_intakes([first, second], "A", datetime(2026, 10, 3, tzinfo=UTC), ZoneInfo("UTC"))
    fields = [
        field(
            scope="SOURCE_INTAKE",
            expression="age",
            unit="天",
            inputs=[{"name": "age", "source": "SOURCE_AGE_DAYS"}],
        )
    ]
    result = f.calculate(fields, {}, bundle, "template", 1)
    assert len(result["calculation_snapshots"]) == 2 and "total" not in result
    assert [row["calculated_value"] for row in result["calculation_snapshots"]] == ["4.000", "2.000"]


def test_current_source_acl_masks_frozen_input_results_and_manual_correction():
    class Denied:
        def permissions(self):
            return {"production.read"}

        def record(self, identifier):
            raise FarmError("SCOPE_FORBIDDEN", "no source access", 403)

    bundle = f.replay_intakes([fact("STOCK", 1)], "A", datetime(2026, 10, 3, tzinfo=UTC), ZoneInfo("UTC"))
    fields = [
        field(scope="SOURCE_INTAKE", expression="n", inputs=[{"name": "n", "source": "SOURCE_INITIAL_COUNT"}])
    ]
    original = f.calculate(
        fields,
        {},
        bundle,
        "template",
        1,
        [
            {
                "field_key": "result",
                "intake_id": "first",
                "corrected_value": "99",
                "reason": "旧来源100改参考99",
            }
        ],
    )
    masked = f.filter_response(Denied(), {"items": [deepcopy(original)]})["items"][0]
    assert masked["source_intakes"][0]["age_days"] == 3
    assert masked["source_intakes"][0]["initial_count"] is None
    row = masked["calculation_snapshots"][0]
    assert all(
        row[key] is None
        for key in ["calculated_value", "corrected_value", "effective_value", "correction_reason"]
    )
    assert row["inputs"][0]["value"] is None and row["error_code"] == "SOURCE_INPUT_FORBIDDEN"
    assert original["calculation_snapshots"][0]["calculated_value"] == "100.000", (
        "presentation filtering never mutates immutable evidence"
    )
    assert (
        f.protect_snapshot(
            Denied(), {"revision_id": "old", "source_intakes": None, "calculation_snapshots": None}
        )["source_context"]["state"]
        == "NOT_RECORDED"
    )


def test_formula_keys_in_plain_extra_values_are_not_interpreted_as_structured_bundles():
    value = {
        "payload": {
            "extra_values": {
                "source_intakes": "现场备注",
                "calculation_snapshots": "普通文字",
                "revision_id": "现场编号",
            }
        }
    }
    assert f.filter_response(object(), value) == value


def test_plain_primitive_revision_name_and_null_snapshot_key_are_not_history_rows():
    value = {"extra_values": {"revision_id": "现场编号", "calculation_snapshots": None}}
    assert f.filter_response(object(), value) == value


def test_read_denial_collapses_source_rows_but_keeps_record_manual_reference():
    class WriteOnly:
        def permissions(self):
            return {"production.observation"}

    source = f.replay_intakes(
        [fact("STOCK", 1), fact("SUPPLEMENT", 2, identity="second")],
        "A",
        datetime(2026, 10, 3, tzinfo=UTC),
        ZoneInfo("UTC"),
    )
    source_fields = inputs() + [
        field(),
        field(
            key="age",
            scope="SOURCE_INTAKE",
            expression="n",
            unit="天",
            inputs=[{"name": "n", "source": "SOURCE_AGE_DAYS"}],
        ),
    ]
    raw = f.calculate(source_fields, {"a": "2", "b": "3"}, source, "template", 1)
    protected = f.protect_snapshot(WriteOnly(), raw)
    assert protected["source_context"] == {"state": "RESTRICTED", "reason_code": "PRODUCTION_READ_FORBIDDEN"}
    assert protected["source_intakes"] == []
    assert len(protected["calculation_snapshots"]) == 2, "source row count must not be inferable"
    assert protected["calculation_snapshots"][0]["calculated_value"] == "5.000"
    hidden = protected["calculation_snapshots"][1]
    assert hidden["source"] is None and hidden["intake_id"] is None and hidden["inputs"] == []
    assert all(
        hidden[key] is None
        for key in ["calculated_value", "corrected_value", "effective_value", "correction_reason"]
    )
    unverified = f.restricted_calculation(
        source_fields,
        {"a": "2", "b": "3"},
        "template",
        1,
        [
            {
                "field_key": "age",
                "intake_id": "user-input-only",
                "corrected_value": "7",
                "reason": "自己的未核验校正",
            }
        ],
        "record",
        "revision",
    )
    assert unverified["calculation_snapshots"][1]["unverified_corrections"][0]["corrected_value"] == "7"
    assert (
        "unverified_corrections"
        not in f.protect_snapshot(WriteOnly(), unverified)["calculation_snapshots"][1]
    )


def test_explicit_pagination_key_must_be_real_selected_column():
    from types import SimpleNamespace

    from huahai_iot_farm.repository import Tx

    tx = Tx(None)
    tx.pagination = True
    tx.execute = lambda *args: SimpleNamespace(description=[SimpleNamespace(name="template_id")])
    with pytest.raises(FarmError, match="分页主键"):
        tx.page("SELECT template_id FROM farm.form_templates", id_key="species_id")


def test_unrelated_structured_json_is_not_treated_as_a_formula_response():
    geometry_metadata = {
        "properties": {"source_intakes": [{"label": "普通自定义属性"}], "calculation_snapshots": []}
    }
    assert f.filter_response(object(), geometry_metadata) == geometry_metadata
