"""真实API LOGIN下旧表单更正不得覆盖新版本，原成功命令可继续取原回执。"""

from decimal import Decimal
from uuid import uuid4

import test_full_acceptance_cross_domain as current

full_scene = current.full_scene


def test_full_stale_stock_correction_is_rejected_and_original_command_replay_is_idempotent(full_scene):
    s, _, _ = full_scene
    stocked, body = s.event("STOCK", 1, count="100")
    corrected, successful_command = s.correct(stocked, body, count="90")
    assert corrected["revision"] == 2
    stale = s.client.post(
        s.base + f"/records/{stocked['record_id']}/corrections",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "reason": "合成旧表单仍误以为第一版",
            "production": {**body, "client_command_id": str(uuid4()), "count": "80"},
        },
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["reason_code"] == "VERSION_CONFLICT"
    replay = s.expect(
        s.client.post(s.base + f"/records/{stocked['record_id']}/corrections", json=successful_command)
    )
    assert replay["replayed"] and replay["revision_id"] == corrected["revision_id"]
    record = s.get(f"/records/{stocked['record_id']}")
    assert record["record"]["current_version"] == 2 and Decimal(record["payload"]["count"]) == 90
    assert len(s.get(f"/records/{stocked['record_id']}/revisions")["items"]) == 2
    assert Decimal(s.get(f"/units/{s.unit}/workspace")["quantity"]["count"]) == 90
