// 顶栏选公司：选哪家、切换、没保存先问、旧链接与基地下拉跟着公司走。
import { useEffect } from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import App from './App'
import CompanyScope from './CompanyScope'
import { FarmClient } from './api/farm'
import { resetCompanyNames } from './companyContext'
import { pickCompany, resetCompanySelection, switchCompany, useMyCompanies, useUnsavedGuard } from './companySelection'
import { resetPondProbe } from './stationScope'
import type { AdminSnapshot, AuthenticatedUser } from './types'

const { adminApi } = vi.hoisted(() => ({
  adminApi: {
    mode: 'api' as const, login: vi.fn(), verifyMfa: vi.fn(), verifyMfaRecovery: vi.fn(), restoreSession: vi.fn(), refreshSession: vi.fn(),
    logout: vi.fn(), changePassword: vi.fn(), getSnapshot: vi.fn(), read: vi.fn(), readPage: vi.fn(), mutate: vi.fn(), clearLocalSession: vi.fn(),
  },
}))
vi.mock('./api', () => ({ adminApi }))
vi.mock('./organizations/OrganizationPage', () => ({ default: () => <h1>公司名单</h1> }))

const orgA = '20000000-0000-4000-8000-00000000000a', orgB = '20000000-0000-4000-8000-00000000000b'
const sA = '10000000-0000-4000-8000-0000000000a1', sB = '10000000-0000-4000-8000-0000000000b1'
const a = { organization_id: orgA, name: '甲水产公司' }, b = { organization_id: orgB, name: '乙渔业公司' }
const admin: AuthenticatedUser = { userId: 'u1', displayName: '平台人员', roles: ['PLATFORM_SUPER_ADMIN'] }
const storageKey = 'huahai.admin.company.u1'
const remember = (id: string) => window.localStorage.setItem(storageKey, id)
const param = (key: string) => new URLSearchParams(window.location.search).get(key)
const station = (id: string, org: typeof a, name: string) => ({ id, organizationId: org.organization_id, code: id.slice(-4), name, organization: org.name, status: 'ACTIVE', source: 'DEVICE', freshness: '刚刚', gatewayCount: 1, sensorCount: 1 })
const snapshot = {
  organizations: [a, b].map(row => ({ id: row.organization_id, name: row.name, status: 'ACTIVE', source: 'DEVICE' })),
  stations: [station(sA, a, '甲一基地'), station(sB, b, '乙一基地')],
  gateways: [], sensors: [], approvals: [], advice: [], feedingPlans: [], audit: [], identityUsers: [], batches: [], inspections: [], telemetry: [], ingressMessages: [], securityAlerts: [], telemetryCorrections: [], protocolMetrics: [], protocolChanges: [], systemHealth: [], adminJobs: [], recoveryIntegrations: [],
  moduleAvailability: { gateways: true, sensors: true, approvals: true, advice: true, feeding: true, audit: true, identity: false, batches: true, inspections: true, telemetry: true, ingress: false, security: true, corrections: true, protocol: true, health: true, recovery: true },
} as unknown as AdminSnapshot

let companies = [a, b]
beforeEach(() => {
  companies = [a, b]
  resetCompanySelection(); resetCompanyNames(); resetPondProbe(); window.localStorage.clear()
  adminApi.restoreSession.mockResolvedValue(admin); adminApi.refreshSession.mockResolvedValue(undefined)
  adminApi.getSnapshot.mockReset().mockResolvedValue(snapshot); adminApi.read.mockResolvedValue({}); adminApi.readPage.mockResolvedValue({ data: [], nextCursor: null })
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => ({ items: path.startsWith('/me/companies') ? companies : [], has_more: false, next_cursor: null }) as never)
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); window.localStorage.clear(); window.history.replaceState(null, '', '/') })

it('地址栏的公司优先，其次上次用的，再次第一家；不属于自己的不认', () => {
  expect(pickCompany([a, b], b.organization_id, a.organization_id)).toBe(b.organization_id)
  expect(pickCompany([a, b], '', b.organization_id)).toBe(b.organization_id)
  expect(pickCompany([a, b], 'other', null)).toBe(a.organization_id)
  expect(pickCompany([], 'other', 'other')).toBe('')
})

it('一家公司只显示名字，多家是下拉框，平台页面固定“全部公司”', async () => {
  companies = [a]
  adminApi.getSnapshot.mockResolvedValue({ ...snapshot, stations: [snapshot.stations[0]] })
  window.history.replaceState(null, '', '/?workspace=inspections')
  const one = render(<App />)
  expect(await screen.findByText('公司：甲水产公司')).toBeInTheDocument()
  expect(screen.queryByRole('combobox', { name: '公司' })).toBeNull()
  one.unmount()

  companies = [a, b]
  adminApi.getSnapshot.mockResolvedValue(snapshot)
  const many = render(<App />)
  const company = await screen.findByRole('combobox', { name: '公司' })
  expect(company).toBeEnabled()
  expect(within(company).getAllByRole('option').map(option => option.textContent)).toEqual(['甲水产公司', '乙渔业公司'])
  many.unmount()

  window.history.replaceState(null, '', '/?workspace=organizations')
  render(<App />)
  await screen.findByRole('heading', { name: '公司名单' })
  expect(screen.getByRole('combobox', { name: '公司' })).toHaveDisplayValue('全部公司')
  expect(screen.getByRole('combobox', { name: '公司' })).toBeDisabled()
})

/** 列出读到的公司。 */
function Listed() { return <ul>{useMyCompanies().companies.map((company, index) => <li key={index}>{company.name}</li>)}</ul> }

/** 记录挂载次数的页面；dirty 时登记“没保存”。 */
function Page({ onMount, dirty = false }: { onMount: () => void; dirty?: boolean }) {
  useUnsavedGuard(dirty)
  useEffect(onMount, [onMount])
  return <p>页面内容</p>
}

it('切公司：写地址栏、记住、去掉旧基地参数、页面重新挂载', async () => {
  window.history.replaceState(null, '', `/?workspace=stations&company_id=${orgA}&base_id=${sA}&station_id=${sA}`)
  const mounted = vi.fn()
  render(<CompanyScope><Page onMount={mounted} /></CompanyScope>)
  await screen.findByText('页面内容')
  act(() => { expect(switchCompany(orgB, 'u1')).toBe(true) })
  expect(param('company_id')).toBe(orgB)
  expect(param('base_id')).toBeNull()
  expect(param('station_id')).toBeNull()
  expect(param('workspace')).toBe('stations')
  expect(window.localStorage.getItem(storageKey)).toBe(orgB)
  expect(mounted).toHaveBeenCalledTimes(2)
})

it('有没保存的内容时先问，取消就不切', async () => {
  window.history.replaceState(null, '', `/?company_id=${orgA}`)
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false), mounted = vi.fn()
  render(<CompanyScope><Page onMount={mounted} dirty /></CompanyScope>)
  await screen.findByText('页面内容')
  act(() => { expect(switchCompany(orgB, 'u1')).toBe(false) })
  expect(confirm).toHaveBeenCalledWith('还有没保存的内容，确定切换公司吗？')
  expect(param('company_id')).toBe(orgA)
  expect(mounted).toHaveBeenCalledTimes(1)
})

it('只有 station_id 的旧链接选到那个基地所属的公司', async () => {
  remember(orgA)
  window.history.replaceState(null, '', `/?workspace=telemetry&station_id=${sB}`)
  render(<App />)
  expect(await screen.findByRole('combobox', { name: '公司' })).toHaveValue(orgB)
  expect(param('station_id')).toBe(sB)
})

it('基地下拉框只列顶栏公司的基地', async () => {
  window.history.replaceState(null, '', `/?workspace=telemetry&company_id=${orgA}`)
  render(<App />)
  const bases = async () => within(await screen.findByLabelText('当前基地')).getAllByRole('option').map(option => option.textContent)
  await screen.findByRole('combobox', { name: '公司' })
  expect(await bases()).toEqual(['甲一基地'])
  fireEvent.change(screen.getByRole('combobox', { name: '公司' }), { target: { value: orgB } })
  await waitFor(() => expect(param('station_id')).toBe(sB))
  expect(await bases()).toEqual(['乙一基地'])
  expect(param('company_id')).toBe(orgB)
})

it('能看基地但不是成员的公司：基地页面能选它，旧链接不被改写；农事页面落回成员公司', async () => {
  companies = [a]
  adminApi.restoreSession.mockResolvedValue({ ...admin, roles: ['ORG_ADMIN'] })
  window.history.replaceState(null, '', `/?workspace=telemetry&station_id=${sB}`)
  const page = render(<App />)
  const company = await screen.findByRole('combobox', { name: '公司' })
  const bases = () => within(screen.getByLabelText('当前基地')).getAllByRole('option').map(option => option.textContent)
  expect(company).toHaveValue(orgB)
  expect(within(company).getAllByRole('option').map(option => option.textContent)).toEqual(['甲水产公司', '乙渔业公司'])
  await waitFor(() => expect(bases()).toEqual(['乙一基地']))
  expect(param('station_id')).toBe(sB)
  fireEvent.change(company, { target: { value: orgA } })
  await waitFor(() => expect(bases()).toEqual(['甲一基地']))
  fireEvent.change(screen.getByRole('combobox', { name: '公司' }), { target: { value: orgB } })
  await waitFor(() => expect(bases()).toEqual(['乙一基地']))
  expect(window.localStorage.getItem(storageKey)).toBe(orgA)
  page.unmount()

  window.history.replaceState(null, '', `/?workspace=ponds&company_id=${orgB}&station_id=${sB}`)
  render(<App />)
  await waitFor(() => expect(param('company_id')).toBe(orgA))
  expect(param('station_id')).toBeNull()
  expect(window.localStorage.getItem(storageKey)).toBe(orgA)
})

it('公司列表比基地资料慢：读完前不显示也不写入别家公司的基地', async () => {
  let finish!: () => void
  const slow = new Promise<void>(resolve => { finish = resolve })
  vi.mocked(FarmClient.prototype.request).mockImplementation(async (path: string) => { if (path.startsWith('/me/companies')) await slow; return { items: companies, has_more: false, next_cursor: null } as never })
  window.localStorage.setItem('huahai.admin.station.u1', sA)
  window.history.replaceState(null, '', `/?workspace=inspections&company_id=${orgB}`)
  render(<App />)
  await waitFor(() => expect(adminApi.getSnapshot).toHaveBeenCalled())
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 50)) })
  expect(param('station_id')).toBeNull()
  expect(screen.queryByText('甲一基地')).toBeNull()
  await act(async () => finish())
  await waitFor(() => expect(param('station_id')).toBe(sB))
})

it('地址栏的公司不属于自己：换成自己的公司，并去掉旧公司的参数', async () => {
  window.history.replaceState(null, '', `/?workspace=inspections&company_id=other&base_id=${sB}&people_member_id=m1&station_id=${sB}`)
  render(<App />)
  await waitFor(() => expect(param('company_id')).toBe(orgA))
  expect(param('base_id')).toBeNull()
  expect(param('people_member_id')).toBeNull()
  await waitFor(() => expect(param('station_id')).toBe(sA))
})

type CompanyPage = { items: unknown; has_more: boolean; next_cursor: string | null }
const respondCompanies = (pageAt: (index: number) => CompanyPage) => {
  let index = 0
  vi.mocked(FarmClient.prototype.request).mockImplementation(async (path: string) => (path.startsWith('/me/companies') ? pageAt(index++) : { items: [], has_more: false, next_cursor: null }) as never)
}
it.each<[string, (index: number) => CompanyPage]>([
  ['列表不是数组', () => ({ items: null, has_more: false, next_cursor: null })],
  ['有一条没有名字', () => ({ items: [a, { organization_id: orgB }], has_more: false, next_cursor: null })],
  ['有一条没有编号', () => ({ items: [a, { name: b.name }], has_more: false, next_cursor: null })],
  ['还有下一页却没有游标', () => ({ items: [a], has_more: true, next_cursor: null })],
  ['游标重复', () => ({ items: [a], has_more: true, next_cursor: 'same' })],
  ['页数超过上限', index => ({ items: [a], has_more: true, next_cursor: `c${index}` })],
])('公司列表读不全（%s）：显示没有读取成功，不改地址栏的公司', async (_case, pageAt) => {
  respondCompanies(pageAt)
  window.history.replaceState(null, '', `/?workspace=company-settings&company_id=${orgB}`)
  adminApi.restoreSession.mockResolvedValue({ ...admin, roles: ['ORG_ADMIN'] })
  render(<App />)
  expect(await screen.findByText('公司没有读取成功')).toBeInTheDocument()
  expect(param('company_id')).toBe(orgB)
})

it('公司列表第一次没读到，点重试后读全各页，重复的公司只留一家', async () => {
  respondCompanies(index => index === 0 ? { items: null, has_more: false, next_cursor: null }
    : index === 1 ? { items: [a], has_more: true, next_cursor: 'next' } : { items: [a, b], has_more: false, next_cursor: null })
  window.history.replaceState(null, '', `/?workspace=company-settings&company_id=${orgB}`)
  render(<><CompanyScope><p>页面内容</p></CompanyScope><Listed /></>)
  fireEvent.click(await screen.findByRole('button', { name: /重试|重新/ }))
  expect(await screen.findByText('页面内容')).toBeInTheDocument()
  expect(screen.getByRole('list').textContent).toBe('甲水产公司乙渔业公司')
  expect(param('company_id')).toBe(orgB)
})
