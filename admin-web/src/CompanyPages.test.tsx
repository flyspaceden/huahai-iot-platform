// 各页面的公司跟着顶栏：页面里没有公司下拉框，换公司后读新公司；旧公司迟到的结果作废；加盒子只列顶栏公司的基地。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import App from './App'
import { FarmClient } from './api/farm'
import { resetCompanyNames } from './companyContext'
import { resetCompanySelection } from './companySelection'
import type { AuthenticatedUser } from './types'

const { adminApi, stations, stationOptions } = vi.hoisted(() => ({
  stations: vi.fn(), stationOptions: vi.fn(),
  adminApi: {
    mode: 'api' as const, login: vi.fn(), verifyMfa: vi.fn(), verifyMfaRecovery: vi.fn(), restoreSession: vi.fn(), refreshSession: vi.fn(),
    logout: vi.fn(), changePassword: vi.fn(), getSnapshot: vi.fn(), read: vi.fn(), readPage: vi.fn(), mutate: vi.fn(), clearLocalSession: vi.fn(),
  },
}))
vi.mock('./api', () => ({ adminApi }))
// 这里只考外壳切页，盒子页自己的内容在 devices/ 里考
vi.mock('./devices/DevicesWorkspace', () => ({ DevicesWorkspace: () => <h1>设备</h1> }))
vi.mock('./api/http', async importOriginal => ({ ...await importOriginal<typeof import('./api/http')>(), readOnboardingStations: stations, readStationOptions: stationOptions }))

const orgA = '20000000-0000-4000-8000-00000000000a', orgB = '20000000-0000-4000-8000-00000000000b'
const names: Record<string, string> = { [orgA]: '甲水产公司', [orgB]: '乙渔业公司' }
const baseA = { station_id: '10000000-0000-4000-8000-0000000000a1', station_code: 'A1', name: '甲一基地', organization_id: orgA, status: 'ACTIVE' }
const baseB = { station_id: '10000000-0000-4000-8000-0000000000b1', station_code: 'B1', name: '乙一基地', organization_id: orgB, status: 'ACTIVE' }
const admin: AuthenticatedUser = { userId: 'u1', displayName: '平台人员', roles: ['PLATFORM_SUPER_ADMIN'] }

// AI 会员只给公司成员看，平台人员没有这个页面
const member: AuthenticatedUser = { userId: 'u2', displayName: '两家公司成员', roles: ['ORG_ADMIN'] }

let members: string[], alertsName: Record<string, string>
const request = vi.fn()
const requestedPaths = () => request.mock.calls.map(([path]) => String(path))
const param = (key: string) => new URLSearchParams(window.location.search).get(key)
const topbarCompany = () => within(document.querySelector<HTMLElement>('.topbar')!).getByRole('combobox', { name: '公司' })
const choose = (id: string) => fireEvent.change(topbarCompany(), { target: { value: id } })
const bootstrap = (org: string) => ({
  organization: { organization_id: org, name: names[org] },
  member: { user_id: 'u1', role_code: 'COMPANY_ADMIN', is_reviewer: false, is_company_permission_owner: true, permissions: ['iot.alerts.read'] },
  stations: [], groups: [], units: [], species: [], warehouses: [], feed_products: [], feed_lots: [], business_timezones: {}, capabilities: {},
})
function respond(path: string): unknown {
  if (path.startsWith('/me/companies')) return { items: members.map(id => ({ organization_id: id, name: names[id] })), has_more: false, next_cursor: null }
  const org = path.split('/')[2]
  if (path.endsWith('/bootstrap')) return bootstrap(org)
  if (path.includes('/alerts?')) return { items: [{ alert_id: 'alert-' + org, unit_name: alertsName[org], station_name: '', kind: 'WATER', metric_name: '溶氧', severity: 'WARN', condition: 'ACTIVE', duration_minutes: 1 }], counts: { active: 1, handling: 0, recovered_today: 0 }, next_cursor: null }
  if (path.includes('/device-board')) return { items: [], summary: { NORMAL: 0, DELAYED: 0, OFFLINE: 0, NO_DATA: 0, NOT_INSTALLED: 0, open_orders: 0, scrapped: 0 }, status_labels: {} }
  return { items: [], units: [], has_more: false, next_cursor: null }
}
function renderApp(page: string, company = '', extra = '') {
  window.history.replaceState(null, '', `/?workspace=${page}${company && `&company_id=${company}`}${extra}`)
  return render(<App />)
}

beforeEach(() => {
  resetCompanySelection(); resetCompanyNames(); window.localStorage.clear()
  members = [orgA, orgB]; alertsName = { [orgA]: '甲公司一号塘', [orgB]: '乙公司一号塘' }
  adminApi.restoreSession.mockResolvedValue(admin); adminApi.refreshSession.mockResolvedValue(undefined)
  adminApi.read.mockResolvedValue({ items: [] }); adminApi.readPage.mockResolvedValue({ data: [], nextCursor: null })
  stations.mockReset().mockResolvedValue([baseA, baseB])
  stationOptions.mockReset().mockResolvedValue([baseA, baseB])
  request.mockReset().mockImplementation(async (path: string) => respond(path))
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(request as never)
})
afterEach(() => { vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

it.each(['ponds', 'devices', 'alerts', 'alert-settings', 'people', 'company-settings', 'ai-membership', 'farm'])(
  '%s：页面里没有公司下拉框，换公司后读新公司的数据', async page => {
    if (page === 'ai-membership') adminApi.restoreSession.mockResolvedValue(member)
    renderApp(page, orgA)
    // 外壳登录后会换掉 main，每次重新取
    const inPage = () => within(screen.getByRole('main')).queryByRole('combobox', { name: /公司/ })
    // 第一次加载“更多农事功能”的代码就要将近 1 秒
    await waitFor(() => expect(requestedPaths()).toContain(`/organizations/${orgA}/bootstrap`), { timeout: 5000 })
    expect(inPage()).toBeNull()
    expect(requestedPaths().some(path => path.startsWith(`/organizations/${orgB}/`))).toBe(false)
    choose(orgB)
    await waitFor(() => expect(requestedPaths()).toContain(`/organizations/${orgB}/bootstrap`))
    expect(inPage()).toBeNull()
  })

it('换公司时旧公司的在途请求晚回来，不改顶栏、地址栏和页面', async () => {
  let finish!: (value: unknown) => void
  request.mockImplementation((path: string) => path === `/organizations/${orgA}/bootstrap` ? new Promise(resolve => { finish = resolve }) : Promise.resolve(respond(path)))
  renderApp('alerts', orgA)
  await waitFor(() => expect(finish).toBeTypeOf('function'))
  choose(orgB)
  expect(await screen.findByText(/乙公司一号塘/)).toBeInTheDocument()
  const announced = vi.fn()
  window.addEventListener('huahai-farm-company-changed', announced)
  await act(async () => { finish(bootstrap(orgA)) })
  window.removeEventListener('huahai-farm-company-changed', announced)
  expect(announced).not.toHaveBeenCalled()
  expect(topbarCompany()).toHaveValue(orgB)
  expect(param('company_id')).toBe(orgB)
  expect(screen.getByText(/乙公司一号塘/)).toBeInTheDocument()
  expect(screen.queryByText(/甲公司一号塘/)).toBeNull()
})

const baseOptions = async () => within(await screen.findByRole('combobox', { name: '基地' })).getAllByRole('option').map(option => option.textContent)

it('加盒子只列顶栏公司的基地；换公司回到设备中心', async () => {
  renderApp('add-box', orgA)
  expect(await baseOptions()).toEqual(expect.arrayContaining(['甲一基地']))
  expect(await baseOptions()).not.toContain('乙一基地')
  expect(within(screen.getByRole('main')).queryByRole('combobox', { name: '公司' })).toBeNull()
  choose(orgB)
  await screen.findByRole('heading', { level: 1, name: '设备中心' })
  expect(param('workspace')).toBe('devices')
  expect(param('company_id')).toBe(orgB)
})

it('盒子页换公司：去掉那台盒子，回到设备列表', async () => {
  renderApp('device', orgA, '&device_id=g1')
  await screen.findByRole('heading', { level: 1, name: '设备' })
  choose(orgB)
  await screen.findByRole('heading', { level: 1, name: '设备中心' })
  expect([param('workspace'), param('company_id'), param('device_id')]).toEqual(['devices', orgB, null])
})

it('设备列表和盒子页之间打开、后退，页面跟着地址栏走', async () => {
  renderApp('devices', orgA)
  await screen.findByRole('heading', { level: 1, name: '设备中心' })
  act(() => { window.history.replaceState(null, '', `/?workspace=device&company_id=${orgA}&device_id=g1`); window.dispatchEvent(new Event('huahai-device-changed')) })
  await screen.findByRole('heading', { level: 1, name: '设备' })
  act(() => { window.history.replaceState(null, '', `/?workspace=devices&company_id=${orgA}`); window.dispatchEvent(new PopStateEvent('popstate')) })
  await screen.findByRole('heading', { level: 1, name: '设备中心' })
})

it.each(['add-box', 'add-probe'])('%s 只带基地进来：顶栏跟着基地的公司，不是成员的公司也一样', async page => {
  members = [orgA]
  adminApi.read.mockImplementation(async (path: string) => path === `/organizations/${orgB}` ? { organization_id: orgB, name: names[orgB] } : { items: [] })
  renderApp(page, '', `&station_id=${baseB.station_id}`)
  expect(await baseOptions()).toContain('乙一基地')
  expect(await baseOptions()).not.toContain('甲一基地')
  expect(topbarCompany()).toHaveValue(orgB)
  await waitFor(() => expect(topbarCompany()).toHaveDisplayValue('乙渔业公司'))
  expect(param('company_id')).toBe(orgB)
})

it('加盒子选了不是成员的公司：留在加盒子，顶栏、地址栏和页面都是这家公司', async () => {
  members = [orgA]
  adminApi.read.mockImplementation(async (path: string) => path === `/organizations/${orgB}` ? { organization_id: orgB, name: names[orgB] } : { items: [] })
  renderApp('add-box', orgA, `&station_id=${baseA.station_id}`)
  expect(await baseOptions()).toContain('甲一基地')
  choose(orgB)
  await waitFor(async () => expect(await baseOptions()).toContain('乙一基地'))
  expect(await baseOptions()).not.toContain('甲一基地')
  expect(screen.getByRole('heading', { level: 1, name: '加盒子' })).toBeInTheDocument()
  expect(topbarCompany()).toHaveValue(orgB)
  expect(param('workspace')).toBe('add-box')
  expect(param('company_id')).toBe(orgB)
  expect(param('station_id')).not.toBe(baseA.station_id)
})

it('加盒子：公司是自己的就先打开，不等所有公司的基地；迟到的清单不换公司、不重新挂载', async () => {
  members = [orgA]
  adminApi.read.mockImplementation(async (path: string) => path === `/organizations/${orgB}` ? { organization_id: orgB, name: names[orgB] } : { items: [] })
  // 第一次是外壳读的，页面自己的那次先回来
  let finish!: (rows: unknown) => void
  stations.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  renderApp('add-box', orgA)
  const heading = await screen.findByRole('heading', { level: 1, name: '加盒子' })
  expect(await baseOptions()).toContain('甲一基地')
  fireEvent.change(screen.getByRole('combobox', { name: '基地' }), { target: { value: baseA.station_id } })
  await act(async () => { finish([baseA, baseB]) })
  await waitFor(() => expect(within(topbarCompany()).getAllByRole('option')).toHaveLength(2))
  expect(screen.getByRole('heading', { level: 1, name: '加盒子' })).toBe(heading)
  expect(screen.getByRole('combobox', { name: '基地' })).toHaveValue(baseA.station_id)
  expect(topbarCompany()).toHaveValue(orgA)
  expect(param('company_id')).toBe(orgA)
})

it.each([['add-box', 'gateway', '/gateway-onboardings', '加盒子'], ['add-probe', 'sensor', '/sensors', '加探头']])('打开 %s：外壳和页面合起来每个基地请求只发一遍', async (page, kind, path, title) => {
  const actual = await vi.importActual<typeof import('./api/http')>('./api/http')
  stations.mockImplementation(actual.readOnboardingStations)
  const route = (method: string, permission_code: string) => ({ path: '/api/iot/admin/v1' + path, method, permission_code, surface: 'BACKEND' as const })
  const codes = [kind + ':create', kind + ':read']
  adminApi.restoreSession.mockResolvedValue({ ...admin, functionAccess: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', ...codes], route_permissions: [route('POST', codes[0]), route('GET', codes[1])] } })
  const asked: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    asked.push(url)
    await new Promise(resolve => setTimeout(resolve, 100))
    return new Response(JSON.stringify({ data: { items: [baseA, baseB], has_more: false, next_cursor: null } }))
  }))
  try {
    renderApp(page, orgA)
    expect(await screen.findByRole('heading', { level: 1, name: title })).toBeInTheDocument()
    expect(await baseOptions()).toContain('甲一基地')
    expect(stations.mock.calls.length).toBeGreaterThan(1)
    expect(asked.map(url => new URLSearchParams(url.split('?')[1]).get('for_permission'))).toEqual(codes)
  } finally { vi.unstubAllGlobals() }
})

/* 基地页和塘总览一样用精简外壳，不读管理数据 */
const list = (names: string[]) => names.map((name, index) => ({ station_id: `10000000-0000-4000-8000-0000000000${name === '甲一基地' ? 'a' : 'b'}${index + 1}`, station_code: name, name, status: 'ACTIVE', version: 2, province: null, city: null, district: null, address_detail: null, pond_count: 0, field_count: 0, boxes: null }))
async function stationsApp(company: string, extra = '') {
  const { demoAdapter } = await import('./api/demo')
  const demo = await demoAdapter.getSnapshot()
  adminApi.getSnapshot.mockResolvedValue({ ...demo, stations: [baseA, baseB].map(item => ({ ...demo.stations[0], id: item.station_id, organizationId: item.organization_id, code: item.station_code, name: item.name, organization: names[item.organization_id] })) })
  request.mockImplementation(async (path: string) => {
    const org = path.split('/')[2], items = org === orgA ? list(['甲一基地']) : list(['乙一基地'])
    if (path.endsWith('/bases')) return { items, whole_company: true }
    if (path.includes('/bases/')) return { ...items[0], units: [], groups: [] }
    return respond(path)
  })
  renderApp('stations', company, extra)
}

it('基地只给成员公司：地址栏是别家公司时换成自己的公司', async () => {
  members = [orgA]
  await stationsApp(orgB, `&base_id=${baseB.station_id}`)
  expect(await screen.findByRole('button', { name: '甲一基地' })).toBeInTheDocument()
  expect([param('company_id'), param('base_id')]).toEqual([orgA, null])
  expect(requestedPaths().some(path => path.startsWith(`/organizations/${orgB}/bases`))).toBe(false)
  expect(within(document.querySelector<HTMLElement>('.topbar')!).queryByRole('option', { name: '乙渔业公司' })).toBeNull()
})

it('一家公司都没加入：基地页说明，不一直显示读取中', async () => {
  members = []
  await stationsApp(orgB)
  expect(await screen.findByText('还没有加入任何公司')).toBeInTheDocument()
  expect(screen.queryByText('正在读取公司…')).toBeNull()
})

it('只带 station_id 的旧链接打开那个基地；点菜单“基地”回列表，后退又回到基地', async () => {
  await stationsApp('', `&station_id=${baseB.station_id}`)
  expect(await screen.findByRole('heading', { level: 1, name: '乙一基地' })).toBeInTheDocument()
  expect([param('company_id'), param('base_id'), param('station_id')]).toEqual([orgB, baseB.station_id, null])
  fireEvent.click(within(screen.getByRole('navigation', { name: '主导航' })).getByRole('button', { name: '基地' }))
  expect(await screen.findByRole('heading', { level: 1, name: '基地' })).toBeInTheDocument()
  act(() => window.history.back())
  expect(await screen.findByRole('heading', { level: 1, name: '乙一基地' })).toBeInTheDocument()
})

it('基地列表和基地之间前进后退：不重读管理数据，顶栏不重新挂载', async () => {
  adminApi.getSnapshot.mockClear()
  await stationsApp(orgA)
  fireEvent.click(await screen.findByRole('button', { name: '甲一基地' }))
  expect(await screen.findByRole('heading', { level: 1, name: '甲一基地' })).toBeInTheDocument()
  const topbar = document.querySelector('.topbar')
  act(() => window.history.back())
  expect(await screen.findByRole('heading', { level: 1, name: '基地' })).toBeInTheDocument()
  expect(await screen.findByRole('button', { name: '甲一基地' })).toBeInTheDocument()
  expect(document.querySelector('.topbar')).toBe(topbar)
  expect(adminApi.getSnapshot).not.toHaveBeenCalled()
})

it('前进后退换了公司：整页重新打开，显示那家公司的基地', async () => {
  await stationsApp(orgA)
  expect(await screen.findByRole('button', { name: '甲一基地' })).toBeInTheDocument()
  const topbar = document.querySelector('.topbar')
  act(() => {
    window.history.pushState(null, '', `/?workspace=stations&company_id=${orgB}`)
    window.dispatchEvent(new PopStateEvent('popstate'))
  })
  expect(await screen.findByRole('button', { name: '乙一基地' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '甲一基地' })).toBeNull()
  expect(topbarCompany()).toHaveValue(orgB)
  expect(document.querySelector('.topbar')).not.toBe(topbar)
})

it('首次建档点“去建基地”进基地列表', async () => {
  const { demoAdapter } = await import('./api/demo')
  adminApi.getSnapshot.mockResolvedValue({ ...await demoAdapter.getSnapshot(), stations: [], organizations: [] })
  adminApi.restoreSession.mockResolvedValue(member)
  renderApp('overview', orgA)
  fireEvent.click(await screen.findByRole('button', { name: '去建基地' }))
  expect(await screen.findByRole('heading', { level: 1, name: '基地' })).toBeInTheDocument()
  expect([param('workspace'), param('company_id')]).toEqual(['stations', orgA])
})

it('去建基地后再回运营总览：重新读取管理数据，不显示旧的“去建基地”', async () => {
  const { demoAdapter } = await import('./api/demo')
  const demo = await demoAdapter.getSnapshot()
  adminApi.getSnapshot.mockResolvedValueOnce({ ...demo, stations: [], organizations: [] })
  adminApi.restoreSession.mockResolvedValue(member)
  renderApp('overview', orgA)
  fireEvent.click(await screen.findByRole('button', { name: '去建基地' }))
  await screen.findByRole('heading', { level: 1, name: '基地' })
  let finish!: (value: unknown) => void
  adminApi.getSnapshot.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const nav = within(screen.getByRole('navigation', { name: '主导航' }))
  fireEvent.click(nav.getByRole('button', { name: '首页' }))
  fireEvent.click(nav.getByRole('button', { name: '运营总览' }))
  expect(screen.queryByRole('button', { name: '去建基地' })).toBeNull()
  await act(async () => { finish({ ...demo, stations: [{ ...demo.stations[0], id: baseA.station_id, organizationId: orgA, name: '甲一基地' }] }) })
  expect((await screen.findAllByText(/甲一基地/)).length).toBeGreaterThan(0)
  expect(screen.queryByRole('button', { name: '去建基地' })).toBeNull()
})

it('基地页点“加盒子”进安装向导并带上这个基地，后退回到基地', async () => {
  await stationsApp(orgA)
  const pond = { unit_id: 'u1', group_id: 'g1', unit_type: 'POND', name: '1号塘', code: '1', area_value: '5', area_unit: '亩', status: 'ACTIVE', version: 1, profile_version: 0, cycle_open: false, boxes: [] }
  const answer = request.getMockImplementation()!
  request.mockImplementation(async (path: string) => path.includes('/bases/') ? { ...baseA, version: 2, whole_station: true, groups: [], units: [pond], boxes: null } : answer(path))
  fireEvent.click(await screen.findByRole('button', { name: '甲一基地' }))
  fireEvent.click(await screen.findByRole('link', { name: '给1号塘加盒子' }))
  expect(await screen.findByRole('heading', { level: 1, name: '加盒子' })).toBeInTheDocument()
  expect([param('workspace'), param('company_id'), param('station_id'), param('unit_id'), param('base_id')]).toEqual(['add-box', orgA, baseA.station_id, 'u1', null])
  await waitFor(() => expect(screen.getByRole('combobox', { name: '基地' })).toHaveValue(baseA.station_id))
  act(() => window.history.back())
  expect(await screen.findByRole('heading', { level: 1, name: '甲一基地' })).toBeInTheDocument()
})
