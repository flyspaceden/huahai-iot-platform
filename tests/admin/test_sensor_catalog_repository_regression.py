"""Regression tests for template-draft update payload normalization."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb
from pydantic import ValidationError
from test_sensor_catalog import draft

from huahai_iot_admin.sensor_catalog import TemplateDraftInput, TemplateEvidence
from huahai_iot_admin.sensor_catalog_api import TemplateDraftUpdateRequest
from huahai_iot_admin.sensor_catalog_repository import SensorTemplateCatalogRepository


class ProtectedRpcStub:
    def __init__(self, current: dict[str, object]):
        self.current = current
        self.calls: list[tuple] = []

    def _protected_rpc(self, action, statement, params=(), **scope):
        self.calls.append((action, statement, params, scope))
        if "sensor_template_draft_get" in statement:
            return self.current
        if "sensor_template_draft_update" in statement:
            payload = params[2]
            assert isinstance(payload, Jsonb)
            value = {
                **self.current,
                "revision": 2,
                "description": payload.obj["description"],
                "evidence": payload.obj["evidence"],
            }
            return {"value": value, "replayed": False}
        raise AssertionError(f"unexpected protected RPC: {statement}")


def _current_draft(source: TemplateDraftInput) -> dict[str, object]:
    return {
        **source.model_dump(mode="json"),
        "draft_id": str(uuid4()),
        "created_by": str(uuid4()),
        "revision": 1,
        "status": "DRAFT",
        "published_version": None,
        "published_at": None,
        "published_by": None,
    }


def _new_evidence() -> TemplateEvidence:
    return TemplateEvidence(
        evidence_id=uuid4(),
        kind="DATASHEET",
        source_ref="document:usr-ss010-th.pdf",
        sha256="b" * 64,
        locator="page:3",
        excerpt="additional register note",
    )


def _old_merge_revalidation(draft_request: TemplateDraftUpdateRequest, evidence: tuple) -> None:
    """The pre-fix path: subclass bookkeeping leaks into extra_forbid input."""

    desired = TemplateDraftInput.model_validate(draft_request)
    assert isinstance(desired, TemplateDraftUpdateRequest)
    TemplateDraftInput.model_validate({**desired.model_dump(), "evidence": evidence})


def test_update_draft_normalizes_api_request_before_rpc_and_keeps_revision_separate():
    source = draft()
    additional = _new_evidence()
    request_data = source.model_dump()
    request_data.update(evidence=source.evidence + (additional,), expected_revision=1)
    request = TemplateDraftUpdateRequest(**request_data)

    # This is the exact pre-fix regression: expected_revision is retained by
    # model_validate(request), then extra_forbid rejects the second validation.
    with pytest.raises(ValidationError):
        _old_merge_revalidation(request, request.evidence)

    stub = ProtectedRpcStub(_current_draft(source))
    repository = SensorTemplateCatalogRepository(stub)
    result = repository.update_draft(
        UUID(stub.current["draft_id"]),
        request,
        expected_revision=1,
        idempotency_key="api-patch-regression",
    )

    assert result["revision"] == 2
    update_call = next(call for call in stub.calls if "sensor_template_draft_update" in call[1])
    params = update_call[2]
    assert params[0] == UUID(stub.current["draft_id"])
    assert params[1] == 1
    payload = params[2].obj
    assert "expected_revision" not in payload
    assert [item["evidence_id"] for item in payload["evidence"]] == [
        str(item.evidence_id) for item in request.evidence
    ]
    assert update_call[3]["organization_id"] == str(source.organization_id)


def test_update_draft_plain_input_retains_existing_evidence_and_appends_new_evidence():
    source = draft()
    additional = _new_evidence()
    plain_input = source.model_copy(
        update={
            "description": "manual correction",
            "evidence": source.evidence + (additional,),
        }
    )
    assert type(plain_input) is TemplateDraftInput

    stub = ProtectedRpcStub(_current_draft(source))
    repository = SensorTemplateCatalogRepository(stub)
    result = repository.update_draft(
        UUID(stub.current["draft_id"]),
        plain_input,
        expected_revision=1,
        idempotency_key="plain-input-regression",
    )

    assert result["description"] == "manual correction"
    payload = next(call for call in stub.calls if "sensor_template_draft_update" in call[1])[2][2].obj
    assert "expected_revision" not in payload
    assert len(payload["evidence"]) == 2
    assert payload["evidence"][0]["evidence_id"] == str(source.evidence[0].evidence_id)
    assert payload["evidence"][1]["evidence_id"] == str(additional.evidence_id)
