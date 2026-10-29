from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm.api import PREFIX, install_farm_routes
from huahai_iot_farm.service import FarmService


@pytest.mark.parametrize(
    "query", ["", "?report_type=OTHER", "?unit_id=" + str(uuid4()), "?report_type=BATCH"]
)
def test_preview_invalid_shape_is_chinese_422_before_any_source_read(tmp_path, query):
    class Repository:
        def run(self, *args, **kwargs):
            pytest.fail("无效预览不得读取源资料")

    service = FarmService(
        Repository(), private_storage_root=tmp_path, load_alert_provider_from_environment=False
    )
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    response = client.get(f"{PREFIX}/organizations/{uuid4()}/quality-report-preview" + query)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["reason_code"] == "VALIDATION_FAILED" and "请核对" in error["message"]
    assert "Internal Server Error" not in response.text


@pytest.mark.parametrize("comparison", [
    "&reference_date_from=2026-09-01",
    "&comparison_mode=OTHER",
    "&comparison_mode=CUSTOM&reference_date_from=2026-09-01",
    "&comparison_mode=PREVIOUS_EQUAL_DAYS&reference_date_from=2026-09-01",
])
def test_ambiguous_comparison_preview_rejected_before_any_source_read(tmp_path, comparison):
    class Repository:
        def run(self, *args, **kwargs):
            pytest.fail("无效的对比设置不得读取源资料")

    client = TestClient(install_farm_routes(
        FastAPI(), service=FarmService(
            Repository(), private_storage_root=tmp_path, load_alert_provider_from_environment=False
        )
    ))
    response = client.get(
        f"{PREFIX}/organizations/{uuid4()}/quality-report-preview?unit_id={uuid4()}"
        "&date_from=2026-10-01&date_to=2026-10-07" + comparison
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["reason_code"] == "VALIDATION_FAILED" and "请核对" in error["message"]


def test_new_report_validation_fields_are_chinese_and_keep_type_location(tmp_path):
    class Repository:
        def run(self, *args, **kwargs):
            pytest.fail("无效字段不得读取源资料")

    client = TestClient(
        install_farm_routes(
            FastAPI(),
            service=FarmService(
                Repository(), private_storage_root=tmp_path, load_alert_provider_from_environment=False
            ),
        )
    )
    prefix = f"{PREFIX}/organizations/{uuid4()}"
    missing = client.post(prefix + "/quality-reports", json={})
    assert missing.status_code == 422
    assert all(
        row["message"] == "请填写必填信息" and row["type"] == "missing" and row["loc"]
        for row in missing.json()["error"]["fields"]
    )
    enum = client.post(
        prefix + "/report-standards",
        json={
            "client_command_id": str(uuid4()),
            "title": "依据",
            "number": "合成",
            "version_label": "1",
            "category": "WRONG",
            "reason": "本地测试",
        },
    )
    assert enum.status_code == 422
    assert any(
        row["type"] == "literal_error" and row["message"] == "请选择有效选项"
        for row in enum.json()["error"]["fields"]
    )
    ticket = client.post(
        prefix + "/media/upload-tickets",
        json={
            "client_asset_id": str(uuid4()),
            "content_type": "image/gif",
            "byte_size": 10,
            "sha256": "a" * 64,
            "purpose": "LAB_REPORT",
        },
    )
    assert ticket.status_code == 422
    assert ticket.json()["error"]["fields"][0]["message"] == "请选择有效选项"
    old = client.post(
        prefix + "/media/upload-tickets",
        json={
            "client_asset_id": str(uuid4()),
            "content_type": "image/gif",
            "byte_size": 10,
            "purpose": "PHOTO",
        },
    )
    assert old.status_code == 422 and old.json()["error"]["fields"][0]["message"].startswith(
        "Input should be"
    )


def test_custom_chinese_validation_drops_english_prefix_and_never_emits_context():
    from huahai_iot_farm.quality_report_api import validation_fields

    fields = validation_fields(
        "/api/iot/farm/v1/organizations/org/lab-documents",
        {},
        [
            {
                "type": "value_error",
                "loc": ("body", "sample"),
                "msg": "Value error, 准确采样时间须带时区",
                "ctx": {"error": "private provider text"},
            },
            {
                "type": "unknown_error",
                "loc": ("body", "results"),
                "msg": "private provider text",
                "input": "private input",
            },
        ],
    )
    assert fields[0]["message"] == "准确采样时间须带时区"
    assert fields[1]["message"] == "此项填写不正确"
    assert all(set(field) == {"loc", "type", "message"} for field in fields)
