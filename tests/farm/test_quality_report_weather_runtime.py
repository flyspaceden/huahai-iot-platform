"""缺少报告环境全量RPC时，真实工厂调用须在创建service前拒绝。"""

from types import SimpleNamespace

import pytest

from huahai_iot_farm import runtime


@pytest.mark.parametrize(
    "missing",
    [
        "farm.quality_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint)",
        "farm.environment_source_point_options(uuid)",
        # 迁移 next/047 没执行：启动明确报缺函数，不静默当关
        "farm.pathogen_drug_detail_enabled()",
    ],
)
def test_missing_full_environment_rpc_fails_startup_before_any_provider_or_service(
    monkeypatch, tmp_path, missing
):
    for key in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HUAI_FARM_ENABLED", "true")
    tmp_path.chmod(0o700)
    monkeypatch.setenv("HUAI_FARM_PRIVATE_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setattr(
        runtime,
        "protected_file",
        lambda key, **kw: (
            b"host=127.0.0.1 port=1 dbname=reports_synthetic user=huahai_farm_runtime"
            if key.endswith("DSN_FILE")
            else b"synthetic-not-live"
        ),
    )
    monkeypatch.setattr(runtime, "provider_options", lambda **kw: pytest.fail("缺迁移不得读取供应商"))
    seen = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=()):
            seen.append((query, params))
            if "SELECT current_user,session_user" in query:
                value = (
                    "huahai_farm_runtime",
                    "huahai_farm_runtime",
                    "reports_synthetic",
                    False,
                    False,
                    False,
                    False,
                    False,
                    "on",
                    False,
                    False,
                )
            elif "has_function_privilege" in query:
                assert missing in params[0]
                value = (False,)
            else:
                value = (True,)
            return SimpleNamespace(fetchone=lambda: value)

    monkeypatch.setattr(runtime.psycopg, "connect", lambda *a, **kw: Connection())
    with pytest.raises(RuntimeError, match="FARM_IOT_READ_CONTRACT_REQUIRED"):
        runtime.build_farm_service()
    assert any("has_function_privilege" in query for query, _ in seen)
