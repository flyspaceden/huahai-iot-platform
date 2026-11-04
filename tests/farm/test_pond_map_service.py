"""Pure contracts; authorization/RLS/lease durability require the separate guarded PG suite."""

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm import models as m
from huahai_iot_farm import pond_map_service as maps
from huahai_iot_farm.permissions import PERMISSION_CODES, route_permission
from huahai_iot_farm.pond_map_provider import PROCESSING_VERSION, PondMapExtraction, PondMapItem
from huahai_iot_farm.repository import FarmError


def candidate(code="001", **changes):
    return PondMapItem(
        **(
            {
                "code_text": code,
                "area_text": "3.5亩",
                "area_value": "3.5",
                "area_unit": "亩",
                "bbox": (0.1, 0.1, 0.4, 0.4),
                "readable": True,
                "source_text": "001 3.5亩",
                "uncertainties": (),
            }
            | changes
        )
    )


def extracted(*rows, uncertainties=()):
    return PondMapExtraction("SYNTHETIC", "fake-model", PROCESSING_VERSION, "a" * 64, rows, uncertainties)


@pytest.mark.parametrize(
    "value,expected", [(" 001 ", "001"), ("01A", "01A"), ("01a", "01a"), (None, None), ("01\n02", None)]
)
def test_code_is_text_and_only_outer_space_is_removed(value, expected):
    assert maps.normalized_code(value) == expected


@pytest.mark.parametrize("raw,expected", [
    (" 0034# ", "0034"), ("0034 #", "0034"), ("0034＃", "0034"),
    ("A-0034#", "A-0034"), ("1#2", "1#2"), ("0034", "0034"),
    ("#", None), ("0034##", None), (None, None),
])
def test_recognized_hash_is_number_marker_without_changing_authoritative_code_parser(raw, expected):
    assert maps.recognition_code(raw) == expected
    assert maps.normalized_code("0034#") == "0034#"


def test_marker_alias_duplicates_share_normalized_identity_but_keep_literal_ocr():
    rows = maps.extraction_items(extracted(candidate("0034#"), candidate("0034")))
    assert [row["code_text"] for row in rows] == ["0034#", "0034"]
    assert [row["normalized_code"] for row in rows] == ["0034", "0034"]
    assert all("DUPLICATE_CODE_IN_IMAGE" in row["reason_codes"] for row in rows)
    assert all("DUPLICATE_IMAGE_LOCATION" not in row["reason_codes"] for row in rows)


def test_extraction_preserves_nullable_raw_evidence_and_whole_batch_duplicates():
    result = maps.extraction_items(
        extracted(
            candidate(" 001 "),
            candidate("001"),
            candidate(None, area_text=None, area_value=None, area_unit=None),
        )
    )
    assert result[0]["code_text"] == " 001 "
    assert result[0]["normalized_code"] == "001"
    assert all("DUPLICATE_CODE_IN_IMAGE" in row["reason_codes"] for row in result[:2])
    assert result[2]["code_text"] is result[2]["area_text"] is result[2]["area_value"] is None
    assert "UNREADABLE_CODE" in result[2]["reason_codes"]
    assert "AREA_REQUIRES_CONFIRMATION" in result[2]["reason_codes"]
    assert not any(
        key in result[0] for key in ("station_id", "group_id", "latitude", "batch_id", "inventory")
    )


def test_global_uncertainty_never_becomes_clean_autoapply_candidate():
    result = maps.extraction_items(
        extracted(candidate(area_text="3.123亩", area_value="3.123"), uncertainties=("BLURRED",))
    )
    assert "BLURRED" in result[0]["reason_codes"]
    assert result[0]["area_value"] == "3.123"


def test_different_pond_codes_at_same_exact_image_box_require_review_without_losing_evidence():
    rows = maps.extraction_items(extracted(candidate("001"), candidate("002"), uncertainties=("GLOBAL",)))
    assert all("DUPLICATE_IMAGE_LOCATION" in row["reason_codes"] for row in rows)
    assert all("GLOBAL" in row["reason_codes"] for row in rows)
    assert [row["code_text"] for row in rows] == ["001", "002"]
    assert all(row["bbox"] == [0.1, 0.1, 0.4, 0.4] for row in rows)
    assert all(row["source_text"] == "001 3.5亩" for row in rows)


def test_same_normalized_code_does_not_invent_a_different_location_conflict():
    rows = maps.extraction_items(extracted(candidate(" 001 "), candidate("001"), candidate(None)))
    assert all("DUPLICATE_CODE_IN_IMAGE" in row["reason_codes"] for row in rows[:2])
    assert all("DUPLICATE_IMAGE_LOCATION" not in row["reason_codes"] for row in rows)


def test_distinct_and_unavailable_boxes_do_not_gain_duplicate_location_reason():
    rows = maps.extraction_items(extracted(candidate("001"), candidate("002", bbox=(0.2, 0.1, 0.4, 0.4)),
                                          candidate("003", bbox=None)))
    assert all("DUPLICATE_IMAGE_LOCATION" not in row["reason_codes"] for row in rows)
    assert "IMAGE_LOCATION_UNAVAILABLE" in rows[-1]["reason_codes"]


@pytest.mark.parametrize(
    "value,unit",
    [
        (None, None),
        ("0", "亩"),
        ("-1", "亩"),
        ("NaN", "亩"),
        ("Infinity", "亩"),
        ("0.0001", "亩"),
        ("1", None),
        ("1", "未知"),
    ],
)
def test_manual_area_cannot_silently_clear_round_or_guess(value, unit):
    with pytest.raises(FarmError) as error:
        maps.area(value, unit)
    assert error.value.code == "VALIDATION_FAILED"


def test_explicit_area_keeps_unit_without_implicit_conversion():
    assert maps.area("3.500", "亩") == (Decimal("3.500"), "亩")


@pytest.mark.parametrize(
    "purpose,size,mime,valid",
    [
        ("POND_MAP", 8 * 1024 * 1024, "image/png", True),
        ("POND_MAP", 8 * 1024 * 1024 + 1, "image/png", False),
        ("POND_MAP", 10, "application/pdf", False),
        ("PHOTO", 20_000_000, "image/jpeg", True),
        ("DOCUMENT", 20_000_000, "application/pdf", True),
    ],
)
def test_map_media_limit_does_not_change_existing_purposes(purpose, size, mime, valid):
    values = {"client_asset_id": uuid4(), "purpose": purpose, "byte_size": size, "content_type": mime}
    if valid:
        assert m.UploadTicket(**values).byte_size == size
    else:
        with pytest.raises(ValidationError):
            m.UploadTicket(**values)


def test_job_dto_does_not_leak_worker_capabilities_or_authentication_context():
    row = {
        key: None
        for key in (
            "job_id",
            "map_id",
            "state",
            "version",
            "created_at",
            "error_code",
            "apply_state",
            "provider_code",
            "model",
            "processing_version",
            "image_sha256",
            "attempt_started_at",
        )
    }
    row.update(
        lease_token="internal-only",
        auth_origin="IAM",
        admin_user_id="internal-admin",
        input_asset_id="internal-asset",
    )
    result = maps.job_view(row)
    assert not {"lease_token", "auth_origin", "admin_user_id", "input_asset_id"} & result.keys()
    assert result["attempt_started"] is False


@pytest.mark.parametrize("code,label", [
    ("POND_MAP_RESULT_INVALID", "识别输出未通过校验"),
    ("POND_MAP_PROVIDER_TIMEOUT", "识别超时"),
    ("POND_MAP_PROVIDER_RESULT_UNKNOWN", "未取得可用识别结果"),
])
def test_unknown_job_without_usable_result_does_not_claim_manual_candidates_exist(code, label):
    keys = ("job_id", "map_id", "version", "created_at", "apply_state", "provider_code", "model",
            "processing_version", "image_sha256", "attempt_started_at")
    row = {**dict.fromkeys(keys), "state": "UNKNOWN", "error_code": code}
    result = maps.job_view(row)
    assert result["status_label"] == label
    assert result["status_message"] == "原图已保存，本次没有可用结果。"
    assert "待核对" not in result["status_label"]
    assert result["state"] == "UNKNOWN" and result["error_code"] == code


def test_item_static_read_stays_separate_from_iot_scope_and_actual_write_actions(monkeypatch):
    row = {
        key: None
        for key in (
            "item_id",
            "job_id",
            "code_text",
            "area_text",
            "area_value",
            "area_unit",
            "bbox",
            "uncertainties",
            "source_text",
            "reason_codes",
            "version",
        )
    }
    row.update(state="NEEDS_REVIEW", map_id="map-b", matched_unit_id="pond-b",
               code_text="001#", normalized_code="001")
    existing = {
        "unit_id": "pond-b",
        "code": "001",
        "area_value": Decimal("3"),
        "area_unit": "亩",
        "version": 4,
        "unit_type": "POND",
        "quantity": "must-not-leak",
    }
    monkeypatch.setattr(maps, "matched_unit", lambda tx, item: existing)
    monkeypatch.setattr(maps, "document", lambda tx, identifier: {"station_id": "base-b"})

    def denied(*args):
        raise FarmError("RESOURCE_NOT_FOUND", "范围不可访问", 404)

    tx = SimpleNamespace(
        org="org",
        one=lambda *args: None,
        iam_stations=["base-a"],
        permissions=lambda: {"pond_maps.resolve", "production.read"},
        resource=denied,
    )
    result = maps.item_view(tx, row)
    assert result["normalized_code"] == "001" and result["code_text"] == "001#"
    assert result["matched_unit"]["code"] == "001"
    assert "quantity" not in result["matched_unit"] and "unit_type" not in result["matched_unit"]
    assert result["can_open_unit"] is False and result["allowed_actions"] == []
    tx.iam_stations = None
    tx.pond_map_company_write_allowed = False
    assert maps.item_view(tx, row)["allowed_actions"] == []
    tx.pond_map_company_write_allowed = True
    assert set(maps.item_view(tx, row)["allowed_actions"]) == {"KEEP_EXISTING", "IGNORE"}
    tx.resource = lambda *args: {"unit_id": "pond-b"}
    assert maps.item_view(tx, row)["can_open_unit"] is True
    tx.permissions = lambda: {"pond_maps.resolve"}
    assert maps.item_view(tx, row)["can_open_unit"] is False
    tx.permissions = lambda: {"pond_maps.resolve", "production.read"}

    def database_error(*args):
        raise RuntimeError("database failure must propagate")

    tx.resource = database_error
    with pytest.raises(RuntimeError, match="must propagate"):
        maps.item_view(tx, row)


def test_real_route_without_provider_is_503_not_a_synthetic_success(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from huahai_iot_farm.api import install_farm_routes
    from huahai_iot_farm.service import FarmService

    organization, actor, map_id = [str(uuid4()) for _ in range(3)]

    class ContractTx:
        def __init__(self):
            self.actor = actor
            self.org = organization

        def membership(self):
            return {"status": "ACTIVE"}

        def require(self, code):
            assert code == "pond_maps.analyze"

        def one(self, query, params=()):
            if "FROM farm.company_memberships" in query and query.endswith("FOR SHARE"):
                assert tuple(map(str, params)) == (organization, actor)
                return {"ok": 1}
            if "pond_map_member()" in query:
                return {"allowed": True}
            if "current_setting" in query:
                return {"id": None}
            if "pond_map_documents" in query:
                return {"map_id": map_id, "station_id": "base", "version": 1}
            if "iot.stations" in query:
                return {"station_id": "base", "name": "synthetic base"}
            raise AssertionError("unexpected SQL in unconfigured route")

        def command(self, *args):
            return args[2]()

    class Repository:
        def authenticate(self, bearer):
            return {"user_id": actor, "organization_id": organization, "scope_kind": "COMPANY"}

        def run(self, user, org, callback, **kwargs):
            return callback(ContractTx())

    app = FastAPI()
    install_farm_routes(app, service=FarmService(Repository(), private_storage_root=tmp_path))
    response = TestClient(app).post(
        f"/api/iot/farm/v1/organizations/{organization}/pond-maps/{map_id}/analysis-jobs",
        headers={"Authorization": "Bearer synthetic-contract-only"},
        json={"client_command_id": str(uuid4()), "expected_version": 1},
    )
    assert response.status_code == 503
    assert response.json()["error"]["reason_code"] == "POND_MAP_PROVIDER_NOT_CONFIGURED"


@pytest.mark.parametrize("code,version", [(None, 1), ("", 1), (" \n ", 1), ("001", None)])
def test_code_correction_requires_explicit_text_and_observed_unit_version(code, version):
    with pytest.raises(ValidationError):
        maps.Resolve(
            client_command_id=uuid4(),
            expected_version=2,
            decision="CORRECT_CODE",
            code=code,
            expected_unit_version=version,
            reason="纠正识别编号",
        )
    assert "pond_maps.correct_code" in PERMISSION_CODES
    assert route_permission("/organizations/company/pond-map-items/item/resolve", "POST") is None


@pytest.mark.parametrize(
    "state", ["AUTO_CREATED", "CREATED", "MATCHED", "CORRECTED", "KEPT_EXISTING", "NEEDS_REVIEW"]
)
def test_code_only_action_uses_persisted_match_and_latest_real_decision(monkeypatch, state):
    row = {
        key: None
        for key in (
            "item_id",
            "job_id",
            "code_text",
            "area_text",
            "area_value",
            "area_unit",
            "bbox",
            "uncertainties",
            "source_text",
            "reason_codes",
            "version",
        )
    }
    row.update(state=state, map_id="map", matched_unit_id="stable-unit")
    if state == "NEEDS_REVIEW":
        row["reason_codes"] = ["AREA_CONFLICT"]
    unit = {
        "unit_id": "stable-unit",
        "code": "002",
        "area_value": Decimal("3.5"),
        "area_unit": "亩",
        "version": 2,
        "unit_type": "POND",
    }
    monkeypatch.setattr(maps, "matched_unit", lambda tx, item: unit)
    monkeypatch.setattr(maps, "document", lambda *args: {"station_id": "base"})
    monkeypatch.setattr(maps, "_can_update", lambda *args: True)
    monkeypatch.setattr(maps, "groups", lambda *args: [])
    tx = SimpleNamespace(
        org="org",
        permissions=lambda: (
            {"pond_maps.correct_code", "structure.unit.update"}
            | ({"pond_maps.resolve"} if state == "NEEDS_REVIEW" else set())
        ),
        one=lambda sql, params: (
            {"decision": "CORRECT_CODE"}
            if state in maps.DECISIONS.values() or state == "NEEDS_REVIEW"
            else None
        ),
    )
    view = maps.item_view(tx, row)
    if state == "NEEDS_REVIEW":
        assert view["state"] == "NEEDS_REVIEW" and view["reason_codes"] == ["AREA_CONFLICT"]
        assert set(view["allowed_actions"]) == {"KEEP_EXISTING", "IGNORE", "CORRECT_AREA", "CORRECT_CODE"}
    else:
        assert view["allowed_actions"] == ["CORRECT_CODE"]
    assert view["matched_unit"]["unit_id"] == "stable-unit" and view["can_open_unit"] is False
    assert view["resolved_decision"] == (
        "CORRECT_CODE" if state in maps.DECISIONS.values() or state == "NEEDS_REVIEW" else None
    )
    row["matched_unit_id"] = None  # A same-code lookup is not identity proof for correction.
    assert "CORRECT_CODE" not in maps.item_view(tx, row)["allowed_actions"]
    row.update(matched_unit_id="stable-unit", state="IGNORED")
    assert maps.item_view(tx, row)["allowed_actions"] == []
