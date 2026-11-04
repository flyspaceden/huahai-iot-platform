from copy import deepcopy
from uuid import uuid4

import pytest

from huahai_iot_farm import lab_external_settings as settings
from huahai_iot_farm.permissions import baseline
from huahai_iot_farm.repository import FarmError


class Tx:
    def __init__(self, *, owner=False, permission=True):
        self.org, self.actor = uuid4(), uuid4()
        self.owner, self.permission = owner, permission
        self.company_exists = True
        self.rows, self.history, self.receipts = {}, [], {}

    def is_company_permission_owner(self):
        return self.owner

    def require(self, permission):
        assert permission == settings.PERMISSION
        if not self.permission:
            raise FarmError("SCOPE_FORBIDDEN", "没有权限", 403)

    def execute(self, sql, params):
        assert "pg_advisory_xact_lock" in sql and str(self.org) in params[0]

    def one(self, sql, params):
        if sql.startswith("SELECT organization_id FROM iot.organizations"):
            return {"organization_id": self.org} if self.company_exists else None
        if sql.startswith("SELECT response FROM farm.command_receipts"):
            assert "route_key='lab-external-settings'" in sql and "scope_kind='COMPANY'" in sql
            row = self.receipts.get(tuple(params))
            return {"response": deepcopy(row[1])} if row else None
        if sql.startswith("SELECT enabled"):
            return deepcopy(self.rows.get(str(params[0])))
        assert sql.startswith("INSERT INTO farm.lab_external_settings")
        org, enabled, version, _actor = params
        self.rows[str(org)] = {"enabled": enabled, "version": version}
        return deepcopy(self.rows[str(org)])

    def insert(self, table, values):
        assert table == "lab_external_setting_versions"
        self.history.append(deepcopy(values))

    def command(self, route, body, callback):
        key = (self.org, self.actor, body.client_command_id)
        if key in self.receipts:
            old_body, response = self.receipts[key]
            if body != old_body:
                raise FarmError("COMMAND_PAYLOAD_CONFLICT", "请求不一致", 409)
            return {**response, "replayed": True}
        response = {**callback(), "receipt_id": str(uuid4()), "replayed": False}
        self.receipts[key] = (body, response)
        return response


def body(enabled, version, command=None):
    return settings.SettingsSave(
        enabled=enabled, expected_version=version, client_command_id=command or uuid4()
    )


def test_permission_is_independent_and_owner_can_configure():
    assert settings.PERMISSION not in baseline("COMPANY_ADMIN")
    assert settings.PERMISSION not in baseline("FARMER")
    unauthorized = Tx(permission=False)
    with pytest.raises(FarmError) as error:
        settings.read(unauthorized)
    assert error.value.status == 403
    with pytest.raises(FarmError):
        settings.save(unauthorized, body(True, 0))
    assert settings.read(Tx(owner=True, permission=False))["enabled"] is False


def test_company_default_version_audit_cas_idempotency_and_separation(monkeypatch):
    # 仅验证未来受控出口完成后的配置算法；真实运行中该条件保持关闭。
    monkeypatch.setattr(settings, "_available", lambda: True)
    tx = Tx()
    first_company = tx.org
    assert settings.read(tx) == {"enabled": False, "version": 0, "can_configure": True,
                                 "availability": "AVAILABLE"}
    first = body(True, 0)
    stored = settings.save(tx, first)
    assert stored["enabled"] is True and stored["version"] == 1 and not stored["replayed"]
    assert settings.save(tx, first)["replayed"] and len(tx.history) == 1
    assert settings.read_receipt(tx, first.client_command_id)["replayed"]
    old_actor = tx.actor
    tx.actor = uuid4()
    with pytest.raises(FarmError):
        settings.read_receipt(tx, first.client_command_id)
    tx.actor = old_actor
    with pytest.raises(FarmError) as error:
        settings.save(tx, body(False, 0))
    assert error.value.code == "VERSION_CONFLICT"
    second_company = uuid4()
    tx.org = second_company
    with pytest.raises(FarmError):
        settings.read_receipt(tx, first.client_command_id)
    assert not settings.read(tx)["enabled"] and settings.read(tx)["version"] == 0
    assert settings.save(tx, body(True, 0))["version"] == 1
    tx.org = first_company
    assert settings.save(tx, body(False, 1))["version"] == 2
    assert [(row["organization_id"], row["version"], row["enabled"]) for row in tx.history] == [
        (first_company, 1, True), (second_company, 1, True), (first_company, 2, False),
    ]


def test_unavailable_blocks_new_writes_but_preserves_authorized_old_receipts():
    tx = Tx()
    assert settings.read(tx)["availability"] == "UNAVAILABLE"
    previous = body(True, 0)
    result = {"enabled": True, "version": 1, "can_configure": True,
              "availability": "UNAVAILABLE", "receipt_id": str(uuid4()), "replayed": False}
    tx.receipts[(tx.org, tx.actor, previous.client_command_id)] = (previous, result)
    assert settings.save(tx, previous)["replayed"]
    assert settings.read_receipt(tx, previous.client_command_id)["replayed"]
    for desired in (True, False):
        with pytest.raises(FarmError) as error:
            settings.save(tx, body(desired, 0))
        assert error.value.code == "DEPENDENCY_NOT_READY" and error.value.status == 503
    assert not tx.rows and not tx.history and len(tx.receipts) == 1


def test_missing_company_is_not_reported_as_default_and_authentication_runs_first():
    tx = Tx(permission=False)
    tx.company_exists = False
    with pytest.raises(FarmError) as unauthorized:
        settings.read(tx)
    assert unauthorized.value.status == 403
    tx.permission = True
    with pytest.raises(FarmError) as missing:
        settings.read(tx)
    assert missing.value.status == 404
    with pytest.raises(FarmError) as blocked:
        settings.save(tx, body(True, 0))
    assert blocked.value.status == 404


def test_strict_bool_and_foreign_fields_are_rejected():
    with pytest.raises(ValueError):
        settings.SettingsSave(enabled="true", expected_version=0, client_command_id=uuid4())
    with pytest.raises(ValueError):
        settings.SettingsSave(enabled=True, expected_version=0, client_command_id=uuid4(), extra=True)


def test_connected_mode_opens_only_with_live_status_and_can_close_when_status_is_unavailable():
    tx = Tx()
    tx.lab_dispatch_receipts = True
    tx.lab_dispatch_status = lambda: False
    state = settings.read(tx)
    assert state["can_enable"] is False and state["can_disable"] is True
    with pytest.raises(FarmError) as blocked:
        settings.save(tx, body(True, 0))
    assert blocked.value.code == "DEPENDENCY_NOT_READY" and not tx.history
    tx.lab_dispatch_status = lambda: True
    opened = settings.save(tx, body(True, 0))
    assert opened["enabled"] and opened["can_enable"]
    tx.lab_dispatch_status = lambda: False
    assert settings.save(tx, body(False, 1))["enabled"] is False
    assert [item["enabled"] for item in tx.history] == [True, False]


def test_http_contract_and_invalid_state_are_chinese(tmp_path, monkeypatch):
    from test_lab_api_v2 import client_for

    from huahai_iot_farm.api import PREFIX

    client, repo = client_for(tmp_path)
    seen = []
    monkeypatch.setattr(settings, "read", lambda tx: {"enabled": False, "version": 0,
                                                   "can_configure": True, "availability": "UNAVAILABLE"})
    monkeypatch.setattr(settings, "save", lambda tx, value: seen.append(value) or {
        "enabled": value.enabled, "version": 1, "can_configure": True,
        "availability": "UNAVAILABLE", "receipt_id": str(uuid4()), "replayed": False,
    })
    path = f"{PREFIX}/organizations/{uuid4()}/lab-external-settings"
    assert client.get(path).json()["data"]["enabled"] is False
    result = client.post(
        path, json={"enabled": True, "expected_version": 0, "client_command_id": str(uuid4())}
    )
    assert result.status_code == 200 and result.json()["data"]["availability"] == "UNAVAILABLE"
    assert len(seen) == 1 and seen[0].enabled is True and repo.active == 0
    bad = client.post(
        path, json={"enabled": "true", "expected_version": 0, "client_command_id": str(uuid4())}
    )
    assert bad.status_code == 422 and len(seen) == 1
    assert all("input" not in field and "ctx" not in field for field in bad.json()["error"]["fields"])


def test_http_save_requests_write_authentication():
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    from huahai_iot_farm import quality_report_api

    flags = []
    router = APIRouter()
    quality_report_api.install(router, lambda request, org, callback, **kw: flags.append(kw) or {}, None)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    response = client.post(f"/organizations/{uuid4()}/lab-external-settings", json={
        "enabled": True, "expected_version": 0, "client_command_id": str(uuid4()),
    })
    assert response.status_code == 200 and flags == [{"write": True}]
