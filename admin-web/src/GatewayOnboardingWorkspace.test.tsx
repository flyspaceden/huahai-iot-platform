// 装盒子的规则：登记不会多出一台、版本和编号原样重发、停下后不再往下写、串口什么时候放开。
import { StrictMode } from 'react'
import { webcrypto } from 'node:crypto'
import { act, fireEvent, render as renderPlain, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { PermissionContext } from './PermissionContext'
import { gatewayCreateStorageKey } from './gatewayOnboardingRecovery'
import Harness from './test/OnboardingHarness'
import { renderPond as render, PondTestBoundary, testUnit } from './test/pondScope'
import type { Station } from './types'

const { read, mutate, select, serial } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn(), select: vi.fn(), serial: { connected: true, activate: vi.fn(), identify: vi.fn(), probe: vi.fn(), install: vi.fn(), close: vi.fn() } }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
vi.mock('./gatewaySerial', () => ({ GatewaySerial: { supported: () => true, choosePort: select } }))

const bundle = { hardware: 'ED1-V2', vendor_firmware: '2.1.6', display_name: 'ED1 V2', network_mode: 'LTE', uid_source: 'UNIQUE_ID', bus_ids: ['rs485-1'], uname_machine: 'HaaS506-ED1 module V2.1.6 with ESP32S3', min_free_bytes: 524288, bundle_id: 'bundle-1', version: '1.1.0', latest: true }
const station = { id: 'station-1', code: 'S1', name: '甲基地', organizationId: 'org-1' } as Station
const base = { unit_id: testUnit, control_eligible: false, assignment_basis: 'REGISTERED_PLAN', id: 'session-1', gateway_id: 'gw-1', station_id: 'station-1', name: '新盒子', install_position: '', phase: 'DRAFT', version: 1, error_code: null, ready_at: null, initial_access: true }
type Session = typeof base
const scope = { accountId: 'operator-1', organizationId: 'org-1', stationId: 'station-1', unitId: testUnit }
const recordKey = gatewayCreateStorageKey(scope)
const offline = { reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' }

/** 后台的样子。lose：这一步做成了但回应丢了；drop：这一步没送到；gate：这一步先不回。 */
let server: { session: Session | null; offline: boolean; lose: string; drop: string; closed: boolean; deliveryExpired: boolean; preparing: boolean; gate: Record<string, Promise<unknown>>; replies: Map<string, unknown> }
const list = (path: string) => !path.includes('session-1?')
beforeEach(() => {
  sessionStorage.clear(); vi.clearAllMocks(); vi.stubGlobal('crypto', webcrypto)
  server = { session: null, offline: false, lose: '', drop: '', closed: false, deliveryExpired: false, preparing: false, gate: {}, replies: new Map() }
  serial.connected = true
  select.mockReset().mockResolvedValue(serial)
  serial.activate.mockReset().mockImplementation(async (assertCurrent?: () => void) => { assertCurrent?.(); return serial })
  serial.identify.mockReset().mockResolvedValue(bundle.uname_machine)
  serial.probe.mockReset().mockResolvedValue({ hardware: 'ED1-V2', vendor_firmware: '2.1.6', uid: 'abcdef123456', free_bytes: 1000000, existing_identity: false })
  serial.install.mockReset().mockResolvedValue(undefined)
  serial.close.mockReset().mockResolvedValue(undefined)
  read.mockReset().mockImplementation(async (path: string) => {
    if (server.offline) throw offline
    if (path.startsWith('/gateway-install')) return [bundle]
    return list(path) ? server.session ? [server.session] : [] : server.session
  })
  mutate.mockReset().mockImplementation(async (path: string, _method: string, body: Record<string, unknown>, options: { idempotencyKey: string }) => {
    const step = path.split('?')[0].split('/').at(-1)!
    if (step === 'lookup') return server.session && server.session.phase !== 'DRAFT' ? { state: 'IN_PROGRESS_MINE', session_id: 'session-1', unit_id: testUnit } : { state: 'NEW' }
    await server.gate[step]
    if (server.closed) throw { reasonCode: 'ONBOARDING_SESSION_CLOSED' }
    if (server.drop === step) { server.drop = ''; throw offline }
    if (server.deliveryExpired && step === 'delivery' && server.replies.has(options.idempotencyKey)) throw { reasonCode: 'ONBOARDING_DELIVERY_EXPIRED' }
    if (!server.replies.has(options.idempotencyKey)) {
      if (step === 'gateway-onboardings') server.session = { ...base, name: String(body.name) }
      else {
        if (body.expected_version !== server.session!.version) throw { reasonCode: 'VERSION_CONFLICT' }
        const phase = ({ probe: 'DETECTED', prepare: server.preparing ? 'PROVISIONING' : 'INSTALL_READY', delivery: 'INSTALLING', 'installation-report': 'WAITING_DEVICE', cancel: 'CANCEL_PENDING' } as Record<string, string>)[step]
        server.session = { ...server.session!, phase, version: server.session!.version + 1 }
      }
      server.replies.set(options.idempotencyKey, step === 'delivery' ? { session: server.session, installation: {} } : server.session)
    }
    if (server.lose === step) { server.lose = ''; throw offline }
    return server.replies.get(options.idempotencyKey)
  })
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

const route = (path: string, method: string, permission_code: string) => ({ path: '/api/iot/admin/v1' + path, method, permission_code, surface: 'BACKEND' })
const routes = [route('/gateway-onboardings', 'POST', 'gateway:create'), route('/gateway-onboardings', 'GET', 'gateway:read'), route('/gateways/{gateway_id}', 'PATCH', 'gateway:update')]
const only = (...codes: string[]) => ({ surface_mode: 'BACKEND_AND_SCREEN' as const, effective_permissions: ['surface.backend.access', ...codes], route_permissions: routes })
/** 默认是只有“新增盒子”权限的人。 */
const page = (codes = ['gateway:create']) => render(<PermissionContext.Provider value={only(...codes)}><Harness station={station} roles={['VIEWER']} accountId="operator-1" /></PermissionContext.Provider>)
const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const sent = (step: string) => mutate.mock.calls.filter(([path]) => path.split('?')[0].endsWith('/' + step))
const at = (text: string, timeout = 6000) => screen.findByText('状态：' + text, {}, { timeout })
const loaded = () => waitFor(() => expect(screen.queryByText('记录：读取中')).not.toBeInTheDocument())
const called = (name: string) => fireEvent.change(screen.getByLabelText('名称'), { target: { value: name } })
async function connected(phase = server.session?.phase ?? '未登记') { await loaded(); press('连接'); await at(phase + '|闲|已连接') }

// —— 登记
it('登记成功但回应丢了、又刷新了页面：只按原内容原编号确认，不多出一台，也不自动碰盒子', async () => {
  const first = page(); await connected(); server.lose = 'gateway-onboardings'; called('恢复同一只盒子'); press('安装')
  await screen.findByText('上次登记：恢复同一只盒子'); await at('未登记|闲|已连接')
  const original = sent('gateway-onboardings')[0]
  expect(original[2]).toEqual({ station_id: 'station-1', unit_id: testUnit, name: '恢复同一只盒子', install_position: '', serial_no: null })
  first.unmount(); server.session = null; select.mockClear()
  page(); expect(await screen.findByText('上次登记：恢复同一只盒子')).toBeInTheDocument()
  expect(select).not.toHaveBeenCalled(); expect(sent('gateway-onboardings')).toHaveLength(1)
  server.session = { ...base, name: '恢复同一只盒子' }
  await connected('未登记'); called('后来改的名称'); press('安装'); await at('WAITING_DEVICE|闲|未连接')
  expect(sent('gateway-onboardings')[1]).toEqual(original)
  expect(server.replies.size).toBe(5)
  expect(sessionStorage.getItem(recordKey)).toBeNull()
})
it('恢复记录存不下就不登记；记录坏了不清掉、也不另外登记', async () => {
  const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked') })
  const first = page(); await connected(); press('安装')
  expect(await screen.findByRole('alert')).toHaveTextContent('恢复记录暂不能保存，本次未提交')
  expect(sent('gateway-onboardings')).toHaveLength(0); first.unmount(); set.mockRestore()
  sessionStorage.setItem(recordKey, '{')
  page(); await connected(); press('安装'); await at('未登记|闲|已连接')
  expect((await screen.findAllByText(/上次盒子创建记录无法核对/)).length).toBeGreaterThan(0)
  expect(sent('gateway-onboardings')).toHaveLength(0); expect(sessionStorage.getItem(recordKey)).toBe('{')
})
it('登记的回执核对不上：不往下检测和写盒子，再点仍用原编号', async () => {
  page(); await connected()
  mutate.mockResolvedValueOnce({ ...base, version: 0 }); press('安装')
  expect(await screen.findByRole('alert')).toHaveTextContent('接入回执尚未核实'); await at('未登记|闲|已连接')
  expect(sent('probe')).toHaveLength(0)
  press('安装'); await at('WAITING_DEVICE|闲|未连接')
  expect(sent('gateway-onboardings')[1]).toEqual(sent('gateway-onboardings')[0])
})

// —— 权限和名单
it('只有新增权限：每一步都走“本人初次安装”的入口，检测带当前版本', async () => {
  page(); await connected(); press('安装'); await at('WAITING_DEVICE|闲|未连接')
  for (const step of ['probe', 'prepare', 'delivery', 'installation-report']) expect(new URL(sent(step)[0][0], 'http://local').searchParams.get('initial')).toBe('true')
  expect(sent('probe')[0][2]).toMatchObject({ expected_version: 1, hardware: 'ED1-V2' })
  expect(sent('probe')[0][3]).toMatchObject({ version: 1 })
})
it('没有新增权限：不能连接，也不去读“本人初次安装”的名单', async () => {
  server.session = base; page(['gateway:read', 'gateway:update']); await loaded()
  expect(screen.getByRole('button', { name: '连接' })).toBeDisabled()
  expect(read.mock.calls.some(([path]) => path.includes('initial=true'))).toBe(false)
})
it('两份名单里的同一条只算一次；本人名单里没有证明是本人的就不显示', async () => {
  server.session = base
  const first = page(['gateway:create', 'gateway:read']); expect(await screen.findByText('记录：DRAFT')).toBeInTheDocument(); first.unmount()
  server.session = { ...base, initial_access: undefined as never }
  page(); expect(await screen.findByRole('alert')).toHaveTextContent('接入会话归属核验未通过')
  expect(screen.getByText('记录：没有')).toBeInTheDocument()
})

// —— 读取进度
it('读取失败后读到了就清掉读取错误；没解决的串口错误还在', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  const poll = () => act(async () => { await vi.advanceTimersByTimeAsync(5000) })
  select.mockRejectedValueOnce(new DOMException('TEST_ONLY_SERIAL_DENIED', 'SecurityError'))
  page(); await loaded(); press('连接'); await screen.findByText(/浏览器未允许访问盒子串口/)
  server.offline = true; await poll(); expect(await screen.findByText(/网络后重试/)).toBeInTheDocument()
  server.offline = false; await poll(); await waitFor(() => expect(screen.queryByText(/网络后重试/)).not.toBeInTheDocument())
  expect(screen.getByText(/浏览器未允许访问盒子串口/)).toBeInTheDocument()
})
it('上一次还没读完就不叠加读取；中间写过东西，读完再读一次新的', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  page(); await connected()
  const pending: Array<(value: unknown) => void> = []
  const answer = read.getMockImplementation()!
  read.mockImplementation((path: string) => path.startsWith('/gateway-onboardings?') ? new Promise(resolve => { pending.push(resolve) }) : answer(path))
  await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
  expect(pending).toHaveLength(1)
  press('安装'); await at('WAITING_DEVICE|闲|未连接'); expect(pending).toHaveLength(1)
  await act(async () => pending[0]([])); await waitFor(() => expect(pending).toHaveLength(2))
  await act(async () => pending[1]([server.session]))
  expect(await screen.findByText('记录：WAITING_DEVICE')).toBeInTheDocument()
})
it('开发环境重复挂载：前一次的读取晚回来，不影响这一次的', async () => {
  vi.useFakeTimers()
  const pending: Array<(value: unknown) => void> = []; read.mockImplementation(() => new Promise(resolve => { pending.push(resolve) }))
  renderPlain(<StrictMode><PondTestBoundary><PermissionContext.Provider value={only('gateway:create')}><Harness station={station} roles={['VIEWER']} /></PermissionContext.Provider></PondTestBoundary></StrictMode>)
  await act(async () => {}); expect(pending).toHaveLength(2)
  await act(async () => pending[0]([])); await act(async () => { await vi.advanceTimersByTimeAsync(6000) })
  expect(pending).toHaveLength(2); await act(async () => pending[1]([base]))
  expect(screen.getByText('记录：DRAFT')).toBeInTheDocument()
})

// —— 串口
it.each([
  ['choose', 'SecurityError', 'Blocked by permissions policy', '浏览器未允许访问盒子串口', ''],
  ['activate', 'NetworkError', 'Device disappeared', '盒子连接已中断', ''],
  ['activate', 'InvalidStateError', 'Failed to open serial port', '盒子连接已中断', ''],
  ['choose', 'Error', 'Unexpected native failure', '操作结果尚未确认', ''],
  ['choose', 'Error', 'Unexpected underlying failure', '操作结果尚未确认', 'constructor'],
])('串口 %s 报 %s：页面说中文，不露原文', async (step, name, message, expected, code) => {
  const original = Object.assign(new Error(message), { name, ...(code ? { reasonCode: code } : {}) })
  ;(step === 'choose' ? select : serial.activate).mockRejectedValueOnce(original)
  page(); await loaded(); press('连接')
  expect(await screen.findByRole('alert')).toHaveTextContent(expected)
  expect(screen.getByRole('alert')).not.toHaveTextContent(message)
  expect(mutate).not.toHaveBeenCalled(); expect(serial.probe).not.toHaveBeenCalled()
})
it('没选到串口单独说，重新选就收起', async () => {
  select.mockRejectedValueOnce(new Error('未选择盒子串口', { cause: new DOMException('No port selected by the user.', 'NotFoundError') }))
  page(); await loaded(); press('连接'); await screen.findByText('没选到串口'); await at('未登记|闲|未连接')
  press('连接'); expect(screen.queryByText('没选到串口')).not.toBeInTheDocument(); await at('未登记|闲|已连接')
})
it('安装程序名单没读到：说明原因，不打断盒子现在的程序', async () => {
  page(); await loaded(); server.offline = true; press('连接')
  expect(await screen.findByText('安装程序名单没有读到，请再连接一次。')).toBeInTheDocument()
  expect(serial.activate).not.toHaveBeenCalled()
})
it('检测到一半换了基地：立即放开串口，迟到的结果不算', async () => {
  let finish!: (value: unknown) => void; serial.probe.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const view = render(<Harness station={station} roles={['ORG_ADMIN']} />); await loaded(); press('连接')
  await waitFor(() => expect(serial.probe).toHaveBeenCalled())
  view.rerender(<Harness station={{ ...station, id: 'station-2', name: '乙基地' }} roles={['ORG_ADMIN']} />)
  await act(async () => finish({ hardware: 'ED1-V2', vendor_firmware: '2.1.6' }))
  expect(serial.close).toHaveBeenCalled(); expect(mutate).not.toHaveBeenCalled(); expect(screen.getByText('状态：未登记|闲|未连接')).toBeInTheDocument()
})

// —— 写盒子
it('装完以后等上线只读进度，再点也不重写', async () => {
  let guard!: () => void; serial.activate.mockImplementation(async (assert: () => void) => { guard = assert; assert(); return serial })
  serial.install.mockImplementation(async () => { guard() }); server.preparing = true
  page(); await connected(); press('安装'); await waitFor(() => expect(sent('prepare')).toHaveLength(1))
  server.session = { ...server.session!, phase: 'INSTALL_READY', version: server.session!.version + 1 }
  await at('WAITING_DEVICE|闲|未连接')
  const writes = mutate.mock.calls.length; press('安装'); await act(async () => {})
  expect(mutate).toHaveBeenCalledTimes(writes); expect(serial.install).toHaveBeenCalledTimes(1)
})
it.each(['prepare', 'delivery', 'install'])('等 %s 的时候离开页面：后面的交付、写盒子、上报都不做', async stage => {
  let finish!: (value?: unknown) => void; const gate = new Promise(resolve => { finish = resolve })
  if (stage === 'install') serial.install.mockImplementation(() => gate); else server.gate[stage] = gate
  const view = page(); await connected(); press('安装')
  await waitFor(() => expect(stage === 'install' ? serial.install.mock.calls.length : sent(stage).length).toBe(1))
  view.unmount(); await act(async () => finish())
  expect(sent('installation-report')).toHaveLength(0)
  if (stage === 'prepare') expect(sent('delivery')).toHaveLength(0)
  expect(serial.install).toHaveBeenCalledTimes(stage === 'install' ? 1 : 0)
})
it('请求还在算编号时离开页面：算完也不发', async () => {
  server.session = { ...base, phase: 'DETECTED', version: 2 }
  const view = page(); await connected()
  let finish!: (value: ArrayBuffer) => void; const digest = vi.spyOn(crypto.subtle, 'digest').mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  try {
    press('安装'); await waitFor(() => expect(digest).toHaveBeenCalledTimes(1)); view.unmount(); await act(async () => finish(new ArrayBuffer(32)))
    expect(sent('prepare')).toHaveLength(0); expect(serial.install).not.toHaveBeenCalled()
  } finally { digest.mockRestore() }
})
it('准备身份做成了但回应丢了、网络也没恢复：串口留着，再点用原版本原编号，就绪后装完', async () => {
  server.session = { ...base, phase: 'DETECTED', version: 2 }; server.preparing = true; page(); await connected()
  server.lose = 'prepare'; press('安装'); server.offline = true
  expect((await screen.findAllByText(/网络后重试/)).length).toBeGreaterThan(0); await at('DETECTED|闲|已连接'); expect(serial.close).not.toHaveBeenCalled()
  server.offline = false; server.session = { ...server.session!, phase: 'INSTALL_READY', version: 4 }
  press('安装'); await at('WAITING_DEVICE|闲|未连接')
  expect(sent('prepare')).toHaveLength(2); expect(sent('prepare')[1]).toEqual(sent('prepare')[0])
  expect(sent('delivery')).toHaveLength(1); expect(sent('delivery')[0][2].expected_version).toBe(4)
  expect(serial.activate).toHaveBeenCalledTimes(1); expect(serial.install).toHaveBeenCalledTimes(1)
})
it('身份还在准备：等就绪再要安装包；要安装包的回应丢了也用原来那份重发', async () => {
  server.session = { ...base, phase: 'PROVISIONING', version: 3 }; page(); await connected()
  server.lose = 'delivery'; press('安装'); await at('PROVISIONING|忙|已连接')
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 300)) }); expect(sent('delivery')).toHaveLength(0)
  server.session = { ...server.session!, phase: 'INSTALL_READY', version: 4 }
  await at('INSTALLING|闲|已连接'); expect(serial.close).not.toHaveBeenCalled(); expect(serial.install).not.toHaveBeenCalled()
  press('安装'); await at('WAITING_DEVICE|闲|未连接')
  expect(sent('prepare')).toHaveLength(0); expect(sent('delivery')).toHaveLength(2); expect(sent('delivery')[1]).toEqual(sent('delivery')[0])
  expect(sent('delivery')[0][2].expected_version).toBe(4)
})
it.each(['会话已结束', '已开始写盒子'])('%s：放开串口，要重新连接', async mode => {
  server.session = { ...base, phase: 'INSTALL_READY', version: 4 }; page(); await connected()
  if (mode === '会话已结束') server.closed = true; else serial.install.mockRejectedValue(new Error('设备执行失败'))
  press('安装'); await at(mode === '会话已结束' ? 'INSTALL_READY|闲|未连接' : 'INSTALLING|闲|未连接'); expect(serial.close).toHaveBeenCalled()
})
it.each(['安装包过期', '版本已变'])('要安装包被明确拒绝（%s）：下一次换新的，不会一直卡住', async mode => {
  server.session = { ...base, phase: 'INSTALL_READY', version: 4 }; page(); await connected()
  if (mode === '安装包过期') server.lose = 'delivery'; else server.drop = 'delivery'
  press('安装'); await screen.findByText(/网络后重试/); await screen.findByText(/\|闲\|已连接/)
  if (mode === '安装包过期') server.deliveryExpired = true; else server.session = { ...server.session!, version: 5 }
  press('安装'); await screen.findByText(mode === '安装包过期' ? '安装包已过期，请再点一次安装。' : /接入进度已变化/); await screen.findByText(/\|闲\|已连接/)
  press('安装'); await at('WAITING_DEVICE|闲|未连接')
  const [first, second, third] = sent('delivery').map(call => call[2]); expect(sent('delivery')).toHaveLength(3)
  expect(second).toEqual(first); expect(third.delivery_token).not.toBe(first.delivery_token); expect(third.expected_version).toBe(5)
  expect(serial.install).toHaveBeenCalledTimes(1)
})
it.each(['进度里看到', '点安装才知道'])('会话在别处取消了（%s）：放开串口，不写盒子', async mode => {
  server.session = { ...base, phase: 'DETECTED', version: 2 }; page(); await connected()
  server.session = { ...server.session!, phase: 'CANCEL_PENDING', version: 3 }
  if (mode === '点安装才知道') press('安装')
  await at('CANCEL_PENDING|闲|未连接', 7000); expect(serial.close).toHaveBeenCalled(); expect(serial.install).not.toHaveBeenCalled()
}, 10000)
it.each(['安装前', '准备身份时'])('%s拔了线：不要安装包，提示重新连接', async when => {
  server.session = { ...base, phase: 'DETECTED', version: 2 }; server.preparing = true; page(); await connected()
  if (when === '安装前') serial.connected = false
  press('安装')
  if (when === '准备身份时') { await waitFor(() => expect(sent('prepare')).toHaveLength(1)); serial.connected = false; server.session = { ...server.session!, phase: 'INSTALL_READY', version: 4 } }
  expect(await screen.findByText('盒子连接已中断，请重新连接盒子。', {}, { timeout: 4000 })).toBeInTheDocument()
  await screen.findByText(/\|闲\|未连接/)
  expect(sent('prepare')).toHaveLength(when === '安装前' ? 0 : 1); expect(sent('delivery')).toHaveLength(0); expect(serial.close).toHaveBeenCalled()
})
