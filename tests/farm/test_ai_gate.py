"""8081 提交拍照识别 / 锦鲤评分前的 AI 会员预查：被拒回 402，收费服务没配或连不上一律放行。"""

from uuid import uuid4

import pytest
from people_scene import data, new_phone, owner, scene  # noqa: F401
from test_kb_recognition_api_postgres import enable, upload

from huahai_billing.client import BillingError, Decision
from huahai_iot_farm.ai_gate import AiGate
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


def test_admin_passes_conflict_through_and_hides_other_errors():
    class AdminClient:
        def __init__(self, status):
            self.status = status

        def admin(self, method, path, *, query=None, body=None):
            raise BillingError(self.status, "BILLING_CONFLICT" if self.status == 409 else "UNAUTHORIZED")

    with pytest.raises(FarmError) as conflict:
        AiGate(AdminClient(409)).admin("POST", "/v1/admin/orders/x/confirm")
    assert (conflict.value.code, conflict.value.status) == ("BILLING_CONFLICT", 409)
    with pytest.raises(FarmError) as other:
        AiGate(AdminClient(401)).admin("GET", "/v1/admin/settings")
    assert (other.value.code, other.value.status) == ("BILLING_UNAVAILABLE", 503)


def _jobs(org):
    with owner() as c:
        return c.execute(
            "SELECT count(*) AS n FROM farm.kb_recognition_jobs WHERE organization_id=%s", (org,)
        ).fetchone()["n"]


def test_denied_create_rolls_back_but_replay_still_returns(scene):  # noqa: F811
    s = scene
    enable(s)
    s.person("养殖员", "FARMER", phone=new_phone(), scopes=[("unit", s.ids.units["east"][0])])
    farmer = s.client("养殖员")
    asset = upload(s, farmer)
    body = {"client_job_id": str(uuid4()), "species_key": "fish", "asset_ids": [asset],
            "unit_id": s.ids.units["east"][0]}
    first = data(farmer.post(s.path("/kb-recognition-jobs"), json=body), 201)
    service = s.app.state.farm_service
    service.ai_gate = AiGate(FakeClient(Decision(False, "ENFORCE", "NOT_ENTITLED", True)))
    try:
        before = _jobs(s.ids.org)
        # 同号重发：库里已有，直接回原记录，不问会员
        again = data(farmer.post(s.path("/kb-recognition-jobs"), json=body), 200)
        assert again["job_id"] == first["job_id"]
        # 新的一条：被拒 402，新行随事务回滚
        denied = farmer.post(s.path("/kb-recognition-jobs"), json={**body, "client_job_id": str(uuid4())})
        assert denied.status_code == 402, denied.text
        assert denied.json()["error"]["reason_code"] == "AI_NOT_ENTITLED"
        assert _jobs(s.ids.org) == before
    finally:
        service.ai_gate = AiGate(None)
