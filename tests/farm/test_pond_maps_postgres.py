"""Real ASGI/RLS/worker tests, exclusively inside the parent's disposable audit database.

The guard runs before invoking the old scene's optional daily-database fallback.
Providers/images/IAM principals are synthetic; no external provider or WeChat call.
"""

import hashlib
import io
import os
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from psycopg.conninfo import conninfo_to_dict
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401
from test_stock_summary_rehearsal_postgres import rehearsal_dsns

from huahai_iot_farm.api import PREFIX, install_farm_routes
from huahai_iot_farm.pond_map_provider import (
    PROCESSING_VERSION,
    PondMapExtraction,
    PondMapItem,
    PondMapProviderError,
)
from huahai_iot_farm.pond_map_worker import run_once
from huahai_iot_farm.repository import PostgresFarmRepository
from huahai_iot_farm.service import FarmService


def guarded_connections():
    names = ["HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE"]
    if not any(os.environ.get(name) for name in names):
        pytest.skip("仅在显式指定的临时审计库运行")
    assert all(os.environ.get(name) for name in names)
    for name in names:
        info = Path(os.environ[name]).lstat()
        assert stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077
    assert not os.environ.get("PGSERVICE") and os.environ.get("PGHOSTADDR") in {None, "127.0.0.1"}
    owner_dsn, runtime_dsn = rehearsal_dsns()
    for value in [owner_dsn, runtime_dsn]:
        settings = conninfo_to_dict(value)
        assert not settings.get("service") and settings.get("hostaddr") in {None, "127.0.0.1"}

    def owner():
        return psycopg.connect(owner_dsn, hostaddr="127.0.0.1")

    def runtime():
        return psycopg.connect(runtime_dsn, hostaddr="127.0.0.1")

    return owner, runtime


def cmd(**values):
    return {"client_command_id": str(uuid4()), **values}


def data(response, status=200):
    assert response.status_code == status, response.text
    return response.json()["data"]


def confirm_new_pond(s, item, group, http=None):
    """Explicit user confirmation through the real route, never a fixture insert."""
    result = data((http or s.admin).post(
        s.base + "/pond-map-items/" + item["item_id"] + "/resolve",
        json=cmd(expected_version=item["version"], decision="CREATE", group_id=group,
                 code=item["normalized_code"], area_value=item["area_value"], area_unit=item["area_unit"],
                 reason="synthetic user checked the pond code and area"),
    ))
    assert result["item"]["state"] == "CREATED"
    return result["item"]


class SyntheticProvider:
    provider_code = "SYNTHETIC_POND_ONLY"
    model = "synthetic-map-model"
    cache_profile = "synthetic-map-profile-v1"
    processing_version = PROCESSING_VERSION

    def __init__(self):
        self.calls, self.hook, self.unknown = 0, None, False
        self.lock = threading.Lock()
        self.values = [("001", "3.5")]

    def extract(self, *, content, content_type, sha256, on_attempt_started):
        on_attempt_started()
        with self.lock:
            self.calls += 1
        if self.hook:
            self.hook()
        if self.unknown:
            raise PondMapProviderError("POND_MAP_PROVIDER_RESULT_UNKNOWN", attempt_started=True)
        rows = tuple(
            PondMapItem(
                code_text=code,
                area_text=f"{area}亩",
                area_value=area,
                area_unit="亩",
                bbox=(0.1, 0.1, 0.4, 0.4),
                readable=True,
                source_text=f"{code} {area}亩",
                uncertainties=(),
            )
            for code, area in self.values
        )
        return PondMapExtraction(self.provider_code, self.model, PROCESSING_VERSION, sha256, rows, ())


@pytest.fixture
def maps_scene(request, tmp_path):
    owner, runtime = guarded_connections()  # MUST precede the legacy scene's fallback.
    ids = request.getfixturevalue("isolated_scene")[0]
    with runtime() as connection:
        assert connection.execute(
            "SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
        ).fetchone() == (False, False)
        assert connection.execute("SELECT to_regclass('farm.pond_map_documents')").fetchone()[0]
    provider = SyntheticProvider()
    service = FarmService(
        PostgresFarmRepository(runtime),
        private_storage_root=tmp_path / "maps",
        local_test_mode=True,
        local_profiles={"admin": ids["user"], "peer": ids["peer"]},
        pond_map_provider=provider,
    )
    app = FastAPI()
    install_farm_routes(app, service=service)
    base = PREFIX + "/organizations/" + ids["org"]

    def client(profile="admin", organization=None):
        result = TestClient(app)
        login = data(result.post(PREFIX + "/auth/local-session", json={"profile": profile}))
        result.headers["Authorization"] = "Bearer " + login["access_token"]
        context = data(
            result.post(
                PREFIX + "/auth/company-context", json={"organization_id": organization or ids["org"]}
            )
        )
        result.headers["Authorization"] = "Bearer " + context["access_token"]
        return result

    admin, peer = client(), client("peer")
    counter = 0

    def upload(http=admin, station=None, group=None, purpose="POND_MAP", organization=None):
        nonlocal counter
        counter += 1
        output = io.BytesIO()
        Image.new("RGB", (4, 4), (counter % 256, 37, 91)).save(output, format="PNG")
        raw = output.getvalue()
        sha = hashlib.sha256(raw).hexdigest()
        selected_base = PREFIX + "/organizations/" + (organization or ids["org"])
        ticket = data(
            http.post(
                selected_base + "/media/upload-tickets",
                json={
                    "client_asset_id": str(uuid4()),
                    "content_type": "image/png",
                    "byte_size": len(raw),
                    "sha256": sha,
                    "purpose": purpose,
                },
            ),
            201,
        )
        assert (
            http.put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/png"}).status_code
            == 200
        )
        data(http.post(selected_base + "/media/" + ticket["asset_id"] + "/complete", json=cmd(sha256=sha)))
        if purpose != "POND_MAP":
            return ticket["asset_id"], sha
        return data(
            http.post(
                selected_base + "/pond-maps",
                json=cmd(station_id=station or ids["a"], asset_id=ticket["asset_id"], default_group_id=group),
            ),
            201,
        )

    def analyze(source, http=admin):
        return data(
            http.post(
                base + "/pond-maps/" + source["map_id"] + "/analysis-jobs", json=cmd(expected_version=1)
            ),
            201,
        )

    def job(identifier, http=admin):
        return data(http.get(base + "/pond-map-jobs/" + identifier))

    def grant(user, code, allowed):
        with owner() as connection:
            connection.execute(
                """INSERT INTO farm.member_permission_overrides(organization_id,
                membership_id,permission_code,allowed,updated_by) 
                """
                """SELECT %s,membership_id,%s,%s,%s FROM farm.company_memberships WHERE
                organization_id=%s AND user_id=%s 
                """
                "ON CONFLICT(membership_id,permission_code) DO UPDATE SET allowed=EXCLUDED.allowed",
                (ids["org"], code, allowed, ids["user"], ids["org"], user),
            )

    def count(table, where="", params=()):
        allowed = {
            "production_units",
            "unit_area_revisions",
            "unit_cycles",
            "photo_records",
            "pond_map_jobs",
            "member_scopes",
            "management_groups",
        }
        assert table in allowed
        with owner() as connection:
            return connection.execute(
                f"SELECT count(*) FROM farm.{table} WHERE organization_id=%s " + where, (ids["org"], *params)
            ).fetchone()[0]

    return SimpleNamespace(
        ids=ids,
        owner=owner,
        runtime=runtime,
        provider=provider,
        service=service,
        app=app,
        base=base,
        admin=admin,
        peer=peer,
        client=client,
        upload=upload,
        analyze=analyze,
        job=job,
        grant=grant,
        count=count,
    )


def test_map_only_default_none_company_read_and_no_ordinary_asset_escalation(maps_scene):
    s = maps_scene
    s.service.pond_map_provider = None
    source = s.upload()
    s.grant(s.ids["peer"], "photos.read", False)
    view = data(s.peer.get(s.base + "/pond-maps/" + source["map_id"]))
    assert view["map"]["map_id"] == source["map_id"] and view["items"] == []
    signed = data(
        s.peer.post(s.base + "/media/" + source["asset_id"] + "/access-url", json={"purpose": "VIEW"})
    )
    assert s.peer.get(signed["url"], headers=signed["headers"]).status_code == 200
    response = s.admin.post(
        s.base + "/pond-maps/" + source["map_id"] + "/analysis-jobs", json=cmd(expected_version=1)
    )
    assert (
        response.status_code == 503
        and response.json()["error"]["reason_code"] == "POND_MAP_PROVIDER_NOT_CONFIGURED"
    )
    assert s.count("pond_map_jobs") == 0
    asset, sha = s.upload(purpose="PHOTO")
    assert (
        s.peer.post(s.base + "/media/" + asset + "/access-url", json={"purpose": "VIEW"}).status_code == 403
    )
    assert (
        s.admin.post(s.base + "/pond-maps", json=cmd(station_id=s.ids["a"], asset_id=asset)).status_code
        == 422
    )
    with s.owner() as connection, pytest.raises(psycopg.Error, match="POND_MAP_INPUT_INVALID"):
        connection.execute(
            """INSERT INTO farm.pond_map_documents(organization_id,station_id,asset_id,
            title,image_sha256,created_by) VALUES(%s,%s,%s,'invalid attachment',%s,
            %s)
            """,
            (s.ids["org"], s.ids["a"], asset, sha, s.ids["user"]),
        )


def test_clear_codes_need_user_confirmation_then_preserve_base_uniqueness_and_no_production(maps_scene):
    s = maps_scene
    before = {name: s.count(name) for name in ["management_groups", "unit_cycles", "photo_records"]}
    for index, (base, group) in enumerate([("a", "ga"), ("b", "gb")]):
        source = s.upload(station=s.ids[base], group=s.ids[group])
        job = s.analyze(source)
        assert run_once(s.service, job_id=job["job_id"]) is True
        item = s.job(job["job_id"])["items"][0]
        assert item["state"] == "NEEDS_REVIEW" and "USER_CONFIRMATION_REQUIRED" in item["reason_codes"]
        assert item["matched_unit"] is None and s.count("production_units", "AND code='001'") == index
        created = confirm_new_pond(s, item, s.ids[group])
        assert created["code_text"] == "001" and created["matched_unit"]["code"] == "001"
    assert s.count("production_units", "AND code='001'") == 2
    source = s.upload()
    s.provider.values = [("007", "3.5")]
    job = s.analyze(source)
    run_once(s.service, job_id=job["job_id"])
    assert s.job(job["job_id"])["items"][0]["reason_codes"] == ["USER_CONFIRMATION_REQUIRED"]
    source = s.upload(group=s.ids["ga"])
    s.provider.values = [("009", "3.5"), ("009", "3.5")]
    job = s.analyze(source)
    run_once(s.service, job_id=job["job_id"])
    assert all("DUPLICATE_CODE_IN_IMAGE" in item["reason_codes"] for item in s.job(job["job_id"])["items"])
    assert s.count("production_units", "AND code IN ('007','009')") == 0
    assert {name: s.count(name) for name in before} == before


def test_static_a_b_read_can_open_scope_production_deny_and_company_rls(maps_scene):
    s = maps_scene
    views = []
    for base, group in [("a", "ga"), ("b", "gb")]:
        source = s.upload(station=s.ids[base], group=s.ids[group])
        job = s.analyze(source)
        run_once(s.service, job_id=job["job_id"])
        item = confirm_new_pond(s, s.job(job["job_id"])["items"][0], s.ids[group])
        views.append((source, item))
    a = views[0][1]["matched_unit"]["unit_id"]
    b = views[1][1]["matched_unit"]["unit_id"]
    with s.owner() as connection:
        connection.execute(
            """INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,
            granted_by) SELECT %s,membership_id,%s,%s FROM farm.company_memberships
            WHERE organization_id=%s AND user_id=%s
            """,
            (s.ids["org"], a, s.ids["user"], s.ids["org"], s.ids["peer"]),
        )
    item_a = data(s.peer.get(s.base + "/pond-maps/" + views[0][0]["map_id"]))["items"][0]
    item_b = data(s.peer.get(s.base + "/pond-maps/" + views[1][0]["map_id"]))["items"][0]
    assert item_a["can_open_unit"] is True and item_b["can_open_unit"] is False
    assert item_b["matched_unit"]["code"] == "001" and "quantity" not in str(item_b.keys())
    assert (
        item_b["allowed_actions"] == []
        and s.peer.get(s.base + "/units/" + b + "/workspace").status_code == 404
    )
    s.grant(s.ids["peer"], "production.read", False)
    assert (
        data(s.peer.get(s.base + "/pond-maps/" + views[0][0]["map_id"]))["items"][0]["can_open_unit"] is False
    )
    assert s.peer.get(s.base + "/units/" + a + "/workspace").status_code == 403
    foreign = str(uuid4())
    foreign_base = str(uuid4())
    with s.owner() as connection:
        connection.execute(
            """INSERT INTO iot.organizations(organization_id,name,status) VALUES(%s,
            'foreign synthetic map company','INACTIVE')
            """,
            (foreign,),
        )
        connection.execute(
            "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (foreign,)
        )
        connection.execute(
            """INSERT INTO iot.stations(station_id,organization_id,station_code,name,
            station_type,status) VALUES(%s,%s,%s,'foreign synthetic base',
            'AQUACULTURE','INACTIVE')
            """,
            (foreign_base, foreign, "MAP-F-" + uuid4().hex[:12]),
        )
        connection.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (foreign_base,))
        connection.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,
            scope_mode) VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY')
            """,
            (foreign, s.ids["user"]),
        )
    foreign_owner = s.client(organization=foreign)
    foreign_map = s.upload(http=foreign_owner, station=foreign_base, organization=foreign)
    assert (
        s.service.repository.run(
            s.ids["peer"], foreign, lambda tx: tx.all("SELECT map_id FROM farm.pond_map_documents")
        )
        == []
    )
    assert s.peer.get(s.base + "/pond-maps/" + foreign_map["map_id"]).status_code == 404
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.company_memberships SET status='SUSPENDED' WHERE organization_id=%s AND user_id=%s",
            (s.ids["org"], s.ids["peer"]),
        )
    assert (
        s.service.repository.run(
            s.ids["peer"], s.ids["org"], lambda tx: tx.all("SELECT map_id FROM farm.pond_map_documents")
        )
        == []
    )


def test_area_conflict_preserves_old_then_explicit_cas_history_and_keep_without_unit_write(maps_scene):
    s = maps_scene
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.production_units SET code='001',area_value=2,area_unit='亩' WHERE unit_id=%s",
            (s.ids["ua"],),
        )
    jobs = []
    for _ in range(2):
        source = s.upload(group=s.ids["ga"])
        job = s.analyze(source)
        run_once(s.service, job_id=job["job_id"])
        jobs.append(s.job(job["job_id"]))
    first, second = [job["items"][0] for job in jobs]
    assert first["state"] == "NEEDS_REVIEW" and "AREA_CONFLICT" in first["reason_codes"]
    assert str(first["matched_unit"]["area_value"]) == "2.000" and s.count("unit_area_revisions") == 0
    invalid = cmd(
        expected_version=second["version"],
        decision="CORRECT_AREA",
        expected_unit_version=1,
        reason="missing area must not clear",
    )
    assert (
        s.admin.post(s.base + "/pond-map-items/" + second["item_id"] + "/resolve", json=invalid).status_code
        == 422
    )
    correction = cmd(
        expected_version=second["version"],
        decision="CORRECT_AREA",
        expected_unit_version=1,
        area_value="3.5",
        area_unit="亩",
        reason="synthetic explicit area confirmation",
    )
    url = s.base + "/pond-map-items/" + second["item_id"] + "/resolve"
    assert data(s.admin.post(url, json=correction))["item"]["state"] == "CORRECTED"
    assert (
        data(s.admin.post(url, json=correction))["replayed"] is True and s.count("unit_area_revisions") == 1
    )
    s.grant(s.ids["peer"], "pond_maps.resolve", True)
    peer_item = data(s.peer.get(s.base + "/pond-map-jobs/" + jobs[0]["job_id"]))["items"][0]
    assert set(peer_item["allowed_actions"]) == {"KEEP_EXISTING", "IGNORE"}
    keep = cmd(
        expected_version=first["version"],
        decision="KEEP_EXISTING",
        expected_unit_version=1,
        reason="keep current archive",
    )
    keep_url = s.base + "/pond-map-items/" + first["item_id"] + "/resolve"
    assert s.peer.post(keep_url, json=keep).status_code == 409
    keep = cmd(
        **(
            {key: value for key, value in keep.items() if key != "client_command_id"}
            | {"expected_unit_version": 2}
        )
    )
    assert data(s.peer.post(keep_url, json=keep))["item"]["state"] == "KEPT_EXISTING"
    assert s.count("unit_area_revisions") == 1
    s.grant(s.ids["user"], "structure.unit.update", False)
    assert s.admin.post(url, json=correction).status_code == 403
    with s.owner() as connection:
        assert connection.execute(
            """SELECT old_area_value,new_area_value,previous_unit_version,unit_version
            FROM farm.unit_area_revisions WHERE organization_id=%s
            """,
            (s.ids["org"],),
        ).fetchone() == (Decimal(2), Decimal("3.5"), 1, 2)
        with pytest.raises(psycopg.Error, match="history"):
            connection.execute(
                "UPDATE farm.unit_area_revisions SET reason='rewrite' WHERE organization_id=%s",
                (s.ids["org"],),
            )


def test_single_unit_scope_is_not_parent_create_authority_and_nonpond_code_is_conflict(maps_scene):
    s = maps_scene
    for permission in ["pond_maps.upload", "pond_maps.analyze", "pond_maps.resolve", "structure.unit.create"]:
        s.grant(s.ids["peer"], permission, True)
    with s.owner() as connection:
        connection.execute(
            """INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,
            granted_by) SELECT %s,membership_id,%s,%s FROM farm.company_memberships
            WHERE organization_id=%s AND user_id=%s
            """,
            (s.ids["org"], s.ids["ua"], s.ids["user"], s.ids["org"], s.ids["peer"]),
        )
    source = s.upload(http=s.peer)
    job = s.analyze(source, http=s.peer)
    run_once(s.service, job_id=job["job_id"])
    item = s.job(job["job_id"], http=s.peer)["items"][0]
    assert "CREATE" not in item["allowed_actions"]
    response = s.peer.post(
        s.base + "/pond-map-items/" + item["item_id"] + "/resolve",
        json=cmd(
            expected_version=item["version"],
            decision="CREATE",
            group_id=s.ids["ga"],
            code="001",
            area_value="3.5",
            area_unit="亩",
            reason="must not infer parent grant",
        ),
    )
    assert response.status_code == 404 and s.count("production_units", "AND code='001'") == 0
    with s.owner() as connection:
        connection.execute(
            """UPDATE farm.production_units SET code='001',unit_type='COOP',
            area_value=3.5,area_unit='亩' WHERE unit_id=%s
            """,
            (s.ids["ua"],),
        )
    source = s.upload(group=s.ids["ga"])
    job = s.analyze(source)
    run_once(s.service, job_id=job["job_id"])
    item = s.job(job["job_id"])["items"][0]
    assert item["state"] == "NEEDS_REVIEW" and "STRUCTURE_TYPE_CONFLICT" in item["reason_codes"]
    assert "CORRECT_AREA" not in item["allowed_actions"] and s.count("unit_area_revisions") == 0


def test_started_unknown_is_not_rebilled_even_with_new_command(maps_scene):
    s = maps_scene
    s.provider.unknown = True
    source = s.upload(group=s.ids["ga"])
    body = cmd(expected_version=1)
    path = s.base + "/pond-maps/" + source["map_id"] + "/analysis-jobs"
    job = data(s.admin.post(path, json=body), 201)
    run_once(s.service, job_id=job["job_id"])
    view = s.job(job["job_id"])
    assert view["state"] == "UNKNOWN" and view["attempt_started"] is True and s.provider.calls == 1
    assert not {"lease_token", "admin_user_id", "auth_origin", "result_json"} & view.keys()
    assert data(s.admin.post(path, json=body), 201)["replayed"] is True
    assert s.admin.post(path, json=cmd(expected_version=1)).status_code == 409
    assert run_once(s.service, job_id=job["job_id"]) is False and s.provider.calls == 1


def test_durable_marker_lease_cas_and_unconfigured_claim_filter(maps_scene):
    s = maps_scene
    source = s.upload(group=s.ids["ga"])
    job = s.analyze(source)

    def claim(allowed):
        return s.service.repository.run(
            None,
            None,
            lambda tx: tx.one("SELECT farm.pond_map_claim(%s,%s) AS value", (allowed, job["job_id"]))[
                "value"
            ],
        )

    assert claim(False) is None
    first = claim(True)
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.pond_map_jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE job_id=%s",
            (job["job_id"],),
        )
    assert claim(False) is None
    second = claim(True)
    assert first["lease_token"] != second["lease_token"]

    def mark(token):
        return s.service.repository.run(
            None,
            None,
            lambda tx: tx.one(
                "SELECT farm.pond_map_transition(%s,%s,'STARTED') AS value", (job["job_id"], token)
            )["value"],
        )

    with pytest.raises(psycopg.Error, match="POND_MAP_LEASE_CONFLICT"):
        mark(first["lease_token"])
    marked = mark(second["lease_token"])
    assert marked["attempt_started_at"] is not None
    with pytest.raises(psycopg.Error, match="POND_MAP_LEASE_CONFLICT"):
        mark(second["lease_token"])
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.pond_map_jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE job_id=%s",
            (job["job_id"],),
        )
    assert claim(False) is None and s.job(job["job_id"])["state"] == "UNKNOWN" and s.provider.calls == 0


def test_saved_paid_result_resumes_apply_without_provider_or_second_outbound(maps_scene, monkeypatch):
    from huahai_iot_farm import pond_map_worker

    s = maps_scene
    source = s.upload(group=s.ids["ga"])
    job = s.analyze(source)
    original = pond_map_worker._apply_saved

    def crash(*args):
        raise RuntimeError("synthetic process loss after durable extraction")

    monkeypatch.setattr(pond_map_worker, "_apply_saved", crash)
    with pytest.raises(RuntimeError, match="synthetic process loss"):
        run_once(s.service, job_id=job["job_id"])
    assert s.provider.calls == 1 and s.count("production_units", "AND code='001'") == 0
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.pond_map_jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE job_id=%s",
            (job["job_id"],),
        )
    monkeypatch.setattr(pond_map_worker, "_apply_saved", original)
    s.service.pond_map_provider = None
    assert run_once(s.service, job_id=job["job_id"]) is True
    assert s.provider.calls == 1 and s.count("production_units", "AND code='001'") == 0
    item = s.job(job["job_id"])["items"][0]
    assert item["state"] == "NEEDS_REVIEW" and "USER_CONFIRMATION_REQUIRED" in item["reason_codes"]
    confirm_new_pond(s, item, s.ids["ga"])
    assert s.provider.calls == 1 and s.count("production_units", "AND code='001'") == 1


def test_mid_call_permission_loss_keeps_paid_extraction_but_never_autoapplies(maps_scene):
    s = maps_scene
    source = s.upload(group=s.ids["ga"])
    job = s.analyze(source)
    s.provider.hook = lambda: s.grant(s.ids["user"], "pond_maps.analyze", False)
    run_once(s.service, job_id=job["job_id"])
    view = s.job(job["job_id"])
    assert view["state"] == "HELD_PERMISSION" and len(view["items"]) == 1 and s.provider.calls == 1
    assert s.count("production_units", "AND code='001'") == 0
    item = view["items"][0]
    resolved = data(
        s.admin.post(
            s.base + "/pond-map-items/" + item["item_id"] + "/resolve",
            json=cmd(
                expected_version=item["version"],
                decision="CREATE",
                group_id=s.ids["ga"],
                code="001",
                area_value="3.5",
                area_unit="亩",
                reason="separately authorized manual review",
            ),
        )
    )
    assert resolved["item"]["state"] == "CREATED" and s.provider.calls == 1


def test_concurrent_same_base_code_never_overwrites_or_creates_twice(maps_scene):
    s = maps_scene
    jobs = [s.analyze(s.upload(group=s.ids["ga"])) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(pool.map(lambda job: run_once(s.service, job_id=job["job_id"]), jobs))
    items = [s.job(job["job_id"])["items"][0] for job in jobs]
    assert {item["state"] for item in items} == {"NEEDS_REVIEW"} and s.provider.calls == 2
    assert all("USER_CONFIRMATION_REQUIRED" in item["reason_codes"] for item in items)
    assert s.count("production_units", "AND code='001'") == s.count("unit_area_revisions") == 0

    def confirm(item):
        with s.client() as http:
            return item, http.post(s.base + "/pond-map-items/" + item["item_id"] + "/resolve", json=cmd(
                expected_version=item["version"], decision="CREATE", group_id=s.ids["ga"],
                code="001", area_value="3.5", area_unit="亩", reason="explicit concurrent user confirmation"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(confirm, items))
    assert sorted(response.status_code for _, response in responses) == [200, 409]
    assert s.count("production_units", "AND code='001'") == 1 and s.count("unit_area_revisions") == 1
    loser = next(item for item, response in responses if response.status_code == 409)
    loser_job = next(job for job in jobs if s.job(job["job_id"])["items"][0]["item_id"] == loser["item_id"])
    fresh = s.job(loser_job["job_id"])["items"][0]
    assert fresh["state"] == "NEEDS_REVIEW" and fresh["matched_unit"]["code"] == "001"
    kept = data(s.admin.post(s.base + "/pond-map-items/" + fresh["item_id"] + "/resolve", json=cmd(
        expected_version=fresh["version"], decision="KEEP_EXISTING", expected_unit_version=1,
        reason="user confirms the already existing pond instead of merging or duplicating")))
    assert kept["item"]["state"] == "KEPT_EXISTING" and s.provider.calls == 2
    assert s.count("production_units", "AND code='001'") == s.count("unit_area_revisions") == 1


def iam_client(s, role="VIEWER", company=True, stations=("a",)):
    admin_id, user_id = str(uuid4()), str(uuid4())
    with s.owner() as connection:
        connection.execute(
            """INSERT INTO iam.admin_users(user_id,login_name,display_name,
            password_hash,status,mfa_status) VALUES(%s,%s,'synthetic map IAM',
            '$argon2id$synthetic-only','ACTIVE','NOT_ENROLLED')
            """,
            (admin_id, "map-" + admin_id),
        )
        connection.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code=%s",
            (admin_id, role),
        )
        if company:
            connection.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                (admin_id, s.ids["org"]),
            )
        for station in stations:
            connection.execute(
                "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
                (admin_id, s.ids[station]),
            )
        connection.execute(
            """INSERT INTO farm.business_users(user_id,display_name,
            linked_admin_user_id) VALUES(%s,'synthetic separate IAM actor',%s)
            """,
            (user_id, admin_id),
        )
        connection.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,
            scope_mode) VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY')
            """,
            (s.ids["org"], user_id),
        )
    s.service.iam_authenticator = lambda request, write: {
        "admin_user_id": admin_id,
        "admin_session_id": str(uuid4()),
        "platform_super_admin": False,
        "organization_ids": None,
        "station_ids": None,
    }
    s.service.local_profiles["linked-business"] = user_id
    return TestClient(s.app), admin_id, user_id


def expire_scope(s, table, user_id):
    assert table in {"user_roles", "user_organization_scopes", "user_station_scopes"}
    with s.owner() as connection:
        connection.execute(
            f"""UPDATE iam.{table} SET valid_until=clock_timestamp()+interval
            '200 milliseconds' WHERE user_id=%s AND valid_until IS NULL
            """,
            (user_id,),
        )
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        with s.owner() as connection:
            if connection.execute(
                f"SELECT bool_and(valid_until<=clock_timestamp()) FROM iam.{table} WHERE user_id=%s",
                (user_id,),
            ).fetchone()[0]:
                return
        time.sleep(0.02)
    raise AssertionError("synthetic scope failed to expire within bounded wait")


@pytest.mark.parametrize(
    "removed", ["user_roles", "user_organization_scopes", "user_station_scopes", "surface"]
)
def test_iam_worker_rechecks_current_role_company_station_and_surface(maps_scene, removed):
    s = maps_scene
    http, admin_id, _ = iam_client(s)
    source = s.upload(http=http, group=s.ids["ga"])
    job = s.analyze(source, http=http)
    if removed == "surface":
        with s.owner() as connection:
            connection.execute(
                """INSERT INTO iam.function_permission_sets(user_id,organization_id,
                surface_mode,updated_by) VALUES(%s,%s,'SCREEN_ONLY',%s)
                """,
                (admin_id, s.ids["org"], admin_id),
            )
    else:
        expire_scope(s, removed, admin_id)
    run_once(s.service, job_id=job["job_id"])
    assert s.job(job["job_id"])["state"] == "FAILED_BEFORE_ATTEMPT" and s.provider.calls == 0
    assert s.count("production_units", "AND code='001'") == 0


def test_business_origin_does_not_inherit_linked_iam_scope_or_persisted_privileges(maps_scene):
    s = maps_scene
    http, admin_id, user_id = iam_client(s)
    source = s.upload(http=http, group=s.ids["ga"])
    expire_scope(s, "user_organization_scopes", admin_id)
    business = s.client("linked-business")
    job = s.analyze(source, http=business)
    run_once(s.service, job_id=job["job_id"])
    item = s.job(job["job_id"])["items"][0]
    assert item["state"] == "NEEDS_REVIEW" and "USER_CONFIRMATION_REQUIRED" in item["reason_codes"]
    assert s.count("production_units", "AND code='001'") == 0 and s.provider.calls == 1
    confirm_new_pond(s, item, s.ids["ga"], http=business)
    with s.owner() as connection:
        assert connection.execute(
            "SELECT auth_origin,admin_user_id,created_by FROM farm.pond_map_jobs WHERE job_id=%s",
            (job["job_id"],),
        ).fetchone() == ("BUSINESS", None, UUID(user_id))


def test_auditor_global_read_does_not_replace_company_or_base_write_scope(maps_scene):
    s = maps_scene
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.production_units SET code='001',area_value=2,area_unit='亩' WHERE unit_id=%s",
            (s.ids["ub"],),
        )
    source = s.upload(station=s.ids["b"], group=s.ids["gb"])
    job = s.analyze(source)
    run_once(s.service, job_id=job["job_id"])
    http, admin_id, _ = iam_client(s, role="AUDITOR", company=False)
    item = data(http.get(s.base + "/pond-maps/" + source["map_id"]))["items"][0]
    assert item["matched_unit"]["code"] == "001" and item["allowed_actions"] == []
    ticket = {
        "client_asset_id": str(uuid4()),
        "purpose": "POND_MAP",
        "byte_size": 1,
        "content_type": "image/png",
    }
    assert http.post(s.base + "/media/upload-tickets", json=ticket).status_code == 403
    assert (
        http.post(
            s.base + "/pond-maps/" + source["map_id"] + "/analysis-jobs", json=cmd(expected_version=1)
        ).status_code
        == 403
    )
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (admin_id, s.ids["org"]),
        )
    assert data(http.get(s.base + "/pond-maps/" + source["map_id"]))["items"][0]["allowed_actions"] == []
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)", (admin_id, s.ids["b"])
        )
    item = data(http.get(s.base + "/pond-maps/" + source["map_id"]))["items"][0]
    assert "KEEP_EXISTING" in item["allowed_actions"]
    kept = data(
        http.post(
            s.base + "/pond-map-items/" + item["item_id"] + "/resolve",
            json=cmd(
                expected_version=item["version"],
                decision="KEEP_EXISTING",
                expected_unit_version=item["matched_unit"]["version"],
                reason="current explicit company/base scope permits independent map review",
            ),
        )
    )
    assert kept["item"]["state"] == "KEPT_EXISTING"


def test_correct_code_keeps_unit_identity_production_photo_point_and_append_only_history(maps_scene):
    s = maps_scene
    source = s.upload(group=s.ids["ga"])
    job = s.analyze(source)
    run_once(s.service, job_id=job["job_id"])
    item = confirm_new_pond(s, s.job(job["job_id"])["items"][0], s.ids["ga"])
    unit = item["matched_unit"]["unit_id"]
    stock = data(
        s.admin.post(
            s.base + "/production/events",
            json=cmd(
                event_type="STOCK",
                occurred_at="2026-01-01T12:00:00Z",
                unit_id=unit,
                cycle_id=str(uuid4()),
                species_id=s.ids["species"],
                count="5",
            ),
        ),
        201,
    )
    photo_asset, _ = s.upload(purpose="PHOTO")
    photo = data(
        s.admin.post(
            s.base + "/photos",
            json=cmd(
                asset_id=photo_asset,
                capture_kind="ALBUM",
                capture_at="2026-01-02T12:00:00Z",
                time_source="USER_REPORTED",
            ),
        ),
        201,
    )
    data(
        s.admin.post(
            s.base + "/photos/" + photo["photo_id"] + "/corrections",
            json=cmd(
                expected_version=1,
                expected_assignment_version=1,
                unit_id=unit,
                cycle_id=stock["cycle_id"],
                reason="synthetic photo explicitly tied to original pond",
            ),
        )
    )
    _, operator, _ = iam_client(s)
    point = str(uuid4())
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
            (point, s.ids["a"], "synthetic map point " + point[:8], operator),
        )
    data(
        s.admin.post(
            s.base + "/units/" + unit + "/point-bindings",
            json=cmd(
                point_id=point,
                valid_from="2026-01-01T00:00:00Z",
            ),
        )
    )

    def linked_facts():
        with s.owner() as connection:
            return {
                "unit": connection.execute(
                    """SELECT to_jsonb(u)-ARRAY['code','version','updated_at'] FROM farm.production_units u
                    WHERE organization_id=%s AND unit_id=%s""",
                    (s.ids["org"], unit),
                ).fetchone()[0],
                "cycle": connection.execute(
                    "SELECT to_jsonb(c) FROM farm.unit_cycles c WHERE cycle_id=%s",
                    (stock["cycle_id"],),
                ).fetchone()[0],
                "events": connection.execute(
                    """SELECT to_jsonb(l) FROM farm.production_event_lines l WHERE cycle_id=%s
                    ORDER BY line_id""",
                    (stock["cycle_id"],),
                ).fetchall(),
                "photos": connection.execute(
                    """SELECT to_jsonb(a) FROM farm.photo_assignment_revisions a WHERE photo_id=%s
                    ORDER BY assignment_version""",
                    (photo["photo_id"],),
                ).fetchall(),
                "bindings": connection.execute(
                    """SELECT to_jsonb(b) FROM farm.unit_point_bindings b WHERE organization_id=%s
                    AND unit_id=%s
                    ORDER BY binding_id""",
                    (s.ids["org"], unit),
                ).fetchall(),
                "count": connection.execute(
                    "SELECT sum(count_delta) FROM farm.unit_quantity_entries WHERE cycle_id=%s",
                    (stock["cycle_id"],),
                ).fetchone()[0],
            }

    before = linked_facts()
    assert before["count"] == Decimal(5) and before["photos"] and before["bindings"]
    command = cmd(
        expected_version=item["version"],
        expected_unit_version=1,
        decision="CORRECT_CODE",
        code=" 0002 ",
        reason="synthetic wrong OCR code corrected",
    )
    url = s.base + "/pond-map-items/" + item["item_id"] + "/resolve"
    result = data(s.admin.post(url, json=command))
    assert result["item"]["state"] == "CORRECTED" and result["item"]["resolved_decision"] == "CORRECT_CODE"
    assert result["item"]["code_text"] == "001" and result["unit_static"]["unit_id"] == unit
    assert result["unit_static"]["code"] == "0002" and result["unit_static"]["version"] == 2
    assert data(s.admin.post(url, json=command))["replayed"] is True
    assert linked_facts() == before
    overview = data(s.admin.get(s.base + "/overview", params={"unit_id": unit}))
    card = overview["units"]["items"][0]
    assert card["unit_id"] == unit and card["code"] == "0002" and card["area_unit"] == "亩"
    assert Decimal(card["area_value"]) == Decimal("3.5")
    with s.owner() as connection:
        decisions = connection.execute(
            """SELECT before_value,after_value,payload,actor_id FROM farm.pond_map_decisions
            WHERE organization_id=%s AND item_id=%s AND decision='CORRECT_CODE'""",
            (s.ids["org"], item["item_id"]),
        ).fetchall()
        assert len(decisions) == 1 and decisions[0][3] == UUID(s.ids["user"])
        old, new, payload, _ = decisions[0]
        assert old["unit_static"]["code"] == "001" and old["unit_static"]["version"] == 1
        assert new["unit_static"]["code"] == "0002" and new["unit_static"]["version"] == 2
        assert old["unit_static"]["unit_id"] == new["unit_static"]["unit_id"] == unit
        assert payload["reason"] == command["reason"]
        with pytest.raises(psycopg.Error, match="history"):
            connection.execute(
                "DELETE FROM farm.pond_map_decisions WHERE organization_id=%s AND item_id=%s",
                (s.ids["org"], item["item_id"]),
            )


def test_correct_code_is_independent_scoped_double_cas_and_never_merges_occupied_code(maps_scene):
    s = maps_scene
    source = s.upload(group=s.ids["ga"])
    job = s.analyze(source)
    run_once(s.service, job_id=job["job_id"])
    item = confirm_new_pond(s, s.job(job["job_id"])["items"][0], s.ids["ga"])
    unit = item["matched_unit"]["unit_id"]
    url = s.base + "/pond-map-items/" + item["item_id"] + "/resolve"
    s.grant(s.ids["peer"], "pond_maps.correct_code", True)
    s.grant(s.ids["peer"], "pond_maps.resolve", False)
    s.grant(s.ids["peer"], "structure.unit.update", True)
    command = cmd(
        expected_version=item["version"],
        expected_unit_version=1,
        decision="CORRECT_CODE",
        code="002",
        reason="synthetic independent code correction",
    )
    assert s.peer.post(url, json=command).status_code == 404
    with s.owner() as connection:
        connection.execute(
            """INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by)
            SELECT %s,membership_id,%s,%s FROM farm.company_memberships WHERE organization_id=%s
            AND user_id=%s""",
            (s.ids["org"], unit, s.ids["user"], s.ids["org"], s.ids["peer"]),
        )
        connection.execute("UPDATE farm.production_units SET code='002' WHERE unit_id=%s", (s.ids["ua"],))
    assert s.job(job["job_id"], s.peer)["items"][0]["allowed_actions"] == ["CORRECT_CODE"]
    assert s.peer.post(url, json=command).status_code == 409
    for changes in [{"expected_version": 1}, {"expected_unit_version": 9}]:
        assert s.peer.post(url, json={**command, **changes, "code": "003"}).status_code == 409
    assert s.count("production_units", "AND code='001'") == 1
    assert s.count("production_units", "AND code='002'") == 1
    result = data(s.peer.post(url, json={**command, "code": "003"}))
    assert result["unit_static"]["unit_id"] == unit and result["unit_static"]["version"] == 2
    s.grant(s.ids["peer"], "pond_maps.correct_code", False)
    assert s.peer.post(url, json={**command, "code": "003"}).status_code == 403
    s.grant(s.ids["peer"], "pond_maps.correct_code", True)
    s.grant(s.ids["peer"], "structure.unit.update", False)
    assert s.peer.post(url, json={**command, "code": "003"}).status_code == 403


def test_correct_code_requires_persisted_match_not_current_same_code_lookup(maps_scene, monkeypatch):
    from huahai_iot_farm import pond_map_worker

    s = maps_scene
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.production_units SET code='001',area_value=3.5,area_unit='亩' WHERE unit_id=%s",
            (s.ids["ua"],),
        )
    source = s.upload(group=s.ids["ga"])
    job = s.analyze(source)
    monkeypatch.setattr(pond_map_worker, "_apply_saved", lambda *args: None)
    run_once(s.service, job_id=job["job_id"])
    item = s.job(job["job_id"])["items"][0]
    assert item["state"] == "NEEDS_REVIEW" and item["matched_unit"]["unit_id"] == s.ids["ua"]
    assert "CORRECT_CODE" not in item["allowed_actions"]
    response = s.admin.post(
        s.base + "/pond-map-items/" + item["item_id"] + "/resolve",
        json=cmd(
            expected_version=item["version"],
            expected_unit_version=1,
            decision="CORRECT_CODE",
            code="002",
            reason="a temporary lookup must not choose correction identity",
        ),
    )
    assert response.status_code == 422
    assert (
        s.count("production_units", "AND code='001'") == 1
        and s.count("production_units", "AND code='002'") == 0
    )


def test_correct_code_rechecks_current_iam_company_and_base_write_scope(maps_scene):
    s = maps_scene
    source = s.upload(group=s.ids["ga"])
    job = s.analyze(source)
    run_once(s.service, job_id=job["job_id"])
    item = confirm_new_pond(s, s.job(job["job_id"])["items"][0], s.ids["ga"])
    http, admin, user = iam_client(s, role="AUDITOR", company=True, stations=("b",))
    s.grant(user, "pond_maps.resolve", False)
    command = cmd(
        expected_version=item["version"],
        expected_unit_version=1,
        decision="CORRECT_CODE",
        code="002",
        reason="synthetic current IAM scope check",
    )
    url = s.base + "/pond-map-items/" + item["item_id"] + "/resolve"
    assert "CORRECT_CODE" not in s.job(job["job_id"], http)["items"][0]["allowed_actions"]
    assert http.post(url, json=command).status_code == 403
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)", (admin, s.ids["a"])
        )
    assert s.job(job["job_id"], http)["items"][0]["allowed_actions"] == ["CORRECT_CODE"]
    assert data(http.post(url, json=command))["unit_static"]["code"] == "002"
    expire_scope(s, "user_organization_scopes", admin)
    assert http.post(url, json=command).status_code == 403
    assert s.job(job["job_id"], http)["items"][0]["matched_unit"]["code"] == "002"


def test_correct_code_does_not_resolve_pending_area_or_remove_review_actions(maps_scene):
    s = maps_scene
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.production_units SET code='001',area_value=2,area_unit='亩' WHERE unit_id=%s",
            (s.ids["ua"],),
        )
    source = s.upload(group=s.ids["ga"])
    job = s.analyze(source)
    run_once(s.service, job_id=job["job_id"])
    item = s.job(job["job_id"])["items"][0]
    assert item["state"] == "NEEDS_REVIEW" and "AREA_CONFLICT" in item["reason_codes"]
    url = s.base + "/pond-map-items/" + item["item_id"] + "/resolve"
    corrected = data(
        s.admin.post(
            url,
            json=cmd(
                expected_version=item["version"],
                expected_unit_version=1,
                decision="CORRECT_CODE",
                code="005",
                reason="only the OCR pond number is being corrected",
            ),
        )
    )["item"]
    assert corrected["state"] == "NEEDS_REVIEW" and corrected["reason_codes"] == item["reason_codes"]
    assert corrected["resolved_decision"] == "CORRECT_CODE" and corrected["code_text"] == "001"
    assert corrected["matched_unit"]["unit_id"] == s.ids["ua"]
    assert (
        corrected["matched_unit"]["code"] == "005" and Decimal(corrected["matched_unit"]["area_value"]) == 2
    )
    assert {"CORRECT_AREA", "KEEP_EXISTING", "IGNORE"} <= set(corrected["allowed_actions"])
    area_checked = data(
        s.admin.post(
            url,
            json=cmd(
                expected_version=corrected["version"],
                expected_unit_version=2,
                decision="CORRECT_AREA",
                area_value="3.5",
                area_unit="亩",
                reason="area is explicitly checked separately",
            ),
        )
    )["item"]
    assert area_checked["state"] == "CORRECTED" and area_checked["resolved_decision"] == "CORRECT_AREA"
    assert area_checked["matched_unit"]["code"] == "005" and area_checked["matched_unit"]["version"] == 3
