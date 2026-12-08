"""AI 收费第一期 Task 11：收费服务的单元样例、环境文件样例、数据库登录账号登记。"""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UNIT = ROOT / "deploy/billing/huahai-billing.service.example"
ENV = ROOT / "deploy/billing/billing.env.example"


def _load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_unit_binds_loopback_and_is_hardened():
    text = UNIT.read_text(encoding="utf-8")
    assert "--host 127.0.0.1 --port 8096" in text
    for line in ("User=huahai-billing", "NoNewPrivileges=true", "ProtectSystem=strict", "MemoryMax=256M"):
        assert line in text.splitlines()
    assert "0.0.0.0" not in text


def test_env_examples_hold_only_paths():
    lines = [ln.strip() for ln in ENV.read_text(encoding="utf-8").splitlines()]
    values = [ln.split("=", 1)[1] for ln in lines if ln and not ln.startswith("#")]
    assert values
    assert all(v.startswith("/") for v in values)


def test_billing_identity_is_provisionable():
    module = _load("provision_sensor_database_login_t11", "scripts/provision_sensor_database_login.py")
    assert module.IDENTITIES["billing"] == ("huahai_billing_login", "huahai_billing_service")
