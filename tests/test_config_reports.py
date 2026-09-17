from __future__ import annotations

import json

import pytest

from huahai_iot.config_reports import (
    MAX_CHANNELS_PER_REPORT,
    MAX_CHANNELS_ROLLING,
    MAX_REPORT_BYTES,
    REPORT_SCHEMA,
    ChannelReport,
    ReportError,
    build_report,
    parse_report,
    parse_report_topic,
    report_hash,
    report_topic,
    serialize_report,
    split_channel_batches,
)

NODE = "ed1-yangjiang-01"


def channel(channel_id="soil-temperature", status="OK", **extra):
    value = {"channel_id": channel_id, "status": status}
    value.update(extra)
    return value


def report_mapping(channels=None):
    return {
        "schema": REPORT_SCHEMA,
        "node": NODE,
        "epoch": 3,
        "nonce": "nonce-3",
        "boot_id": "boot-3",
        "report_seq": 7,
        "config_revision": 12,
        "app_version": "2.1.0",
        "queue_pending": 4,
        "clock_valid": True,
        "channels": channels or [
            channel("soil-temperature", "OK", last_read_at_ms=1800000000000),
            channel("soil-moisture", "TIMEOUT", error_code="SENSOR_RESPONSE_TIMEOUT"),
            channel("soil-ec", "READ_ERROR", error_code="CRC_INVALID"),
            channel("soil-ph", "DISABLED"),
        ],
    }


def test_valid_report_round_trips_and_exposes_no_measurement_value():
    report = parse_report(serialize_report(report_mapping()), expected_node=NODE)
    assert report.node == NODE
    assert report["config_revision"] == 12
    assert report.channel_ids == ("soil-temperature", "soil-moisture", "soil-ec", "soil-ph")
    assert "value" not in report["channels"][0]
    assert json.loads(serialize_report(report)) == report_mapping()


def test_build_report_validates_primitive_fields_and_hashes_canonical_bytes():
    report = build_report(
        node=NODE,
        epoch=3,
        nonce="nonce-3",
        boot_id="boot-3",
        report_seq=7,
        config_revision=12,
        app_version="2.1.0",
        queue_pending=4,
        clock_valid=True,
        channels=[ChannelReport("soil-temperature", "OK", last_read_at_ms=1800000000000)],
    )
    raw = serialize_report(report)
    assert raw == serialize_report(report_mapping(channels=[channel(
        "soil-temperature", "OK", last_read_at_ms=1800000000000
    )]))
    assert report_hash(raw) == report_hash(report)


def test_duplicate_and_unknown_wire_keys_are_rejected():
    raw = serialize_report(report_mapping())
    duplicate = raw.replace(b'"schema":"HH-DEVICE-REPORT-v1"',
                            b'"schema":"HH-DEVICE-REPORT-v1","schema":"HH-DEVICE-REPORT-v1"')
    with pytest.raises(ReportError) as duplicate_error:
        parse_report(duplicate)
    assert duplicate_error.value.reason_code == "DUPLICATE_REPORT_KEY"

    unknown = dict(report_mapping())
    unknown["secret"] = "must-not-be-accepted"
    with pytest.raises(ReportError) as unknown_error:
        parse_report(unknown)
    assert unknown_error.value.reason_code == "INVALID_REPORT_FIELDS"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("epoch", True),
        ("report_seq", False),
        ("config_revision", 1.5),
        ("queue_pending", -1),
        ("clock_valid", 1),
        ("report_seq", 0),
        ("app_version", ""),
    ],
)
def test_counters_and_booleans_are_exactly_typed(field, value):
    body = report_mapping()
    body[field] = value
    with pytest.raises(ReportError):
        parse_report(body)


@pytest.mark.parametrize(
    "item",
    [
        channel("soil-temperature", "UNKNOWN"),
        channel("soil-temperature", "READ_ERROR", error_code="raw probe text"),
        channel("soil-temperature", "READ_ERROR", error_code="password=secret"),
        channel("soil-temperature", "OK", last_read_at_ms=0),
        channel("soil-temperature", "OK", last_read_at_ms=True),
        {"channel_id": "soil-temperature", "status": "OK", "value": 0},
    ],
)
def test_channel_statuses_have_no_raw_errors_or_numeric_probe_fallback(item):
    with pytest.raises(ReportError):
        parse_report(report_mapping(channels=[item]))


def test_channel_count_and_duplicate_identity_are_bounded():
    channels = [channel("channel-" + str(index)) for index in range(MAX_CHANNELS_PER_REPORT + 1)]
    with pytest.raises(ReportError) as count_error:
        parse_report(report_mapping(channels=channels))
    assert count_error.value.reason_code == "REPORT_CHANNEL_COUNT_EXCEEDED"

    duplicated = [channel("same"), channel("same")]
    with pytest.raises(ReportError) as duplicate_error:
        parse_report(report_mapping(channels=duplicated))
    assert duplicate_error.value.reason_code == "DUPLICATE_CHANNEL_ID"


def test_rolling_batches_cover_at_most_64_channels_in_sixteen_channel_frames():
    channels = [channel("channel-" + str(index)) for index in range(MAX_CHANNELS_ROLLING)]
    batches = split_channel_batches(channels)
    assert [len(batch) for batch in batches] == [16, 16, 16, 16]
    assert [item.channel_id for batch in batches for item in batch] == [
        "channel-" + str(index) for index in range(MAX_CHANNELS_ROLLING)
    ]
    with pytest.raises(ReportError) as error:
        split_channel_batches(channels + [channel("channel-64")])
    assert error.value.reason_code == "REPORT_ROLLING_LIMIT_EXCEEDED"


def test_empty_channel_batch_is_valid_without_inventing_probe_results():
    body = report_mapping()
    body["channels"] = []
    parsed = parse_report(body)
    assert parsed.channels == ()
    assert split_channel_batches([]) == ()


def test_report_topic_is_exact_per_node_path():
    topic = report_topic(NODE)
    assert topic == "huahai/control/v1/devices/ed1-yangjiang-01/reported"
    assert parse_report_topic(topic) == NODE
    for invalid in (
        topic + "/extra",
        topic.replace(NODE, "+"),
        topic.replace("/reported", "/desired"),
        "huahai/control/v1/devices/other/reported",
    ):
        if invalid.endswith("/reported") and "other" in invalid:
            assert parse_report_topic(invalid) == "other"
        else:
            with pytest.raises(ReportError):
                parse_report_topic(invalid)


def test_wire_bytes_are_rejected_before_json_parsing_when_over_bound():
    with pytest.raises(ReportError) as error:
        parse_report(b"{" + b"x" * MAX_REPORT_BYTES)
    assert error.value.reason_code == "REPORT_SIZE_EXCEEDED"


def test_mapping_input_cannot_use_mutable_bytearray_or_non_mapping():
    with pytest.raises(ReportError):
        parse_report(bytearray(serialize_report(report_mapping())))
    with pytest.raises(ReportError):
        parse_report([("schema", REPORT_SCHEMA)])
