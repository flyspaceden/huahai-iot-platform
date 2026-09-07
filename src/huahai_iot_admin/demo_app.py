"""Explicit loopback-only administration API demonstration factory.

This module is intentionally separate from :mod:`production`.  It creates an
in-memory, TEST_GENERATOR-labelled fixture suitable only for local UI/API
integration tests.  It has no database, device, broker, OSS, or deployment
configuration.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI

from huahai_iot.advice import AdviceSeverity, DataQuality
from huahai_iot.feeding import FeedingPolicy

from .api import AdminSettings, create_admin_app
from .models import (
    AdminJobRecord,
    AdminJobStatus,
    AdminJobType,
    AdminUser,
    AlertRecord,
    DataTruth,
    DecisionAdviceRecord,
    EvidenceClass,
    EvidenceSourceType,
    GatewayRecord,
    GatewayStatus,
    InspectionRecord,
    InspectionStatus,
    ObservationFactRecord,
    OrganizationRecord,
    Phase4EvidenceRecord,
    ProductionBatchRecord,
    SecurityAuditEvent,
    SensorRecord,
    SensorStatus,
    StationRecord,
    SystemRole,
)
from .phase4_repository import evidence_set_hash
from .repository import InMemoryAdminRepository
from .security import hash_admin_password

DEMO_CONFIRM_ENV = "HUAI_ADMIN_DEMO_CONFIRM"
DEMO_CONFIRM_VALUE = "HUAI_ADMIN_DEMO_LOCAL_ONLY"
DEMO_PASSWORD = "demo-only-local"
DEMO_TOTP_SECRET = "JBSWY3DPEHPK3PXP"
_LOOPBACK_ORIGIN = "http://127.0.0.1:4174"
_PRODUCTION_MARKERS = ("production", "prod", "iot-admin.huahainongke.com")


def _refuse_unsafe_environment() -> None:
    if os.getenv(DEMO_CONFIRM_ENV) != DEMO_CONFIRM_VALUE:
        raise RuntimeError(f"{DEMO_CONFIRM_ENV}={DEMO_CONFIRM_VALUE} is required")
    candidates = " ".join(
        os.getenv(name, "") for name in ("HUAI_ENV", "HUAI_ADMIN_HOST", "HUAI_PUBLIC_HOST", "HOSTNAME")
    ).casefold()
    if any(marker in candidates for marker in _PRODUCTION_MARKERS):
        raise RuntimeError("ADMIN_DEMO_REFUSED_IN_PRODUCTION_ENVIRONMENT")


def _user(user_id: str, display_name: str, role: SystemRole, *, mfa: bool = False) -> AdminUser:
    return AdminUser(
        user_id=user_id,
        login_name=user_id,
        display_name=display_name,
        password_hash=hash_admin_password(DEMO_PASSWORD),
        roles=frozenset({role}),
        organization_scopes=frozenset({"demo-org-wuhan"}),
        station_scopes=frozenset({"demo-station-wuhan"}),
        mfa_enabled=mfa,
        totp_secret=DEMO_TOTP_SECRET if mfa else None,
    )


def build_demo_repository(now: datetime | None = None) -> InMemoryAdminRepository:
    """Return the complete Phase 2–5 in-memory fixture, labelled TEST_GENERATOR."""
    at = now or datetime.now(UTC)
    organization = OrganizationRecord(
        "demo-org-wuhan",
        "华海农业（本地演示）",
        "ACTIVE",
        DataTruth.TEST_ONLY,
        "TEST_GENERATOR",
        "TEST_GENERATOR：非现场传感器事实",
        False,
    )
    station = StationRecord(
        "demo-station-wuhan",
        "demo-org-wuhan",
        "WH-AQ-01",
        "武汉水产养殖基地（本地演示）",
        "ACTIVE",
        "TEST_GENERATOR",
        DataTruth.TEST_ONLY,
        "TEST_GENERATOR：非现场传感器事实",
        False,
        gateway_count=1,
        sensor_count=2,
        batch_count=1,
        station_type="AQUACULTURE",
    )
    gateway = GatewayRecord(
        "demo-gateway-1",
        station.station_id,
        "GW-WH-TEST-01",
        "node-test-01",
        "HaaS506-ED1-TEST-01",
        "v2.1-test",
        GatewayStatus.ACTIVE,
    )
    sensors = [
        SensorRecord(
            "demo-sensor-do", gateway.gateway_id, "S-DO-TEST-01", 41206, 1, "水塘北侧", SensorStatus.ACTIVE
        ),
        SensorRecord(
            "demo-sensor-ph", gateway.gateway_id, "S-PH-TEST-01", 41202, 2, "水塘北侧", SensorStatus.ACTIVE
        ),
    ]
    batch = ProductionBatchRecord(
        "demo-batch-1",
        station.station_id,
        "BATCH-TEST-20260902",
        "淡水鱼试养",
        at - timedelta(days=1),
        source_type="TEST_GENERATOR",
    )
    inspection = InspectionRecord(
        "demo-inspection-1",
        batch.batch_id,
        1,
        InspectionStatus.PENDING,
        {"item": "水质抽检", "label": "TEST_GENERATOR"},
        "a" * 64,
        "reviewer",
        "TEST_GENERATOR",
        at - timedelta(minutes=20),
    )
    observations = [
        ObservationFactRecord(
            "demo-observation-do",
            "demo-ingest-do",
            station.station_id,
            gateway.gateway_id,
            sensors[0].sensor_id,
            41206,
            at - timedelta(minutes=2),
            "6.8",
            "TEST_GENERATOR",
            DataQuality.GOOD,
            "TEST_CLOCK",
            "demo-trace-do",
            metadata={"label": "TEST_GENERATOR"},
        ),
        ObservationFactRecord(
            "demo-observation-ph",
            "demo-ingest-ph",
            station.station_id,
            gateway.gateway_id,
            sensors[1].sensor_id,
            41202,
            at - timedelta(minutes=3),
            "7.2",
            "TEST_GENERATOR",
            DataQuality.GOOD,
            "TEST_CLOCK",
            "demo-trace-ph",
            metadata={"label": "TEST_GENERATOR"},
        ),
    ]
    evidence = tuple(
        Phase4EvidenceRecord(
            f"demo-evidence-{observation.event_id}",
            EvidenceClass.OBSERVATION,
            observation.event_id,
            station.station_id,
            batch.batch_id,
            EvidenceSourceType.TEST_GENERATOR,
            DataQuality.GOOD,
            observed_at=observation.observed_at,
            metric_code=observation.metric_code,
            value=observation.value_text,
            unit="mg/L" if observation.metric_code == 41206 else "-",
            fresh_until=at + timedelta(minutes=5),
        )
        for observation in observations
    )
    advice = DecisionAdviceRecord(
        "demo-advice-1",
        station.station_id,
        batch.batch_id,
        "WATER_QUALITY",
        AdviceSeverity.INFO,
        "TEST_GENERATOR 水质建议（只读）",
        "此建议仅用于本地 API 演示，不可进入生产决策或投喂。",
        0.9,
        "demo-rule-v1",
        "demo-generator",
        at - timedelta(minutes=2),
        at - timedelta(minutes=2),
        at + timedelta(minutes=30),
        evidence,
        evidence_set_hash(evidence),
    )
    audit = SecurityAuditEvent(
        "demo-audit-1",
        "demo-trace-audit",
        "demo-generator",
        "demo.fixture.loaded",
        station.station_code,
        "SUCCESS",
        "TEST_GENERATOR_FIXTURE",
        at,
        organization.organization_id,
        station.station_id,
    )
    job = AdminJobRecord(
        "demo-job-1",
        AdminJobType.AUDIT_EXPORT,
        organization.organization_id,
        station.station_id,
        "b" * 64,
        None,
        AdminJobStatus.SUCCEEDED,
        "demo-generator",
        at - timedelta(minutes=1),
        finished_at=at,
        attempts=1,
    )
    return InMemoryAdminRepository(
        users=[
            _user("reviewer", "陈审核（本地演示）", SystemRole.REVIEWER, mfa=True),
            _user("controller", "周控制（本地演示）", SystemRole.CONTROL_OPERATOR, mfa=True),
            _user("auditor", "审计只读（本地演示）", SystemRole.AUDITOR),
            _user("viewer", "只读查看（本地演示）", SystemRole.VIEWER),
        ],
        organizations=[organization],
        stations=[station],
        gateways=[gateway],
        sensors=sensors,
        batches=[batch],
        inspections=[inspection],
        alerts=[
            AlertRecord(
                "demo-alert-1",
                station.station_id,
                "TEST_ALERT",
                "MEDIUM",
                "TEST_GENERATOR 告警样例",
                "TEST_GENERATOR",
            )
        ],
        observations=observations,
        evidence_registry=evidence,
        advices=[advice],
        feeding_policies=[
            FeedingPolicy("淡水鱼试养", "GROW", "demo-policy-v1", 0.04, approved_by="demo-generator")
        ],
        admin_jobs=[job],
        audit_events=[audit],
    )


def create_admin_demo_app() -> FastAPI:
    """Create the explicit local-only API. Uvicorn must bind it to 127.0.0.1."""
    _refuse_unsafe_environment()
    app = create_admin_app(
        repository=build_demo_repository(),
        settings=AdminSettings(
            allowed_origins=frozenset({_LOOPBACK_ORIGIN}),
            cookie_secure=False,
            allow_insecure_loopback=True,
            session_cookie_name="huai_admin_demo_session",
            mfa_cookie_name="huai_admin_demo_mfa",
        ),
    )
    app.state.demo_only = True
    app.state.demo_data_label = "TEST_GENERATOR：非现场传感器事实"
    return app


__all__ = [
    "DEMO_CONFIRM_ENV",
    "DEMO_CONFIRM_VALUE",
    "DEMO_PASSWORD",
    "DEMO_TOTP_SECRET",
    "build_demo_repository",
    "create_admin_demo_app",
]
