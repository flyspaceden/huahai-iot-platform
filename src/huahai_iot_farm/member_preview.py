"""纯读取拟配置结果；使用保存同一范围计划与权限投影，不创建预览或命令记录。"""
from typing import Literal
from uuid import UUID

from pydantic import Field,model_validator

from . import member_access,member_directory,models as m
from .permissions import OWNER_ONLY
from .repository import fail


class Preview(m.Input):
    join_request_id: UUID | None = None
    membership_id: UUID | None = None
    expected_version: int | None = Field(default=None,strict=True,ge=1)
    role_code: Literal['FARMER','MANAGER','PHOTO_MANAGER','COMPANY_ADMIN'] | None = None
    scope_mode: Literal['SCOPED','ALL_COMPANY'] | None = None
    scopes: list[m.Scope] | None = Field(default=None,max_length=200)
    grants: list[m.PermissionGrant] | None = Field(default=None,max_length=100)

    @model_validator(mode='after')
    def valid_proposal(self):
        if (self.membership_id is None)!=(self.expected_version is None):
            raise ValueError('已有成员预览须同时提供成员编号和当前版本')
        fields={'role_code','scope_mode','scopes','grants'} & self.model_fields_set
        if any(getattr(self,key) is None for key in fields):
            raise ValueError('拟修改配置不能为null；清空清单请使用空数组')
        if self.grants is not None and len({g.permission_code for g in self.grants})!=len(self.grants):
            raise ValueError('功能权限不可重复')
        return self


def read(tx,body):
    tx.require('members.permission_manage')
    if not tx.is_company_permission_owner():
        fail('SCOPE_FORBIDDEN','仅公司最高负责人可预览本公司成员配置',403)
    organization=tx.one('SELECT status FROM iot.organizations WHERE organization_id=%s',(tx.org,))
    if not organization:
        fail('RESOURCE_NOT_FOUND','公司不存在或当前不可读取',404)
    prior=None
    applicant_status='ACTIVE'
    if body.membership_id:
        prior=tx.one('''SELECT m.*,u.status AS business_user_status FROM farm.company_memberships m
          JOIN farm.business_users u USING(user_id) WHERE m.organization_id=%s AND m.membership_id=%s''',(tx.org,body.membership_id))
        if not prior or prior['version']!=body.expected_version:
            fail('VERSION_CONFLICT','成员预设已有新版本，请重新读取后预览',409)
    if body.join_request_id:
        tx.require('members.join_review')
        request=tx.one("SELECT * FROM farm.current_company_join_request_applicant(%s)",(body.join_request_id,))
        if not request:
            fail('VERSION_CONFLICT','申请已处理或不在当前公司，请重新读取后预览',409)
        applicant_status=request['business_user_status']
        if prior and prior['user_id']!=request['user_id']:
            fail('RESOURCE_NOT_FOUND','申请人与成员配置不匹配',404)
        existing=prior or tx.one('SELECT * FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s',(tx.org,request['user_id']))
        if existing and (prior is None or existing['status']=='ACTIVE'):
            fail('VERSION_CONFLICT','申请人已有成员配置，请重新读取成员版本后核对',409)
    legacy=bool(prior and prior['status']!='ACTIVE' and prior['access_reset_at'] is None)
    role=body.role_code or ('FARMER' if not prior or legacy else prior['role_code'])
    mode=body.scope_mode or ('SCOPED' if not prior or legacy else prior['scope_mode'])
    grants=[grant.model_dump() for grant in body.grants] if body.grants is not None else ([] if not prior or legacy else tx.all(
        'SELECT permission_code,allowed FROM farm.member_permission_overrides WHERE organization_id=%s AND membership_id=%s',(tx.org,body.membership_id)))
    if body.grants is not None and any(grant.permission_code in OWNER_ONLY for grant in body.grants):
        fail('VALIDATION_FAILED','最高管理资格不能通过普通功能授权转授',422)
    # legacy停用的旧范围会由保存先清除；预览不把它算成后补预设。
    if body.scopes is not None:
        current,keep,new=member_access.plan_scopes(tx,None if legacy else body.membership_id,body.scopes)
        scopes=[row for row in current if row['scope_id'] in keep]+new
    elif prior and not legacy:
        scopes=tx.all('''SELECT * FROM farm.member_scopes WHERE organization_id=%s AND membership_id=%s
          AND (valid_until IS NULL OR valid_until>now()) AND (valid_until IS NULL OR valid_until>valid_from)''',(tx.org,body.membership_id))
    else:
        scopes=[]
    now=tx.one('SELECT now() AS at')['at']
    active=[row for row in scopes if (row.get('valid_from') or now)<=now and (row.get('valid_until') is None or row['valid_until']>now)]
    owner=bool(prior and tx.one('SELECT farm.current_company_member_is_permission_owner(%s) AS allowed',(body.membership_id,))['allowed'])
    summary=member_directory.summarize({'role_code':role,'scope_mode':mode,'status':prior['status'] if prior and not body.join_request_id else 'ACTIVE',
        'business_user_status':prior['business_user_status'] if prior else applicant_status,'organization_status':organization['status'],'is_company_permission_owner':owner,
        'permission_grants':grants,'active_scope_count':len(active)})['farm_access_summary']
    scope_fields=('station_id','group_id','unit_id','warehouse_id','valid_from','valid_until')
    return {'is_preview':True,'join_request_id':body.join_request_id,'membership_id':body.membership_id,'expected_version':body.expected_version,
        'organization_status':organization['status'],'role_code':role,'scope_mode':mode,'effective_permissions':summary['effective_permissions'],
        'farm_access_summary':summary,'iam_access':'SEPARATE_VERIFICATION_REQUIRED',
        'scope_summary':{'mode':summary['scope'],'active_scope_count':len(active),
                         'active_scopes':[{key:row[key] for key in scope_fields if row.get(key) is not None} for row in active]}}
