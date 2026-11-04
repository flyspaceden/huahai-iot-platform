"""Synthetic global metric governance; no database, publication or provider calls."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_phase5_protocol_exports_cleanup import API_PREFIX, _client, _headers, _metric_payload, _repo

from huahai_iot_admin import phase5_repository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.metric_governance import execution_contract, validate_metric_semantics

CONTRACT = {
    "measurement_object": "SYNTHETIC_TEST_ONLY",
    "measurement_basis": "SYNTHETIC_BASIS",
    "source_family": "WATER",
    "wire_schema": "HH-MQTT-v2",
    "decoder": "MODBUS_RTU_NUMERIC_V1",
}


@pytest.mark.parametrize(
    "changes",
    [
        {"unit": "other-unit"},
        {"value_type": "STRING"},
        *[{"metadata": {"execution_contract": {**CONTRACT, key: "DIFFERENT"}}} for key in CONTRACT],
        {"metadata": {}},
    ],
)
def test_same_code_immutable_identity_includes_all_five_contract_fields(changes):
    before = SimpleNamespace(
        unit="synthetic-unit", value_type="NUMBER", metadata={"execution_contract": CONTRACT}
    )
    values = {
        "code": 41255,
        "unit": before.unit,
        "value_type": before.value_type,
        "metadata": deepcopy(before.metadata),
        "current": before,
        **changes,
    }
    with pytest.raises(MetadataRepositoryError) as error:
        validate_metric_semantics(**values)
    assert (
        error.value.status_code == 422
        and error.value.reason_code == "METRIC_SEMANTIC_CHANGE_REQUIRES_NEW_CODE"
    )


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        {**CONTRACT, "can_execute": "yes"},
        {**CONTRACT, "measurement_basis": " "},
        {**CONTRACT, "measurement_object": "x" * 201},
        {**CONTRACT, "decoder": True},
    ],
)
def test_contract_requires_exact_five_bounded_nonblank_strings(value):
    with pytest.raises(MetadataRepositoryError) as error:
        execution_contract(41255, {"execution_contract": value})
    assert error.value.reason_code == "METRIC_EXECUTION_CONTRACT_INVALID"


def test_control_and_display_codes_do_not_gain_numeric_runtime_contracts():
    for code in (21255, 31255, 61255):
        assert execution_contract(code, {}) is None
        assert execution_contract(code, {"execution_contract": {"legacy_domain_setting": True}}) is None


@pytest.mark.parametrize(
    "changes", [{"unit": "mmol/L"}, {"value_type": "INTEGER"}, {"metadata": {"execution_contract": CONTRACT}}]
)
def test_api_rejects_same_code_unit_type_or_empty_to_nonempty_contract(changes):
    repo = _repo()
    client, headers = _client(repo, "maker")
    response = client.post(
        f"{API_PREFIX}/metric-change-requests",
        headers=_headers(headers, str(uuid4())),
        json=_metric_payload(**changes),
    )
    assert response.status_code == 422
    assert response.json()["error"]["reason_code"] == "METRIC_SEMANTIC_CHANGE_REQUIRES_NEW_CODE"
    assert repo.get_current_metric_version(41206).unit == "mg/L"
    assert repo.list_metric_change_requests() == []


def test_add_can_record_unsupported_metadata_or_an_explicit_contract_without_auto_apply():
    repo = _repo()
    client, headers = _client(repo, "maker")
    for code, metadata in ((41255, {}), (41256, {"execution_contract": CONTRACT})):
        response = client.post(
            f"{API_PREFIX}/metric-change-requests",
            headers=_headers(headers, str(uuid4())),
            json=_metric_payload(
                action="ADD",
                code=code,
                base_version=0,
                unit="synthetic-unit",
                name="合成指标档案",
                source_document_ref="synthetic:metric-governance",
                metadata=metadata,
            ),
        )
        assert response.status_code == 201, response.text
        assert response.json()["data"]["status"] == "PENDING_REVIEW"
        assert repo.get_current_metric_version(code) is None


def test_apply_rechecks_a_semantically_changed_candidate_approved_before_the_new_policy(monkeypatch):
    repo = _repo()
    maker, maker_headers = _client(repo, "maker")
    with monkeypatch.context() as old_policy:
        old_policy.setattr(phase5_repository, "validate_metric_semantics", lambda **kwargs: None)
        created_response = maker.post(
            f"{API_PREFIX}/metric-change-requests",
            headers=_headers(maker_headers, "old-policy-create"),
            json=_metric_payload(unit="mmol/L"),
        )
    assert created_response.status_code == 201
    created = created_response.json()["data"]
    hashes = {key: created[key] for key in ("payload_hash", "object_hash", "scope_hash")}
    checker, checker_headers = _client(repo, "checker")
    reviewed = checker.post(
        f"{API_PREFIX}/metric-change-requests/{created['request_id']}/review",
        headers=_headers(checker_headers, "old-policy-review"),
        json={"version": 1, "decision": "APPROVED", "base_version": 1, **hashes},
    )
    assert reviewed.status_code == 200
    platform, platform_headers = _client(repo, "platform")
    applied = platform.post(
        f"{API_PREFIX}/metric-change-requests/{created['request_id']}/apply",
        headers=_headers(platform_headers, "new-policy-apply"),
        json={"version": 2, **hashes},
    )
    assert (
        applied.status_code == 422
        and applied.json()["error"]["reason_code"] == "METRIC_SEMANTIC_CHANGE_REQUIRES_NEW_CODE"
    )
    current = repo.get_current_metric_version(41206)
    assert current.version_no == 1 and current.unit == "mg/L"
    assert len(repo.list_metric_versions(41206)) == 1


def test_non_uplink_domain_keeps_its_original_compatibility_plan_change_and_apply_flow():
    repo = _repo()
    maker, maker_headers = _client(repo, "maker")
    checker, checker_headers = _client(repo, "checker")
    platform, platform_headers = _client(repo, "platform")

    def publish(payload):
        submitted = maker.post(
            f"{API_PREFIX}/metric-change-requests",
            headers=_headers(maker_headers, str(uuid4())),
            json=payload,
        )
        assert submitted.status_code == 201, submitted.text
        value = submitted.json()["data"]
        hashes = {key: value[key] for key in ("payload_hash", "object_hash", "scope_hash")}
        reviewed = checker.post(
            f"{API_PREFIX}/metric-change-requests/{value['request_id']}/review",
            headers=_headers(checker_headers, str(uuid4())),
            json={"version": 1, "decision": "APPROVED", "base_version": payload["base_version"], **hashes},
        )
        assert reviewed.status_code == 200, reviewed.text
        applied = platform.post(
            f"{API_PREFIX}/metric-change-requests/{value['request_id']}/apply",
            headers=_headers(platform_headers, str(uuid4())),
            json={"version": 2, **hashes},
        )
        assert applied.status_code == 200, applied.text

    publish(
        _metric_payload(
            action="ADD",
            code=31255,
            direction_domain="CONTROL",
            base_version=0,
            unit="synthetic-unit",
            name="合成控制域档案",
            metadata={"execution_contract": {"legacy_domain_setting": True}},
            source_document_ref="synthetic:existing-domain-test",
        )
    )
    publish(
        _metric_payload(
            action="CHANGE",
            code=31255,
            direction_domain="CONTROL",
            base_version=1,
            unit="other-synthetic-unit",
            value_type="STRING",
            name="合成控制域改版",
            metadata={"legacy_domain_setting": "changed"},
            source_document_ref="synthetic:existing-domain-test",
            compatibility_plan="合成控制域的原有兼容方案",
        )
    )
    current = repo.get_current_metric_version(31255)
    assert (
        current.version_no == 2 and current.unit == "other-synthetic-unit" and current.value_type == "STRING"
    )
