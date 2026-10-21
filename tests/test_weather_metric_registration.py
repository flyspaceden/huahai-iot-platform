import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "weather_registration", Path(__file__).resolve().parents[1] / "scripts/register_weather_metric_catalog.py"
)
REGISTRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REGISTRATION)


class Client:
    def __init__(self):
        self.writes, self.requests, self.metrics = [], {}, []
        self.principal = {"roles": ["PLATFORM_SUPER_ADMIN"], "mfa_assurance": True}

    def call(self, path, body=None, *, key=None):
        if body is not None:
            self.writes.append((path, body, key))
        if path == "/me":
            return self.principal
        if path.startswith("/metrics?"):
            return list(self.metrics)
        if path == "/metric-change-requests":
            identifier = f"request-{body['code']}"
            self.requests.setdefault(
                identifier,
                {
                    "request_id": identifier,
                    "status": "PENDING_REVIEW",
                    "version": 1,
                    "payload_hash": "a" * 64,
                    "object_hash": "b" * 64,
                    "scope_hash": "c" * 64,
                    "payload": body,
                },
            )
            return dict(self.requests[identifier])
        identifier = path.split("/")[2]
        request = self.requests[identifier]
        if path.endswith("/review"):
            assert body["version"] == request["version"] and body["object_hash"] == request["object_hash"]
            request.update(status="APPROVED", version=2)
        if path.endswith("/apply"):
            assert body["version"] == request["version"] and request["status"] == "APPROVED"
            request.update(status="APPLIED", version=3)
            self.metrics.append(request["payload"])
        return dict(request)


def test_catalog_dry_run_does_not_write_or_issue_device_commands():
    client = Client()
    assert len(REGISTRATION.register(client)["missing_codes"]) == 10
    assert client.writes == []


def test_registration_uses_normal_version_bound_approval_and_is_idempotent():
    client = Client()
    result = REGISTRATION.register(client, apply=True)
    assert result["status"] == "APPLIED" and len(result["requests"]) == 10
    assert len(client.writes) == 30
    assert all(path.startswith("/metric-change-requests") for path, _, _ in client.writes)
    assert all(key.startswith("weather-catalog-20261011-") for _, _, key in client.writes)
    assert all(row["metadata"]["automatic_control_enabled"] is False for row in client.metrics)
    assert REGISTRATION.register(client, apply=True)["existing_preserved"] == 10
    assert len(client.writes) == 30


def test_conflicting_existing_metric_is_not_overwritten():
    client = Client()
    client.metrics = [REGISTRATION.metric_payload(41117) | {"unit": "mm/h"}]
    with pytest.raises(ValueError, match="EXISTING_METRIC_CONFLICT"):
        REGISTRATION.register(client, apply=True)
    assert client.writes == []


def test_role_and_mfa_are_required_without_creating_or_expanding_authority():
    client = Client()
    client.principal["mfa_assurance"] = False
    with pytest.raises(ValueError, match="FRESH_AUTHENTICATED_ADMIN_REQUIRED"):
        REGISTRATION.register(client, apply=True)
    assert client.writes == []


def test_water_catalog_uses_same_approval_flow_without_changing_existing_weather():
    client = Client()
    assert REGISTRATION.register(client, codes=(41209,))["missing_codes"] == [41209]
    result = REGISTRATION.register(client, apply=True, codes=(41209,))
    assert result["status"] == "APPLIED" and len(client.writes) == 3
    assert client.metrics[0]["unit"] == "cells/mL"
    assert client.metrics[0]["valid_max"] == 300000
    assert client.metrics[0]["metadata"]["capability_group"] == "water"
    assert REGISTRATION.register(client, apply=True, codes=(41209,))["existing_preserved"] == 1


def test_phec5_adds_two_separate_ppm_metrics_without_ec_conversion_or_control():
    client = Client()
    assert REGISTRATION.register(client, codes=REGISTRATION.PHEC5_CODES)["missing_codes"] == [41210, 41211]
    assert not client.writes
    result = REGISTRATION.register(client, apply=True, codes=REGISTRATION.PHEC5_CODES)
    assert result["status"] == "APPLIED" and len(client.writes) == 6
    for row in client.metrics:
        assert row["unit"] == "ppm" and row["valid_max"] == 65535
        assert row["metadata"]["capability_group"] == "water"
        assert row["metadata"]["unit_basis"] == "manufacturer_reported_ppm"
        assert row["metadata"]["automatic_control_enabled"] is False
        assert row["allowed_station_types"] == []
    assert (
        REGISTRATION.register(client, apply=True, codes=REGISTRATION.PHEC5_CODES)["existing_preserved"] == 2
    )
    assert len(client.writes) == 6


@pytest.mark.parametrize("code", [*REGISTRATION.WEATHER_CODES, 41209, *REGISTRATION.PHEC5_CODES])
def test_generated_payload_conforms_to_real_admin_request_schema(code):
    from huahai_iot_admin.phase5 import MetricChangeCreate

    value = MetricChangeCreate.model_validate(REGISTRATION.metric_payload(code))
    assert value.code == code
