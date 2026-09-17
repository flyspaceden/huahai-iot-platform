"""Review regressions for scope, stable provenance and human-readable points."""

# ruff: noqa: F401,F811 -- imported pytest fixtures
from pathlib import Path

import psycopg
import pytest
from pydantic import ValidationError
from test_mqtt_admin_postgres import db
from test_sensor_catalog import draft
from test_sensor_catalog_integration import catalog

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_catalog import TemplateDraftInput, draft_payload
from huahai_iot_admin.sensor_workspace_api import SensorWorkspaceRepository


def test_identical_http_draft_has_identical_evidence_identity_and_hash_input():
    raw = draft().model_dump(mode="json")
    assert draft_payload(TemplateDraftInput.model_validate(raw)) == draft_payload(
        TemplateDraftInput.model_validate(raw)
    )
    del raw["evidence"][0]["evidence_id"]
    with pytest.raises(ValidationError):
        TemplateDraftInput.model_validate(raw)


@pytest.mark.parametrize("field", ["control_key", "private_key", "file_path", "password", "expression"])
def test_candidate_cannot_store_secret_or_executable_shaped_fields(field):
    raw = draft().model_dump(mode="json")
    raw["candidate"][field] = "untrusted"
    with pytest.raises(ValidationError):
        TemplateDraftInput.model_validate(raw)


def test_chinese_fields_use_character_limits_and_published_helpers_are_private(catalog):
    repository, org, _, _, database = catalog
    source = draft(organization_id=org, manufacturer="华" * 100, description="说明" * 600)
    result = repository.create_draft(source, idempotency_key="unicode")
    assert result["manufacturer"] == "华" * 100
    with psycopg.connect(database[1]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT admin_rpc.sensor_template_draft_json(%s::uuid)", (result["draft_id"],))


def test_point_names_are_idempotent_and_scoped(catalog):
    catalog_repo, _, station, _, database = catalog
    with psycopg.connect(database[0]) as c:
        c.execute(
            (
                Path(__file__).resolve().parents[2]
                / "sql/postgresql/sensor_config/005_measurement_points.sql"
            ).read_text()
        )
        foreign = c.execute(
            "SELECT station_id::text FROM iot.stations WHERE station_id<>%s LIMIT 1", (station,)
        ).fetchone()[0]
    repository = SensorWorkspaceRepository(catalog_repo.repository)
    first = repository.create_point(station, "一号棚东侧")
    assert repository.create_point(station, "一号棚东侧") == first
    assert repository.points(station) == [first]
    with pytest.raises(MetadataRepositoryError):
        repository.points(foreign)


def test_same_source_evidence_can_be_reviewed_in_distinct_drafts(catalog):
    repository, org, _, _, _ = catalog
    source = draft(organization_id=org)
    first = repository.create_draft(source, idempotency_key='first-review')
    second = repository.create_draft(source, idempotency_key='second-review')
    assert first['draft_id'] != second['draft_id']
    assert first['evidence'] == second['evidence']
    updated = repository.update_draft(second['draft_id'], source, expected_revision=1,
                                      idempotency_key='second-review-edit')
    assert updated['revision'] == 2
