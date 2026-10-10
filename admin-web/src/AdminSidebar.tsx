import type { ReactNode } from 'react'

export type AdminPage = 'gateway-onboarding' | 'overview' | 'identity' | 'organizations' | 'stations' | 'gateways' | 'mqtt' | 'sensor-config' | 'sensor-templates' | 'gateway-apps' | 'sensors' | 'batches' | 'inspections' | 'telemetry' | 'ingress' | 'security' | 'corrections' | 'protocol' | 'health' | 'recovery' | 'approvals' | 'advice' | 'aquaculture' | 'aquacultureReal' | 'feeding' | 'audit'

export const adminNavGroups: Array<{ group: string; entries: Array<[AdminPage, string]> }> = [
  { group: '运营', entries: [['overview', '运营总览']] },
  { group: '组织与权限', entries: [['identity', '用户、角色与会话'], ['organizations', '经营主体']] },
  { group: '基地设备', entries: [['stations', '基地'], ['gateways', '网关'], ['gateway-onboarding', '新增网关接入'], ['mqtt', 'MQTT 接入'], ['sensors', '传感器'], ['sensor-config', '传感器采集配置'], ['sensor-templates', '接入新传感器'], ['gateway-apps', '采集程序升级']] },
  { group: '生产质量', entries: [['batches', '生产批次'], ['inspections', '检测档案'], ['approvals', '待审批']] },
  { group: 'AI 与控制', entries: [['aquaculture', '水产预警'], ['aquacultureReal', '真实养殖配置'], ['advice', '建议审核'], ['feeding', '投喂计划']] },
  { group: '数据治理', entries: [['telemetry', '实时与历史遥测'], ['ingress', '接入消息与拒绝'], ['corrections', '遥测更正申请'], ['protocol', '协议指标与变更']] },
  { group: '系统', entries: [['security', '安全告警'], ['health', '系统健康'], ['recovery', '备份恢复与外部对接'], ['audit', '系统审计']] },
]

export function initialAdminPage(search: string): AdminPage {
  const requested = new URLSearchParams(search).get('workspace')
  return adminNavGroups.flatMap(group => group.entries).find(([key]) => key === requested)?.[0] ?? 'overview'
}

export function adminPageHref(page: AdminPage, stationId?: string): string {
  const params = new URLSearchParams()
  if (stationId) params.set('station_id', stationId)
  const path = page === 'sensor-templates' ? '/sensor-onboarding' : page === 'gateway-onboarding' ? '/gateway-onboarding' : '/'
  if (path === '/') params.set('workspace', page)
  return path + (params.size ? '?' + params.toString() : '')
}

export default function AdminSidebar({ page, stationId, onSelect, footer }: { page: AdminPage; stationId?: string; onSelect?: (page: AdminPage) => void; footer?: ReactNode }) {
  return <aside className="sidebar admin-sidebar"><div className="brand"><b>华海AI</b><span>农业物联网</span><small>管理后台</small></div><nav aria-label="主导航"><a className="screen-directory-link" href="/screens">基地大屏目录 <span aria-hidden="true">↗</span></a>{adminNavGroups.map(group => <section key={group.group}><p>{group.group}</p>{group.entries.map(([key, label]) => onSelect ? <button className={page === key ? 'active' : ''} aria-current={page === key ? 'page' : undefined} key={key} onClick={() => onSelect(key)}>{label}</button> : <a className={'admin-nav-entry' + (page === key ? ' active' : '')} aria-current={page === key ? 'page' : undefined} href={adminPageHref(key, stationId)} key={key}>{label}</a>)}</section>)}</nav><div className="sidebar-source">{footer ?? <span>在线管理模式</span>}</div></aside>
}
