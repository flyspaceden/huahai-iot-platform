"""PostgreSQL RPC adapter mixin for the Phase 4 decision/feeding slice.

There is deliberately no table-DML or memory fallback path here.  Every read
and write authorizes the hashed management session and invokes one allow-listed
``admin_rpc`` function in the same transaction.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import psycopg

from huahai_iot.advice import AdviceSeverity, AdviceStatus, DataQuality
from huahai_iot.feeding import FeedingFactors, FeedingPlanStatus

from .metadata_repository import WriteCommand, WriteResult
from .models import (
    CommandPreparationStatus,
    DecisionAdviceRecord,
    EvidenceClass,
    EvidenceSourceType,
    FeedingCommandDraftRecord,
    FeedingDailyLedgerRecord,
    FeedingPlanRecord,
    FeedingReservationRecord,
    FeedingSafetyLockRecord,
    FeedingSafetyLockStatus,
    Phase4EvidenceRecord,
)

_PHASE4_CONTRACT_SOURCE = "007_admin_phase4_rpc:v3:2026-09-02-credential-and-keyset-pagination"
_EXPECTED_PHASE4_CHECKSUM = hashlib.sha256(_PHASE4_CONTRACT_SOURCE.encode()).hexdigest()


def _dt(value: object) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


@dataclass(frozen=True, slots=True)
class PostgresPhase4Page:
    """One bounded keyset page; ``next_key`` is encoded only by the HTTP layer."""

    items: tuple[Any, ...]
    next_key: str | None


class PostgresPhase4Mixin:
    """Decision advice, feeding plans and command-draft PostgreSQL methods."""

    supports_phase4_keyset_pagination = True

    def validate_contract(self) -> dict[str, object]:
        base = super().validate_contract()
        try:
            with self._connect() as connection:
                phase4 = connection.execute("SELECT admin_rpc.phase4_contract_status()").fetchone()[0]
                collection = connection.execute(
                    "SELECT EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname='farm' AND c.relname='collection_resources'),"
                    "EXISTS(SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid "
                    "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='iot' "
                    "AND c.relname='feeding_plans' AND t.tgname='collection_freeze_plan_target' "
                    "AND t.tgenabled IN ('O','A')),"
                    "EXISTS(SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid "
                    "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='iot' "
                    "AND c.relname='feeding_commands' AND t.tgname='collection_command_current_generation' "
                    "AND t.tgenabled IN ('O','A')),"
                    "EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                    "WHERE n.nspname='admin_rpc' AND p.proname='prepare_feeding_command' "
                    "AND position('farm.collection_assert_control_plan(identifier)' IN p.prosrc)>0 "
                    "AND position('farm.collection_assert_control_plan(identifier)' IN p.prosrc)"
                    "<position('admin_rpc.prepare_feeding_command_pre_collection_066' IN p.prosrc))"
                ).fetchone()
        except psycopg.Error as exc:
            raise RuntimeError("POSTGRES_ADMIN_PHASE4_RPC_CONTRACT_UNAVAILABLE") from exc
        if (
            not isinstance(phase4, dict)
            or phase4.get("phase4_status") != "APPLIED"
            or phase4.get("phase4_checksum") != _EXPECTED_PHASE4_CHECKSUM
            or phase4.get("phase4") is not True
            or phase4.get("force_rls_table_count") != 9
            or phase4.get("login_direct_table_access") is not False
            or phase4.get("public_phase4_execute") is not False
            or phase4.get("security_definer_search_path_fixed") is not True
            or phase4.get("dispatch_rpc_present") is not False
            or phase4.get("receipt_rpc_present") is not False
            or phase4.get("emergency_rpc_present") is not False
            or phase4.get("gateway_credential_revalidation") is not True
            or phase4.get("credential_helper_public_execute") is not False
            or phase4.get("credential_helper_login_execute") is not False
            or phase4.get("credential_generated_fields") is not True
            or phase4.get("keyset_pagination") is not True
            or phase4.get("maximum_page_size") != 200
            or phase4.get("unbounded_phase4_list_rpc_present") is not False
        ):
            raise RuntimeError("POSTGRES_ADMIN_PHASE4_RPC_CONTRACT_INVALID")
        if collection[0] and not all(collection[1:]):
            raise RuntimeError("COLLECTION_CONTROL_SCHEMA_NOT_READY")
        return {**base, **phase4, "collection_control_fence": bool(collection[0])}

    @staticmethod
    def _phase4_evidence(value: dict[str, object]) -> Phase4EvidenceRecord:
        return Phase4EvidenceRecord(
            evidence_id=str(value["evidence_id"]),
            evidence_class=EvidenceClass(str(value["evidence_class"])),
            source_id=str(value["source_id"]),
            station_id=str(value["station_id"]),
            batch_id=str(value["batch_id"]) if value.get("batch_id") else None,
            source_type=EvidenceSourceType(str(value["source_type"])),
            quality=DataQuality(str(value["quality"])),
            observed_at=_dt(value.get("observed_at")),
            metric_code=int(value["metric_code"]) if value.get("metric_code") is not None else None,
            value=value.get("value"),
            unit=str(value["unit"]) if value.get("unit") is not None else None,
            fresh_until=_dt(value.get("fresh_until")),
            calibration_id=(str(value["calibration_id"]) if value.get("calibration_id") else None),
            calibration_valid_from=_dt(value.get("calibration_valid_from")),
            calibration_valid_until=_dt(value.get("calibration_valid_until")),
            calibration_revoked_at=_dt(value.get("calibration_revoked_at")),
            calibration_quality=(
                str(value["calibration_quality"]) if value.get("calibration_quality") is not None else None
            ),
            calibration_purpose=(
                str(value["calibration_purpose"]) if value.get("calibration_purpose") is not None else None
            ),
            rate_kg_per_sec=(
                float(value["rate_kg_per_sec"]) if value.get("rate_kg_per_sec") is not None else None
            ),
            inspection_type=(
                str(value["inspection_type"]) if value.get("inspection_type") is not None else None
            ),
            inspection_result_status=(
                str(value["inspection_result_status"])
                if value.get("inspection_result_status") is not None
                else None
            ),
            effective_correction_quality=(
                DataQuality(str(value["effective_correction_quality"]))
                if value.get("effective_correction_quality") is not None
                else None
            ),
            effective_correction_invalidates=bool(value.get("effective_correction_invalidates", False)),
        )

    @classmethod
    def _advice(cls, value: dict[str, object]) -> DecisionAdviceRecord:
        return DecisionAdviceRecord(
            advice_id=str(value["advice_id"]),
            station_id=str(value["station_id"]),
            batch_id=str(value["batch_id"]) if value.get("batch_id") else None,
            advice_type=str(value["advice_type"]),
            severity=AdviceSeverity(str(value["severity"])),
            title=str(value["title"]),
            content=str(value["content"]),
            confidence=float(value.get("confidence") or 0),
            rule_version=str(value.get("rule_version") or "unversioned"),
            generated_by=str(value["generated_by"]),
            generated_at=_dt(value["generated_at"]),
            valid_from=_dt(value["valid_from"]),
            valid_until=_dt(value.get("valid_until")),
            evidence=tuple(cls._phase4_evidence(item) for item in value.get("evidence", [])),
            evidence_set_hash=str(value["evidence_set_hash"]),
            review_status=AdviceStatus(str(value["review_status"])),
            reviewed_by=str(value["reviewed_by"]) if value.get("reviewed_by") else None,
            reviewed_at=_dt(value.get("reviewed_at")),
            review_comment=(
                str(value["review_comment"]) if value.get("review_comment") is not None else None
            ),
            version=int(value["version"]),
        )

    @classmethod
    def _feeding_plan(cls, value: dict[str, object]) -> FeedingPlanRecord:
        factors = dict(value.get("factors") or {})
        return FeedingPlanRecord(
            plan_id=str(value["plan_id"]),
            station_id=str(value["station_id"]),
            batch_id=str(value["batch_id"]),
            gateway_code=str(value["gateway_code"]),
            node_id=str(value["node_id"]),
            species=str(value["species"]),
            growth_stage=str(value["growth_stage"]),
            policy_version=str(value["policy_version"]),
            policy_approved_by=str(value["policy_approved_by"]),
            base_feed_rate=float(value["base_feed_rate"]),
            surviving_count=float(value["surviving_count"]),
            average_weight_kg=float(value["average_weight_kg"]),
            average_age_days=float(value["average_age_days"]),
            biomass_kg=float(value["biomass_kg"]),
            base_daily_feed_kg=float(value["base_daily_feed_kg"]),
            target_daily_feed_kg=float(value["target_daily_feed_kg"]),
            already_committed_today_kg=float(value["already_committed_today_kg"]),
            remaining_daily_feed_kg=float(value["remaining_daily_feed_kg"]),
            remaining_windows=int(value["remaining_windows"]),
            machine_and_batch_limit_kg=float(value["machine_and_batch_limit_kg"]),
            target_kg=float(value["target_kg"]),
            factors=FeedingFactors(
                water_temperature=float(factors.get("water_temperature", 1)),
                dissolved_oxygen=float(factors.get("dissolved_oxygen", 1)),
                water_quality=float(factors.get("water_quality", 1)),
                climate=float(factors.get("climate", 1)),
                feeding_activity=float(factors.get("feeding_activity", 1)),
            ),
            evidence=tuple(cls._phase4_evidence(item) for item in value.get("evidence", [])),
            evidence_set_hash=str(value["evidence_set_hash"]),
            created_by=str(value["created_by"]),
            created_at=_dt(value["created_at"]),
            valid_until=_dt(value["valid_until"]),
            status=FeedingPlanStatus(str(value["status"])),
            submitted_by=str(value["submitted_by"]) if value.get("submitted_by") else None,
            submitted_at=_dt(value.get("submitted_at")),
            reviewed_by=str(value["reviewed_by"]) if value.get("reviewed_by") else None,
            reviewed_at=_dt(value.get("reviewed_at")),
            review_comment=(
                str(value["review_comment"]) if value.get("review_comment") is not None else None
            ),
            review_request_id=(str(value["review_request_id"]) if value.get("review_request_id") else None),
            review_request_consumed_at=_dt(value.get("review_request_consumed_at")),
            version=int(value["version"]),
        )

    @staticmethod
    def _ledger(value: dict[str, object]) -> FeedingDailyLedgerRecord:
        ledger_date = value["ledger_date"]
        return FeedingDailyLedgerRecord(
            ledger_id=str(value["ledger_id"]),
            station_id=str(value["station_id"]),
            batch_id=str(value["batch_id"]),
            ledger_date=(
                ledger_date if isinstance(ledger_date, date) else date.fromisoformat(str(ledger_date))
            ),
            daily_limit_kg=float(value["daily_limit_kg"]),
            executed_kg=float(value["executed_kg"]),
            reserved_kg=float(value["reserved_kg"]),
            version=int(value["version"]),
        )

    @staticmethod
    def _reservation(value: dict[str, object]) -> FeedingReservationRecord:
        return FeedingReservationRecord(
            reservation_id=str(value["reservation_id"]),
            plan_id=str(value["plan_id"]),
            ledger_id=str(value["ledger_id"]),
            reserved_kg=float(value["reserved_kg"]),
            created_at=_dt(value["created_at"]),
        )

    @staticmethod
    def _command_draft(value: dict[str, object]) -> FeedingCommandDraftRecord:
        if str(value["database_status"]) != "PENDING":
            raise RuntimeError("POSTGRES_PHASE4_NON_DRAFT_COMMAND_REJECTED")
        return FeedingCommandDraftRecord(
            command_id=str(value["command_id"]),
            plan_id=str(value["plan_id"]),
            node_id=str(value["node_id"]),
            duration_sec=float(value["duration_sec"]),
            target_kg=float(value["target_kg"]),
            calibration_id=str(value["calibration_id"]),
            calibration_version=str(value["calibration_version"]),
            evidence_set_hash=str(value["evidence_set_hash"]),
            reservation_id=str(value["reservation_id"]),
            created_at=_dt(value["created_at"]),
            expires_at=_dt(value["expires_at"]),
            command_status=CommandPreparationStatus.PENDING_NOT_DISPATCHED,
            version=int(value["version"]),
        )

    @staticmethod
    def _safety_lock(value: dict[str, object]) -> FeedingSafetyLockRecord:
        return FeedingSafetyLockRecord(
            lock_id=str(value["lock_id"]),
            station_id=str(value["station_id"]),
            batch_id=str(value["batch_id"]) if value.get("batch_id") else None,
            reason=str(value["reason"]),
            created_by=str(value["created_by"]),
            created_at=_dt(value["created_at"]),
            status=FeedingSafetyLockStatus(str(value["status"])),
            release_request_id=(
                str(value["release_request_id"]) if value.get("release_request_id") else None
            ),
            release_request_hash=(
                str(value["release_request_hash"]) if value.get("release_request_hash") else None
            ),
            release_requested_by=(
                str(value["release_requested_by"]) if value.get("release_requested_by") else None
            ),
            release_requested_at=_dt(value.get("release_requested_at")),
            release_request_consumed_at=_dt(value.get("release_request_consumed_at")),
            released_by=str(value["released_by"]) if value.get("released_by") else None,
            released_at=_dt(value.get("released_at")),
            version=int(value["version"]),
        )

    # Scoped reads -------------------------------------------------

    @staticmethod
    def _bounded_page(
        values: object,
        *,
        limit: int,
        mapper: Callable[[dict[str, object]], Any],
        key: Callable[[Any], str],
    ) -> PostgresPhase4Page:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise ValueError("Phase 4 page limit must be between 1 and 200")
        if not isinstance(values, list) or len(values) > limit + 1:
            raise RuntimeError("POSTGRES_ADMIN_PHASE4_PAGE_RESPONSE_INVALID")
        mapped = [mapper(item) for item in values]
        has_more = len(mapped) > limit
        selected = mapped[:limit]
        return PostgresPhase4Page(tuple(selected), key(selected[-1]) if has_more and selected else None)

    def page_advices(
        self, *, after: str, limit: int, review_status: AdviceStatus | None
    ) -> PostgresPhase4Page:
        values = self._protected_rpc(
            "advice.read",
            "SELECT admin_rpc.page_phase4_advices(%s,%s,%s)",
            (after, limit, review_status.value if review_status else None),
        )
        return self._bounded_page(values, limit=limit, mapper=self._advice, key=lambda item: item.advice_id)

    def page_feeding_plans(self, *, after: str, limit: int, status: str | None) -> PostgresPhase4Page:
        values = self._protected_rpc(
            "feeding.read",
            "SELECT admin_rpc.page_feeding_plans(%s,%s,%s)",
            (after, limit, status),
        )
        return self._bounded_page(
            values, limit=limit, mapper=self._feeding_plan, key=lambda item: item.plan_id
        )

    def page_feeding_ledgers(self, *, after: str, limit: int) -> PostgresPhase4Page:
        values = self._protected_rpc(
            "feeding.read", "SELECT admin_rpc.page_feeding_ledgers(%s,%s)", (after, limit)
        )
        return self._bounded_page(
            values,
            limit=limit,
            mapper=self._ledger,
            key=lambda item: f"{item.ledger_date.isoformat()}:{item.ledger_id}",
        )

    def page_feeding_commands(self, *, after: str, limit: int) -> PostgresPhase4Page:
        values = self._protected_rpc(
            "feeding.read", "SELECT admin_rpc.page_feeding_commands(%s,%s)", (after, limit)
        )
        return self._bounded_page(
            values, limit=limit, mapper=self._command_draft, key=lambda item: item.command_id
        )

    def page_feeding_safety_locks(self, *, after: str, limit: int) -> PostgresPhase4Page:
        values = self._protected_rpc(
            "feeding.read",
            "SELECT admin_rpc.page_feeding_safety_locks(%s,%s)",
            (after, limit),
        )
        return self._bounded_page(
            values, limit=limit, mapper=self._safety_lock, key=lambda item: item.lock_id
        )

    def list_advices(self) -> list[DecisionAdviceRecord]:
        return list(self.page_advices(after="", limit=200, review_status=None).items)

    def get_advice(self, advice_id: str) -> DecisionAdviceRecord | None:
        value = self._protected_rpc("advice.read", "SELECT admin_rpc.get_phase4_advice(%s)", (advice_id,))
        return self._advice(value) if isinstance(value, dict) else None

    def list_feeding_plans(self) -> list[FeedingPlanRecord]:
        return list(self.page_feeding_plans(after="", limit=200, status=None).items)

    def get_feeding_plan(self, plan_id: str) -> FeedingPlanRecord | None:
        value = self._protected_rpc("feeding.read", "SELECT admin_rpc.get_feeding_plan(%s)", (plan_id,))
        return self._feeding_plan(value) if isinstance(value, dict) else None

    def list_feeding_ledgers(self) -> list[FeedingDailyLedgerRecord]:
        return list(self.page_feeding_ledgers(after="", limit=200).items)

    def list_feeding_commands(self) -> list[FeedingCommandDraftRecord]:
        return list(self.page_feeding_commands(after="", limit=200).items)

    def list_feeding_safety_locks(self) -> list[FeedingSafetyLockRecord]:
        return list(self.page_feeding_safety_locks(after="", limit=200).items)

    def get_feeding_safety_lock(self, lock_id: str) -> FeedingSafetyLockRecord | None:
        value = self._protected_rpc(
            "feeding.read", "SELECT admin_rpc.get_feeding_safety_lock(%s)", (lock_id,)
        )
        return self._safety_lock(value) if isinstance(value, dict) else None

    # Scoped writes ------------------------------------------------

    def review_advice(
        self,
        advice_id: str,
        *,
        expected_version: int,
        decision: AdviceStatus,
        reviewer_id: str,
        supplied_evidence_set_hash: str,
        comment: str | None,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "advice.review",
            "SELECT admin_rpc.review_phase4_advice(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                advice_id,
                expected_version,
                decision.value,
                reviewer_id,
                supplied_evidence_set_hash,
                comment,
                at,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._advice)

    def expire_advice(
        self,
        advice_id: str,
        *,
        expected_version: int,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "advice.review",
            "SELECT admin_rpc.expire_phase4_advice(%s,%s,%s,%s,%s)",
            (advice_id, expected_version, actor_id, at, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._advice)

    def create_feeding_plan(
        self,
        *,
        station_id: str,
        batch_id: str,
        gateway_code: str,
        species: str,
        growth_stage: str,
        policy_version: str,
        remaining_windows: int,
        machine_and_batch_limit_kg: float,
        evidence_ids: tuple[str, ...],
        valid_until: datetime,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "feeding.plan.create",
            "SELECT admin_rpc.create_feeding_plan(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                station_id,
                batch_id,
                gateway_code,
                species,
                growth_stage,
                policy_version,
                remaining_windows,
                machine_and_batch_limit_kg,
                list(evidence_ids),
                valid_until,
                actor_id,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=station_id,
            write=True,
        )
        return self._write_result(value, self._feeding_plan)

    def submit_feeding_plan(
        self,
        plan_id: str,
        *,
        expected_version: int,
        actor_id: str,
        supplied_evidence_set_hash: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "feeding.plan.submit",
            "SELECT admin_rpc.submit_feeding_plan(%s,%s,%s,%s,%s,%s)",
            (plan_id, expected_version, actor_id, supplied_evidence_set_hash, at, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._feeding_plan)

    def review_feeding_plan(
        self,
        plan_id: str,
        *,
        expected_version: int,
        review_request_id: str,
        decision: FeedingPlanStatus,
        reviewer_id: str,
        supplied_evidence_set_hash: str,
        comment: str | None,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "feeding.plan.review",
            "SELECT admin_rpc.review_feeding_plan(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                plan_id,
                expected_version,
                review_request_id,
                decision.value,
                reviewer_id,
                supplied_evidence_set_hash,
                comment,
                at,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._feeding_plan)

    def prepare_feeding_command(
        self,
        plan_id: str,
        *,
        expected_version: int,
        actor_id: str,
        supplied_evidence_set_hash: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "feeding.command.prepare",
            "SELECT admin_rpc.prepare_feeding_command(%s,%s,%s,%s,%s,%s)",
            (plan_id, expected_version, actor_id, supplied_evidence_set_hash, at, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        if not isinstance(value, dict) or not isinstance(value.get("value"), dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        result = value["value"]
        return WriteResult(
            (
                self._command_draft(result["command"]),
                self._ledger(result["ledger"]),
                self._reservation(result["reservation"]),
            ),
            replayed=bool(value.get("replayed")),
        )

    def create_feeding_safety_lock(
        self,
        *,
        station_id: str,
        batch_id: str | None,
        reason: str,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "feeding.safety_lock.create",
            "SELECT admin_rpc.create_feeding_safety_lock(%s,%s,%s,%s,%s,%s)",
            (station_id, batch_id, reason, actor_id, at, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=station_id,
            write=True,
        )
        return self._write_result(value, self._safety_lock)

    def request_feeding_safety_lock_release(
        self, lock_id: str, *, expected_version: int, actor_id: str, at: datetime, command: WriteCommand
    ) -> WriteResult:
        value = self._protected_rpc(
            "feeding.safety_lock.release_request",
            "SELECT admin_rpc.request_feeding_safety_lock_release(%s,%s,%s,%s,%s)",
            (lock_id, expected_version, actor_id, at, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._safety_lock)

    def release_feeding_safety_lock(
        self,
        lock_id: str,
        *,
        expected_version: int,
        release_request_id: str,
        supplied_request_hash: str,
        reviewer_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "feeding.safety_lock.release",
            "SELECT admin_rpc.release_feeding_safety_lock(%s,%s,%s,%s,%s,%s,%s)",
            (
                lock_id,
                expected_version,
                release_request_id,
                supplied_request_hash,
                reviewer_id,
                at,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._safety_lock)


__all__ = ["PostgresPhase4Mixin"]
