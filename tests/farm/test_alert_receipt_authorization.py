from uuid import uuid4

import pytest

from huahai_iot_farm.repository import FarmError, authorize_command_receipt


class Tx:
    def __init__(self, codes=(), units=()):
        self.codes, self.units = set(codes), set(units)

    def membership(self):
        return {"status": "ACTIVE"}

    def permissions(self):
        return self.codes

    def require(self, code):
        if code not in self.codes:
            raise FarmError("SCOPE_FORBIDDEN", code, 403)

    def is_company_permission_owner(self):
        return False

    def resource(self, kind, identity):
        if kind != "unit" or identity not in self.units:
            raise FarmError("RESOURCE_NOT_FOUND", "scope", 404)


def test_import_receipt_cannot_reveal_source_quotes_after_permission_revocation():
    response = {"source_refs": [{"quote": "SYNTHETIC_PRIVATE_SOURCE_FRAGMENT"}]}
    with pytest.raises(FarmError):
        authorize_command_receipt(Tx(), "alert-rule-import-candidate-save:x", response)
    assert (
        authorize_command_receipt(
            Tx({"iot.alert_imports.read"}), "alert-rule-import-candidate-save:x", response
        )
        is None
    )


def test_import_draft_receipt_keeps_both_function_and_old_scope_checks():
    unit = str(uuid4())
    value = {"draft_definition": {"unit_ids": [unit]}}
    route = "alert-rule-import-create-draft:x"
    for tx in (
        Tx({"iot.alert_imports.read"}, [unit]),
        Tx({"iot.alert_imports.read", "iot.alert_rules.edit"}),
    ):
        with pytest.raises(FarmError):
            authorize_command_receipt(tx, route, value)
    assert authorize_command_receipt(
        Tx({"iot.alert_imports.edit", "iot.alert_rules.edit"}, [unit]), route, value
    )


def test_general_rule_receipt_uses_current_permission_and_cached_historical_scope():
    unit = str(uuid4())
    response = {"draft_definition": {"unit_ids": [unit]}}
    for tx in (Tx(), Tx({"iot.alert_rules.edit"})):
        with pytest.raises(FarmError):
            authorize_command_receipt(tx, "alert-rule-save:x", response)


def test_simulation_receipt_cannot_bypass_revoked_function_or_historical_pond_scope():
    unit, old_unit = str(uuid4()), str(uuid4())
    response = {"unit_ids": [unit], "definition": {"unit_ids": [unit, old_unit]}}
    for tx in (Tx(), Tx({"iot.alert_simulations.run"}, [unit])):
        with pytest.raises(FarmError):
            authorize_command_receipt(tx, "alert-simulation-create", response)
    authorize_command_receipt(
        Tx({"iot.alert_simulations.read"}, [unit, old_unit]), "alert-simulation-create", response
    )
