import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from './App'
import { FarmClient } from './api/farm'
import type { AdminSnapshot } from './types'
import type { FunctionAccess } from './functionPermissions'

// 分层侧栏里部分分组与三级（运维工具、高级）默认收起：要点组内页面先全部展开（组不存在时说明没有相应权限）
const openTools = () => { for (const head of [...document.querySelectorAll<HTMLElement>('.admin-nav-group-head[aria-expanded="false"], .admin-nav-sub-head[aria-expanded="false"]')]) fireEvent.click(head) }

const { api } = vi.hoisted(() => ({ api: { mode: 'api', restoreSession: vi.fn(), getSnapshot: vi.fn(), read: vi.fn(), clearLocalSession: vi.fn(), refreshSession: vi.fn(), logout: vi.fn() } }))
vi.mock('./api', () => ({ adminApi: api }))
vi.mock('./ScreenWorkspace', () => ({ default: () => <h1>只读大屏路由</h1> }))
const data: AdminSnapshot = { organizations: [], stations: [{ code: 'S', id: 'station', name: '基地', organization: '公司', source: 'DEVICE', status: 'ACTIVE', freshness: '', gatewayCount: 0, sensorCount: 0 }], gateways: [], sensors: [], approvals: [], advice: [], feedingPlans: [], audit: [], identityUsers: [], batches: [], inspections: [], telemetry: [], ingressMessages: [], securityAlerts: [], telemetryCorrections: [], protocolMetrics: [], protocolChanges: [], systemHealth: [], adminJobs: [], recoveryIntegrations: [], moduleAvailability: { gateways: true, sensors: true, approvals: true, advice: true, feeding: true, audit: true, identity: true, batches: true, inspections: true, telemetry: true, ingress: true, security: true, corrections: true, protocol: true, health: true, recovery: true } }
const permissions = (codes: string[], surface: FunctionAccess['surface_mode'] = 'BACKEND_AND_SCREEN'): FunctionAccess => ({ surface_mode: surface, effective_permissions: ['surface.backend.access', 'surface.screen.access', ...codes], route_permissions: [
  { path: '/api/iot/admin/v1/inspections', method: 'GET', permission_code: 'inspection:read', surface: 'BACKEND' },
  { path: '/api/iot/admin/v1/inspections', method: 'POST', permission_code: 'inspection:create', surface: 'BACKEND' },
  { path: '/api/iot/admin/v1/sensors', method: 'GET', permission_code: 'sensor:read', surface: 'BACKEND' },
] })
beforeEach(() => { window.history.replaceState(null, '', '/?workspace=inspections'); api.getSnapshot.mockResolvedValue(data); api.read.mockResolvedValue({}); api.refreshSession.mockResolvedValue(undefined) })
afterEach(() => { vi.clearAllMocks(); vi.restoreAllMocks() })
it('VIEWER获得具体写权限后能操作旧MutationPanel，未授权模块不出现在导航', async () => {
  api.restoreSession.mockResolvedValue({ displayName: '张三', roles: ['VIEWER'], functionAccess: permissions(['inspection:read', 'inspection:create']) })
  render(<App />)
  await screen.findByText('新建检测档案')
  openTools(); expect(screen.queryByRole('button', { name: '待审批' })).not.toBeInTheDocument()
})
it('显式禁止覆盖ORG_ADMIN旧角色，MutationPanel不显示可写入口', async () => {
  api.restoreSession.mockResolvedValue({ displayName: '负责人', roles: ['ORG_ADMIN'], functionAccess: permissions(['inspection:read']) })
  render(<App />)
  await screen.findByRole('heading', { name: '检测档案' })
  expect(screen.queryByText('新建检测档案')).not.toBeInTheDocument()
})
it('仅大屏人员即使拥有后台角色也不能进入后台或触发广域快照', async () => {
  api.restoreSession.mockResolvedValue({ displayName: '只看屏幕', roles: ['ORG_ADMIN'], functionAccess: permissions(['inspection:read', 'inspection:create'], 'SCREEN_ONLY') })
  render(<App />)
  await screen.findByRole('heading', { name: '只读大屏路由' })
  await waitFor(() => expect(api.getSnapshot).not.toHaveBeenCalled())
  expect(screen.queryByRole('navigation', { name: '主导航' })).not.toBeInTheDocument()
})
it.each([
  ['VIEWER单独获得基地设置权后能新建基地', ['VIEWER'], ['station:read', 'station:update'], true],
  ['基地设置明确禁止覆盖原管理员角色，没有新建基地', ['ORG_ADMIN'], ['station:read'], false],
])('%s', async (_, roles, codes, allowed) => {
  window.history.replaceState(null, '', '/?workspace=stations&company_id=company')
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => (
    path.startsWith('/me/companies') ? { items: [{ organization_id: 'company', name: '公司' }], has_more: false, next_cursor: null }
      : path.endsWith('/bootstrap') ? { organization: { organization_id: 'company', name: '公司' }, member: { permissions: [] } } : path.endsWith('/bases') ? { items: [], whole_company: true } : { items: [] }) as never)
  api.restoreSession.mockResolvedValue({ displayName: '张三', roles, functionAccess: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', ...codes], route_permissions: [{ path: '/api/iot/admin/v1/stations', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' }, { path: '/api/iot/admin/v1/stations', method: 'POST', permission_code: 'station:update', surface: 'BACKEND' }] } })
  render(<App />)
  await screen.findByText('还没有基地')
  expect(Boolean(screen.queryByRole('button', { name: '新建基地' }))).toBe(allowed)
})
