"""任务预检使用实际公司成员和授权，不领取待办。"""

from uuid import uuid4

import pytest
from test_pond_maps_postgres import isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.runtime_tasks import check_task_scope


def test_preflight_rechecks_membership_of_the_named_company(maps_scene):
    scene = maps_scene
    user, org = scene.ids["user"], scene.ids["org"]
    def outbox_count():
        with scene.owner() as connection:
            return connection.execute(
                "SELECT count(*) FROM farm.pond_alert_outbox WHERE organization_id=%s", (org,)
            ).fetchone()[0]
    before = outbox_count()
    check_task_scope(scene.service, "evaluate", actor_id=user, company_id=org)
    with pytest.raises(FarmError, match="权限|公司|成员"):
        check_task_scope(scene.service, "evaluate", actor_id=user, company_id=uuid4())
    assert outbox_count() == before
