"""8081 提交拍照识别 / 锦鲤评分前的 AI 会员预查：被拒回 402，收费服务没配或连不上一律放行。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_kb_recognition_api import BASE, CREATE, ME, FakeTx, job_row, jpeg, settings

from huahai_billing.client import Decision
from huahai_iot_farm.ai_gate import AiGate
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.repository import FarmError


class FakeClient:
    def __init__(self, decision):
        self.decision = decision
        self.calls = []

    def check(self, **kwargs):
        self.calls.append(kwargs)
        return self.decision


def test_denied_is_402_with_reason():
    client = FakeClient(Decision(False, "ENFORCE", "QUOTA_EXHAUSTED", True))
    with pytest.raises(FarmError) as caught:
        AiGate(client).require("KB_RECOGNITION", "org-1", ["unit-1"])
    assert caught.value.status == 402
    assert caught.value.code == "AI_QUOTA_EXHAUSTED"
    assert caught.value.message == "本周 AI 额度已用完，周一 0 点重置"
    assert client.calls == [{
        "feature": "KB_RECOGNITION", "tenant_id": "org-1", "object_ids": ["unit-1"], "timeout": 1.5,
    }]


def test_precheck_fails_open():
    AiGate(None).require("KB_RECOGNITION", "org-1", ["unit-1"])
    unreachable = FakeClient(Decision(True, "UNREACHABLE", None, False))
    AiGate(unreachable).require("KOI_SCORING", "org-1", [])
    assert len(unreachable.calls) == 1


def test_create_job_denied_writes_nothing(tmp_path):
    asset = uuid4()
    jpeg(tmp_path, asset)
    tx = FakeTx({CREATE}, job=job_row("QUEUED"))
    gate = AiGate(FakeClient(Decision(False, "ENFORCE", "NOT_ENTITLED", True)))
    service = SimpleNamespace(
        context=lambda request, organization_id=None, write=False: {"user_id": ME},
        run=lambda actor, org, operation: operation(tx),
        kb_recognition_settings=settings(),
        private_storage_root=tmp_path,
        ai_gate=gate,
    )
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    response = client.post(BASE + "/kb-recognition-jobs", json={
        "client_job_id": str(uuid4()), "species_key": "fish", "asset_ids": [str(asset)],
    })
    assert response.status_code == 402, response.text
    assert response.json()["error"]["reason_code"] == "AI_NOT_ENTITLED"
    assert tx.called("kb_recognition_create") == []
