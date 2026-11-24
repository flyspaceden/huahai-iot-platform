"""已有成员一次保存；原成员/授权校验在同一个版本化事务内执行。"""

from typing import Literal

from pydantic import Field, model_validator

from . import join_requests, member_lifecycle, models as m


class Configuration(m.Command):
    expected_version: int = Field(strict=True, ge=1)
    role_code: m.RoleCode | None = None
    scope_mode: Literal['SCOPED','ALL_COMPANY'] | None = None
    scopes: list[m.Scope] | None = Field(default=None,max_length=200)
    grants: list[m.PermissionGrant] | None = Field(default=None,max_length=m.MAX_PERMISSION_GRANTS)
    reason: str | None = Field(default=None,max_length=2000)

    @model_validator(mode='after')
    def configuration(self):
        fields={'role_code','scope_mode','scopes','grants'} & self.model_fields_set
        if not fields or any(getattr(self,key) is None for key in fields):
            raise ValueError('请提供本次明确修改的配置，清空清单使用空数组')
        if (self.grants is not None or self.scope_mode=='ALL_COMPANY') and not self.reason:
            raise ValueError('特殊功能授权或全公司范围请填写处理理由')
        if self.grants is not None and len({g.permission_code for g in self.grants})!=len(self.grants):
            raise ValueError('功能权限不可重复')
        return self


def replace(tx,membership_id,body):
    tx.require('members.update')
    tx.admin()

    def apply():
        # 同一次保存里随后整体替换范围行：改成“只看大屏”时范围行由 replace_scopes 查，不按旧范围行拒绝
        tx.__dict__['_scopes_follow'] = body.scopes is not None
        # 首个版本CAS与旧停用预设清理仍交由原生命周期实现，后续读取同一事务的新版本。
        member_lifecycle.patch(tx,membership_id,m.MemberPatch(
            client_command_id=body.client_command_id,expected_version=body.expected_version,role_code=body.role_code,
        ))
        result = join_requests.configure_approved(tx,membership_id,body)
        return {**result, 'configuration_reason': body.reason}

    return tx.command(f'member-configuration:{membership_id}',body,apply)
