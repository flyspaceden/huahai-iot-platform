// 往盒子里写程序时离开：点菜单、浏览器后退、退出登录都先问；留下就接着写，装完自己去加探头不问。
import { webcrypto } from 'node:crypto'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { MockInstance } from 'vitest'
import App from './App'
import { FarmClient } from './api/farm'
import { resetCompanyNames } from './companyContext'
import { resetCompanySelection } from './companySelection'
import { ids } from './test/devicesMock'
import type { AuthenticatedUser } from './types'

const { adminApi, choosePort } = vi.hoisted(() => ({
  choosePort: vi.fn(),
  adminApi: {
    mode: 'api' as const, login: vi.fn(), verifyMfa: vi.fn(), verifyMfaRecovery: vi.fn(), restoreSession: vi.fn(), refreshSession: vi.fn(),
    logout: vi.fn(), changePassword: vi.fn(), getSnapshot: vi.fn(), read: vi.fn(), readPage: vi.fn(), mutate: vi.fn(), clearLocalSession: vi.fn(),
  },
}))
vi.mock('./api', () => ({ adminApi }))
vi.mock('./gatewaySerial', () => ({ GatewaySerial: { supported: () => true, choosePort } }))
vi.mock('./devices/DevicesWorkspace', () => ({ DevicesWorkspace: () => <h1>设备</h1> }))

const ED1 = { hardware: 'ED1-V2', vendor_firmware: '2.1.6', display_name: 'ED1 V2', network_mode: 'LTE', uid_source: 'UNIQUE_ID', bus_ids: ['rs485-1'], uname_machine: 'ED1 TEST', min_free_bytes: 1, bundle_id: 'new', version: '2.2.0', latest: true }
const route = (path: string) => ({ path: '/api/iot/admin/v1' + path, method: 'POST', permission_code: path === '/sensors' ? 'sensor:create' : 'gateway:create', surface: 'BACKEND' as const })
const codes = ['surface.backend.access', 'gateway:create', 'sensor:create']
const user: AuthenticatedUser = { userId: 'u1', displayName: '设备员', roles: ['VIEWER'], functionAccess: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: codes, route_permissions: [route('/gateway-onboardings'), route('/sensors')],
  organization_permissions: [{ organization_id: ids.org, surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: codes, version: 1, is_company_permission_owner: false }] } }
const unit = { unit_id: ids.unit, group_id: 'g', unit_type: 'POND', name: '1 号塘', code: '1', status: 'ACTIVE', boxes: [] }
const base = { station_id: ids.station, station_code: 'S', name: '甲基地', status: 'ACTIVE', pond_count: 1, field_count: 0, units: [unit] }
const address = `/?workspace=add-box&company_id=${ids.org}&station_id=${ids.station}&unit_id=${ids.unit}`

let server: Record<string, unknown> | null, steps: string[], written: () => void, close: ReturnType<typeof vi.fn>, confirm: MockInstance<typeof window.confirm>
beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto); sessionStorage.clear(); localStorage.clear(); resetCompanySelection(); resetCompanyNames()
  server = null; steps = []; close = vi.fn(async () => {})
  const serial = { connected: true, onLost: null, activate: vi.fn(async () => serial), identify: vi.fn(async () => ED1.uname_machine), tryWifi: vi.fn(), close,
    probe: vi.fn(async () => ({ hardware: ED1.hardware, vendor_firmware: '2.1.6', uid: 'abcdef123456', free_bytes: 1_000_000, existing_identity: false, marker: null, identity_session: null })),
    install: vi.fn(() => new Promise<void>(resolve => { steps.push('write'); written = resolve })) }
  choosePort.mockReset().mockResolvedValue(serial)
  adminApi.restoreSession.mockResolvedValue(user); adminApi.refreshSession.mockResolvedValue(undefined); adminApi.logout.mockReset().mockResolvedValue(undefined)
  adminApi.read.mockReset().mockImplementation(async (path: string) => path.startsWith('/gateway-install-bundles') ? [ED1] : path.startsWith('/gateway-onboardings/') ? { ...server } : server ? [{ ...server }] : [])
  const move = (phase: string) => { server = { ...server, phase, version: Number(server!.version) + 1 }; return { ...server } }
  adminApi.mutate.mockReset().mockImplementation(async (path: string) => {
    const step = path.split('?')[0].split('/').at(-1)!
    steps.push(step)
    if (step === 'lookup') return { state: 'NEW' }
    if (step === 'gateway-onboardings') return server = { id: ids.session, gateway_id: ids.box, station_id: ids.station, unit_id: ids.unit, control_eligible: false, assignment_basis: 'REGISTERED_PLAN', initial_access: true, name: '1 号塘盒子', install_position: '', phase: 'DRAFT', version: 1, error_code: null, expires_at: '2099-01-01T00:00:00Z' }
    if (step === 'probe') return move('DETECTED')
    if (step === 'prepare') return move('INSTALL_READY')
    if (step === 'delivery') return { session: move('INSTALLING'), installation: {} }
    return move('WAITING_DEVICE')
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => (path.startsWith('/me/companies') ? { items: [{ organization_id: ids.org, name: '甲公司' }], has_more: false, next_cursor: null }
    : path.endsWith('/bootstrap') ? { organization: { organization_id: ids.org, name: '甲公司' }, member: { permissions: ['collection.deploy'] }, units: [], stations: [] }
      : path.endsWith('/bases') ? { items: [base] } : path.includes('/bases/') ? base : { items: [], has_more: false, next_cursor: null }) as never)
  confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
})
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })

/** 从设备页点“加盒子”过来，一直装到正在写程序。 */
async function writing() {
  window.history.pushState(null, '', `/?workspace=devices&company_id=${ids.org}`)
  window.history.pushState(null, '', address)
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: '连接盒子' }, { timeout: 5000 }))
  fireEvent.click(await screen.findByRole('button', { name: '安装' }))
  await waitFor(() => expect(steps.at(-1)).toBe('write'))
  close.mockClear()
}
const leave = {
  点菜单: () => { fireEvent.click(within(screen.getByRole('navigation', { name: '主导航' })).getByRole('button', { name: '设备' })) },
  浏览器后退: () => { window.history.back() },
  退出登录: () => { fireEvent.click(screen.getByRole('button', { name: '退出' })) },
}
const ways = Object.keys(leave) as Array<keyof typeof leave>

it.each(ways)('%s：选留下，地址不变、历史不变，写入接着做完', async way => {
  await writing()
  const length = window.history.length
  leave[way]()
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1))
  expect(String(confirm.mock.calls[0][0])).toContain('还有没保存的内容')
  expect(window.location.pathname + window.location.search).toBe(address)
  expect(window.history.length).toBe(length)
  expect(close).not.toHaveBeenCalled()
  expect(adminApi.logout).not.toHaveBeenCalled()
  await act(async () => written())
  await waitFor(() => expect(steps.at(-1)).toBe('installation-report'))
})

it.each(ways)('%s：选离开就离开，只问一次', async way => {
  confirm.mockReturnValue(true)
  await writing()
  leave[way]()
  if (way === '退出登录') await waitFor(() => expect(adminApi.logout).toHaveBeenCalledTimes(1))
  else expect(await screen.findByRole('heading', { level: 1, name: '设备' })).toBeInTheDocument()
  await waitFor(() => expect(screen.queryByRole('heading', { name: '加盒子' })).toBeNull())
  expect(confirm).toHaveBeenCalledTimes(1)
})

it('留下以后再后退、选离开：回到原来那一页', async () => {
  await writing()
  leave.浏览器后退()
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1))
  confirm.mockReturnValue(true)
  leave.浏览器后退()
  expect(await screen.findByRole('heading', { level: 1, name: '设备' })).toBeInTheDocument()
  expect(window.location.search).toBe(`?workspace=devices&company_id=${ids.org}`)
})

it('写入途中关标签页或点“基地大屏”，浏览器会先问', async () => {
  await writing()
  expect(window.dispatchEvent(new Event('beforeunload', { cancelable: true }))).toBe(false)
})

it('装完点“加探头”不问', async () => {
  await writing()
  await act(async () => written())
  await waitFor(() => expect(steps.at(-1)).toBe('installation-report'))
  server = { ...server, phase: 'READY', version: 99 }
  fireEvent.click(await screen.findByRole('button', { name: '加探头' }, { timeout: 8000 }))
  expect(new URLSearchParams(window.location.search).get('workspace')).toBe('add-probe')
  expect(confirm).not.toHaveBeenCalled()
}, 12000)
