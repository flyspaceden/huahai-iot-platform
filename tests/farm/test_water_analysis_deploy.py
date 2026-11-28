"""AI 水质分析进程的部署样例与部署文档：只读进程、不放开任何可写目录、只起平台一个单元。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FARM = ROOT / "deploy/farm"


def test_service_unit_runs_water_analysis_without_writable_paths():
    unit = (FARM / "huahai-farm-water-analysis.service.example").read_text(encoding="utf-8")
    assert "-m huahai_iot_farm.water_analysis" in unit and "--execute" in unit
    assert "User=huahai-iot-admin" in unit and "ProtectSystem=strict" in unit
    assert "ReadWritePaths" not in unit  # 本进程不写文件
    assert "StateDirectory=" not in unit and "LogsDirectory=" not in unit
    assert "EnvironmentFile=/etc/huahai-iot-admin/farm-water-analysis.env" in unit


def test_env_example_and_deployment_doc():
    env = (FARM / "farm-water-analysis.env.example").read_text(encoding="utf-8")
    assert "HUAI_FARM_TASK_INTERVAL_SECONDS=600" in env and "HUAI_WATER_ANALYSIS_COMPANY_ID" in env
    doc = (ROOT / "docs/AI_WATER_ANALYSIS_DEPLOYMENT_20261128.md").read_text(encoding="utf-8")
    assert "00000000-0000-0000-0000-000000000001" in doc and "--once --print" in doc
    assert "061_pond_water_analysis_down.sql" in doc and "第 8 节" in doc
    assert "估算" not in doc
