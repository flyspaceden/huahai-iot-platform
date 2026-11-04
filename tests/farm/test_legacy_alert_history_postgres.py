"""仅显式新clone；多数用例回滚，新采样正例分段提交新UUID合成资料，不外发。"""

# ruff: noqa: F401,F811 -- 受控fixture显式导入，拒绝日常库fallback。
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_collection_postgres import collection_scene
from test_legacy_pond_import_postgres import IMPORTER, document, import_scene
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene
from test_screen_pond_reads_postgres import store

from huahai_iot_admin.security import canonical_json_hash
from huahai_iot_farm import pond_alerts
from huahai_iot_farm.repository import Tx


@pytest.fixture
def legacy_scene(request):
    guarded_connections()
    target = conninfo_to_dict(Path(os.environ["HUAI_FARM_REHEARSAL_OWNER_DSN_FILE"]).read_text().strip())
    expected = os.environ.get("HUAI_FARM_LEGACY_ALERT_DB", "huahai_farm_audit_pond_context_f1b5c8a902")
    assert expected in {
        "huahai_farm_audit_pond_context_f1b5c8a902",
        "huahai_farm_audit_pond_context_1434818926",
        "huahai_farm_audit_pond_context_c7a49d2e86",
    }
    assert target["dbname"] == expected
    return request.getfixturevalue("import_scene")


def alert(c, scene, status="OPEN", evidence=None):
    identifier = str(uuid4())
    at = datetime.now(UTC) - timedelta(days=2)
    c.execute(
        "INSERT INTO iot.alerts(alert_id,station_id,metric_code,alert_type,severity,status,"
        "title,message,evidence,"
        "triggered_at,source_type,resolved_at) VALUES(%s,%s,41206,'OLD_DO','HIGH',%s,'原提醒','原始内容',"
        "%s::jsonb,%s,'TEST_GENERATOR',%s)",
        (
            identifier,
            scene.s.ids["a"],
            status,
            evidence or "{}",
            at,
            at + timedelta(hours=1) if status == "RESOLVED" else None,
        ),
    )
    return identifier


def state_counts(c):
    return {
        table: c.execute("SELECT count(*) FROM " + table).fetchone()[0]
        for table in (
            "farm.pond_alert_events",
            "farm.pond_alert_states",
            "farm.pond_alert_settings",
            "farm.pond_alert_outbox",
            "farm.pond_alert_deliveries",
            "iot.integration_outbox",
        )
    }


def as_runtime(c, scene, unit, actor=None, company=None):
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.actor_id',%s,true)", (actor or scene.s.ids["user"],))
    c.execute(
        "SELECT set_config('farm.organization_id',%s,true)",
        (scene.s.ids["org"] if company is None else company,),
    )
    return c.execute("SELECT farm.screen_pond_legacy_alerts(%s)", (unit,)).fetchone()[0]


def test_all_original_states_are_frozen_without_rules_notifications_or_fake_recovery(legacy_scene):
    guarded_connections()
    scene = legacy_scene
    with scene.s.owner() as c:
        try:
            ids = [alert(c, scene, status) for status in ("OPEN", "ACKNOWLEDGED", "RESOLVED", "SUPPRESSED")]
            before = dict(
                c.execute(
                    "SELECT alert_id::text,to_jsonb(a) FROM iot.alerts a WHERE alert_id=ANY(%s::uuid[])",
                    (ids,),
                )
            )
            counters = state_counts(c)
            doc = document(c, scene)
            assert sum(item["kind"] == "LEGACY_ALERT" for item in doc["items"]) == 4
            result = IMPORTER.apply(c, doc, canonical_json_hash(doc))
            assert (
                result["replayed"] is False and IMPORTER.apply(c, doc, canonical_json_hash(doc))["replayed"]
            )
            assert before == dict(
                c.execute(
                    "SELECT alert_id::text,to_jsonb(a) FROM iot.alerts a WHERE alert_id=ANY(%s::uuid[])",
                    (ids,),
                )
            )
            assert counters == state_counts(c)
            history = as_runtime(c, scene, doc["unit_id"])
            assert history["module_status"] == "OK" and len(history["items"]) == 4
            by_id = {row["alert_id"]: row for row in history["items"]}
            assert {row["original_status"] for row in by_id.values()} == {
                "OPEN",
                "ACKNOWLEDGED",
                "RESOLVED",
                "SUPPRESSED",
            }
            assert by_id[ids[0]]["original_resolved_at"] is None
            assert by_id[ids[2]]["original_resolved_at"] == before[ids[2]]["resolved_at"]
            assert all(
                row["notification_eligible"] is False and row["control_eligible"] is False
                for row in by_id.values()
            )
            assert all(
                "status" not in row and "evidence" not in row and row["historical_only"] is True
                for row in by_id.values()
            )
        finally:
            c.rollback()


def test_explicit_unit_binding_and_managed_evidence_are_not_reassigned_to_test1(legacy_scene):
    scene = legacy_scene
    with scene.s.owner() as c:
        try:
            unknown = alert(c, scene)
            direct = alert(c, scene, evidence=json.dumps({"unit_id": scene.s.ids["ua"]}))
            managed = alert(c, scene, evidence=json.dumps({"collection_provenance": {"unknown": True}}))
            point = str(uuid4())
            actor = c.execute(
                "SELECT created_by FROM iot.sensor_configuration_versions WHERE gateway_id=%s LIMIT 1",
                (scene.gateways[0],),
            ).fetchone()[0]
            c.execute(
                "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) "
                "VALUES(%s,%s,'有明确归属的旧点',%s)",
                (point, scene.s.ids["a"], actor),
            )
            c.execute(
                "INSERT INTO farm.unit_point_bindings("
                "organization_id,station_id,unit_id,point_id,valid_from) "
                "VALUES(%s,%s,%s,%s,%s)",
                (
                    scene.s.ids["org"],
                    scene.s.ids["a"],
                    scene.s.ids["ua"],
                    point,
                    datetime.now(UTC) - timedelta(days=5),
                ),
            )
            bound = alert(c, scene, evidence=json.dumps({"point_id": point}))
            doc = document(c, scene)
            chosen = {item["resource_id"] for item in doc["items"] if item["kind"] == "LEGACY_ALERT"}
            assert chosen == {unknown} and not {direct, managed, bound} & chosen
            IMPORTER.apply(c, doc, canonical_json_hash(doc))
            # 其它公司即使有同资源ID的坏清单，也不得影响本公司的原活动投影。
            foreign_org, foreign_base, foreign_group, foreign_unit, foreign_manifest = [
                uuid4() for _ in range(5)
            ]
            c.execute(
                "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'其它合成公司')",
                (foreign_org,),
            )
            c.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
                "VALUES(%s,%s,%s,'其它合成基地','AQUACULTURE')",
                (foreign_base, foreign_org, str(foreign_base)),
            )
            c.execute(
                "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
                "VALUES(%s,%s,%s,'合成组')",
                (foreign_group, foreign_org, foreign_base),
            )
            c.execute(
                "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,"
                "name) "
                "VALUES(%s,%s,%s,%s,'POND','其它塘')",
                (foreign_unit, foreign_org, foreign_base, foreign_group),
            )
            c.execute(
                "INSERT INTO farm.legacy_pond_imports(manifest_id,organization_id,station_id,unit_id,"
                "cutoff_at,manifest_hash,manifest,imported_by_admin_id,reason) "
                "VALUES(%s,%s,%s,%s,now(),%s,'[]',%s,'隔离反例')",
                (foreign_manifest, foreign_org, foreign_base, foreign_unit, "e" * 64, doc["actor_id"]),
            )
            c.execute(
                "INSERT INTO farm.legacy_pond_import_items(manifest_id,organization_id,station_id,unit_id,"
                "kind,resource_id,original_identity_hash,original_identity) "
                "VALUES(%s,%s,%s,%s,'LEGACY_ALERT',%s,%s,'{}')",
                (foreign_manifest, foreign_org, foreign_base, foreign_unit, direct, "f" * 64),
            )
            c.execute(
                "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
                "SELECT %s,membership_id,%s,%s FROM farm.company_memberships "
                "WHERE organization_id=%s AND user_id=%s",
                (
                    scene.s.ids["org"],
                    scene.s.ids["ua"],
                    scene.s.ids["user"],
                    scene.s.ids["org"],
                    scene.s.ids["peer"],
                ),
            )
            c.execute("SET LOCAL ROLE huahai_farm_runtime")
            c.execute("SELECT set_config('farm.actor_id',%s,true)", (scene.s.ids["user"],))
            c.execute("SELECT set_config('farm.organization_id',%s,true)", (scene.s.ids["org"],))
            summary = c.execute(
                "SELECT farm.overview_iot(%s,%s,%s)",
                ([scene.s.ids["ua"], doc["unit_id"]], [scene.s.ids["a"]], []),
            ).fetchone()[0]
            assert unknown not in {str(row["alert_id"]) for row in summary["alerts"]}
            assert direct in {str(row["alert_id"]) for row in summary["alerts"]}
            c.execute("SELECT set_config('farm.actor_id',%s,true)", (scene.s.ids["peer"],))
            assert not c.execute("SELECT farm.can_read_unit(%s)", (doc["unit_id"],)).fetchone()[0]
            scoped = c.execute(
                "SELECT farm.overview_iot(%s,%s,%s)",
                ([scene.s.ids["ua"]], [], []),
            ).fetchone()[0]
            assert unknown not in {str(row["alert_id"]) for row in scoped["alerts"]}
            assert direct in {str(row["alert_id"]) for row in scoped["alerts"]}
        finally:
            c.rollback()


def test_plan_source_changes_reject_and_canonical_snapshot_preserves_decimal_precision(legacy_scene):
    scene = legacy_scene
    with scene.s.owner() as c:
        try:
            identifier = alert(c, scene, evidence='{"value":0.12345678901234567890123456789}')
            doc = document(c, scene)
            item = next(item for item in doc["items"] if item["kind"] == "LEGACY_ALERT")
            assert "0.12345678901234567890123456789" in item["original_identity"]["record_canonical"]
            c.execute("UPDATE iot.alerts SET title=%s WHERE alert_id=%s", ("原系统后来更正", identifier))
            with pytest.raises(ValueError, match="原资料或归属已改变"):
                IMPORTER.apply(c, doc, canonical_json_hash(doc))
        finally:
            c.rollback()


def test_history_scope_and_private_identity_acl_are_fail_closed(legacy_scene):
    scene = legacy_scene
    with scene.s.owner() as c:
        try:
            alert(c, scene)
            doc = document(c, scene)
            IMPORTER.apply(c, doc, canonical_json_hash(doc))
            assert not c.execute(
                "SELECT has_function_privilege('huahai_farm_runtime',"
                "'farm.legacy_alert_identity(uuid,timestamptz)','EXECUTE')"
            ).fetchone()[0]
            assert not c.execute(
                "SELECT has_function_privilege('huahai_admin_login',"
                "'farm.legacy_alert_identity(uuid,timestamptz)','EXECUTE')"
            ).fetchone()[0]
            for actor, company, unit in [
                (scene.s.ids["peer"], None, doc["unit_id"]),
                (None, "", doc["unit_id"]),
                (None, str(uuid4()), doc["unit_id"]),
            ]:
                with (
                    pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"),
                    c.transaction(),
                ):
                    as_runtime(c, scene, unit, actor, company)
            history = as_runtime(c, scene, doc["unit_id"])
            assert len(history["items"]) == 1
            with (
                pytest.raises(psycopg.errors.RaiseException, match="VALIDATION_FAILED"),
                c.transaction(),
            ):
                c.execute(
                    "SELECT farm.legacy_pond_target(%s,'LEGACY_ALERT',%s)",
                    (doc["unit_id"], doc["items"][-1]["resource_id"]),
                )
        finally:
            c.rollback()


def test_candidate_limit_counts_eligible_history_not_preceding_excluded_alerts(legacy_scene):
    scene = legacy_scene
    with scene.s.owner() as c:
        try:
            prefix = uuid4().int >> 32 << 32
            at = datetime.now(UTC) - timedelta(days=2)
            rows = [(UUID(int=prefix + n), scene.s.ids["a"], at) for n in range(1, 10002)]
            with c.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO iot.alerts(alert_id,station_id,metric_code,alert_type,severity,status,"
                    "title,message,evidence,triggered_at,source_type) "
                    "VALUES(%s,%s,41206,'OLD_DO','HIGH','OPEN','已有来源','不能猜塘',"
                    "'{\"collection_provenance\":{\"unknown\":true}}',%s,'TEST_GENERATOR')",
                    rows,
                )
            eligible = str(UUID(int=prefix + 10002))
            c.execute(
                "INSERT INTO iot.alerts(alert_id,station_id,metric_code,alert_type,severity,status,"
                "title,message,evidence,triggered_at,source_type) "
                "VALUES(%s,%s,41206,'OLD_DO','HIGH','OPEN','最后的未分塘历史','应保留','{}',%s,'TEST_GENERATOR')",
                (eligible, scene.s.ids["a"], at),
            )
            doc = document(c, scene)
            chosen = {item["resource_id"] for item in doc["items"] if item["kind"] == "LEGACY_ALERT"}
            assert chosen == {eligible}
        finally:
            c.rollback()


def test_new_test_only_samples_use_new_rule_timer_and_event_not_archived_open(legacy_scene):
    scene = legacy_scene
    with scene.s.owner() as c:
        try:
            old_alert = alert(c, scene)
            counts = state_counts(c)
            doc = document(c, scene)
            IMPORTER.apply(c, doc, canonical_json_hash(doc))
            assert counts == state_counts(c)
            c.execute(
                "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,"
                "permission_code,allowed,updated_by) SELECT %s,membership_id,'iot.alerts.configure',"
                "true,%s FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
                (scene.s.ids["org"], scene.s.ids["user"], scene.s.ids["org"], scene.s.ids["user"]),
            )
            c.commit()  # 确认建档先于后续配置/采样事务的now()，仅本用例的新UUID资料。
            c.row_factory = dict_row

            def scoped():
                c.execute("SET LOCAL ROLE huahai_farm_runtime")
                c.execute("SELECT set_config('farm.actor_id',%s,true)", (scene.s.ids["user"],))
                c.execute("SELECT set_config('farm.organization_id',%s,true)", (scene.s.ids["org"],))
                return Tx(c, UUID(scene.s.ids["user"]), UUID(scene.s.ids["org"]))

            tx = scoped()
            rule_id = uuid4()
            saved = pond_alerts.save_rules(
                tx,
                UUID(doc["unit_id"]),
                pond_alerts.AlertRulesSave(
                    client_command_id=uuid4(),
                    expected_version=0,
                    rules=[
                        {
                            "rule_id": str(rule_id),
                            "metric_code": 41206,
                            "lower": "4",
                            "severity": "CRITICAL",
                            "sustain_seconds": 10,
                            "recovery_seconds": 0,
                            "stale_after_seconds": 120,
                        }
                    ],
                    notification_policy={"mode": "ALL_AUTHORIZED", "repeat_seconds": 60},
                ),
            )
            effective = tx.one(
                "SELECT updated_at FROM farm.pond_alert_settings WHERE unit_id=%s", (doc["unit_id"],)
            )["updated_at"]
            c.commit()

            def sample(at):
                c.execute("RESET ROLE")

                def insert(sql, params):
                    # 新合成样本的测试质量状态；source仍为TEST_GENERATOR，绝不冒充DEVICE。
                    values = list(params)
                    values[5] = Jsonb({**values[5].obj, "quality": "GOOD", "calibration_state": "VERIFIED"})
                    return c.execute(sql, values)

                store(
                    SimpleNamespace(
                        s=scene.s,
                        gateways=scene.gateways,
                        payloads=scene.payloads,
                        sql=insert,
                    ),
                    at,
                    2,
                )
                c.commit()  # 先保存新样本，下一事务才读取和试算。
                tx = scoped()
                facts = tx.one(
                    "SELECT farm.overview_iot(%s,%s,%s) AS facts", ([doc["unit_id"]], [], [41206])
                )["facts"]
                reading = next(value for value in facts["readings"] if value.get("value_text") == "2")
                assert reading["source_type"] == "TEST_GENERATOR"
                assert reading["collection_provenance"]["resolution_state"] == "RESOLVED"
                assert reading["collection_provenance"]["unit_id"] == doc["unit_id"]
                pond_alerts.evaluate(tx, now=at, test_only=True)
                c.commit()
                return scoped()

            # 此来源的observed_at_ms为整数毫秒；整秒样本不伪造微秒精度。
            first = (max(datetime.now(UTC), effective) + timedelta(seconds=1)).replace(microsecond=0)
            tx = sample(first)
            assert not tx.all(
                "SELECT event_id FROM farm.pond_alert_events WHERE unit_id=%s AND alert_type='LOW'",
                (doc["unit_id"],),
            )
            tx = sample(first + timedelta(seconds=11))
            events = tx.all("SELECT * FROM farm.pond_alert_events WHERE unit_id=%s", (doc["unit_id"],))
            assert len(events) == 1
            event = events[0]
            assert str(event["event_id"]) != old_alert and event["test_only"] is True
            assert event["status"] == "ACTIVE" and event["alert_type"] == "LOW"
            assert str(event["rule_id"]) == str(rule_id) and event["rule_version"] == saved["version"]
            assert event["triggered_at"] == first + timedelta(seconds=11)
            state = tx.one("SELECT state FROM farm.pond_alert_states WHERE unit_id=%s", (doc["unit_id"],))[
                "state"
            ]
            assert datetime.fromisoformat(state["bad_since"]) == first
            assert not tx.all("SELECT * FROM farm.pond_alert_outbox WHERE unit_id=%s", (doc["unit_id"],))
            c.execute("RESET ROLE")
            assert (
                c.execute("SELECT status FROM iot.alerts WHERE alert_id=%s", (old_alert,)).fetchone()[
                    "status"
                ]
                == "OPEN"
            )
        finally:
            c.rollback()
