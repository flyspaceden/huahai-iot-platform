from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from huahai_iot_farm import quality_report_worker as worker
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
        if "llm_attempted_at=" in sql:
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
    assert worker._template_version({"has_structured_lab_samples": True}) == worker.COMPARISON_TEMPLATE_VERSION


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
