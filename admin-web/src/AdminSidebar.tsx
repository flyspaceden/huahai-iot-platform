import { useContext, type ReactNode } from 'react'
import { PermissionContext } from './PermissionContext'
import { operationAllowed, type FunctionAccess } from './functionPermissions'

export type AdminPage = 'permissions' | 'farm' | 'gateway-onboarding' | 'overview' | 'identity' | 'organizations' | 'stations' | 'gateways' | 'mqtt' | 'sensor-config' | 'sensor-templates' | 'gateway-apps' | 'sensors' | 'batches' | 'inspections' | 'telemetry' | 'ingress' | 'security' | 'corrections' | 'protocol' | 'health' | 'recovery' | 'approvals' | 'advice' | 'aquaculture' | 'aquacultureReal' | 'feeding' | 'audit'

export const adminNavGroups: Array<{ group: string; entries: Array<[AdminPage, string]> }> = [
  { group: '运营', entries: [['overview', '运营总览']] },
  { group: '组织与权限', entries: [['permissions', '权限管理'], ['identity', '用户、角色与会话'], ['organizations', '经营主体']] },
  { group: '基地设备', entries: [['stations', '基地'], ['gateways', '网关'], ['gateway-onboarding', '新增网关接入'], ['mqtt', 'MQTT 接入'], ['sensors', '传感器'], ['sensor-config', '传感器采集配置'], ['sensor-templates', '接入新传感器'], ['gateway-apps', '采集程序升级']] },
  { group: '生产管理', entries: [['farm', '农户与生产工作台']] },
  { group: '生产质量', entries: [['batches', '生产批次'], ['inspections', '检测档案'], ['approvals', '待审批']] },
  { group: 'AI 与控制', entries: [['aquaculture', '水体观测与历史'], ['aquacultureReal', '真实养殖配置'], ['advice', '建议审核'], ['feeding', '投喂计划']] },
  { group: '数据治理', entries: [['telemetry', '实时与历史遥测'], ['ingress', '接入消息与拒绝'], ['corrections', '遥测更正申请'], ['protocol', '协议指标与变更']] },
  { group: '系统', entries: [['security', '安全告警'], ['health', '系统健康'], ['recovery', '备份恢复与外部对接'], ['audit', '系统审计']] },
]


const pageReadPaths: Partial<Record<AdminPage, string>> = {
  overview: '/overview', identity: '/users', organizations: '/organizations', stations: '/stations', gateways: '/gateways',
  'gateway-onboarding': '/gateway-onboardings', mqtt: '/mqtt/stations/{station_id}', 'sensor-config': '/gateways/{gateway_id}/configuration',
  'sensor-templates': '/sensor-model-templates', 'gateway-apps': '/gateway-app-releases', sensors: '/sensors', batches: '/batches', inspections: '/inspections',
  telemetry: '/telemetry/latest', ingress: '/ingest/messages', security: '/alerts', corrections: '/telemetry-corrections', protocol: '/metrics',
  health: '/system/health', recovery: '/system/jobs', approvals: '/change-requests', advice: '/decision-advice', aquaculture: '/aquaculture',
  aquacultureReal: '/aquaculture-real', feeding: '/feeding-plans', audit: '/audit-logs', permissions: '/function-permissions',
}
export function adminPageAllowed(page: AdminPage, access?: FunctionAccess) {
  if (!access?.route_permissions) return true
  if (page === 'permissions' && access.is_company_permission_owner && access.surface_mode === 'BACKEND_AND_SCREEN') return true
  if (page === 'sensor-templates') return operationAllowed(access, '/sensor-model-templates') || operationAllowed(access, '/sensors', 'POST')
  if (page === 'gateway-onboarding') return operationAllowed(access, '/gateway-onboardings') || operationAllowed(access, '/gateway-onboardings', 'POST')
  if (page === 'aquaculture') return ['/aquaculture', '/water-monitor', '/disease-demo'].some(path => operationAllowed(access, path))
  return page === 'farm' ? access.surface_mode === 'BACKEND_AND_SCREEN' : operationAllowed(access, pageReadPaths[page] ?? '')
}

export function initialAdminPage(search: string): AdminPage {
  const requested = new URLSearchParams(search).get('workspace')
  return adminNavGroups.flatMap(group => group.entries).find(([key]) => key === requested)?.[0] ?? 'overview'
}

export function adminPageHref(page: AdminPage, stationId?: string, unitId?: string): string {
  const params = new URLSearchParams()
  if (stationId) params.set('station_id', stationId)
  if (stationId && unitId) params.set('unit_id',unitId)
  const path = page === 'sensor-templates' ? '/sensor-onboarding' : page === 'gateway-onboarding' ? '/gateway-onboarding' : '/'
  if (path === '/') params.set('workspace', page)
  return path + (params.size ? '?' + params.toString() : '')
}

export default function AdminSidebar({ page, stationId, unitId, onSelect, footer }: { page: AdminPage; stationId?: string; unitId?:string; onSelect?: (page: AdminPage) => void; footer?: ReactNode }) {
  const access = useContext(PermissionContext)
  const groups = adminNavGroups.map(group => ({ ...group, entries: group.entries.filter(([key]) => adminPageAllowed(key, access)) })).filter(group => group.entries.length)
  return <aside className="sidebar admin-sidebar"><div className="brand"><b>华海AI</b><span>农业物联网</span><small>管理后台</small></div><nav aria-label="主导航">{operationAllowed(access, '/screens') && <a className="screen-directory-link" href="/screens">基地大屏目录 <span aria-hidden="true">↗</span></a>}{groups.map(group => <section key={group.group}><p>{group.group}</p>{group.entries.map(([key, label]) => onSelect ? <button className={page === key ? 'active' : ''} aria-current={page === key ? 'page' : undefined} key={key} onClick={() => onSelect(key)}>{label}</button> : <a className={'admin-nav-entry' + (page === key ? ' active' : '')} aria-current={page === key ? 'page' : undefined} href={adminPageHref(key, stationId, unitId)} key={key}>{label}</a>)}</section>)}</nav><div className="sidebar-source">{footer ?? <span>在线管理模式</span>}</div></aside>
}
