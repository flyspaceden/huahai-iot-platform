// 公司级页面：外壳与侧栏按合并权限放行，每家公司的权限由页面自己判断。
// 从顶栏选中一家没有该页面权限的公司后，“无权限”只出现在页面里，用户可以从顶栏切回原来的公司。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import App from './App'
import { FarmClient } from './api/farm'
import { resetCompanyNames } from './companyContext'
import { resetCompanySelection } from './companySelection'
import type { AdminSnapshot, AuthenticatedUser } from './types'

// 侧栏分组默认收起（只展开当前页所在的组）：点菜单前先展开全部分组（含三级）
const navButton = (name: string) => {
  const nav = screen.getByRole('navigation', { name: '主导航' })
  for (let pass = 0; pass < 2; pass += 1) for (const head of [...nav.querySelectorAll<HTMLElement>('.admin-nav-group-head[aria-expanded="false"], .admin-nav-sub-head[aria-expanded="false"]')]) fireEvent.click(head)
  return within(nav).getByRole('button', { name })
}


const { adminApi } = vi.hoisted(() => ({
  adminApi: {
    mode: 'api' as const, login: vi.fn(), verifyMfa: vi.fn(), verifyMfaRecovery: vi.fn(), restoreSession: vi.fn(), refreshSession: vi.fn(),
    logout: vi.fn(), changePassword: vi.fn(), getSnapshot: vi.fn(), read: vi.fn(), readPage: vi.fn(), mutate: vi.fn(), clearLocalSession: vi.fn(),
  },
}))
vi.mock('./api', () => ({ adminApi }))

const orgX = '20000000-0000-4000-8000-0000000000aa', orgY = '20000000-0000-4000-8000-0000000000bb'
const sX = '10000000-0000-4000-8000-0000000000a1'
const routes = ['/inspections', '/alerts', '/stations'].map(path => ({ path: '/api/iot/admin/v1' + path, method: 'GET', permission_code: 'p' + path, surface: 'BACKEND' }))
// X 公司：后台 + 检测档案；Y 公司：只开大屏（没有后台页面权限）
const user: AuthenticatedUser = { userId: 'u', displayName: '两家公司成员', roles: ['ORG_ADMIN'], functionAccess: {
  surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', ...routes.map(r => r.permission_code)], route_permissions: routes,
  organization_permissions: [
    { organization_id: orgX, surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', ...routes.map(r => r.permission_code)], version: 1, is_company_permission_owner: false },
    { organization_id: orgY, surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access'], version: 1, is_company_permission_owner: false },
  ] } }
const snapshot = { organizations: [{ id: orgX, name: '甲水产', status: 'ACTIVE', source: 'DEVICE' }, { id: orgY, name: '乙渔业', status: 'ACTIVE', source: 'DEVICE' }], stations: [{ id: sX, organizationId: orgX, code: 'SX', name: '甲基地', organization: '甲水产', status: 'ACTIVE', source: 'DEVICE', freshness: '', gatewayCount: 1, sensorCount: 1 }],
  gateways: [], sensors: [], approvals: [], advice: [], feedingPlans: [], audit: [], identityUsers: [], batches: [], inspections: [], telemetry: [], ingressMessages: [], securityAlerts: [], telemetryCorrections: [], protocolMetrics: [], protocolChanges: [], systemHealth: [], adminJobs: [], recoveryIntegrations: [],
  moduleAvailability: { gateways: true, sensors: true, approvals: true, advice: true, feeding: true, audit: true, identity: false, batches: true, inspections: true, telemetry: true, ingress: false, security: true, corrections: true, protocol: true, health: true, recovery: true } } as unknown as AdminSnapshot

beforeEach(() => {
  resetCompanySelection(); resetCompanyNames(); window.localStorage.clear()
  adminApi.restoreSession.mockResolvedValue(user); adminApi.refreshSession.mockResolvedValue(undefined)
  adminApi.getSnapshot.mockReset().mockResolvedValue(snapshot); adminApi.read.mockResolvedValue({}); adminApi.readPage.mockResolvedValue({ data: [], nextCursor: null })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: orgX, name: '甲水产' }, { organization_id: orgY, name: '乙渔业' }], has_more: false, next_cursor: null } as never
    if (path.endsWith('/bootstrap')) return { organization: { organization_id: path.includes(orgX) ? orgX : orgY, name: path.includes(orgX) ? '甲水产' : '乙渔业' }, member: { permissions: path.includes(orgX) ? ['iot.alerts.read'] : [] }, units: [], stations: [] } as never
    if (path.endsWith('/bases')) {
      if (path.includes(orgY)) throw Object.assign(new Error('没有查看基地的权限'), { reasonCode: 'SCOPE_FORBIDDEN', status: 403 })
      return { items: [{ station_id: sX, station_code: 'SX', name: '甲基地', status: 'ACTIVE', version: 2, province: null, city: null, district: null, address_detail: null, pond_count: 1, field_count: 0, boxes: null }] } as never
    }
    if (path.includes('/alerts?')) return { items: [], counts: { active: 0, handling: 0, recovered_today: 0 }, next_cursor: null } as never
    return { items: [], has_more: false, next_cursor: null } as never
  })
})
afterEach(() => { vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

async function switchBackAndForth() {
  const topbar = () => screen.getByRole('combobox', { name: '公司' })
  await screen.findByRole('heading', { level: 1, name: '预警列表' })
  await screen.findByText('没有进行中的预警')
  fireEvent.change(topbar(), { target: { value: orgY } })
  // 乙公司没有预警权限：只在页面里提示，侧栏入口也还在
  expect(await screen.findByText('没有查看预警的权限')).toBeInTheDocument()
  expect(topbar()).toHaveValue(orgY)
  expect(screen.queryByText('当前账号没有此功能的查看权限，请从导航选择已授权功能。')).not.toBeInTheDocument()
  expect(screen.queryByText('当前账号无权查看此模块。')).not.toBeInTheDocument()
  expect(navButton('预警列表')).toBeInTheDocument()
  // 切回甲公司
  fireEvent.change(topbar(), { target: { value: orgX } })
  expect(await screen.findByText('没有进行中的预警')).toBeInTheDocument()
  await waitFor(() => expect(new URLSearchParams(window.location.search).get('company_id')).toBe(orgX))
}

it('直达预警列表：选中没有预警权限的公司后仍能切回', async () => {
  window.history.replaceState(null, '', `/?workspace=alerts&company_id=${orgX}`)
  render(<App />)
  await switchBackAndForth()
})

it('SPA 内进入预警列表：行为与直达一致，选中没有权限的公司后仍能切回', async () => {
  window.history.replaceState(null, '', `/?workspace=inspections&station_id=${sX}&company_id=${orgX}`)
  render(<App />)
  await screen.findByRole('heading', { name: '检测档案' })
  fireEvent.click(navButton('预警列表'))
  await switchBackAndForth()
})

async function stationsFollowTopbar() {
  expect(await screen.findByRole('heading', { level: 1, name: '基地' })).toBeInTheDocument()
  // 乙公司没有基地查看权限：提示在页面里，侧栏入口还在，从顶栏换回甲公司就能看
  expect(await screen.findByText(/你在“乙渔业”没有查看基地的权限/)).toBeInTheDocument()
  expect(screen.queryByText('当前账号无权查看此模块。')).not.toBeInTheDocument()
  expect(navButton('基地')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '甲基地' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: '公司' }), { target: { value: orgX } })
  expect(await screen.findByRole('button', { name: '甲基地' })).toBeInTheDocument()
  expect(screen.queryByText(/没有查看基地的权限/)).not.toBeInTheDocument()
  expect(new URLSearchParams(window.location.search).get('company_id')).toBe(orgX)
}

it('直达 基地?company_id=无权限公司：页面内提示，可从顶栏换公司', async () => {
  window.history.replaceState(null, '', `/?workspace=stations&company_id=${orgY}`)
  render(<App />)
  await stationsFollowTopbar()
})

it('从公司级页面带着 company_id 切到 基地：与直达一致，可从顶栏换公司', async () => {
  window.history.replaceState(null, '', `/?workspace=alerts&company_id=${orgY}`)
  render(<App />)
  await screen.findByRole('heading', { level: 1, name: '预警列表' })
  fireEvent.click(navButton('基地'))
  await stationsFollowTopbar()
})

it.each([
  [`/gateway-onboarding?company_id=${orgX}&station_id=${sX}&unit_id=u1`, '设备'],
  [`/?workspace=devices&company_id=${orgX}&station_id=${sX}&install=1`, '设备'],
  [`/?workspace=add-box&company_id=${orgX}&station_id=${sX}`, '设备'],
])('只能看的账号打开加盒子的地址 %s：到设备页', async (from, name) => {
  window.history.replaceState(null, '', from)
  render(<App />)
  expect(await screen.findByRole('heading', { level: 1, name })).toBeInTheDocument()
  expect(window.location.pathname + window.location.search).toBe(`/?workspace=devices&company_id=${orgX}&device_station=${sX}`)
  expect(navButton('设备')).toHaveAttribute('aria-current', 'page')
})
