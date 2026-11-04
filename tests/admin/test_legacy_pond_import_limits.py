"""迁移工具的稀疏资料不能被LIMIT伪装成完整清单；不连接数据库。"""

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

SPEC = importlib.util.spec_from_file_location(
    "legacy_pond_limit_under_test",
    Path(__file__).resolve().parents[2] / "scripts/farm/legacy_pond_import.py",
)
IMPORTER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(IMPORTER)


class Rows(list):
    def fetchall(self):
        return self


class SparseSource:
    def __init__(self, kind):
        self.kind, self.calls = kind, []
        self.station, self.gateway, self.cutoff = uuid4(), uuid4(), datetime.now(UTC)

    def execute(self, sql, params=()):
        self.calls.append(sql)
        if "FROM iot.gateways g " in sql:
            return Rows([(self.gateway, self.station, "synthetic", "仅合成来源", None, None)])
        if "FROM iot.channel_ingest e " in sql and self.kind == "CHANNEL_EVENT":
            # 数据库LIMIT会保留前10001个排除项，看不到后面的唯一合法候选。
            return Rows(([(str(uuid4()), None)] * 10001 + [(str(uuid4()), {"valid": True})])[:10001])
        if "FROM iot.inspection_records i " in sql and self.kind == "INSPECTION":
            return Rows([({"unavailable_batch": True},)] * 10001)
        if "FROM iot.decision_advice a " in sql and self.kind == "ADVICE":
            return Rows([({"review_after_cutoff": True},)] * 10001)
        return Rows()


@pytest.mark.parametrize("kind", ["CHANNEL_EVENT", "INSPECTION", "ADVICE"])
def test_sparse_source_over_scan_limit_explicitly_refuses_instead_of_partial_success(kind, monkeypatch):
    source = SparseSource(kind)
    monkeypatch.setattr(
        IMPORTER.PostgresPhase3Mixin,
        "_inspection",
        staticmethod(lambda raw: SimpleNamespace(batch_id="already-farm-managed")),
    )
    monkeypatch.setattr(
        IMPORTER.PostgresPhase4Mixin,
        "_advice",
        staticmethod(lambda raw: SimpleNamespace(reviewed_at=source.cutoff + timedelta(days=1))),
    )
    with pytest.raises(ValueError, match="原资料超过10000项，未截断或写入"):
        IMPORTER.candidates(source, source.station, source.cutoff)
    assert all(sql.startswith(("SELECT", "WITH")) for sql in source.calls)


def test_source_at_limit_remains_complete_and_over_limit_never_silently_truncates():
    assert list(IMPORTER.complete_source(range(10000))) == list(range(10000))
    with pytest.raises(ValueError, match="10000"):
        list(IMPORTER.complete_source(range(10001)))
