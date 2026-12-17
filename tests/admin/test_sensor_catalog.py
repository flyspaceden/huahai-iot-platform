"""Pure validation tests for template drafts and publication gates."""

from __future__ import annotations

import hashlib
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot.sensor_configuration import Output, ReadBlock, Template
from huahai_iot_admin.sensor_catalog import (
    SampleFrame,
    TemplateCatalogError,
    TemplateDraft,
    TemplateDraftInput,
    TemplateDraftUpdate,
    TemplateEvidence,
    canonical_template_bytes,
    draft_payload,
    modbus_crc16,
    template_sha256,
    validate_draft_for_publish,
    validate_sample_frame,
)

ORG = uuid4()
SOURCE_HASH = "a" * 64


def template(*, version: int = 1, source_ref: str = "document:usr-ss010-th") -> Template:
    return Template(
        template_id="USR-SS010-TH",
        version=version,
        source_ref=source_ref,
        blocks=(ReadBlock(block_id="soil", function=3, start=0, count=2),),
        outputs=(
            Output(
                channel_key="soil_temperature_c",
                metric_code=41301,
                unit="℃",
                block_id="soil",
                register_offset=0,
                data_type="u16",
                byte_order="AB",
                scale=0.1,
                reject_negative=True,
            ),
            Output(
                channel_key="soil_moisture_percent",
                metric_code=41302,
                unit="%VWC",
                block_id="soil",
                register_offset=1,
                data_type="u16",
                byte_order="AB",
                scale=0.1,
                reject_negative=True,
            ),
        ),
    )


def sample(
    *, sample_id: str = "sample-1", body: bytes = bytes.fromhex("01 03 04 01 18 03 05")
) -> SampleFrame:
    frame = body + modbus_crc16(body)
    return SampleFrame(sample_id=sample_id, block_id="soil", raw_hex=frame.hex())


def evidence(*, evidence_id=None) -> TemplateEvidence:
    return TemplateEvidence(
        evidence_id=evidence_id or uuid4(),
        kind="DATASHEET",
        source_ref="document:usr-ss010-th.pdf",
        sha256=SOURCE_HASH,
        locator="page:2",
        excerpt="register 0 temperature; register 1 moisture",
    )


def draft(**overrides) -> TemplateDraftInput:
    value = dict(
        organization_id=ORG,
        template_id="USR-SS010-TH",
        manufacturer="USR",
        model_name="SS010-TH",
        protocol="MODBUS_RTU",
        source_ref="document:usr-ss010-th",
        candidate=template().model_dump(mode="json"),
        evidence=(evidence(),),
        sample_frames=(sample(),),
        unresolved_issues=(),
    )
    value.update(overrides)
    return TemplateDraftInput(**value)


def test_crc_and_sample_decoder_validation_uses_full_prior_soil_frame() -> None:
    candidate = template()
    frame = sample()
    assert validate_sample_frame(candidate, frame) == {
        "soil_temperature_c": 28.0,
        "soil_moisture_percent": 77.3,
    }
    assert template_sha256(candidate) == hashlib.sha256(canonical_template_bytes(candidate)).hexdigest()


def test_draft_import_constructor_retains_unresolved_and_evidence_without_execution() -> None:
    item = TemplateDraftInput.from_extraction(
        organization_id=ORG,
        template_id="new-model",
        manufacturer="Maker",
        model_name="Model",
        source_ref="document:new-model",
        candidate={"blocks": [], "notes": "manual review"},
        evidence=(evidence(),),
        unresolved_issues=("字节序未确认",),
    )
    assert item.template_id == "new-model"
    assert item.unresolved_issues == ("字节序未确认",)
    assert item.evidence[0].sha256 == SOURCE_HASH
    assert item.candidate == {"blocks": [], "notes": "manual review"}


def test_publish_validation_requires_evidence_samples_and_no_unresolved_issues() -> None:
    with pytest.raises(TemplateCatalogError, match="DRAFT_UNRESOLVED_ISSUES"):
        validate_draft_for_publish(draft(unresolved_issues=("needs review",)))
    with pytest.raises(TemplateCatalogError, match="DRAFT_EVIDENCE_REQUIRED"):
        validate_draft_for_publish(draft(evidence=()))
    with pytest.raises(TemplateCatalogError, match="DRAFT_SAMPLE_REQUIRED"):
        validate_draft_for_publish(draft(sample_frames=()))


@pytest.mark.parametrize("maker", ["待人工确认", " 待人工确认 ", "  "])
def test_publish_validation_requires_a_real_manufacturer(maker) -> None:
    with pytest.raises(TemplateCatalogError, match="DRAFT_MANUFACTURER_REQUIRED"):
        validate_draft_for_publish(draft(manufacturer=maker))
    validate_draft_for_publish(draft(manufacturer="未标注厂家"))


def test_publish_validation_requires_valid_server_template_and_matching_metadata() -> None:
    with pytest.raises(TemplateCatalogError, match="DRAFT_TEMPLATE_MISSING"):
        validate_draft_for_publish(draft(candidate=None))
    invalid = draft(candidate={"template_id": "USR-SS010-TH"})
    with pytest.raises(TemplateCatalogError, match="TEMPLATE_INVALID"):
        validate_draft_for_publish(invalid)
    wrong_id = template().model_dump(mode="json")
    wrong_id["template_id"] = "other"
    with pytest.raises(TemplateCatalogError, match="TEMPLATE_ID_MISMATCH"):
        validate_draft_for_publish(draft(candidate=wrong_id))
    wrong_source = template(source_ref="document:other").model_dump(mode="json")
    with pytest.raises(TemplateCatalogError, match="TEMPLATE_SOURCE_MISMATCH"):
        validate_draft_for_publish(draft(candidate=wrong_source))


def test_sample_crc_header_length_and_block_coverage_fail_closed() -> None:
    candidate = template()
    bad_crc = SampleFrame(sample_id="bad-crc", block_id="soil", raw_hex="010304011800007bc9")
    with pytest.raises(TemplateCatalogError, match="SAMPLE_FRAME_CRC_INVALID"):
        validate_sample_frame(candidate, bad_crc)

    wrong_header_body = bytes.fromhex("01 04 04 01 18 03 05")
    wrong_header = SampleFrame(
        sample_id="wrong-header",
        block_id="soil",
        raw_hex=(wrong_header_body + modbus_crc16(wrong_header_body)).hex(),
    )
    with pytest.raises(TemplateCatalogError, match="SAMPLE_FRAME_HEADER_INVALID"):
        validate_sample_frame(candidate, wrong_header)

    missing_block = Template(
        template_id="two-blocks",
        version=1,
        source_ref="document:two",
        blocks=(
            ReadBlock(block_id="soil", function=3, start=0, count=2),
            ReadBlock(block_id="other", function=4, start=10, count=1),
        ),
        outputs=(
            Output(
                channel_key="soil_temperature_c",
                metric_code=41301,
                unit="℃",
                block_id="soil",
                register_offset=0,
                data_type="u16",
                byte_order="AB",
                scale=0.1,
            ),
            Output(
                channel_key="soil_moisture_percent",
                metric_code=41302,
                unit="%VWC",
                block_id="soil",
                register_offset=1,
                data_type="u16",
                byte_order="AB",
                scale=0.1,
            ),
        ),
    )
    incomplete = draft(
        template_id="two-blocks",
        source_ref="document:two",
        candidate=missing_block.model_dump(mode="json"),
    )
    with pytest.raises(TemplateCatalogError, match="DRAFT_SAMPLE_BLOCK_MISSING"):
        validate_draft_for_publish(incomplete)


def test_forbidden_candidate_fields_and_strict_boolean_are_rejected() -> None:
    with pytest.raises(ValidationError, match="DRAFT_UNSAFE_FIELD"):
        draft(candidate={"outputs": [], "python": "return 1"})
    with pytest.raises(ValidationError):
        TemplateDraftInput.model_validate({**draft().model_dump(), "candidate": {"eval": "x"}})


def test_duplicate_evidence_and_samples_are_rejected() -> None:
    same = uuid4()
    with pytest.raises(ValidationError, match="DUPLICATE_EVIDENCE_ID"):
        draft(evidence=(evidence(evidence_id=same), evidence(evidence_id=same)))
    with pytest.raises(ValidationError, match="DUPLICATE_SAMPLE_ID"):
        draft(sample_frames=(sample(), sample()))


def test_persisted_draft_model_is_immutable_after_publication() -> None:
    persisted = TemplateDraft(
        **draft().model_dump(),
        draft_id=uuid4(),
        created_by=uuid4(),
        revision=1,
        status="DRAFT",
    )
    assert validate_draft_for_publish(persisted).template_id == "USR-SS010-TH"
    published = persisted.model_copy(update={"status": "PUBLISHED"})
    with pytest.raises(TemplateCatalogError, match="TEMPLATE_DRAFT_NOT_PUBLISHABLE"):
        validate_draft_for_publish(published)


def test_draft_payload_canonicalizes_valid_candidate_but_preserves_invalid_import() -> None:
    valid = draft()
    payload = draft_payload(valid)
    assert payload["candidate"]["outputs"][0]["channel_key"] == "soil_moisture_percent"
    incomplete = draft(candidate={"notes": "awaiting manual entry"})
    assert draft_payload(incomplete)["candidate"] == incomplete.candidate

    update = TemplateDraftUpdate(**valid.model_dump(), expected_revision=1)
    assert "expected_revision" not in draft_payload(update)
