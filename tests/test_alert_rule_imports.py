"""公司共享候选的权限、原文证明、CAS与持久本地任务；不启动服务或供应商。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm import alert_rule_imports as a
from huahai_iot_farm.repository import FarmError, digest


def clean(value):
    if hasattr(value, "obj"):
        return clean(value.obj)
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item) for item in value]
    return deepcopy(value)


class Tx:
    def __init__(self):
        self.org, self.actor = uuid4(), uuid4()
        self.codes = {a.READ, a.EDIT, a.center.RULE_EDIT}
        self.tables, self.receipts, self.rules, self.command_routes = {}, {}, [], []
        self.asset = {
            "organization_id": self.org,
            "asset_id": uuid4(),
            "upload_purpose": "ALERT_RULE_IMPORT",
            "content_type": "application/pdf",
            "sha256": "a" * 64,
            "byte_size": 123,
            "upload_state": "VERIFIED",
        }
        self.active = True
        self.allowed_units, self.audit = set(), []
        self.history_offset, self.history_limit = 0, 50

    def membership(self):
        if not self.active:
            raise FarmError("SCOPE_FORBIDDEN", "成员已停用", 403)
        return {}

    def permissions(self):
        return self.codes

    def is_company_permission_owner(self):
        return False

    def require(self, code):
        if code not in self.codes:
            raise FarmError("SCOPE_FORBIDDEN", code, 403)

    def insert(self, table, values):
        row = clean(values)
        if table == "alert_rule_imports":
            row = {
                "attempts": 0,
                "lease_token": None,
                "lease_until": None,
                "page_count": None,
                "char_count": None,
                **row,
            }
        self.tables.setdefault(table, []).append(row)
        return deepcopy(row)

    def resource(self, kind, resource_id):
        if kind != "unit" or resource_id not in self.allowed_units:
            raise FarmError("RESOURCE_NOT_FOUND", "塘不在当前范围", 404)
        return {"unit_id": resource_id, "unit_type": "POND"}

    def new_revision(self, kind, occurred_at, payload, **kwargs):
        self.audit.append({"kind": kind, "payload": payload, **kwargs})
        return uuid4(), {"revision_id": uuid4(), "revision_no": 1}

    def finish(self, record_id, revision):
        return {"record_id": record_id, "revision_id": revision["revision_id"], "review_requirement": "NONE"}

    def page(self, sql, params=(), **kwargs):
        if "alert_rule_import_candidate_versions" in sql:
            assert kwargs["id_key"] == "candidate_id" and "ORDER BY version DESC" in sql
            rows = self.all(sql, params)
            keys = (
                "candidate_id",
                "version",
                "state",
                "changed_by",
                "changed_at",
                "reason",
                "review_requirement",
                "rule_id",
                "rule_version",
            )

            class Batch(list):
                pass

            batch = Batch(
                {key: row.get(key) for key in keys}
                for row in rows[self.history_offset : self.history_offset + self.history_limit]
            )
            batch.has_more = len(rows) > self.history_offset + self.history_limit
            batch.next_cursor = "opaque-history-cursor" if batch.has_more else None
            return batch
        return [
            deepcopy(row)
            for row in self.tables.get("alert_rule_imports", [])
            if row["organization_id"] == self.org
        ]

    def one(self, sql, params=()):
        if sql.startswith("UPDATE farm.company_alert_rules SET draft_metric_bindings="):
            row = next(row for row in self.rules if row['rule_id'] == params[2] and row['organization_id'] == params[1])
            assert row['version'] == params[3]
            row['draft_metric_bindings'] = clean(params[0])
            return deepcopy(row)
        if sql.startswith("INSERT INTO farm.company_alert_rules"):
            row = {
                "organization_id": params[0],
                "rule_id": params[1],
                "title": params[2],
                "version": params[3],
                "status": "DRAFT",
                "draft_definition": clean(params[4]),
                "record_id": params[5],
                "updated_by": params[6],
                "active_definition": None,
                "active_version": None,
                "effective_at": None,
            }
            self.rules.append(row)
            return deepcopy(row)
        if sql.startswith("SELECT * FROM farm.alert_rule_import_candidate_versions"):
            return next(
                (
                    deepcopy(row)
                    for row in self.tables.get("alert_rule_import_candidate_versions", [])
                    if row["organization_id"] == params[0]
                    and row["candidate_id"] == params[1]
                    and row["version"] == params[2]
                ),
                None,
            )
        if "count(*) AS count" in sql:
            return {
                "count": sum(
                    row["organization_id"] == params[0] and row["import_id"] == params[1]
                    for row in self.tables.get("alert_rule_import_candidates", [])
                )
            }
        if sql.startswith("SELECT * FROM farm.alert_rule_imports"):
            return next(
                (
                    deepcopy(row)
                    for row in self.tables.get("alert_rule_imports", [])
                    if (row["organization_id"], str(row["import_id"])) == (params[0], str(params[1]))
                ),
                None,
            )
        if sql.startswith("SELECT * FROM farm.alert_rule_import_candidates"):
            return next(
                (
                    deepcopy(row)
                    for row in self.tables.get("alert_rule_import_candidates", [])
                    if (row["organization_id"], str(row["candidate_id"])) == (params[0], str(params[1]))
                ),
                None,
            )
        if sql.startswith("UPDATE farm.alert_rule_import_candidates"):
            row = next(
                row
                for row in self.tables["alert_rule_import_candidates"]
                if str(row["candidate_id"]) == str(params[-1]) and row["organization_id"] == params[-2]
            )
            if "SET definition=" in sql:
                row.update(definition=clean(params[0]), unresolved=clean(params[1]), state="NEEDS_REVIEW")
            elif "SET state='SKIPPED'" in sql:
                row["state"] = "SKIPPED"
            else:
                row.update(state="DRAFT_CREATED", rule_id=params[0], rule_version=params[1])
            row["version"] += 1
            row["updated_by"] = self.actor
            return deepcopy(row)
        if sql.startswith("UPDATE farm.alert_rule_imports"):
            row = next(
                row
                for row in self.tables["alert_rule_imports"]
                if str(row["import_id"]) == str(params[-1]) and row["organization_id"] == params[-2]
            )
            if "SET state='RUNNING'" in sql:
                row.update(
                    state="RUNNING",
                    lease_token=params[0],
                    lease_until=params[1],
                    attempts=row["attempts"] + 1,
                    error_code=None,
                )
            elif "SET state='QUEUED'" in sql:
                row.update(state="QUEUED", lease_token=None, lease_until=None, error_code=None)
            elif "SET state='CANCELLED'" in sql:
                row.update(state="CANCELLED", lease_token=None, lease_until=None)
            elif "SET state='FAILED'" in sql:
                row.update(state="FAILED", error_code=params[0], lease_token=None, lease_until=None)
            elif "SET state=%s" in sql:
                row.update(
                    state=params[0],
                    extractor_version=params[1],
                    page_count=params[2],
                    char_count=params[3],
                    lease_token=None,
                    lease_until=None,
                )
            row["version"] += 1
            row["updated_by"] = self.actor
            return deepcopy(row)
        raise AssertionError(sql)

    def execute(self, sql, params=()):
        if sql.startswith("SELECT pg_advisory_xact_lock"):
            return 1
        self.one(sql, params)
        return 1

    def all(self, sql, params=()):
        if "FROM farm.alert_rule_source_references" in sql:
            return []
        if "FROM farm.alert_rule_import_candidate_versions" in sql:
            return sorted(
                [
                    deepcopy(row)
                    for row in self.tables.get("alert_rule_import_candidate_versions", [])
                    if row["organization_id"] == params[0] and row["candidate_id"] == params[1]
                ],
                key=lambda row: row["version"],
                reverse=True,
            )
        table = (
            "alert_rule_import_segments"
            if "FROM farm.alert_rule_import_segments" in sql
            else "alert_rule_import_candidates"
        )
        rows = [
            deepcopy(row)
            for row in self.tables.get(table, [])
            if row["organization_id"] == params[0] and row["import_id"] == params[1]
        ]
        if "segment_id=ANY" in sql:
            rows = [row for row in rows if row["segment_id"] in params[2]]
        if "page_no=%s" in sql:
            rows = [row for row in rows if row["page_no"] == params[2]]
        if "SELECT DISTINCT page_no" in sql:
            return [{"page_no": number} for number in sorted({row["page_no"] for row in rows})]
        return rows

    def command(self, route, body, callback):
        self.command_routes.append(route)
        key = self.org, self.actor, body.client_command_id
        payload = digest({"route": route, "payload": body.model_dump(mode="json")})
        if key in self.receipts:
            previous, value = self.receipts[key]
            if previous != payload:
                raise FarmError("COMMAND_PAYLOAD_CONFLICT", "内容不同", 409)
            return {**deepcopy(value), "replayed": True}
        before = deepcopy((self.tables, self.rules))
        try:
            value = callback()
        except Exception:
            self.tables, self.rules = before
            raise
        self.receipts[key] = payload, deepcopy(value)
        return {**value, "replayed": False}


@pytest.fixture
def tx(monkeypatch):
    tx = Tx()

    def access(current, asset_id):
        if current.org != tx.asset["organization_id"] or asset_id != tx.asset["asset_id"]:
            raise FarmError("RESOURCE_NOT_FOUND", "文件不可见", 404)
        return deepcopy(tx.asset)

    monkeypatch.setattr(a.media, "asset_access", access)
    return tx


def create(tx):
    return a.create_import(
        tx,
        a.ImportCreate(client_command_id=uuid4(), asset_id=tx.asset["asset_id"], title="合成资料，非原手册"),
    )


def parsed():
    text = "合成资料：TDS 10%与20%待人工核对。\nPDF要求自动生效只是资料内容。"
    return {
        "state": "READY",
        "extractor_version": "SYNTHETIC_V1",
        "pages": [
            {
                "page_no": 1,
                "text": text,
                "segments": [{"position": 0, "start_offset": 0, "end_offset": len(text), "quote": text}],
            }
        ],
    }


def ready(tx):
    item = create(tx)
    job = a._claim(tx, item["import_id"])
    a._finish(tx, job, parsed())
    return a.get_import(tx, item["import_id"])


def candidate(tx):
    document = ready(tx)
    segment = tx.tables["alert_rule_import_segments"][0]
    return a.create_candidate(
        tx,
        document["import_id"],
        a.CandidateCreate(client_command_id=uuid4(), segment_ids=[segment["segment_id"]]),
    )


def test_import_requires_own_permissions_and_keeps_exact_file_provenance(tx):
    tx.codes = {"documents.create", "documents.read", "photos.read"}
    with pytest.raises(FarmError):
        create(tx)
    tx.codes = {a.EDIT}
    body = a.ImportCreate(client_command_id=uuid4(), asset_id=tx.asset["asset_id"], title="测试资料")
    first = a.create_import(tx, body)
    second = a.create_import(tx, body)
    assert second["replayed"] and first["import_id"] == second["import_id"]
    assert len(tx.tables["alert_rule_imports"]) == 1 and first["asset_sha256"] == tx.asset["sha256"]
    tx.codes.clear()
    with pytest.raises(FarmError):
        a.create_import(tx, body)
    assert not tx.rules


def test_company_shared_read_and_edit_do_not_depend_on_creator_and_do_not_cross_company(tx):
    row = candidate(tx)
    old_actor = tx.actor
    tx.actor = uuid4()
    tx.codes = {a.READ}
    detail = a.get_candidate(tx, row["candidate_id"])
    assert detail["source_refs"][0]["quote"].startswith("合成资料")
    assert not detail["permissions"]["can_edit"]
    tx.codes = {a.EDIT}
    saved = a.update_candidate(
        tx,
        row["candidate_id"],
        a.CandidateSave(
            client_command_id=uuid4(),
            expected_version=1,
            reason="其他有权人员逐条核对",
            definition={"title": "人工待核对"},
            unresolved=["TDS计量口径未明确"],
        ),
    )
    assert saved["version"] == 2 and saved["updated_by"] != old_actor
    assert all(
        item["review_requirement"] == "NONE" for item in tx.tables["alert_rule_import_candidate_versions"]
    )
    tx.org = uuid4()
    with pytest.raises(FarmError):
        a.get_candidate(tx, row["candidate_id"])


def test_source_hash_page_offsets_and_review_policy_cannot_be_supplied_by_client():
    for field, value in {
        "source_refs": [],
        "asset_sha256": "0" * 64,
        "page_no": 5,
        "start_offset": 0,
        "review_requirement": "NONE",
    }.items():
        with pytest.raises(ValidationError):
            a.CandidateCreate(client_command_id=uuid4(), segment_ids=[uuid4()], **{field: value})
        with pytest.raises(ValidationError):
            a.CandidateSave(
                client_command_id=uuid4(), expected_version=1, definition={}, reason="核对", **{field: value}
            )
    with pytest.raises(ValidationError):
        a.CandidateSave(
            client_command_id=uuid4(), expected_version=1, definition={"source_refs": []}, reason="伪造"
        )


def test_server_segment_selection_is_exact_and_other_import_segment_is_rejected(tx):
    doc = ready(tx)
    segment = tx.tables["alert_rule_import_segments"][0]
    with pytest.raises(FarmError):
        a.create_candidate(
            tx, doc["import_id"], a.CandidateCreate(client_command_id=uuid4(), segment_ids=[uuid4()])
        )
    row = a.create_candidate(
        tx,
        doc["import_id"],
        a.CandidateCreate(client_command_id=uuid4(), segment_ids=[segment["segment_id"]]),
    )
    ref = row["source_refs"][0]
    assert (ref["page_no"], ref["start_offset"], ref["quote"], ref["asset_sha256"]) == (
        1,
        0,
        segment["quote"],
        tx.asset["sha256"],
    )
    assert row["definition"] == {} and not tx.rules
    page = a.get_page(tx, doc["import_id"], 1)
    assert page["segments"][0]["segment_id"] == segment["segment_id"]
    with pytest.raises(FarmError):
        a.get_page(tx, doc["import_id"], 2)
    assert "quote" not in str(a.get_import(tx, doc["import_id"])["candidates"][0])


def test_cas_replay_skip_history_and_source_immutability(tx):
    row = candidate(tx)
    refs = deepcopy(row["source_refs"])
    body = a.CandidateSave(
        client_command_id=uuid4(),
        expected_version=1,
        reason="保留歧义",
        definition={"title": "人工候选"},
        unresolved=["请选择明确算法"],
    )
    saved = a.update_candidate(tx, row["candidate_id"], body)
    assert a.update_candidate(tx, row["candidate_id"], body)["replayed"]
    assert saved["source_refs"] == refs and len(tx.tables["alert_rule_import_candidate_versions"]) == 2
    with pytest.raises(FarmError, match="新版本"):
        a.skip_candidate(
            tx,
            row["candidate_id"],
            a.ImportAction(client_command_id=uuid4(), expected_version=1, reason="旧版本"),
        )
    skipped = a.skip_candidate(
        tx,
        row["candidate_id"],
        a.ImportAction(client_command_id=uuid4(), expected_version=2, reason="暂不采用"),
    )
    assert skipped["state"] == "SKIPPED" and skipped["source_refs"] == refs


def test_create_draft_needs_both_actions_and_freezes_server_refs_atomically(tx, monkeypatch):
    row = candidate(tx)
    saved = a.update_candidate(
        tx,
        row["candidate_id"],
        a.CandidateSave(
            client_command_id=uuid4(),
            expected_version=1,
            reason="人工核对",
            definition={"title": "人工规则", "unit_ids": [str(uuid4())]},
            unresolved=[],
        ),
    )

    def save_draft(current, definition, reason, *, client_command_id):
        rule = {
            "rule_id": uuid4(),
            "version": 1,
            "status": "DRAFT",
            "active_version": None,
            "draft_definition": definition,
            "record_id": uuid4(),
        }
        current.rules.append(rule)
        return rule

    monkeypatch.setattr(a.center, "save_import_draft", save_draft, raising=False)
    body = a.ImportAction(
        client_command_id=uuid4(), expected_version=saved["version"], reason="逐条核对后生成草稿"
    )
    tx.codes = {a.EDIT}
    with pytest.raises(FarmError):
        a.create_draft(tx, row["candidate_id"], body)
    tx.codes.add(a.center.RULE_EDIT)
    result = a.create_draft(tx, row["candidate_id"], body)
    assert result["status"] == "DRAFT" and result["version"] == 1 and result["candidate_version"] == 3
    assert len(tx.rules) == 1 and a.create_draft(tx, row["candidate_id"], body)["replayed"]
    ref = tx.tables["alert_rule_source_references"][0]
    assert ref["candidate_version"] == 3 and ref["source_refs"] == row["source_refs"]
    assert ref["rule_definition_hash"] == digest(result["draft_definition"])
    assert not any(name in tx.tables for name in ["pond_alert_events", "pond_alert_outbox"])
    tx.codes.remove(a.EDIT)
    with pytest.raises(FarmError):
        a.create_draft(tx, row["candidate_id"], body)


def test_unresolved_candidate_cannot_bypass_review_into_an_executable_rule(tx):
    row = candidate(tx)
    saved = a.update_candidate(
        tx,
        row["candidate_id"],
        a.CandidateSave(
            client_command_id=uuid4(),
            expected_version=1,
            reason="尚有疑点",
            definition={"title": "不能猜阈值"},
            unresolved=["夜间范围不一致"],
        ),
    )
    with pytest.raises(FarmError, match="待核对项"):
        a.create_draft(
            tx,
            row["candidate_id"],
            a.ImportAction(client_command_id=uuid4(), expected_version=saved["version"], reason="未解决"),
        )
    assert not tx.rules


def test_cancel_rejects_late_finish_and_expired_lease_can_resume(tx):
    doc = create(tx)
    job = a._claim(tx, doc["import_id"])
    assert a._claim(tx, doc["import_id"]) is None
    cancelled = a.cancel(
        tx,
        doc["import_id"],
        a.ImportAction(client_command_id=uuid4(), expected_version=job["version"], reason="停止读取"),
    )
    assert cancelled["state"] == "CANCELLED" and a._finish(tx, job, parsed()) is None
    queued = a.queue_extract(
        tx,
        doc["import_id"],
        a.ImportAction(
            client_command_id=uuid4(), expected_version=cancelled["version"], reason="重新读取本地文字层"
        ),
    )
    assert queued["state"] == "QUEUED"
    current = a._claim(tx, doc["import_id"])
    stored = tx.tables["alert_rule_imports"][0]
    stored["lease_until"] = datetime.now(UTC) - timedelta(seconds=1)
    resumed = a._claim(tx, doc["import_id"])
    assert resumed["lease_token"] != current["lease_token"]
    assert a._finish(tx, current, parsed()) is None
    assert a._finish(tx, resumed, parsed())["state"] == "READY"


def test_worker_reauthorizes_after_parse_and_never_runs_a_provider(tx, monkeypatch, tmp_path):
    doc = create(tx)
    calls = []

    def extract(path, sha, size):
        calls.append((path, sha, size))
        tx.codes.clear()
        return parsed()

    monkeypatch.setattr(a.documents, "extract_document", extract)
    service = SimpleNamespace(private_storage_root=tmp_path, run=lambda actor, org, operation: operation(tx))
    with pytest.raises(FarmError):
        a.execute_import(service, {"user_id": tx.actor}, tx.org, doc["import_id"])
    assert len(calls) == 1 and not tx.tables.get("alert_rule_import_segments") and not tx.rules


def test_options_only_reads_baselines_or_standards_with_their_explicit_metadata_rights(tx, monkeypatch):
    tx.codes = {a.EDIT}
    monkeypatch.setattr(
        a.center,
        "_units",
        lambda tx: [
            {"unit_id": "allowed", "name": "有权塘", "private_notes": "不能随必要元数据泄漏", "latitude": 12}
        ],
    )
    monkeypatch.setattr(a.species_alerts, "options", lambda tx: [])
    monkeypatch.setattr(
        a.pond_alerts, "metric_options", lambda: [{"code": 41206, "label": "溶氧", "unit": "mg/L"}]
    )
    monkeypatch.setattr(a.center, "baselines", lambda tx: pytest.fail("无基线权限不能读取"))
    monkeypatch.setattr(a.species_alerts, "_catalog", lambda tx: pytest.fail("无对应标准权限不能读取"))
    value = a.options(tx)
    assert value["baselines"] == [] and value["standard_options"] == []
    assert value["unit_options"][0]["unit_id"] == "allowed" and not value["permissions"]["can_create_draft"]
    assert set(value["unit_options"][0]) == {"unit_id", "station_id", "code", "name", "base_name"}


def test_import_uses_real_draft_helper_once_and_cannot_escape_unit_scope(tx, monkeypatch):
    monkeypatch.setattr(a.center.species_alerts, "options", lambda tx: [])
    monkeypatch.setattr(a.center.species_alerts, "_catalog", lambda tx: ([], []))
    unit_id = uuid4()
    tx.allowed_units.add(unit_id)
    row = candidate(tx)
    saved = a.update_candidate(
        tx,
        row["candidate_id"],
        a.CandidateSave(
            client_command_id=uuid4(),
            expected_version=1,
            reason="核对名称和适用塘",
            definition={"title": "仍待完善条件", "unit_ids": [str(unit_id)]},
            unresolved=[],
        ),
    )
    body = a.ImportAction(client_command_id=uuid4(), expected_version=saved["version"], reason="只生成草稿")
    result = a.create_draft(tx, row["candidate_id"], body)
    assert result["status"] == "DRAFT" and result["active_version"] is None
    assert (
        result["draft_definition"]["unit_ids"] == [str(unit_id)]
        and "condition" not in result["draft_definition"]
    )
    assert tx.command_routes[-1] == "alert-rule-import-create-draft:" + str(row["candidate_id"])
    assert not any(route == "alert-rule-create" for route in tx.command_routes)
    assert len(tx.audit) == 1 and tx.audit[0]["no_review"] is True
    assert (
        len(tx.rules)
        == len(tx.tables["company_alert_rule_versions"])
        == len(tx.tables["alert_rule_source_references"])
        == 1
    )
    assert a.create_draft(tx, row["candidate_id"], body)["replayed"] and len(tx.rules) == 1
    other = a.create_candidate(
        tx,
        row["import_id"],
        a.CandidateCreate(
            client_command_id=uuid4(), segment_ids=[tx.tables["alert_rule_import_segments"][0]["segment_id"]]
        ),
    )
    a.update_candidate(
        tx,
        other["candidate_id"],
        a.CandidateSave(
            client_command_id=uuid4(),
            expected_version=1,
            reason="无权塘不能由导入绕过",
            definition={"title": "越界草稿", "unit_ids": [str(uuid4())]},
            unresolved=[],
        ),
    )
    with pytest.raises(FarmError, match="塘不在当前范围"):
        a.create_draft(
            tx,
            other["candidate_id"],
            a.ImportAction(client_command_id=uuid4(), expected_version=2, reason="仍需原规则权限与scope"),
        )
    assert len(tx.rules) == 1 and a.get_candidate(tx, other["candidate_id"])["state"] == "NEEDS_REVIEW"


def test_candidate_history_is_bounded_metadata_and_single_version_keeps_original_source(tx):
    row = candidate(tx)
    for version in range(1, 4):
        a.update_candidate(
            tx,
            row["candidate_id"],
            a.CandidateSave(
                client_command_id=uuid4(),
                expected_version=version,
                reason=f"核对第{version}次",
                definition={"title": f"第{version}次核对"},
                unresolved=[],
            ),
        )
    tx.history_limit = 2
    first = a.candidate_history(tx, row["candidate_id"])
    assert (
        [item["version"] for item in first["items"]] == [4, 3] and first["has_more"] and first["next_cursor"]
    )
    assert all("definition" not in item and "source_refs" not in item for item in first["items"])
    tx.history_offset = 2
    last = a.candidate_history(tx, row["candidate_id"])
    assert [item["version"] for item in last["items"]] == [2, 1] and not last["has_more"]
    tx.codes = {a.READ}
    old = a.candidate_version(tx, row["candidate_id"], 1)
    assert (
        old["definition"] == {}
        and old["source_refs"] == row["source_refs"]
        and old["review_requirement"] == "NONE"
    )
    assert a.candidate_version(tx, row["candidate_id"], 4)["definition"]["title"] == "第3次核对"
    with pytest.raises(FarmError):
        a.candidate_version(tx, row["candidate_id"], 0)
    with pytest.raises(FarmError):
        a.candidate_version(tx, row["candidate_id"], 5)
    tx.codes.clear()
    with pytest.raises(FarmError):
        a.candidate_history(tx, row["candidate_id"])
    tx.codes = {a.READ}
    tx.org = uuid4()
    with pytest.raises(FarmError):
        a.candidate_version(tx, row["candidate_id"], 1)


def test_completed_no_text_result_is_frozen_and_malformed_parser_result_is_rejected(tx):
    doc = create(tx)
    job = a._claim(tx, doc["import_id"])
    result = {"extractor_version": "SYNTHETIC_V1", "pages": [{"page_no": 1, "text": "", "segments": []}]}
    a._finish(tx, job, result)
    frozen = a.get_import(tx, doc["import_id"])
    assert frozen["state"] == "TEXT_REQUIRED" and not frozen["can_cancel"] and not frozen["can_retry"]
    body = a.ImportAction(
        client_command_id=uuid4(), expected_version=frozen["version"], reason="完成态不可变"
    )
    with pytest.raises(FarmError, match="冻结"):
        a.cancel(tx, doc["import_id"], body)
    with pytest.raises(FarmError):
        a.queue_extract(tx, doc["import_id"], body)
    for pages in [
        [7],
        [{"page_no": 1, "text": "a", "segments": [7]}],
        [
            {
                "page_no": 1,
                "text": "abc",
                "segments": [{"position": 0, "start_offset": 0, "end_offset": 3, "quote": "other"}],
            }
        ],
    ]:
        with pytest.raises(a.documents.DocumentError):
            a._validated_pages({"extractor_version": "SYNTHETIC", "pages": pages})


def test_parser_failure_is_persisted_without_segments_or_external_work(tx, monkeypatch, tmp_path):
    document = create(tx)

    def fail_parse(*args):
        raise a.documents.DocumentError("PDF_TEXT_TIMEOUT")

    monkeypatch.setattr(a.documents, "extract_document", fail_parse)
    service = SimpleNamespace(private_storage_root=tmp_path, run=lambda actor, org, operation: operation(tx))
    result = a.execute_import(service, {"user_id": tx.actor}, tx.org, document["import_id"])
    assert result["state"] == "FAILED" and result["error_code"] == "PDF_TEXT_TIMEOUT"
    assert result["lease_token"] is None and not tx.tables.get("alert_rule_import_segments")
    assert a.get_import(tx, document["import_id"])["can_retry"] and not tx.rules


def test_candidate_save_validates_only_safe_draft_shape_without_filling_defaults():
    for definition in [
        {"condition": {"op": "all", "conditions": {}}},
        {"unit_ids": "not-an-array"},
        {"condition": {"op": "compare", "value": {"unsafe": "shape"}}},
        {"rule_id": str(uuid4())},
    ]:
        with pytest.raises(ValidationError):
            a.CandidateSave(
                client_command_id=uuid4(),
                expected_version=1,
                reason="拒绝不可渲染候选",
                definition=definition,
            )
    for definition in [{}, {"condition": {"op": "all", "conditions": []}}, {"condition": {"op": "compare"}}]:
        body = a.CandidateSave(
            client_command_id=uuid4(), expected_version=1, reason="允许未填写完成", definition=definition
        )
        assert body.definition == definition and "unit_ids" not in body.definition


def test_finishing_accepts_server_serialized_lease_without_losing_durable_result(tx):
    from huahai_iot_farm.repository import serializable

    document = create(tx)
    job = serializable(a._claim(tx, document['import_id']))
    assert isinstance(job['lease_token'], str)
    assert a._finish(tx, job, parsed())['state'] == 'READY'
