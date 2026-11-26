"""公司标准仅扩设置授权，逐塘现场来源和普通事实仍保留原门禁。"""

from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_alert_configuration_authorization import replay_tx
from test_alert_rule_center import ACTOR, NOW, ORG, UNIT, Tx

from huahai_iot_farm import species_alerts as s
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.repository import Tx as RepositoryTx


class StandardsTx(Tx):
    def __init__(self, codes=(s.STANDARD_PERMISSION,)):
        super().__init__(codes, owner=False)
        self.author, self.fish, self.record_id = uuid4(), uuid4(), uuid4()
        self.row = {"version": 3, "standards": [], "record_id": self.record_id}

    def membership(self):
        return {"is_reviewer": False}

    def scope_sql(self, kind, alias):
        assert (kind, alias) == ("unit", "u")
        return "u.unit_id=%s", [UNIT]

    def one(self, sql, params=()):
        if "farm.company_business_type()" in sql:
            return {"business_type": "AQUACULTURE"}  # 水产公司：指标目录去掉锦鲤专用编码
        if "FROM farm.species_alert_standards " in sql:
            return self.row
        if "FROM farm.business_records" in sql:
            return {
                "record_id": self.record_id,
                "record_kind": "SPECIES_ALERT_STANDARDS",
                "original_author_id": self.author,
                "current_version": 3,
                "current_revision_id": uuid4(),
            }
        if "FROM farm.species_alert_standard_versions" in sql:
            return None
        raise AssertionError(sql)

    def all(self, sql, params=()):
        if "FROM farm.production_units u" in sql:
            assert "u.organization_id=%s" in sql and "u.unit_type='POND'" in sql
            assert "u.unit_id=%s" in sql and list(params) == [ORG, UNIT]
            return [{"unit_id": UNIT, "station_id": uuid4(), "code": "34", "name": "34号塘", "base_name": "合成基地"}]
        if "FROM farm.species " in sql:
            return [{"species_id": self.fish, "name": "合成鱼"}]
        if "FROM farm.pond_species_alerts" in sql:
            return [{"unit_id": UNIT}]
        raise AssertionError(sql)

    def execute(self, sql, params=()):
        super().execute(sql, params)
        if sql.startswith("INSERT INTO farm.species_alert_standards"):
            self.row = {"version": params[1], "standards": params[2].obj, "record_id": params[3]}

    def body(self, **changes):
        return s.StandardsSave(
            **{
                "client_command_id": uuid4(),
                "expected_version": 3,
                "standards": [{"standard_id": uuid4(), "species_id": self.fish,
                               "stage_name": "合成阶段", "limits": [{"metric_code": 41206, "lower": "4"}]}],
                "reason": "有公司标准设置权的非作者修改",
                **changes,
            }
        )


def test_non_author_standard_save_keeps_author_history_and_cas_without_review(monkeypatch):
    tx, compiled = StandardsTx(), []
    monkeypatch.setattr(s, "compile_settings", lambda current, unit: compiled.append(unit))
    body = tx.body()
    result = s.save_catalog(tx, body)
    assert result["version"] == 4 and result["record_id"] == tx.record_id
    assert result["review_state"] == result["review_status"] == "NONE"
    assert result["permissions"]["can_manage_standards"] is True
    assert tx.last_revision["no_review"] is True
    assert tx.last_revision["old"]["original_author_id"] == tx.author != ACTOR
    assert tx.last_revision["operation"] == "CORRECT"
    history = [row for table, row in tx.writes if table == "species_alert_standard_versions"]
    assert len(history) == 1 and history[0]["version"] == 4 and history[0]["changed_by"] == ACTOR
    assert compiled == [UNIT]
    with pytest.raises(FarmError) as stale:
        s.save_catalog(tx, body.model_copy(update={"client_command_id": uuid4()}))
    assert stale.value.code == "VERSION_CONFLICT"


def test_standard_read_or_pond_setting_permission_does_not_grant_company_standard_write():
    tx = StandardsTx({"iot.alerts.read", s.SPECIES_PERMISSION})
    assert s.catalog(tx)["permissions"]["can_manage_standards"] is False
    with pytest.raises(FarmError) as denied:
        s.save_catalog(tx, tx.body())
    assert denied.value.code == "SCOPE_FORBIDDEN" and tx.writes == []


def test_species_configurer_gets_only_scoped_pond_metadata_without_structure_or_production_read():
    tx = StandardsTx({s.SPECIES_PERMISSION})
    result = s.catalog(tx)
    assert tx.permissions() == {s.SPECIES_PERMISSION}
    assert len(result["unit_options"]) == 1 and result["unit_options"][0]["unit_id"] == UNIT
    assert set(result["unit_options"][0]) == {"unit_id", "station_id", "code", "name", "base_name"}
    assert tx.writes == []


def test_species_pond_options_use_current_scope_including_iam_base_restriction():
    tx = StandardsTx({s.SPECIES_PERMISSION})
    tx.scope_sql = lambda kind, alias: ("u.unit_id=%s AND u.station_id=ANY(%s::uuid[])", [UNIT, []])
    original = tx.all

    def scoped(sql, params=()):
        if "FROM farm.production_units u" in sql:
            assert "u.station_id=ANY(%s::uuid[])" in sql and params == [ORG, UNIT, []]
            return []
        return original(sql, params)

    tx.all = scoped
    assert s.catalog(tx)["unit_options"] == []


def test_non_author_standard_replay_rechecks_setting_permission():
    route = "species-alert-standards"
    tx, body = replay_tx("SPECIES_ALERT_STANDARDS", route, s.STANDARD_PERMISSION, {"version": 4})
    result = tx.command(route, body, lambda: pytest.fail("重放不应写入"))
    assert result["replayed"] is True and result["version"] == 4
    tx.permissions = lambda: {"iot.alerts.read", s.SPECIES_PERMISSION}
    with pytest.raises(FarmError) as denied:
        tx.command(route, body, lambda: pytest.fail("撤销设置权后不得重放"))
    assert denied.value.code == "SCOPE_FORBIDDEN"


@pytest.mark.parametrize("field,value", [("no_review", False), ("review_requirement", "REQUIRED")])
def test_standard_client_cannot_inject_review_policy(field, value):
    with pytest.raises(ValidationError) as error:
        StandardsTx().body(**{field: value})
    assert any(item["loc"] == (field,) and item["type"] == "extra_forbidden" for item in error.value.errors())


def test_pond_source_author_guard_and_review_requirement_are_unchanged():
    # 第三期起不再有指定复核负责人：别人提交的塘内保护设置，有“改提醒设置”（species_configure）就能改；
    # 只有公司鱼种标准权限的人仍只能改自己提交的
    tx = StandardsTx({s.STANDARD_PERMISSION})
    before = {"record_id": tx.record_id}
    body = s.ProtectionSave(client_command_id=uuid4(), expected_version=3, entries=[], reason="现场阶段")
    assert s.permissions(tx, company=before, unit=before) == {
        "can_manage_standards": True, "can_manage_species": False,
    }
    with pytest.raises(FarmError) as denied:
        s._revision(tx, "POND_SPECIES_ALERTS", before, body)
    assert denied.value.code == "SCOPE_FORBIDDEN" and tx.writes == []
    tx.author = ACTOR
    _, _, receipt = s._revision(tx, "POND_SPECIES_ALERTS", before, body)
    assert tx.last_revision["no_review"] is False and receipt["review_status"] == "PENDING"
    manager = StandardsTx({s.STANDARD_PERMISSION, s.SPECIES_PERMISSION})
    assert s.permissions(manager, company=before, unit=before)["can_manage_species"] is True
    s._revision(manager, "POND_SPECIES_ALERTS", {"record_id": manager.record_id}, body)


def test_company_standard_permission_does_not_bypass_pond_record_scope():
    tx, _ = replay_tx("POND_SPECIES_ALERTS", "pond-species-alerts:unit", s.SPECIES_PERMISSION, {})
    original = tx.one

    def query(sql, params=()):
        if "FROM farm.pond_species_alerts" in sql:
            return {"unit_id": uuid4()}
        return original(sql, params)

    tx.one = query
    tx.permissions = lambda: {s.STANDARD_PERMISSION, s.SPECIES_PERMISSION}
    with pytest.raises(FarmError) as denied:
        tx.record(uuid4())
    assert denied.value.code == "RESOURCE_NOT_FOUND"


@pytest.mark.parametrize(
    "kind,permission",
    [("STOCK", "production.stock"), ("PURCHASE", "inventory.purchase"), ("PHOTO", "photos.read")],
)
def test_standard_setting_permission_does_not_remove_normal_record_author_guard(kind, permission):
    tx, _ = replay_tx(kind, "species-alert-standards", s.STANDARD_PERMISSION, {})
    # 没有更正 / 撤销记录权限时，鱼种标准权限不能用来改别人的记录（第三期起不再有指定复核负责人）
    tx.permissions = lambda: {s.STANDARD_PERMISSION, permission}
    with pytest.raises(FarmError) as denied:
        tx.record(uuid4(), edit=True)
    assert denied.value.code == "SCOPE_FORBIDDEN" and "他人记录" in denied.value.message


def test_standard_no_review_revision_keeps_original_record_and_submitter():
    tx = object.__new__(RepositoryTx)
    tx.org, tx.actor = ORG, ACTOR
    original_author, record_id = uuid4(), uuid4()
    old = {"original_author_id": original_author, "current_version": 3, "current_revision_id": uuid4()}
    inserted = []
    tx.insert = lambda table, row: inserted.append((table, row)) or row
    kept, revision = tx.new_revision(
        "SPECIES_ALERT_STANDARDS", NOW, {}, old=old, record_id=record_id, no_review=True
    )
    assert kept == record_id and old["original_author_id"] == original_author
    assert [table for table, _ in inserted] == ["record_revisions"]
    assert revision["submitted_by"] == ACTOR and revision["review_requirement"] == "NONE"
    assert revision["revision_no"] == 4
