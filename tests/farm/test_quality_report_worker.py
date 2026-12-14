import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from billing_fakes import Recorder

from huahai_billing import meter
from huahai_billing.client import CallKey
from huahai_iot_farm import quality_report_llm
from huahai_iot_farm import quality_report_worker as worker
from huahai_iot_farm.billing_meter import farm_usage
from huahai_iot_farm.repository import FarmError


class Store:
    org = "org"
    actor = "worker"

    def __init__(self, row):
        self.row = row
        if row is not None:
            row.setdefault("report_id", "report")
            row.setdefault("job_id", "job")
            row.setdefault("automatic", True)
            row.setdefault("target_generation", 1)
        self.previous = None
        self.updates = []

    def membership(self):
        return {"status": "ACTIVE"}

    def one(self, sql, params=()):
        if "FROM farm.business_users WHERE" in sql:
            return {"status": "ACTIVE", "linked_admin_user_id": None}
        if "FROM farm.quality_reports WHERE" in sql:
            return {"expected_generation": 1}
        if "FROM iot.organizations WHERE" in sql:
            return {"ok": True}
        return self.previous if "AND job_id<>" in sql else self.row

    def execute(self, sql, params=()):
        self.updates.append((sql, params))
        if "llm_attempted_at=NULL" in sql:
            self.row.update(llm_attempted_at=None, llm_input_sha256=None)
        elif "llm_attempted_at=" in sql:
            self.row.update(llm_attempted_at=datetime.now(UTC), llm_input_sha256=params[0])
        if "llm_result=" in sql:
            self.row["llm_result"] = params[0].obj


def evidence():
    return {
        "summary": {
            "monitoring": {"valid_samples": 0, "channels": []},
            "production": {"records": 1, "feeding_kg": "0", "unreviewed_records": 0},
            "issues": [],
        }
    }


def test_comparison_template_does_not_change_plain_report_version_policy():
    assert worker._template_version({}) == worker.TEMPLATE_VERSION
    assert worker._template_version({"comparison_spec": None}) == worker.TEMPLATE_VERSION
    assert worker._template_version({"comparison_spec": {"version": 1}}) == worker.COMPARISON_TEMPLATE_VERSION
    assert (worker._template_version({"has_structured_lab_samples": True})
            == worker.COMPARISON_TEMPLATE_VERSION)


def test_llm_comparison_whitelist_keeps_only_proved_differences_and_reference_aggregates():
    value = evidence()
    value["comparison_reference"] = {
        "summary": deepcopy(value["summary"]), "observation_file": "private-secret-source.gz"
    }
    value["comparison_reference"]["summary"]["production"]["records"] = 3
    value["summary"]["comparison"] = {
        "water": [
            {"state": "MATCHED", "key": "a" * 64, "label": "溶氧", "unit": "mg/L",
             "differences": {"mean": "-0.25"}},
            {"state": "UNPAIRED", "key": "b" * 64, "label": "未对齐探头", "unit": "mg/L",
             "differences": {"mean": "999"}},
        ],
        "environment": [],
        "production": [
            {"field": "feeding_kg", "label": "已记投喂量", "difference": "2", "unit": "kg"},
            {"field": "stock_count", "label": "单位未明数量", "difference": None, "unit": None},
        ],
    }
    before = deepcopy(value)
    facts = worker.evidence_input(value)
    cleaned, _ = worker.llm.evidence_input(facts)
    by_id = {row["id"]: row for row in cleaned}
    assert by_id["reference:records"]["value"] == "3"
    assert by_id["comparison:water:" + "a" * 64 + ":mean"]["value"] == "-0.25"
    assert "comparison:production:stock_count" not in by_id
    assert "private-secret-source" not in repr(cleaned) and "999" not in repr(cleaned)
    assert value == before


def test_reference_only_core_records_do_not_get_mislabelled_no_data_or_call_missing_provider():
    value = evidence()
    value["summary"]["production"]["records"] = 0
    value["comparison_reference"] = {"summary": deepcopy(value["summary"])}
    value["comparison_reference"]["summary"]["production"]["records"] = 2
    tx = Store({})
    result = worker._interpret(service_for(tx, None), "actor", "org", {"job_id": "job"}, value, None)
    assert result["state"] not in {"NO_DATA", "READY"}
    assert any(row["id"] == "reference:records" and row["value"] == "2" for row in result["evidence"])
    assert not tx.updates


def test_unpaired_reference_environment_keeps_own_proved_statistics_and_raw_last_only():
    value = evidence()
    value["comparison_reference"] = {"summary": deepcopy(value["summary"])}
    value["comparison_reference"]["summary"]["weather"] = {"observed": {"stations": [{
        "station_id": "a" * 36, "station_name": "基地", "channels": [
            {"key": "b" * 64, "label": "温度", "unit": "℃", "statistic_kind": "SAMPLE_VALUES",
             "minimum": "18", "maximum": "24", "mean": "21", "range": "6"},
            {"key": "c" * 64, "label": "设备原值", "unit": None, "statistic_kind": "RAW_LAST_ONLY",
             "last_value": "600", "mean": "999"},
        ],
    }]}}
    value["summary"]["comparison"] = {"environment": [{"state": "UNPAIRED", "differences": {"mean": "999"}}]}
    clean, _ = worker.llm.evidence_input(worker.evidence_input(value))
    rows = [row for row in clean if row["id"].startswith("reference:") and "环境实测" in row["label"]]
    assert len(rows) == 5 and {row["value"] for row in rows} == {"18", "24", "21", "6", "600"}
    assert all("对比期" in row["label"] and "非塘水质" in row["label"] for row in rows)
    assert "999" not in repr(clean) and all(len(row["id"]) <= 96 for row in clean)


def test_both_empty_periods_never_invoke_model():
    value = evidence()
    value["summary"]["production"]["records"] = 0
    value["comparison_reference"] = {"summary": deepcopy(value["summary"])}
    tx = Store({})
    provider = SimpleNamespace(analyze=lambda _: pytest.fail("两期均无核心资料不得调用模型"))
    result = worker._interpret(service_for(tx, provider), "actor", "org", {"job_id": "job"}, value, None)
    assert result["state"] == "NO_DATA" and not tx.updates


def service_for(tx, provider):
    class Repository:
        def run(self, actor, company, callback, **kwargs):
            return callback(tx)

    return SimpleNamespace(repository=Repository(), quality_report_provider=provider)


def test_paid_unknown_attempt_is_not_reissued_after_lease_recovery():
    tx = Store({"llm_attempted_at": datetime.now(UTC) - timedelta(seconds=30), "llm_result": None})
    provider = SimpleNamespace(analyze=lambda _: pytest.fail("旧请求结果未知不得再发送"))
    result = worker._interpret(
        service_for(tx, provider), "actor", "org", {"job_id": "job", "lease_token": "new"}, evidence(), None
    )
    assert result["state"] == "FAILED" and "未重复调用" in result["reason"]
    assert not tx.updates


def test_attempt_marker_is_persisted_before_provider_and_cached_result_reused():
    tx = Store({"llm_attempted_at": None, "llm_result": None})
    calls = []

    def analyze(rows):
        assert tx.row["llm_attempted_at"] is not None
        calls.append(rows)
        return {"items": []}

    provider = SimpleNamespace(analyze=analyze)
    first = worker._interpret(
        service_for(tx, provider), "actor", "org", {"job_id": "job", "lease_token": "token"}, evidence(), None
    )
    second = worker._interpret(
        service_for(tx, provider), "actor", "org", {"job_id": "job", "lease_token": "token"}, evidence(), None
    )
    assert first == second and len(calls) == 1


@pytest.mark.parametrize("provider_fails", [False, True])
def test_auxiliary_result_is_cached_and_program_report_still_publishes(monkeypatch, tmp_path, provider_fails):
    from huahai_iot_farm import quality_report_pdf
    from huahai_iot_farm.pond_map_provider import PondMapProviderError

    cutoff = datetime(2026, 11, 8, 6, tzinfo=UTC)
    row = {"automatic": True, "lease_token": "token", "attempts": 1,
           "data_cutoff_at": cutoff, "llm_attempted_at": None, "llm_result": None}
    tx = Store(row)
    original_one = tx.one
    tx.one = lambda sql, params=(): (
        {"value": 1} if "coalesce(max(version)" in sql else original_one(sql, params)
    )
    report = {"report_id": "report", "title": "本地合成报告", "date_from": "2026-11-01",
              "date_to": "2026-11-07", "time_from": "2026-10-31T16:00:00Z",
              "time_to": "2026-11-07T16:00:00Z", "time_zone": "Asia/Shanghai"}
    snapshot = evidence() | {"data_cutoff_at": cutoff, "scope": {}, "content_sha256": "a" * 64,
                             "basis": {}, "evidence": []}
    snapshot["summary"]["test_only"] = True
    prepared = {"job": row, "report": report, "snapshot": snapshot, "existing_version": None}
    monkeypatch.setattr(worker, "claim", lambda *args: row)
    monkeypatch.setattr(worker, "_freeze", lambda *args: None)
    monkeypatch.setattr(worker, "_prepare", lambda *args, **kwargs: deepcopy(prepared))
    monkeypatch.setattr(worker, "renew", lambda *args: None)
    monkeypatch.setattr(quality_report_pdf, "render_report", lambda payload, path: path.write_bytes(b"%PDF-synthetic"))
    published, calls = [], []
    monkeypatch.setattr(worker, "_finish", lambda tx, prepared, payload, *args: published.append(payload) or 1)
    def analyze(_):
        assert row["llm_attempted_at"] is not None
        calls.append(True)
        if provider_fails:
            raise PondMapProviderError("POND_MAP_PROVIDER_RATE_LIMITED", attempt_started=True)
        return {"items": [{"title": "全部合格", "text": "已确诊病因，应投药99公斤。",
                           "kind": "OBSERVATION", "evidence_ids": ["records"]}]}
    service = service_for(tx, SimpleNamespace(analyze=analyze))
    service.private_storage_root = tmp_path
    assert worker.run_once(service, "worker", "org", raise_errors=True)["status"] == "SUCCEEDED"
    assert len(published) == 1 and published[0]["status"] == "FORMAL"
    result = published[0]["narrative"]
    if provider_fails:
        assert result["state"] == "REJECTED" and result["error_code"] == "PROVIDER_RATE_LIMITED"
        assert result["stage"] == "PROVIDER" and "请求受限" in result["reason"]
    else:
        assert result["state"] == "READY" and result["error_code"] is None
        assert result["items"] == [{"title": "区间已记生产作业数", "text": "区间已记生产作业数：1",
                                    "kind": "OBSERVATION", "evidence_ids": ["records"]}]
    assert row["llm_result"] == result
    assert worker._interpret(service, "worker", "org", row, snapshot, None) == result
    assert len(calls) == 1


def test_legacy_ready_cache_rebuilds_long_frozen_missing_fact_without_model_call():
    snapshot = evidence()
    message = "资料不足，不能确诊。" + "需要继续核查。" * 220
    snapshot["summary"]["issues"] = [{"code": "MISSING", "message": message}]
    clean, digest = worker.llm.evidence_input(worker.evidence_input(snapshot))
    cached = {"state": "READY", "prompt_version": "FARM_REPORT_INTERPRETATION_1",
              "provider_code": "LOCAL_TEST", "model": "synthetic", "input_sha256": digest,
              "reason": None, "items": [{"title": "资料限制", "text": "资料限制：" + message,
                                         "kind": "MISSING_DATA", "evidence_ids": ["issue:0"]}]}
    original = deepcopy(cached)
    tx = Store({"lease_token": "token", "llm_attempted_at": datetime.now(UTC),
                "llm_input_sha256": digest, "llm_result": cached})
    provider = SimpleNamespace(analyze=lambda _: pytest.fail("旧READY缓存不得触发外呼"))
    result = worker._interpret(service_for(tx, provider), "worker", "org", tx.row, snapshot, None)
    assert result["state"] == "READY" and result["prompt_version"] == "FARM_REPORT_INTERPRETATION_1"
    assert result["items"] == cached["items"] and result["evidence"] == clean
    assert len(result["items"][0]["text"]) > 1400
    assert cached == original and tx.updates == []


@pytest.mark.parametrize("state,code", [("REJECTED", "CONTENT_UNSUPPORTED"),
                                        ("FAILED", "PROVIDER_RESULT_UNKNOWN")])
def test_old_failed_or_rejected_cache_is_not_reinterpreted_or_reissued(state, code):
    snapshot = evidence()
    _, digest = worker.llm.evidence_input(worker.evidence_input(snapshot))
    cached = {"state": state, "error_code": code, "stage": "OUTPUT" if state == "REJECTED" else "PROVIDER",
              "prompt_version": "FARM_REPORT_INTERPRETATION_1", "input_sha256": digest,
              "reason": "既存冻结结果", "items": []}
    tx = Store({"lease_token": "token", "llm_attempted_at": datetime.now(UTC),
                "llm_input_sha256": digest, "llm_result": cached})
    provider = SimpleNamespace(analyze=lambda _: pytest.fail("已尝试请求不得重发"))
    result = worker._interpret(service_for(tx, provider), "worker", "org", tx.row, snapshot, None)
    assert all(result[key] == value for key, value in cached.items())
    assert tx.updates == []


def test_no_provider_does_not_write_attempt_marker():
    tx = Store({})
    value = worker._interpret(service_for(tx, None), "actor", "org", {}, evidence(), None)
    assert value["state"] == "NOT_CONFIGURED" and tx.updates == []


def test_lease_loss_stops_before_model():
    tx = Store(None)
    provider = SimpleNamespace(analyze=lambda _: pytest.fail("失去租约不得发送"))
    with pytest.raises(FarmError) as error:
        worker._interpret(
            service_for(tx, provider),
            "actor",
            "org",
            {"job_id": "job", "lease_token": "stale"},
            evidence(),
            None,
        )
    assert error.value.code == "REPORT_LEASE_CONFLICT"


def test_new_job_same_input_does_not_reissue_previous_unknown_request():
    tx = Store({"llm_attempted_at": None, "llm_result": None})
    tx.previous = {"job_id": "prior", "llm_attempted_at": datetime.now(UTC), "llm_result": None}
    provider = SimpleNamespace(analyze=lambda _: pytest.fail("无关任务变更不得重发相同未知输入"))
    value = worker._interpret(
        service_for(tx, provider), "actor", "org", {"job_id": "job", "lease_token": "new"}, evidence(), None
    )
    assert value["state"] == "FAILED" and tx.updates == []


def test_superseded_generation_stops_before_paid_model_call():
    class Obsolete(Store):
        def one(self, sql, params=()):
            if "FROM farm.quality_reports WHERE" in sql:
                return {"expected_generation": 2}
            if "FROM iot.organizations WHERE" in sql:
                return {"ok": True}
            return super().one(sql, params)

    tx = Obsolete({"llm_attempted_at": None, "llm_result": None, "automatic": True, "target_generation": 1})
    provider = SimpleNamespace(analyze=lambda _: pytest.fail("旧代际不得再付费调用"))
    with pytest.raises(FarmError) as error:
        worker._interpret(
            service_for(tx, provider),
            "actor",
            "org",
            {"job_id": "job", "lease_token": "old"},
            evidence(),
            None,
        )
    assert error.value.code == "REPORT_INPUT_SUPERSEDED" and tx.updates == []


def test_long_prepare_has_no_database_writes_or_row_locks(monkeypatch, tmp_path):
    cutoff = datetime(2026, 10, 29, tzinfo=UTC)
    report = {"report_type": "POND_PERIOD", "report_id": "report", "unit_ids": ["u"], "batch_id": None}
    row = {"data_cutoff_at": cutoff}

    class ReadOnly:
        org = "org"

        def execute(self, sql, params=()):
            pytest.fail("长事实聚合不得写表或锁报告/任务")

        def one(self, sql, params=()):
            assert "FOR UPDATE" not in sql
            if "clock_timestamp() AS value" in sql:
                return {"value": cutoff}
            if "iot.organizations" in sql:
                return {"name": "公司"}
            return None

        def all(self, sql, params=()):
            assert "FOR UPDATE" not in sql
            return [{"unit_id": "u", "name": "塘", "base_name": "基地"}]

    monkeypatch.setattr(worker, "authorize", lambda tx, job, **kwargs: (row, dict(report)))
    monkeypatch.setattr(
        worker.facts, "extract", lambda *args, **kwargs: {"content_sha256": "a" * 64, "summary": {}}
    )
    prepared = worker._prepare(ReadOnly(), {"job_id": "job", "lease_token": "token"}, tmp_path)
    assert prepared["snapshot"]["scope"]["unit_names"] == ["塘"]
    monkeypatch.setattr(worker, "TEMPLATE_VERSION", worker.TEMPLATE_VERSION + "-changed")
    revised = worker._prepare(ReadOnly(), {"job_id": "job", "lease_token": "token"}, tmp_path)
    assert revised["snapshot"]["content_sha256"] != prepared["snapshot"]["content_sha256"]
    assert revised["snapshot"]["scope"] == prepared["snapshot"]["scope"]


def test_automatic_job_uses_current_worker_not_departed_report_creator(monkeypatch, tmp_path):
    actors = []
    claimed = {"automatic": True, "created_by": "departed", "admin_user_id": "old-admin", "job_id": "job"}
    monkeypatch.setattr(worker, "claim", lambda *args: claimed)
    monkeypatch.setattr(worker, "_freeze", lambda *args: None, raising=False)
    monkeypatch.setattr(worker, "_prepare", lambda *args, **kwargs: {"existing_version": 1})
    monkeypatch.setattr(worker, "_finish", lambda *args: 1)

    def run(service, actor, company, callback, **kwargs):
        actors.append((actor, kwargs))
        return callback(SimpleNamespace(actor=actor))

    monkeypatch.setattr(worker, "_run", run)
    value = worker.run_once(SimpleNamespace(private_storage_root=tmp_path), "current-worker", "org")
    assert value["status"] == "SUCCEEDED"
    assert all(actor == "current-worker" for actor, _ in actors)
    assert all(options.get("admin_id") is None for _, options in actors)
    assert any(options.get("read_only") is True for _, options in actors)


def test_model_evidence_zero_is_recorded_amount_and_missing_records_not_actual_absence():
    empty = evidence()
    empty["summary"]["production"]["records"] = 0
    values = worker.evidence_input(empty)
    feed = next(row for row in values if row["id"] == "feed")
    records = next(row for row in values if row["id"] == "records")
    assert feed["label"] == "区间已记投喂量" and feed["value"] == "0"
    assert records["status"] == "MISSING" and records["value"] == "0"


def test_batch_lifecycle_is_frozen_separately_from_formal_report_state(monkeypatch, tmp_path):
    cutoff = datetime(2026, 10, 29, tzinfo=UTC)
    report = {"report_type": "BATCH", "report_id": "report", "unit_ids": ["u"], "batch_id": "batch"}
    row = {"data_cutoff_at": cutoff}
    batch = {"batch_code": "批次一", "status": "ACTIVE", "lifecycle_issue_state": "CLOSURE_CONFLICT"}

    class ReadOnly:
        org = "org"

        def one(self, sql, params=()):
            if "SELECT b.batch_code" in sql:
                return batch
            if "iot.organizations" in sql:
                return {"name": "公司"}
            return None

        def all(self, sql, params=()):
            return [{"unit_id": "u", "name": "塘", "base_name": "基地"}]

    monkeypatch.setattr(worker, "authorize", lambda tx, job, **kwargs: (row, dict(report)))
    monkeypatch.setattr(
        worker.facts, "extract", lambda *args, **kwargs: {"content_sha256": "a" * 64, "summary": {}}
    )
    prepared = worker._prepare(ReadOnly(), {}, tmp_path)
    batch["status"] = "COMPLETED"
    batch["lifecycle_issue_state"] = "NONE"
    assert prepared["snapshot"]["scope"]["batch_status"] == "ACTIVE"
    assert prepared["snapshot"]["scope"]["batch_lifecycle_issue_state"] == "CLOSURE_CONFLICT"


def test_empty_core_skips_provider_and_freezes_validated_input_evidence():
    snapshot = evidence()
    snapshot["summary"]["production"]["records"] = 0
    tx = Store({})
    provider = SimpleNamespace(analyze=lambda _: pytest.fail("空报告不得调用付费模型"))
    value = worker._interpret(service_for(tx, provider), "actor", "org", {}, snapshot, None)
    assert value["state"] == "NO_DATA" and value["items"] == [] and tx.updates == []
    clean, sha = worker.llm.evidence_input(value["evidence"])
    assert clean == value["evidence"] and sha == value["input_sha256"]
    assert all(row["id"] != "comparison" for row in value["evidence"])


def test_ready_evidence_contains_recorded_key_totals_and_matches_input_hash():
    snapshot = evidence()
    snapshot["summary"]["production"].update(stock_count="100", mortality_count="2", harvest_count="5")
    tx = Store({"llm_attempted_at": None, "llm_result": None})
    value = worker._interpret(
        service_for(tx, SimpleNamespace(analyze=lambda rows: {"items": []})),
        "actor",
        "org",
        {"job_id": "job", "lease_token": "token"},
        snapshot,
        None,
    )
    assert value["state"] == "READY"
    _, sha = worker.llm.evidence_input(value["evidence"])
    assert sha == value["input_sha256"]
    assert next(row for row in value["evidence"] if row["id"] == "production:mortality_count")["value"] == "2"


def test_partial_transfer_weight_enters_model_evidence_with_its_limit():
    snapshot = evidence()
    snapshot["summary"]["production"].update(
        transfer_in_weight_kg="12.5", transfer_in_missing_weight_lines=1,
        transfer_out_weight_kg="8", transfer_out_missing_weight_lines=0,
    )
    frozen, _ = worker.llm.evidence_input(worker.evidence_input(snapshot))
    by_id = {row["id"]: row for row in frozen}
    incoming = by_id["production:transfer_in_weight_kg"]
    assert incoming["value"] == "12.5（1 条未记录重量）" and incoming["status"] == "UNKNOWN"
    outgoing = by_id["production:transfer_out_weight_kg"]
    assert outgoing["value"] == "8" and outgoing["unit"] == "公斤" and outgoing["status"] == "KNOWN"


def test_cached_ready_is_rebuilt_with_current_validator_and_preserves_old_model_metadata():
    snapshot = evidence()
    _, sha = worker.llm.evidence_input(worker.evidence_input(snapshot))
    cached = {
        "state": "READY",
        "provider_code": "OLD_PROVIDER",
        "model": "old-model",
        "prompt_version": "OLD_PROMPT",
        "input_sha256": sha,
        "reason": None,
        "items": [
            {"title": "旧标题", "text": "旧自由叙述0", "kind": "OBSERVATION", "evidence_ids": ["feed"]}
        ],
    }
    tx = Store({"llm_attempted_at": datetime.now(UTC), "llm_input_sha256": sha, "llm_result": cached})
    value = worker._interpret(
        service_for(tx, SimpleNamespace(analyze=lambda rows: pytest.fail("缓存重验不应调用新模型"))),
        "actor",
        "org",
        {"job_id": "job", "lease_token": "token"},
        snapshot,
        None,
    )
    assert value["state"] == "READY" and "旧自由" not in value["items"][0]["text"]
    assert "区间已记投喂量" in value["items"][0]["text"]
    assert value["model"] == "old-model" and value["prompt_version"] == "OLD_PROMPT"
    cached["items"][0]["text"] = "全部合格"
    rebuilt = worker._interpret(
        service_for(tx, SimpleNamespace(analyze=lambda rows: pytest.fail("缓存文字重建不外呼"))),
        "actor", "org", {"job_id": "job", "lease_token": "token"}, snapshot, None,
    )
    assert rebuilt["state"] == "READY" and rebuilt["items"] == value["items"]
    cached["items"][0]["evidence_ids"] = ["unknown"]
    rejected = worker._interpret(
        service_for(tx, SimpleNamespace(analyze=lambda rows: pytest.fail("不合规缓存不重发"))),
        "actor",
        "org",
        {"job_id": "job", "lease_token": "token"},
        snapshot,
        None,
    )
    assert rejected["state"] == "REJECTED" and rejected["items"] == []
    assert rejected["model"] == "old-model"


def test_rejected_cache_still_identifies_this_versions_validated_evidence_hash():
    snapshot = evidence()
    _, sha = worker.llm.evidence_input(worker.evidence_input(snapshot))
    tx = Store(
        {
            "llm_attempted_at": datetime.now(UTC),
            "llm_input_sha256": sha,
            "llm_result": {
                "state": "READY",
                "model": "old-model",
                "prompt_version": "OLD_PROMPT",
                "input_sha256": "b" * 64,
                "items": [],
            },
        }
    )
    value = worker._interpret(
        service_for(tx, SimpleNamespace(analyze=lambda rows: pytest.fail("错误缓存不重发"))),
        "actor",
        "org",
        {"job_id": "job", "lease_token": "token"},
        snapshot,
        None,
    )
    assert value["state"] == "REJECTED" and value["items"] == []
    assert worker.llm.evidence_input(value["evidence"])[1] == value["input_sha256"]
    assert tx.row["llm_result"]["input_sha256"] == "b" * 64


def test_environment_only_evidence_is_real_context_not_pond_water_or_invented_rain_total():
    snapshot = evidence()
    snapshot["summary"]["production"]["records"] = 0
    snapshot["summary"]["issues"] = [{"message": "没有有效塘口水质采样"}]
    snapshot["summary"]["weather"] = {
        "observed": {
            "valid_samples": 2,
            "stations": [
                {
                    "station_id": "base",
                    "station_name": "基地甲",
                    "channels": [
                        {
                            "key": "co2",
                            "label": "二氧化碳",
                            "unit": "ppm",
                            "statistic_kind": "SAMPLE_VALUES",
                            "minimum": "400",
                            "maximum": "500",
                            "mean": "450",
                            "range": "100",
                        },
                        {
                            "key": "rain",
                            "label": "雨量",
                            "unit": "mm",
                            "statistic_kind": "RAW_LAST_ONLY",
                            "last_value": "8",
                            "mean": "999",
                            "range": "999",
                        },
                    ],
                }
            ],
        }
    }
    called = []
    provider = SimpleNamespace(analyze=lambda values: called.append(values) or {"items": []})
    tx = Store({"llm_attempted_at": None, "llm_result": None})
    value = worker._interpret(
        service_for(tx, provider), "actor", "org", {"job_id": "job", "lease_token": "token"}, snapshot, None
    )
    assert value["state"] == "READY" and len(called) == 1
    environmental = [row for row in value["evidence"] if row["id"].startswith("weather-observed:")]
    assert len(environmental) == 5 and all("非塘水质" in row["label"] for row in environmental)
    rain = [row for row in environmental if ":rain:" in row["id"]]
    assert len(rain) == 1 and rain[0]["value"] == "8" and rain[0]["id"].endswith(":last_value")
    assert snapshot["summary"]["monitoring"]["valid_samples"] == 0
    assert snapshot["summary"]["issues"] == [{"message": "没有有效塘口水质采样"}]
    assert worker.llm.evidence_input(value["evidence"])[1] == value["input_sha256"]


def test_invalid_environment_samples_do_not_make_empty_report_callable():
    snapshot = evidence()
    snapshot["summary"]["production"]["records"] = 0
    snapshot["summary"]["weather"] = {"observed": {"sample_count": 10, "valid_samples": 0, "stations": []}}
    tx = Store({})
    provider = SimpleNamespace(analyze=lambda _: pytest.fail("待核气象样本不应触发空报告模型调用"))
    result = worker._interpret(service_for(tx, provider), "actor", "org", {}, snapshot, None)
    assert result["state"] == "NO_DATA" and tx.updates == []


@pytest.mark.parametrize('error,attempts,delay', [
    (OSError('temporary local IO failure'), 1, 30),
    (worker.psycopg.OperationalError('temporary connection failure'), 2, 60),
    (FarmError('DEPENDENCY_NOT_READY', '稍后可用', 503), 1, 30),
    (OSError('persistent local IO failure'), 3, 0),
    (FarmError('SCOPE_FORBIDDEN', '撤权', 403), 1, 0),
    (FarmError('REPORT_INPUT_SUPERSEDED', '新代际', 409), 1, 0),
    (ValueError('invalid frozen facts'), 1, 0),
])
def test_transient_failure_is_bounded_backoff_not_terminal_or_paid_retry(monkeypatch, error, attempts, delay):
    claimed = {'automatic': True, 'job_id': 'job', 'lease_token': 'token', 'attempts': attempts,
               'data_cutoff_at': '2026-10-29T06:00:00Z', 'llm_attempted_at': '2026-10-29T06:00:01Z'}
    before = deepcopy(claimed)
    updates = []
    tx = SimpleNamespace(org='org', execute=lambda sql, params: updates.append((sql, params)))
    monkeypatch.setattr(worker, 'claim', lambda *args: claimed)
    monkeypatch.setattr(worker, '_run', lambda service, actor, company, callback, **kwargs: callback(tx))
    monkeypatch.setattr(worker, '_freeze', lambda *args: (_ for _ in ()).throw(error))
    result = worker.run_once(SimpleNamespace(), 'worker', 'org')
    assert result['status'] == ('PENDING' if delay else 'FAILED')
    assert updates[0][1][1:3] == (delay, delay)
    assert "status='FAILED'" in updates[0][0] and "AND lease_token=%s AND status='RUNNING'" in updates[0][0]
    assert 'llm_' not in updates[0][0] and 'data_cutoff_at' not in updates[0][0]
    assert claimed == before
    if delay:
        assert '自动重试' in result['error'] and 'temporary' not in result['error']


def test_claim_retries_only_scheduled_current_generation_failures_with_limit():
    queries = []
    class ClaimTx:
        org, actor = 'org', 'worker'
        def membership(self):
            return {}
        def one(self, sql, params=()):
            queries.append((sql, params))
            if 'FROM farm.business_users' in sql:
                return {'status': 'ACTIVE', 'linked_admin_user_id': None}
            return None
    assert worker.claim(ClaimTx()) is None
    sql, params = queries[-1]
    assert "j.status='FAILED' AND j.attempts<%s" in sql
    assert 'j.lease_until<=clock_timestamp()' in sql
    assert 'j.target_generation=r.expected_generation' in sql
    assert 'r.latest_version IS NULL' in sql and "b.status='ACTIVE'" in sql
    assert params == ('org', worker.MAX_ATTEMPTS)


@pytest.mark.parametrize('attempts,delay', [(1, 30), (2, 60)])
def test_scheduled_retry_is_pending_on_both_report_and_job_api(monkeypatch, attempts, delay):
    from huahai_iot_farm import quality_reports as reports
    row = {'job_id': 'job', 'report_id': 'report', 'status': 'FAILED', 'error': '将自动重试',
           'lease_until': datetime.now(UTC) + timedelta(seconds=delay), 'result_version': None,
           'target_generation': 1, 'attempts': attempts,
           'created_at': 'at', 'updated_at': 'at'}
    report = {key: None for key in ('report_id', 'report_type', 'title', 'unit_id', 'batch_id', 'unit_ids',
                                   'date_from', 'date_to', 'time_zone', 'latest_version', 'pending_update',
                                   'updated_at')}
    report.update(report_id='report', report_type='POND_PERIOD', pending_update=True, latest_version=1,
                  expected_generation=1)
    tx = SimpleNamespace(org='org', one=lambda *args: row)
    monkeypatch.setattr(reports, 'require_any', lambda *args: None)
    monkeypatch.setattr(reports, 'report_row', lambda *args: report)
    assert reports.public_report(tx, report)['update_state'] == 'PENDING'
    assert reports.public_report(tx, report)['update_error'] == '将自动重试'
    assert reports.job(tx, 'job')['status'] == 'PENDING'
    row['lease_until'] = None
    assert reports.public_report(tx, report)['update_state'] == 'FAILED'
    assert reports.job(tx, 'job')['status'] == 'FAILED'
    row.update(lease_until=datetime.now(UTC), attempts=worker.MAX_ATTEMPTS)
    assert reports.public_report(tx, report)['update_state'] == 'FAILED'
    assert reports.job(tx, 'job')['status'] == 'FAILED'


def test_retry_reuses_frozen_cutoff_and_unknown_model_marker(monkeypatch, tmp_path):
    claimed = {'automatic': True, 'job_id': 'job', 'lease_token': 'token', 'attempts': 1,
               'data_cutoff_at': datetime(2026, 10, 29, 6, tzinfo=UTC),
               'llm_attempted_at': datetime(2026, 10, 29, 6, 0, 1, tzinfo=UTC)}
    frozen = deepcopy(claimed)
    attempts, updates = [], []
    tx = SimpleNamespace(org='org', execute=lambda sql, params: updates.append((sql, params)))
    monkeypatch.setattr(worker, 'claim', lambda *args: claimed)
    monkeypatch.setattr(worker, '_run', lambda service, actor, company, callback, **kwargs: callback(tx))
    monkeypatch.setattr(worker, 'authorize', lambda *args, **kwargs: (claimed, {'report_type': 'BATCH'}))
    def prepare(*args, **kwargs):
        attempts.append(claimed['data_cutoff_at'])
        if len(attempts) == 1:
            raise OSError('temporary storage failure')
        return {'existing_version': 7}
    monkeypatch.setattr(worker, '_prepare', prepare)
    monkeypatch.setattr(worker, '_finish', lambda *args: 7)
    service = SimpleNamespace(private_storage_root=tmp_path)
    assert worker.run_once(service, 'worker', 'org')['status'] == 'PENDING'
    claimed['attempts'] = 2
    assert worker.run_once(service, 'worker', 'org')['version'] == 7
    assert attempts == [frozen['data_cutoff_at']] * 2
    assert claimed['llm_attempted_at'] == frozen['llm_attempted_at']
    assert len(updates) == 1 and 'data_cutoff_at' not in updates[0][0]


def test_file_retry_publishes_without_reissuing_unknown_model_or_expanding_period(monkeypatch, tmp_path):
    from huahai_iot_farm import quality_report_pdf

    cutoff = datetime(2026, 10, 29, 6, tzinfo=UTC)
    row = {'automatic': True, 'created_by': 'former-worker', 'lease_token': 'token', 'attempts': 1,
           'data_cutoff_at': cutoff, 'llm_attempted_at': cutoff, 'llm_result': None}
    tx = Store(row)
    original_one = tx.one
    tx.one = lambda sql, params=(): (
        {'value': 1} if 'coalesce(max(version)' in sql else original_one(sql, params)
    )
    report = {'report_id': 'report', 'title': '原统计期更正', 'date_from': '2026-10-01',
              'date_to': '2026-10-20', 'time_from': '2026-09-30T16:00:00Z',
              'time_to': '2026-10-20T06:00:00Z', 'time_zone': 'Asia/Shanghai'}
    snapshot = evidence() | {'data_cutoff_at': cutoff, 'scope': {'period_correction_only': True},
                             'content_sha256': 'a' * 64, 'basis': {}, 'evidence': []}
    snapshot['summary']['test_only'] = False
    prepared = {'job': row, 'report': report, 'snapshot': snapshot, 'existing_version': None}
    monkeypatch.setattr(worker, 'claim', lambda *args: row)
    monkeypatch.setattr(worker, '_freeze', lambda *args: None)
    monkeypatch.setattr(worker, '_prepare', lambda *args, **kwargs: deepcopy(prepared))
    monkeypatch.setattr(worker, 'renew', lambda *args: None)
    rendered, published = [], []
    def render(payload, path):
        rendered.append(payload)
        if len(rendered) == 1:
            raise OSError('temporary renderer file failure')
        path.write_bytes(b'%PDF-synthetic')
    monkeypatch.setattr(quality_report_pdf, 'render_report', render)
    monkeypatch.setattr(worker, '_finish',
                        lambda tx, prepared, payload, *args: published.append(payload) or 1)
    provider = SimpleNamespace(analyze=lambda _: pytest.fail('UNKNOWN请求不得重发'))
    service = service_for(tx, provider)
    service.private_storage_root = tmp_path
    assert worker.run_once(service, 'worker', 'org')['status'] == 'PENDING'
    row['attempts'] = 2
    assert worker.run_once(service, 'worker', 'org')['status'] == 'SUCCEEDED'
    assert len(published) == 1 and published[0]['status'] == 'FORMAL'
    assert len(rendered) == 2
    for payload in rendered:
        assert payload['time_to'] == report['time_to'] and payload['time_zone'] == report['time_zone']
        assert payload['data_cutoff_at'] == cutoff.isoformat()
        assert payload['narrative']['state'] == 'FAILED'
        assert '未重复调用' in payload['narrative']['reason']
    assert row['llm_attempted_at'] == cutoff


@pytest.mark.parametrize('old_status', ['PENDING', 'RUNNING', 'FAILED'])
def test_superseded_retry_job_stays_terminal_after_new_generation_succeeds(monkeypatch, old_status):
    from huahai_iot_farm import quality_reports as reports

    first = {'job_id': 'j1', 'report_id': 'report', 'status': old_status,
             'error': '报告生成暂未完成，将自动重试', 'target_generation': 1, 'attempts': 1,
             'lease_until': datetime.now(UTC) + timedelta(seconds=30), 'result_version': None,
             'created_at': 'first', 'updated_at': 'first'}
    if old_status == 'PENDING':
        first['lease_until'] = None
    elif old_status == 'RUNNING':
        first['lease_until'] = datetime.now(UTC) - timedelta(seconds=30)
    second = {**first, 'job_id': 'j2', 'status': 'PENDING', 'error': '',
              'target_generation': 2, 'lease_until': None, 'created_at': 'second'}
    report = {'report_id': 'report', 'report_type': 'POND_PERIOD', 'expected_generation': 1,
              'pending_update': True, 'latest_version': 1}
    jobs, newest = {'j1': first, 'j2': second}, ['j1']
    def one(sql, params):
        if 'AND job_id=%s' in sql:
            return jobs[params[1]]
        assert 'target_generation,attempts' in sql
        return jobs[newest[0]]
    tx = SimpleNamespace(org='org', one=one)
    monkeypatch.setattr(reports, 'require_any', lambda *args: None)
    monkeypatch.setattr(reports, 'report_row', lambda *args: report)
    assert reports.job(tx, 'j1')['status'] == ('RUNNING' if old_status == 'RUNNING' else 'PENDING')
    frozen_failure = deepcopy(first)
    report['expected_generation'] = 2
    assert reports.public_report(tx, report)['update_state'] == 'FAILED'
    assert '已被新任务接替' in reports.public_report(tx, report)['update_error']
    newest[0] = 'j2'
    assert reports.public_report(tx, report)['update_state'] == 'PENDING'
    assert reports.job(tx, 'j1')['status'] == 'FAILED'
    assert '已被新任务接替' in reports.job(tx, 'j1')['error']
    assert '自动重试' not in reports.job(tx, 'j1')['error']
    second.update(status='SUCCEEDED', result_version=2)
    report.update(pending_update=False, latest_version=2)
    assert reports.job(tx, 'j1')['status'] == 'FAILED'
    assert reports.job(tx, 'j2')['status'] == 'SUCCEEDED'
    current = reports.public_report(tx, report)
    assert current['update_state'] == 'CURRENT' and current['latest_version'] == 2
    assert current['current_job_id'] == 'j2' and current['update_error'] == ''
    assert first == frozen_failure  # 只改读取投影，不改旧任务／报告历史。


def test_superseded_successful_job_keeps_original_version_and_success(monkeypatch):
    from huahai_iot_farm import quality_reports as reports
    row = {'job_id': 'old', 'report_id': 'report', 'status': 'SUCCEEDED', 'target_generation': 1,
           'result_version': 1, 'error': '', 'created_at': 'old', 'updated_at': 'old'}
    tx = SimpleNamespace(org='org', one=lambda *args: row)
    monkeypatch.setattr(reports, 'require_any', lambda *args: None)
    monkeypatch.setattr(reports, 'report_row', lambda *args: {'expected_generation': 2})
    value = reports.job(tx, 'old')
    assert value['status'] == 'SUCCEEDED' and value['version'] == 1 and value['error'] == ''


def test_quality_report_metered(tmp_path, monkeypatch):
    monkeypatch.setattr(quality_report_llm, "protected_model_key", lambda path: "sk-test")
    replies = []

    def transport(endpoint, token, body, timeout):
        return json.dumps({
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": json.dumps(replies.pop(0))}}],
            "usage": {"prompt_tokens": 21, "completion_tokens": 5},
        }).encode()

    provider = quality_report_llm.BailianReportAnalysis(
        endpoint="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        allowed_origin="https://dashscope.aliyuncs.com", model="qwen3.8-flash",
        key_file=str(tmp_path / "key"), transport=meter.metered_transport(transport, read_usage=farm_usage),
    )
    snapshot = {**evidence(), "scope": {"unit_ids": ["u-1", "u-2"]}}
    recorder = Recorder()
    meter.configure(recorder)
    try:
        states = []
        for content in ({"items": []}, {"items": "不合格"}):
            replies.append(content)
            tx = Store({"llm_attempted_at": None, "llm_result": None})
            job = {"job_id": "job-q", "lease_token": "token", "attempts": 3}
            result = worker._interpret(service_for(tx, provider), "actor", "org", job, snapshot, None)
            states.append(result["state"])
    finally:
        meter.configure(None)
    assert states == ["READY", "REJECTED"]
    key = CallKey("IOT", "QUALITY_REPORT_AI", "job-q", 3, 1)
    assert [(a["key"], a["tenant_id"], a["object_ids"]) for a in recorder.authorize_calls] == [
        (key, "org", ["u-1", "u-2"])] * 2
    outcomes = [(r["key"], r["outcome"]) for r in recorder.report_calls]
    assert outcomes == [(key, "SUCCEEDED"), (key, "REJECTED")]
    assert recorder.report_calls[0]["usage"] == meter.Usage(input_tokens=21, output_tokens=5)


def test_billing_denial_is_not_cached_and_later_allowed_call_interprets():
    from billing_fakes import Recorder

    from huahai_billing import meter

    tx = Store({"llm_attempted_at": None, "llm_result": None})
    calls = []
    provider = SimpleNamespace(analyze=lambda rows: calls.append(rows) or {"items": []})
    job = {"job_id": "job", "lease_token": "token"}
    snapshot = evidence() | {"scope": {"unit_ids": ["u1"]}}
    rec = Recorder(deny="EXPIRED")
    meter.configure(rec)
    try:
        denied = worker._interpret(service_for(tx, provider), "actor", "org", job, snapshot, None)
        assert denied["state"] == "REJECTED" and denied["stage"] == "BILLING"
        assert denied["error_code"] == "AI_EXPIRED"
        assert calls == [] and tx.updates == [] and tx.row["llm_attempted_at"] is None
        assert [(c["feature"], c["object_ids"]) for c in rec.check_calls] == [("QUALITY_REPORT_AI", ["u1"])]
        meter.configure(Recorder())
        allowed = worker._interpret(service_for(tx, provider), "actor", "org", job, snapshot, None)
    finally:
        meter.configure(None)
    assert allowed["state"] == "READY" and len(calls) == 1 and tx.row["llm_result"] == allowed


def test_in_call_billing_denial_clears_attempt_marker_and_is_not_cached():
    from huahai_billing.meter import BillingDenied

    tx = Store({"llm_attempted_at": None, "llm_result": None})

    def analyze(_):
        raise BillingDenied("QUOTA_EXHAUSTED")

    result = worker._interpret(service_for(tx, SimpleNamespace(analyze=analyze)), "actor", "org",
                               {"job_id": "job", "lease_token": "token"}, evidence(), None)
    assert (result["stage"], result["error_code"]) == ("BILLING", "AI_QUOTA_EXHAUSTED")
    assert tx.row["llm_attempted_at"] is None and tx.row["llm_result"] is None
