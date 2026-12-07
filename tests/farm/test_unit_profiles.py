"""静态档案、原命令重放与更正边界；纯内存，不连接数据库或提供商。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm import unit_profiles as profiles
from huahai_iot_farm.repository import FarmError, digest


class Tx:
    def __init__(self):
        self.org, self.actor, unit_id, station_id, group_id = [uuid4() for _ in range(5)]
        self.unit = {
            "unit_id": unit_id,
            "organization_id": self.org,
            "station_id": station_id,
            "group_id": group_id,
            "unit_type": "POND",
            "name": "原塘名",
            "code": "001",
            "area_value": Decimal("2.500"),
            "area_unit": "亩",
            "status": "ACTIVE",
            "version": 2,
            "created_at": datetime(2026, 1, 1, tzinfo=UTC),
            "updated_at": datetime(2026, 1, 2, tzinfo=UTC),
            "private_production": {"current_cycle": uuid4(), "quantity": "1000"},
            "private_sensor": {"credential": "synthetic-hidden"},
        }
        self.allowed = True
        self.scoped = True
        self.required, self.resources, self.updates, self.audit, self.pages = [], [], [], [], []
        self.commands = {}
        self.cas_miss = False
        self.command_calls = 0
        self.admin_id = None
        self.iam_stations = None
        self.iam_context = {
            "iam_stations": None,
            "company_write_allowed": True,
            "platform_super_admin": False,
        }
        self.context_reads = 0

    def membership(self):
        return {"role_code": "MANAGER", "status": "ACTIVE"}

    def execute(self, sql, _params):
        assert sql.startswith("SELECT set_config('farm.platform_super_admin'")

    def require(self, permission):
        self.required.append(permission)
        if not self.allowed:
            raise FarmError("SCOPE_FORBIDDEN", "未授权", 403)

    def resource(self, kind, identifier, lock=False):
        assert kind == "unit" and identifier == self.unit["unit_id"]
        self.resources.append(lock)
        if not self.scoped or (
            self.iam_stations is not None and str(self.unit["station_id"]) not in self.iam_stations
        ):
            raise FarmError("RESOURCE_NOT_FOUND", "无此范围", 404)
        return deepcopy(self.unit)

    def command(self, route, body, callback):
        self.command_calls += 1
        key, payload = body.client_command_id, digest({"route": route, "body": body.model_dump()})
        if key in self.commands:
            old_payload, old_result = self.commands[key]
            if payload != old_payload:
                raise FarmError("COMMAND_PAYLOAD_CONFLICT", "原命令内容变化", 409)
            return {**old_result, "replayed": True}
        result = callback()
        result = {**result, "receipt_id": str(uuid4()), "replayed": False}
        self.commands[key] = payload, result
        return result

    def one(self, sql, params=()):
        if sql == "SELECT farm.pond_map_member() AS allowed":
            return {"allowed": True}
        if "current_setting('farm.admin_id'" in sql:
            return {"id": self.admin_id}
        if sql.startswith("SELECT farm.pond_map_iam_context"):
            self.context_reads += 1
            return {"value": deepcopy(self.iam_context)}
        if sql.startswith("SELECT 1 FROM iot.stations"):
            return {"allowed": 1} if self.iam_stations else None
        if sql.startswith("SELECT station_id,name,status FROM iot.stations"):
            return {"station_id": self.unit["station_id"], "name": "原基地", "status": "ACTIVE"}
        assert sql.startswith("UPDATE farm.production_units SET ")
        assert params[-3:] == (self.org, self.unit["unit_id"], 2)
        self.updates.append((sql, params))
        if self.cas_miss:
            return None
        assignments = sql.split(" SET ", 1)[1].split(" WHERE ", 1)[0].split(",")[:-2]
        for assignment, value in zip(assignments, params[:-3], strict=True):
            key = assignment.removesuffix("=%s")
            self.unit[key] = Decimal(value) if key == "area_value" else value
        self.unit["version"] += 1
        self.unit["updated_at"] += timedelta(seconds=1)
        return deepcopy(self.unit)

    def insert(self, table, values):
        assert table == "unit_profile_revisions"
        self.audit.append(values)
        return {"revision_id": uuid4(), **values}

    def all(self, sql, params):
        assert 'farm.unit_profile_revisions' in sql and 'farm.pond_map_decisions' in sql
        assert params == (self.org, [self.unit['unit_id']], self.org, [str(self.unit['unit_id'])])
        return [{'unit_id': str(self.unit['unit_id']), 'code': row['before_value'].obj['code']}
                for row in self.audit]

    def page(self, sql, params, *, id_key):
        self.pages.append((sql, params, id_key))
        return [{"revision_id": uuid4(), "unit_id": self.unit["unit_id"]}]


def command(**values):
    return profiles.UnitPatch(client_command_id=uuid4(), expected_version=2, **values)


def test_static_detail_is_whitelisted_and_current_scope_is_required():
    tx = Tx()
    result = profiles.detail(tx, tx.unit["unit_id"])
    assert set(result) == set(profiles.STATIC_FIELDS) | {"code_aliases"}
    assert result["code_aliases"] == []
    assert not {"private_production", "private_sensor", "quantity", "current_cycle"} & result.keys()
    assert tx.required == ["structure.unit.read"]
    tx.scoped = False
    with pytest.raises(FarmError, match="无此范围"):
        profiles.detail(tx, tx.unit["unit_id"])


def test_history_uses_scoped_static_table_and_signed_pagination_identifier():
    tx = Tx()
    rows = profiles.history(tx, tx.unit["unit_id"])
    assert len(rows["items"]) == 1 and tx.required == ["structure.unit.read"]
    assert rows["has_more"] is False and rows["next_cursor"] is None
    sql, params, key = tx.pages[0]
    assert "farm.unit_profile_revisions" in sql and key == "revision_id"
    assert params == (tx.org, tx.unit["unit_id"])
    assert all(word not in sql for word in ("unit_cycles", "quantity", "sensor", "workspace"))
    tx.scoped = False
    with pytest.raises(FarmError):
        profiles.history(tx, tx.unit["unit_id"])
    assert len(tx.pages) == 1


@pytest.mark.parametrize("operation", [profiles.detail, profiles.history])
def test_read_action_denial_happens_before_resource_queries(operation):
    tx = Tx()
    tx.allowed = False
    with pytest.raises(FarmError):
        operation(tx, tx.unit["unit_id"])
    assert tx.resources == []


def test_profile_correction_preserves_identity_normalizes_marker_and_appends_one_history():
    tx = Tx()
    original = deepcopy(tx.unit)
    body = command(code=" 0002# ", area_value="3.125", area_unit="公顷", reason=" 人工实测并核对原图 ")
    result = profiles.patch(tx, tx.unit["unit_id"], body)
    assert result["code"] == "0002" and result["area_value"] == Decimal("3.125")
    assert result["area_unit"] == "公顷" and result["version"] == 3
    assert result["updated_at"] > original["updated_at"]
    for key in (
        "unit_id",
        "organization_id",
        "station_id",
        "group_id",
        "unit_type",
        "private_production",
        "private_sensor",
    ):
        assert tx.unit[key] == original[key]
    assert set(result) == set(profiles.STATIC_FIELDS) | {"receipt_id", "replayed"}
    change = tx.audit[0]
    assert change["client_command_id"] == body.client_command_id and change["actor_id"] == tx.actor
    assert change["previous_unit_version"] == 2 and change["unit_version"] == 3
    assert change["before_value"].obj["code"] == "001"
    assert change["after_value"].obj["code"] == "0002"
    assert change["reason"] == "人工实测并核对原图"
    assert set(change["before_value"].obj) == set(profiles.STATIC_FIELDS)
    assert set(change["after_value"].obj) == set(profiles.STATIC_FIELDS)
    assert profiles.patch(tx, tx.unit["unit_id"], body) == {**result, "replayed": True}
    assert len(tx.updates) == len(tx.audit) == 1


@pytest.mark.parametrize("unit_type", ["POND", "COOP", "FIELD", "OTHER"])
def test_legacy_name_status_patch_keeps_production_devices_and_nullable_reason(unit_type):
    tx = Tx()
    tx.unit["unit_type"] = unit_type
    original = deepcopy(tx.unit)
    result = profiles.patch(tx, tx.unit["unit_id"], command(name="新名称", status="INACTIVE"))
    assert result["name"] == "新名称" and result["status"] == "INACTIVE"
    assert tx.audit[0]["reason"] is None
    assert all(
        tx.unit[key] == value
        for key, value in original.items()
        if key not in {"name", "status", "version", "updated_at"}
    )
    assert "code=%s" not in tx.updates[0][0] and "area_value=%s" not in tx.updates[0][0]


def test_inactive_archive_can_be_restored_with_same_id_and_without_changing_links():
    tx = Tx()
    tx.unit["status"] = "INACTIVE"
    before = deepcopy(tx.unit)
    result = profiles.patch(tx, tx.unit["unit_id"], command(status="ACTIVE", reason="恢复档案"))
    assert result["status"] == "ACTIVE" and result["unit_id"] == before["unit_id"]
    assert tx.unit["private_production"] == before["private_production"]
    assert tx.unit["private_sensor"] == before["private_sensor"]
    assert tx.audit[0]["before_value"].obj["status"] == "INACTIVE"


@pytest.mark.parametrize("which", ["code", "area"])
def test_code_and_area_corrections_only_change_fields_explicitly_supplied(which):
    tx = Tx()
    original = deepcopy(tx.unit)
    values = {"code": "0002"} if which == "code" else {"area_value": "5", "area_unit": "平方米"}
    result = profiles.patch(tx, tx.unit["unit_id"], command(**values, reason="人工核对"))
    for key in {"code", "area_value", "area_unit"} - values.keys():
        assert result[key] == original[key]
    assert len(tx.audit) == 1


def test_legacy_explicit_null_name_and_status_remain_no_change_without_invented_reason():
    tx = Tx()
    result = profiles.patch(tx, tx.unit["unit_id"], command(name=None, status=None))
    assert result["name"] == "原塘名" and result["status"] == "ACTIVE"
    assert tx.audit[0]["reason"] is None


# 二期起地块（FIELD）也能改面积；编号仍只给塘（地块改面积的正向用例在 test_field_profiles_postgres）
@pytest.mark.parametrize(
    "extension,unit_type",
    [(dict(code="002"), t) for t in ("COOP", "FIELD", "OTHER")]
    + [(dict(area_value="1", area_unit="亩"), t) for t in ("COOP", "OTHER")],
)
def test_non_pond_extensions_are_rejected_without_affecting_old_metadata_updates(extension, unit_type):
    tx = Tx()
    tx.unit["unit_type"] = unit_type
    old = deepcopy(tx.unit)
    with pytest.raises(FarmError, match="仅适用于塘"):
        profiles.patch(tx, tx.unit["unit_id"], command(**extension, reason="人工核对"))
    assert tx.unit == old and not tx.updates and not tx.audit


@pytest.mark.parametrize("revocation", ["permission", "scope"])
def test_replay_rechecks_permission_and_current_scope_before_looking_up_receipt(revocation):
    tx = Tx()
    body = command(status="INACTIVE")
    profiles.patch(tx, tx.unit["unit_id"], body)
    if revocation == "permission":
        tx.allowed = False
    else:
        tx.scoped = False
    with pytest.raises(FarmError):
        profiles.patch(tx, tx.unit["unit_id"], body)
    assert tx.command_calls == 1 and len(tx.audit) == 1


def test_same_command_with_different_content_is_not_a_second_correction():
    tx = Tx()
    body = command(status="INACTIVE")
    profiles.patch(tx, tx.unit["unit_id"], body)
    changed = body.model_copy(update={"status": "ACTIVE"})
    with pytest.raises(FarmError, match="原命令内容变化"):
        profiles.patch(tx, tx.unit["unit_id"], changed)
    assert len(tx.updates) == len(tx.audit) == 1


@pytest.mark.parametrize("loss", ["company", "base", "identity"])
def test_fresh_iam_write_gate_precedes_even_replayed_receipts(loss):
    tx = Tx()
    tx.admin_id = "synthetic-admin"
    tx.iam_context["iam_stations"] = [str(tx.unit["station_id"])]
    body = command(status="INACTIVE", reason="人工核对停用")
    first = profiles.patch(tx, tx.unit["unit_id"], body)
    assert first["status"] == "INACTIVE" and tx.context_reads == 1
    if loss == "company":
        tx.iam_context["company_write_allowed"] = False
    elif loss == "base":
        tx.iam_context["iam_stations"] = [str(uuid4())]
    else:
        tx.iam_context = None
    with pytest.raises(FarmError) as caught:
        profiles.patch(tx, tx.unit["unit_id"], body)
    assert caught.value.status in {403, 404}
    assert tx.context_reads == 2 and tx.command_calls == 1
    assert len(tx.audit) == len(tx.updates) == 1


def test_auditor_with_explicit_company_base_and_farm_action_scope_can_patch():
    tx = Tx()
    tx.admin_id = "synthetic-auditor-admin"
    tx.membership = lambda: {"role_code": "AUDITOR", "status": "ACTIVE"}
    tx.iam_context["iam_stations"] = [str(tx.unit["station_id"])]
    tx.iam_context["company_write_allowed"] = True
    result = profiles.patch(tx, tx.unit["unit_id"], command(code="0002", reason="已授权核对"))
    assert result["code"] == "0002" and tx.context_reads == 1
    assert tx.required == ["structure.unit.update"] and len(tx.audit) == 1


@pytest.mark.parametrize("operation", [profiles.detail, profiles.history])
def test_static_reads_refresh_iam_scope_without_requiring_company_write(operation):
    tx = Tx()
    tx.admin_id = "synthetic-readonly-auditor"
    tx.iam_context.update(iam_stations=[str(tx.unit["station_id"])], company_write_allowed=False)
    operation(tx, tx.unit["unit_id"])
    assert tx.context_reads == 1 and tx.required == ["structure.unit.read"]
    tx.iam_context["iam_stations"] = [str(uuid4())]
    with pytest.raises(FarmError):
        operation(tx, tx.unit["unit_id"])
    assert tx.context_reads == 2 and not tx.audit


def test_legacy_saved_receipt_replays_without_new_default_hash_fields_or_extra_response_fields():
    tx = Tx()
    body = command(name="旧客户端已保存名称", status="INACTIVE")
    tx.unit.update(name=body.name, status=body.status, version=3)
    old_body = profiles.m.MetadataPatch(
        client_command_id=body.client_command_id,
        expected_version=body.expected_version,
        name=body.name,
        status=body.status,
    )
    route = f"patch:production_units:{tx.unit['unit_id']}"
    original = {**deepcopy(tx.unit), "receipt_id": str(uuid4()), "replayed": False}
    tx.commands[body.client_command_id] = digest({"route": route, "body": old_body.model_dump()}), original
    result = profiles.patch(tx, tx.unit["unit_id"], body)
    assert result["receipt_id"] == original["receipt_id"] and result["replayed"] is True
    assert result["version"] == 3 and result["name"] == body.name
    assert set(result) == set(profiles.STATIC_FIELDS) | {"receipt_id", "replayed"}
    assert not tx.audit and not tx.updates


@pytest.mark.parametrize("where", ["locked_read", "cas_update"])
def test_version_conflict_never_appends_a_profile_history(where):
    tx = Tx()
    body = command(code="002", reason="人工核对")
    if where == "locked_read":
        tx.unit["version"] = 3
    else:
        tx.cas_miss = True
    old = deepcopy(tx.unit)
    with pytest.raises(FarmError) as caught:
        profiles.patch(tx, tx.unit["unit_id"], body)
    assert caught.value.code == "VERSION_CONFLICT" and caught.value.status == 409
    assert tx.unit == old and not tx.audit


@pytest.mark.parametrize(
    "values",
    [
        dict(code="002"),
        dict(area_value="1", area_unit="亩"),
        dict(code="002", reason=" "),
        dict(code=None, reason="人工核对"),
        dict(code="", reason="人工核对"),
        dict(code="01\n02", reason="人工核对"),
        dict(code="\t001", reason="人工核对"),
        dict(code="00\u00851", reason="人工核对"),
        dict(code=2, reason="人工核对"),
        dict(code="a" * 65, reason="人工核对"),
        dict(area_value="1", reason="人工核对"),
        dict(area_unit="亩", reason="人工核对"),
        dict(area_value=None, area_unit=None, reason="人工核对"),
        dict(area_value="0", area_unit="亩", reason="人工核对"),
        dict(area_value="-1", area_unit="亩", reason="人工核对"),
        dict(area_value="1.0001", area_unit="亩", reason="人工核对"),
        dict(area_value=1.5, area_unit="亩", reason="人工核对"),
        dict(area_value="1", area_unit="未知", reason="人工核对"),
        dict(expected_version=True),
        dict(group_id=str(uuid4())),
        dict(unit_type="FIELD"),
    ],
)
def test_untrusted_patch_rejects_ambiguous_area_controls_and_extra_identity_fields(values):
    payload = {"client_command_id": uuid4(), "expected_version": 2, **values}
    with pytest.raises(ValidationError):
        profiles.UnitPatch(**payload)


def test_additive_history_migration_has_no_backfill_or_history_rewrite_and_is_immutable():
    sql = (Path(__file__).parents[2] / "sql/postgresql/farm/064_unit_profile_history.sql").read_text()
    assert "ENABLE ROW LEVEL SECURITY" in sql and "FORCE ROW LEVEL SECURITY" in sql
    assert "GRANT SELECT,INSERT" in sql and "BEFORE UPDATE OR DELETE" in sql
    assert "farm.reject_history_mutation()" in sql and "REVOKE ALL" in sql
    assert not any(
        word in sql.upper()
        for word in ("INSERT INTO", "UPDATE FARM.", "DELETE FROM", "ALTER TABLE FARM.PRODUCTION_UNITS")
    )
