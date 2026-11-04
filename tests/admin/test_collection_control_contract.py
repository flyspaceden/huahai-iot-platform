"""只用假连接验证启动门；此文件没有真实DSN或连接。"""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from huahai_iot_admin.postgres_phase4 import _EXPECTED_PHASE4_CHECKSUM, PostgresPhase4Mixin


def contract():
    return {
        "phase4_status": "APPLIED",
        "phase4_checksum": _EXPECTED_PHASE4_CHECKSUM,
        "phase4": True,
        "force_rls_table_count": 9,
        "login_direct_table_access": False,
        "public_phase4_execute": False,
        "security_definer_search_path_fixed": True,
        "dispatch_rpc_present": False,
        "receipt_rpc_present": False,
        "emergency_rpc_present": False,
        "gateway_credential_revalidation": True,
        "credential_helper_public_execute": False,
        "credential_helper_login_execute": False,
        "credential_generated_fields": True,
        "keyset_pagination": True,
        "maximum_page_size": 200,
        "unbounded_phase4_list_rpc_present": False,
    }


class Base:
    def validate_contract(self):
        return {}


class Adapter(PostgresPhase4Mixin, Base):
    def __init__(self, flags):
        self.flags = flags

    def _connect(self):
        def execute(sql):
            result = (contract(),) if "phase4_contract_status" in sql else self.flags
            return SimpleNamespace(fetchone=lambda: result)

        return nullcontext(SimpleNamespace(execute=execute))


@pytest.mark.parametrize(
    "flags", [(True, False, True, True), (True, True, False, True), (True, True, True, False)]
)
def test_managed_schema_without_any_one_real_sql_fence_is_rejected(flags):
    with pytest.raises(RuntimeError, match="COLLECTION_CONTROL_SCHEMA_NOT_READY"):
        Adapter(flags).validate_contract()


def test_complete_sql_fences_keep_original_no_dispatch_contract():
    result = Adapter((True, True, True, True)).validate_contract()
    assert result["collection_control_fence"] is True
    assert result["dispatch_rpc_present"] is False and result["receipt_rpc_present"] is False


def test_legacy_database_without_relocation_table_does_not_claim_new_fence():
    assert Adapter((False, False, False, False)).validate_contract()["collection_control_fence"] is False
