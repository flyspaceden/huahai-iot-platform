"""公司最高任命独立于业务职责；微信保持原身份，任免仍走后台强认证。"""

from typing import Literal
from psycopg.errors import RaiseException
from pydantic import Field, field_validator

from . import models as m
from .repository import fail


class OwnerSet(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    expected_member_version: int = Field(strict=True, ge=1)
    state: Literal["ACTIVE", "REVOKED"]
    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("reason")
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError("请填写任免原因")
        return value.strip()


ERRORS = {
    "PLATFORM_ADMIN_REQUIRED": (403, "仅已完成安全验证的平台管理员可代改用户全局资料"),
    "SCOPE_FORBIDDEN": (403, "当前身份不能管理该公司的最高资格"),
    "RESOURCE_NOT_FOUND": (404, "成员不存在或不在当前公司"),
    "COMPANY_OWNER_ADMIN_AUTH_REQUIRED": (403, "任免公司总管理员须使用已完成安全验证的后台管理员身份"),
    "LAST_COMPANY_PERMISSION_OWNER": (409, "请先指定接任总管理员，再撤销或停用最后一位总管理员"),
    "VERSION_CONFLICT": (409, "成员或总管理员资格已有新版本，请重新读取"),
    "VALIDATION_FAILED": (422, "公司总管理员任免字段不符合要求"),
}


def rpc(tx, query, params):
    try:
        return tx.one(query, params)
    except RaiseException as error:
        code = str(error).split("HUAI_REASON:", 1)[-1].split(":", 1)[0].splitlines()[0]
        if code not in ERRORS:
            raise
        status, message = ERRORS[code]
        fail(code, message, status)


def details(tx, membership_id):
    tx.require("members.permission_manage")
    return rpc(tx, "SELECT farm.company_owner_details(%s,%s) AS value", (
        membership_id, getattr(tx, "member_admin_session_id", None),
    ))["value"]


def replace(tx, membership_id, body):
    tx.require("members.permission_manage")

    def apply():
        return rpc(tx, "SELECT farm.set_company_owner(%s,%s,%s,%s,%s,%s,%s) AS value", (
            membership_id, body.expected_version, body.expected_member_version, body.state, body.reason,
            body.client_command_id, getattr(tx, "member_admin_session_id", None),
        ))["value"]

    # 失权后即使命令已成功，也不能读回旧任命结果。
    if not details(tx, membership_id)["can_manage_appointment"]:
        fail("COMPANY_OWNER_ADMIN_AUTH_REQUIRED", ERRORS["COMPANY_OWNER_ADMIN_AUTH_REQUIRED"][1], 403)
    return tx.command(f"company-owner:{membership_id}", body, apply)


def revoke_stopping(tx, membership_id, command_id):
    rpc(tx, "SELECT farm.revoke_stopping_company_owner(%s,%s) AS value", (membership_id, command_id))


class AdminProfilePatch(m.Command):
    expected_profile_version: int = Field(strict=True, ge=1)
    display_name: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("display_name", "reason")
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError("请完整填写姓名与修改原因")
        return value.strip()


def replace_profile(tx, membership_id, body):
    tx.require("members.update")
    if not getattr(tx, "platform_super_admin", False) or not getattr(tx, "member_admin_session_id", None):
        fail("PLATFORM_ADMIN_REQUIRED", ERRORS["PLATFORM_ADMIN_REQUIRED"][1], 403)

    if not details(tx, membership_id)["can_manage_profile"]:
        fail("PLATFORM_ADMIN_REQUIRED", ERRORS["PLATFORM_ADMIN_REQUIRED"][1], 403)

    def apply():
        return rpc(tx, "SELECT farm.admin_replace_member_profile(%s,%s,%s,%s,%s,%s) AS value", (
            membership_id, body.expected_profile_version, body.display_name, body.reason,
            body.client_command_id, tx.member_admin_session_id,
        ))["value"]

    return tx.command(f"admin-member-profile:{membership_id}", body, apply)
