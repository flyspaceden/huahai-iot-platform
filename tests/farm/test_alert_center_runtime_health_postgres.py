"""新克隆中的真实规则创建、启用、评价与健康查询；无设备或外部通知。"""

# ruff: noqa: F811 -- pytest显式导入的受控fixture。

from datetime import UTC, datetime
from uuid import uuid4

from test_alert_rule_event_history_postgres import scene_values
from test_collection_postgres import collection_scene, strict_configuration_scene  # noqa: F401
from test_collection_reads_postgres import reads_scene  # noqa: F401
from test_pond_maps_postgres import iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm import alert_rule_worker as worker
from huahai_iot_farm import pond_alerts


def test_current_complex_version_is_pending_then_running_even_without_basic_rules(reads_scene):
    scene = reads_scene
    unit, definition, unused_rule, result = scene_values(scene)
    with scene.s.owner() as connection:
        for code in [center.RULE_READ, center.RULE_EDIT, center.RULE_ACTIVATE]:
            connection.execute(
                "INSERT INTO farm.member_permission_overrides"
                "(organization_id,membership_id,permission_code,allowed,updated_by) "
                "SELECT organization_id,membership_id,%s,true,user_id FROM farm.company_memberships "
                "WHERE organization_id=%s AND user_id=%s ON CONFLICT(membership_id,permission_code) "
                "DO UPDATE SET allowed=true",
                (code, scene.s.ids["org"], scene.s.ids["user"]),
            )
    created = scene.run(
        lambda tx: center.save(
            tx,
            center.RuleSave(
                client_command_id=uuid4(),
                expected_version=0,
                definition=definition,
                reason="规则运行状态本地验收",
            ),
        )
    )
    scene.run(
        lambda tx: center.action(
            tx,
            created["rule_id"],
            center.RuleAction(client_command_id=uuid4(), expected_version=1, reason="启用本地合成规则"),
            enabled=True,
        )
    )
    now = datetime.now(UTC)
    pending = scene.run(lambda tx: pond_alerts.center(tx, unit_id=unit["unit_id"], now=now))["health"]
    assert (
        pending["evaluation_state"] == "NOT_STARTED"
        and pending["rule_count"] == 1
        and pending["pending_rule_count"] == 1
    )
    scene.run(lambda tx: worker.evaluate(tx, now=now))
    health = scene.run(lambda tx: pond_alerts.center(tx, unit_id=unit["unit_id"], now=now))["health"]
    assert (
        health["evaluation_state"] == "RUNNING"
        and health["rule_count"] == 1
        and health["started_rule_count"] == 1
        and health["pending_rule_count"] == 0
    )
    assert health["unknown_rule_count"] == 1
