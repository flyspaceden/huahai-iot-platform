"""按原操作者/路径/编号核对已持久化申请；不接受新payload，不改写幂等hash。"""
from copy import deepcopy
from .metadata_repository import MetadataRepositoryError

KINDS={'role-grant':('iam.role.assign','roles','admin_user'),'access-maintenance':('iam.access.maintain','access-changes','admin_user_access')}


def read(repo,actor_id,target,kind,key_hash,at):
    if kind not in KINDS:
        raise MetadataRepositoryError(422,'REQUEST_INVALID','原操作类别无效。')
    if hasattr(repo,'_protected_rpc'):
        value=repo._protected_rpc('iam.role.assign','SELECT admin_rpc.read_user_command_result(%s,%s,%s)',(target,kind,key_hash))
    else:
        with repo._lock:
            actor=repo._require_actor(actor_id,at);user=repo._users.get(target)
            if not user or not actor.mfa_enabled or not repo._can_manage(actor,user):
                raise MetadataRepositoryError(403,'SCOPE_FORBIDDEN','当前身份不能读取该账号的原申请。')
            action,suffix,object_type=KINDS[kind]
            stored=repo._idempotency.get((actor_id,f'{action}|/api/iot/admin/v1/users/{target}/{suffix}',key_hash))
            value=None
            if stored:
                _,original=stored
                if original.action!=action or original.object_type!=object_type or original.object_id!=target or original.created_by!=actor_id:
                    raise MetadataRepositoryError(409,'CHANGE_REQUEST_BINDING_INVALID','原操作与目标账号不匹配。')
                from .phase2 import _change_request_json
                current=repo._change_requests.get(original.request_id)
                if current and (current.action!=action or current.object_type!=object_type or current.object_id!=target or current.created_by!=actor_id):
                    raise MetadataRepositoryError(409,'CHANGE_REQUEST_BINDING_INVALID','当前申请与原操作绑定不一致。')
                value={'is_lookup':True,'result_state':'SUCCEEDED','kind':kind,'target_user_id':target,
                       'original_request':_change_request_json(deepcopy(original)),'current_request':_change_request_json(deepcopy(current)) if current else None,
                       'request_id':original.request_id,'request_ref':'/api/iot/admin/v1/change-requests/'+original.request_id}
    if value is None:
        raise MetadataRepositoryError(404,'RESOURCE_NOT_FOUND','未找到该操作者和编号对应的原结果；这不代表原请求一定未提交。')
    return value
