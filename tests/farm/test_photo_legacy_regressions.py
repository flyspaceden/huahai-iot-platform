"""复用原照片断言，隔离fixture替代原有会seed canonical的database/clients。"""

from uuid import uuid4

import psycopg
import pytest
import test_farm_postgres as original
from fastapi.testclient import TestClient
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401 -- pytest fixture registration

PREFIX = "/api/iot/farm/v1"
CASES = [
    ("test_photo_content_versions_privacy_void_and_pdf_merge", ()),
    ("test_retracted_photo_cannot_be_accessed_through_active_attachment", ()),
    ("test_void_initial_stock_with_no_downstream_restores_empty_and_preserves_photo", ()),
    ("test_upload_ticket_expires_and_can_renew_same_asset", ()),
    ("test_photo_metadata_revision_enables_auto_archive_without_overwriting_original", ()),
    ("test_photo_is_retried_when_late_stock_supplies_missing_cycle", ()),
    ("test_photo_category_date_filters_and_company_photo_unit_options", ()),
    ("test_template_required_attachment_and_ai_fail_closed", ()),
    ("test_photo_coordinate_conversion_matches_both_directions_and_holds_uncertainty", ("WGS84", "GCJ02")),
    ("test_photo_coordinate_conversion_matches_both_directions_and_holds_uncertainty", ("GCJ02", "WGS84")),
]


@pytest.fixture
def isolated_original_clients(request, monkeypatch):
    ids, owner_path, _, clients, base, _, _ = request.getfixturevalue("isolated_scene")
    assert ids["org"] not in {"10000000-0000-4000-8000-000000000001", "ae0a9b35-28aa-4222-a16a-4f1a12d271e1"}
    profiles = {"admin": ids["user"], "farmer": str(uuid4()), "reviewer": str(uuid4())}
    with psycopg.connect(owner_path.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" or c.info.dbname.startswith("huahai_farm_audit_")
        for profile in ["farmer", "reviewer"]:
            c.execute(
                "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)",
                (profiles[profile], "原照片回归独立-" + profile),
            )
            c.execute(
                "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,'FARMER','ALL_COMPANY')",
                (ids["org"], profiles[profile]),
            )
        c.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (ids["org"], profiles["reviewer"], ids["user"]),
        )
    app = clients[0].app
    app.state.farm_service.local_profiles.update(profiles)
    mapped = {"admin": clients[0]}
    for profile in ["farmer", "reviewer"]:
        client = TestClient(app)
        login = client.post(PREFIX + "/auth/local-session", json={"profile": profile})
        assert login.status_code == 200, login.text
        client.headers["Authorization"] = "Bearer " + login.json()["data"]["access_token"]
        selected = client.post(PREFIX + "/auth/company-context", json={"organization_id": ids["org"]})
        assert selected.status_code == 200, selected.text
        client.headers["Authorization"] = "Bearer " + selected.json()["data"]["access_token"]
        mapped[profile] = client
    monkeypatch.setattr(original, "ORG_PATH", base)
    monkeypatch.setattr(
        original,
        "I",
        {
            "organization_id": ids["org"],
            "station_id": ids["a"],
            "group_id": ids["ga"],
            "unit_a_id": ids["ua"],
            "unit_b_id": ids["ub"],
            "species_id": ids["species"],
        },
    )
    monkeypatch.setattr(original, "LOCAL_PROFILES", profiles)
    return mapped


@pytest.mark.parametrize(
    "name,arguments", CASES, ids=[name + ("-" + "-".join(args) if args else "") for name, args in CASES]
)
def test_original_photo_paths_on_new_uuid_company(isolated_original_clients, name, arguments):
    getattr(original, name)(isolated_original_clients, *arguments)
