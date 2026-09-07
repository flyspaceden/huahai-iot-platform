from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from huahai_iot.advice import DataQuality, TelemetryReading
from huahai_iot.feeding import (
    FeederCalibration,
    FeedingConfigurationError,
    FeedingControlContext,
    FeedingFactors,
    FeedingPlanStatus,
    FeedingPolicy,
    InvalidFeedingTransition,
    UnsafeFeedingError,
    build_feeding_command,
    calculate_biomass_kg,
    create_feeding_plan,
    transition_feeding_plan,
)

NOW = datetime(2026, 8, 30, 5, 0, tzinfo=UTC)


def safe_water_readings() -> tuple[TelemetryReading, ...]:
    return (
        TelemetryReading("tel-do", 41206, 6.2, NOW, unit="mg/L"),
        TelemetryReading("tel-ph", 41202, 7.2, NOW, unit="-"),
        TelemetryReading("tel-ammonia", 41207, 0.2, NOW, unit="mg/L"),
        TelemetryReading("tel-nitrite", 41208, 0.05, NOW, unit="mg/L"),
    )


def biological_evidence() -> tuple[TelemetryReading, ...]:
    return (
        TelemetryReading("tel-count", 42403, 1000, NOW, unit="尾"),
        TelemetryReading("tel-weight", 42404, 0.5, NOW, unit="kg"),
        TelemetryReading("tel-age", 42402, 90, NOW, unit="天"),
        TelemetryReading("tel-activity", 42406, 88, NOW, unit="%"),
    )


def approved_policy(rate: float | None = 0.04) -> FeedingPolicy:
    return FeedingPolicy(
        species="bass",
        growth_stage="adult",
        version="bass-adult-v1",
        base_feed_rate=rate,
        approved_by="aquaculture-expert-01" if rate is not None else None,
    )


def draft_plan():
    return create_feeding_plan(
        station_id="pond-01",
        node_id="aquaculture_station_01",
        batch_id="batch-01",
        policy=approved_policy(),
        surviving_count=1000,
        average_weight_kg=0.5,
        already_fed_today_kg=2.0,
        remaining_windows=2,
        machine_and_batch_limit_kg=4.0,
        evidence_readings=biological_evidence(),
        water_readings=safe_water_readings(),
        factors=FeedingFactors(
            water_temperature=0.9,
            dissolved_oxygen=1.0,
            water_quality=0.8,
            climate=1.0,
            feeding_activity=0.9,
        ),
        created_at=NOW,
        valid_until=NOW + timedelta(minutes=30),
        plan_id="plan-01",
    )


def approved_plan():
    pending = transition_feeding_plan(
        draft_plan(),
        target=FeedingPlanStatus.PENDING_REVIEW,
        actor="rule-engine",
        at=NOW + timedelta(seconds=10),
    )
    return transition_feeding_plan(
        pending,
        target=FeedingPlanStatus.APPROVED,
        actor="aquaculture-expert-01",
        at=NOW + timedelta(seconds=20),
        comment="approved for controlled execution",
    )


def calibration() -> FeederCalibration:
    return FeederCalibration(
        machine_id="feeder-01",
        version="cal-v1",
        rate_kg_per_sec=0.2,
        calibrated_at=NOW - timedelta(days=1),
    )


class FeedingCalculationTests(unittest.TestCase):
    def test_biomass_base_daily_factors_and_single_plan(self) -> None:
        plan = draft_plan()

        self.assertEqual(500.0, calculate_biomass_kg(1000, 0.5))
        self.assertEqual(500.0, plan.biomass_kg)
        self.assertEqual(20.0, plan.base_daily_feed_kg)
        self.assertAlmostEqual(12.96, plan.target_daily_feed_kg)
        self.assertAlmostEqual(10.96, plan.remaining_daily_feed_kg)
        self.assertEqual(4.0, plan.target_kg)  # capped by machine/batch limit
        self.assertEqual(FeedingPlanStatus.DRAFT, plan.status)
        self.assertEqual(8, len(plan.evidence))
        self.assertEqual(64, len(plan.evidence_snapshot_hash))

    def test_424_percentage_is_not_a_default_configuration(self) -> None:
        with self.assertRaisesRegex(
            FeedingConfigurationError, "cannot be used as an automatic production default"
        ):
            create_feeding_plan(
                station_id="pond-01",
                node_id="node-01",
                batch_id="batch-01",
                policy=approved_policy(rate=None),
                surviving_count=1000,
                average_weight_kg=0.5,
                already_fed_today_kg=0,
                remaining_windows=2,
                machine_and_batch_limit_kg=5,
                evidence_readings=biological_evidence(),
                water_readings=safe_water_readings(),
                created_at=NOW,
                valid_until=NOW + timedelta(minutes=30),
            )

    def test_suspect_evidence_cannot_create_automatic_plan(self) -> None:
        evidence = tuple(
            replace(item, quality=DataQuality.SUSPECT) if item.code == 42403 else item
            for item in biological_evidence()
        )
        with self.assertRaisesRegex(UnsafeFeedingError, "SUSPECT"):
            create_feeding_plan(
                station_id="pond-01",
                node_id="node-01",
                batch_id="batch-01",
                policy=approved_policy(),
                surviving_count=1000,
                average_weight_kg=0.5,
                already_fed_today_kg=0,
                remaining_windows=2,
                machine_and_batch_limit_kg=5,
                evidence_readings=evidence,
                water_readings=safe_water_readings(),
                created_at=NOW,
                valid_until=NOW + timedelta(minutes=30),
            )

    def test_test_generator_biological_evidence_cannot_create_plan(self) -> None:
        evidence = tuple(
            replace(item, source_type="TEST_GENERATOR")
            for item in biological_evidence()
        )
        with self.assertRaisesRegex(UnsafeFeedingError, "non-device source"):
            create_feeding_plan(
                station_id="pond-01",
                node_id="node-01",
                batch_id="batch-01",
                policy=approved_policy(),
                surviving_count=1000,
                average_weight_kg=0.5,
                already_fed_today_kg=0,
                remaining_windows=2,
                machine_and_batch_limit_kg=5,
                evidence_readings=evidence,
                water_readings=safe_water_readings(),
                created_at=NOW,
                valid_until=NOW + timedelta(minutes=30),
            )

    def test_test_generator_water_cannot_create_plan(self) -> None:
        water = tuple(
            replace(item, source_type="TEST_GENERATOR")
            for item in safe_water_readings()
        )
        with self.assertRaisesRegex(UnsafeFeedingError, "must come from DEVICE"):
            create_feeding_plan(
                station_id="pond-01",
                node_id="node-01",
                batch_id="batch-01",
                policy=approved_policy(),
                surviving_count=1000,
                average_weight_kg=0.5,
                already_fed_today_kg=0,
                remaining_windows=2,
                machine_and_batch_limit_kg=5,
                evidence_readings=biological_evidence(),
                water_readings=water,
                created_at=NOW,
                valid_until=NOW + timedelta(minutes=30),
            )

    def test_calculation_values_must_match_biological_evidence(self) -> None:
        with self.assertRaisesRegex(UnsafeFeedingError, "does not match"):
            create_feeding_plan(
                station_id="pond-01",
                node_id="node-01",
                batch_id="batch-01",
                policy=approved_policy(),
                surviving_count=900,  # evidence says 1000
                average_weight_kg=0.5,
                already_fed_today_kg=0,
                remaining_windows=2,
                machine_and_batch_limit_kg=5,
                evidence_readings=biological_evidence(),
                water_readings=safe_water_readings(),
                created_at=NOW,
                valid_until=NOW + timedelta(minutes=30),
            )

    def test_plan_creation_does_not_mutate_readings(self) -> None:
        biological = biological_evidence()
        water = safe_water_readings()
        before = tuple((r.telemetry_id, r.value, r.quality) for r in biological + water)
        draft_plan()
        after = tuple((r.telemetry_id, r.value, r.quality) for r in biological + water)
        self.assertEqual(before, after)


class FeedingStateAndCommandTests(unittest.TestCase):
    def test_state_machine_reaches_success_and_failure(self) -> None:
        approved = approved_plan()
        dispatched = transition_feeding_plan(
            approved,
            target=FeedingPlanStatus.DISPATCHED,
            actor="control-service",
            at=NOW + timedelta(minutes=1),
        )
        executing = transition_feeding_plan(
            dispatched,
            target=FeedingPlanStatus.EXECUTING,
            actor="station-confirmation",
            at=NOW + timedelta(minutes=2),
        )
        succeeded = transition_feeding_plan(
            executing,
            target=FeedingPlanStatus.SUCCEEDED,
            actor="dual-confirmation",
            at=NOW + timedelta(minutes=3),
        )
        self.assertEqual(FeedingPlanStatus.SUCCEEDED, succeeded.status)

        failed = transition_feeding_plan(
            dispatched,
            target=FeedingPlanStatus.FAILED,
            actor="control-service",
            at=NOW + timedelta(minutes=2),
            comment="station timeout",
        )
        self.assertEqual(FeedingPlanStatus.FAILED, failed.status)
        with self.assertRaises(InvalidFeedingTransition):
            transition_feeding_plan(
                succeeded,
                target=FeedingPlanStatus.EXECUTING,
                actor="invalid",
                at=NOW + timedelta(minutes=4),
            )

    def test_only_approved_plan_can_build_30212_command(self) -> None:
        with self.assertRaisesRegex(UnsafeFeedingError, "only an APPROVED"):
            build_feeding_command(
                draft_plan(),
                current_water_readings=safe_water_readings(),
                calibration=calibration(),
                control_context=FeedingControlContext(2.0),
                created_at=NOW + timedelta(minutes=1),
            )

    def test_plan_submitter_cannot_self_approve(self) -> None:
        pending = transition_feeding_plan(
            draft_plan(),
            target=FeedingPlanStatus.PENDING_REVIEW,
            actor="same-actor",
            at=NOW + timedelta(seconds=1),
        )
        with self.assertRaisesRegex(InvalidFeedingTransition, "must differ"):
            transition_feeding_plan(
                pending,
                target=FeedingPlanStatus.APPROVED,
                actor="same-actor",
                at=NOW + timedelta(seconds=2),
            )

    def test_approved_plan_builds_minimal_v21_payload_from_calibration(self) -> None:
        command = build_feeding_command(
            approved_plan(),
            current_water_readings=tuple(
                replace(item, observed_at=NOW + timedelta(minutes=1)) for item in safe_water_readings()
            ),
            calibration=calibration(),
            control_context=FeedingControlContext(2.0),
            created_at=NOW + timedelta(minutes=1),
            command_id="cmd-01",
        )

        self.assertEqual(20.0, command.duration_sec)  # 4 kg / 0.2 kg/s
        self.assertEqual(
            {
                "code": 30212,
                "type": "json",
                "data": {
                    "node_id": "aquaculture_station_01",
                    "duration_sec": 20,
                },
            },
            command.to_protocol_message(),
        )
        self.assertNotIn("target_kg", command.to_protocol_message()["data"])
        self.assertEqual("cal-v1", command.calibration_version)
        self.assertTrue(command.water_gate.passed)

    def test_command_rechecks_current_gate_and_rejects_suspect_or_unsafe_data(self) -> None:
        approved = approved_plan()
        unsafe = tuple(
            replace(item, value=4.8, observed_at=NOW + timedelta(minutes=1))
            if item.code == 41206
            else replace(item, observed_at=NOW + timedelta(minutes=1))
            for item in safe_water_readings()
        )
        with self.assertRaisesRegex(UnsafeFeedingError, "BELOW_MINIMUM"):
            build_feeding_command(
                approved,
                current_water_readings=unsafe,
                calibration=calibration(),
                control_context=FeedingControlContext(2.0),
                created_at=NOW + timedelta(minutes=1),
            )

        test_source = tuple(
            replace(
                item,
                source_type="TEST_GENERATOR",
                observed_at=NOW + timedelta(minutes=1),
            )
            for item in safe_water_readings()
        )
        with self.assertRaisesRegex(UnsafeFeedingError, "must come from DEVICE"):
            build_feeding_command(
                approved,
                current_water_readings=test_source,
                calibration=calibration(),
                control_context=FeedingControlContext(2.0),
                created_at=NOW + timedelta(minutes=1),
            )

        suspect = tuple(
            replace(
                item,
                quality=DataQuality.SUSPECT,
                observed_at=NOW + timedelta(minutes=1),
            )
            if item.code == 41202
            else replace(item, observed_at=NOW + timedelta(minutes=1))
            for item in safe_water_readings()
        )
        with self.assertRaisesRegex(UnsafeFeedingError, "QUALITY_NOT_GOOD"):
            build_feeding_command(
                approved,
                current_water_readings=suspect,
                calibration=calibration(),
                control_context=FeedingControlContext(2.0),
                created_at=NOW + timedelta(minutes=1),
            )

    def test_duplicate_and_daily_limit_are_blocked(self) -> None:
        approved = approved_plan()
        current = tuple(
            replace(item, observed_at=NOW + timedelta(minutes=1)) for item in safe_water_readings()
        )
        with self.assertRaisesRegex(UnsafeFeedingError, "already produced"):
            build_feeding_command(
                approved,
                current_water_readings=current,
                calibration=calibration(),
                control_context=FeedingControlContext(2.0, frozenset({approved.plan_id})),
                created_at=NOW + timedelta(minutes=1),
            )

        with self.assertRaisesRegex(UnsafeFeedingError, "daily target"):
            build_feeding_command(
                approved,
                current_water_readings=current,
                calibration=calibration(),
                control_context=FeedingControlContext(12.0),
                created_at=NOW + timedelta(minutes=1),
            )

        with self.assertRaisesRegex(UnsafeFeedingError, "older than"):
            build_feeding_command(
                approved,
                current_water_readings=current,
                calibration=calibration(),
                control_context=FeedingControlContext(1.0),
                created_at=NOW + timedelta(minutes=1),
            )

    def test_calibration_requires_positive_measured_rate(self) -> None:
        with self.assertRaises(FeedingConfigurationError):
            FeederCalibration(
                machine_id="feeder-01",
                version="cal-bad",
                rate_kg_per_sec=0,
                calibrated_at=NOW,
            )

    def test_stale_calibration_and_excessive_runtime_are_blocked(self) -> None:
        approved = approved_plan()
        current = tuple(
            replace(item, observed_at=NOW + timedelta(minutes=1))
            for item in safe_water_readings()
        )
        with self.assertRaisesRegex(FeedingConfigurationError, "older than 30"):
            build_feeding_command(
                approved,
                current_water_readings=current,
                calibration=replace(
                    calibration(), calibrated_at=NOW - timedelta(days=31)
                ),
                control_context=FeedingControlContext(2.0),
                created_at=NOW + timedelta(minutes=1),
            )

        with self.assertRaisesRegex(UnsafeFeedingError, "3600-second"):
            build_feeding_command(
                approved,
                current_water_readings=current,
                calibration=replace(calibration(), rate_kg_per_sec=0.001),
                control_context=FeedingControlContext(2.0),
                created_at=NOW + timedelta(minutes=1),
            )


if __name__ == "__main__":
    unittest.main()
