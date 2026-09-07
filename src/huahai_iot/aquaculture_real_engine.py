"""Live-observation contract and pure evaluator for the future trusted bridge.

This module authenticates no device, approves no rule, and writes no events.
Only a reviewed ingestion adapter may construct these snapshots for real use.
R1 intentionally does not register that adapter or consume existing test inboxes.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import islice
from uuid import UUID


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _aware(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required")
    return value.astimezone(UTC)


def _reference(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError("A bounded evidence reference is required")


@dataclass(frozen=True)
class PersistedDeviceObservation:
    observation_id: str
    inbox_id: str
    station_id: str
    gateway_id: str
    sensor_id: str
    metric_code: int
    unit: str
    value: float | None
    observed_at: datetime
    received_at: datetime
    stored_at: datetime
    quality: str
    source_type: str
    time_source: str
    storage_status: str
    storage_receipt: str
    credential_version: str
    binding_revision: str
    calibration_version: str
    ingress_contract_version: str
    calibration_valid_from: datetime
    calibration_valid_until: datetime

    def validate(self):
        for value in [self.inbox_id, self.station_id, self.gateway_id, self.sensor_id]:
            UUID(value)
        for value in [
            self.observation_id,
            self.storage_receipt,
            self.credential_version,
            self.binding_revision,
            self.calibration_version,
            self.ingress_contract_version,
        ]:
            _reference(value)
        if self.source_type != "DEVICE" or self.storage_status != "STORED":
            raise ValueError("Only durable DEVICE evidence is eligible")
        if self.time_source != "DEVICE_RTC":
            raise ValueError("Backfill/server-receive time cannot authorize live evaluation")
        if self.quality not in {"GOOD", "SUSPECT", "BAD", "MISSING"}:
            raise ValueError("Unknown data quality")
        if (
            not isinstance(self.metric_code, int)
            or isinstance(self.metric_code, bool)
            or not isinstance(self.unit, str)
        ):
            raise ValueError("Invalid metric identity")
        if self.value is not None and not _finite(self.value):
            raise ValueError("Nonfinite observation")
        if self.quality == "GOOD" and self.value is None:
            raise ValueError("GOOD observation must have a numeric value")
        observed, received, stored, begin, end = map(
            _aware,
            [
                self.observed_at,
                self.received_at,
                self.stored_at,
                self.calibration_valid_from,
                self.calibration_valid_until,
            ],
        )
        if stored < received or begin >= end:
            raise ValueError("Invalid persistence/calibration chronology")
        if not begin <= observed < end:
            raise ValueError("Observation outside its frozen calibration validity")


@dataclass(frozen=True)
class ApprovedLiveRule:
    rule_id: str
    rule_version: int
    approval_reference: str
    binding_revision: str
    station_id: str
    gateway_id: str
    sensor_id: str
    metric_code: int
    unit: str
    effective_at: datetime
    minimum: float | None = None
    maximum: float | None = None
    critical_minimum: float | None = None
    critical_maximum: float | None = None
    ideal_minimum: float | None = None
    ideal_maximum: float | None = None
    min_samples: int = 2
    duration_seconds: int = 300
    recovery_seconds: int = 600
    max_gap_seconds: int = 360
    freshness_seconds: int = 450
    hysteresis: float = 0.1
    maximum_clock_skew_seconds: int = 30

    def validate(self):
        for value in [self.rule_id, self.approval_reference, self.binding_revision]:
            _reference(value)
        for value in [self.station_id, self.gateway_id, self.sensor_id]:
            UUID(value)
        _aware(self.effective_at)
        if type(self.rule_version) is not int or self.rule_version < 1:
            raise ValueError("Invalid rule version")
        if type(self.metric_code) is not int or not isinstance(self.unit, str):
            raise ValueError("Invalid rule metric")
        if type(self.min_samples) is not int or not 2 <= self.min_samples <= 100:
            raise ValueError("Independent sample count must be between 2 and 100")
        for key in [
            "duration_seconds",
            "recovery_seconds",
            "max_gap_seconds",
            "freshness_seconds",
            "maximum_clock_skew_seconds",
        ]:
            value = getattr(self, key)
            if type(value) is not int or not 0 <= value <= 86400:
                raise ValueError("Invalid rule window")
        if not self.max_gap_seconds or not self.freshness_seconds:
            raise ValueError("Gap and freshness windows must be positive")
        for key in [
            "minimum",
            "maximum",
            "critical_minimum",
            "critical_maximum",
            "ideal_minimum",
            "ideal_maximum",
            "hysteresis",
        ]:
            value = getattr(self, key)
            if value is not None and not _finite(value):
                raise ValueError("Invalid numeric rule limit")
        if self.minimum is None and self.maximum is None:
            raise ValueError("At least one limit is required")
        if not _finite(self.hysteresis) or self.hysteresis < 0:
            raise ValueError("Invalid hysteresis")
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum + self.hysteresis > self.maximum - self.hysteresis
        ):
            raise ValueError("Empty recovery interval")
        for value, limit, low in [
            (self.critical_minimum, self.minimum, True),
            (self.critical_maximum, self.maximum, False),
        ]:
            if value is not None and (limit is None or (value >= limit if low else value <= limit)):
                raise ValueError("Critical limit must be outside the allowed interval")
        for value in [self.ideal_minimum, self.ideal_maximum]:
            if value is not None and (
                (self.minimum is not None and value < self.minimum)
                or (self.maximum is not None and value > self.maximum)
            ):
                raise ValueError("Ideal limit outside allowed interval")
        if (
            self.ideal_minimum is not None
            and self.ideal_maximum is not None
            and self.ideal_minimum > self.ideal_maximum
        ):
            raise ValueError("Reversed ideal interval")


def evaluate_live(readings: Iterable[PersistedDeviceObservation], rule: ApprovedLiveRule, now: datetime):
    """Replay one approved rule/binding epoch without manufacturing observations."""
    rule.validate()
    now = _aware(now)
    if now < _aware(rule.effective_at):
        raise ValueError("Rule is not effective at evaluation time")
    facts = list(islice(readings, 10001))
    if len(facts) > 10000:
        raise ValueError("Evaluation history exceeds its bounded window")
    by_time, identities, conflicts = {}, {}, set()
    for fact in facts:
        fact.validate()
        for key in ["station_id", "gateway_id", "sensor_id", "metric_code", "unit", "binding_revision"]:
            if getattr(fact, key) != getattr(rule, key):
                raise ValueError("Observation does not match the frozen rule binding")
        if fact.stored_at > now or fact.observed_at > now or fact.observed_at < rule.effective_at:
            continue
        if fact.observation_id in identities and identities[fact.observation_id] != fact:
            conflicts.add(fact.observation_id)
        identities[fact.observation_id] = fact
        by_time.setdefault(_aware(fact.observed_at), []).append(fact)

    active = completed = candidate = recovery = last = previous = None
    risk = "normal"
    quality_problem = False
    transitions = []
    evidence = []

    def record(kind, at, event=None):
        transitions.append(
            {"type": kind, "at": _aware(at).isoformat(), "event_id": (event or active or {}).get("event_id")}
        )

    def severity():
        return active["severity"] if active else "normal"

    for at, group in sorted(by_time.items()):
        first = min(group, key=lambda fact: fact.observation_id)
        conflicting = any(
            fact.observation_id in conflicts or fact.value != first.value or fact.quality != first.quality
            for fact in group
        )
        evidence.extend(sorted({fact.observation_id for fact in group}))
        if previous is not None and (at - previous).total_seconds() > min(
            rule.max_gap_seconds, rule.freshness_seconds
        ):
            if recovery:
                record("recovery_interrupted", at)
            candidate = recovery = None
            risk = severity() if active else "recovered" if completed else "normal"
        previous = at
        quality_problem = (
            conflicting
            or first.quality != "GOOD"
            or (
                (first.observed_at - first.received_at).total_seconds() > rule.maximum_clock_skew_seconds
                or (first.received_at - first.observed_at).total_seconds() > rule.freshness_seconds
            )
        )
        if quality_problem:
            candidate = recovery = None
            risk = severity() if active else "recovered" if completed else "normal"
            record("quality", at)
            continue
        last = first
        value = first.value
        direction = (
            "low"
            if rule.minimum is not None and value < rule.minimum
            else "high"
            if rule.maximum is not None and value > rule.maximum
            else None
        )
        critical = (
            direction == "low" and rule.critical_minimum is not None and value <= rule.critical_minimum
        ) or (direction == "high" and rule.critical_maximum is not None and value >= rule.critical_maximum)
        if direction:
            if active and active["current_direction"] != direction:
                record("direction_changed", at)
                active["current_direction"] = direction
                candidate = recovery = None
            if active:
                if recovery:
                    record("recovery_cancelled", at)
                recovery = None
                if critical and active["severity"] != "critical":
                    active["severity"] = "critical"
                    record("escalated", at)
                risk = severity()
                continue
            completed = None
            if not candidate or candidate["direction"] != direction:
                candidate = {"at": at, "direction": direction, "count": 0}
                record("candidate", at)
            candidate["count"] += 1
            if critical or (
                candidate["count"] >= rule.min_samples
                and (at - candidate["at"]).total_seconds() >= rule.duration_seconds
            ):
                active = {
                    "event_id": (
                        f"{rule.rule_id}:{rule.rule_version}:{rule.binding_revision}:"
                        f"{direction}:{candidate['at'].isoformat()}"
                    ),
                    "direction": direction,
                    "current_direction": direction,
                    "opened_at": candidate["at"],
                    "triggered_at": at,
                    "recovered_at": None,
                    "severity": "critical" if critical else "active",
                }
                candidate = None
                risk = severity()
                record("triggered", at)
            else:
                risk = "candidate"
            continue
        candidate = None
        if active:
            inside = (rule.minimum is None or value >= rule.minimum + rule.hysteresis) and (
                rule.maximum is None or value <= rule.maximum - rule.hysteresis
            )
            if not inside:
                if recovery:
                    record("recovery_cancelled", at)
                recovery = None
                risk = severity()
                continue
            if not recovery:
                recovery = {"at": at, "count": 0}
                record("recovering", at)
            recovery["count"] += 1
            risk = "recovering"
            if (
                recovery["count"] >= rule.min_samples
                and (at - recovery["at"]).total_seconds() >= rule.recovery_seconds
            ):
                completed = {**active, "recovered_at": at}
                record("recovered", at, completed)
                active = recovery = None
                risk = "recovered"
        else:
            attention = (rule.ideal_minimum is not None and value < rule.ideal_minimum) or (
                rule.ideal_maximum is not None and value > rule.ideal_maximum
            )
            risk = "recovered" if completed else "attention" if attention else "normal"
    stale = last is None or (now - last.observed_at).total_seconds() > rule.freshness_seconds
    if stale and not quality_problem:
        record("stale", now)
    event = active or completed or {}
    return {
        "status": "quality" if quality_problem else "stale" if stale else risk,
        "risk_status": risk,
        "live_decision_allowed": not stale and not quality_problem,
        "event_id": event.get("event_id"),
        "value": last.value if last else None,
        "observed_at": _aware(last.observed_at).isoformat() if last else None,
        "evaluated_at": now.isoformat(),
        "rule_version": rule.rule_version,
        "opened_at": _aware(event["opened_at"]).isoformat() if event else None,
        "recovered_at": _aware(event["recovered_at"]).isoformat() if event.get("recovered_at") else None,
        "evidence_ids": list(dict.fromkeys(evidence)),
        "transitions": transitions,
    }
