"""真实公司成员查询；身份依数据库关联，游标绑定公司、筛选和当前授权。"""

from . import task_scopes
from .permissions import OWNER_ONLY, PERMISSION_CODES, baseline
from .repository import fail, items


SORTS = {
    "joined_at": ("joined_at", "timestamptz", False),
    "-joined_at": ("joined_at", "timestamptz", True),
    "name": ("sort_name", "text", False),
    "-name": ("sort_name", "text", True),
}


def projection(tx):
    return f"""SELECT m.*,u.version AS profile_version,u.status AS business_user_status,o.status AS organization_status,
    farm.current_company_member_is_permission_owner(m.membership_id) AS is_company_permission_owner,
    coalesce(nullif(nullif(btrim(u.display_name),''),'新用户'),j.applicant_name,u.display_name) AS display_name,
    lower(coalesce(nullif(nullif(btrim(u.display_name),''),'新用户'),j.applicant_name,u.display_name,'')) AS sort_name,
    j.applicant_name,j.contact_phone,j.note,u.linked_admin_user_id AS admin_user_id,
    CASE WHEN u.linked_admin_user_id IS NOT NULL THEN 'IAM_SEPARATE' ELSE 'APP_SEPARATE' END AS identity_kind,
    coalesce((SELECT jsonb_agg(jsonb_build_object('permission_code',p.permission_code,'allowed',p.allowed))
      FROM farm.member_permission_overrides p WHERE p.organization_id=m.organization_id
      AND p.membership_id=m.membership_id),'[]'::jsonb) AS permission_grants,
    (SELECT count(*) FROM farm.member_scopes s WHERE s.organization_id=m.organization_id
      AND s.membership_id=m.membership_id AND s.valid_from<=now()
      AND (s.valid_until IS NULL OR s.valid_until>now())) AS active_scope_count
    FROM farm.company_memberships m JOIN farm.business_users u USING(user_id) JOIN iot.organizations o ON o.organization_id=m.organization_id
    LEFT JOIN LATERAL (SELECT q.applicant_name,q.contact_phone,q.note FROM farm.company_join_requests q
      WHERE q.organization_id=m.organization_id AND q.user_id=m.user_id AND q.status='APPROVED'
      ORDER BY q.decided_at DESC,q.created_at DESC,q.request_id DESC LIMIT 1) j ON true
    WHERE m.organization_id=%s AND ({task_scopes.human_member_sql(tx)})"""


def summarize(row):
    allowed = baseline(row['role_code'])
    for grant in row.pop('permission_grants', []):
        if grant['permission_code'] in OWNER_ONLY:
            continue
        if grant['allowed']:
            allowed.add(grant['permission_code'])
        else:
            allowed.discard(grant['permission_code'])
    owner = row['is_company_permission_owner']
    if owner:
        allowed.update(PERMISSION_CODES)
    else:
        allowed.difference_update(OWNER_ONLY | {'reports.read', 'lab.read'})
    organization_active = row.get('organization_status', 'ACTIVE') == 'ACTIVE'
    active = organization_active and row['status'] == 'ACTIVE' and row['business_user_status'] == 'ACTIVE'
    if not active:
        allowed.clear()
    count = row.pop('active_scope_count', 0)
    row['farm_access_summary'] = {
        'state': 'ACTIVE' if active else 'INACTIVE',
        'inactive_reason': None if active else 'COMPANY_INACTIVE' if not organization_active else 'USER_INACTIVE' if row['business_user_status'] != 'ACTIVE' else 'MEMBER_INACTIVE',
        'effective_permissions': sorted(allowed),
        'scope': 'ALL_COMPANY' if active and (owner or row['scope_mode'] == 'ALL_COMPANY')
        else 'SCOPED' if active and count else 'UNCONFIGURED',
        'active_scope_count': count,
        # IAM登录资格由另一认证域验证，业务成员关系不能推定后台/大屏可用。
        'iam_access': 'SEPARATE_VERIFICATION_REQUIRED',
    }
    row.pop('sort_name', None)
    return row


def get(tx, membership_id):
    tx.require('members.read')
    tx.admin()
    row = tx.one(projection(tx) + ' AND m.membership_id=%s', (tx.org, membership_id))
    if not row:
        fail()
    return summarize(row)


def list_members(tx, *, q=None, status=None, role_code=None, identity_kind=None, station_id=None, unit_id=None, sort='joined_at'):
    tx.require('members.read')
    tx.admin()
    query, params = projection(tx), [tx.org]
    for key, value, allowed in [
        ('status', status, {'ACTIVE','SUSPENDED','LEFT'}),
        ('role_code', role_code, {'FARMER','MANAGER','PHOTO_MANAGER','COMPANY_ADMIN'}),
        ('identity_kind', identity_kind, {'APP_SEPARATE','IAM_SEPARATE'}),
    ]:
        if value is not None and value not in allowed:
            fail('VALIDATION_FAILED', '成员筛选值无效', 422)
    if sort not in SORTS:
        fail('VALIDATION_FAILED', '成员排序值无效', 422)
    if q:
        if len(q) > 200:
            fail('VALIDATION_FAILED', '搜索内容最多200字', 422)
        query += " AND strpos(lower(concat_ws(' ',u.display_name,j.applicant_name,j.contact_phone,m.user_id::text,u.linked_admin_user_id::text)),lower(%s))>0"
        params.append(q.strip())
    for key, value in [('status',status),('role_code',role_code)]:
        if value:
            query += f' AND m.{key}=%s'
            params.append(value)
    if identity_kind:
        query += ' AND u.linked_admin_user_id IS ' + ('NOT NULL' if identity_kind == 'IAM_SEPARATE' else 'NULL')
    for kind, identity in [('station',station_id),('unit',unit_id)]:
        if identity is not None:
            # 全公司成员匹配本公司真实资源，不能用其他公司ID探测人员。
            table = 'iot.stations' if kind == 'station' else 'farm.production_units'
            query += f""" AND EXISTS(SELECT 1 FROM {table} r WHERE r.organization_id=m.organization_id AND r.{kind}_id=%s
              AND (m.scope_mode='ALL_COMPANY' OR farm.current_company_member_is_permission_owner(m.membership_id)
              OR EXISTS(SELECT 1 FROM farm.member_scopes s WHERE s.organization_id=m.organization_id
                AND s.membership_id=m.membership_id AND s.valid_from<=now()
                AND (s.valid_until IS NULL OR s.valid_until>now()) AND (s.station_id=r.station_id"""
            if kind == 'station':
                query += " OR EXISTS(SELECT 1 FROM farm.production_units pu WHERE pu.organization_id=m.organization_id AND pu.station_id=r.station_id AND pu.unit_id=s.unit_id) OR EXISTS(SELECT 1 FROM farm.management_groups g WHERE g.organization_id=m.organization_id AND g.station_id=r.station_id AND g.group_id=s.group_id) OR EXISTS(SELECT 1 FROM farm.warehouses w WHERE w.organization_id=m.organization_id AND w.station_id=r.station_id AND w.warehouse_id=s.warehouse_id)"
            else:
                query += ' OR s.group_id=r.group_id OR s.unit_id=r.unit_id'
            query += '))))'
            params.append(identity)
    column, cast, descending = SORTS[sort]
    direction = 'DESC' if descending else 'ASC'
    if getattr(tx, 'pagination', None) is None:
        return items([summarize(row) for row in tx.all(query + f' ORDER BY {column} {direction},m.membership_id {direction}', params)])
    key, limit, binding, after = tx.pagination_state(query, params)
    values = after.get('values') if after else None
    where, bindings = '', list(params)
    if after:
        if not isinstance(values, list) or len(values) != 2:
            fail('CURSOR_INVALID', '游标格式已变化，请刷新', 409)
        where = f" WHERE (q.{column},q.membership_id){'<' if descending else '>'}(%s::{cast},%s::uuid)"
        bindings.extend(values)
    rows = tx.all('SELECT * FROM (' + query + ') q' + where + f' ORDER BY q.{column} {direction},q.membership_id {direction} LIMIT %s', [*bindings, limit+1])
    page = tx.finish_page(rows, [(column,cast),('membership_id','uuid')], key, limit, binding)
    result = items(page)
    result['items'] = [summarize(row) for row in result['items']]
    return result
