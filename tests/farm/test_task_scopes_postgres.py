"""154真实角色/多公司消费待执行脚本；仅显式独占clone，不读取旧联调DSN。"""

import hashlib
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from huahai_iot_farm import (
    lab_document_worker,
    quality_report_worker,
    task_scopes,
)
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository
from huahai_iot_farm.service import FarmService


def validate_clone_target(configs, metadata):
    expected = ("127.0.0.1", "55241", "huahai_farm_audit_photo_alias_delivery_20261108")
    assert (metadata["host"], str(metadata["port"]), metadata["target"]) == expected
    assert metadata["oid"] == 42369 and metadata["source"] != metadata["target"]
    for config in configs:
        assert tuple(config.get(key) for key in ("host", "port", "dbname")) == expected
        assert not any(config.get(key) for key in ("service", "hostaddr", "options"))
    assert configs[1]["user"] == "huahai_farm_runtime" and configs[2]["user"] == "huahai_farm_api"
    return expected


@pytest.fixture(scope="module")
def clone():
    names = [
        "HUAI_TASK_SCOPES_OWNER_DSN_FILE",
        "HUAI_TASK_SCOPES_RUNTIME_DSN_FILE",
        "HUAI_TASK_SCOPES_API_DSN_FILE",
    ]
    if not any(os.environ.get(name) for name in names):
        pytest.skip("等待主任务提供独占154 clone；未连接数据库")
    assert all(os.environ.get(name) for name in names)
    assert not any(os.environ.get(name) for name in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS"))
    dsns = []
    for name in names:
        path = Path(os.environ[name])
        mode = path.stat()
        assert path.is_absolute() and not path.is_symlink()
        assert stat.S_ISREG(mode.st_mode) and mode.st_uid == os.geteuid() and mode.st_mode & 0o077 == 0
        dsns.append(path.read_text().strip())
    configs = [conninfo_to_dict(dsn) for dsn in dsns]
    metadata = json.loads(
        (
            Path(__file__).resolve().parents[2] / ".local/field-check-20261107/delivery-db/target.json"
        ).read_text()
    )
    target = validate_clone_target(configs, metadata)

    def connect(index):
        return psycopg.connect(dsns[index], connect_timeout=3)

    with connect(0) as c:
        assert c.execute(
            "SELECT current_database(),oid FROM pg_database WHERE datname=current_database()"
        ).fetchone() == (target[2], metadata["oid"])
        assert c.execute(
            "SELECT to_regprocedure('farm.runtime_task_scopes(text,uuid,uuid,integer)')"
        ).fetchone()[0]
    return SimpleNamespace(owner=lambda: connect(0), runtime=lambda: connect(1), api=lambda: connect(2))


@pytest.fixture
def companies(clone):
    rows = []
    with clone.owner() as c:
        for _ in range(2):
            row = {key: uuid4() for key in ("organization", "station", "group", "unit")}
            c.execute(
                "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'154独占合成公司')",
                (row["organization"],),
            )
            c.execute(
                "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s",
                (row["organization"],),
            )
            c.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
                "VALUES(%s,%s,%s,'154合成基地','AQUACULTURE')",
                (row["station"], row["organization"], "TASK154-" + str(row["station"])),
            )
            c.execute(
                "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_ONLY',data_truth='TEST_ONLY' "
                "WHERE station_id=%s",
                (row["station"],),
            )
            c.execute(
                "INSERT INTO farm.site_settings(station_id,organization_id,"
                "business_timezone,farm_enabled_at) "
                "VALUES(%s,%s,'Asia/Shanghai',clock_timestamp())",
                (row["station"], row["organization"]),
            )
            c.execute(
                "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
                "VALUES(%s,%s,%s,'154合成组')",
                (row["group"], row["organization"], row["station"]),
            )
            c.execute(
                "INSERT INTO farm.production_units(unit_id,organization_id,station_id,"
                "group_id,unit_type,name) "
                "VALUES(%s,%s,%s,%s,'POND','154合成塘')",
                (row["unit"], row["organization"], row["station"], row["group"]),
            )
            rows.append(row)
    return sorted(rows, key=lambda row: str(row["organization"]))


def ensure(clone, company):
    with clone.runtime() as c:
        assert c.execute("SELECT session_user").fetchone()[0] == "huahai_farm_runtime"
        return c.execute("SELECT farm.ensure_runtime_task_actor(%s)", (company,)).fetchone()[0]


def test_real_api_login_cannot_use_inherited_execute_even_with_set_role(clone):
    for role in (False, True):
        with clone.api() as c:
            assert c.execute("SELECT session_user").fetchone()[0] == "huahai_farm_api"
            if role:
                c.execute("SET ROLE huahai_farm_runtime")
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match="RUNTIME_TASK_IDENTITY_REQUIRED"):
                c.execute("SELECT * FROM farm.runtime_task_scopes('evaluate')")
    with (
        clone.api() as c,
        pytest.raises(psycopg.errors.InsufficientPrivilege, match="RUNTIME_TASK_IDENTITY_REQUIRED"),
    ):
        c.execute("SELECT farm.ensure_runtime_task_actor(%s)", (uuid4(),))
    with (
        clone.owner() as c,
        pytest.raises(psycopg.errors.InsufficientPrivilege, match="RUNTIME_TASK_IDENTITY_REQUIRED"),
    ):
        c.execute("SELECT farm.runtime_task_session()")
    with clone.api() as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM farm.runtime_task_actors")


def test_ensure_is_idempotent_not_name_adoption_and_does_not_restore_disabled_grants(clone, companies):
    company = companies[0]["organization"]
    human = uuid4()
    with clone.owner() as c:
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'系统任务')", (human,))
        c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'FARMER','ALL_COMPANY')",
            (company, human),
        )
    actor = ensure(clone, company)
    assert actor is not None and actor != human and ensure(clone, company) == actor
    with clone.owner() as c:
        grants = dict(
            c.execute(
                "SELECT permission_code,allowed FROM farm.member_permission_overrides "
                "WHERE membership_id=(SELECT membership_id FROM farm.runtime_task_actors "
                "WHERE organization_id=%s)",
                (company,),
            ).fetchall()
        )
        assert {key for key, enabled in grants.items() if enabled} == {
            "iot.alerts.read",
            "iot.telemetry.read",
            "iot.alerts.configure",
            "lab.edit",
            "iot.weather.configure",
            "iot.weather.read",
        }
        c.execute(
            "UPDATE farm.member_permission_overrides SET allowed=false WHERE permission_code='lab.edit' "
            "AND membership_id=(SELECT membership_id FROM farm.runtime_task_actors WHERE organization_id=%s)",
            (company,),
        )
    assert ensure(clone, company) == actor
    with clone.owner() as c:
        assert (
            c.execute(
                "SELECT allowed FROM farm.member_permission_overrides WHERE permission_code='lab.edit' "
                "AND membership_id=(SELECT membership_id FROM farm.runtime_task_actors "
                "WHERE organization_id=%s)",
                (company,),
            ).fetchone()[0]
            is False
        )
        c.execute("UPDATE farm.business_users SET status='DISABLED' WHERE user_id=%s", (actor,))
    assert ensure(clone, company) is None
    with clone.owner() as c:
        assert (
            c.execute("SELECT status FROM farm.business_users WHERE user_id=%s", (actor,)).fetchone()[0]
            == "DISABLED"
        )


def test_company_pause_resume_keeps_actor_and_ordered_pages(clone, companies):
    actor = ensure(clone, companies[0]["organization"])
    with clone.owner() as c:
        c.execute(
            "UPDATE iot.organizations SET status='SUSPENDED' WHERE organization_id=%s",
            (companies[0]["organization"],),
        )
    assert ensure(clone, companies[0]["organization"]) is None
    with clone.owner() as c:
        c.execute(
            "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s",
            (companies[0]["organization"],),
        )
    assert ensure(clone, companies[0]["organization"]) == actor
    repo = PostgresFarmRepository(clone.runtime)
    service = SimpleNamespace(repository=repo)
    company = companies[0]["organization"]

    def pause_during_task(task_actor, organization, station):
        with clone.owner() as c:
            c.execute("UPDATE iot.organizations SET status='SUSPENDED' WHERE organization_id=%s", (company,))
        with pytest.raises(FarmError, match="公司或独立任务身份"):
            repo.run(task_actor, organization, lambda tx: pytest.fail("停用后不得进入业务callback"))
        return {"processed": False}

    task_scopes.execute(service, {"organization_id": str(company), "station_id": None}, pause_during_task)
    with clone.owner() as c:
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (company,))
    assert ensure(clone, company) == actor
    seen, cursor = [], None
    while True:
        rows = task_scopes.page(service, "evaluate", cursor)
        if not rows:
            break
        seen.extend(row["organization_id"] for row in rows)
        cursor = rows[-1]["organization_id"], rows[-1]["station_id"]
    assert set(str(row["organization"]) for row in companies) <= set(seen)
    assert seen == sorted(set(seen))


def test_two_new_companies_consume_normal_api_requests_without_manual_task_identity(
    clone, companies, tmp_path, monkeypatch
):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from test_lab_document_evidence import pdf_bytes

    from huahai_iot_farm.api import install_farm_routes
    from huahai_iot_farm.quality_report_models import LabSample

    api_service = FarmService(
        PostgresFarmRepository(clone.api),
        private_storage_root=tmp_path,
        load_alert_provider_from_environment=False,
        lab_dispatch_authority=True,
        lab_dispatch_receipts=True,
    )
    worker_service = FarmService(
        PostgresFarmRepository(clone.runtime),
        private_storage_root=tmp_path,
        load_alert_provider_from_environment=False,
        lab_dispatch_receipts=True,
    )
    queued = []
    with TestClient(install_farm_routes(FastAPI(), service=api_service)) as client:
        for row in companies:
            company = row["organization"]
            reporter, uploader = uuid4(), uuid4()
            with clone.owner() as c:
                for person, permissions in [
                    (reporter, ["reports.generate", "members.read"]),
                    (uploader, ["lab.edit"]),
                ]:
                    member = uuid4()
                    c.execute(
                        "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'154合成员工')",
                        (person,),
                    )
                    c.execute(
                        "INSERT INTO farm.company_memberships(membership_id,organization_id,user_id,"
                        "role_code,scope_mode) VALUES(%s,%s,%s,'FARMER','ALL_COMPANY')",
                        (member, company, person),
                    )
                    for permission in permissions:
                        c.execute(
                            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,"
                            "permission_code,allowed,updated_by) VALUES(%s,%s,%s,true,%s)",
                            (company, member, permission, person),
                        )
                assert not c.execute(
                    "SELECT 1 FROM farm.runtime_task_actors WHERE organization_id=%s", (company,)
                ).fetchone()
            report_token = api_service.repository.session(reporter, company)["access_token"]
            upload_token = api_service.repository.session(uploader, company)["access_token"]
            prefix = f"/api/iot/farm/v1/organizations/{company}"
            client.headers["Authorization"] = "Bearer " + report_token
            response = client.post(
                prefix + "/quality-reports",
                json={
                    "client_command_id": str(uuid4()),
                    "unit_id": str(row["unit"]),
                    "date_from": "2026-10-01",
                    "date_to": "2026-10-01",
                },
            )
            assert response.status_code == 202, response.text
            report_job = response.json()["data"]
            client.headers["Authorization"] = "Bearer " + upload_token
            raw = pdf_bytes()
            checksum = hashlib.sha256(raw).hexdigest()
            response = client.post(
                prefix + "/media/upload-tickets",
                json={
                    "client_asset_id": str(uuid4()),
                    "purpose": "LAB_REPORT",
                    "content_type": "application/pdf",
                    "byte_size": len(raw),
                    "sha256": checksum,
                },
            )
            assert response.status_code == 201, response.text
            asset = response.json()["data"]["asset_id"]
            response = client.put(
                prefix + f"/media/{asset}/content", content=raw, headers={"Content-Type": "application/pdf"}
            )
            assert response.status_code == 200, response.text
            response = client.post(
                prefix + f"/media/{asset}/complete",
                json={"client_command_id": str(uuid4()), "sha256": checksum},
            )
            assert response.status_code == 200, response.text
            response = client.post(
                prefix + "/lab-documents",
                json={
                    "schema_version": 2,
                    "client_command_id": str(uuid4()),
                    "expected_version": 0,
                    "asset_id": asset,
                    "title": "154合成检测资料",
                    "filename": "synthetic.pdf",
                    "status": "ACTIVE",
                    "reason": "独占clone正常API提交",
                    "samples": [
                        {
                            "sample_id": str(uuid4()),
                            "unit_id": str(row["unit"]),
                            "sample": LabSample().model_dump(mode="json"),
                            "results": [],
                            "dirty_paths": [],
                        }
                    ],
                },
            )
            assert response.status_code == 201, response.text
            document = response.json()["data"]
            with clone.owner() as c:
                assert not c.execute(
                    "SELECT 1 FROM farm.runtime_task_actors WHERE organization_id=%s", (company,)
                ).fetchone()
                c.execute("UPDATE farm.business_users SET status='DISABLED' WHERE user_id=%s", (uploader,))
            queued.append((row, report_job, document, report_token, {str(reporter), str(uploader)}))

        discovered = {}
        for task in ("quality-reports", "lab-documents"):
            found, cursor = {}, None
            while True:
                rows = task_scopes.page(worker_service, task, cursor)
                if not rows:
                    break
                found.update({item["organization_id"]: item for item in rows})
                cursor = rows[-1]["organization_id"], rows[-1]["station_id"]
            discovered[task] = found
        for row, report_job, document, report_token, employees in queued:
            company = str(row["organization"])
            assert company in discovered["quality-reports"] and company in discovered["lab-documents"]
            result = task_scopes.execute(
                worker_service,
                discovered["quality-reports"][company],
                lambda actor, org, station, job=report_job["job_id"]: quality_report_worker.run_once(
                    worker_service, actor, org, job, raise_errors=True
                ),
            )
            assert result["status"] == "SUCCEEDED"
            extracted = task_scopes.execute(
                worker_service,
                discovered["lab-documents"][company],
                lambda actor, org, station: lab_document_worker.run_once(worker_service, actor, org),
            )
            assert extracted["processed"] and extracted.get("status") == "SUCCEEDED"
            client.headers["Authorization"] = "Bearer " + report_token
            response = client.get(f"/api/iot/farm/v1/organizations/{company}/members")
            assert response.status_code == 200, response.text
            assert {item["user_id"] for item in response.json()["data"]["items"]} == employees
            with clone.owner() as c:
                actor, task_member = c.execute(
                    "SELECT actor_id,membership_id FROM farm.runtime_task_actors WHERE organization_id=%s",
                    (company,),
                ).fetchone()
                assert str(actor) not in employees
                assert (
                    c.execute(
                        "SELECT count(*) FROM farm.company_memberships WHERE organization_id=%s", (company,)
                    ).fetchone()[0]
                    == 3
                )
                version = c.execute(
                    "SELECT payload,asset_id FROM farm.quality_report_versions "
                    "WHERE organization_id=%s AND report_id=%s ORDER BY version DESC LIMIT 1",
                    (company, report_job["report_id"]),
                ).fetchone()
                assert version[0]["status"] == "FORMAL" and (tmp_path / str(version[1])).exists()
                assert (
                    c.execute(
                        "SELECT count(*) FROM farm.lab_extraction_jobs WHERE organization_id=%s "
                        "AND document_id=%s AND status='SUCCEEDED'",
                        (company, document["document_id"]),
                    ).fetchone()[0]
                    == 1
                )
            assert (
                client.get(f"/api/iot/farm/v1/organizations/{company}/members/{task_member}").status_code
                == 404
            )
        first, _, _, token, _ = queued[0]
        check_report_retry_and_generation(clone, client, worker_service, first, token, monkeypatch, tmp_path)


def check_report_retry_and_generation(clone, client, service, row, token, monkeypatch, output):
    company = str(row["organization"])
    prefix = f"/api/iot/farm/v1/organizations/{company}"
    scope = {"organization_id": company, "station_id": None}
    client.headers["Authorization"] = "Bearer " + token

    def create():
        response = client.post(
            prefix + "/quality-reports",
            json={
                "client_command_id": str(uuid4()),
                "unit_id": str(row["unit"]),
                "date_from": "2026-10-01",
                "date_to": "2026-10-01",
            },
        )
        assert response.status_code == 202, response.text
        return response.json()["data"]["job_id"]

    def run(job):
        return task_scopes.execute(
            service,
            scope,
            lambda actor, org, station: quality_report_worker.run_once(
                service, actor, org, job, raise_errors=False
            ),
        )

    def get(job):
        response = client.get(prefix + "/quality-report-jobs/" + job)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    job = create()
    with clone.owner() as c:
        # 合成已尝试但无回包的标记，不向模型发请求。
        c.execute(
            "UPDATE farm.quality_report_jobs SET llm_attempted_at=clock_timestamp(),"
            "llm_input_sha256=%s WHERE organization_id=%s AND job_id=%s",
            ("a" * 64, company, job),
        )
    with monkeypatch.context() as patch:

        def temporary_failure(*args, **kwargs):
            raise OSError("synthetic temporary report input failure")

        patch.setattr(quality_report_worker, "_prepare", temporary_failure)
        assert run(job)["status"] == "PENDING"
    assert get(job)["status"] == "PENDING"
    with clone.owner() as c:
        before = c.execute(
            "SELECT data_cutoff_at,llm_attempted_at,llm_input_sha256,attempts "
            "FROM farm.quality_report_jobs WHERE organization_id=%s AND job_id=%s",
            (company, job),
        ).fetchone()
        bounds_sql = (
            "SELECT time_from,time_to,time_zone FROM farm.quality_reports WHERE organization_id=%s "
            "AND report_id=(SELECT report_id FROM farm.quality_report_jobs WHERE job_id=%s)"
        )
        bounds_before = c.execute(bounds_sql, (company, job)).fetchone()
        assert before[0] is not None and before[3] == 1
        c.execute(
            "UPDATE farm.quality_report_jobs SET lease_until=clock_timestamp()-interval '1 second' "
            "WHERE organization_id=%s AND job_id=%s",
            (company, job),
        )
    assert run(job)["status"] == "SUCCEEDED"
    assert get(job)["status"] == "SUCCEEDED"
    with clone.owner() as c:
        after = c.execute(
            "SELECT data_cutoff_at,llm_attempted_at,llm_input_sha256,attempts "
            "FROM farm.quality_report_jobs WHERE organization_id=%s AND job_id=%s",
            (company, job),
        ).fetchone()
        assert before[:3] == after[:3] and after[3] == 2
        assert c.execute(bounds_sql, (company, job)).fetchone() == bounds_before
    evidence = {
        "transient_retry": {
            "same_job_id": job,
            "frozen_cutoff_preserved": True,
            "unknown_marker_preserved": True,
            "report_interval_and_timezone_preserved": True,
            "attempts": 2,
        },
        "superseded": [],
    }
    for old_status in ("FAILED", "RUNNING", "PENDING"):
        old = create()
        seeded = "FAILED" if old_status == "FAILED" else "RUNNING"
        with clone.owner() as c:
            c.execute(
                "UPDATE farm.quality_report_jobs SET status=%s,attempts=1,lease_token=%s,"
                "lease_until=clock_timestamp()+%s*interval '1 second',error='synthetic retry' "
                "WHERE organization_id=%s AND job_id=%s",
                (seeded, uuid4(), 30 if old_status == "FAILED" else -1, company, old),
            )
        newer = create()
        assert newer != old and run(newer)["status"] == "SUCCEEDED"
        if old_status == "PENDING":
            with clone.owner() as c:
                c.execute(
                    "UPDATE farm.quality_report_jobs SET status='PENDING',lease_until=NULL "
                    "WHERE organization_id=%s AND job_id=%s",
                    (company, old),
                )
        terminal = get(old)
        assert terminal["status"] == "FAILED" and "已被新任务接替" in terminal["error"]
        assert get(newer)["status"] == "SUCCEEDED" and run(old)["processed"] is False
        with clone.owner() as c:
            assert (
                c.execute(
                    "SELECT status FROM farm.quality_report_jobs WHERE organization_id=%s AND job_id=%s",
                    (company, old),
                ).fetchone()[0]
                == old_status
            )
        evidence["superseded"].append(
            {
                "raw_status": old_status,
                "old_job_id": old,
                "new_job_id": newer,
                "public_status": terminal["status"],
                "old_claimed": False,
            }
        )
    (output / "r3-real-pg-evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2))


def test_fixed_deployed_company1_actor_is_reused_when_present(clone):
    company = "00000000-0000-0000-0000-000000000001"
    actor = "91efd8a6-6c7f-5bf8-90e2-61b46ff68b5d"
    with clone.owner() as c:
        if not c.execute("SELECT 1 FROM farm.business_users WHERE user_id=%s", (actor,)).fetchone():
            pytest.skip("该clone不含指定已部署身份，不伪造收养证据")
        before = c.execute(
            "SELECT status,linked_admin_user_id FROM farm.business_users WHERE user_id=%s", (actor,)
        ).fetchone()
    value = ensure(clone, company)
    assert before == ("ACTIVE", None) and str(value) == actor


def test_concurrent_ensure_returns_one_fixed_actor(clone, companies):
    from concurrent.futures import ThreadPoolExecutor

    company = companies[0]["organization"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(ensure, clone, company) for _ in range(2)]
        identities = [future.result() for future in futures]
    assert identities[0] is not None and identities[0] == identities[1]
    with clone.owner() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM farm.runtime_task_actors WHERE organization_id=%s", (company,)
            ).fetchone()[0]
            == 1
        )


def test_auxiliary_worker_lanes_and_weather_discovery_use_real_company_scope(clone, companies, tmp_path):
    from huahai_iot_farm import alert_notifications, pond_alert_worker

    service = FarmService(
        PostgresFarmRepository(clone.runtime),
        private_storage_root=tmp_path,
        load_alert_provider_from_environment=False,
    )
    for row in companies:

        def operation(actor, company, station):
            identity = {"user_id": actor, "_independent_runtime_task": True}
            assert isinstance(pond_alert_worker._base(service, identity, company), dict)
            for lane in ("short", "window"):
                assert isinstance(pond_alert_worker._rules(service, identity, company, lane=lane), dict)
            sink = SimpleNamespace(send=lambda *args, **kwargs: pytest.fail("空outbox不得发送外部通知"))
            result = alert_notifications.dispatch_once(service, identity, company, provider=sink)
            assert result["sent"] == 0 and result["attempted"] == 0
            return {"processed": True}

        assert task_scopes.execute(
            service, {"organization_id": str(row["organization"]), "station_id": None}, operation
        )["processed"]
    # 不造位置依据、不调用天气供应商；发现结果只能来自克隆已有的有效预报来源。
    with clone.owner() as c:
        configured = set(
            c.execute(
                "SELECT w.organization_id,w.station_id FROM farm.alert_weather_sources w "
                "JOIN iot.organizations o USING(organization_id) "
                "JOIN iot.stations s ON s.station_id=w.station_id "
                "WHERE w.provider='TENCENT_LOCATION' AND o.status='ACTIVE' "
                "AND s.status='ACTIVE'"
            ).fetchall()
        )
    cursor, discovered = None, set()
    while True:
        rows = task_scopes.page(service, "weather", cursor)
        if not rows:
            break
        discovered.update((row["organization_id"], row["station_id"]) for row in rows)
        cursor = rows[-1]["organization_id"], rows[-1]["station_id"]
    assert discovered <= {(str(org), str(station)) for org, station in configured}
