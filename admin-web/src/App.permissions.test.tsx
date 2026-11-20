import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from './App'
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
afterEach(() => vi.clearAllMocks())
it('VIEWER获得具体写权限后能操作旧MutationPanel，未授权模块不出现在导航', async () => {
  api.restoreSession.mockResolvedValue({ displayName: '张三', roles: ['VIEWER'], functionAccess: permissions(['inspection:read', 'inspection:create']) })
  render(<App />)
  await screen.findByText('新建检测档案')
  openTools(); expect(screen.queryByRole('button', { name: '传感器' })).not.toBeInTheDocument()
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
it('VIEWER单独获得基地修改权后可打开原基地编辑器', async () => {
  window.history.replaceState(null, '', '/?workspace=stations')
  api.getSnapshot.mockResolvedValue({ ...data, stations: [{ ...data.stations[0], version: 1 }] })
  api.restoreSession.mockResolvedValue({ displayName: '张三', roles: ['VIEWER'], functionAccess: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:read', 'station:update'], route_permissions: [{ path: '/api/iot/admin/v1/stations', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' }, { path: '/api/iot/admin/v1/stations/{station_code}', method: 'PATCH', permission_code: 'station:update', surface: 'BACKEND' }] } })
  render(<App />)
  await screen.findByRole('button', { name: '编辑' })
  expect(screen.getByRole('button', { name: '编辑' })).toBeEnabled()
})
it('基地明确禁止覆盖原管理员角色，原编辑按钮保持禁用', async () => {
  window.history.replaceState(null, '', '/?workspace=stations')
  api.getSnapshot.mockResolvedValue({ ...data, stations: [{ ...data.stations[0], version: 1 }] })
  api.restoreSession.mockResolvedValue({ displayName: '负责人', roles: ['ORG_ADMIN'], functionAccess: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:read'], route_permissions: [{ path: '/api/iot/admin/v1/stations', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' }, { path: '/api/iot/admin/v1/stations/{station_code}', method: 'PATCH', permission_code: 'station:update', surface: 'BACKEND' }] } })
  render(<App />)
  expect(await screen.findByRole('button', { name: '编辑' })).toBeDisabled()
})
