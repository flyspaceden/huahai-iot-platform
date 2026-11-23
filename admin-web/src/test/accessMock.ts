// 仅本机开发样张使用（access-local.html?mock=1）：
// 不连真实业务服务，用超长中文名称的假数据渲染“人员高级设置”和“后台登录账号”，供人工检查和 scripts/dev/layout_audit.js 版面审计。
// 不进入生产构建（本地入口本身不在构建入口里）。
import type { AdminSnapshot } from '../types'

const LONG_COMPANY = '阳江永兴水产养殖专业合作社（东区高位池与育苗车间联合运营公司）'
const LONG_STATION = '永兴基地东区高位养殖区（含三号育苗车间与循环水处理站）'
const LONG_NAME = '欧阳·买买提江·司马长风（东区夜班技术负责人）'
const iso = (minutesAgo: number) => new Date(Date.now() - minutesAgo * 60_000).toISOString()

const companies = [
  { organization_id: 'org-1', name: LONG_COMPANY },
  { organization_id: 'org-2', name: '河口试验站' },
]
const joinRow = (id: string, over: Record<string, unknown> = {}) => ({
  request_id: id + '-7f3c9a2e-41b8-4d6f-9e0a-2b5c8d1e6f40', organization_id: 'org-1', organization_name: LONG_COMPANY, user_id: 'user-' + id,
  applicant_name: LONG_NAME, contact_phone: '13800138000', created_at: iso(90), version: 1, status: 'PENDING', ...over,
})
const members = [
  { membership_id: 'm-1', organization_id: 'org-1', organization_name: LONG_COMPANY, display_name: LONG_NAME, role_code: 'MANAGER', status: 'ACTIVE', scope_mode: 'SCOPED', farm_access_summary: { state: 'ACTIVE', scope: 'SCOPED', active_scope_count: 12 }, version: 1 },
  { membership_id: 'm-2', organization_id: 'org-2', organization_name: '河口试验站', display_name: '王师傅', role_code: 'FARMER', status: 'SUSPENDED', is_company_permission_owner: true, version: 1 },
]
const functionUsers = [
  { user_id: 'u-1', display_name: LONG_NAME, login_name: 'ouyang.maimaitijiang.sima.changfeng.night-shift' },
  { user_id: 'u-2', display_name: '王师傅', login_name: 'wang' },
]
const owners = [
  { user_id: 'u-2', display_name: '王师傅', state: 'ACTIVE', version: 3 },
  { user_id: 'u-legacy-9c1f2e7a-5b3d-4e8f-a6c0-1d2b3e4f5a6b', display_name: '原负责人（已调往西区基地的超长显示名称）', state: 'ACTIVE', version: 12 },
]
const userDetail = (id: string, over: Record<string, unknown> = {}) => ({
  user_id: id, login_name: 'ouyang.maimaitijiang.sima.changfeng.night-shift', display_name: LONG_NAME, status: 'ACTIVE', version: 4,
  roles: ['STATION_OPERATOR', 'INSPECTOR', 'REVIEWER'], organization_scopes: ['org-1', 'org-2'], station_scopes: ['st-1', 'st-2'], ...over,
})
const users = [
  userDetail('u-1'),
  userDetail('u-2', { display_name: '王师傅', login_name: 'wang', status: 'LOCKED', roles: ['VIEWER'], organization_scopes: ['org-2'], station_scopes: ['st-2'] }),
  userDetail('u-3', { display_name: '平台管理员', login_name: 'admin', status: 'ACTIVE', roles: ['PLATFORM_SUPER_ADMIN'], organization_scopes: [], station_scopes: [] }),
  userDetail('u-4', { display_name: '新开户待启用账号', login_name: 'pending.user', status: 'PENDING', roles: [], organization_scopes: [], station_scopes: [] }),
]
const roles = ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR', 'INSPECTOR', 'REVIEWER', 'VIEWER', 'AUDITOR'].map(role_code => ({ role_code, name: role_code, status: 'ACTIVE', is_system: true }))

const managedCompanies = [
  { organization_id: 'org-1', name: LONG_COMPANY, status: 'ACTIVE', version: 3, credit_subject_ref: 'CR-91440300MA5F000X', source_type: 'ADMIN_MANAGED', management_summary: { permission_owners: [{ user_id: 'u-1', display_name: LONG_NAME, identity_kind: 'PHONE' }, { user_id: 'u-2', display_name: '王师傅', identity_kind: 'WECHAT' }], active_member_count: 128, station_count: 12, public_join_enabled: true } },
  { organization_id: 'org-2', name: '河口试验站', status: 'INACTIVE', version: 1, source_type: 'ADMIN_MANAGED', management_summary: { permission_owners: [], active_member_count: 0, station_count: 0, public_join_enabled: false } },
  { organization_id: 'org-3', name: '永兴镇水产服务中心', status: 'ACTIVE', version: 2, source_type: 'ADMIN_MANAGED', management_summary: { permission_owners: [], active_member_count: 3, station_count: 1, public_join_enabled: false } },
]

/** 运营总览样张：超长基地名、混合网关状态、待审批与需关注事项。 */
export const overviewSnapshot = {
  organizations: [{ id: 'org-1', name: LONG_COMPANY, status: 'ACTIVE', version: 3, source: 'ADMIN_MANAGED' }, { id: 'org-2', name: '河口试验站', status: 'INACTIVE', version: 1, source: 'ADMIN_MANAGED' }, { id: 'org-3', name: '永兴镇水产服务中心', status: 'ACTIVE', version: 2, source: 'ADMIN_MANAGED' }],
  stations: [{ id: 'st-1', code: 'YX-E-2026-HIGH-POND-CLUSTER-03', name: LONG_STATION, organization: LONG_COMPANY, organizationId: 'org-1', status: 'ACTIVE', source: 'DEVICE', freshness: '3 分钟前更新（最近一次上报 2026-11-18 09:42:17）', gatewayCount: 6, sensorCount: 48 }],
  gateways: [{ code: 'gw-1', status: '正常' }, { code: 'gw-2', status: '正常' }, { code: 'gw-3', status: '已隔离' }],
  sensors: [{ code: 's-1', name: '东区三号高位养殖塘溶解氧传感器（底层 1.5 米处）', status: '需关注', calibration: '标定已过期 41 天，读数可能偏高，请尽快安排现场复核' }],
  approvals: [{ id: 'cr-1', rawStatus: 'PENDING_REVIEW', type: '网关激活申请（东区高位养殖区新增 4G 采集网关）' }, { id: 'cr-2', rawStatus: 'PENDING_REVIEW', type: '传感器标定' }],
  advice: [{ id: 'adv-1' }],
  telemetry: [{ id: 't-1' }, { id: 't-2' }, { id: 't-3' }],
  moduleAvailability: { gateways: true, sensors: true, telemetry: true, approvals: true, advice: true },
  moduleReasons: {},
} as unknown as AdminSnapshot

export const accessSnapshot = {
  organizations: [{ id: 'org-1', name: LONG_COMPANY }, { id: 'org-2', name: '河口试验站' }],
  stations: [{ id: 'st-1', code: 'YX-E', name: LONG_STATION, organizationId: 'org-1' }, { id: 'st-2', code: 'HK', name: '河口试验站一号基地', organizationId: 'org-2' }],
  identityUsers: [],
} as unknown as AdminSnapshot

function adminRoute(method: string, path: string): unknown {
  const base = path.split('?')[0]
  if (base === '/auth/session/bootstrap') return { csrf_token: 'local-only' }
  if (base === '/me') return { user_id: 'u-admin', roles: ['PLATFORM_SUPER_ADMIN'], function_access: {} }
  if (base === '/function-permissions') return [
    { code: 'sensor:update', label: '修改传感器', group: 'sensor', delegable: true },
    { code: 'gateway:create', label: '新增网关', group: 'gateway', delegable: true },
  ]
  if (base === '/organizations') return path.includes('management_summary') ? { items: managedCompanies, has_more: true, next_cursor: 'next-page' } : companies
  if (/^\/organizations\/[^/]+\/function-users$/.test(base)) return { items: functionUsers, has_more: false, next_cursor: null }
  // 开通公司 / 超级管理员（版面审计：超长姓名、微信两种状态）
  if (base === '/organizations/open' && method === 'POST') return { organization_id: 'org-new', name: LONG_COMPANY, status: 'ACTIVE', version: 1, super_admin: { user_id: 'u-new', display_name: LONG_NAME, phone_masked: '+86138****0000', reused: false } }
  if (/^\/organizations\/[^/]+\/super-admins$/.test(base)) return method === 'POST'
    ? { user_id: 'u-sa-3', display_name: LONG_NAME, phone_masked: '+86136****2222', reused: false }
    : { items: [{ user_id: 'u-1', display_name: LONG_NAME, phone_masked: '+86138****0000', wechat_bound: true, status: 'ACTIVE' }, { user_id: 'u-2', display_name: '王师傅', phone_masked: '+86139****1111', wechat_bound: false, status: 'ACTIVE' }] }
  if (/^\/organizations\/[^/]+\/permission-owners$/.test(base)) return owners
  const fp = base.match(/^\/organizations\/([^/]+)\/users\/([^/]+)\/function-permissions$/)
  if (fp) return { user_id: decodeURIComponent(fp[2]), organization_id: decodeURIComponent(fp[1]), surface_mode: 'BACKEND_AND_SCREEN', version: 2, is_company_permission_owner: false, grants: [], effective_permissions: ['surface.backend.access', 'surface.screen.access'] }
  if (base === '/users') return { items: users, has_more: true, next_cursor: 'next-page' }
  const detail = base.match(/^\/users\/([^/]+)$/)
  if (detail) return users.find(user => user.user_id === decodeURIComponent(detail[1]))
  if (base === '/roles') return roles
  return method === 'GET' ? undefined : undefined
}
function farmRoute(path: string): unknown {
  const base = path.split('?')[0]
  if (base === '/me/managed-join-requests') return path.includes('status=PROCESSED')
    ? { items: [joinRow('a', { status: 'REJECTED' }), joinRow('b', { status: 'WITHDRAWN', organization_name: '河口试验站', applicant_name: null, contact_phone: null })], has_more: false, next_cursor: null }
    : { items: [joinRow('a'), joinRow('b', { organization_name: '河口试验站', applicant_name: '王师傅', contact_phone: null })], has_more: true, next_cursor: 'next' }
  if (base === '/me/managed-members') return { items: members, has_more: false, next_cursor: null }
  return undefined
}

/** 拦截 /api/iot/admin/v1 与 /api/iot/farm/v1 的请求，返回假数据。 */
export function installAccessMock() {
  const original = window.fetch.bind(window)
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.pathname + input.search : input.url
    const method = (init?.method ?? 'GET').toUpperCase()
    const admin = url.startsWith('/api/iot/admin/v1'), farm = url.startsWith('/api/iot/farm/v1')
    if (!admin && !farm) return original(input, init)
    const data = admin ? adminRoute(method, url.slice('/api/iot/admin/v1'.length)) : farmRoute(url.slice('/api/iot/farm/v1'.length))
    if (data === undefined) return new Response(JSON.stringify({ error: { reason_code: 'NOT_FOUND', message: '样张没有这项数据' } }), { status: 404, headers: { 'Content-Type': 'application/json' } })
    return new Response(JSON.stringify({ data }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
}
