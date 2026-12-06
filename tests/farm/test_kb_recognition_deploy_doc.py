"""AI 拍照识别 Task 9：识别单元是发布脚本的可选单元（不作为闸门），部署文档写全迁移回退、开关、后备模型、用量与导出。"""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_deploy():
    # scripts/release 不是包，照 scripts/release/test_deploy.py 的做法按文件加载
    spec = importlib.util.spec_from_file_location("release_deploy", ROOT / "scripts/release/deploy.py")
    module = importlib.util.module_from_spec(spec)
    # dataclass 定义时要按模块名找 sys.modules
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_deploy_units_and_doc():
    d = _load_deploy()
    assert "huahai-farm-kb-recognition" in d.OPTIONAL_UNITS and "huahai-farm-kb-recognition" not in d.UNITS
    assert d.OPTIONAL_UNIT_CODE["huahai-farm-kb-recognition"] == "src/huahai_iot_farm/kb_recognition_worker.py"
    doc = (ROOT / "docs/DEPLOYMENT.md").read_text(encoding="utf-8")
    assert "090_kb_recognition_down.sql" in doc and "092_kb_recognition_queue_down.sql" in doc
    assert "091_kb_recognition_permissions_down.sql" in doc and "model_usage_records" in doc
    assert "HUAI_KB_RECOGNITION_EXTERNAL_PROCESSING_APPROVED" in doc and "kb_recognition_export" in doc
    assert "HUAI_KB_RECOGNITION_FALLBACK_MODEL" in doc and "attempt_no" in doc
    assert "093_kb_recognition_koi.sql" in doc and "093_kb_recognition_koi_down.sql" in doc
