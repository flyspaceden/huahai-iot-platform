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


def enabled_rule(scene):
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
    return unit, created["rule_id"]


def test_current_complex_version_is_pending_then_running_even_without_basic_rules(reads_scene):
    scene = reads_scene
    unit, _ = enabled_rule(scene)
    now = datetime.now(UTC)
    pending = scene.run(lambda tx: pond_alerts.center(tx, unit_id=unit["unit_id"], now=now))["health"]
    assert (
        pending["evaluation_state"] == "NOT_STARTED"
        and pending["rule_count"] == 1
        and pending["pending_rule_count"] == 1
    )
    result = worker.scan(scene.s.service, {"user_id": scene.s.ids["user"]}, scene.s.ids["org"], now=now)
    assert result["evaluated_rules"] == 1 and not result["deferred_rules"]
    health = scene.run(lambda tx: pond_alerts.center(tx, unit_id=unit["unit_id"], now=now))["health"]
    assert (
        health["evaluation_state"] == "RUNNING"
        and health["rule_count"] == 1
        and health["started_rule_count"] == 1
        and health["pending_rule_count"] == 0
    )
    assert health["unknown_rule_count"] == 1


def test_split_live_scan_rejects_a_rule_disabled_during_calculation(reads_scene, monkeypatch):
    scene = reads_scene
    unit, rule_id = enabled_rule(scene)
    now = datetime.now(UTC)
    compute = worker._compute_live

    def disable_after_read(inputs, **options):
        # 本机进程暂停在纯计算时，另一事务可当场完成规则停用。
        result = compute(inputs, **options)
        scene.run(
            lambda tx: center.action(
                tx, rule_id,
                center.RuleAction(client_command_id=uuid4(), expected_version=2, reason="并发停用本地规则"),
                enabled=False,
            )
        )
        return result

    monkeypatch.setattr(worker, "_compute_live", disable_after_read)
    actor = {"user_id": scene.s.ids["user"]}
    result = worker.scan(scene.s.service, actor, scene.s.ids["org"], now=now)
    assert result["evaluated_rules"] == 0 and result["deferred_rules"] == 1
    assert not scene.sql(
        "SELECT * FROM farm.company_alert_rule_states WHERE organization_id=%s AND rule_id=%s",
        (scene.s.ids["org"], rule_id),
    )
    assert not scene.sql(
        "SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND unit_id=%s",
        (scene.s.ids["org"], unit["unit_id"]),
    )
