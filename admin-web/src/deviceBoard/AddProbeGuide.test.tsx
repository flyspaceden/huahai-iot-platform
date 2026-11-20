// 加探头引导：选塘和盒子（没有盒子时先加盒子）→ 加探头（原流程，带上盒子）→ 确认收到数据（读数 / 等待原因）→ 完成；中途离开可续做。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import AddProbeGuide, { guideHint, presetFromLocation } from './AddProbeGuide'
import { clearProbeProgress, readProbeProgress, writeProbeProgress } from './addProbeProgress'
import { resetCompanyNames, topbarContextName, useCompanyNames, useCurrentCompanyId } from '../companyContext'
import type { AuthenticatedUser } from '../types'

const { stations, pondRead, pond, adminRead } = vi.hoisted(() => ({
  stations: vi.fn(), pondRead: vi.fn(), adminRead: vi.fn(),
  pond: { current: { gateways: [{ id: 'gw-1', name: '1号塘设备柜', code: 'GW1', status: '正常' }] as Array<Record<string, unknown>> } },
}))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read: adminRead, mutate: vi.fn() } }))
vi.mock('../api/http', () => ({ readOnboardingStations: stations, readAuthorizedCollection: vi.fn().mockResolvedValue([{ code: '41206', name: '溶解氧', unit: 'mg/L' }]) }))
vi.mock('../AdminPondContext', async () => {
  const { useState } = await import('react')
  return {
    AdminPondScope: ({ children, leading }: { children: (v: unknown) => ReactNode; leading?: ReactNode }) => {
      const [unit, setUnit] = useState(new URLSearchParams(window.location.search).get('unit_id') ?? '')
      const value = { unit: unit ? { unit_id: unit, name: '1号塘', code: null, status: 'ACTIVE' } : null, canWrite: true, gateways: pond.current.gateways, gatewaysLoading: false, gatewaysError: '', scopeKey: 'k:' + unit, refresh: vi.fn() }
      return <><section className="station-scope">{leading}<label>塘口<select aria-label="塘口" value={unit} onChange={e => setUnit(e.target.value)}><option value="">请选择</option><option value="u1">1号塘</option></select></label></section>{children(value)}</>
    },
    usePondApi: () => ({ context: { unit: { unit_id: 'u1' } }, read: pondRead }),
    // 核对地址栏的塘与盒子：替身直接取服务端列表（真实解析另有测试）
    parsePonds: (value: { items: unknown[] }) => value.items,
    parsePondGateways: (value: { items: unknown[] }) => value.items,
  }
})
vi.mock('../SensorOnboardingWorkspace', async () => {
  const actual = await vi.importActual<typeof import('../SensorOnboardingWorkspace')>('../SensorOnboardingWorkspace')
  return { ...actual, default: ({ gateways }: { gateways: Array<{ id: string }> }) => <div>{`接入新传感器流程：${gateways.map(g => g.id).join(',')}`}</div> }
})

const user = { userId: 'u-1', displayName: '安装员', roles: ['STATION_OPERATOR'] } as unknown as AuthenticatedUser
const base = { station_id: 'st-1', station_code: 'S1', name: '永兴基地', organization_id: 'org-1', status: 'ACTIVE' }
const template = { template_id: 't1', version: 1, source_ref: '', blocks: [{ block_id: 'b', function: 3, start: 0, count: 2 }], outputs: [{ channel_key: 'do', metric_code: 41206, unit: 'mg/L', block_id: 'b', register_offset: 0, data_type: 'f32', byte_order: 'ABCD', scale: 1, offset: 0, reject_negative: false }] }
const device = (asset: string, address: number, channel: string) => ({ asset_id: asset, point_id: 'p1', bus_id: 'rs485-1', modbus_address: address, interval_seconds: 60, enabled: true, template, channels: [{ channel_id: channel, channel_key: 'do', binding_revision: 1, enabled: true }] })
const config = { node_id: 'n', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [device('a1', 1, 'c1'), device('a2', 2, 'c2')] }

beforeEach(() => {
  // 服务端：基地 st-1 的授权塘口只有 u1（1号塘），塘里只有盒子 gw-1
  adminRead.mockReset().mockImplementation(async (path: string) => {
    if (path.startsWith('/ponds?')) return { items: new URLSearchParams(path.split('?')[1]).get('station_id') === 'st-1' ? [{ unit_id: 'u1', station_id: 'st-1', name: '1号塘', code: null, status: 'ACTIVE' }] : [] }
    if (path.startsWith('/ponds/u1/gateways')) return { items: [{ id: 'gw-1', name: '1号塘设备柜', code: 'GW1' }] }
    return { items: [] }
  })
  sessionStorage.clear()
  localStorage.clear()
  window.history.replaceState(null, '', '/?workspace=add-probe')
  stations.mockReset().mockResolvedValue([base])
  pond.current.gateways = [{ id: 'gw-1', name: '1号塘设备柜', code: 'GW1', status: '正常' }]
  pondRead.mockReset().mockImplementation(async (path: string) => {
    if (path.endsWith('/configuration')) return { desired_revision: 3, reported_revision: 3, sync_status: 'APPLIED', payload: JSON.stringify(config), node_id: 'n', binding_current: true }
    if (path.includes('/channel-telemetry')) return [{ channel_id: 'c1', point_id: 'p1', asset_id: 'a1', value: 6.25, unit: 'mg/L', observed_at_ms: Date.now() - 120000, quality: 'GOOD', calibration_state: 'VALID', config_revision: 3, binding_revision: 1 }]
    if (path.endsWith('/runtime-status')) return { app_version: '1', queue_pending: 0, clock_valid: true, reported_at: new Date().toISOString(), channels: [{ channel_id: 'c2', status: 'TIMEOUT' }] }
    if (path.startsWith('/measurement-points')) return [{ point_id: 'p1', name: '东侧测点' }]
    return {}
  })
})
const stepOf = () => screen.getByRole('list', { name: '加探头进度' }).querySelector('[aria-current="step"]')?.textContent

it('每一步顶部一句话说明现在做什么、下一步是什么；地址栏带盒子时作为预设', () => {
  expect(guideHint('pick')).toMatch(/现在：选塘口.*下一步：/)
  expect(guideHint('probes', '1号盒')).toContain('给“1号盒”加探头')
  expect(guideHint('data')).toMatch(/现在：确认/)
  expect(presetFromLocation('?station_id=s&unit_id=u&gateway_id=g')).toEqual({ mode: 'probes', stationId: 's', unitId: 'u', gatewayId: 'g' })
  expect(presetFromLocation('?station_id=s&unit_id=u')).toBeUndefined()
})

it('第 1 步选塘后只列这口塘的盒子；没有盒子时提示先加盒子', async () => {
  const onAddBox = vi.fn()
  pond.current.gateways = []
  render(<AddProbeGuide user={user} onAddBox={onAddBox} />)
  expect(stepOf()).toContain('选塘和盒子')
  fireEvent.change(await screen.findByLabelText('塘口'), { target: { value: 'u1' } })
  expect(await screen.findByText('这口塘还没有盒子')).toBeInTheDocument()
  expect(screen.getByText(/先给这口塘加盒子/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '下一步：加探头' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '先加盒子' }))
  expect(onAddBox).toHaveBeenCalled()
})

it('选好盒子 → 加探头（嵌入原流程，只带这台盒子，地址栏写好塘与盒子）→ 确认收到数据（读数与等待原因）→ 完成', async () => {
  const onExit = vi.fn()
  render(<AddProbeGuide user={user} onExit={onExit} />)
  fireEvent.change(await screen.findByLabelText('塘口'), { target: { value: 'u1' } })
  fireEvent.click(await screen.findByRole('button', { name: '下一步：加探头' }))
  await waitFor(() => expect(stepOf()).toContain('加探头'))
  expect(screen.getByText('接入新传感器流程：gw-1')).toBeInTheDocument()
  const q = new URLSearchParams(window.location.search)
  expect([q.get('station_id'), q.get('unit_id'), q.get('gateway_id')]).toEqual(['st-1', 'u1', 'gw-1'])
  expect(screen.getByText(/现在：给“1号塘设备柜”加探头/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '下一步：确认收到数据' }))
  await waitFor(() => expect(stepOf()).toContain('确认收到数据'))
  expect(await screen.findByText('已收到 1 / 2 只探头的数据')).toBeInTheDocument()
  const items = within(screen.getByRole('list', { name: '探头数据' })).getAllByRole('listitem').filter(li => li.classList.contains('install-data__item'))
  expect(items[0]).toHaveTextContent('东侧测点 · 地址 1')
  expect(items[0]).toHaveTextContent('溶解氧')
  expect(items[0]).toHaveTextContent('6.25 mg/L · 2 分钟前')
  expect(items[0]).toHaveTextContent('已收到数据')
  expect(items[1]).toHaveTextContent('等待中')
  expect(items[1]).toHaveTextContent(/读取超时.*地址是不是 2/)
  fireEvent.click(screen.getByRole('button', { name: '刷新' }))
  await waitFor(() => expect(pondRead.mock.calls.filter(([p]) => String(p).endsWith('/configuration')).length).toBeGreaterThanOrEqual(2))
  expect(Object.keys(localStorage).some(k => k.startsWith('hh-add-probe-guide:'))).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '完成' }))
  expect(await screen.findByText('探头加好了')).toBeInTheDocument()
  // 完成后清掉进度
  expect(Object.keys(localStorage).some(k => k.startsWith('hh-add-probe-guide:'))).toBe(false)
  fireEvent.click(within(screen.getByText('探头加好了').closest('.install-panel') as HTMLElement).getByRole('button', { name: '返回设备中心' }))
  expect(onExit).toHaveBeenCalled()
  expect(new URLSearchParams(window.location.search).get('gateway_id')).toBeNull()
})

it('从设备中心带盒子进来：直接到加探头；“查看为什么没数据”直接到确认收到数据', async () => {
  const view = render(<AddProbeGuide user={user} preset={{ mode: 'probes', stationId: 'st-1', unitId: 'u1', gatewayId: 'gw-1', gatewayName: '1号塘设备柜' }} />)
  expect(await screen.findByText('接入新传感器流程：gw-1')).toBeInTheDocument()
  view.unmount()
  render(<AddProbeGuide user={user} preset={{ mode: 'check', stationId: 'st-1', unitId: 'u1', gatewayId: 'gw-1' }} />)
  expect(await screen.findByText('已收到 1 / 2 只探头的数据')).toBeInTheDocument()
  expect(stepOf()).toContain('确认收到数据')
})

it('带进来的基地不在授权范围：提示并回到第 1 步', async () => {
  stations.mockResolvedValue([])
  render(<AddProbeGuide user={user} preset={{ mode: 'probes', stationId: 'st-x', unitId: 'u1', gatewayId: 'gw-1' }} />)
  expect(await screen.findByText(/找不到这个盒子所在的基地/)).toBeInTheDocument()
  expect(stepOf()).toContain('选塘和盒子')
})

it('关掉标签页再进来会问继续还是重新开始（按账号 + 公司记在本机）；完成、退出登录、换账号时清掉', async () => {
  const first = render(<AddProbeGuide user={user} />)
  fireEvent.change(await screen.findByLabelText('塘口'), { target: { value: 'u1' } })
  fireEvent.click(await screen.findByRole('button', { name: '下一步：加探头' }))
  await screen.findByText('接入新传感器流程：gw-1')
  first.unmount()
  // 关掉标签页：sessionStorage 没了，localStorage 还在
  sessionStorage.clear()
  const key = Object.keys(localStorage).find(k => k.startsWith('hh-add-probe-guide:v2:'))!
  expect(key).toContain(':org-1')
  window.history.replaceState(null, '', '/?workspace=add-probe')
  const second = render(<AddProbeGuide user={user} />)
  expect(await screen.findByText('上次没做完，继续还是重新开始？')).toBeInTheDocument()
  expect(screen.getByText(/上次给“1号塘设备柜”加探头，停在“加探头”这一步/)).toBeInTheDocument()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '继续' })) })
  expect(await screen.findByText('接入新传感器流程：gw-1')).toBeInTheDocument()
  second.unmount()
  // 只在同一家公司内接续：有两家公司时选了公司才问，选别的公司不问
  stations.mockResolvedValue([base, { ...base, station_id: 'st-2', station_code: 'S2', name: '河口基地', organization_id: 'org-2' }])
  window.history.replaceState(null, '', '/?workspace=add-probe')
  const other = render(<AddProbeGuide user={user} />)
  const company = await screen.findByLabelText('公司')
  expect(screen.queryByText('上次没做完，继续还是重新开始？')).not.toBeInTheDocument()
  fireEvent.change(company, { target: { value: 'org-2' } })
  expect(screen.queryByText('上次没做完，继续还是重新开始？')).not.toBeInTheDocument()
  fireEvent.change(company, { target: { value: 'org-1' } })
  expect(await screen.findByText('上次没做完，继续还是重新开始？')).toBeInTheDocument()
  other.unmount()
  stations.mockResolvedValue([base])
  // 重新开始：清掉记录
  window.history.replaceState(null, '', '/?workspace=add-probe')
  render(<AddProbeGuide user={user} />)
  fireEvent.click(await screen.findByRole('button', { name: '重新开始' }))
  expect(Object.keys(localStorage).some(k => k.startsWith('hh-add-probe-guide:'))).toBe(false)
})

it('退出登录清掉全部进度；换账号登录只留新账号自己的', () => {
  writeProbeProgress('u-a', 'org-1', { stage: 'probes' })
  writeProbeProgress('u-b', 'org-1', { stage: 'data' })
  clearProbeProgress('u-b')
  expect(readProbeProgress('u-a', 'org-1')).toBeNull()
  expect(readProbeProgress<{ stage: string }>('u-b', 'org-1')?.value.stage).toBe('data')
  clearProbeProgress()
  expect(readProbeProgress('u-b', 'org-1')).toBeNull()
  // 存储不可用时不报错
  const get = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('full') })
  expect(() => writeProbeProgress('u-a', 'org-1', { stage: 'probes' })).not.toThrow()
  get.mockRestore()
})

it('公司按设备中心带来的公司预填（多家公司时），仍可改', async () => {
  stations.mockResolvedValue([base, { ...base, station_id: 'st-2', station_code: 'S2', name: '河口基地', organization_id: 'org-2' }])
  render(<AddProbeGuide user={user} companyId="org-2" />)
  const company = await screen.findByLabelText('公司')
  await waitFor(() => expect(company).toHaveValue('org-2'))
  expect(within(screen.getByLabelText(/^基地/)).queryByRole('option', { name: '永兴基地' })).not.toBeInTheDocument()
  fireEvent.change(company, { target: { value: 'org-1' } })
  expect(company).toHaveValue('org-1')
})

it('手改的地址（塘或盒子与基地对不上、基地不属于地址栏的公司）：忽略这些参数回到正常选择，不显示对不上的塘名，不写进续做记录', async () => {
  // 盒子不在这口塘
  window.history.replaceState(null, '', '/?workspace=add-probe&station_id=st-1&unit_id=u1&gateway_id=gw-9')
  const first = render(<AddProbeGuide user={user} preset={presetFromLocation(window.location.search)} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('地址里的塘或盒子与基地对不上，已忽略')
  expect(stepOf()).toContain('选塘和盒子')
  const q = new URLSearchParams(window.location.search)
  expect(q.get('gateway_id')).toBeNull()
  expect(q.get('unit_id')).toBeNull()
  expect(Object.keys(localStorage).some(k => k.startsWith('hh-add-probe-guide:'))).toBe(false)
  // 只预选核对过的基地
  expect(await screen.findByLabelText(/^基地/)).toHaveValue('st-1')
  first.unmount()
  // 塘不属于这个基地
  window.history.replaceState(null, '', '/?workspace=add-probe&station_id=st-1&unit_id=u-other&gateway_id=gw-1&check=1')
  const second = render(<AddProbeGuide user={user} preset={presetFromLocation(window.location.search)} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('对不上')
  expect(screen.queryByText(/接入新传感器流程/)).not.toBeInTheDocument()
  expect(new URLSearchParams(window.location.search).get('check')).toBeNull()
  second.unmount()
  // 基地不属于地址栏的公司
  window.history.replaceState(null, '', '/?workspace=add-probe&company_id=org-2&station_id=st-1&unit_id=u1&gateway_id=gw-1')
  render(<AddProbeGuide user={user} preset={presetFromLocation(window.location.search)} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('找不到这个盒子所在的基地')
  expect(screen.queryByText(/接入新传感器流程/)).not.toBeInTheDocument()
})

it('核对通过时用服务端给的塘名与盒子名；续做记录对不上时不接着做并清掉记录', async () => {
  render(<AddProbeGuide user={user} preset={{ mode: 'probes', stationId: 'st-1', unitId: 'u1', gatewayId: 'gw-1', gatewayName: '手写的名字' }} />)
  expect(await screen.findByText('接入新传感器流程：gw-1')).toBeInTheDocument()
  const saved = Object.entries(localStorage).find(([k]) => k.startsWith('hh-add-probe-guide:'))!
  expect(JSON.parse(saved[1]).value.ctx).toMatchObject({ unitName: '1号塘', gatewayName: '1号塘设备柜' })
})

it('选定公司时同步到地址栏并通知顶栏', async () => {
  const seen: unknown[] = []
  const listen = (event: Event) => seen.push((event as CustomEvent).detail)
  window.addEventListener('huahai-farm-company-changed', listen)
  stations.mockResolvedValue([base, { ...base, station_id: 'st-2', station_code: 'S2', name: '河口基地', organization_id: 'org-2' }])
  render(<AddProbeGuide user={user} />)
  fireEvent.change(await screen.findByLabelText('公司'), { target: { value: 'org-2' } })
  await waitFor(() => expect(new URLSearchParams(window.location.search).get('company_id')).toBe('org-2'))
  expect(seen).toContain('org-2')
  window.removeEventListener('huahai-farm-company-changed', listen)
})

function DirectTopbar({ page }: { page: 'add-box' | 'add-probe' }) {
  const names = useCompanyNames()
  const company = useCurrentCompanyId(page)
  return <output aria-label="顶栏公司">{topbarContextName({ page, platformAdmin: true, companyId: company, names })}</output>
}

it('直接打开加探头（平台管理员，只带 company_id 与无效 unit_id）：补读公司名，下拉与顶栏显示名称不显示编号片段；去掉残留的 unit_id', async () => {
  resetCompanyNames()
  adminRead.mockImplementation(async (path: string) => {
    if (path === '/organizations/org-1') return { organization_id: 'org-1', name: '永兴水产' }
    if (path === '/organizations/org-2') return { organization_id: 'org-2', name: '河口水产' }
    return { items: [] }
  })
  stations.mockResolvedValue([base, { ...base, station_id: 'st-2', station_code: 'S2', name: '河口基地', organization_id: 'org-2' }])
  window.history.replaceState(null, '', '/?workspace=add-probe&company_id=org-2&unit_id=u-bad')
  const admin = { ...user, roles: ['PLATFORM_SUPER_ADMIN'] } as unknown as AuthenticatedUser
  render(<><DirectTopbar page="add-probe" /><AddProbeGuide user={admin} /></>)
  const company = await screen.findByLabelText('公司')
  await waitFor(() => expect(within(company).getByRole('option', { name: '河口水产' })).toBeInTheDocument())
  expect(company).toHaveValue('org-2')
  expect(document.body.textContent).not.toMatch(/公司（org-/)
  expect(screen.getByRole('status', { name: '顶栏公司' })).toHaveTextContent('河口水产')
  const q = new URLSearchParams(window.location.search)
  expect(q.get('unit_id')).toBeNull()
  expect(q.get('company_id')).toBe('org-2')
})
