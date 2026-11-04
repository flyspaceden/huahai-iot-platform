"""定时任务不得把后台关联人的裸ID变成无IAM范围限制的业务身份。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.service import FarmService


@pytest.fixture
def scene(tmp_path):
    user, org = uuid4(), uuid4()
    state = SimpleNamespace(status="ACTIVE", linked=None, member=True, queries=[], ran=[], contexts=[])

    def one(query, args):
        state.queries.append((query, args))
        assert "farm.business_users" in query and args == (user,)
        return {"status": state.status, "linked_admin_user_id": state.linked}

    def membership():
        if not state.member:
            raise FarmError("SCOPE_FORBIDDEN", "当前公司成员关系无效", 403)
        return {"scope_mode": "SCOPED"}

    tx = SimpleNamespace(actor=user, one=one, membership=membership)

    def run(actor, company, operation, **context):
        assert actor == user and company == org
        state.contexts.append(context)
        return operation(tx)

    service = FarmService(SimpleNamespace(run=run), private_storage_root=tmp_path,
                          load_alert_provider_from_environment=False)
    state.service, state.tx, state.user, state.org = service, tx, user, org
    state.actor = {"user_id": user, "_independent_runtime_task": True}
    state.operation = lambda current: state.ran.append(current) or "business-result"
    return state


def test_independent_active_actor_keeps_original_operation_and_scope_contract(scene):
    assert scene.service.run(scene.actor, scene.org, scene.operation) == "business-result"
    assert scene.ran == [scene.tx]
    assert scene.contexts[0]["iam_stations"] is None
    assert not scene.contexts[0]["platform_super_admin"]


@pytest.mark.parametrize("case", ["linked-active", "linked-disabled", "disabled", "membership-disabled"])
def test_detached_iam_or_inactive_actor_never_reaches_business_operation(scene, case):
    if case.startswith("linked"):
        scene.linked = uuid4()
    if case in {"linked-disabled", "disabled"}:
        scene.status = "DISABLED"
    if case == "membership-disabled":
        scene.member = False
    with pytest.raises(FarmError) as error:
        scene.service.run(scene.actor, scene.org, scene.operation)
    assert error.value.status == 403
    assert scene.ran == []


def test_identity_is_rechecked_on_every_transaction_not_only_first_poll(scene):
    scene.service.run(scene.actor, scene.org, scene.operation)
    scene.linked = uuid4()
    with pytest.raises(FarmError):
        scene.service.run(scene.actor, scene.org, scene.operation)
    assert len(scene.queries) == 2 and len(scene.ran) == 1


def test_normal_authenticated_api_actor_preserves_iam_proof_without_task_guard(scene):
    admin, station = uuid4(), str(uuid4())
    actor = {"user_id": scene.user, "admin_user_id": admin, "iam_stations": [station]}
    scene.status, scene.linked = "DISABLED", admin
    assert scene.service.run(actor, scene.org, scene.operation) == "business-result"
    assert scene.queries == []
    assert scene.contexts[0]["admin_id"] == admin
    assert scene.contexts[0]["iam_stations"] == [station]
