"""仅本轮新预警专库；真实生产来源、CAS、权限、复核、合成和版本保留。"""
# ruff: noqa: F811

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_pond_alerts_postgres import ROOT, alerts_scene, configure  # noqa: F401

from huahai_iot_farm import create_farm_app, production
from huahai_iot_farm import models as m
from huahai_iot_farm import pond_alerts as p
from huahai_iot_farm import species_alerts as s
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.service import FarmService


def owner():
    connection = psycopg.connect((ROOT / ".local/species-alerts/owner-dsn").read_text().strip())
    assert connection.info.dbname == "huahai_farm_audit_pond_alerts_species_ea215640e6"
    assert connection.info.host == "127.0.0.1" and connection.info.port == 55461
    return connection


@pytest.fixture
def scene(alerts_scene, monkeypatch):
    # 生产记录默认不再同步旧鱼种保护（预警重做）；这些旧模块测试显式打开，验证被冻结的旧行为本身
    monkeypatch.setattr(s, "PRODUCTION_SYNC", True)
    ids, repo = alerts_scene
    ids.update(fish=uuid4(), other_fish=uuid4(), first=uuid4(), second=uuid4())
    with owner() as c:
        c.execute(
            "INSERT INTO farm.site_settings(organization_id,station_id,business_timezone) "
            "VALUES(%s,%s,'Asia/Shanghai')",
            (ids["org"], ids["station"]),
        )
        for key, name in [("fish", "合成鱼甲"), ("other_fish", "合成鱼乙")]:
            c.execute(
                "INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit) "
                "VALUES(%s,%s,'AQUACULTURE',%s,%s,'尾')",
                (ids[key], ids["org"], name, key),
            )
        for permission in (s.STANDARD_PERMISSION, s.SPECIES_PERMISSION):
            c.execute(
                """INSERT INTO farm.member_permission_overrides
 (organization_id,membership_id,permission_code,allowed,updated_by)
 SELECT %s,membership_id,%s,true,%s FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s""",
                (ids["org"], permission, ids["owner"], ids["org"], ids["owner"]),
            )
    return ids, repo


def profiles(ids, *, first="4", second="6", stage="合成阶段一"):
    return [
        {
            "standard_id": str(ids["first"]),
            "species_id": str(ids["fish"]),
            "stage_name": stage,
            "limits": [{"metric_code": 41206, "lower": first, "upper": None}],
        },
        {
            "standard_id": str(ids["second"]),
            "species_id": str(ids["fish"]),
            "stage_name": "合成阶段二",
            "limits": [{"metric_code": 41206, "lower": second, "upper": None}],
        },
    ]


def save_profiles(ids, repo, *, expected=0, rows=None, **values):
    command = s.StandardsSave(
        client_command_id=uuid4(),
        expected_version=expected,
        standards=rows if rows is not None else profiles(ids, **values),
        reason="本地合成标准验证",
    )
    return repo.run(ids["owner"], ids["org"], lambda tx: s.save_catalog(tx, command)), command


def production_event(ids, repo, *, unit="a", kind="STOCK", at=None, standard="first", **values):
    data = {
        "client_command_id": uuid4(),
        "event_type": kind,
        "unit_id": ids[unit],
        "occurred_at": at or datetime.now(UTC) - timedelta(seconds=5),
        **values,
    }
    if kind == "STOCK":
        data.setdefault("species_id", ids["fish"])
        data.setdefault("count", "100")
    if kind in {"STOCK", "SUPPLEMENT"}:
        data["alert_standard_id"] = ids[standard] if standard else None
    body = m.ProductionEvent(**data)
    return repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: tx.command("production/events", body, lambda: production.post(tx, body)),
    ), body


def protection(ids, repo, unit="a"):
    return repo.run(ids["owner"], ids["org"], lambda tx: s.read(tx, ids[unit]))


def save_protection(ids, repo, data, *, unit="a", **changes):
    rows = [
        {k: e[k] for k in ("entry_id", "species_id", "standard_id", "active")}
        for e in data["current_protection"]
    ]
    command = s.ProtectionSave(
        client_command_id=uuid4(),
        expected_version=data["version"],
        entries=rows,
        reason="本地阶段维护",
        **changes,
    )
    return repo.run(ids["owner"], ids["org"], lambda tx: s.save(tx, ids[unit], command)), command


def test_company_catalog_cas_idempotency_history_read_scope_and_direct_http(scene, tmp_path):
    ids, repo = scene
    assert repo.run(ids["peer"], ids["org"], s.catalog)["version"] == 0
    saved, command = save_profiles(ids, repo)
    assert saved["version"] == 1 and saved["review_state"] == "NONE"
    assert repo.run(ids["owner"], ids["org"], lambda tx: s.save_catalog(tx, command))["replayed"]
    with pytest.raises(FarmError) as stale:
        repo.run(
            ids["owner"],
            ids["org"],
            lambda tx: s.save_catalog(tx, command.model_copy(update={"client_command_id": uuid4()})),
        )
    assert stale.value.code == "VERSION_CONFLICT"
    with pytest.raises(FarmError) as denied:
        repo.run(ids["peer"], ids["org"], lambda tx: s.save_catalog(tx, command))
    assert denied.value.status == 403
    history = repo.run(ids["owner"], ids["org"], s.history)
    assert history["items"][0]["review_state"] == "NONE"
    app = create_farm_app(repo.connect_factory, private_storage_root=tmp_path, local_test_mode=True)
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + repo.session(ids["owner"], ids["org"])["access_token"]
    base = f"/api/iot/farm/v1/organizations/{ids['org']}"
    # 旧鱼种预警 HTTP 读接口已停用（预警重做）：返回空结果并提示升级；业务模块本身仍按上面的直接调用验证
    for path in ("/species-alert-standards", "/species-alert-standards/history",
                 f"/units/{ids['a']}/species-alerts", f"/units/{ids['b']}/species-alerts/history"):
        response = client.get(base + path)
        assert response.status_code == 200 and response.json()["data"]["upgrade_required"] is True, path


def test_standard_production_read_works_without_alert_read_or_configuration_permission(scene):
    ids, repo = scene
    with owner() as c:
        c.execute(
            """INSERT INTO farm.member_permission_overrides
 (organization_id,membership_id,permission_code,allowed,updated_by)
 SELECT %s,membership_id,'iot.alerts.read',false,%s FROM farm.company_memberships
 WHERE organization_id=%s AND user_id=%s""",
            (ids["org"], ids["owner"], ids["org"], ids["peer"]),
        )
    assert repo.run(ids["peer"], ids["org"], s.catalog)["version"] == 0
    with pytest.raises(FarmError):
        repo.run(ids["peer"], ids["org"], lambda tx: s.read(tx, ids["a"]))


def test_manual_protection_without_cycle_survives_other_pond_activity_and_needs_parameters(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    body = s.ProtectionSave(
        client_command_id=uuid4(),
        expected_version=0,
        reason="人工补记保护鱼种",
        entries=[
            {"entry_id": uuid4(), "species_id": ids["fish"], "standard_id": ids["first"], "active": True}
        ],
    )
    saved = repo.run(ids["owner"], ids["org"], lambda tx: s.save(tx, ids["a"], body))
    assert saved["cycle_id"] is None and saved["review_state"] == "PENDING"
    assert any(i["code"] == "PARAMETERS_MISSING" for i in saved["missing"])
    production_event(ids, repo, unit="b")
    after = protection(ids, repo)
    assert after["current_protection"][0]["active"] and after["cycle_id"] is None
    assert after["version"] == saved["version"]


def test_stock_supplement_transfer_independent_stage_partial_harvest_and_clear(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    now = datetime.now(UTC)
    first, _ = production_event(ids, repo, at=now - timedelta(seconds=20))
    second, _ = production_event(
        ids,
        repo,
        kind="SUPPLEMENT",
        at=now - timedelta(seconds=18),
        standard="second",
        batch_id=first["batch_id"],
        count="30",
    )
    a = protection(ids, repo)
    assert len(a["current_protection"]) == 2
    assert {e["source_record_id"] for e in a["current_protection"]} == {
        first["record_id"],
        second["record_id"],
    }
    moved, _ = production_event(
        ids,
        repo,
        kind="TRANSFER",
        at=now - timedelta(seconds=10),
        source={"cycle_id": first["cycle_id"], "count": "50"},
        destinations=[{"unit_id": ids["b"], "count": "50"}],
    )
    b = protection(ids, repo, "b")
    assert len(b["current_protection"]) == 2
    assert {e["standard_id"] for e in b["current_protection"]} == {str(ids["first"]), str(ids["second"])}
    b["current_protection"][0]["standard_id"] = str(ids["second"])
    save_protection(ids, repo, b, unit="b")
    assert protection(ids, repo)["current_protection"] == a["current_protection"]
    production_event(ids, repo, unit="b", kind="HARVEST", cycle_id=b["cycle_id"], count="2")
    assert all(e["active"] for e in protection(ids, repo, "b")["current_protection"])
    production_event(ids, repo, unit="b", kind="CLOSE_CYCLE", cycle_id=b["cycle_id"])
    assert not any(e["active"] for e in protection(ids, repo, "b")["current_protection"])


def test_company_tightening_updates_hidden_pond_immediately_metadata_does_not_reset_rule(scene):
    ids, repo = scene
    saved, _ = save_profiles(ids, repo)
    first, _ = production_event(ids, repo, unit="b")
    configured, _ = configure(repo, ids, unit="b")
    with owner() as c:
        c.execute(
            "UPDATE farm.company_memberships SET scope_mode='SCOPED' WHERE organization_id=%s AND user_id=%s",
            (ids["org"], ids["owner"]),
        )
        c.execute(
            """INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by)
 SELECT %s,membership_id,%s,%s FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s""",
            (ids["org"], ids["a"], ids["owner"], ids["org"], ids["owner"]),
        )
    save_profiles(ids, repo, expected=1, first="7")
    with owner() as c:
        row = c.execute(
            "SELECT rules,base_rules,version FROM farm.pond_alert_settings "
            "WHERE organization_id=%s AND unit_id=%s",
            (ids["org"], ids["b"]),
        ).fetchone()
    assert row[0][0]["lower"] == "7" and row[1][0]["lower"] == "4" and row[2] == 2
    save_profiles(ids, repo, expected=2, first="7", stage="改名不改合成值")
    with owner() as c:
        again = c.execute(
            "SELECT rules,version FROM farm.pond_alert_settings WHERE organization_id=%s AND unit_id=%s",
            (ids["org"], ids["b"]),
        ).fetchone()
    assert again[0] == row[0] and again[1] == row[2]
    with pytest.raises(FarmError):
        protection(ids, repo, "b")


def test_source_correction_retains_stable_entry_and_manual_stage_and_old_version_history(scene, tmp_path):
    ids, repo = scene
    save_profiles(ids, repo)
    first, original = production_event(ids, repo)
    before = protection(ids, repo)
    before["current_protection"][0]["standard_id"] = str(ids["second"])
    saved, _ = save_protection(ids, repo, before)
    correction = m.Correction(
        client_command_id=uuid4(),
        expected_version=1,
        reason="更正合成数量",
        production=original.model_copy(update={"count": "90"}).model_dump(mode="json"),
    )
    service = FarmService(repo, private_storage_root=tmp_path)
    repo.run(ids["owner"], ids["org"], lambda tx: service.correction(tx, first["record_id"], correction))
    after = protection(ids, repo)
    assert after["current_protection"][0]["entry_id"] == saved["current_protection"][0]["entry_id"]
    assert after["current_protection"][0]["standard_id"] == str(ids["second"])
    history = repo.run(ids["owner"], ids["org"], lambda tx: s.history(tx, ids["a"]))
    assert all(
        "stage_name" in e and "standard_version" in e
        for v in history["items"]
        for e in v["current_protection"]
    )


def test_wrong_species_stage_rolls_back_production_and_ordinary_member_cannot_configure(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    with pytest.raises(FarmError) as error:
        production_event(ids, repo, species_id=ids["other_fish"])
    assert error.value.code == "VALIDATION_FAILED"
    assert protection(ids, repo)["current_protection"] == []
    with pytest.raises(FarmError) as error:
        repo.run(
            ids["peer"],
            ids["org"],
            lambda tx: s.save(
                tx,
                ids["a"],
                s.ProtectionSave(
                    client_command_id=uuid4(), expected_version=0, entries=[], reason="不可越权"
                ),
            ),
        )
    assert error.value.status == 403


def test_explicitly_absent_source_does_not_reappear_on_later_transfer(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    now = datetime.now(UTC)
    first, _ = production_event(ids, repo, at=now - timedelta(seconds=20))
    second, _ = production_event(ids, repo, at=now - timedelta(seconds=18), standard="second")
    data = protection(ids, repo)
    for e in data["current_protection"]:
        if e["source_record_id"] == first["record_id"]:
            e["active"] = False
    save_protection(ids, repo, data)
    production_event(
        ids,
        repo,
        kind="TRANSFER",
        at=datetime.now(UTC),
        source={"cycle_id": first["cycle_id"], "count": "10"},
        destinations=[{"unit_id": ids["b"], "count": "10"}],
    )
    b = protection(ids, repo, "b")
    assert {e["source_record_id"] for e in b["current_protection"]} == {second["record_id"]}


def test_same_source_returns_with_two_stages_keeps_strict_bound_and_marks_conflict(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    first, _ = production_event(ids, repo)
    production_event(
        ids,
        repo,
        kind="TRANSFER",
        at=datetime.now(UTC),
        source={"cycle_id": first["cycle_id"], "count": "10"},
        destinations=[{"unit_id": ids["b"], "count": "10"}],
    )
    b = protection(ids, repo, "b")
    b["current_protection"][0]["standard_id"] = str(ids["second"])
    save_protection(ids, repo, b, unit="b")
    production_event(
        ids,
        repo,
        unit="b",
        kind="TRANSFER",
        at=datetime.now(UTC),
        source={"cycle_id": b["cycle_id"], "count": "5"},
        destinations=[{"cycle_id": first["cycle_id"], "count": "5"}],
    )
    a = protection(ids, repo)
    assert len(a["current_protection"]) == 1
    assert a["effective_ranges"][0]["lower"] == "6"
    assert any(i["code"] == "SOURCE_STAGE_CONFLICT" for i in a["missing"])
    a["current_protection"][0]["standard_id"] = str(ids["first"])
    save_protection(ids, repo, a)
    production_event(ids, repo, unit="b", at=datetime.now(UTC))
    confirmed = protection(ids, repo)
    assert confirmed["effective_ranges"][0]["lower"] == "4"
    assert not any(i["code"] == "SOURCE_STAGE_CONFLICT" for i in confirmed["missing"])


def test_initial_stock_void_disables_only_with_real_voided_cycle_basis(scene, tmp_path):
    ids, repo = scene
    save_profiles(ids, repo)
    first, _ = production_event(ids, repo)
    service = FarmService(repo, private_storage_root=tmp_path)
    repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: service.void(
            tx,
            first["record_id"],
            m.Void(client_command_id=uuid4(), expected_version=1, reason="首次合成放养录错"),
        ),
    )
    data = protection(ids, repo)
    assert not any(e["active"] for e in data["current_protection"])
    assert data["review_state"] == "PENDING"


def test_parameter_only_inheritance_real_rule_snapshot_and_missing_boundary_rejection(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    production_event(ids, repo)
    body = p.AlertRulesSave(
        client_command_id=uuid4(),
        expected_version=0,
        rules=[
            {
                "rule_id": uuid4(),
                "metric_code": 41206,
                "lower": None,
                "upper": None,
                "severity": "CRITICAL",
                "sustain_seconds": 3,
                "recovery_seconds": 5,
                "stale_after_seconds": 37,
            }
        ],
        notification_policy={"mode": "ALL_AUTHORIZED"},
    )
    saved = repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], body))
    assert saved["base_rules"][0]["lower"] is None and saved["rules"][0]["lower"] == "4"
    assert saved["rules"][0]["sustain_seconds"] == 3
    with pytest.raises(FarmError) as error:
        repo.run(
            ids["owner"],
            ids["org"],
            lambda tx: p.save_rules(tx, ids["b"], body.model_copy(update={"client_command_id": uuid4()})),
        )
    assert error.value.code == "PARAMETERS_MISSING"


def test_new_setting_record_participates_in_existing_post_review_and_r_l_s(scene, tmp_path):
    ids, repo = scene
    saved, _ = save_profiles(ids, repo)
    with owner() as c:
        c.execute(
            """INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by)
 VALUES(%s,%s,%s)""",
            (ids["org"], ids["peer"], ids["owner"]),
        )
        c.execute(
            """INSERT INTO farm.member_permission_overrides
 (organization_id,membership_id,permission_code,allowed,updated_by)
 SELECT %s,membership_id,%s,true,%s FROM farm.company_memberships
 WHERE organization_id=%s AND user_id=%s""",
            (ids["org"], s.STANDARD_PERMISSION, ids["owner"], ids["org"], ids["peer"]),
        )
    service = FarmService(repo, private_storage_root=tmp_path)
    reviewed = repo.run(
        ids["peer"],
        ids["org"],
        lambda tx: service.review(
            tx,
            saved["record_id"],
            m.Review(client_command_id=uuid4(), revision=saved["revision"], decision="VERIFIED"),
        ),
    )
    assert reviewed["review_status"] == "VERIFIED"
    assert repo.run(ids["owner"], ids["org"], s.history)["items"][0]["review_state"] == "VERIFIED"
    other_company = uuid4()
    with repo.connect_factory() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(other_company),))
        assert (
            c.execute(
                "SELECT count(*) FROM farm.species_alert_standards WHERE organization_id=%s", (ids["org"],)
            ).fetchone()[0]
            == 0
        )


def test_manual_protection_before_first_cycle_is_retained_when_another_source_is_stocked(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    manual_id = uuid4()
    body = s.ProtectionSave(
        client_command_id=uuid4(),
        expected_version=0,
        reason="先记录现有保护鱼种",
        entries=[
            {"entry_id": manual_id, "species_id": ids["fish"], "standard_id": ids["second"], "active": True}
        ],
    )
    repo.run(ids["owner"], ids["org"], lambda tx: s.save(tx, ids["a"], body))
    production_event(ids, repo)
    current = protection(ids, repo)["current_protection"]
    assert len(current) == 2
    assert next(e for e in current if e["entry_id"] == str(manual_id))["active"]


def test_revoke_close_with_new_cycle_keeps_both_possible_species_and_marks_conflict(scene, tmp_path):
    ids, repo = scene
    save_profiles(ids, repo)
    first, _ = production_event(ids, repo)
    closed, _ = production_event(
        ids, repo, kind="CLOSE_CYCLE", cycle_id=first["cycle_id"], at=datetime.now(UTC)
    )
    second, _ = production_event(ids, repo, standard="second", at=datetime.now(UTC))
    service = FarmService(repo, private_storage_root=tmp_path)
    repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: service.void(
            tx,
            closed["record_id"],
            m.Void(client_command_id=uuid4(), expected_version=1, reason="撤销误填清塘"),
        ),
    )
    value = protection(ids, repo)
    assert {e["source_record_id"] for e in value["current_protection"] if e["active"]} == {
        first["record_id"],
        second["record_id"],
    }
    assert value["state"] == "INCOMPLETE"
    assert value["effective_ranges"][0]["lower"] == "6"


def test_active_manual_species_transfers_with_stable_manual_identity_and_phase(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    first, _ = production_event(ids, repo)
    data = protection(ids, repo)
    manual_id = str(uuid4())
    data["current_protection"].append(
        {
            "entry_id": manual_id,
            "species_id": str(ids["fish"]),
            "standard_id": str(ids["second"]),
            "active": True,
        }
    )
    save_protection(ids, repo, data)
    production_event(
        ids,
        repo,
        kind="TRANSFER",
        at=datetime.now(UTC),
        source={"cycle_id": first["cycle_id"], "count": "10"},
        destinations=[{"unit_id": ids["b"], "count": "10"}],
    )
    b = protection(ids, repo, "b")
    manual = next(e for e in b["current_protection"] if e["origin"] == "MANUAL")
    assert manual["source_record_id"] is None and manual["manual_source_id"] == manual_id
    assert manual["entry_id"] != manual_id and manual["standard_id"] == str(ids["second"])
    assert b["effective_ranges"][0]["lower"] == "6"


def test_alert_center_standard_coverage_is_current_scoped_and_clear_pond_has_no_false_conflict(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    first, _ = production_event(ids, repo)
    # 该员工只有A塘预警读权，B塘的缺失配置不能扩大其统计。
    center = repo.run(ids["peer"], ids["org"], p.center)
    assert center["health"]["standard_incomplete_units"] == 1
    assert center["health"]["standard_conflict_units"] == 0
    production_event(ids, repo, kind="CLOSE_CYCLE", at=datetime.now(UTC), cycle_id=first["cycle_id"])
    center = repo.run(ids["peer"], ids["org"], p.center)
    assert center["health"]["standard_incomplete_units"] == 0
    assert center["health"]["standard_conflict_units"] == 0


def test_equivalent_template_decimal_input_does_not_reset_formal_rule_version(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    production_event(ids, repo)
    configure(repo, ids)
    save_profiles(ids, repo, expected=1, first="4.0")
    setting = repo.run(ids["owner"], ids["org"], lambda tx: p.rules(tx, ids["a"]))
    assert setting["version"] == 1 and setting["rules"][0]["lower"] == "4"


def test_explicit_standard_writer_without_authorship_can_manage_company_catalog(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    with owner() as c:
        c.execute(
            """INSERT INTO farm.member_permission_overrides
 (organization_id,membership_id,permission_code,allowed,updated_by)
 SELECT %s,membership_id,%s,true,%s FROM farm.company_memberships
 WHERE organization_id=%s AND user_id=%s""",
            (ids["org"], s.STANDARD_PERMISSION, ids["owner"], ids["org"], ids["peer"]),
        )
    assert repo.run(ids["peer"], ids["org"], s.catalog)["permissions"]["can_manage_standards"]


def test_manual_entry_species_can_be_corrected_but_production_source_identity_cannot(scene):
    ids, repo = scene
    third = uuid4()
    rows = profiles(ids) + [
        {
            "standard_id": str(third),
            "species_id": str(ids["other_fish"]),
            "stage_name": "合成鱼乙阶段",
            "limits": [{"metric_code": 41206, "lower": "8", "upper": None}],
        }
    ]
    save_profiles(ids, repo, rows=rows)
    first, _ = production_event(ids, repo)
    current = protection(ids, repo)
    manual_id = str(uuid4())
    current["current_protection"].append(
        {
            "entry_id": manual_id,
            "species_id": str(ids["fish"]),
            "standard_id": str(ids["first"]),
            "active": True,
        }
    )
    saved, _ = save_protection(ids, repo, current)
    manual = next(e for e in saved["current_protection"] if e["entry_id"] == manual_id)
    manual["species_id"], manual["standard_id"] = str(ids["other_fish"]), str(third)
    changed, _ = save_protection(ids, repo, saved)
    assert (
        next(e for e in changed["current_protection"] if e["entry_id"] == manual_id)["species_name"]
        == "合成鱼乙"
    )
    actual = next(e for e in changed["current_protection"] if e["origin"] == "PRODUCTION")
    actual["species_id"], actual["standard_id"] = str(ids["other_fish"]), str(third)
    with pytest.raises(FarmError) as error:
        save_protection(ids, repo, changed)
    assert error.value.code == "VALIDATION_FAILED"


def test_recovered_event_keeps_species_standard_basis_frozen_at_original_trigger(scene):
    ids, repo = scene
    saved, _ = configure(repo, ids)
    rule = p.AlertRule.model_validate(saved["rules"][0])
    observed = datetime.now(UTC)

    def change(tx, kind, snapshot):
        unit = {**tx.resource("unit", ids["a"]), "base_name": "本地合成基地"}
        p._apply(
            tx,
            unit,
            saved,
            rule,
            "frozen-trigger-source",
            {
                "observed_at": observed.isoformat(),
                "value_text": "3" if kind == "OPEN" else "8",
                "species_protection": snapshot,
            },
            [(kind, "LOW")],
            observed,
            False,
        )

    repo.run(ids["owner"], ids["org"], lambda tx: change(tx, "OPEN", {"basis": "触发时旧标准"}))
    repo.run(ids["owner"], ids["org"], lambda tx: change(tx, "RECOVER", {"basis": "恢复时新名称"}))
    event = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, status="ALL"))["items"][0]
    assert event["status"] == "RECOVERED"
    assert event["evidence"]["_species_protection_at_trigger"] == {"basis": "触发时旧标准"}
    assert event["evidence"]["species_protection"] == {"basis": "恢复时新名称"}


def test_offline_stock_with_removed_company_stage_posts_fact_and_does_not_execute_old_threshold(
    scene, tmp_path
):
    ids, repo = scene
    saved, _ = save_profiles(ids, repo)
    captured_at = datetime.now(UTC)
    body = p.AlertRulesSave(
        client_command_id=uuid4(),
        expected_version=0,
        rules=[
            {
                "rule_id": uuid4(),
                "metric_code": 41206,
                "lower": "1",
                "upper": None,
                "severity": "CRITICAL",
                "sustain_seconds": 0,
                "recovery_seconds": 0,
                "stale_after_seconds": 30,
            }
        ],
        notification_policy={"mode": "DISABLED"},
    )
    repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], body))
    save_profiles(ids, repo, expected=saved["version"], rows=[])
    app = create_farm_app(repo.connect_factory, private_storage_root=tmp_path, local_test_mode=True)
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + repo.session(ids["owner"], ids["org"])["access_token"]
    base = f"/api/iot/farm/v1/organizations/{ids['org']}"
    result = client.post(
        base + "/production/events",
        json={
            "client_command_id": str(uuid4()),
            "event_type": "STOCK",
            "unit_id": str(ids["a"]),
            "species_id": str(ids["fish"]),
            "alert_standard_id": str(ids["first"]),
            "occurred_at": captured_at.isoformat(),
            "count": "100",
        },
    )
    assert result.status_code == 201, result.text
    data = result.json()["data"]
    current = protection(ids, repo)  # 旧 HTTP 读接口已停用，直接读业务模块
    source = current["current_protection"][0]
    assert source["source_record_id"] == data["record_id"] and source["active"]
    assert source["standard_id"] == str(ids["first"]) and source["standard_version"] is None
    assert source["stage_name"] is None and current["state"] == "INCOMPLETE"
    assert any(issue["code"] == "STAGE_STANDARD_MISSING" for issue in current["missing"])
    execution = repo.run(ids["owner"], ids["org"], lambda tx: p.rules(tx, ids["a"]))
    assert execution["rules"][0]["lower"] == "1"  # 历史公司值4没有被当成当前阈值。


def test_removed_stage_history_rejects_foreign_company_random_id_and_wrong_species(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    save_profiles(ids, repo, expected=1, rows=[])
    other_company, public_fish, foreign = uuid4(), uuid4(), uuid4()
    with owner() as c:
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'外公司历史标准测试')",
            (other_company,),
        )
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (other_company,))
        c.execute(
            "INSERT INTO farm.species(species_id,category,name,code,quantity_unit) "
            "VALUES(%s,'AQUACULTURE','合成公共鱼种',%s,'尾')",
            (public_fish, str(public_fish)),
        )
        c.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
 VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY')""",
            (other_company, ids["owner"]),
        )
        c.execute(
            """INSERT INTO farm.member_permission_overrides
 (organization_id,membership_id,permission_code,allowed,updated_by)
 SELECT %s,membership_id,%s,true,%s FROM farm.company_memberships
 WHERE organization_id=%s AND user_id=%s""",
            (other_company, s.STANDARD_PERMISSION, ids["owner"], other_company, ids["owner"]),
        )
    foreign_ids = {**ids, "org": other_company, "fish": public_fish, "first": foreign, "second": uuid4()}
    save_profiles(foreign_ids, repo)
    save_profiles(foreign_ids, repo, expected=1, rows=[])
    for stage_id, fish in [(foreign, public_fish), (uuid4(), ids["fish"]), (ids["first"], ids["other_fish"])]:
        local = {**ids, "selected": stage_id}
        with pytest.raises(FarmError) as denied:
            production_event(local, repo, standard="selected", species_id=fish)
        assert denied.value.code == "VALIDATION_FAILED"
    assert protection(ids, repo)["current_protection"] == []


def test_deleted_standard_id_cannot_rebind_species_and_recovery_advances_historical_version(scene):
    ids, repo = scene
    save_profiles(ids, repo)
    save_profiles(ids, repo, expected=1, rows=[])
    original = profiles(ids)[0]
    with pytest.raises(FarmError) as error:
        save_profiles(ids, repo, expected=2, rows=[original | {"species_id": str(ids["other_fish"])}])
    assert error.value.code == "VALIDATION_FAILED"
    recovered, _ = save_profiles(ids, repo, expected=2, rows=[original])
    assert recovered["standards"][0]["version"] == 2
    save_profiles(ids, repo, expected=3, rows=[])
    again, _ = save_profiles(ids, repo, expected=4, rows=[original])
    assert again["standards"][0]["version"] == 3


def test_protection_save_can_retain_removed_historical_stage_while_editing_other_source_or_disabling_it(
    scene,
):
    ids, repo = scene
    save_profiles(ids, repo)
    production_event(ids, repo)
    production_event(ids, repo, standard="second", at=datetime.now(UTC))
    save_profiles(ids, repo, expected=1, rows=[profiles(ids)[1]])
    current = protection(ids, repo)
    removed = next(e for e in current["current_protection"] if e["standard_id"] == str(ids["first"]))
    other = next(e for e in current["current_protection"] if e["standard_id"] == str(ids["second"]))
    assert removed["standard_version"] is None and removed["stage_name"] is None
    other["active"] = False
    retained, _ = save_protection(ids, repo, current)
    assert retained["state"] == "INCOMPLETE"
    assert any(e["active"] and e["standard_id"] == str(ids["first"]) for e in retained["current_protection"])
    assert any(issue["code"] == "STAGE_STANDARD_MISSING" for issue in retained["missing"])
    for e in retained["current_protection"]:
        if e["standard_id"] == str(ids["first"]):
            e["active"] = False
    disabled, _ = save_protection(ids, repo, retained)
    assert not any(e["active"] for e in disabled["current_protection"])
    versions = repo.run(ids["owner"], ids["org"], lambda tx: s.history(tx, ids["a"]))["items"]
    last = next(e for e in versions[0]["current_protection"] if e["standard_id"] == str(ids["first"]))
    previous = next(e for e in versions[1]["current_protection"] if e["standard_id"] == str(ids["first"]))
    assert not last["active"] and previous["active"]
    assert last["standard_version"] is None
    invalid = {
        **disabled,
        "current_protection": [{**e, "standard_id": str(uuid4())} for e in disabled["current_protection"]],
    }
    with pytest.raises(FarmError) as error:
        save_protection(ids, repo, invalid)
    assert error.value.code == "VALIDATION_FAILED"
