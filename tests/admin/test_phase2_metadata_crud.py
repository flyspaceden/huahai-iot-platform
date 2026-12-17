from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

from fastapi.testclient import TestClient

from huahai_iot_admin import (
    AdminSettings,
    AdminUser,
    DataTruth,
    GatewayCredentialRecord,
    InMemoryAdminRepository,
    OrganizationRecord,
    StationRecord,
    SystemRole,
    create_admin_app,
    hash_admin_password,
)
from huahai_iot_admin.api import API_PREFIX, SESSION_COOKIE
from huahai_iot_admin.generated_codes import generated_code
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.security import canonical_json_hash, token_hash

ORIGIN = "https://admin.test"
NOW = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
PASSWORD_HASH = hash_admin_password("phase two metadata password")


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
        password_hash=PASSWORD_HASH,
        roles=frozenset({role}),
        organization_scopes=organizations,
        station_scopes=stations,
        mfa_enabled=role
        in {
            SystemRole.PLATFORM_SUPER_ADMIN,
            SystemRole.ORG_ADMIN,
            SystemRole.REVIEWER,
        },
        totp_secret="JBSWY3DPEHPK3PXP"
        if role
        in {
            SystemRole.PLATFORM_SUPER_ADMIN,
            SystemRole.ORG_ADMIN,
            SystemRole.REVIEWER,
        }
        else None,
    )


def _repository() -> InMemoryAdminRepository:
    users = [
        _user("platform", SystemRole.PLATFORM_SUPER_ADMIN),
        _user(
            "org-admin-a",
            SystemRole.ORG_ADMIN,
            organizations=frozenset({"org-a"}),
        ),
        _user(
            "operator-a",
            SystemRole.STATION_OPERATOR,
            organizations=frozenset({"org-a"}),
            stations=frozenset({"station-a"}),
        ),
        _user(
            "operator-b",
            SystemRole.STATION_OPERATOR,
            organizations=frozenset({"org-b"}),
            stations=frozenset({"station-b"}),
        ),
        _user(
            "reviewer-a",
            SystemRole.REVIEWER,
            organizations=frozenset({"org-a"}),
            stations=frozenset({"station-a"}),
        ),
        _user(
            "viewer-a",
            SystemRole.VIEWER,
            organizations=frozenset({"org-a"}),
            stations=frozenset({"station-a"}),
        ),
    ]
    org_a = OrganizationRecord(
        organization_id="org-a",
        name="组织A",
        status="ACTIVE",
        data_truth=DataTruth.FIELD_UNVERIFIED,
        source_type="ADMIN_MANAGED",
        truth_label="管理建档（现场遥测未验收）",
        field_telemetry_verified=False,
    )
    org_b = OrganizationRecord(
        organization_id="org-b",
        name="组织B",
        status="ACTIVE",
        data_truth=DataTruth.FIELD_UNVERIFIED,
        source_type="ADMIN_MANAGED",
        truth_label="管理建档（现场遥测未验收）",
        field_telemetry_verified=False,
    )
    station_a = StationRecord(
        station_id="station-a",
        organization_id="org-a",
        station_code="STA",
        name="基地A",
        status="ACTIVE",
        source_type="ADMIN_MANAGED",
        data_truth=DataTruth.FIELD_UNVERIFIED,
        truth_label="管理建档（现场遥测未验收）",
        field_telemetry_verified=False,
        station_type="AQUACULTURE",
    )
    station_b = StationRecord(
        station_id="station-b",
        organization_id="org-b",
        station_code="STB",
        name="基地B",
        status="ACTIVE",
        source_type="ADMIN_MANAGED",
        data_truth=DataTruth.FIELD_UNVERIFIED,
        truth_label="管理建档（现场遥测未验收）",
        field_telemetry_verified=False,
        station_type="AQUACULTURE",
    )
    return InMemoryAdminRepository(
        users=users,
        organizations=[org_a, org_b],
        stations=[station_a, station_b],
    )


def _app(repository: InMemoryAdminRepository, *, now=None):
    return create_admin_app(
        repository=repository,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN})),
        now=now or (lambda: NOW),
    )


def _client(
    app,
    repository: InMemoryAdminRepository,
    user_id: str,
) -> tuple[TestClient, dict[str, str]]:
    user = repository.get_user(user_id)
    assert user is not None
    raw_token = f"session-{user_id}-{uuid4().hex}"
    csrf = f"csrf-{user_id}-{uuid4().hex}"
    repository.create_session(
        AdminSession(
            session_id=uuid4().hex,
            family_id=uuid4().hex,
            user_id=user.user_id,
            user_version=user.version,
            token_hash=token_hash(raw_token),
            csrf_hash=token_hash(csrf),
            issued_at=NOW,
            last_seen_at=NOW,
            idle_expires_at=NOW + timedelta(hours=1),
            absolute_expires_at=NOW + timedelta(hours=8),
            auth_time=NOW,
            mfa_assurance=user.requires_mfa,
        )
    )
    client = TestClient(app, base_url=ORIGIN)
    client.cookies.set(SESSION_COOKIE, raw_token)
    return client, {"Origin": ORIGIN, "X-CSRF-Token": csrf}


def _post_headers(base: dict[str, str], key: str) -> dict[str, str]:
    return {**base, "Idempotency-Key": key}


def test_generated_identifier_namespaces_are_stable_and_distinct() -> None:
    values = {
        "actor_id": "operator-a",
        "route": "gateway.create",
        "field": "gateway_code",
        "idempotency_key": "request-1",
        "prefix": "HH-GW",
    }
    code = generated_code(**values)
    assert code == generated_code(**values)
    for field, replacement in [
        ("actor_id", "operator-b"),
        ("route", "sensor.create"),
        ("field", "node_id"),
        ("idempotency_key", "request-2"),
    ]:
        assert generated_code(**{**values, field: replacement}) != code


def test_station_address_preserves_old_request_hash_and_conflicts_on_changed_address() -> None:
    repo = _repository()
    client, headers = _client(_app(repo), repo, "platform")
    body = {"organization_id": "org-a", "station_code": "LEGACY", "name": "旧请求", "station_type": "LAB"}
    key = "legacy-station-retry"
    response = client.post(f"{API_PREFIX}/stations", json=body, headers=_post_headers(headers, key))
    assert response.status_code == 201
    identity = ("platform", f"station.create|{API_PREFIX}/stations", token_hash(key))
    old_body = {**body, "subtype": None, "province": None, "city": None, "district": None,
                "latitude": None, "longitude": None}
    old_hash = canonical_json_hash({"route": identity[1], "target": "LEGACY", "body": old_body})
    saved_hash, saved_value = repo._idempotency[identity]
    assert saved_hash == old_hash
    # Seed the exact pre-address request digest, then retry through the new endpoint.
    repo._idempotency[identity] = (old_hash, saved_value)
    again = client.post(f"{API_PREFIX}/stations", json=body, headers=_post_headers(headers, key))
    assert again.status_code == 201 and again.json()["data"] == response.json()["data"]
    addressed = {**body, "station_code": "ADDRESSED", "address_detail": "一号塘路9号"}
    first = client.post(f"{API_PREFIX}/stations", json=addressed, headers=_post_headers(headers, "address-key"))
    assert first.status_code == 201 and first.json()["data"]["address_detail"] == addressed["address_detail"]
    assert first.json()["data"]["status"] == "ACTIVE"
    # Creation and reads use separate serializers; both must retain persisted addresses.
    station_id = first.json()["data"]["station_id"]
    listed = client.get(f"{API_PREFIX}/stations").json()["data"]
    assert next(s for s in listed if s["station_id"] == station_id)["address_detail"] == addressed["address_detail"]
    assert "address_detail" not in next(s for s in listed if s["station_id"] == "station-a")
    detail = client.get(f"{API_PREFIX}/stations/{station_id}")
    assert detail.status_code == 200 and detail.json()["data"]["address_detail"] == addressed["address_detail"]
    conflict = client.post(f"{API_PREFIX}/stations", json={**addressed, "address_detail": "二号塘路9号"}, headers=_post_headers(headers, "address-key"))
    assert conflict.status_code == 409
    invalid = client.post(f"{API_PREFIX}/stations", json={**body, "address_detail": "长" * 513}, headers=_post_headers(headers, "too-long"))
    assert invalid.status_code == 422


def test_generated_business_codes_replay_and_preserve_creation_guards() -> None:
    repo = _repository()
    client, headers = _client(_app(repo), repo, "platform")

    def create_twice(route, body, key, field, prefix):
        first = client.post(f"{API_PREFIX}/{route}", json=body, headers=_post_headers(headers, key))
        again = client.post(f"{API_PREFIX}/{route}", json=body, headers=_post_headers(headers, key))
        assert first.status_code == again.status_code == 201, first.text
        assert first.json()["data"] == again.json()["data"]
        data = first.json()["data"]
        assert data[field].startswith(prefix)
        assert len(data[field]) <= 64
        return data

    station = create_twice(
        "stations",
        {
            "organization_id": "org-a",
            "name": "新基地",
            "station_type": "AQUACULTURE",
        },
        "generated-station",
        "station_code",
        "HH-ST-",
    )
    assert station["status"] == "ACTIVE"
    gateway = create_twice(
        "gateways",
        {
            "station_id": "station-a",
            "serial_no": "physical-serial",
        },
        "generated-gateway",
        "gateway_code",
        "HH-GW-",
    )
    assert gateway["auth_status"] == "PENDING"
    assert gateway["node_id"].startswith("pending-node-")
    assert repo.list_gateway_credentials(gateway["gateway_id"]) == []
    sensor = create_twice(
        "sensors",
        {
            "gateway_id": gateway["gateway_id"],
            "metric_code": 41201,
        },
        "generated-sensor",
        "sensor_code",
        "HH-SN-",
    )
    assert sensor["status"] == "INACTIVE"
    batch = create_twice(
        "batches",
        {
            "station_id": "station-a",
            "commodity": "鱼",
        },
        "generated-batch",
        "batch_code",
        "HH-BA-",
    )
    assert batch["status"] == "PLANNED"
    for route, body, key in [
        (
            "stations",
            {"organization_id": "org-a", "name": "已更改", "station_type": "AQUACULTURE"},
            "generated-station",
        ),
        ("gateways", {"station_id": "station-a", "serial_no": "changed"}, "generated-gateway"),
        ("sensors", {"gateway_id": gateway["gateway_id"], "metric_code": 41202}, "generated-sensor"),
        ("batches", {"station_id": "station-a", "commodity": "虾"}, "generated-batch"),
    ]:
        response = client.post(f"{API_PREFIX}/{route}", json=body, headers=_post_headers(headers, key))
        assert response.status_code == 409, response.text
        assert response.json()["error"]["reason_code"] == "IDEMPOTENCY_KEY_REUSED"


def test_generated_codes_require_idempotency_and_do_not_expand_scope() -> None:
    repo = _repository()
    app = _app(repo)
    client, headers = _client(app, repo, "operator-a")
    missing = client.post(f"{API_PREFIX}/gateways", json={"station_id": "station-a"}, headers=headers)
    assert missing.status_code == 428
    forbidden = client.post(
        f"{API_PREFIX}/gateways",
        json={"station_id": "station-b"},
        headers=_post_headers(headers, "generated-cross-scope"),
    )
    assert forbidden.status_code == 403
    assert repo.list_gateways() == []


def test_generated_codes_concurrent_retry_and_separate_requests() -> None:
    repo = _repository()
    app = _app(repo)

    def create(key):
        client, headers = _client(app, repo, "operator-a")
        return client.post(
            f"{API_PREFIX}/gateways", json={"station_id": "station-a"}, headers=_post_headers(headers, key)
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(create, ["same-create"] * 4))
    assert all(response.status_code == 201 for response in responses)
    assert len({response.json()["data"]["gateway_id"] for response in responses}) == 1
    different = create("different-create")
    assert different.status_code == 201
    assert different.json()["data"]["gateway_code"] != responses[0].json()["data"]["gateway_code"]
    assert len(repo.list_gateways()) == 2


def test_defaults_idempotency_same_result_and_different_digest_conflict() -> None:
    repository = _repository()
    app = _app(repository)
    client, headers = _client(app, repository, "operator-a")
    payload = {
        "station_id": "station-a",
        "gateway_code": "GW-A-01",
        "node_id": "node-a-01",
        "serial_no": "serial-a-01",
    }

    created = client.post(
        f"{API_PREFIX}/gateways",
        headers=_post_headers(headers, "gateway-create-1"),
        json=payload,
    )
    replayed = client.post(
        f"{API_PREFIX}/gateways",
        headers=_post_headers(headers, "gateway-create-1"),
        json=payload,
    )
    assert created.status_code == replayed.status_code == 201
    assert created.json()["data"] == replayed.json()["data"]
    assert created.json()["data"]["auth_status"] == "PENDING"
    assert created.json()["data"]["version"] == 1

    conflict = client.post(
        f"{API_PREFIX}/gateways",
        headers=_post_headers(headers, "gateway-create-1"),
        json={**payload, "firmware_version": "2.0"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["reason_code"] == "IDEMPOTENCY_KEY_REUSED"
    assert len(repository.list_gateways()) == 1
    success_events = [
        event for event in repository.list_audit_events() if event.reason_code == "GATEWAY_CREATED_PENDING"
    ]
    assert len(success_events) == 1
    assert any(event.reason_code == "IDEMPOTENCY_KEY_REUSED" for event in repository.list_audit_events())


def test_platform_created_organization_starts_inactive_and_station_starts_active() -> None:
    repository = _repository()
    app = _app(repository)
    client, headers = _client(app, repository, "platform")
    created_org = client.post(
        f"{API_PREFIX}/organizations",
        headers=_post_headers(headers, "org-create"),
        json={"name": "新组织"},
    )
    assert created_org.status_code == 201
    organization = created_org.json()["data"]
    assert organization["status"] == "INACTIVE"
    assert organization["source_type"] == "ADMIN_MANAGED"
    organization_id = organization["organization_id"]

    activated_org = client.post(
        f"{API_PREFIX}/organizations/{organization_id}/transition",
        headers=_post_headers(headers, "org-activate"),
        json={"version": 1, "target_status": "ACTIVE"},
    )
    assert activated_org.status_code == 200
    assert activated_org.json()["data"]["version"] == 2

    created_station = client.post(
        f"{API_PREFIX}/stations",
        headers=_post_headers(headers, "station-create"),
        json={
            "organization_id": organization_id,
            "station_code": "NEW-STATION",
            "name": "新基地",
            "station_type": "AQUACULTURE",
        },
    )
    assert created_station.status_code == 201
    assert created_station.json()["data"]["status"] == "ACTIVE"
    assert created_station.json()["data"]["version"] == 2

    invalid_repeat = client.post(
        f"{API_PREFIX}/organizations/{organization_id}/transition",
        headers=_post_headers(headers, "org-activate-again"),
        json={"version": 2, "target_status": "ACTIVE"},
    )
    assert invalid_repeat.status_code == 409
    assert invalid_repeat.json()["error"]["reason_code"] == "STATE_TRANSITION_INVALID"


def test_created_base_is_active_and_retry_keeps_one() -> None:
    repo = _repository()
    client, headers = _client(_app(repo), repo, "org-admin-a")
    body = {"organization_id": "org-a", "name": "东平基地", "station_type": "MIXED"}

    def post_station():
        return client.post(f"{API_PREFIX}/stations", json=body, headers=_post_headers(headers, "same-key"))

    first, again = post_station(), post_station()
    assert first.status_code == again.status_code == 201
    assert first.json()["data"]["status"] == again.json()["data"]["status"] == "ACTIVE"
    assert first.json()["data"]["station_id"] == again.json()["data"]["station_id"]
    assert first.json()["data"]["version"] == again.json()["data"]["version"] == 2
    assert first.headers["ETag"] == again.headers["ETag"] == '"2"'
    listed = client.get(f"{API_PREFIX}/stations").json()["data"]
    assert [s["status"] for s in listed if s["name"] == body["name"]] == ["ACTIVE"]


def test_created_base_is_returned_when_activation_fails(monkeypatch) -> None:
    repo = _repository()
    client, headers = _client(_app(repo), repo, "org-admin-a")
    body = {"organization_id": "org-a", "name": "东平基地", "station_type": "MIXED"}

    def post_station():
        return client.post(f"{API_PREFIX}/stations", json=body, headers=_post_headers(headers, "k"))

    def raises(status, reason):
        def fail(*_args, **_kwargs):
            raise MetadataRepositoryError(status, reason, "rejected")

        return fail

    with monkeypatch.context() as patch:
        patch.setattr(repo, "transition_station", raises(409, "STATION_ACTIVE_ORGANIZATION_REQUIRED"))
        made = post_station()
        assert made.status_code == 201 and made.json()["data"]["status"] == "INACTIVE"
        # 启用被数据库拒绝也一样：基地已经存上了，回“没保存”会让人再建一个。
        patch.setattr(repo, "transition_station", raises(409, "DATABASE_OPERATION_REJECTED"))
        refused = post_station()
        assert refused.status_code == 201 and refused.json()["data"]["status"] == "INACTIVE"
        # 并发冲突不算拒绝：让客户端用同一个键重试。
        patch.setattr(repo, "transition_station", raises(409, "SERIALIZATION_CONFLICT"))
        assert post_station().status_code == 409
    # 同一个键重试会接着启用，不会多出一个基地。
    retried = post_station()
    assert retried.status_code == 201 and retried.json()["data"]["status"] == "ACTIVE"
    assert retried.json()["data"]["station_id"] == made.json()["data"]["station_id"]
    assert len([s for s in repo.list_stations() if s.name == body["name"]]) == 1


def test_fixed_rbac_and_cross_organization_scope_are_enforced_on_writes() -> None:
    repository = _repository()
    app = _app(repository)
    client, headers = _client(app, repository, "operator-a")
    denied = client.post(
        f"{API_PREFIX}/gateways",
        headers=_post_headers(headers, "cross-org-create"),
        json={
            "station_id": "station-b",
            "gateway_code": "FORBIDDEN",
            "node_id": "forbidden-node",
        },
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["reason_code"] == "SCOPE_FORBIDDEN"

    viewer, viewer_headers = _client(app, repository, "viewer-a")
    role_denied = viewer.post(
        f"{API_PREFIX}/gateways",
        headers=_post_headers(viewer_headers, "viewer-create"),
        json={
            "station_id": "station-a",
            "gateway_code": "VIEWER-GW",
            "node_id": "viewer-node",
        },
    )
    assert role_denied.status_code == 403
    assert role_denied.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
    assert repository.list_gateways() == []


def test_if_match_optimistic_lock_and_concurrent_updates_allow_one_winner() -> None:
    repository = _repository()
    app = _app(repository)
    creator, creator_headers = _client(app, repository, "operator-a")
    created = creator.post(
        f"{API_PREFIX}/gateways",
        headers=_post_headers(creator_headers, "concurrent-gateway"),
        json={
            "station_id": "station-a",
            "gateway_code": "GW-CONCURRENT",
            "node_id": "node-concurrent",
        },
    )
    assert created.status_code == 201

    client_one, headers_one = _client(app, repository, "operator-a")
    client_two, headers_two = _client(app, repository, "operator-a")
    barrier = Barrier(2)

    def update(client: TestClient, headers: dict[str, str], firmware: str) -> tuple[int, str | None]:
        barrier.wait()
        response = client.patch(
            f"{API_PREFIX}/gateways/GW-CONCURRENT",
            headers={**headers, "If-Match": '"1"'},
            json={"firmware_version": firmware},
        )
        reason = response.json().get("error", {}).get("reason_code")
        return response.status_code, reason

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda args: update(*args),
                [
                    (client_one, headers_one, "1.1"),
                    (client_two, headers_two, "1.2"),
                ],
            )
        )
    assert sorted(status for status, _reason in results) == [200, 409]
    assert "VERSION_CONFLICT" in {reason for _status, reason in results}
    assert repository.get_gateway("GW-CONCURRENT").version == 2

    missing_precondition = creator.patch(
        f"{API_PREFIX}/gateways/GW-CONCURRENT",
        headers=creator_headers,
        json={"firmware_version": "2.0"},
    )
    assert missing_precondition.status_code == 428
    assert missing_precondition.json()["error"]["reason_code"] == "VERSION_PRECONDITION_REQUIRED"


def test_cursor_pagination_is_stable_and_no_delete_or_control_routes_exist() -> None:
    repository = _repository()
    app = _app(repository)
    client, headers = _client(app, repository, "operator-a")
    for index in range(3):
        response = client.post(
            f"{API_PREFIX}/gateways",
            headers=_post_headers(headers, f"page-gateway-{index}"),
            json={
                "station_id": "station-a",
                "gateway_code": f"GW-PAGE-{index}",
                "node_id": f"node-page-{index}",
            },
        )
        assert response.status_code == 201

    first = client.get(f"{API_PREFIX}/gateways", params={"limit": 2})
    assert first.status_code == 200
    assert [item["gateway_code"] for item in first.json()["data"]] == [
        "GW-PAGE-0",
        "GW-PAGE-1",
    ]
    cursor = first.headers["x-next-cursor"]
    second = client.get(
        f"{API_PREFIX}/gateways",
        params={"limit": 2, "cursor": cursor},
    )
    assert [item["gateway_code"] for item in second.json()["data"]] == ["GW-PAGE-2"]
    assert "x-next-cursor" not in second.headers

    paths = app.openapi()["paths"]
    managed_paths = (
        "/organizations",
        "/stations",
        "/gateways",
        "/sensors",
        "/calibrations",
    )
    for path, methods in paths.items():
        if any(fragment in path for fragment in managed_paths):
            assert "delete" not in methods
    assert not any("/feeding-commands/" in path for path in paths)
    assert not any("/feeding/emergency-stop" in path for path in paths)
    assert set(paths[f"{API_PREFIX}/metrics"]) == {"get"}
    metrics = client.get(f"{API_PREFIX}/metrics", params={"limit": 200})
    assert metrics.status_code == 200
    assert len(metrics.json()["data"]) == 51
    assert len({item["code"] for item in metrics.json()["data"]}) == 51


def _create_gateway_with_credential(
    client: TestClient,
    headers: dict[str, str],
    *,
    gateway_code: str,
    serial_no: str | None,
    credential: bool,
) -> dict[str, object]:
    created = client.post(
        f"{API_PREFIX}/gateways",
        headers=_post_headers(headers, f"create-{gateway_code}"),
        json={
            "station_id": "station-a",
            "gateway_code": gateway_code,
            "node_id": f"node-{gateway_code}",
            "serial_no": serial_no,
        },
    )
    assert created.status_code == 201, created.text
    if credential:
        credential_hash = ("a" if gateway_code.endswith("1") else "b") * 64
        registered = client.post(
            f"{API_PREFIX}/gateways/{gateway_code}/credential-versions",
            headers=_post_headers(headers, f"credential-{gateway_code}"),
            json={
                "credential_hash": credential_hash,
                "hash_key_version": "key-v1",
                "valid_from": (NOW - timedelta(minutes=1)).isoformat(),
                "valid_until": (NOW + timedelta(days=30)).isoformat(),
            },
        )
        assert registered.status_code == 201, registered.text
        assert credential_hash not in registered.text
        assert 'credential_hash"' not in registered.text
    return created.json()["data"]


def _approve_change(
    maker: TestClient,
    maker_headers: dict[str, str],
    checker: TestClient,
    checker_headers: dict[str, str],
    *,
    action: str,
    gateway_code: str,
    base_version: int,
    suffix: str,
) -> dict[str, object]:
    payload = {"target_status": "ACTIVE"}
    if action == "gateway.revoke":
        payload = {"target_status": "REVOKED", "reason": "设备凭证永久失效"}
    created = maker.post(
        f"{API_PREFIX}/change-requests",
        headers=_post_headers(maker_headers, f"request-{suffix}"),
        json={
            "action": action,
            "object_type": "gateway",
            "object_id": gateway_code,
            "base_version": base_version,
            "payload": payload,
        },
    )
    assert created.status_code == 201, created.text
    request_data = created.json()["data"]
    request_id = request_data["request_id"]
    submitted = maker.post(
        f"{API_PREFIX}/change-requests/{request_id}/submit",
        headers=_post_headers(maker_headers, f"submit-{suffix}"),
    )
    assert submitted.status_code == 200, submitted.text
    reviewed = checker.post(
        f"{API_PREFIX}/change-requests/{request_id}/reviews",
        headers=_post_headers(checker_headers, f"review-{suffix}"),
        json={"decision": "APPROVE", "payload_hash": request_data["payload_hash"]},
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["data"]["status"] == "APPROVED"
    return request_data


def test_gateway_activation_and_permanent_revoke_use_exact_non_reusable_two_person_approval() -> None:
    repository = _repository()
    app = _app(repository)
    maker, maker_headers = _client(app, repository, "org-admin-a")
    checker, checker_headers = _client(app, repository, "reviewer-a")
    _create_gateway_with_credential(
        maker,
        maker_headers,
        gateway_code="GW-MC-1",
        serial_no="serial-mc-1",
        credential=True,
    )
    _create_gateway_with_credential(
        maker,
        maker_headers,
        gateway_code="GW-MC-2",
        serial_no="serial-mc-2",
        credential=True,
    )
    activation = _approve_change(
        maker,
        maker_headers,
        checker,
        checker_headers,
        action="gateway.activate",
        gateway_code="GW-MC-1",
        base_version=1,
        suffix="activate",
    )

    wrong_object = checker.post(
        f"{API_PREFIX}/gateways/GW-MC-2/activate",
        headers=_post_headers(checker_headers, "apply-wrong-object"),
        json={
            "change_request_id": activation["request_id"],
            "payload_hash": activation["payload_hash"],
        },
    )
    assert wrong_object.status_code == 409
    assert wrong_object.json()["error"]["reason_code"] == "CHANGE_REQUEST_OBJECT_MISMATCH"

    applied = checker.post(
        f"{API_PREFIX}/gateways/GW-MC-1/activate",
        headers=_post_headers(checker_headers, "apply-activate"),
        json={
            "change_request_id": activation["request_id"],
            "payload_hash": activation["payload_hash"],
        },
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["data"]["gateway"]["auth_status"] == "ACTIVE"
    assert applied.json()["data"]["change_request"]["status"] == "APPLIED"

    active_invariant = maker.patch(
        f"{API_PREFIX}/gateways/GW-MC-1",
        headers={**maker_headers, "If-Match": '"2"'},
        json={"serial_no": None},
    )
    assert active_invariant.status_code == 409
    assert active_invariant.json()["error"]["reason_code"] == "GATEWAY_SERIAL_REQUIRED"

    station_invariant = maker.post(
        f"{API_PREFIX}/stations/STA/transition",
        headers=_post_headers(maker_headers, "station-with-active-gateway"),
        json={"version": 1, "target_status": "MAINTENANCE"},
    )
    assert station_invariant.status_code == 409
    assert station_invariant.json()["error"]["reason_code"] == "STATION_ACTIVE_GATEWAYS_PRESENT"

    reused = checker.post(
        f"{API_PREFIX}/gateways/GW-MC-1/activate",
        headers=_post_headers(checker_headers, "apply-activate-new-key"),
        json={
            "change_request_id": activation["request_id"],
            "payload_hash": activation["payload_hash"],
        },
    )
    assert reused.status_code == 409
    assert reused.json()["error"]["reason_code"] == "CHANGE_REQUEST_ALREADY_APPLIED"

    revocation = _approve_change(
        maker,
        maker_headers,
        checker,
        checker_headers,
        action="gateway.revoke",
        gateway_code="GW-MC-1",
        base_version=2,
        suffix="revoke",
    )
    revoked = checker.post(
        f"{API_PREFIX}/gateways/GW-MC-1/revoke",
        headers=_post_headers(checker_headers, "apply-revoke"),
        json={
            "change_request_id": revocation["request_id"],
            "payload_hash": revocation["payload_hash"],
        },
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["data"]["gateway"]["auth_status"] == "REVOKED"

    immutable = maker.patch(
        f"{API_PREFIX}/gateways/GW-MC-1",
        headers={**maker_headers, "If-Match": '"3"'},
        json={"firmware_version": "forbidden"},
    )
    assert immutable.status_code == 409
    assert immutable.json()["error"]["reason_code"] == "GATEWAY_REVOKED_IMMUTABLE"


def test_maker_cannot_self_review_and_activation_preconditions_fail_closed() -> None:
    repository = _repository()
    app = _app(repository)
    maker, maker_headers = _client(app, repository, "org-admin-a")
    checker, checker_headers = _client(app, repository, "reviewer-a")
    _create_gateway_with_credential(
        maker,
        maker_headers,
        gateway_code="GW-NO-CREDENTIAL",
        serial_no="serial-no-credential",
        credential=False,
    )
    created = maker.post(
        f"{API_PREFIX}/change-requests",
        headers=_post_headers(maker_headers, "no-credential-request"),
        json={
            "action": "gateway.activate",
            "object_type": "gateway",
            "object_id": "GW-NO-CREDENTIAL",
            "base_version": 1,
            "payload": {"target_status": "ACTIVE"},
        },
    )
    assert created.status_code == 409
    assert created.json()["error"]["reason_code"] == "GATEWAY_VALID_CREDENTIAL_REQUIRED"
    assert repository.get_gateway("GW-NO-CREDENTIAL").auth_status == "PENDING"

    _create_gateway_with_credential(
        maker,
        maker_headers,
        gateway_code="GW-SELF-REVIEW",
        serial_no="serial-self-review",
        credential=True,
    )
    created = maker.post(
        f"{API_PREFIX}/change-requests",
        headers=_post_headers(maker_headers, "self-review-request"),
        json={
            "action": "gateway.activate",
            "object_type": "gateway",
            "object_id": "GW-SELF-REVIEW",
            "base_version": 1,
            "payload": {"target_status": "ACTIVE"},
        },
    )
    assert created.status_code == 201
    item = created.json()["data"]
    submitted = maker.post(
        f"{API_PREFIX}/change-requests/{item['request_id']}/submit",
        headers=_post_headers(maker_headers, "self-review-submit"),
    )
    assert submitted.status_code == 200
    self_review = maker.post(
        f"{API_PREFIX}/change-requests/{item['request_id']}/reviews",
        headers=_post_headers(maker_headers, "self-review"),
        json={"decision": "APPROVE", "payload_hash": item["payload_hash"]},
    )
    assert self_review.status_code == 403
    assert self_review.json()["error"]["reason_code"] == "CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN"

    approved = checker.post(
        f"{API_PREFIX}/change-requests/{item['request_id']}/reviews",
        headers=_post_headers(checker_headers, "valid-review"),
        json={"decision": "APPROVE", "payload_hash": item["payload_hash"]},
    )
    assert approved.status_code == 200


def _calibration_payload(label: str, evidence_character: str = "c") -> dict[str, object]:
    return {
        "version_label": label,
        "parameters": {"offset": 0.0, "scale": 1.0},
        "calibrated_by": "标定实验室",
        "calibrated_at": (NOW - timedelta(hours=2)).isoformat(),
        "valid_from": (NOW - timedelta(hours=1)).isoformat(),
        "due_at": (NOW + timedelta(days=30)).isoformat(),
        "source_type": "LAB",
        "calibration_purpose": "SENSOR_MEASUREMENT",
        "quality_status": "VERIFIED",
        "evidence_hash": evidence_character * 64,
    }


def test_sensor_requires_valid_calibration_and_concurrent_station_metric_activation_has_one_winner() -> None:
    repository = _repository()
    app = _app(repository)
    operator, operator_headers = _client(app, repository, "operator-a")
    admin, admin_headers = _client(app, repository, "org-admin-a")
    checker, checker_headers = _client(app, repository, "reviewer-a")
    _create_gateway_with_credential(
        admin,
        admin_headers,
        gateway_code="GW-SENSORS",
        serial_no="serial-sensors",
        credential=True,
    )
    activation = _approve_change(
        admin,
        admin_headers,
        checker,
        checker_headers,
        action="gateway.activate",
        gateway_code="GW-SENSORS",
        base_version=1,
        suffix="sensor-parent",
    )
    gateway = checker.post(
        f"{API_PREFIX}/gateways/GW-SENSORS/activate",
        headers=_post_headers(checker_headers, "apply-sensor-parent"),
        json={
            "change_request_id": activation["request_id"],
            "payload_hash": activation["payload_hash"],
        },
    )
    assert gateway.status_code == 200, gateway.text

    for index in (1, 2):
        sensor = operator.post(
            f"{API_PREFIX}/sensors",
            headers=_post_headers(operator_headers, f"sensor-{index}"),
            json={
                "gateway_id": "GW-SENSORS",
                "sensor_code": f"SENSOR-{index}",
                "metric_code": 41201,
                "modbus_address": index,
            },
        )
        assert sensor.status_code == 201
        assert sensor.json()["data"]["status"] == "INACTIVE"

    no_calibration = operator.post(
        f"{API_PREFIX}/sensors/SENSOR-1/transition",
        headers=_post_headers(operator_headers, "activate-before-calibration"),
        json={"version": 1, "target_status": "ACTIVE"},
    )
    assert no_calibration.status_code == 409
    assert no_calibration.json()["error"]["reason_code"] == "SENSOR_VALID_CALIBRATION_REQUIRED"

    for index, evidence in ((1, "c"), (2, "d")):
        calibrated = admin.post(
            f"{API_PREFIX}/sensors/SENSOR-{index}/calibrations",
            headers=_post_headers(admin_headers, f"calibrate-{index}"),
            json=_calibration_payload(f"LAB-V{index}", evidence),
        )
        assert calibrated.status_code == 201, calibrated.text

    client_one, headers_one = _client(app, repository, "operator-a")
    client_two, headers_two = _client(app, repository, "operator-a")
    barrier = Barrier(2)

    def activate(client: TestClient, headers: dict[str, str], sensor_code: str) -> tuple[int, str | None]:
        barrier.wait()
        response = client.post(
            f"{API_PREFIX}/sensors/{sensor_code}/transition",
            headers=_post_headers(headers, f"activate-{sensor_code}"),
            json={"version": 1, "target_status": "ACTIVE"},
        )
        return response.status_code, response.json().get("error", {}).get("reason_code")

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda args: activate(*args),
                [
                    (client_one, headers_one, "SENSOR-1"),
                    (client_two, headers_two, "SENSOR-2"),
                ],
            )
        )
    assert sorted(status for status, _reason in results) == [200, 409]
    assert "ACTIVE_SENSOR_STATION_METRIC_CONFLICT" in {reason for _status, reason in results}
    active = [item for item in repository.list_sensors() if item.status == "ACTIVE"]
    assert len(active) == 1

    station_blocked = admin.post(
        f"{API_PREFIX}/stations/STA/transition",
        headers=_post_headers(admin_headers, "station-active-sensor"),
        json={"version": 1, "target_status": "MAINTENANCE"},
    )
    assert station_blocked.status_code == 409
    assert station_blocked.json()["error"]["reason_code"] == "STATION_ACTIVE_SENSORS_PRESENT"

    gateway_blocked = admin.post(
        f"{API_PREFIX}/gateways/GW-SENSORS/quarantine",
        headers=_post_headers(admin_headers, "gateway-active-sensor"),
        json={"version": 2, "reason": "维护检查"},
    )
    assert gateway_blocked.status_code == 409
    assert gateway_blocked.json()["error"]["reason_code"] == "GATEWAY_ACTIVE_SENSORS_PRESENT"


def test_unregistered_metric_is_rejected_and_failed_write_is_security_audited() -> None:
    repository = _repository()
    app = _app(repository)
    operator, headers = _client(app, repository, "operator-a")
    gateway = operator.post(
        f"{API_PREFIX}/gateways",
        headers=_post_headers(headers, "metric-gateway"),
        json={
            "station_id": "station-a",
            "gateway_code": "GW-METRIC",
            "node_id": "node-metric",
        },
    )
    assert gateway.status_code == 201
    rejected = operator.post(
        f"{API_PREFIX}/sensors",
        headers=_post_headers(headers, "unknown-metric"),
        json={
            "gateway_id": "GW-METRIC",
            "sensor_code": "UNKNOWN-METRIC",
            "metric_code": 49999,
        },
    )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["reason_code"] == "METRIC_NOT_REGISTERED"
    assert any(event.reason_code == "METRIC_NOT_REGISTERED" for event in repository.list_audit_events())
    assert repository.get_sensor("UNKNOWN-METRIC") is None

    unapproved = operator.post(
        f"{API_PREFIX}/sensors",
        headers=_post_headers(headers, "unapproved-metric"),
        json={
            "gateway_id": "GW-METRIC",
            "sensor_code": "UNAPPROVED-METRIC",
            "metric_code": 41202,
        },
    )
    assert unapproved.status_code == 409
    assert unapproved.json()["error"]["reason_code"] == "METRIC_NOT_ACTIVE"

    valid_sensor = operator.post(
        f"{API_PREFIX}/sensors",
        headers=_post_headers(headers, "patch-metric-sensor"),
        json={
            "gateway_id": "GW-METRIC",
            "sensor_code": "PATCH-METRIC",
            "metric_code": 41201,
        },
    )
    assert valid_sensor.status_code == 201
    pending_metric_patch = operator.patch(
        f"{API_PREFIX}/sensors/PATCH-METRIC",
        headers={**headers, "If-Match": '"1"'},
        json={"metric_code": 41202},
    )
    assert pending_metric_patch.status_code == 409
    assert pending_metric_patch.json()["error"]["reason_code"] == "METRIC_NOT_ACTIVE"
    unchanged = repository.get_sensor("PATCH-METRIC")
    assert unchanged.metric_code == 41201
    assert unchanged.version == 1


def test_sensor_activation_requires_active_parent_gateway() -> None:
    repository = _repository()
    app = _app(repository)
    operator, operator_headers = _client(app, repository, "operator-a")
    admin, admin_headers = _client(app, repository, "org-admin-a")
    gateway = operator.post(
        f"{API_PREFIX}/gateways",
        headers=_post_headers(operator_headers, "pending-parent"),
        json={
            "station_id": "station-a",
            "gateway_code": "GW-PENDING-PARENT",
            "node_id": "node-pending-parent",
        },
    )
    assert gateway.status_code == 201
    sensor = operator.post(
        f"{API_PREFIX}/sensors",
        headers=_post_headers(operator_headers, "pending-parent-sensor"),
        json={
            "gateway_id": "GW-PENDING-PARENT",
            "sensor_code": "PENDING-PARENT-SENSOR",
            "metric_code": 41201,
        },
    )
    assert sensor.status_code == 201
    calibration = admin.post(
        f"{API_PREFIX}/sensors/PENDING-PARENT-SENSOR/calibrations",
        headers=_post_headers(admin_headers, "pending-parent-calibration"),
        json=_calibration_payload("PENDING-PARENT-CAL"),
    )
    assert calibration.status_code == 201
    blocked = operator.post(
        f"{API_PREFIX}/sensors/PENDING-PARENT-SENSOR/transition",
        headers=_post_headers(operator_headers, "pending-parent-activate"),
        json={"version": 1, "target_status": "ACTIVE"},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["reason_code"] == "SENSOR_ACTIVE_GATEWAY_REQUIRED"
    assert repository.get_sensor("PENDING-PARENT-SENSOR").status == "INACTIVE"


def test_activation_approval_freezes_credential_version_and_complete_set_hash() -> None:
    repository = _repository()
    app = _app(repository)
    maker, maker_headers = _client(app, repository, "org-admin-a")
    checker, checker_headers = _client(app, repository, "reviewer-a")
    _create_gateway_with_credential(
        maker,
        maker_headers,
        gateway_code="GW-CREDENTIAL-BINDING",
        serial_no="serial-credential-binding",
        credential=True,
    )
    approval = _approve_change(
        maker,
        maker_headers,
        checker,
        checker_headers,
        action="gateway.activate",
        gateway_code="GW-CREDENTIAL-BINDING",
        base_version=1,
        suffix="credential-binding",
    )
    frozen_payload = approval["payload"]
    assert frozen_payload["credential_version_no"] == 1
    assert len(frozen_payload["credential_binding_hash"]) == 64
    assert len(frozen_payload["credential_set_hash"]) == 64
    assert "a" * 64 not in str(frozen_payload)

    gateway = repository.get_gateway("GW-CREDENTIAL-BINDING")
    assert gateway is not None
    drift = GatewayCredentialRecord(
        credential_id="credential-drift",
        gateway_id=gateway.gateway_id,
        version_no=2,
        credential_hash="e" * 64,
        hash_key_version="key-v2",
        valid_from=NOW,
        valid_until=NOW + timedelta(days=1),
        created_by="org-admin-a",
        revoked_at=NOW,
    )
    # Simulate a persistence-layer credential change after approval. Application
    # APIs cannot normally bypass the current-version guard, but apply must still
    # reject database/out-of-band drift.
    with repository._lock:
        repository._credentials[drift.credential_id] = drift

    blocked = checker.post(
        f"{API_PREFIX}/gateways/GW-CREDENTIAL-BINDING/activate",
        headers=_post_headers(checker_headers, "credential-drift-apply"),
        json={
            "change_request_id": approval["request_id"],
            "payload_hash": approval["payload_hash"],
        },
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["reason_code"] == "CHANGE_REQUEST_CREDENTIAL_CHANGED"
    assert repository.get_gateway("GW-CREDENTIAL-BINDING").auth_status == "PENDING"
    assert repository.get_change_request(approval["request_id"]).status == "APPROVED"


def test_idempotency_route_identity_includes_concrete_target_path() -> None:
    repository = _repository()
    app = _app(repository)
    platform, headers = _client(app, repository, "platform")
    body = {"version": 1, "target_status": "MAINTENANCE"}
    first = platform.post(
        f"{API_PREFIX}/stations/STA/transition",
        headers=_post_headers(headers, "same-key-different-path"),
        json=body,
    )
    second = platform.post(
        f"{API_PREFIX}/stations/STB/transition",
        headers=_post_headers(headers, "same-key-different-path"),
        json=body,
    )
    assert first.status_code == second.status_code == 200
    assert first.json()["data"]["station_code"] == "STA"
    assert second.json()["data"]["station_code"] == "STB"
    assert repository.get_station("STA").status == "MAINTENANCE"
    assert repository.get_station("STB").status == "MAINTENANCE"


def test_expired_calibration_blocks_ordinary_patch_while_sensor_remains_active() -> None:
    repository = _repository()
    current = [NOW]
    app = _app(repository, now=lambda: current[0])
    maker, maker_headers = _client(app, repository, "org-admin-a")
    checker, checker_headers = _client(app, repository, "reviewer-a")
    operator, operator_headers = _client(app, repository, "operator-a")
    _create_gateway_with_credential(
        maker,
        maker_headers,
        gateway_code="GW-EXPIRING-CAL",
        serial_no="serial-expiring-cal",
        credential=True,
    )
    approval = _approve_change(
        maker,
        maker_headers,
        checker,
        checker_headers,
        action="gateway.activate",
        gateway_code="GW-EXPIRING-CAL",
        base_version=1,
        suffix="expiring-cal-parent",
    )
    activated_gateway = checker.post(
        f"{API_PREFIX}/gateways/GW-EXPIRING-CAL/activate",
        headers=_post_headers(checker_headers, "apply-expiring-cal-parent"),
        json={
            "change_request_id": approval["request_id"],
            "payload_hash": approval["payload_hash"],
        },
    )
    assert activated_gateway.status_code == 200
    sensor = operator.post(
        f"{API_PREFIX}/sensors",
        headers=_post_headers(operator_headers, "expiring-cal-sensor"),
        json={
            "gateway_id": "GW-EXPIRING-CAL",
            "sensor_code": "EXPIRING-CAL-SENSOR",
            "metric_code": 41201,
        },
    )
    assert sensor.status_code == 201
    calibration_payload = _calibration_payload("EXPIRING-CAL")
    calibration_payload["due_at"] = (NOW + timedelta(minutes=5)).isoformat()
    calibration = maker.post(
        f"{API_PREFIX}/sensors/EXPIRING-CAL-SENSOR/calibrations",
        headers=_post_headers(maker_headers, "expiring-calibration"),
        json=calibration_payload,
    )
    assert calibration.status_code == 201
    activated_sensor = operator.post(
        f"{API_PREFIX}/sensors/EXPIRING-CAL-SENSOR/transition",
        headers=_post_headers(operator_headers, "activate-expiring-cal-sensor"),
        json={"version": 1, "target_status": "ACTIVE"},
    )
    assert activated_sensor.status_code == 200

    current[0] = NOW + timedelta(minutes=10)
    blocked_patch = operator.patch(
        f"{API_PREFIX}/sensors/EXPIRING-CAL-SENSOR",
        headers={**operator_headers, "If-Match": '"2"'},
        json={"install_position": "新位置"},
    )
    assert blocked_patch.status_code == 409
    assert blocked_patch.json()["error"]["reason_code"] == "SENSOR_VALID_CALIBRATION_REQUIRED"
    unchanged = repository.get_sensor("EXPIRING-CAL-SENSOR")
    assert unchanged.status == "ACTIVE"
    assert unchanged.install_position is None
    assert unchanged.version == 2
