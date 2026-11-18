"""Disposable PostgreSQL integration for the sensor template catalog."""

# ruff: noqa: F401,F811 -- imported pytest fixture is intentionally injected by name
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from test_mqtt_admin_postgres import actor_repo, db  # noqa: F401
from test_sensor_catalog import draft

from huahai_iot.sensor_configuration import GatewayConfiguration
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_catalog import TemplateEvidence
from huahai_iot_admin.sensor_catalog_repository import SensorTemplateCatalogRepository

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def catalog(db):
    with psycopg.connect(db[0]) as connection:
        for path in (
            ROOT / "sql/postgresql/sensor_config/001_configuration_journal.sql",
            ROOT / "sql/postgresql/sensor_config/002_template_catalog.sql",
        ):
            sql = "\n".join(
                line for line in path.read_text().splitlines() if not line.lstrip().startswith("\\")
            )
            connection.execute(sql)
    mqtt, station, gateway = actor_repo(db)
    with psycopg.connect(db[0]) as connection:
        organization = connection.execute(
            "SELECT organization_id FROM iot.stations WHERE station_id=%s", (station,)
        ).fetchone()[0]
    return SensorTemplateCatalogRepository(mqtt.repository), UUID(str(organization)), station, gateway, db


def test_draft_create_idempotency_evidence_retention_and_publish(catalog):
    repository, organization, _station, _gateway, db = catalog
    source = draft(organization_id=organization)

    created = repository.create_draft(source, idempotency_key="draft-1")
    draft_id = created["draft_id"]
    assert created["status"] == "DRAFT"
    assert created["replayed"] is False
    assert len(created["evidence"]) == 1

    replay = repository.create_draft(source, idempotency_key="draft-1")
    assert replay["draft_id"] == draft_id
    assert replay["replayed"] is True
    with pytest.raises(MetadataRepositoryError) as error:
        repository.create_draft(
            source.model_copy(update={"description": "different"}), idempotency_key="draft-1"
        )
    assert error.value.reason_code == "IDEMPOTENCY_CONFLICT"

    changed = source.model_copy(update={"description": "人工补充说明"})
    updated = repository.update_draft(
        draft_id,
        changed,
        expected_revision=1,
        idempotency_key="draft-update-1",
    )
    assert updated["revision"] == 2
    assert updated["description"] == "人工补充说明"
    assert len(updated["evidence"]) == 1

    published = repository.publish_draft(
        draft_id,
        expected_revision=2,
        confirmed=True,
        idempotency_key="publish-1",
    )
    assert published["template_id"] == "USR-SS010-TH"
    assert published["version"] == 1
    assert published["replayed"] is False
    assert len(published["evidence"]) == 1

    # A completed publish is replayable by the same idempotency key even
    # though the draft is now terminal.
    replayed_publish = repository.publish_draft(
        draft_id,
        expected_revision=2,
        confirmed=True,
        idempotency_key="publish-1",
    )
    assert replayed_publish["replayed"] is True
    assert replayed_publish["version"] == 1

    listing = repository.list_templates(organization)
    assert [item["version"] for item in listing["published"]] == [1]
    assert listing["drafts"][0]["status"] == "PUBLISHED"
    exact = repository.get_template("USR-SS010-TH", 1, organization_id=organization)
    assert exact["template_hash"] == published["template_hash"]

    with psycopg.connect(db[0]) as connection:
        assert connection.execute(
            "SELECT count(*) FROM iot.sensor_template_evidence WHERE draft_id=%s", (draft_id,)
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT count(*) FROM iot.audit_logs WHERE action IN (%s,%s,%s)",
            (
                "sensor.template.draft.create",
                "sensor.template.draft.update",
                "sensor.template.draft.publish",
            ),
        ).fetchone()[0] == 3


def test_catalog_summary_preserves_selection_and_detail_access(catalog):
    repository, organization, _station, _gateway, db = catalog
    with psycopg.connect(db[0]) as connection:
        connection.execute((ROOT / "sql/postgresql/farm/165_sensor_template_catalog_summary.sql").read_text())
    source = draft(organization_id=organization)
    created = repository.create_draft(source, idempotency_key="summary-draft")
    draft_id = created["draft_id"]

    summary = repository.list_summary(organization)
    assert summary == {
        "published": [],
        "drafts": [{
            key: created[key] for key in (
                "draft_id", "organization_id", "manufacturer", "model_name", "status", "unresolved_issues"
            )
        }],
    }
    assert repository.get_draft(draft_id)["evidence"] == created["evidence"]

    published = repository.publish_draft(
        draft_id, expected_revision=1, confirmed=True, idempotency_key="summary-publish"
    )
    assert repository.list_summary(organization) == {
        "published": [{
            key: published[key] for key in ("organization_id", "manufacturer", "model_name", "template")
        }],
        "drafts": [],
    }
    assert repository.list_templates(organization)["drafts"][0]["status"] == "PUBLISHED"
    with pytest.raises(MetadataRepositoryError) as error:
        repository.list_summary(UUID(int=organization.int + 1))
    assert error.value.status_code in (403, 404)


def test_update_preserves_evidence_and_rejects_removal_or_mutation(catalog):
    repository, organization, _station, _gateway, _db = catalog
    source = draft(organization_id=organization)
    created = repository.create_draft(source, idempotency_key="draft-preserve")
    draft_id = created["draft_id"]

    with pytest.raises(Exception) as error:
        repository.update_draft(
            draft_id,
            source.model_copy(update={"evidence": ()}),
            expected_revision=1,
            idempotency_key="draft-remove-evidence",
        )
    assert getattr(error.value, "reason_code", None) == "DRAFT_EVIDENCE_REMOVAL_FORBIDDEN"

    old_evidence = source.evidence[0]
    mutated_evidence = old_evidence.model_copy(update={"excerpt": "rewritten"})
    with pytest.raises(Exception) as error:
        repository.update_draft(
            draft_id,
            source.model_copy(update={"evidence": (mutated_evidence,)}),
            expected_revision=1,
            idempotency_key="draft-mutate-evidence",
        )
    assert getattr(error.value, "reason_code", None) == "DRAFT_EVIDENCE_MUTATED"


def test_published_validator_is_exact_and_organization_scoped(catalog):
    repository, organization, _station, _gateway, _db = catalog
    source = draft(organization_id=organization)
    created = repository.create_draft(source, idempotency_key="draft-validator")
    repository.publish_draft(
        created["draft_id"],
        expected_revision=1,
        confirmed=True,
        idempotency_key="publish-validator",
    )
    configuration = GatewayConfiguration.model_validate(
        {
            "node_id": "validator-node",
            "buses": [{"bus_id": "rs485-1"}],
            "devices": [
                {
                    "asset_id": "probe-1",
                    "point_id": "plot-1",
                    "bus_id": "rs485-1",
                    "modbus_address": 1,
                    "template": source.candidate,
                    "channels": [{"channel_id": "temperature-1", "channel_key": "soil_temperature_c"}],
                }
            ],
        }
    )
    assert repository.validate_published_templates(configuration, organization_id=organization) is True

    altered = json.loads(json.dumps(source.candidate))
    altered["outputs"][0]["scale"] = 0.2
    altered_configuration = GatewayConfiguration.model_validate(
        {**configuration.model_dump(mode="json"), "devices": [{
            **configuration.model_dump(mode="json")["devices"][0], "template": altered
        }]}
    )
    assert (
        repository.validate_published_templates(altered_configuration, organization_id=organization)
        is False
    )

    with pytest.raises(MetadataRepositoryError) as error:
        repository.list_templates(UUID(int=organization.int + 1))
    assert error.value.reason_code in {"SCOPE_FORBIDDEN", "RESOURCE_NOT_FOUND"}


def test_login_cannot_directly_mutate_published_catalog_rows(catalog):
    repository, organization, _station, _gateway, db = catalog
    source = draft(organization_id=organization)
    created = repository.create_draft(source, idempotency_key="draft-immutable")
    repository.publish_draft(
        created["draft_id"],
        expected_revision=1,
        confirmed=True,
        idempotency_key="publish-immutable",
    )
    with psycopg.connect(db[1]) as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        connection.execute("UPDATE iot.sensor_template_versions SET template_hash=%s", ("b" * 64,))
    with psycopg.connect(db[1]) as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        connection.execute("DELETE FROM iot.sensor_template_evidence")


def test_probe_request_id_and_raw_frame_survive_draft_storage(catalog):
    repository, organization, _station, _gateway, _db = catalog
    source = draft(organization_id=organization)
    frame = source.sample_frames[0].raw_hex
    evidence_id = uuid4()
    request_id = uuid4()
    raw = TemplateEvidence(
        evidence_id=evidence_id, kind="RAW_FRAME",
        source_ref="diagnostic-read:" + str(request_id),
        sha256=hashlib.sha256(frame.encode()).hexdigest(),
        locator="盒子 ed1-yangjiang-01 · 总线 rs485-1 · 地址 1",
        excerpt=frame,
    )
    reviewed = source.model_copy(update={
        "evidence": source.evidence + (raw,),
        "sample_frames": tuple(item.model_copy(update={"source_evidence_id": evidence_id})
                               for item in source.sample_frames),
    })
    created = repository.create_draft(reviewed, idempotency_key="draft-field-probe")
    fetched = repository.get_draft(created["draft_id"])
    assert any(item["source_ref"] == "diagnostic-read:" + str(request_id) for item in fetched["evidence"])
    assert fetched["sample_frames"][0]["source_evidence_id"] == str(evidence_id)
