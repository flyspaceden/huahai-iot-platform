"""API追加配置不得停用原物联网识别能力或放宽服务沙箱。"""

import configparser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FARM = ROOT / "deploy/farm"


def settings(name):
    return dict(line.split("=", 1) for line in (FARM / name).read_text().splitlines()
                if line.strip() and not line.lstrip().startswith("#"))


def test_api_environment_does_not_override_existing_iot_features():
    values = settings("farm-api.env.example")
    assert values["HUAI_FARM_ENABLED"] == "true"
    # 拍照识别开关是本服务自己的功能配置项，不会覆盖既有物联网功能
    assert all(key.startswith(("HUAI_FARM_", "HUAI_KB_RECOGNITION_")) for key in values)
    assert not any(key.startswith("HUAI_SENSOR_") for key in values)


def test_api_and_workers_share_private_storage_without_sharing_admin_password():
    api, worker = settings("farm-api.env.example"), settings("farm-common.env.example")
    for key in ["HUAI_FARM_POSTGRES_DSN_FILE", "HUAI_FARM_POSTGRES_PASSWORD_FILE",
                "HUAI_FARM_PRIVATE_STORAGE_ROOT"]:
        assert api[key] == worker[key]
    assert not any(key.startswith("HUAI_ADMIN_") for key in api)


def test_drop_in_only_adds_explicit_environment_file():
    config = configparser.ConfigParser()
    config.read(FARM / "huahai-iot-admin-farm.conf.example")
    assert config.sections() == ["Service"]
    assert dict(config["Service"]) == {"environmentfile": "/etc/huahai-iot-admin/farm-api.env"}
