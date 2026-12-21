from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from huahai_iot_admin import (
    AdminSettings,
    AdminUser,
    DataTruth,
    InMemoryAdminRepository,
    OrganizationRecord,
    StationRecord,
    SystemRole,
    create_admin_app,
    hash_admin_password,
)
from huahai_iot_admin.api import API_PREFIX

ORIGIN = "https://admin.test"
NOW = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
PASSWORD = "phase1 read only password"


def _user(
    user_id: str,
    role: SystemRole,
    *,
    organizations: frozenset[str] = frozenset(),
    stations: frozenset[str] = frozenset(),
) -> AdminUser:
    return AdminUser(
        user_id=user_id,
        login_name=user_id,
        display_name=user_id,
        password_hash=hash_admin_password(PASSWORD),
        roles=frozenset({role}),
        organization_scopes=organizations,
        station_scopes=stations,
    )


def _repository() -> InMemoryAdminRepository:
    org_a = OrganizationRecord(
        organization_id="org-a",
        name="生产组织A",
        status="ACTIVE",
        data_truth=DataTruth.FIELD_VERIFIED,
        source_type="DEVICE",
        truth_label="现场设备来源已验证",
        field_telemetry_verified=True,
    )
    org_b = OrganizationRecord(
        organization_id="org-b",
        name="隔离演示组织B",
        status="ACTIVE",
        data_truth=DataTruth.TEST_ONLY,
        source_type="TEST_GENERATOR",
        truth_label="测试数据（非现场传感器事实）",
        field_telemetry_verified=False,
    )
    station_a = StationRecord(
        station_id="station-a",
        organization_id="org-a",
        station_code="ST-A",
        name="授权基地",
        status="ACTIVE",
        source_type="DEVICE",
        data_truth=DataTruth.FIELD_VERIFIED,
        truth_label="现场设备来源已验证",
        field_telemetry_verified=True,
    )
    station_b = StationRecord(
        station_id="station-b",
        organization_id="org-b",
        station_code="ST-B",
        name="未授权基地",
        status="ACTIVE",
        source_type="TEST_GENERATOR",
        data_truth=DataTruth.TEST_ONLY,
        truth_label="测试数据（非现场传感器事实）",
        field_telemetry_verified=False,
    )
    viewer = _user(
        "viewer-a",
        SystemRole.VIEWER,
        organizations=frozenset({"org-a"}),
        stations=frozenset({"station-a"}),
    )
    auditor = _user("auditor", SystemRole.AUDITOR)
    return InMemoryAdminRepository(
        users=[viewer, auditor],
        organizations=[org_a, org_b],
        stations=[station_a, station_b],
    )


def _login(client: TestClient, login_name: str) -> dict[str, object]:
    response = client.post(
        f"{API_PREFIX}/auth/login",
        headers={"Origin": ORIGIN},
        json={"login_name": login_name, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _app(repository: InMemoryAdminRepository):
    return create_admin_app(
        repository=repository,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN})),
        now=lambda: NOW,
    )


def test_fixed_roles_and_organization_station_scope_cannot_be_expanded() -> None:
    repository = _repository()
    app = _app(repository)
    with TestClient(app, base_url=ORIGIN) as client:
        _login(client, "viewer-a")

        roles = client.get(f"{API_PREFIX}/roles")
        assert roles.status_code == 200
        assert len(roles.json()["data"]) == 9
        assert all(item["is_system"] for item in roles.json()["data"])
        assert all(not item["mutable"] for item in roles.json()["data"])

        organizations = client.get(f"{API_PREFIX}/organizations")
        assert [item["organization_id"] for item in organizations.json()["data"]] == ["org-a"]
        stations = client.get(f"{API_PREFIX}/stations")
        assert [item["station_id"] for item in stations.json()["data"]] == ["station-a"]

        cross_org = client.get(f"{API_PREFIX}/organizations/org-b")
        assert cross_org.status_code == 403
        assert cross_org.json()["error"]["reason_code"] == "SCOPE_FORBIDDEN"
        cross_station = client.get(f"{API_PREFIX}/stations/station-b")
        assert cross_station.status_code == 403
        assert cross_station.json()["error"]["reason_code"] == "SCOPE_FORBIDDEN"
        forged_filter = client.get(f"{API_PREFIX}/stations", params={"organization_id": "org-b"})
        assert forged_filter.status_code == 403
        assert forged_filter.json()["error"]["reason_code"] == "SCOPE_FORBIDDEN"

        audit_denied = client.get(f"{API_PREFIX}/audit-logs")
        assert audit_denied.status_code == 403
        assert audit_denied.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"

    with TestClient(app, base_url=ORIGIN) as auditor_client:
        _login(auditor_client, "auditor")
        audit = auditor_client.get(f"{API_PREFIX}/audit-logs")
        assert audit.status_code == 200
        reason_codes = {item["reason_code"] for item in audit.json()["data"]}
        assert "SCOPE_FORBIDDEN" in reason_codes
        assert "ROLE_FORBIDDEN" in reason_codes
        assert PASSWORD not in audit.text


def test_overview_and_records_keep_test_generator_truth_label() -> None:
    viewer = _user(
        "demo-viewer",
        SystemRole.VIEWER,
        organizations=frozenset({"demo-org-wuhan"}),
        stations=frozenset({"aquaculture_station_01"}),
    )
    repository = InMemoryAdminRepository.demo(users=[viewer])
    app = _app(repository)
    with TestClient(app, base_url=ORIGIN) as client:
        _login(client, "demo-viewer")
        overview = client.get(f"{API_PREFIX}/overview")
        assert overview.status_code == 200
        payload = overview.json()["data"]
        assert payload["repository_mode"] == "MEMORY_DEMO"
        assert payload["data_truth"]["test_generator_station_count"] == 1
        assert payload["data_truth"]["field_telemetry_verified_station_count"] == 0
        assert payload["data_truth"]["may_claim_live_field_telemetry"] is False
        assert "非现场传感器事实" in payload["data_truth"]["test_data_label"]
        assert payload["control_boundary"]["feeding_dispatch_registered"] is False

        station = client.get(f"{API_PREFIX}/stations/aquaculture_station_01")
        station_data = station.json()["data"]
        assert station_data["source_type"] == "TEST_GENERATOR"
        assert station_data["data_truth"] == "TEST_ONLY"
        assert station_data["field_telemetry_verified"] is False
        assert "测试数据" in station_data["truth_label"]

        organization = client.get(f"{API_PREFIX}/organizations/demo-org-wuhan")
        assert organization.json()["data"]["source_type"] == "TEST_GENERATOR"


def test_phase2_openapi_exposes_only_explicit_crud_and_no_feeding_dispatch_routes() -> None:
    app = _app(InMemoryAdminRepository.demo())
    paths = app.openapi()["paths"]
    forbidden_fragments = (
        "/feeding-commands/",
        "/feeding/emergency-stop",
        "/dispatch",
        "/receipts",
    )
    # 设备进出库的“进货单”也叫 receipts，和投喂回执无关
    others = [path for path in paths if not path.startswith(f"{API_PREFIX}/stock/receipts")]
    assert not any(fragment in path for path in others for fragment in forbidden_fragments)
    assert set(paths[f"{API_PREFIX}/organizations"]) == {"get", "post"}
    assert set(paths[f"{API_PREFIX}/stations"]) == {"get", "post"}
    assert set(paths[f"{API_PREFIX}/gateways"]) == {"get", "post"}
    assert set(paths[f"{API_PREFIX}/sensors"]) == {"get", "post"}
    assert set(paths[f"{API_PREFIX}/roles"]) == {"get"}
    assert all("delete" not in operations for operations in paths.values())

    with TestClient(app, base_url=ORIGIN) as client:
        not_found = client.get(f"{API_PREFIX}/does-not-exist")
        unauthenticated_write = client.post(
            f"{API_PREFIX}/organizations",
            headers={"Origin": ORIGIN, "Idempotency-Key": "phase2-test-key"},
            json={"name": "未授权创建"},
        )
    assert not_found.json()["error"]["reason_code"] == "ROUTE_NOT_FOUND"
    assert unauthenticated_write.status_code == 401
    assert unauthenticated_write.json()["error"]["reason_code"] == "AUTH_SESSION_REQUIRED"
