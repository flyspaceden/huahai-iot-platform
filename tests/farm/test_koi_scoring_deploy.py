"""锦鲤品相评分进程的部署样例与部署文档：限额、只读、停止时留足收尾时间、发布脚本带上这个单元。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FARM = ROOT / "deploy/farm"


def test_unit_limits_and_command():
    unit = (FARM / "huahai-farm-koi-scoring.service.example").read_text(encoding="utf-8")
    assert "-m huahai_iot_farm.koi_score_worker" in unit and "--execute" in unit
    for line in ("MemoryMax=3G", "CPUQuota=100%", "Nice=10", "IOSchedulingClass=idle", "User=huahai-iot-admin",
                 "ProtectSystem=strict", "EnvironmentFile=/etc/huahai-iot-admin/farm-koi-scoring.env",
                 "KillMode=mixed", "OOMPolicy=continue", "OOMScoreAdjust=500",
                 "TimeoutStopSec=330s"):
        assert line in unit
    assert "MemoryDenyWriteExecute=true" not in unit and "ReadWritePaths" not in unit


def test_env_example_and_deployment_doc():
    env = (FARM / "farm-koi-scoring.env.example").read_text(encoding="utf-8")
    assert "HUAI_KOI_SCORING_PYTHON=" in env and "HUAI_KOI_SCORING_MODEL_DIR=" in env
    doc = (ROOT / "docs/DEPLOYMENT.md").read_text(encoding="utf-8")
    assert "048_koi_photo_scores_down.sql" in doc and "huahai-farm-koi-scoring" in doc and "90 秒" in doc
