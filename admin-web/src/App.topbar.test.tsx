// 顶栏上下文与默认基地在整个 App 里的行为：公司用户永不显示“全部公司”，切页不闪，公司级页面按所选公司判断权限，默认基地写回地址栏。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import App from './App'
import { FarmClient } from './api/farm'
import { resetCompanyNames } from './companyContext'
import { resetCompanySelection } from './companySelection'
import { resetPondProbe } from './stationScope'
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
vi.mock('./alerts/AlertList', () => ({ default: () => <section className="page-section"><h1>预警列表</h1></section> }))
vi.mock('./peopleBoard/PeopleWorkspace', () => ({ default: () => <section className="page-section"><h1>人员</h1></section> }))

const orgA = '20000000-0000-4000-8000-00000000000a', orgB = '20000000-0000-4000-8000-00000000000b'
const station = (id: string, org: string, name: string, gatewayCount: number | undefined) => ({ id, organizationId: org, code: id.slice(-4), name, organization: org === orgA ? '甲水产公司' : '乙渔业公司', status: 'ACTIVE', source: 'DEVICE' as const, freshness: '刚刚', gatewayCount, sensorCount: gatewayCount })
const sA = '10000000-0000-4000-8000-0000000000a1', sB = '10000000-0000-4000-8000-0000000000b1'
const snapshot = (stations = [station(sA, orgA, '甲一基地', 0), station(sB, orgB, '乙一基地', 2)]): AdminSnapshot => ({
  organizations: [{ id: orgA, name: '甲水产公司', status: 'ACTIVE', source: 'DEVICE' }, { id: orgB, name: '乙渔业公司', status: 'ACTIVE', source: 'DEVICE' }],
  stations, gateways: [], sensors: [], approvals: [], advice: [], feedingPlans: [], audit: [], identityUsers: [], batches: [], inspections: [], telemetry: [], ingressMessages: [], securityAlerts: [], telemetryCorrections: [], protocolMetrics: [], protocolChanges: [], systemHealth: [], adminJobs: [], recoveryIntegrations: [],
  moduleAvailability: { gateways: true, sensors: true, approvals: true, advice: true, feeding: true, audit: true, identity: false, batches: true, inspections: true, telemetry: true, ingress: false, security: true, corrections: true, protocol: true, health: true, recovery: true },
} as unknown as AdminSnapshot)
const routes = ['/inspections', '/audit-logs', '/alerts', '/change-requests', '/function-permissions'].map(path => ({ path: '/api/iot/admin/v1' + path, method: 'GET', permission_code: 'p' + path, surface: 'BACKEND' }))
const access = (companies: Array<[string, string[]]>) => ({
  surface_mode: 'BACKEND_AND_SCREEN' as const, effective_permissions: ['surface.backend.access', ...routes.map(r => r.permission_code)], route_permissions: routes,
  organization_permissions: companies.map(([organization_id, extra]) => ({ organization_id, surface_mode: 'BACKEND_AND_SCREEN' as const, effective_permissions: ['surface.backend.access', ...extra], version: 1, is_company_permission_owner: false })),
})
const mockCompanies = (...items: Array<{ organization_id: string; name: string }>) => vi.mocked(FarmClient.prototype.request).mockImplementation(async (path: string) => path.startsWith('/me/companies')
  ? { items, has_more: false, next_cursor: null } as never
  : { items: [], has_more: false, next_cursor: null, counts: { active: 0, handling: 0, recovered_today: 0 } } as never)
const topbar = () => document.querySelector<HTMLElement>('.topbar')!
let seen: string[] = []
const watch = () => new MutationObserver(() => { const context = document.querySelector('.topbar .context'); if (context) seen.push(context.textContent ?? '') }).observe(document.body, { subtree: true, childList: true, characterData: true })

beforeEach(() => {
  resetCompanySelection(); resetCompanyNames(); resetPondProbe(); window.localStorage.clear(); seen = []
  window.history.replaceState(null, '', '/')
  adminApi.refreshSession.mockResolvedValue(undefined); adminApi.logout.mockResolvedValue(undefined)
  adminApi.read.mockResolvedValue({}); adminApi.readPage.mockResolvedValue({ data: [], nextCursor: null })
  adminApi.getSnapshot.mockReset().mockResolvedValue(snapshot())
  vi.spyOn(FarmClient.prototype, 'request')
  mockCompanies({ organization_id: orgA, name: '甲水产公司' }, { organization_id: orgB, name: '乙渔业公司' })
})
afterEach(() => { vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

it('单公司非超管直达 人员?company_id=：顶栏读到并显示公司名，全程不出现“全部公司”', async () => {
  mockCompanies({ organization_id: orgA, name: '甲水产公司' })
  window.history.replaceState(null, '', `/?workspace=people&company_id=${orgA}`)
  watch()
  adminApi.restoreSession.mockResolvedValue({ userId: 'u1', displayName: '甲公司负责人', roles: ['ORG_ADMIN'], functionAccess: access([[orgA, []]]) } satisfies AuthenticatedUser)
  render(<App />)
  await waitFor(() => expect(topbar()).toHaveTextContent('甲水产公司'))
  expect(seen.some(text => text.includes('全部公司'))).toBe(false)
})

it('直达预警列表?company_id=（多公司账号）：显示该公司名，从不出现“全部公司”', async () => {
  window.history.replaceState(null, '', `/?workspace=alerts&company_id=${orgA}`)
  watch()
  adminApi.restoreSession.mockResolvedValue({ userId: 'u2', displayName: '两家公司管理员', roles: ['ORG_ADMIN'], functionAccess: access([[orgA, []], [orgB, []]]) } satisfies AuthenticatedUser)
  render(<App />)
  await waitFor(() => expect(topbar()).toHaveTextContent('甲水产公司'))
  expect(seen.some(text => text.includes('全部公司'))).toBe(false)
})

it('多公司 ORG_ADMIN 在系统审计（平台页面）上显示当前基地所属公司，加载中与加载后都不出现“全部公司”', async () => {
  window.history.replaceState(null, '', '/?workspace=audit')
  watch()
  adminApi.restoreSession.mockResolvedValue({ userId: 'u3', displayName: '两家公司管理员', roles: ['ORG_ADMIN'], functionAccess: access([[orgA, []], [orgB, []]]) } satisfies AuthenticatedUser)
  render(<App />)
  await screen.findByRole('heading', { name: '系统审计' })
  await waitFor(() => expect(topbar()).toHaveTextContent(/甲水产公司|乙渔业公司/))
  expect(seen.some(text => text.includes('全部公司'))).toBe(false)
})

it('多公司账号：地址栏是甲公司、残留的基地属乙公司时，按甲公司显示；额度细线、弹窗和“查看额度”打开的都是甲公司', async () => {
  window.history.replaceState(null, '', `/?workspace=audit&company_id=${orgA}&station_id=${sB}`)
  vi.mocked(FarmClient.prototype.request).mockImplementation(async (path: string) => path === `/organizations/${orgA}/ai-membership`
    ? { status: 'ACTIVE', expires_at: null, days_left: null, percent: 47, warn: false, resets_at: null, bonus_notice: false, entitled_count: 1, can_manage: false, unavailable: false } as never
    : path.endsWith('/ai-membership') ? Promise.reject(new Error('不应读这家公司')) as never
      : { items: path.startsWith('/me/companies') ? [{ organization_id: orgA, name: '甲水产公司' }, { organization_id: orgB, name: '乙渔业公司' }] : [], has_more: false, next_cursor: null, counts: { active: 0, handling: 0, recovered_today: 0 } } as never)
  adminApi.restoreSession.mockResolvedValue({ userId: 'u3', displayName: '两家公司管理员', roles: ['ORG_ADMIN'], functionAccess: access([[orgA, []], [orgB, []]]) } satisfies AuthenticatedUser)
  render(<App />)
  await waitFor(() => expect(topbar().querySelector('.context')).toHaveTextContent('甲水产公司'))
  expect(screen.getByRole('combobox', { name: '公司' })).toHaveValue(orgA)
  fireEvent.click(await within(topbar()).findByRole('button', { name: /本周 AI 额度已用 47%/ }))
  const dialog = screen.getByRole('dialog', { name: '本周 AI 额度' })
  expect(dialog).toHaveTextContent('公司：甲水产公司')
  fireEvent.click(within(dialog).getByRole('button', { name: '查看额度' }))
  const query = new URLSearchParams(window.location.search)
  expect(query.get('workspace')).toBe('ai-membership')
  expect(query.get('company_id')).toBe(orgA)
})

it('平台管理员 SPA 内切页：新页面数据还在读时顶栏沿用上一页公司名，不闪出“全部公司”', async () => {
  window.history.replaceState(null, '', `/?workspace=inspections&station_id=${sB}`)
  adminApi.restoreSession.mockResolvedValue({ userId: 'admin', displayName: '超管张工', roles: ['PLATFORM_SUPER_ADMIN'] } satisfies AuthenticatedUser)
  render(<App />)
  await screen.findByRole('heading', { name: '检测档案' })
  expect(screen.getByRole('combobox', { name: '公司' })).toHaveValue(orgB)
  let finish!: (value: AdminSnapshot) => void
  adminApi.getSnapshot.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  seen = []; watch()
  fireEvent.click(navButton('运营总览'))
  await screen.findByRole('heading', { name: '已登录，正在更新管理数据' })
  expect(screen.getByRole('combobox', { name: '公司' })).toHaveValue(orgB)
  await act(async () => finish(snapshot()))
  await screen.findByRole('heading', { name: '运营总览' })
  expect(screen.getByRole('combobox', { name: '公司' })).toHaveValue(orgB)
  expect(seen.some(text => text.includes('全部公司'))).toBe(false)
})

it('公司级页面在外壳层按合并权限放行：当前基地所属公司只开大屏时，侧栏预警入口仍在，SPA 内能进入预警列表', async () => {
  const limited = access([[orgA, []], [orgB, []]])
  // 甲公司只看大屏；合并权限可进后台。公司级入口按合并权限显示，每家公司的权限由页面自己判断
  limited.organization_permissions[0].surface_mode = 'SCREEN_ONLY' as never
  window.history.replaceState(null, '', `/?workspace=inspections&station_id=${sA}`)
  adminApi.restoreSession.mockResolvedValue({ userId: 'u4', displayName: '两家公司管理员', roles: ['ORG_ADMIN'], functionAccess: limited } satisfies AuthenticatedUser)
  render(<App />)
  // 当前基地属于甲公司（只看大屏）：基地级页面无权限，但预警入口按合并权限显示
  expect(await screen.findByText('当前账号无权查看此模块。')).toBeInTheDocument()
  fireEvent.click(navButton('预警列表'))
  expect(await screen.findByRole('heading', { name: '预警列表' })).toBeInTheDocument()
  expect(screen.queryByText('当前账号无权查看此模块。')).not.toBeInTheDocument()
})

it('默认基地算一次并写回地址栏：落地总览选这家公司“第一个有设备的基地”，切到其他页面不换基地', async () => {
  adminApi.getSnapshot.mockResolvedValue(snapshot([station(sA, orgA, '甲一基地', 0), station(sB, orgA, '甲二基地', 2)]))
  adminApi.restoreSession.mockResolvedValue({ userId: 'admin', displayName: '超管张工', roles: ['PLATFORM_SUPER_ADMIN'] } satisfies AuthenticatedUser)
  render(<App />)
  await screen.findByRole('heading', { name: '运营总览' })
  // 没有 station_id 时首页按管理目录（带设备计数）读取
  expect(adminApi.getSnapshot).toHaveBeenCalledWith(expect.objectContaining({ stationDetails: 'management' }))
  await waitFor(() => expect(new URLSearchParams(window.location.search).get('station_id')).toBe(sB))
  expect(screen.getByLabelText('当前基地')).toHaveValue(sB.slice(-4))
  fireEvent.click(navButton('检测档案'))
  await screen.findByRole('heading', { name: '检测档案' })
  expect(new URLSearchParams(window.location.search).get('station_id')).toBe(sB)
  expect(screen.getByLabelText('当前基地')).toHaveValue(sB.slice(-4))
})

describe('默认基地与地址栏 station_id（N2）', () => {
  const sM = '10000000-0000-4000-8000-0000000000c1', sD = '10000000-0000-4000-8000-0000000000d1'
  const maintenance = { ...station(sM, orgA, '维护中基地', 3), status: 'MAINTENANCE' }
  const inactive = { ...station(sD, orgA, '停用基地', 5), status: 'INACTIVE' }
  const admin = { userId: 'admin', displayName: '超管张工', roles: ['PLATFORM_SUPER_ADMIN'] } satisfies AuthenticatedUser
  // 管理目录含停用/维护中基地，摘要目录只有在用基地
  type Rows = Array<ReturnType<typeof station>>
  const byDirectory = (management: Rows, summary: Rows) =>
    (options?: { stationDetails?: unknown }) => Promise.resolve(snapshot(options?.stationDetails === 'management' ? management : summary))

  it('地址栏已有维护中基地：总览读摘要目录找不到它时改读管理目录，基地不变，地址栏不被覆盖', async () => {
    window.history.replaceState(null, '', `/?workspace=overview&station_id=${sM}`)
    adminApi.getSnapshot.mockImplementation(byDirectory([maintenance, station(sA, orgA, '甲一基地', 1)], [station(sA, orgA, '甲一基地', undefined)]))
    adminApi.restoreSession.mockResolvedValue(admin)
    render(<App />)
    await screen.findByRole('heading', { name: '运营总览' })
    await waitFor(() => expect(screen.getByLabelText('当前基地')).toHaveValue(sM.slice(-4)))
    expect(adminApi.getSnapshot).toHaveBeenCalledWith(expect.objectContaining({ stationDetails: 'management' }))
    expect(new URLSearchParams(window.location.search).get('station_id')).toBe(sM)
    // 切到网关以外的基地页再回来，仍是维护中基地
    fireEvent.click(navButton('检测档案'))
    await screen.findByRole('heading', { name: '检测档案' })
    expect(screen.getByLabelText('当前基地')).toHaveValue(sM.slice(-4))
    expect(new URLSearchParams(window.location.search).get('station_id')).toBe(sM)
  })

  it('落地总览：默认基地优先在用基地（停用基地即使有设备也不选），写回地址栏；30 秒摘要刷新不换基地', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      const active = station(sB, orgA, '甲二基地', 2)
      adminApi.getSnapshot.mockImplementation(byDirectory([inactive, station(sA, orgA, '甲一基地', 0), active], [station(sA, orgA, '甲一基地', undefined), { ...active, gatewayCount: undefined, sensorCount: undefined }]))
      adminApi.restoreSession.mockResolvedValue(admin)
      render(<App />)
      await screen.findByRole('heading', { name: '运营总览' })
      // 假的 setInterval 下 waitFor 不轮询：等后台“有塘基地”探测（异步）结束再看地址栏
      for (let i = 0; i < 10 && !new URLSearchParams(window.location.search).has('station_id'); i += 1) await act(async () => {})
      expect(new URLSearchParams(window.location.search).get('station_id')).toBe(sB)
      expect(screen.getByLabelText('当前基地')).toHaveValue(sB.slice(-4))
      const calls = adminApi.getSnapshot.mock.calls.length
      await act(async () => { vi.advanceTimersByTime(30_000) })
      await waitFor(() => expect(adminApi.getSnapshot.mock.calls.length).toBeGreaterThan(calls))
      expect(adminApi.getSnapshot).toHaveBeenLastCalledWith(expect.objectContaining({ stationDetails: false }))
      await act(async () => {})
      expect(screen.getByLabelText('当前基地')).toHaveValue(sB.slice(-4))
      expect(new URLSearchParams(window.location.search).get('station_id')).toBe(sB)
    } finally { vi.useRealTimers() }
  })

  it('地址栏已有 station_id 时从不改写（即使它不是默认规则会选的基地）', async () => {
    window.history.replaceState(null, '', `/?workspace=inspections&station_id=${sA}`)
    adminApi.restoreSession.mockResolvedValue(admin)
    const replace = vi.spyOn(window.history, 'replaceState')
    render(<App />)
    await screen.findByRole('heading', { name: '检测档案' })
    expect(screen.getByLabelText('当前基地')).toHaveValue(sA.slice(-4))
    expect(replace.mock.calls.some(([, , url]) => /station_id=/.test(String(url)) && !String(url).includes(sA))).toBe(false)
  })
})

describe('无权访问的地址栏基地与“有可访问塘”的默认基地', () => {
  const admin = { userId: 'admin', displayName: '超管张工', roles: ['PLATFORM_SUPER_ADMIN'] } satisfies AuthenticatedUser
  const sW = '10000000-0000-4000-8000-0000000000e1', sP = '10000000-0000-4000-8000-0000000000f1'
  const pond = (station_id: string, status = 'ACTIVE') => ({ unit_id: '30000000-0000-4000-8000-0000000000' + station_id.slice(-2), station_id, organization_id: orgA, code: null, name: '一号塘', status })

  it('管理目录确认地址栏基地无权访问：换成实际显示的基地，并去掉不属于它的塘', async () => {
    const foreign = '10000000-0000-4000-8000-0000000000ff'
    adminApi.getSnapshot.mockResolvedValue(snapshot([station(sA, orgA, '甲一基地', 0), station(sB, orgA, '甲二基地', 2)]))
    window.history.replaceState(null, '', `/?workspace=inspections&station_id=${foreign}&unit_id=30000000-0000-4000-8000-0000000000ff`)
    adminApi.restoreSession.mockResolvedValue(admin)
    render(<App />)
    await screen.findByRole('heading', { name: '检测档案' })
    await waitFor(() => expect(new URLSearchParams(window.location.search).get('station_id')).toBe(sB))
    expect(new URLSearchParams(window.location.search).has('unit_id')).toBe(false)
    expect(screen.getByLabelText('当前基地')).toHaveValue(sB.slice(-4))
  })

  it('摘要目录里找不到、管理目录里也找不到：同样替换（只在管理目录确认后才替换）', async () => {
    const foreign = '10000000-0000-4000-8000-0000000000fe'
    window.history.replaceState(null, '', `/?workspace=overview&station_id=${foreign}`)
    adminApi.restoreSession.mockResolvedValue(admin)
    render(<App />)
    await screen.findByRole('heading', { name: '运营总览' })
    await waitFor(() => expect(new URLSearchParams(window.location.search).get('station_id')).not.toBe(foreign))
    // 先读摘要，确认不在里面后读管理目录，再替换
    expect(adminApi.getSnapshot.mock.calls.map(([options]) => (options as { stationDetails?: unknown }).stationDetails)).toEqual(expect.arrayContaining([false, 'management']))
  })

  it('落地默认基地：优先在用且当前账号有可访问塘的基地（有设备但没有可访问塘的基地排后）；本会话只探测一次', async () => {
    adminApi.getSnapshot.mockResolvedValue(snapshot([station(sW, orgA, '武汉水产养殖基地', 3), station(sP, orgA, '有塘基地', 0)]))
    adminApi.read.mockImplementation(async (path: string) => path.startsWith('/ponds?')
      ? { station_id: new URLSearchParams(path.split('?')[1]).get('station_id'), items: new URLSearchParams(path.split('?')[1]).get('station_id') === sP ? [pond(sP)] : [], has_more: false, read_only: true }
      : {})
    adminApi.restoreSession.mockResolvedValue(admin)
    render(<App />)
    await screen.findByRole('heading', { name: '运营总览' })
    await waitFor(() => expect(new URLSearchParams(window.location.search).get('station_id')).toBe(sP))
    expect(screen.getByLabelText('当前基地')).toHaveValue(sP.slice(-4))
    const probes = () => adminApi.read.mock.calls.filter(([path]) => String(path).startsWith('/ponds?')).length
    expect(probes()).toBe(2)
    fireEvent.click(navButton('检测档案'))
    await screen.findByRole('heading', { name: '检测档案' })
    expect(screen.getByLabelText('当前基地')).toHaveValue(sP.slice(-4))
    expect(probes()).toBe(2)
  })

  it('某个候选读不到（403）只跳过它，继续探测下一个', async () => {
    const sQ = '10000000-0000-4000-8000-0000000000c9'
    adminApi.getSnapshot.mockResolvedValue(snapshot([station(sW, orgA, '武汉水产养殖基地', 3), station(sQ, orgA, '无权读塘基地', 2), station(sP, orgA, '有塘基地', 0)]))
    adminApi.read.mockImplementation(async (path: string) => {
      if (!path.startsWith('/ponds?')) return {}
      const id = new URLSearchParams(path.split('?')[1]).get('station_id')
      if (id === sQ) throw Object.assign(new Error('FORBIDDEN'), { status: 403 })
      return { station_id: id, items: id === sP ? [pond(sP)] : [], has_more: false, read_only: true }
    })
    adminApi.restoreSession.mockResolvedValue(admin)
    render(<App />)
    await screen.findByRole('heading', { name: '运营总览' })
    await waitFor(() => expect(new URLSearchParams(window.location.search).get('station_id')).toBe(sP))
    expect(adminApi.read.mock.calls.filter(([path]) => String(path).startsWith('/ponds?'))).toHaveLength(3)
  })

  it('多公司账号：探测只看当前页面在其公司有权限的基地，不会把用户带到显示“无权限”的基地', async () => {
    const routesWithGateways = [...routes, { path: '/api/iot/admin/v1/gateways', method: 'GET', permission_code: 'gateway:read', surface: 'BACKEND' }]
    const member: AuthenticatedUser = { userId: 'm', displayName: '两家公司成员', roles: ['ORG_ADMIN'], functionAccess: {
      surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'gateway:read', ...routes.map(r => r.permission_code)], route_permissions: routesWithGateways,
      organization_permissions: [
        { organization_id: orgA, surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'gateway:read', ...routes.map(r => r.permission_code)], version: 1, is_company_permission_owner: false },
        // 乙公司：能读网关（塘），但没有检测档案页面的权限
        { organization_id: orgB, surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'gateway:read'], version: 1, is_company_permission_owner: false },
      ] } }
    const sA2 = '10000000-0000-4000-8000-0000000000a2'
    window.history.replaceState(null, '', '/?workspace=inspections')
    adminApi.getSnapshot.mockResolvedValue(snapshot([station(sW, orgA, '武汉水产养殖基地', 3), station(sP, orgB, '乙公司有塘基地', 2), station(sA2, orgA, '甲公司有塘基地', 0)]))
    adminApi.read.mockImplementation(async (path: string) => {
      if (!path.startsWith('/ponds?')) return {}
      const id = new URLSearchParams(path.split('?')[1]).get('station_id')
      return { station_id: id, items: id === sP || id === sA2 ? [pond(id!)] : [], has_more: false, read_only: true }
    })
    adminApi.restoreSession.mockResolvedValue(member)
    render(<App />)
    await screen.findByRole('heading', { name: '检测档案' })
    await waitFor(() => expect(new URLSearchParams(window.location.search).get('station_id')).toBe(sA2))
    expect(adminApi.read.mock.calls.some(([path]) => String(path).includes(sP))).toBe(false)
    expect(screen.getByRole('heading', { name: '检测档案' })).toBeInTheDocument()
    expect(screen.queryByText('当前账号无权查看此模块。')).not.toBeInTheDocument()
  })

  it('前 11 个在用基地都有设备但没有可访问塘、只有第 12 个有塘：落地选中第 12 个', async () => {
    const ids = Array.from({ length: 12 }, (_, i) => `10000000-0000-4000-8000-0000000001${String(i).padStart(2, '0')}`)
    adminApi.getSnapshot.mockResolvedValue(snapshot(ids.map((id, i) => station(id, orgA, `演示基地${i + 1}`, i < 11 ? 2 : 0))))
    adminApi.read.mockImplementation(async (path: string) => {
      if (!path.startsWith('/ponds?')) return {}
      const id = new URLSearchParams(path.split('?')[1]).get('station_id')
      return { station_id: id, items: id === ids[11] ? [pond(ids[11])] : [], has_more: false, read_only: true }
    })
    adminApi.restoreSession.mockResolvedValue(admin)
    render(<App />)
    await screen.findByRole('heading', { name: '运营总览' })
    await waitFor(() => expect(new URLSearchParams(window.location.search).get('station_id')).toBe(ids[11]))
    expect(adminApi.read.mock.calls.filter(([path]) => String(path).startsWith('/ponds?'))).toHaveLength(12)
  })

  it('所有候选都读不到（无权限）时退回原规则，不阻塞页面', async () => {
    adminApi.getSnapshot.mockResolvedValue(snapshot([station(sW, orgA, '武汉水产养殖基地', 3), station(sP, orgA, '有塘基地', 0)]))
    adminApi.read.mockImplementation(async (path: string) => { if (path.startsWith('/ponds?')) throw Object.assign(new Error('FORBIDDEN'), { status: 403 }); return {} })
    adminApi.restoreSession.mockResolvedValue(admin)
    render(<App />)
    expect(await screen.findByRole('heading', { name: '运营总览' })).toBeInTheDocument()
    await waitFor(() => expect(new URLSearchParams(window.location.search).get('station_id')).toBe(sW))
  })
})
