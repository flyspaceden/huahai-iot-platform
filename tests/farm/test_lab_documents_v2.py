import copy
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb

from huahai_iot_farm import lab_documents as d
from huahai_iot_farm import quality_reports
from huahai_iot_farm.lab_models import LabSaveV2
from huahai_iot_farm.quality_report_models import LabSample
from huahai_iot_farm.repository import Tx, fail


def unpack(value):
    return copy.deepcopy(value.obj if isinstance(value, Jsonb) else value)


class MemoryTx(Tx):
    """执行真正 Tx.command；SQL夹具只代替持久层，不证明真实PG并发或迁移。"""

    def __init__(self):
        super().__init__(None, uuid4(), uuid4())
        self.docs, self.versions, self.samples, self.jobs, self.assets, self.receipts = {}, {}, {}, {}, {}, {}
        self.verifications = {}
        self.grants, self.read_bases, self.write_units = {"lab.edit"}, set(), set()
        self.units, self.batches = {}, {}
        self.now, self.locks, self.write_checks, self.updates = datetime.now(UTC), [], [], []
        self.valid = True
        self.user_status, self.linked_admin = "ACTIVE", None

    def membership(self):
        if not self.valid:
            fail("SCOPE_FORBIDDEN", "公司成员身份已失效", 403)
        return {"status": "ACTIVE", "scope_mode": "SCOPED"}

    def permissions(self):
        self.membership()
        return set(self.grants)

    def fake_local_verification(self, job_id):
        job = self.jobs[str(job_id)]
        self.verifications[str(job_id)] = {
            "source_sha256": job["source_sha256"], "model_result": copy.deepcopy(job["model_result"]),
            "evidence_sha256": job["source_evidence"]["evidence_sha256"], "version": "LAB_LOCAL_VERIFY_V1",
        }

    def require(self, code):
        if code not in self.permissions():
            fail("SCOPE_FORBIDDEN", "功能权限已撤销", 403)

    def scope_sql(self, kind, alias):
        self.membership()
        return "TRUE", []

    def resource(self, kind, identity):
        assert kind == "unit"
        self.write_checks.append(str(identity))
        if str(identity) not in self.write_units:
            fail()
        return {"unit_id": UUID(str(identity)), "station_id": self.units[str(identity)]}

    def unit(self, base=None):
        identity, base = uuid4(), base or uuid4()
        self.units[str(identity)] = base
        self.write_units.add(str(identity))
        self.read_bases.add(base)
        return identity

    def asset(self, sha="a" * 64):
        identity = uuid4()
        self.assets[str(identity)] = {
            "asset_id": identity,
            "organization_id": self.org,
            "uploaded_by": self.actor,
            "sha256": sha,
            "byte_size": 100,
            "content_type": "application/pdf",
            "upload_state": "VERIFIED",
            "upload_purpose": "LAB_REPORT",
        }
        return identity

    def command(self, *args, **kwargs):
        before = copy.deepcopy((self.docs, self.versions, self.samples, self.jobs, self.receipts))
        try:
            return super().command(*args, **kwargs)
        except Exception:
            self.docs, self.versions, self.samples, self.jobs, self.receipts = before
            raise

    def insert(self, table, value):
        row = {key: unpack(val) for key, val in value.items()}
        row.setdefault("created_at", self.now)
        row.setdefault("updated_at", self.now)
        if table == "lab_documents":
            self.docs[str(row["document_id"])] = row
        elif table == "lab_document_versions":
            key = (str(row["document_id"]), row["version"])
            assert key not in self.versions
            self.versions[key] = row
        elif table == "lab_document_samples":
            key = (str(row["document_id"]), str(row["sample_id"]))
            assert key not in self.samples
            self.samples[key] = row
        elif table == "lab_extraction_jobs":
            row = {
                "lease_token": None,
                "lease_owner": None,
                "lease_until": None,
                "attempts": 0,
                "model_input_sha256": None,
                "model_attempted_at": None,
                "model_result": None,
                "provider_profile": None,
                "model_reference_job_id": None,
                "extraction_result": None,
                "applied_document_version": None,
                "error_code": None,
                "error": "",
                **row,
            }
            self.jobs[str(row["job_id"])] = row
        elif table == "command_receipts":
            self.receipts[
                (str(row["actor_id"]), str(row["client_command_id"]), str(row["organization_id"]))
            ] = row
        else:
            raise AssertionError(table)
        return copy.deepcopy(row)

    def _owned(self, value):
        return copy.deepcopy(value) if value and str(value["organization_id"]) == str(self.org) else None

    def one(self, sql, params=()):
        if not isinstance(sql, str):
            raise AssertionError(sql)
        if "farm.command_receipts" in sql:
            return copy.deepcopy(self.receipts.get(tuple(map(str, params))))
        if sql == "SELECT clock_timestamp() AS value":
            return {"value": self.now}
        if "SELECT 1 FROM iot.stations candidate" in sql:
            return {"value": 1} if self.read_bases else None
        if "SELECT u.unit_id FROM farm.production_units" in sql:
            return {"unit_id": params[1]} if self.units.get(str(params[1])) in self.read_bases else None
        if "FROM farm.batch_profiles p" in sql:
            return self.batches.get(str(params[1]))
        tag = re.search(r"/\*lab_v2:(\w+)\*/", sql)
        assert tag, sql
        tag = tag[1]
        if tag == "worker_member":
            return {"status": self.user_status, "linked_admin_user_id": self.linked_admin}
        if tag == "document":
            return self._owned(self.docs.get(str(params[1])))
        if tag == "version":
            return self._owned(self.versions.get((str(params[1]), params[2])))
        if tag in {"asset", "read_asset"}:
            return self._owned(self.assets.get(str(params[1])))
        if tag == "sample":
            return self._owned(self.samples.get((str(params[1]), str(params[2]))))
        if tag == "advance":
            row = self.docs[str(params[-2])]
            if row["current_version"] != params[-1]:
                return None
            row.update(
                model_version=2,
                unit_id=None,
                batch_id=None,
                unit_ids=params[0],
                title=params[1],
                current_version=params[2],
                status=params[3],
                category=params[4],
                scope_level=params[5],
                station_ids=params[6],
                valid_until=params[7],
            )
            return {"document_id": row["document_id"]}
        if tag == "legacy_protection":
            values = [
                v["payload"]
                for v in self.versions.values()
                if str(v["document_id"]) == str(params[1])
                and str(v["asset_id"]) == str(params[2])
                and not v["payload"].get("schema_version")
            ]
            return {
                **{
                    key: any(v.get("sample", {}).get(key) not in {None, ""} for v in values)
                    for key in LabSample.model_fields
                },
                "results": any(v.get("results") for v in values),
            }
        if tag == "source_job":
            return next(
                (
                    copy.deepcopy(j)
                    for j in self.jobs.values()
                    if str(j["organization_id"]) == str(params[0])
                    and str(j["document_id"]) == str(params[1])
                    and str(j["source_generation"]) == str(params[2])
                    and j["extractor_profile"] == params[3]
                ),
                None,
            )
        if tag == "existing_evidence":
            found = [
                j
                for j in self.jobs.values()
                if str(j["document_id"]) == str(params[1])
                and str(j["source_asset_id"]) == str(params[2])
                and j["source_evidence"]
            ]
            return {"source_evidence": copy.deepcopy(found[-1]["source_evidence"])} if found else None
        if tag == "job":
            return self._owned(self.jobs.get(str(params[1])))
        if tag == "candidate_job":
            return next((copy.deepcopy(job) for job in self.jobs.values()
                         if str(job["organization_id"]) == str(params[0])
                         and str(job["document_id"]) == str(params[1])
                         and str(job["source_generation"]) == str(params[2])
                         and job["extractor_profile"] == params[3]
                         and str(job["source_asset_id"]) == str(params[4])
                         and job["source_sha256"] == params[5] and job["status"] != "STALE"), None)
        if tag == "retarget_job":
            job = self.jobs[str(params[-1])]
            had_evidence = bool(job["source_evidence"])
            job["target_version"] = params[0]
            job["source_evidence"] = job["source_evidence"] or unpack(params[1])
            if params[2]:
                job.update(status="PENDING", phase="APPLY_READY")
            elif not had_evidence and params[4] is not None:
                job["phase"] = "EVIDENCE_READY"
            return copy.deepcopy(job)
        if tag == "claim_candidate":
            return next(
                (
                    copy.deepcopy(j)
                    for j in self.jobs.values()
                    if str(j["organization_id"]) == str(params[0])
                    and (len(params) == 2 or str(j["job_id"]) == str(params[2]))
                    and (j["status"] == "PENDING" or j["status"] == "RUNNING" and j["lease_until"] < self.now)
                    and (j.get("preflight_retry_at") is None or j["preflight_retry_at"] <= self.now)
                    and (getattr(self, "lab_dispatch_receipts", False) or j["extractor_profile"] == params[1]
                         or j["phase"] == "APPLY_READY" and j.get("extraction_result") is not None
                         or j.get("model_result") is not None and (
                             j.get("model_attempted_at") is not None
                             or j.get("model_reference_job_id") is not None))
                ),
                None,
            )
        if tag == "waiting_preflight":
            return next(
                ({"found": 1} for j in self.jobs.values()
                 if str(j["organization_id"]) == str(params[0]) and j["status"] == "PENDING"
                 and j.get("error_code") in {"PREFLIGHT_WAIT", "CACHED_WAIT", "VERIFICATION_WAIT",
                                             "LOCAL_EVIDENCE_WAIT", "EGRESS_WAIT"}
                 and j.get("preflight_retry_at") is not None and j["preflight_retry_at"] > self.now
                 and (j["extractor_profile"] == params[1]
                      or j["phase"] == "APPLY_READY" and j.get("extraction_result") is not None
                      or j.get("model_result") is not None and (
                          j.get("model_attempted_at") is not None
                          or j.get("model_reference_job_id") is not None))),
                None,
            )
        if tag in {"claim_job", "renew_job"}:
            job = self.jobs[str(params[-1])]
            if tag == "claim_job":
                job.update(
                    status="RUNNING",
                    lease_token=params[0],
                    lease_owner=params[1],
                    attempts=job["attempts"] + 1,
                    preflight_failures=job.get("preflight_failures", 0) + params[2],
                )
                if job.get("error_code") in {"PREFLIGHT_WAIT", "CACHED_WAIT", "VERIFICATION_WAIT",
                                             "LOCAL_EVIDENCE_WAIT", "EGRESS_WAIT"}:
                    job.update(error="", error_code=None)
                job["preflight_retry_at"] = None
            interval = re.search(r"interval '(\d+) seconds'", sql)
            assert interval, "lease duration must come from actual SQL"
            job["lease_until"] = self.now + timedelta(seconds=int(interval[1]))
            return copy.deepcopy(job)
        if tag == "unknown_source_attempt":
            rows = []
            for job in self.jobs.values():
                if (str(job["organization_id"]) != str(params[0]) or job["source_sha256"] != params[1]
                        or job["model_attempted_at"] is None):
                    continue
                decision = "UNKNOWN_STOP" if job["model_result"] is None else "VERIFICATION_WAIT"
                rows.append({"decision": decision})
            return next((row for row in rows if row["decision"] == "UNKNOWN_STOP"), rows[0] if rows else None)
        if tag == "previous_model":
            return next(
                (
                    copy.deepcopy(j)
                    for j in self.jobs.values()
                    if str(j["organization_id"]) == str(params[0])
                    and str(j["document_id"]) == str(params[1])
                    and j["source_sha256"] == params[2]
                    and j["provider_profile"] == params[3]
                    and j["model_input_sha256"] == params[4]
                    and j["model_attempted_at"] is not None
                    and str(j["job_id"]) != str(params[5])
                ),
                None,
            )
        raise AssertionError((tag, params))

    def all(self, sql, params=()):
        if "farm.command_records" in sql:
            return []
        if "lab_v2:field_sample_date" in sql:
            # 本假库只有塘口
            return [{"unit_id": x, "unit_type": "POND"} for x in params[1] if str(x) in self.units]
        if "JOIN farm.lab_documents d" in sql:
            return [
                {"unit_ids": self.docs[str(v["document_id"])]["unit_ids"]}
                for v in self.versions.values()
                if str(v["asset_id"]) == str(params[1])
            ]
        if "FROM farm.cycle_batch_links" in sql:
            return [{"unit_id": x} for x in self.batches[str(params[1])]["unit_ids"]]
        if "lab_v2:registry" in sql:
            return [
                copy.deepcopy(v)
                for (doc, _), v in self.samples.items()
                if doc == str(params[1]) and str(v["organization_id"]) == str(params[0])
            ]
        if "lab_v2:candidates" in sql:
            assert "extractor_profile=%s" in sql and len(params) == 4
            return [
                {"extraction_result": copy.deepcopy(j["extraction_result"])}
                for j in self.jobs.values()
                if str(j["document_id"]) == str(params[1])
                and str(j["source_generation"]) == str(params[2])
                and j["extractor_profile"] == params[3]
                and j["extraction_result"] is not None
            ]
        raise AssertionError(sql)

    def execute(self, sql, params=()):
        if "pg_advisory_xact_lock" in sql:
            self.locks.append(params[0])
            return
        tag = re.search(r"/\*lab_v2:(\w+)\*/", sql)
        assert tag, sql
        tag = tag[1]
        self.updates.append((tag, params))
        if tag == "update_sample":
            row = self.samples[(str(params[-2]), str(params[-1]))]
            row.update(
                sample_version=params[0],
                unit_id=params[1],
                batch_id=params[2],
                unit_ids=params[3],
                active=True,
                payload=unpack(params[4]),
                last_change_version=params[5],
            )
            return
        if tag == "remove_sample":
            row = self.samples[(str(params[-2]), str(params[-1]))]
            row.update(active=False, sample_version=row["sample_version"] + 1, last_change_version=params[0])
            return
        job = self.jobs[str(params[-1])]
        if tag == "mark_model":
            job.update(provider_profile=params[0], model_input_sha256=params[1], model_attempted_at=self.now)
        elif tag == "reference_model":
            job.update(
                provider_profile=params[0],
                model_input_sha256=params[1],
                model_reference_job_id=params[2],
                model_result=unpack(params[3]),
            )
        elif tag == "store_model":
            job["model_result"] = unpack(params[0])
        elif tag == "defer_preflight":
            job.update(status="PENDING", lease_token=None, lease_owner=None, lease_until=None,
                       preflight_failures=job.get("preflight_failures", 0) + 1,
                       preflight_retry_at=self.now + timedelta(seconds=d.PREFLIGHT_RETRY_SECONDS),
                       error_code=params[0], error=params[1])
        elif tag == "defer_cached":
            job.update(status="PENDING", lease_token=None, lease_owner=None, lease_until=None,
                       preflight_retry_at=self.now + timedelta(seconds=d.PREFLIGHT_RETRY_SECONDS),
                       error_code=params[0], error=params[1])
        elif tag == "store_extraction":
            job.update(extraction_result=unpack(params[0]), phase="APPLY_READY")
        elif tag == "store_source_evidence":
            job.update(source_evidence=unpack(params[0]), phase="EVIDENCE_READY")
        elif tag == "finish_job":
            job.update(
                status="SUCCEEDED",
                phase="DONE",
                applied_document_version=params[0],
                lease_token=None,
                lease_until=None,
                lease_owner=None,
                error="",
                error_code=None,
            )
        elif tag == "stale_job":
            job.update(status="STALE", error_code="SOURCE_CHANGED", error=params[0])
        elif tag == "attempt_limit":
            job.update(status="FAILED", error_code="ATTEMPT_LIMIT")
        elif tag == "fail_job":
            job.update(
                status="FAILED",
                error_code=params[0],
                error=params[1],
                lease_token=None,
                lease_until=None,
                lease_owner=None,
            )
        else:
            raise AssertionError(tag)


def sample(unit, sample_id=None, **fields):
    data = LabSample().model_dump(mode="json")
    data.update(fields)
    return {
        "sample_id": sample_id or uuid4(),
        "unit_id": unit,
        "batch_id": None,
        "sample": data,
        "results": [],
        "dirty_paths": [],
    }


def request(asset, samples, version=0, **updates):
    return LabSaveV2.model_validate(
        {
            "schema_version": 2,
            "client_command_id": uuid4(),
            "expected_version": version,
            "asset_id": asset,
            "title": "合成机构资料",
            "filename": None,
            "status": "ACTIVE",
            "samples": samples,
            "reason": "本地验证",
            **updates,
        }
    )


def seal(tx, asset):
    row = tx.assets[str(asset)]
    return {
        "asset_id": asset,
        "source_sha256": row["sha256"],
        "byte_size": row["byte_size"],
        "content_type": row["content_type"],
        "extractor_version": "LAB_DOCUMENT_EVIDENCE_V2",
        "state": "READY",
        "page_count": 2,
        "reference": "private/synthetic.json.gz",
        "evidence_sha256": "e" * 64,
    }


def editable(version):
    return [
        {
            "sample_id": row["sample_id"],
            "unit_id": row["unit_id"],
            "batch_id": row["batch_id"],
            "sample": copy.deepcopy(row["sample"]),
            "results": copy.deepcopy(row["results"]),
            "dirty_paths": [],
        }
        for row in version["samples"]
    ]


def create(tx, samples=None):
    unit = tx.unit()
    asset = tx.asset()
    body = request(asset, samples or [sample(unit)])
    saved = d.save_v2(tx, body, source_evidence=seal(tx, asset))
    return saved, tx.versions[(saved["document_id"], 1)]["payload"], asset


@pytest.fixture(autouse=True)
def planned_receipt_dispatch(monkeypatch):
    original = quality_reports.authorize_receipt

    def route(tx, name, response):
        if response.get("schema_version") == 2:
            return d.authorize_receipt(tx, response)
        return original(tx, name, response)

    monkeypatch.setattr(quality_reports, "authorize_receipt", route)


def test_create_is_immediately_versioned_and_queues_once_same_transaction():
    tx = MemoryTx()
    unit = tx.unit()
    asset = tx.asset()
    body = request(asset, [sample(unit)])
    first = d.save_v2(tx, body, source_evidence=seal(tx, asset))
    again = d.save_v2(tx, body, source_evidence=seal(tx, asset))
    assert again["replayed"] and first["document_id"] == again["document_id"]
    assert len(tx.docs) == len(tx.versions) == len(tx.jobs) == len(tx.receipts) == 1
    version = tx.versions[(first["document_id"], 1)]["payload"]
    assert version["samples"][0]["protected_paths"] == []
    assert "reference" not in version["source"] and next(iter(tx.jobs.values()))["phase"] == "EVIDENCE_READY"


def test_global_title_only_replays_original_result_and_cannot_change_same_uuid_body():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    update = request(asset, editable(version), 1, title="全范围授权的新名")
    first = d.save_v2(tx, update, UUID(saved["document_id"]))
    again = d.save_v2(tx, update, UUID(saved["document_id"]))
    assert again["replayed"] and first["version"] == again["version"] == 2
    assert len(tx.versions) == 2
    with pytest.raises(d.FarmError) as error:
        d.save_v2(tx, update.model_copy(update={"title": "同编号改内容"}), UUID(saved["document_id"]))
    assert error.value.code == "COMMAND_PAYLOAD_CONFLICT"


def test_partial_scope_cannot_upgrade_global_extractor_profile_while_editing_own_sample():
    tx = MemoryTx()
    a, b = tx.unit(), tx.unit()
    saved, version, asset = create(tx, [sample(a), sample(b)])
    tx.write_units, tx.read_bases = {str(a)}, {tx.units[str(a)]}
    rows = editable(version)
    rows[0]["sample"]["institution"] = "甲机构更正"
    before = copy.deepcopy((tx.docs, tx.versions, tx.samples, tx.jobs, tx.receipts))
    with pytest.raises(d.FarmError):
        d.save_v2(tx, request(asset, rows, 1), saved["document_id"], extractor_profile="FIELD_PROFILE_V2")
    assert (tx.docs, tx.versions, tx.samples, tx.jobs, tx.receipts) == before


def test_full_scope_profile_upgrade_is_global_and_checks_every_associated_unit():
    tx = MemoryTx()
    a, b = tx.unit(), tx.unit()
    saved, version, asset = create(tx, [sample(a), sample(b)])
    tx.write_checks.clear()
    updated = d.save_v2(tx, request(asset, editable(version), 1), saved["document_id"],
                        extractor_profile="FIELD_PROFILE_V2")
    current = tx.versions[(saved["document_id"], updated["version"])]["payload"]
    assert current["change_summary"]["global"] is True
    assert set(tx.write_checks) == {str(a), str(b)}
    assert current["source"]["extractor_profile"] == "FIELD_PROFILE_V2"
    assert {job["extractor_profile"] for job in tx.jobs.values()} == {d.DEFAULT_PROFILE, "FIELD_PROFILE_V2"}


def test_global_profile_upgrade_replay_returns_original_and_rechecks_full_scope():
    tx = MemoryTx()
    a, b = tx.unit(), tx.unit()
    saved, version, asset = create(tx, [sample(a), sample(b)])
    body = request(asset, editable(version), 1)
    first = d.save_v2(tx, body, saved["document_id"], extractor_profile="FIELD_PROFILE_V2")
    before = copy.deepcopy((tx.docs, tx.versions, tx.samples, tx.jobs))
    replay = d.save_v2(tx, body, saved["document_id"], extractor_profile="FIELD_PROFILE_V3")
    assert replay["replayed"] and replay["version"] == first["version"] == 2
    assert (tx.docs, tx.versions, tx.samples, tx.jobs) == before
    tx.write_units = {str(a)}
    with pytest.raises(d.FarmError):
        d.save_v2(tx, body, saved["document_id"], extractor_profile="FIELD_PROFILE_V2")
    assert (tx.docs, tx.versions, tx.samples, tx.jobs) == before


def test_editing_one_field_keeps_unchanged_manual_field_author():
    tx = MemoryTx()
    a = tx.unit()
    original_author = str(tx.actor)
    saved, version, asset = create(tx, [sample(a, institution="人工机构", sample_number="原编号")])
    tx.actor = uuid4()
    rows = editable(version)
    rows[0]["sample"]["sample_number"] = "新编号"
    d.save_v2(tx, request(asset, rows, 1), UUID(saved["document_id"]))
    changed = tx.versions[(saved["document_id"], 2)]["payload"]["samples"][0]
    assert changed["field_sources"]["sample.institution"]["actor_id"] == original_author
    assert changed["field_sources"]["sample.sample_number"]["actor_id"] == str(tx.actor)


def test_any_associated_base_reads_whole_document_but_only_own_sample_is_writable():
    tx = MemoryTx()
    a, b = tx.unit(), tx.unit()
    saved, version, asset = create(tx, [sample(a, institution="甲机构"), sample(b, institution="乙机构")])
    old_b = copy.deepcopy(tx.samples[(saved["document_id"], version["samples"][1]["sample_id"])])
    tx.write_units, tx.read_bases = {str(a)}, {tx.units[str(a)]}
    tx.write_checks.clear()
    view = d.read_version(tx, saved["document_id"])
    assert view["can_open_original"] and not view["permissions"]["can_edit_document"]
    assert [x["can_edit"] for x in view["version"]["samples"]] == [True, False]
    tx.write_checks.clear()
    rows = editable(version)
    rows[0]["sample"]["institution"] = "甲机构更正"
    changed = d.save_v2(tx, request(asset, rows, 1), saved["document_id"])
    assert changed["version"] == 2 and str(b) not in tx.write_checks
    assert tx.samples[(saved["document_id"], old_b["sample_id"].__str__())] == old_b
    assert tx.versions[(saved["document_id"], 2)]["payload"]["samples"][1] == version["samples"][1]


@pytest.mark.parametrize("kind", ["other_field", "remove_other", "title", "file", "status"])
def test_partial_actor_cannot_modify_other_sample_or_global_fields(kind):
    tx = MemoryTx()
    a, b = tx.unit(), tx.unit()
    saved, version, asset = create(tx, [sample(a), sample(b)])
    replacement = tx.asset("b" * 64)
    tx.write_units, tx.read_bases = {str(a)}, {tx.units[str(a)]}
    rows, options = editable(version), {}
    if kind == "other_field":
        rows[1]["sample"]["sample_number"] = "篡改乙样本"
    elif kind == "remove_other":
        rows.pop()
    elif kind == "title":
        options["title"] = "全局新名"
    elif kind == "file":
        asset = replacement
    else:
        options["status"] = "INACTIVE"
    before = copy.deepcopy((tx.docs, tx.versions, tx.samples, tx.jobs))
    with pytest.raises(d.FarmError):
        d.save_v2(
            tx, request(asset, rows, 1, **options), saved["document_id"], source_evidence=seal(tx, asset)
        )
    assert (tx.docs, tx.versions, tx.samples, tx.jobs) == before


def test_target_change_checks_old_and_new_and_removed_id_cannot_bypass_old_scope():
    tx = MemoryTx()
    a, b = tx.unit(), tx.unit()
    saved, version, asset = create(tx, [sample(a), sample(b)])
    removed = version["samples"][1]
    rows = editable(version)[:1]
    d.save_v2(tx, request(asset, rows, 1), saved["document_id"])
    assert not tx.samples[(saved["document_id"], removed["sample_id"])]["active"]
    tx.write_units = {str(a)}
    rows.append(sample(a, UUID(removed["sample_id"])))
    with pytest.raises(d.FarmError):
        d.save_v2(tx, request(asset, rows, 2), saved["document_id"])


def test_same_original_clear_is_protected_and_replace_only_adopts_new_dirty_values():
    tx = MemoryTx()
    a = tx.unit()
    saved, version, asset = create(tx, [sample(a, institution="旧人工机构", sample_number="0")])
    rows = editable(version)
    rows[0]["sample"]["institution"] = None
    d.save_v2(tx, request(asset, rows, 1), saved["document_id"])
    current = tx.versions[(saved["document_id"], 2)]["payload"]
    assert "sample.institution" in current["samples"][0]["protected_paths"]
    replacement = tx.asset("b" * 64)
    rows = editable(current)
    rows[0]["sample"]["sample_number"] = "0"
    rows[0]["sample"]["institution"] = "新原件后重填"
    rows[0]["dirty_paths"] = ["sample.institution"]
    d.save_v2(tx, request(replacement, rows, 2), saved["document_id"], source_evidence=seal(tx, replacement))
    new = tx.versions[(saved["document_id"], 3)]["payload"]
    assert new["source"]["generation"] != current["source"]["generation"]
    assert new["samples"][0]["sample"]["institution"] == "新原件后重填"
    assert new["samples"][0]["sample"]["sample_number"] is None
    assert new["samples"][0]["protected_paths"] == ["sample.institution"]
    assert (
        tx.versions[(saved["document_id"], 1)]["payload"]["samples"][0]["sample"]["institution"]
        == "旧人工机构"
    )


def test_unowned_dirty_intent_is_not_ignored_and_evidence_mismatch_never_publishes():
    tx = MemoryTx()
    a, b = tx.unit(), tx.unit()
    saved, version, asset = create(tx, [sample(a), sample(b)])
    tx.write_units = {str(a)}
    rows = editable(version)
    rows[1]["dirty_paths"] = ["sample.institution"]
    with pytest.raises(d.FarmError):
        d.save_v2(tx, request(asset, rows, 1), saved["document_id"])
    tx2 = MemoryTx()
    a2, asset2 = tx2.unit(), tx2.asset()
    bad = seal(tx2, asset2) | {"source_sha256": "f" * 64}
    with pytest.raises(d.FarmError, match="不一致"):
        d.save_v2(tx2, request(asset2, [sample(a2)]), source_evidence=bad)
    assert not tx2.docs and not tx2.jobs


def test_scope_revocation_and_company_change_do_not_replay_or_recreate_success():
    tx = MemoryTx()
    a, asset = tx.unit(), tx.asset()
    body = request(asset, [sample(a)])
    first = d.save_v2(tx, body, source_evidence=seal(tx, asset))
    tx.write_units.clear()
    with pytest.raises(d.FarmError):
        d.save_v2(tx, body, source_evidence=seal(tx, asset))
    assert len(tx.docs) == len(tx.receipts) == 1
    tx.org = uuid4()
    with pytest.raises(d.FarmError):
        d.read_version(tx, first["document_id"])


def test_history_access_follows_current_correct_association_not_old_mistake():
    tx = MemoryTx()
    a, b = tx.unit(), tx.unit()
    saved, version, asset = create(tx, [sample(a)])
    rows = editable(version)
    rows[0]["unit_id"] = str(b)
    d.save_v2(tx, request(asset, rows, 1), saved["document_id"])
    tx.read_bases = {tx.units[str(a)]}
    with pytest.raises(d.FarmError):
        d.read_version(tx, saved["document_id"], 1)
    tx.read_bases = {tx.units[str(b)]}
    assert d.read_version(tx, saved["document_id"], 1)["is_historical"]


def test_invalid_explicit_history_version_does_not_silently_open_current():
    tx = MemoryTx()
    saved, _, _ = create(tx)
    for version in [0, -1, True, "1"]:
        with pytest.raises(d.FarmError) as error:
            d.read_version(tx, saved["document_id"], version)
        assert error.value.code == "VALIDATION_FAILED"
