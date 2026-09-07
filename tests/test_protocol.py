from __future__ import annotations

import json

import pytest

from huahai_iot.protocol import (
    Direction,
    JSONLStreamParser,
    ProtocolValidationError,
    Quality,
    SourceType,
    TimeSource,
    parse_jsonl_line,
    validate_code_direction,
)

RECEIVED_AT = 1_800_000_000
DEVICE_TIMESTAMP = 1_700_000_000


def make_line(
    *,
    code: object = 41206,
    node_id: object = "aquaculture_station_01",
    timestamp: object = DEVICE_TIMESTAMP,
    value: object = 6.82,
    wire_type: object = "json",
    include_timestamp: bool = True,
    include_value: bool = True,
    newline: bool = True,
) -> bytes:
    data: dict[str, object] = {"node_id": node_id}
    if include_timestamp:
        data["timestamp"] = timestamp
    if include_value:
        data["value"] = value
    payload = {"code": code, "type": wire_type, "data": data}
    suffix = "\n" if newline else ""
    return (json.dumps(payload, ensure_ascii=False) + suffix).encode("utf-8")


def assert_rejected(reason_code: str, line: bytes, **kwargs: object) -> None:
    with pytest.raises(ProtocolValidationError) as captured:
        parse_jsonl_line(line, received_at=RECEIVED_AT, **kwargs)
    assert captured.value.reason_code == reason_code


def test_parse_valid_utf8_jsonl_observation() -> None:
    message = parse_jsonl_line(
        make_line(node_id="水产基地_01"),
        received_at=RECEIVED_AT,
    )

    assert message.code == 41206
    assert message.direction is Direction.SITE_TO_SERVER
    assert message.node_id == "水产基地_01"
    assert message.timestamp == DEVICE_TIMESTAMP
    assert message.value == pytest.approx(6.82)
    assert message.raw_value == "6.82"
    assert message.metric.name == "溶解氧"
    assert message.source_type is SourceType.DEVICE
    assert message.quality is Quality.GOOD
    assert message.time_source is TimeSource.DEVICE_RTC
    assert message.received_at == RECEIVED_AT


def test_numeric_string_is_compatible_but_auditable_and_suspect() -> None:
    message = parse_jsonl_line(
        make_line(value=" 6.820 "),
        received_at=RECEIVED_AT,
    )

    assert message.value == pytest.approx(6.82)
    assert message.raw_value == " 6.820 "
    assert message.data["value"] == " 6.820 "
    assert message.used_compatibility_conversion is True
    assert message.quality is Quality.SUSPECT


def test_tdengine_numeric_raw_value_must_fit_frozen_schema() -> None:
    assert_rejected("raw_value_too_long", make_line(value="1" * 65))


def test_string_metric_is_not_coerced() -> None:
    message = parse_jsonl_line(
        make_line(code=42413, value="fingerling"),
        received_at=RECEIVED_AT,
    )
    assert message.value == "fingerling"
    assert message.raw_value == "fingerling"
    assert message.used_compatibility_conversion is False


@pytest.mark.parametrize("online", [True, False])
def test_heartbeat_accepts_explicit_boolean_online_state(online: bool) -> None:
    message = parse_jsonl_line(
        make_line(code=40105, value=online),
        received_at=RECEIVED_AT,
    )
    assert message.value is online
    assert message.raw_value == ("true" if online else "false")
    assert message.metric.name == "在线状态"
    assert message.value_was_inferred is False


def test_heartbeat_may_omit_value_without_mutating_raw_data() -> None:
    message = parse_jsonl_line(
        make_line(code=40105, include_value=False),
        received_at=RECEIVED_AT,
    )
    assert message.value is True
    assert message.raw_value == "true"
    assert "value" not in message.data
    assert message.value_was_inferred is True
    assert message.quality is Quality.GOOD


@pytest.mark.parametrize("value", [1, 0, "true", None])
def test_heartbeat_rejects_non_boolean_explicit_value(value: object) -> None:
    assert_rejected("invalid_value_type", make_line(code=40105, value=value))


def test_missing_timestamp_uses_server_receive_time_and_marks_suspect() -> None:
    message = parse_jsonl_line(
        make_line(include_timestamp=False),
        received_at=RECEIVED_AT,
    )
    assert message.timestamp == RECEIVED_AT
    assert message.time_source is TimeSource.SERVER_RECEIVE
    assert message.quality is Quality.SUSPECT


def test_missing_timestamp_rejects_non_server_time_source() -> None:
    assert_rejected(
        "incompatible_time_source",
        make_line(include_timestamp=False),
        time_source=TimeSource.BACKFILL,
    )


def test_invalid_time_source_is_never_silently_ignored() -> None:
    assert_rejected(
        "invalid_time_source",
        make_line(include_timestamp=False),
        time_source="NOT_A_TIME_SOURCE",
    )


def test_explicit_source_quality_and_backfill_time_source_are_preserved() -> None:
    message = parse_jsonl_line(
        make_line(),
        received_at=RECEIVED_AT,
        source_type=SourceType.TEST_GENERATOR,
        quality=Quality.BAD,
        time_source=TimeSource.BACKFILL,
    )
    assert message.source_type is SourceType.TEST_GENERATOR
    assert message.quality is Quality.BAD
    assert message.time_source is TimeSource.BACKFILL


@pytest.mark.parametrize(
    ("code", "value"),
    [
        (42403, -1),
        (42403, 1000.5),
        (41102, 101),
        (41202, 14.1),
        (41207, -0.01),
        (41101, 1000.0),
        (41206, 1e300),
        (42404, 1e100),
    ],
)
def test_physically_impossible_values_are_retained_but_marked_bad(
    code: int, value: float
) -> None:
    message = parse_jsonl_line(
        make_line(code=code, value=value),
        received_at=RECEIVED_AT,
    )
    assert message.value == value
    assert message.quality is Quality.BAD


def test_negative_temperature_is_not_misclassified_as_impossible() -> None:
    message = parse_jsonl_line(
        make_line(code=41101, value=-5.0),
        received_at=RECEIVED_AT,
    )
    assert message.quality is Quality.GOOD


@pytest.mark.parametrize("legacy_code", [110, 111, 117])
def test_legacy_three_digit_codes_are_explicitly_rejected(legacy_code: int) -> None:
    assert_rejected("legacy_three_digit_code", make_line(code=legacy_code))


def test_unknown_production_code_is_explicitly_rejected() -> None:
    assert_rejected("unknown_production_code", make_line(code=41999))


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (42202, "computed_metric_not_device_reportable"),
        (42208, "metric_pending_protocol_revision"),
    ],
)
def test_device_cannot_report_computed_or_unapproved_metrics(
    code: int, reason: str
) -> None:
    assert_rejected(reason, make_line(code=code, value=10))


@pytest.mark.parametrize("code", [42202, 42208])
def test_test_generator_may_exercise_nonproduction_metric_schema(code: int) -> None:
    message = parse_jsonl_line(
        make_line(code=code, value=10),
        source_type=SourceType.TEST_GENERATOR,
        received_at=RECEIVED_AT,
    )
    assert message.source_type is SourceType.TEST_GENERATOR


def test_wrong_direction_is_rejected_before_schema_lookup() -> None:
    assert_rejected("direction_mismatch", make_line(code=30212))


def test_validate_code_direction_covers_all_v21_roles() -> None:
    assert validate_code_direction(10101) is Direction.DISPLAY_TO_SERVER
    assert validate_code_direction(22401) is Direction.SERVER_TO_DISPLAY
    assert validate_code_direction(30212) is Direction.SERVER_TO_SITE
    assert validate_code_direction(41206) is Direction.SITE_TO_SERVER
    assert validate_code_direction(50101) is Direction.SERVER_TO_TERMINAL
    assert validate_code_direction(60212) is Direction.TERMINAL_TO_SERVER


@pytest.mark.parametrize("code", [None, True, "41206", 4120, 71206])
def test_invalid_code_shapes_are_rejected(code: object) -> None:
    with pytest.raises(ProtocolValidationError):
        validate_code_direction(code)


@pytest.mark.parametrize("node_id", [None, 42, "", "   ", "site\x00bad"])
def test_node_id_is_required_and_validated(node_id: object) -> None:
    assert_rejected("invalid_node_id", make_line(node_id=node_id))


def test_node_id_must_fit_postgresql_and_registry_boundary() -> None:
    assert_rejected("node_id_too_long", make_line(node_id="n" * 129))


@pytest.mark.parametrize("timestamp", [None, True, "1700000000", 0, -1])
def test_timestamp_must_be_a_positive_integer_when_present(timestamp: object) -> None:
    assert_rejected("invalid_timestamp", make_line(timestamp=timestamp))


def test_future_timestamp_is_rejected() -> None:
    assert_rejected(
        "future_timestamp",
        make_line(timestamp=RECEIVED_AT + 301),
        future_tolerance_seconds=300,
    )


@pytest.mark.parametrize("value", [True, None, {}, [], "not-a-number", ""])
def test_numeric_metric_rejects_invalid_values(value: object) -> None:
    reason = (
        "invalid_value_type"
        if value in (True, None) or isinstance(value, (dict, list))
        else "invalid_numeric_value"
    )
    assert_rejected(
        reason,
        make_line(value=value),
    )


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_numeric_metric_rejects_non_finite_strings(value: str) -> None:
    assert_rejected("non_finite_numeric_value", make_line(value=value))


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_numeric_metric_rejects_non_finite_json_numbers(value: float) -> None:
    assert_rejected("non_finite_numeric_value", make_line(value=value))


def test_string_metric_rejects_number_and_blank_string() -> None:
    assert_rejected("invalid_value_type", make_line(code=42413, value=3))
    assert_rejected("empty_string_value", make_line(code=42413, value="  "))


def test_growth_stage_requires_lowercase_english_enum() -> None:
    assert_rejected("invalid_enum_value", make_line(code=42413, value="成鱼"))
    assert_rejected("invalid_enum_value", make_line(code=42413, value="Adult"))
    accepted = parse_jsonl_line(
        make_line(code=42413, value="adult"), received_at=RECEIVED_AT
    )
    assert accepted.value == "adult"


def test_breed_string_is_not_mistaken_for_growth_stage_enum() -> None:
    message = parse_jsonl_line(
        make_line(code=42405, value="草鱼"), received_at=RECEIVED_AT
    )
    assert message.value == "草鱼"


@pytest.mark.parametrize("source", [SourceType.DEVICE, SourceType.TEST_GENERATOR])
def test_dna_inspection_cannot_arrive_as_ordinary_telemetry(
    source: SourceType,
) -> None:
    assert_rejected(
        "inspection_metric_requires_governed_source",
        make_line(code=42414, value="dna-breed-01"),
        source_type=source,
    )


def test_dna_inspection_accepts_governed_lab_source() -> None:
    message = parse_jsonl_line(
        make_line(code=42414, value="dna-breed-01"),
        source_type=SourceType.LAB,
        received_at=RECEIVED_AT,
    )
    assert message.source_type is SourceType.LAB


def test_value_is_required() -> None:
    assert_rejected("missing_value", make_line(include_value=False))


def test_type_may_be_omitted_but_other_types_are_rejected() -> None:
    payload = {
        "code": 41206,
        "data": {
            "node_id": "pond_01",
            "timestamp": DEVICE_TIMESTAMP,
            "value": 6.8,
        },
    }
    message = parse_jsonl_line((json.dumps(payload) + "\n").encode(), received_at=RECEIVED_AT)
    assert message.wire_type == "json"
    assert_rejected("unsupported_wire_type", make_line(wire_type="hex"))


def test_jsonl_framing_and_utf8_are_strict() -> None:
    assert_rejected("missing_newline", make_line(newline=False))
    assert_rejected("invalid_utf8", b'{"code":41206,"data":{"node_id":"\xff"}}\n')
    assert_rejected("multiple_or_multiline_records", make_line() + make_line())
    assert_rejected("empty_record", b"\n")


def test_duplicate_json_keys_are_rejected() -> None:
    duplicate = (
        b'{"code":41206,"code":41201,"type":"json",'
        b'"data":{"node_id":"pond_01","timestamp":1700000000,"value":6.8}}\n'
    )
    assert_rejected("duplicate_json_key", duplicate)


def test_data_mapping_is_read_only_and_raw_json_is_preserved() -> None:
    line = make_line()
    message = parse_jsonl_line(line, received_at=RECEIVED_AT)
    assert message.raw_json == line.decode().removesuffix("\n")
    with pytest.raises(TypeError):
        message.data["value"] = 0  # type: ignore[index]


def test_incremental_stream_parser_handles_fragmented_and_batched_records() -> None:
    first = make_line(code=41206, value=6.8)
    second = make_line(code=41201, value=24.1)
    parser = JSONLStreamParser(source_type=SourceType.TEST_GENERATOR)

    assert parser.feed(first[:20], received_at=RECEIVED_AT) == []
    messages = parser.feed(first[20:] + second, received_at=RECEIVED_AT)
    assert [message.code for message in messages] == [41206, 41201]
    assert all(message.source_type is SourceType.TEST_GENERATOR for message in messages)
    assert parser.buffered_bytes == 0
    assert parser.finish() == []
    assert parser.finish() == []


def test_stream_parser_rejects_unterminated_tail() -> None:
    parser = JSONLStreamParser()
    assert parser.feed(make_line(newline=False), received_at=RECEIVED_AT) == []
    with pytest.raises(ProtocolValidationError) as captured:
        parser.finish()
    assert captured.value.reason_code == "missing_newline"


def test_stream_parser_enforces_line_limit_before_newline() -> None:
    parser = JSONLStreamParser(max_line_bytes=20)
    with pytest.raises(ProtocolValidationError) as captured:
        parser.feed(b"x" * 21, received_at=RECEIVED_AT)
    assert captured.value.reason_code == "line_too_long"
