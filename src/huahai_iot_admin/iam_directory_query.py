"""公司后台账号查询；新RPC负责筛选/排序/行数下推，旧列表合同保持。"""

import base64
import json
from datetime import datetime
from uuid import UUID

from .function_permissions import PostgresFunctionPermissionStore, _failure
from .models import SystemRole, UserStatus

SORTS = {'name','-name','created_at','-created_at','user_id','-user_id'}


def query_users(service, actor_id, organization_id, *, limit=50, cursor=None, q=None, status=None, role_code=None, sort='name'):
    actor = service._manager(actor_id, organization_id)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
        _failure(422, 'VALIDATION_FAILED', '每页人数应为1到200。')
    q = q.strip() if q else None
    if (q and len(q)>200) or sort not in SORTS or (status is not None and status not in {v.value for v in UserStatus}) or (role_code is not None and role_code not in {v.value for v in SystemRole}):
        _failure(422, 'VALIDATION_FAILED', '人员筛选或排序值不合法。')
    filters = {'q':q,'status':status,'role_code':role_code,'sort':sort}
    after_value, after_user = None, None
    if cursor:
        try:
            state=json.loads(base64.urlsafe_b64decode(cursor+'='*(-len(cursor)%4)))
            if state['organization_id']!=organization_id or state['actor_id']!=actor_id or state['actor_version']!=actor.version or state['filters']!=filters:
                raise ValueError()
            after_value,after_user=state['after_value'],state['after_user_id']
            if not isinstance(after_value,str) or len(after_value)>2000:
                raise ValueError()
            after_user=str(UUID(after_user))
            if sort in {'user_id','-user_id'}:
                after_value=str(UUID(after_value))
            elif sort in {'created_at','-created_at'}:
                parsed=datetime.fromisoformat(after_value)
                if parsed.tzinfo is None:
                    raise ValueError()
        except (ValueError,KeyError,TypeError,json.JSONDecodeError):
            _failure(409,'CURSOR_INVALID','人员列表游标已失效，请从首页重新查询。')
    if not isinstance(service.store,PostgresFunctionPermissionStore):
        _failure(503,'QUERY_CONTRACT_REQUIRED','人员查询需连接支持新查询合同的数据库。')
    rows=service.store.repository._protected_rpc(
        'function.permissions.manage',
        'SELECT admin_rpc.query_function_users(%s,%s,%s,%s,%s,%s,%s,%s)',
        (organization_id,q,status,role_code,sort,after_value,after_user,limit+1),
        organization_id=organization_id,
    )
    more=len(rows)>limit
    selected=rows[:limit]
    items=[]
    for row in selected:
        projected=service._project(service._user(row['user_id']),row)
        projected.pop('directory_sort_value',None)
        items.append(projected)
    next_cursor=None
    if more:
        last=selected[-1]
        state={'organization_id':organization_id,'actor_id':actor_id,'actor_version':actor.version,
               'filters':filters,'after_value':last['directory_sort_value'],'after_user_id':last['user_id']}
        next_cursor=base64.urlsafe_b64encode(json.dumps(state,separators=(',',':')).encode()).decode().rstrip('=')
    return {'items':items,'has_more':more,'next_cursor':next_cursor}
