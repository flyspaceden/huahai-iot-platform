"""停用成员清理权限时的拒绝说明：与公司超级管理员守卫用同一说法，不出现“最高负责人”。"""

import pytest

from huahai_iot_farm import member_lifecycle
from huahai_iot_farm.repository import FarmError


class _Tx:
    org = "org"

    def __init__(self, error):
        self.error = error

    def one(self, sql, params=None):
        return {"error": self.error}


def test_reset_access_last_owner_uses_super_admin_wording():
    member = {"membership_id": "m", "version": 1}
    with pytest.raises(FarmError) as raised:
        member_lifecycle.reset_access(_Tx("LAST_COMPANY_PERMISSION_OWNER"), member, "cmd")
    error = raised.value
    assert error.status == 409
    assert error.code == "LAST_COMPANY_PERMISSION_OWNER"
    assert error.message == "公司至少要保留一位超级管理员，请先添加另一位超级管理员再操作"
    assert "最高负责人" not in error.message
