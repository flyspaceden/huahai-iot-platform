"""AI 拍照识别 Task 7（无库）：任务登记与参数、运行装配（开关 / 配置 / 密钥文件）、systemd 与 env 示例。
密钥文件只用 tmp_path 里的占位内容，不读任何真实密钥、不联网。"""

import re
from pathlib import Path
from uuid import uuid4

import pytest

from huahai_iot_farm import runtime_tasks
from huahai_iot_farm.kb_recognition_provider import KbRecognitionProvider
from huahai_iot_farm.runtime import provider_options

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "deploy/farm"
PRICES = '{"qwen3.8-flash":{"input":0.8,"output":2.7},"qwen4-35b-a3b":{"input":0.4,"output":2.4}}'


def test_task_registered_and_rejects_company_arguments():
    assert runtime_tasks.TASKS["kb-recognition"] == "病虫害拍照识别"
    runtime_tasks.check_arguments("kb-recognition", interval_seconds=1)
    for extra in ({"company_id": uuid4()}, {"actor_id": uuid4()}, {"station_id": uuid4()},
                  {"all_companies": True}):
        with pytest.raises(ValueError):
            runtime_tasks.check_arguments("kb-recognition", interval_seconds=1, **extra)


def _enable(monkeypatch, tmp_path, **extra):
    key = tmp_path / "bailian.key"
    key.write_text("placeholder-not-a-key\n")
    key.chmod(0o600)
    env = {
        "HUAI_KB_RECOGNITION_ENABLED": "true",
        "HUAI_KB_RECOGNITION_EXTERNAL_PROCESSING_APPROVED": "true",
        "HUAI_SENSOR_VISION_API": "bailian",
        "HUAI_SENSOR_VISION_ENDPOINT": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://dashscope.aliyuncs.com",
        "HUAI_SENSOR_VISION_KEY_FILE": str(key),
        "HUAI_KB_RECOGNITION_PRICES": PRICES,
        **extra,
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("HUAI_KB_RECOGNITION_FALLBACK_MODEL", raising=False)
    monkeypatch.delenv("HUAI_KB_RECOGNITION_MODEL", raising=False)
    return key


def test_provider_options_disabled_and_invalid(monkeypatch, tmp_path):
    monkeypatch.delenv("HUAI_KB_RECOGNITION_ENABLED", raising=False)
    options = provider_options(task="kb-recognition")
    assert "kb_recognition_provider" not in options and "kb_recognition_settings" not in options

    key = _enable(monkeypatch, tmp_path)
    for name, value in (("HUAI_KB_RECOGNITION_MODEL", "qwen3.7-plus"),
                        ("HUAI_KB_RECOGNITION_FALLBACK_MODEL", "qwen3.8-flash"),
                        ("HUAI_KB_RECOGNITION_FALLBACK_MODEL", "qwen3.7-plus")):
        monkeypatch.setenv(name, value)
        with pytest.raises(RuntimeError, match="病虫害识别配置无效"):
            provider_options(task="kb-recognition")
        monkeypatch.delenv(name)
    # 识别进程要单价；主模型没价启动即报错
    monkeypatch.setenv("HUAI_KB_RECOGNITION_PRICES", '{"qwen4-35b-a3b":{"input":0.4,"output":2.4}}')
    with pytest.raises(RuntimeError):
        provider_options(task="kb-recognition")
    monkeypatch.setenv("HUAI_KB_RECOGNITION_PRICES", PRICES)
    # 密钥文件权限过宽：读不到即报错，且不泄露路径
    key.chmod(0o644)
    with pytest.raises(RuntimeError) as error:
        provider_options(task="kb-recognition")
    assert str(key) not in str(error.value)
    key.chmod(0o600)

    # 后备：变量不存在 → 缺省 qwen4-35b-a3b；空串 → 不自动换；有值 → 该值
    options = provider_options(task="kb-recognition")
    assert isinstance(options["kb_recognition_provider"], KbRecognitionProvider)
    assert options["kb_recognition_settings"].fallback_model == "qwen4-35b-a3b"
    monkeypatch.setenv("HUAI_KB_RECOGNITION_FALLBACK_MODEL", "")
    assert provider_options(task="kb-recognition")["kb_recognition_settings"].fallback_model is None
    monkeypatch.setenv("HUAI_KB_RECOGNITION_FALLBACK_MODEL", "qwen4-max")
    assert provider_options(task="kb-recognition")["kb_recognition_settings"].fallback_model == "qwen4-max"
    # 其他任务不装配识别
    assert "kb_recognition_settings" not in provider_options(task="pond-map")


def test_unit_and_env_examples():
    unit = (ASSETS / "huahai-farm-kb-recognition.service.example").read_text()
    for fragment in ("--task kb-recognition", "TimeoutStopSec=660s", "farm-kb-recognition.env",
                     "EnvironmentFile=/etc/huahai-iot-admin/farm-common.env"):
        assert fragment in unit
    task_env = (ASSETS / "farm-kb-recognition.env.example").read_text()
    api_env = (ASSETS / "farm-api.env.example").read_text()
    for text in (task_env, api_env):
        assert re.search(r"^HUAI_KB_RECOGNITION_ENABLED=false$", text, re.M)
        assert re.search(r"^HUAI_KB_RECOGNITION_EXTERNAL_PROCESSING_APPROVED=false$", text, re.M)
        assert re.search(r"^HUAI_KB_RECOGNITION_MODEL=qwen3\.8-flash$", text, re.M)
        assert re.search(r"^HUAI_KB_RECOGNITION_FALLBACK_MODEL=$", text, re.M)
    # farm-api.env 示例里原有注释掉的服务号占位（APP_SECRET=<…>），只对识别自己的 env 示例做无密钥检查
    assert not re.search(r"^.*(SECRET|PASSWORD|TOKEN|KEY)=\S", task_env, re.M)
    assert re.search(r"^HUAI_FARM_TASK_INTERVAL_SECONDS=$", task_env, re.M)
