"""公开申请写权限来自最高负责人身份，读取仍为独立动作。"""

from uuid import uuid4

import pytest

from huahai_iot_farm.permission_items import ROLE_DEFAULT_ITEMS
from huahai_iot_farm.permissions import OWNER_ONLY, PERMISSION_CATALOG
from huahai_iot_farm.repository import Tx


@pytest.mark.parametrize("highest", [False, True])
@pytest.mark.parametrize("read_allowed", [False, True])
def test_directory_update_cannot_be_delegated_or_denied_as_an_ordinary_action(highest, read_allowed):
    tx = object.__new__(Tx)
    tx.org = uuid4()
    member = {"membership_id": uuid4(), "role_code": "COMPANY_ADMIN"}
    tx.membership = lambda: member
    tx.is_company_permission_owner = lambda: highest
    tx._role_default_items = dict(ROLE_DEFAULT_ITEMS)  # 职责默认（事务缓存），假事务不查库
    tx._company_is_koi = False  # 公司类型（事务缓存），假事务不查库
    tx.all = lambda *_args: [
        {"permission_code": "company.directory.update", "allowed": not highest},
        {"permission_code": "company.directory.read", "allowed": read_allowed},
    ]
    effective = tx.permissions()
    assert ("company.directory.update" in effective) is highest
    assert ("company.directory.read" in effective) is (highest or read_allowed)
    assert "company.directory.update" in OWNER_ONLY
    assert (
        next(row for row in PERMISSION_CATALOG if row["code"] == "company.directory.update")["delegable"]
        is False
    )
