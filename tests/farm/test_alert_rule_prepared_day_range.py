"""日变快路必须保留原状态、因果时钟与完整事件证据；不连接外部服务。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from random import Random
from unittest.mock import patch

import pytest

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm import alert_rule_worker as worker
from huahai_iot_farm import rule_engine as engine

START = datetime(2026, 10, 30, tzinfo=UTC)
UNIT = "00000000-0000-4000-8000-000000000001"
ORG = "00000000-0000-4000-8000-000000000002"


def definition(**changes):
    leaf = {
        "op": "compare",
        "source": "WATER",
        "metric_code": 41206,
        "statistic": "DAY_RANGE",
        "comparison": "GT",
        "value": ".5",
        "timezone": "UTC",
        "minimum_samples": 2,
        "max_gap_seconds": 60,
        "minimum_coverage_percent": "80",
    }
    leaf.update(changes.pop("condition", {}))
    return engine.validate_definition(
        {
            "title": "本地合成日变规则",
            "unit_ids": [UNIT],
            "condition": leaf,
            "severity": "CRITICAL",
            "sustain_seconds": 30,
            "recovery_seconds": 30,
            "stale_after_seconds": 120,
            **changes,
        }
    )


def rows(count=32, *, start=START, spacing=30):
    return [
        {
            "event_id": str(index),
            "unit_id": UNIT,
            "metric_code": 41206,
            "value_text": str(Decimal(6) + Decimal(index) / 10),
            "observed_at": (start + timedelta(seconds=index * spacing)).isoformat(),
            "received_at": (start + timedelta(seconds=index * spacing)).isoformat(),
            "source_type": "DEVICE",
            "quality": "GOOD",
            "calibration_state": "VERIFIED",
            "current_source": True,
            "point_id": "probe",
            "gateway_id": "box",
            "channel_id": "oxygen",
            "point_profile": {"state": "UNPROVEN", "has_moved": False},
        }
        for index in range(count)
    ]


def run(items, state=None, *, rule=None, now=None, start=START, **kwargs):
    return worker._live_result(
        rule or definition(),
        items,
        deepcopy(state or {}),
        now=now or engine.instant(items[-1]["observed_at"]),
        effective=start,
        window_start=start,
        unit_id=UNIT,
        organization_id=ORG,
        baselines={},
        unavailable=set(),
        truncated=False,
        applicable=True,
        **kwargs,
    )


def reference(items, state=None, **kwargs):
    with patch.object(worker, "_prepare_day_range", return_value=None, create=True):
        return run(items, state, **kwargs)


def test_cold_day_range_does_not_materialize_each_prefix():
    items = rows(96)
    original = deepcopy(items)
    rule = definition(condition={"value": "1000"})
    with patch.object(center, "_result", wraps=center._result) as full:
        result = run(items, rule=rule)
    assert full.call_count <= 3, "稳定无事件日变不应逐前缀构造完整证据"
    assert result == reference(items, rule=rule)
    assert items == original


def test_canonical_evidence_work_grows_with_samples_not_all_prefixes():
    counts = []
    for count in (48, 96):
        with patch.object(engine, "_evidence_input", wraps=engine._evidence_input) as encoded:
            run(rows(count), rule=definition(condition={"value": "1000"}))
        counts.append(encoded.call_count)
        assert encoded.call_count <= count * 3
    assert counts[1] <= counts[0] * 2.5


def test_unchanged_warm_scan_does_not_prepare_all_evidence_again():
    items = rows(48)
    rule = definition(condition={"value": "1000"})
    state = reference(items, rule=rule)[0]
    with patch.object(engine, "_evidence_input", wraps=engine._evidence_input) as encoded:
        actual = run(items, state, rule=rule)
    assert actual == reference(items, state, rule=rule)
    assert encoded.call_count <= len(items)


@pytest.mark.parametrize("case", ["cold", "warm", "expired", "coverage", "gap", "duplicate", "received_late"])
def test_full_state_events_and_sha_equal_original(case):
    items = rows()
    rule, now, state = definition(), None, None
    if case == "warm":
        state = reference(items[:20])[0]
    elif case == "expired":
        now = engine.instant(items[-1]["observed_at"]) + timedelta(seconds=121)
    elif case == "coverage":
        items = rows(start=START + timedelta(minutes=3))
        rule = definition(condition={"minimum_coverage_percent": "70"})
    elif case == "gap":
        items = items[:5] + items[10:]
    elif case == "duplicate":
        items.insert(5, {**items[5], "event_id": "duplicate"})
    elif case == "received_late":
        for item in items:
            item["received_at"] = (START + timedelta(hours=2)).isoformat()
    original = deepcopy(items)
    assert run(items, state, rule=rule, now=now) == reference(items, state, rule=rule, now=now)
    assert items == original


def test_late_seed_keeps_recovered_history_notification_policy():
    items = rows(16)
    initial = reference(items[:6])[0]
    items[-1]["received_at"] = (START + timedelta(hours=1)).isoformat()
    result = run(items, initial)
    assert result == reference(items, initial)
    assert result[2], "必须真的比较到异常事件"


@pytest.mark.parametrize(
    "timezone,start",
    [
        ("UTC", START + timedelta(hours=23, minutes=58)),
        ("Asia/Shanghai", START + timedelta(hours=15, minutes=58)),
        ("America/New_York", datetime(2026, 11, 1, 4, tzinfo=UTC)),
    ],
)
def test_midnight_and_dst_match_original(timezone, start):
    items = rows(12, start=start, spacing=1800 if timezone == "America/New_York" else 30)
    rule = definition(condition={"timezone": timezone, "max_gap_seconds": 3600}, stale_after_seconds=7200)
    assert run(items, rule=rule, start=start) == reference(items, rule=rule, start=start)


@pytest.mark.parametrize(
    "change", ["second_probe", "unordered", "bad", "calibration", "conflict", "move", "until", "identity"]
)
def test_unsupported_inputs_use_full_path(change):
    items = rows(14)
    if change == "second_probe":
        items[5]["point_id"] = "other"
    elif change == "unordered":
        items[4], items[5] = items[5], items[4]
    elif change == "bad":
        items[5]["quality"] = "BAD"
    elif change == "calibration":
        items[5]["calibration_state"] = "UNVERIFIED"
    elif change == "conflict":
        items.insert(5, {**items[5], "value_text": "40", "event_id": "conflict"})
    elif change == "move":
        items[5]["point_profile"] = {"state": "RESOLVED", "has_moved": True, "actual_at": START.isoformat()}
    elif change == "identity":
        items[5]["point_id"] = []
    else:
        items[5]["point_profile"]["valid_until"] = (START + timedelta(minutes=2)).isoformat()
    expected = reference(items)
    with patch.object(center, "_result", wraps=center._result) as full:
        actual = run(items)
    assert actual == expected
    assert full.call_count > 3


@pytest.mark.parametrize("state", [[], {}])
def test_malformed_profile_state_falls_back_without_a_new_crash(state):
    items = rows(14)
    items[5]["point_profile"]["state"] = state
    expected = reference(items)
    with patch.object(center, "_result", wraps=center._result) as full:
        actual = run(items)
    assert actual == expected
    assert full.call_count > 3


def test_each_summary_has_the_exact_canonical_prefix_sha():
    items = rows(24)
    items.insert(4, {**items[4], "event_id": "旧重复", "received_at": None})
    for item in items:
        item["point_profile"] = {
            "state": "RESOLVED",
            "has_moved": False,
            "measurement_role": "中文水层",
            "depth_m": "0.5",
        }
    rule = definition()
    now = engine.instant(items[-1]["observed_at"])
    prepared = worker._prepare_day_range(
        rule,
        [(item, "unused", engine.instant(item["observed_at"])) for item in items],
        now=now,
        unit_id=UNIT,
        organization_id=ORG,
        unavailable=set(),
        truncated=False,
    )
    assert prepared is not None
    for item in items:
        for offset in (timedelta(0), timedelta(microseconds=1)):
            at = engine.instant(item["observed_at"]) + offset
            prefix = [row for row in items if engine.instant(row["observed_at"]) <= at]
            full = center._result(rule, prefix, now=at, unit_id=UNIT)
            summary, _ = prepared.at(at)
            for key in ("truth", "observed_at", "input_fingerprint"):
                assert summary[key] == full[key], (at, key)
            if summary["truth"] != "UNKNOWN":
                assert summary["clock_at"] == full["clock_at"]
                assert summary["input_received_at"] == full["input_received_at"]


def test_coverage_unknown_keeps_last_actually_advanced_sha():
    items = rows(6)
    rule = definition()
    actual = run(items, rule=rule, now=START + timedelta(seconds=188))
    assert actual == reference(items, rule=rule, now=START + timedelta(seconds=188))
    assert actual[1]["truth"] == "UNKNOWN"
    assert "覆盖不足" in actual[1]["missing"][0]
    last = center._result(rule, items, now=engine.instant(items[-1]["observed_at"]), unit_id=UNIT)
    assert actual[0]["input_fingerprint"] == last["input_fingerprint"]
    assert actual[0]["input_fingerprint"] is not None


def overnight_rows(*, received_late=False):
    offsets = (0, 86340, 86400, 86430, 86460)
    items = rows(len(offsets))
    for item, offset, value in zip(items, offsets, ("6", "8", "6", "6.1", "6.2"), strict=True):
        item.update(
            value_text=value,
            observed_at=(START + timedelta(seconds=offset)).isoformat(),
            received_at=(START + timedelta(seconds=90000 if received_late else offset)).isoformat(),
        )
    return items


@pytest.mark.parametrize("received_late", [False, True])
def test_closed_overnight_episode_preserves_notification_causality(received_late):
    items = overnight_rows(received_late=received_late)
    rule = definition(
        condition={"max_gap_seconds": 86400, "minimum_coverage_percent": "1"}, sustain_seconds=0
    )
    actual = run(items, rule=rule)
    assert actual == reference(items, rule=rule)
    closed = [emission for emission in actual[2] if emission[3] is not None]
    assert [emission[1] for emission in closed] == ["OPEN", "RECOVER"]
    assert all(emission[3]["notify"] is (not received_late) for emission in closed)


def test_existing_active_episode_recovers_without_reopening():
    items = overnight_rows()
    rule = definition(
        condition={"max_gap_seconds": 86400, "minimum_coverage_percent": "1"}, sustain_seconds=0
    )
    state = reference(items[:2], rule=rule)[0]
    assert state["active"]
    actual = run(items, state, rule=rule)
    assert actual == reference(items, state, rule=rule)
    assert not actual[0]["active"]
    assert [emission[1] for emission in actual[2]] == ["RECOVER"]


def test_stable_managed_source_uses_fast_path_and_full_historical_proof():
    items = rows(40)
    for item in items:
        item["collection_provenance"] = {
            "managed": True,
            "resolution_state": "RESOLVED",
            "organization_id": ORG,
            "unit_id": UNIT,
            "effective_from": (START - timedelta(days=1)).isoformat(),
            "effective_until": None,
            "is_current": True,
        }
    rule = definition(condition={"value": "1000"})
    with patch.object(center, "_result", wraps=center._result) as full:
        actual = run(items, rule=rule)
    assert full.call_count <= 3
    assert actual == reference(items, rule=rule)


@pytest.mark.parametrize(
    "change", ["semantic", "source_end", "source_unresolved", "future_effective", "schedule"]
)
def test_additional_guards_preserve_full_path(change):
    items, rule = rows(12), definition()
    kwargs = {}
    if change == "semantic":
        items[5]["metric_binding"] = {"metric_code": 41206, "metric_version_id": "unknown"}
    elif change in {"source_end", "source_unresolved"}:
        items[5]["collection_provenance"] = {
            "managed": True,
            "resolution_state": "CONFLICT" if change == "source_unresolved" else "RESOLVED",
            "organization_id": ORG,
            "unit_id": UNIT,
            "effective_from": START.isoformat(),
            "effective_until": (START + timedelta(minutes=5)).isoformat() if change == "source_end" else None,
        }
    elif change == "future_effective":
        kwargs["start"] = START + timedelta(days=1)
    else:
        rule = definition(time_window={"start": "00:00", "end": "08:00", "timezone": "UTC"})
    assert run(items, rule=rule, **kwargs) == reference(items, rule=rule, **kwargs)


def test_event_full_check_retries_from_original_state_on_mismatch(monkeypatch):
    original = worker._prepare_day_range

    def corrupt(*args, **kwargs):
        prepared = original(*args, **kwargs)
        assert prepared is not None
        read = prepared.at

        def wrong(at):
            value, spans = read(at)
            if value["truth"] != "UNKNOWN":
                # 保留每次真实采样可推进，专门验证事件边界的完整求值兜底。
                value["input_fingerprint"] = sha256(at.isoformat().encode()).hexdigest()
            return value, spans

        prepared.at = wrong
        return prepared

    items = rows()
    expected = reference(items)
    monkeypatch.setattr(worker, "_prepare_day_range", corrupt)
    assert run(items) == expected


def test_seeded_stable_sequences_match_full_state_and_events():
    random = Random(20261101)
    eligible = 0
    for case in range(40):
        items = rows(18)
        offset = 0
        for item in items:
            offset += random.choice((0, 1, 30, 60, 120) if case % 2 else (1, 30, 60, 120))
            item.update(
                observed_at=(START + timedelta(seconds=offset)).isoformat(),
                received_at=(START + timedelta(seconds=offset + random.choice((0, 1000)))).isoformat(),
                value_text=str(random.choice(("0", "6", "6.1", "8"))),
            )
        rule = definition(
            condition={
                "comparison": random.choice(("LT", "LTE", "GT", "GTE")),
                "minimum_coverage_percent": str(random.choice((1, 50, 80, 100))),
                "max_gap_seconds": random.choice((30, 60, 120)),
            },
            sustain_seconds=random.choice((0, 30, 60)),
            recovery_seconds=random.choice((0, 30)),
        )
        state = reference(items[:8], rule=rule)[0] if case % 2 else None
        at = engine.instant(items[-1]["observed_at"]) + timedelta(seconds=case % 3 * 61)
        eligible += (
            worker._prepare_day_range(
                rule,
                [(item, "unused", engine.instant(item["observed_at"])) for item in items],
                now=at,
                unit_id=UNIT,
                organization_id=ORG,
                unavailable=set(),
                truncated=False,
            )
            is not None
        )
        assert run(items, state, rule=rule, now=at) == reference(items, state, rule=rule, now=at), case
    assert eligible >= 20


def test_ambiguous_midnight_remains_on_the_full_path():
    start = datetime(2026, 11, 1, 4, tzinfo=UTC)
    items = rows(9, start=start, spacing=1800)
    rule = definition(
        condition={"timezone": "America/Havana", "max_gap_seconds": 3600}, stale_after_seconds=7200
    )
    with patch.object(center, "_result", wraps=center._result) as full:
        actual = run(items, rule=rule, start=start)
    assert actual == reference(items, rule=rule, start=start)
    assert full.call_count > 3


def test_unexpected_preparation_error_is_not_a_business_unknown(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("合成内部故障")

    monkeypatch.setattr(worker, "_prepare_day_range", broken)
    with pytest.raises(RuntimeError, match="合成内部故障"):
        run(rows())
