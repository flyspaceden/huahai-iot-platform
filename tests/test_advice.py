from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from huahai_iot.advice import (
    AdviceSeverity,
    AdviceStatus,
    DataQuality,
    InvalidAdviceTransition,
    TelemetryReading,
    create_water_quality_advice,
    evaluate_water_quality,
    expire_advice,
    is_dashboard_visible,
    review_advice,
)

NOW = datetime(2026, 8, 30, 5, 0, tzinfo=UTC)


def safe_water_readings() -> tuple[TelemetryReading, ...]:
    return (
        TelemetryReading("tel-do", 41206, 5.0, NOW, unit="mg/L"),
        TelemetryReading("tel-ph", 41202, 6.5, NOW, unit="-"),
        TelemetryReading("tel-ammonia", 41207, 0.5, NOW, unit="mg/L"),
        TelemetryReading("tel-nitrite", 41208, 0.1, NOW, unit="mg/L"),
    )


class WaterQualityGateTests(unittest.TestCase):
    def test_documented_boundaries_are_allowed(self) -> None:
        result = evaluate_water_quality(safe_water_readings(), evaluated_at=NOW)

        self.assertTrue(result.passed)
        self.assertEqual((), result.violations)
        self.assertEqual({41202, 41206, 41207, 41208}, {e.code for e in result.evidence})

    def test_each_412_hard_gate_blocks_out_of_range_value(self) -> None:
        cases = (
            (41206, 4.99, "BELOW_MINIMUM"),
            (41202, 6.49, "BELOW_MINIMUM"),
            (41202, 8.51, "ABOVE_MAXIMUM"),
            (41207, 0.51, "ABOVE_MAXIMUM"),
            (41208, 0.11, "ABOVE_MAXIMUM"),
        )
        base = safe_water_readings()
        for code, value, reason in cases:
            with self.subTest(code=code, value=value):
                changed = tuple(replace(item, value=value) if item.code == code else item for item in base)
                result = evaluate_water_quality(changed, evaluated_at=NOW)
                self.assertFalse(result.passed)
                self.assertIn(reason, {item.reason_code for item in result.violations})

    def test_missing_and_suspect_data_block_control(self) -> None:
        missing = tuple(item for item in safe_water_readings() if item.code != 41208)
        missing_result = evaluate_water_quality(missing, evaluated_at=NOW)
        self.assertFalse(missing_result.passed)
        self.assertIn(
            "MISSING_READING",
            {item.reason_code for item in missing_result.violations},
        )

        suspect = tuple(
            replace(item, quality=DataQuality.SUSPECT) if item.code == 41206 else item
            for item in safe_water_readings()
        )
        suspect_result = evaluate_water_quality(suspect, evaluated_at=NOW)
        self.assertFalse(suspect_result.passed)
        self.assertIn(
            "QUALITY_NOT_GOOD",
            {item.reason_code for item in suspect_result.violations},
        )

    def test_stale_data_blocks_control(self) -> None:
        stale = tuple(replace(item, observed_at=NOW - timedelta(hours=1)) for item in safe_water_readings())
        result = evaluate_water_quality(stale, evaluated_at=NOW)
        self.assertFalse(result.passed)
        self.assertEqual({"STALE_READING"}, {item.reason_code for item in result.violations})

    def test_rule_evaluation_does_not_mutate_telemetry(self) -> None:
        readings = safe_water_readings()
        before = tuple(
            (item.telemetry_id, item.code, item.value, item.quality, item.observed_at) for item in readings
        )

        evaluate_water_quality(readings, evaluated_at=NOW)

        after = tuple(
            (item.telemetry_id, item.code, item.value, item.quality, item.observed_at) for item in readings
        )
        self.assertEqual(before, after)


class DecisionAdviceTests(unittest.TestCase):
    def test_advice_defaults_to_pending_and_approval_is_immutable(self) -> None:
        advice = create_water_quality_advice(
            station_id="pond-01",
            batch_id="batch-01",
            readings=safe_water_readings(),
            generated_at=NOW,
            valid_until=NOW + timedelta(minutes=30),
            advice_id="adv-01",
        )
        self.assertEqual(AdviceStatus.PENDING_REVIEW, advice.review_status)
        self.assertEqual(AdviceSeverity.INFO, advice.severity)
        self.assertEqual(64, len(advice.snapshot_hash))

        approved = review_advice(
            advice,
            decision=AdviceStatus.APPROVED,
            reviewer="expert-01",
            reviewed_at=NOW + timedelta(minutes=1),
            comment="approved after review",
        )

        self.assertEqual(AdviceStatus.PENDING_REVIEW, advice.review_status)
        self.assertEqual(AdviceStatus.APPROVED, approved.review_status)
        self.assertTrue(is_dashboard_visible(approved, at=NOW + timedelta(minutes=2)))

    def test_rejection_and_expiration_lifecycle(self) -> None:
        advice = create_water_quality_advice(
            station_id="pond-01",
            batch_id=None,
            readings=safe_water_readings(),
            generated_at=NOW,
            valid_until=NOW + timedelta(minutes=5),
            advice_id="adv-02",
        )
        rejected = review_advice(
            advice,
            decision=AdviceStatus.REJECTED,
            reviewer="expert-02",
            reviewed_at=NOW + timedelta(minutes=1),
        )
        self.assertEqual(AdviceStatus.REJECTED, rejected.review_status)
        self.assertFalse(is_dashboard_visible(rejected, at=NOW + timedelta(minutes=2)))
        with self.assertRaises(InvalidAdviceTransition):
            review_advice(
                rejected,
                decision=AdviceStatus.APPROVED,
                reviewer="expert-03",
                reviewed_at=NOW + timedelta(minutes=2),
            )

        expired = expire_advice(advice, expired_at=NOW + timedelta(minutes=6))
        self.assertEqual(AdviceStatus.EXPIRED, expired.review_status)

    def test_review_time_cannot_precede_generated_advice(self) -> None:
        advice = create_water_quality_advice(
            station_id="pond-01",
            batch_id=None,
            readings=safe_water_readings(),
            generated_at=NOW,
            valid_until=NOW + timedelta(minutes=5),
        )
        with self.assertRaisesRegex(InvalidAdviceTransition, "cannot precede"):
            review_advice(
                advice,
                decision=AdviceStatus.APPROVED,
                reviewer="expert-01",
                reviewed_at=NOW - timedelta(seconds=1),
            )

    def test_test_generator_water_advice_cannot_be_approved(self) -> None:
        generated = tuple(
            replace(item, source_type="TEST_GENERATOR")
            for item in safe_water_readings()
        )
        advice = create_water_quality_advice(
            station_id="pond-01",
            batch_id=None,
            readings=generated,
            generated_at=NOW,
            valid_until=NOW + timedelta(minutes=5),
        )
        with self.assertRaisesRegex(InvalidAdviceTransition, "non-device"):
            review_advice(
                advice,
                decision=AdviceStatus.APPROVED,
                reviewer="expert-01",
                reviewed_at=NOW + timedelta(seconds=1),
            )

    def test_threshold_failure_creates_pause_advice_with_evidence(self) -> None:
        unsafe = tuple(
            replace(item, value=4.2) if item.code == 41206 else item for item in safe_water_readings()
        )
        advice = create_water_quality_advice(
            station_id="pond-01",
            batch_id="batch-01",
            readings=unsafe,
            generated_at=NOW,
            valid_until=NOW + timedelta(minutes=10),
        )
        self.assertEqual(AdviceSeverity.CRITICAL, advice.severity)
        self.assertIn("暂停自动投喂", advice.title)
        self.assertEqual(4, len(advice.evidence))


if __name__ == "__main__":
    unittest.main()
