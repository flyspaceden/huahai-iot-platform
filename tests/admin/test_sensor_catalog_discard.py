"""Focused contracts for bounded sensor-template draft discard."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot.sensor_configuration import encoded
from huahai_iot_admin.sensor_catalog import TemplateCatalogError, TemplateDraftInput
from huahai_iot_admin.sensor_catalog_api import (
    TEMPLATE_CATALOG_PATH,
    TemplateDiscardRequestBody,
    install_sensor_catalog_routes,
)
from huahai_iot_admin.sensor_catalog_repository import SensorTemplateCatalogRepository

from test_mqtt_admin_postgres import db  # noqa: F401 -- fixture registration
from test_sensor_catalog import draft
from test_sensor_catalog_integration import catalog  # noqa: F401 -- fixture registration

ROOT = Path(__file__).resolve().parents[2]
DISCARD_MIGRATION = ROOT / "sql/postgresql/sensor_config/015_draft_discard.sql"
DRAFT_ID = uuid4()
ACTOR_ID = uuid4()


def _stored_draft(source: TemplateDraftInput, *, status: str = "DRAFT", revision: int = 1):
    return {
        **source.model_dump(mode="json"),
        "draft_id": str(DRAFT_ID),
        "created_by": str(ACTOR_ID),
        "revision": revision,
        "status": status,
        "published_version": None,
        "published_at": None,
        "published_by": None,
    }


class ProtectedRpcStub:
    def __init__(self, current: dict[str, object], *, replayed: bool = False):
        self.current = current
        self.replayed = replayed
        self.calls: list[tuple] = []

    def _protected_rpc(self, action, statement, params=(), **scope):
        self.calls.append((action, statement, params, scope))
        if "sensor_template_draft_get" in statement:
            return self.current
        if "sensor_template_draft_discard" in statement:
            assert params[0] == UUID(self.current["draft_id"])
            assert params[1] == 1
            assert params[2] is True
            assert isinstance(params[3], str) and len(params[3]) == 64
            assert isinstance(params[4], str) and len(params[4]) == 64
            return {
                "value": self.current
                if self.replayed
                else self.current | {"status": "REJECTED", "revision": 2},
                "replayed": self.replayed,
            }
        raise AssertionError(f"unexpected protected RPC: {statement}")


def test_repository_discard_uses_scoped_rpc_and_preserves_replayability():
    source = draft()
    stub = ProtectedRpcStub(_stored_draft(source))
    repository = SensorTemplateCatalogRepository(stub)

    result = repository.discard_draft(
        DRAFT_ID,
        expected_revision=1,
        confirmed=True,
        idempotency_key="discard-1",
        actor_id=ACTOR_ID,
    )

    assert result["status"] == "REJECTED"
    assert result["revision"] == 2
    discard_call = next(call for call in stub.calls if "sensor_template_draft_discard" in call[1])
    assert discard_call[0] == "sensor.update"
    assert discard_call[3]["organization_id"] == str(source.organization_id)
    assert discard_call[3]["write"] is True
    assert "DELETE" not in discard_call[1].upper()
    expected_hash = hashlib.sha256(
        encoded(
            {
                "operation": "discard",
                "draft_id": str(DRAFT_ID),
                "expected_revision": 1,
                "confirmed": True,
            }
        )
    ).hexdigest()
    assert discard_call[2][4] == expected_hash

    # A terminal row is still sent to the RPC so a retry can replay the
    # durable result under the original idempotency key.
    replay_stub = ProtectedRpcStub(
        _stored_draft(source, status="REJECTED", revision=2), replayed=True
    )
    replay_repository = SensorTemplateCatalogRepository(replay_stub)
    replay = replay_repository.discard_draft(
        DRAFT_ID,
        expected_revision=1,
        confirmed=True,
        idempotency_key="discard-1",
    )
    assert replay["status"] == "REJECTED"
    assert replay["replayed"] is True


def test_repository_requires_explicit_confirmation_before_read_or_write():
    source = draft()
    stub = ProtectedRpcStub(_stored_draft(source))
    repository = SensorTemplateCatalogRepository(stub)

    with pytest.raises(TemplateCatalogError, match="DISCARD_CONFIRMATION_REQUIRED"):
        repository.discard_draft(
            DRAFT_ID,
            expected_revision=1,
            confirmed=False,
            idempotency_key="discard-no",
        )
    assert stub.calls == []


class FakeCatalogRepository:
    def __init__(self):
        self.calls: list[tuple] = []
        self.current = _stored_draft(draft())

    def get_draft(self, draft_id):
        self.calls.append(("get", draft_id))
        return self.current

    def discard_draft(self, draft_id, **kwargs):
        self.calls.append(("discard", draft_id, kwargs))
        return self.current | {"status": "REJECTED", "revision": 2, "replayed": False}


def _client(repository=None):
    app = FastAPI()
    repo = repository or FakeCatalogRepository()
    principal = SimpleNamespace(user=SimpleNamespace(user_id=str(ACTOR_ID)))

    def authenticated(request: Request):
        if request.headers.get("Authorization") != "test":
            raise HTTPException(401, "AUTH")
        return principal

    def write(request: Request):
        who = authenticated(request)
        if request.headers.get("X-CSRF-Token") != "csrf":
            raise HTTPException(403, "CSRF")
        return who

    install_sensor_catalog_routes(
        app,
        repository=repo,
        authenticated_dependency=Depends(authenticated),
        write_dependency=Depends(write),
        api_error=lambda status, reason, message: HTTPException(
            status, detail={"reason": reason, "message": message}
        ),
        success=lambda request, value, status_code=200: JSONResponse(
            {"data": value}, status_code=status_code
        ),
    )
    return TestClient(app), repo


def _headers(*, key: str | None = None):
    value = {"Authorization": "test", "X-CSRF-Token": "csrf"}
    if key is not None:
        value["Idempotency-Key"] = key
    return value


def test_discard_route_is_write_idempotent_and_strictly_confirmed():
    client, repository = _client()
    path = f"{TEMPLATE_CATALOG_PATH}/drafts/{DRAFT_ID}/discard"
    body = {"expected_revision": 1, "confirmed": True}

    assert client.post(path, json=body, headers={"Authorization": "test"}).status_code == 403
    missing = client.post(path, json=body, headers=_headers())
    assert missing.status_code == 428
    assert missing.json()["detail"]["reason"] == "IDEMPOTENCY_KEY_REQUIRED"

    invalid = client.post(
        path,
        json={"expected_revision": 1, "confirmed": "true"},
        headers=_headers(key="discard-invalid"),
    )
    assert invalid.status_code == 422
    assert repository.calls == []

    response = client.post(path, json=body, headers=_headers(key="discard-1"))
    assert response.status_code == 200
    assert response.json()["data"]["status"] == "REJECTED"
    assert repository.calls[-1][0] == "discard"
    assert repository.calls[-1][2]["expected_revision"] == 1
    assert repository.calls[-1][2]["confirmed"] is True


def test_discard_body_model_rejects_unknown_fields_and_non_positive_revision():
    with pytest.raises(ValueError):
        TemplateDiscardRequestBody.model_validate(
            {"expected_revision": 1, "confirmed": True, "reason": "unused"}
        )
    with pytest.raises(ValueError):
        TemplateDiscardRequestBody.model_validate({"expected_revision": 0, "confirmed": True})


def test_discard_migration_is_state_only_scoped_and_audited():
    sql = DISCARD_MIGRATION.read_text()
    assert "CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_draft_discard(" in sql
    assert "status = 'REJECTED'" in sql
    assert "draft.status <> 'DRAFT'" in sql
    assert "draft.revision <> expected_revision" in sql
    assert "iam.capability_allows(draft.organization_id, NULL)" in sql
    assert "IDEMPOTENCY_CONFLICT" in sql
    assert "admin_rpc.write_success_audit(" in sql
    assert "sensor.template.draft.discard" in sql
    assert "DELETE FROM iot.sensor_template" not in sql
    assert "DROP TABLE" not in sql
    assert "GRANT EXECUTE ON FUNCTION" in sql
    assert "TO huahai_admin_login" in sql


def _apply_discard_migration(database: str) -> None:
    sql = "\n".join(
        line for line in DISCARD_MIGRATION.read_text().splitlines() if not line.lstrip().startswith("\\")
    )
    with psycopg.connect(database) as connection:
        connection.execute(sql)


def test_discard_real_rpc_transitions_without_deleting_evidence(catalog):
    repository, organization, _station, _gateway, database = catalog
    _apply_discard_migration(database[0])
    source = draft(organization_id=organization)
    created = repository.create_draft(source, idempotency_key="discard-real-create")

    discarded = repository.discard_draft(
        created["draft_id"],
        expected_revision=1,
        confirmed=True,
        idempotency_key="discard-real",
    )
    assert discarded["status"] == "REJECTED"
    assert discarded["revision"] == 2
    replay = repository.discard_draft(
        created["draft_id"],
        expected_revision=1,
        confirmed=True,
        idempotency_key="discard-real",
    )
    assert replay["replayed"] is True

    with psycopg.connect(database[0]) as connection:
        assert connection.execute(
            "SELECT status, revision FROM iot.sensor_template_drafts WHERE draft_id=%s",
            (created["draft_id"],),
        ).fetchone() == ("REJECTED", 2)
        assert connection.execute(
            "SELECT count(*) FROM iot.sensor_template_evidence WHERE draft_id=%s",
            (created["draft_id"],),
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT count(*) FROM iot.audit_logs WHERE action='sensor.template.draft.discard'"
        ).fetchone()[0] == 1


def test_discard_real_rpc_rejects_published_terminal_state(catalog):
    repository, organization, _station, _gateway, database = catalog
    _apply_discard_migration(database[0])
    created = repository.create_draft(
        draft(organization_id=organization), idempotency_key="publish-before-discard"
    )
    repository.publish_draft(
        created["draft_id"],
        expected_revision=1,
        confirmed=True,
        idempotency_key="publish-before-discard-publish",
    )
    with pytest.raises(Exception) as error:
        repository.discard_draft(
            created["draft_id"],
            expected_revision=2,
            confirmed=True,
            idempotency_key="discard-published",
        )
    assert getattr(error.value, "reason_code", None) == "TEMPLATE_DRAFT_NOT_DISCARDABLE"
