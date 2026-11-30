"""资质证照/其他资料保存：不建样本与识别任务、公司/基地/塘写权限、改分类。"""

from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest

from huahai_iot_farm import lab_documents as d
from huahai_iot_farm.repository import FarmError, fail
from tests.farm.test_lab_documents_v2 import (  # noqa: F401
    MemoryTx,
    planned_receipt_dispatch,
    request,
    sample,
    seal,
)


class ScopeTx(MemoryTx):
    """在原内存夹具上加基地写权限与公司负责人身份。"""

    def __init__(self):
        super().__init__()
        self.write_stations, self.owner = set(), False

    def is_company_permission_owner(self):
        return self.owner

    def resource(self, kind, identity, lock=False):
        if kind != "station":
            return super().resource(kind, identity)
        self.write_checks.append(("station", str(identity)))
        if str(identity) not in self.write_stations:
            fail()
        return {"station_id": UUID(str(identity))}

    def execute(self, sql, params=()):
        if "/*lab_v2:stale_document_jobs*/" in sql:
            for job in self.jobs.values():
                if str(job["document_id"]) == str(params[-1]) and job["status"] in {"PENDING", "RUNNING"}:
                    job.update(status="STALE", error_code="SOURCE_CHANGED", lease_token=None,
                               lease_owner=None, lease_until=None)
            return
        return super().execute(sql, params)

    def station(self):
        identity = uuid4()
        self.write_stations.add(str(identity))
        return identity


def record(asset, version=0, **updates):
    return request(asset, [], version, category="QUALIFICATION", **updates)


def save(tx, body, document_id=None):
    return d.save_v2(tx, body, document_id, source_evidence=seal(tx, body.asset_id))


def test_legacy_request_without_category_keeps_lab_report_flow():
    tx = ScopeTx()
    unit, asset = tx.unit(), tx.asset()
    saved = save(tx, request(asset, [sample(unit)]))
    assert len(tx.samples) == 1 and len(tx.jobs) == 1 and saved["extraction_job_id"]
    payload = tx.versions[(saved["document_id"], 1)]["payload"]
    assert payload["category"] == "LAB_REPORT" and payload["scope_level"] == "UNIT"
    row = tx.docs[saved["document_id"]]
    assert row["category"] == "LAB_REPORT" and row["station_ids"] == [] and row["valid_until"] is None


def test_qualification_company_creates_no_samples_or_job():
    tx = ScopeTx()
    tx.owner = True
    tx.lab_dispatch_authority = True  # 若误走受理会因缺少 PG 角色而报错
    saved = save(tx, record(tx.asset(), scope_level="COMPANY"))
    assert tx.samples == {} and tx.jobs == {} and saved["extraction_job_id"] is None
    row = tx.docs[saved["document_id"]]
    assert row["scope_level"] == "COMPANY" and row["unit_ids"] == [] and row["station_ids"] == []
    payload = tx.versions[(saved["document_id"], 1)]["payload"]
    assert payload["samples"] == [] and payload["category"] == "QUALIFICATION"


def test_station_scope_checks_every_station():
    tx = ScopeTx()
    allowed, denied = tx.station(), uuid4()
    with pytest.raises(FarmError) as error:
        save(tx, record(tx.asset(), scope_level="STATION", station_ids=[allowed, denied]))
    assert error.value.status in {403, 404}
    assert tx.docs == {} and tx.versions == {}


def test_pond_only_actor_cannot_write_station_or_company():
    tx = ScopeTx()
    unit = tx.unit()
    station = tx.units[str(unit)]  # 塘所在基地，但没有基地写权限
    for scope in ({"scope_level": "STATION", "station_ids": [station]}, {"scope_level": "COMPANY"}):
        with pytest.raises(FarmError) as error:
            save(tx, record(tx.asset(), **scope))
        assert error.value.status in {403, 404}
    assert tx.docs == {}
    saved = save(tx, record(tx.asset(), scope_level="UNIT", unit_ids=[unit]))
    assert tx.docs[saved["document_id"]]["unit_ids"] == [unit]


def test_switch_lab_report_to_qualification_deactivates_samples():
    tx = ScopeTx()
    unit, asset = tx.unit(), tx.asset()
    saved = save(tx, request(asset, [sample(unit), sample(unit)]))
    jobs = len(tx.jobs)
    document_id = UUID(saved["document_id"])
    updated = save(tx, record(asset, 1, scope_level="UNIT", unit_ids=[unit]), document_id)
    assert updated["extraction_job_id"] is None and len(tx.jobs) == jobs
    assert [row["active"] for row in tx.samples.values()] == [False, False]
    row = tx.docs[saved["document_id"]]
    assert row["category"] == "QUALIFICATION" and row["current_version"] == 2


def test_change_scope_checks_old_scope_too():
    tx = ScopeTx()
    tx.owner = True
    asset = tx.asset()
    saved = save(tx, record(asset, scope_level="COMPANY"))
    tx.owner = False
    station = tx.station()
    with pytest.raises(FarmError) as error:
        save(tx, record(asset, 1, scope_level="STATION", station_ids=[station]), UUID(saved["document_id"]))
    assert error.value.status == 403
    assert tx.docs[saved["document_id"]]["scope_level"] == "COMPANY"


def test_switch_back_to_lab_report_requires_samples():
    with pytest.raises(ValueError):
        request(uuid4(), [], 1)


def test_valid_until_persisted_on_row_and_payload():
    tx = ScopeTx()
    unit = tx.unit()
    saved = save(tx, record(tx.asset(), unit_ids=[unit], valid_until=date(2027, 6, 30)))
    assert tx.docs[saved["document_id"]]["valid_until"] == date(2027, 6, 30)
    assert tx.versions[(saved["document_id"], 1)]["payload"]["valid_until"] == "2027-06-30"


def test_switch_to_company_qualification_stales_pending_job_and_queue_moves_on():
    tx = ScopeTx()
    tx.owner = True
    unit, asset = tx.unit(), tx.asset()
    switched = save(tx, request(asset, [sample(unit)]))
    other = save(tx, request(tx.asset("b" * 64), [sample(unit)]))
    job = tx.jobs[switched["extraction_job_id"]]
    job["created_at"] = tx.now - timedelta(minutes=5)  # 最早的 PENDING
    save(tx, record(asset, 1, scope_level="COMPANY"), UUID(switched["document_id"]))
    assert job["status"] == "STALE"
    claimed = d.claim_extraction(tx)
    assert claimed and str(claimed["job_id"]) == other["extraction_job_id"]
    # 兜底：即使任务没被作废，认领到非检测报告也只标 STALE、返回 None
    job.update(status="PENDING")
    assert d.claim_extraction(tx, job["job_id"]) is None and job["status"] == "STALE"


def test_switch_back_to_lab_report_with_same_original_queues_new_job():
    tx = ScopeTx()
    unit, asset = tx.unit(), tx.asset()
    saved = save(tx, request(asset, [sample(unit)]))
    document_id = UUID(saved["document_id"])
    first = tx.jobs[saved["extraction_job_id"]]
    save(tx, record(asset, 1, scope_level="UNIT", unit_ids=[unit]), document_id)
    assert first["status"] == "STALE"
    back = save(tx, request(asset, [sample(unit)], 2), document_id)
    job = tx.jobs[back["extraction_job_id"]]
    assert job["job_id"] != first["job_id"] and job["status"] == "PENDING"
    payload = tx.versions[(saved["document_id"], 3)]["payload"]
    assert payload["category"] == "LAB_REPORT" and len(payload["samples"]) == 1
    assert payload["samples"][0]["source_generation"] == payload["source"]["generation"]
