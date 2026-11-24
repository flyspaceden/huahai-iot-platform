"""最高实际管理范围内跨公司查人/申请；不拉全公司列表，不混合同人不同membership授权。"""
from datetime import datetime
from uuid import UUID
from . import member_directory
from .permission_items import ROLE_CODES
from .repository import fail,items


def authorize(tx,organization_id):
    if not tx.one('SELECT farm.managed_join_request_authorized() AS allowed')['allowed']:
        fail('SCOPE_FORBIDDEN','仅平台管理员或公司最高负责人可查询管理范围内人员与申请',403)
    organizations=getattr(tx,'iam_organizations',None)
    if organization_id and ((organizations is not None and str(organization_id) not in {str(value) for value in organizations}) or not tx.one('SELECT farm.business_user_is_company_permission_owner(%s,%s) AS allowed',(tx.actor,organization_id))['allowed']):
        fail('SCOPE_FORBIDDEN','当前身份不能管理该公司',403)
    return organizations


def after_values(after,kind):
    if not after:return [None,None]
    try:
        values=after['values']
        if not isinstance(values,list) or len(values)!=2:raise ValueError()
        value,identity=values
        if not isinstance(value,str) or len(value)>2000:raise ValueError()
        if kind=='timestamptz' and datetime.fromisoformat(value).tzinfo is None:raise ValueError()
        return [value,str(UUID(identity))]
    except (KeyError,ValueError,TypeError):fail('CURSOR_INVALID','目录游标无效，请从首页重新查询',409)


def join_requests(tx,status='PENDING',q=None,organization_id=None,sort='-created_at'):
    organizations=authorize(tx,organization_id)
    if status not in {'PENDING','PROCESSED'} or sort not in {'created_at','-created_at'} or q and len(q)>200:
        fail('VALIDATION_FAILED','申请筛选或排序值无效',422)
    q=q.strip() or None if q else None
    direction='DESC' if sort.startswith('-') else 'ASC'
    query='SELECT * FROM farm.query_managed_join_requests(%s::uuid[],%s::uuid,%s::text,%s::text,%s::text,%s::timestamptz,%s::uuid,%s::integer) ORDER BY created_at '+direction+',request_id '+direction+' LIMIT %s'
    params=[organizations,organization_id,status,q,sort]
    key,limit,binding,after=tx.pagination_state(query,params)
    rows=tx.all(query,[*params,*after_values(after,'timestamptz'),limit+1,limit+1])
    return {**items(tx.finish_page(rows,[('created_at','timestamptz'),('request_id','uuid')],key,limit,binding)), 'actor_id':tx.actor}


def members(tx,q=None,status=None,role_code=None,identity_kind=None,organization_id=None,sort='name'):
    organizations=authorize(tx,organization_id)
    if sort not in {'name','-name','joined_at','-joined_at'} or q and len(q)>200 or status is not None and status not in {'ACTIVE','SUSPENDED','LEFT'} or role_code is not None and role_code not in {*ROLE_CODES,'PHOTO_MANAGER'} or identity_kind is not None and identity_kind not in {'APP_SEPARATE','IAM_SEPARATE'}:
        fail('VALIDATION_FAILED','成员筛选或排序值无效',422)
    q=q.strip() or None if q else None
    direction='DESC' if sort.startswith('-') else 'ASC';kind='text' if 'name' in sort else 'timestamptz'
    query='SELECT value FROM farm.query_managed_members(%s::uuid[],%s::uuid,%s::text,%s::text,%s::text,%s::text,%s::text,%s::text,%s::uuid,%s::integer) AS value ORDER BY (value->>\'directory_sort_value\')::'+kind+' '+direction+',(value->>\'membership_id\')::uuid '+direction+' LIMIT %s'
    params=[organizations,organization_id,q,status,role_code,identity_kind,sort]
    key,limit,binding,after=tx.pagination_state(query,params)
    rows=[row['value'] for row in tx.all(query,[*params,*after_values(after,kind),limit+1,limit+1])]
    page=items(tx.finish_page(rows,[('directory_sort_value',kind),('membership_id','uuid')],key,limit,binding))
    for row in page['items']:
        row.pop('directory_sort_value',None);member_directory.summarize(tx,row)
    return {**page,'actor_id':tx.actor}
