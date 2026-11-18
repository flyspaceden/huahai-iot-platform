"""公司管理/全局账号目录的有界只读查询；旧目录调用保持原合同。"""
import base64
import json
from datetime import datetime
from uuid import UUID

from .metadata_repository import MetadataRepositoryError
from .models import SystemRole,UserStatus


def invalid(code='VALIDATION_FAILED',message='目录筛选或排序值无效',status=422):
    raise MetadataRepositoryError(status,code,message)


def query(repo,actor,kind,*,q=None,status=None,role_code=None,organization_id=None,sort='name',limit=50,cursor=None):
    identity='organization_id' if kind=='companies' else 'user_id'
    if kind not in {'companies','users'} or sort not in {'name','-name','created_at','-created_at',identity,'-'+identity}:
        invalid()
    statuses={'ACTIVE','INACTIVE'} if kind=='companies' else {value.value for value in UserStatus}
    q=q.strip() if q else None
    if (q and len(q)>200) or (status is not None and status not in statuses) or (role_code is not None and role_code not in {value.value for value in SystemRole}) or not isinstance(limit,int) or isinstance(limit,bool) or not 1<=limit<=200:
        invalid()
    if organization_id:
        try:organization_id=str(UUID(organization_id))
        except ValueError:invalid()
    filters={'kind':kind,'q':q,'status':status,'role_code':role_code,'organization_id':organization_id,'sort':sort}
    after_value,after_id=None,None
    if cursor:
        try:
            value=json.loads(base64.urlsafe_b64decode(cursor+'='*(-len(cursor)%4)))
            if value['actor_id']!=actor.user_id or value['actor_version']!=actor.version or value['filters']!=filters:raise ValueError()
            after_value,after_id=value['after_value'],str(UUID(value['after_id']))
            if not isinstance(after_value,str) or len(after_value)>2000:raise ValueError()
            if sort in {identity,'-'+identity}:after_value=str(UUID(after_value))
            if sort in {'created_at','-created_at'} and datetime.fromisoformat(after_value).tzinfo is None:raise ValueError()
        except (ValueError,KeyError,TypeError,json.JSONDecodeError):invalid('CURSOR_INVALID','目录游标已失效，请从首页重新查询',409)
    if not hasattr(repo,'_protected_rpc'):invalid('QUERY_CONTRACT_REQUIRED','目录查询需要连接受保护数据库',503)
    if kind=='companies':
        rows=repo._protected_rpc('organization.read','SELECT admin_rpc.query_company_management(%s,%s,%s,%s,%s,%s)',(q,status,sort,after_value,after_id,limit+1))
    else:
        rows=repo._protected_rpc('iam.user.read','SELECT admin_rpc.query_admin_users(%s,%s,%s,%s,%s,%s,%s,%s)',(q,status,role_code,organization_id,sort,after_value,after_id,limit+1),organization_id=organization_id)
    more=len(rows)>limit;selected=rows[:limit];next_cursor=None
    if more:
        last=selected[-1]
        value={'actor_id':actor.user_id,'actor_version':actor.version,'filters':filters,'after_value':last['directory_sort_value'],'after_id':last[identity]}
        next_cursor=base64.urlsafe_b64encode(json.dumps(value,separators=(',',':')).encode()).decode().rstrip('=')
    for row in selected:row.pop('directory_sort_value',None)
    return {'items':selected,'has_more':more,'next_cursor':next_cursor}
