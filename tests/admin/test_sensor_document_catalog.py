"""后台目录使用固定service RPC；假provider只验证模型，不外呼。"""

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_sensor_document_batch import batch, running_job
from test_sensor_document_worker import DedicatedFakeRepository, FakeConnection, document

from huahai_iot.metric_catalog import (
    MetricCatalogError,
    active_snapshot,
    build_snapshot,
    catalog_scope,
    legacy_snapshot,
)
from huahai_iot.sensor_configuration import Template
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_document_worker import SensorDocumentWorkerRepository, build_document_worker
from huahai_iot_admin.sensor_documents import ExtractionWorker

CODE = 41255


def snapshot(version=1):
    return build_snapshot([{
        "code": CODE, "name": "合成文档指标", "unit": "synthetic-unit", "value_type": "NUMBER",
        "registry_status": "ACTIVE", "version_id": str(uuid4()), "version_no": version,
        "metadata": {"execution_contract": {
            "measurement_object": "SYNTHETIC_TEST_ONLY", "measurement_basis": "SYNTHETIC_BASIS",
            "source_family": "WATER", "wire_schema": "HH-MQTT-v2", "decoder": "MODBUS_RTU_NUMERIC_V1",
        }},
    }], supported_source_families=("WATER", "WEATHER_OBSERVED"))


def candidate(item):
    return {
        "template_id": item.template_id, "version": 1, "source_ref": f"sensor-document:{item.document_id}",
        "blocks": [{"block_id": "read", "function": 3, "start": 0, "count": 1}],
        "outputs": [{"channel_key": "synthetic", "metric_code": CODE, "unit": "synthetic-unit",
                     "block_id": "read", "register_offset": 0, "data_type": "u16", "byte_order": "AB"}],
    }


def test_real_worker_builder_requires_and_injects_fixed_service_catalog_reader():
    worker = build_document_worker(lambda: pytest.fail("builder must not connect"),
                                   worker_id="synthetic-worker", provider=object())
    assert worker.metric_catalog_loader.__self__ is worker.repository
    with pytest.raises(ValueError, match="METRIC_CATALOG_LOADER_REQUIRED"):
        ExtractionWorker(worker.repository, provider=object())


def test_worker_rpc_only_reads_service_metadata_with_both_families():
    approved, calls = snapshot(), []
    frozen = approved.get(CODE)
    rows = [{"code": CODE, "name": frozen.definition.name, "unit": frozen.definition.unit,
             "value_type": "NUMBER", "registry_status": "ACTIVE", "version_id": frozen.version_id,
             "version_no": frozen.version_no,
             "metadata": {"execution_contract": {
                 "measurement_object": "SYNTHETIC_TEST_ONLY", "measurement_basis": "SYNTHETIC_BASIS",
                 "source_family": "WEATHER_OBSERVED", "wire_schema": "HH-MQTT-v2",
                 "decoder": "MODBUS_RTU_NUMERIC_V1",
             }}}]
    repo = SensorDocumentWorkerRepository(lambda: FakeConnection(calls, rows))
    loaded = repo.runtime_metric_catalog()
    assert loaded.get_metric(CODE)
    assert loaded.get(CODE).rule_sources == ("WEATHER_OBSERVED",)
    assert calls == [("SELECT service_rpc.runtime_metric_catalog()", ())]


@pytest.mark.parametrize("raw", [None, {}, "[]", [{"code": CODE}]])
def test_worker_invalid_catalog_never_falls_back(raw):
    repo = SensorDocumentWorkerRepository(lambda: FakeConnection([], raw))
    with pytest.raises(MetricCatalogError):
        repo.runtime_metric_catalog()


def test_each_job_pins_fresh_catalog_through_provider_model_and_completion_not_ambient():
    first, second, seen = snapshot(), snapshot(2), []
    repo = DedicatedFakeRepository(document())
    approved = iter([first, second])
    complete = repo.complete_claimed_extraction

    class Provider:
        def extract(self, *, document, content):
            seen.append(active_snapshot())
            value = candidate(document)
            Template.model_validate(value)  # 新数值码在此服务前模型校验也使用当前任务快照。
            return {"candidate": value}

    def finish(*args, **kwargs):
        assert active_snapshot() is seen[-1]
        Template.model_validate(args[3].candidate)
        return complete(*args, **kwargs)

    repo.complete_claimed_extraction = finish
    worker = ExtractionWorker(repo, provider=Provider(), metric_catalog_loader=lambda: next(approved))
    with catalog_scope(legacy_snapshot()):
        assert worker.run_once()["status"] == "SUCCEEDED"
        assert active_snapshot() is legacy_snapshot()
        assert worker.run_once()["status"] == "SUCCEEDED"
        assert active_snapshot() is legacy_snapshot()
    assert seen == [first, second] and repo.failed == []
    assert active_snapshot() is None


def test_batch_content_and_provider_draft_share_one_task_catalog():
    source, approved, seen = batch(), snapshot(), []

    class Repo:
        def claim_extraction_job(self, _):
            return running_job(source.batch_id)

        def get_claimed_batch(self, *_):
            assert active_snapshot() is approved
            return source.model_dump(mode="json"), (b"page-a", b"page-b")

        def complete_claimed_batch(self, _job, _attempt, _lease, draft, **_):
            assert active_snapshot() is approved
            Template.model_validate(draft.candidate)
            return {"status": "SUCCEEDED"}

        def fail_claimed_extraction(self, *_args, **_kwargs):
            pytest.fail("valid synthetic batch")

    class Provider:
        def extract_batch(self, *, documents, contents):
            seen.append(active_snapshot())
            value = candidate(documents[0])
            Template.model_validate(value)
            return {"candidate": value}

    assert ExtractionWorker(Repo(), provider=Provider(), metric_catalog_loader=lambda: approved).run_once()
    assert seen == [approved] and active_snapshot() is None


def test_unavailable_catalog_records_retryable_lease_failure_before_provider_and_resets():
    repo = DedicatedFakeRepository(document())

    def unavailable():
        raise RuntimeError("private database details")

    class Provider:
        def extract(self, **_):
            pytest.fail("dependency failure cannot charge provider")

    with catalog_scope(snapshot()):
        prior = active_snapshot()
        with pytest.raises(MetadataRepositoryError) as failed:
            ExtractionWorker(repo, provider=Provider(), metric_catalog_loader=unavailable).run_once()
        assert active_snapshot() is prior
    assert failed.value.status_code == 503 and failed.value.reason_code == "METRIC_CATALOG_UNAVAILABLE"
    assert len(repo.failed) == 1 and repo.failed[0][0][-1] == "METRIC_CATALOG_UNAVAILABLE"
    assert repo.failed[0][1] == {"retryable": True} and not repo.completed


def test_idle_queue_does_not_read_catalog_or_call_provider():
    repo = SimpleNamespace(claim_extraction_job=lambda _: None)
    worker = ExtractionWorker(repo, metric_catalog_loader=lambda: pytest.fail("idle metadata read"))
    assert worker.run_once() is None


def test_fake_legacy_adapter_does_not_inherit_stale_dynamic_context():
    repo = DedicatedFakeRepository(document())

    class Provider:
        def extract(self, **_):
            assert active_snapshot() is legacy_snapshot()
            return {"candidate": {"incomplete": True}}

    with catalog_scope(snapshot()):
        assert ExtractionWorker(repo, provider=Provider()).run_once()["status"] == "SUCCEEDED"


def test_080_grants_only_metadata_reader_to_existing_worker_and_no_write_or_capability():
    path = Path(__file__).parents[2] / "sql/postgresql/farm/080_document_worker_metric_catalog.sql"
    sql = path.read_text()
    assert "SELECT iot.runtime_metric_catalog()" in sql
    assert "STABLE SECURITY DEFINER SET search_path=pg_catalog,iot" in sql
    assert "OWNER TO huahai_farm_iot_read_owner" in sql
    assert "FROM PUBLIC" in sql and "TO huahai_sensor_document_worker" in sql
    assert "admin_rpc" not in sql and "GRANT SELECT" not in sql and "GRANT UPDATE" not in sql
    assert "request_capabilities" not in sql and "CREATE ROLE" not in sql
