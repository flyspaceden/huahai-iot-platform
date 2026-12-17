// 加探头引导：选塘和盒子（没有盒子时先加盒子）→ 加探头（原流程，带上盒子）→ 确认收到数据（读数 / 等待原因）→ 完成；中途离开可续做。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { StrictMode, type ReactNode } from 'react'
import AddProbeGuide, { guideHint, presetFromLocation } from './AddProbeGuide'
import { PermissionContext } from '../PermissionContext'
import type { FunctionAccess } from '../functionPermissions'
import { clearProbeProgress, readProbeProgress, writeProbeProgress } from './addProbeProgress'
import { resetCompanyNames, topbarContextName, useCompanyNames } from '../companyContext'
import { useSelectedCompanyId } from '../companySelection'
import type { AuthenticatedUser } from '../types'

const { stations, pondRead, pondMutate, pond, adminRead } = vi.hoisted(() => ({
  stations: vi.fn(), pondRead: vi.fn(), pondMutate: vi.fn(), adminRead: vi.fn(),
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
    usePondApi: () => ({ context: { unit: { unit_id: 'u1' } }, read: pondRead, mutate: pondMutate }),
    // 核对地址栏的塘与盒子：替身直接取服务端列表（真实解析另有测试）
    parsePonds: (value: { items: unknown[] }) => value.items,
    parsePondGateways: (value: { items: unknown[] }) => value.items,
  }
})
vi.mock('../SensorOnboardingWorkspace', async () => {
  const actual = await vi.importActual<typeof import('../SensorOnboardingWorkspace')>('../SensorOnboardingWorkspace')
  // 替身：显示带进来的盒子；两个按钮模拟嵌入流程报告进度（做到“接收数据”/已收到这只探头的数据）
  return { ...actual, default: ({ gateways, onProgress }: { gateways: Array<{ id: string }>; onProgress?: (p: { step: number; modelName: string; complete: boolean }) => void }) => <div>{`接入新传感器流程：${gateways.map(g => g.id).join(',')}`}
    <button type="button" onClick={() => onProgress?.({ step: 3, modelName: '溶氧探头', complete: false })}>替身：保存配置，等数据</button>
    <button type="button" onClick={() => onProgress?.({ step: 3, modelName: '溶氧探头', complete: true })}>替身：已收到这只探头的数据</button></div> }
})

const user = { userId: 'u-1', displayName: '安装员', roles: ['STATION_OPERATOR'] } as unknown as AuthenticatedUser
const base = { station_id: 'st-1', station_code: 'S1', name: '示例基地', organization_id: 'org-1', status: 'ACTIVE' }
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
  pondMutate.mockReset()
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
  expect(stepOf()).toContain('选塘口或地块和盒子')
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
  expect(stepOf()).toContain('选塘口或地块和盒子')
})

const resumeCard = () => screen.findByRole('group', { name: '上次加探头还没做完' })
const guideSaved = () => Object.keys(localStorage).some(k => k.startsWith('hh-add-probe-guide:'))
// 嵌入流程自己的进度（同一标签页）：键按账号 + 公司 + 基地 + 塘口 + 盒子
const TASK_KEY = 'hh-sensor-task:v1:u-1:org-1:st-1:u1:box:gw-1'
const seedTask = (step: number) => sessionStorage.setItem(TASK_KEY, JSON.stringify({ at: Date.now(), task: { step, gatewayId: 'gw-1', busId: 'rs485-1', address: 3, pointId: 'p1', newPoint: '', draftId: '', modelKey: 't1:1', assetId: 'a9', pointRequestKey: 'k' } }))
async function reachProbes() {
  const view = render(<AddProbeGuide user={user} />)
  fireEvent.change(await screen.findByLabelText('塘口'), { target: { value: 'u1' } })
  fireEvent.click(await screen.findByRole('button', { name: '下一步：加探头' }))
  await screen.findByText('接入新传感器流程：gw-1')
  return view
}

it('关掉标签页再进来先给二选一（按账号 + 公司记在本机）：“继续上次：盒子 · 型号 · 第 N 步”接着做', async () => {
  const first = await reachProbes()
  fireEvent.click(screen.getByRole('button', { name: '替身：保存配置，等数据' }))
  first.unmount()
  // 关掉标签页：sessionStorage 没了，localStorage 还在
  sessionStorage.clear()
  const key = Object.keys(localStorage).find(k => k.startsWith('hh-add-probe-guide:v2:'))!
  expect(key).toContain(':org-1')
  window.history.replaceState(null, '', '/?workspace=add-probe')
  const second = render(<AddProbeGuide user={user} />)
  const card = await resumeCard()
  expect(within(card).getByRole('button', { name: /^继续上次：1号塘设备柜 · 溶氧探头 · 第 2 步（加探头：接收数据）/ })).toBeInTheDocument()
  expect(within(card).getByRole('button', { name: /^加一只新探头/ })).toBeInTheDocument()
  // 先选：选之前不显示第 1 步的选择
  expect(screen.queryByLabelText('塘口')).not.toBeInTheDocument()
  await act(async () => { fireEvent.click(within(card).getByRole('button', { name: /^继续上次/ })) })
  expect(await screen.findByText('接入新传感器流程：gw-1')).toBeInTheDocument()
  second.unmount()
  // 只在同一家公司内接续：有两家公司时选了公司才问，选别的公司不问
  stations.mockResolvedValue([base, { ...base, station_id: 'st-2', station_code: 'S2', name: '河口基地', organization_id: 'org-2' }])
  window.history.replaceState(null, '', '/?workspace=add-probe')
  render(<AddProbeGuide user={user} />)
  const company = await screen.findByLabelText('公司')
  expect(screen.queryByRole('group', { name: '上次加探头还没做完' })).not.toBeInTheDocument()
  fireEvent.change(company, { target: { value: 'org-2' } })
  expect(screen.queryByRole('group', { name: '上次加探头还没做完' })).not.toBeInTheDocument()
  fireEvent.change(company, { target: { value: 'org-1' } })
  expect(await resumeCard()).toBeInTheDocument()
})

it('从设备中心带盒子进来（或地址栏残留盒子）而本机有上次的进度：也先问，不直接接着上一只探头', async () => {
  const first = await reachProbes()
  fireEvent.click(screen.getByRole('button', { name: '替身：保存配置，等数据' }))
  first.unmount()
  seedTask(3)
  render(<AddProbeGuide user={user} preset={{ mode: 'probes', stationId: 'st-1', unitId: 'u1', gatewayId: 'gw-1', gatewayName: '1号塘设备柜' }} />)
  const card = await resumeCard()
  expect(screen.queryByText('接入新传感器流程：gw-1')).not.toBeInTheDocument()
  // 盒子已知（设备中心盒子行）：选“加一只新探头”直接到加探头，页面写着是哪台盒子，可以换
  fireEvent.click(within(card).getByRole('button', { name: /^加一只新探头.*直接给“1号塘设备柜”加探头/ }))
  expect(await screen.findByText('接入新传感器流程：gw-1')).toBeInTheDocument()
  expect(stepOf()).toContain('加探头')
  expect(sessionStorage.getItem(TASK_KEY)).toBeNull()
  const box = screen.getByRole('group', { name: '当前盒子' })
  expect(box).toHaveTextContent('当前盒子：1号塘设备柜（1号塘）')
  fireEvent.click(within(box).getByRole('button', { name: '换一个盒子' }))
  expect(stepOf()).toContain('选塘口或地块和盒子')
})

it('选“加一只新探头”：清掉引导与嵌入流程的进度，从第 1 步开始，公司 / 基地 / 塘 / 盒子按上次的盒子预填', async () => {
  const first = await reachProbes()
  fireEvent.click(screen.getByRole('button', { name: '替身：保存配置，等数据' }))
  first.unmount()
  seedTask(3)
  window.history.replaceState(null, '', '/?workspace=add-probe')
  render(<AddProbeGuide user={user} />)
  fireEvent.click(within(await resumeCard()).getByRole('button', { name: /^加一只新探头/ }))
  expect(guideSaved()).toBe(false)
  expect(sessionStorage.getItem(TASK_KEY)).toBeNull()
  expect(stepOf()).toContain('选塘口或地块和盒子')
  expect(screen.queryByRole('group', { name: '上次加探头还没做完' })).not.toBeInTheDocument()
  expect(await screen.findByLabelText(/^基地/)).toHaveValue('st-1')
  expect(screen.getByLabelText('塘口')).toHaveValue('u1')
  expect(await screen.findByLabelText('盒子')).toHaveValue('gw-1')
  fireEvent.click(screen.getByRole('button', { name: '下一步：加探头' }))
  expect(await screen.findByText('接入新传感器流程：gw-1')).toBeInTheDocument()
})

it('从第 1 步新选盒子时，嵌入流程不接着上一只探头（清掉它在这口塘的进度）；“上次保存结果未确认”的记录保留', async () => {
  seedTask(3)
  const view = await reachProbes()
  expect(sessionStorage.getItem(TASK_KEY)).toBeNull()
  view.unmount()
  const pending = { at: Date.now(), task: { step: 2, gatewayId: 'gw-1', busId: 'rs485-1', address: 3, pointId: 'p1', newPoint: '', draftId: '', modelKey: 't1:1', assetId: '', pointRequestKey: 'k',
    installation: { assetId: 'a9', requestKey: 'r', revision: 3, pointId: 'p1', newPoint: '', busId: 'rs485-1', address: 3, interval: 60, enabled: true, selected: ['do'],
      preview: { target: { ...config, devices: [...config.devices, { ...device('a9', 3, 'c9'), template: { ...template, template_id: 't1', version: 1 } }] }, added: ['a9'], changed: [], removed: [] } } } }
  localStorage.clear(); sessionStorage.setItem(TASK_KEY, JSON.stringify(pending))
  window.history.replaceState(null, '', '/?workspace=add-probe')
  await reachProbes()
  expect(sessionStorage.getItem(TASK_KEY)).not.toBeNull()
})

it('第 3 步“确认收到数据”页上有“加一只新探头”：回到加探头、同一台盒子、嵌入流程从头开始', async () => {
  await reachProbes()
  fireEvent.click(screen.getByRole('button', { name: '下一步：确认收到数据' }))
  await waitFor(() => expect(stepOf()).toContain('确认收到数据'))
  seedTask(3)
  fireEvent.click(screen.getByRole('button', { name: '加一只新探头' }))
  await waitFor(() => expect(stepOf()).toContain('加探头'))
  expect(screen.getByText('接入新传感器流程：gw-1')).toBeInTheDocument()
  expect(sessionStorage.getItem(TASK_KEY)).toBeNull()
})

it('已完成的不再当成没做完：收到这只探头的数据、全部探头都有数据或点“完成”后清掉进度，再进来不问、从头开始', async () => {
  // ① 嵌入流程报告已收到这只探头的数据
  const first = await reachProbes()
  fireEvent.click(screen.getByRole('button', { name: '替身：保存配置，等数据' }))
  expect(guideSaved()).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '替身：已收到这只探头的数据' }))
  expect(guideSaved()).toBe(false)
  first.unmount()
  window.history.replaceState(null, '', '/?workspace=add-probe')
  const again = render(<AddProbeGuide user={user} />)
  expect(await screen.findByLabelText('塘口')).toBeInTheDocument()
  expect(screen.queryByRole('group', { name: '上次加探头还没做完' })).not.toBeInTheDocument()
  again.unmount()
  // ② 确认收到数据页：盒子上的探头都有数据
  const all = { ...config, devices: [device('a1', 1, 'c1')] }
  pondRead.mockImplementation(async (path: string) => {
    if (path.endsWith('/configuration')) return { desired_revision: 3, reported_revision: 3, sync_status: 'APPLIED', payload: JSON.stringify(all), node_id: 'n', binding_current: true }
    if (path.includes('/channel-telemetry')) return [{ channel_id: 'c1', point_id: 'p1', asset_id: 'a1', value: 6.25, unit: 'mg/L', observed_at_ms: Date.now() - 60000, quality: 'GOOD', calibration_state: 'VALID', config_revision: 3, binding_revision: 1 }]
    if (path.startsWith('/measurement-points')) return [{ point_id: 'p1', name: '东侧测点' }]
    return { channels: [] }
  })
  window.history.replaceState(null, '', '/?workspace=add-probe')
  const second = await reachProbes()
  fireEvent.click(screen.getByRole('button', { name: '下一步：确认收到数据' }))
  expect(await screen.findByText('已收到 1 / 1 只探头的数据')).toBeInTheDocument()
  expect(guideSaved()).toBe(false)
  second.unmount()
  // ③ 点“完成”：引导与嵌入流程的进度都清掉；再从设备中心带同一台盒子进来，直接从头加探头
  window.history.replaceState(null, '', '/?workspace=add-probe')
  await reachProbes()
  fireEvent.click(screen.getByRole('button', { name: '替身：保存配置，等数据' }))
  seedTask(3)
  fireEvent.click(screen.getByRole('button', { name: '下一步：确认收到数据' }))
  fireEvent.click(await screen.findByRole('button', { name: '完成' }))
  expect(await screen.findByText('探头加好了')).toBeInTheDocument()
  expect(guideSaved()).toBe(false)
  expect(sessionStorage.getItem(TASK_KEY)).toBeNull()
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
  expect(within(screen.getByLabelText(/^基地/)).queryByRole('option', { name: '示例基地' })).not.toBeInTheDocument()
  fireEvent.change(company, { target: { value: 'org-1' } })
  expect(company).toHaveValue('org-1')
})

it('手改的地址（塘或盒子与基地对不上、基地不属于地址栏的公司）：忽略这些参数回到正常选择，不显示对不上的塘名，不写进续做记录', async () => {
  // 盒子不在这口塘
  window.history.replaceState(null, '', '/?workspace=add-probe&station_id=st-1&unit_id=u1&gateway_id=gw-9')
  const first = render(<AddProbeGuide user={user} preset={presetFromLocation(window.location.search)} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('地址里的塘或盒子与基地对不上，已忽略')
  expect(stepOf()).toContain('选塘口或地块和盒子')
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
  const company = useSelectedCompanyId()
  return <output aria-label="顶栏公司">{topbarContextName({ page, platformAdmin: true, companyId: company, names })}</output>
}

it('直接打开加探头（平台管理员，只带 company_id 与无效 unit_id）：补读公司名，下拉与顶栏显示名称不显示编号片段；去掉残留的 unit_id', async () => {
  resetCompanyNames()
  adminRead.mockImplementation(async (path: string) => {
    if (path === '/organizations/org-1') return { organization_id: 'org-1', name: '示例养殖合作社' }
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

describe('设备中心“查看为什么没数据”：让盒子对这只探头当场读一次', () => {
  // 设备中心给的是总线 + 地址（看板的探头编号是实物编号，和配置里的 a1 / a2 不是一回事）
  const checkPreset = { mode: 'check' as const, stationId: 'st-1', unitId: 'u1', gatewayId: 'gw-1', sensorBus: 'rs485-1', sensorAddress: 2, sensorName: '2号溶氧探头' }
  const panel = () => screen.findByRole('region', { name: '当场读一次：2号溶氧探头' })
  /** 盒子对试读的回复（第一次查结果时给出） */
  function boxReplies(result: Record<string, unknown>) {
    const base = pondRead.getMockImplementation()!
    pondRead.mockImplementation(async (path: string) => path.includes('/diagnostic-reads/') ? { request_id: 'r1', raw_frame_hex: null, error_code: null, observed_at_ms: 1800000000000, ...result } : base(path))
    pondMutate.mockReset().mockImplementation(async (path: string) => path.endsWith('/preview') ? { values: { do: 6.5 } } : { request_id: 'r1', status: 'PENDING' })
  }
  async function openAndWait() {
    render(<AddProbeGuide user={user} preset={checkPreset} />)
    const region = await panel()
    await waitFor(() => expect(pondMutate).toHaveBeenCalled())
    await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
    return region
  }
  beforeEach(() => { vi.useFakeTimers({ shouldAdvanceTime: true }) })
  afterEach(() => { vi.useRealTimers() })

  it('读到了：“探头有回应”+ 按型号解出的数值 + 可折叠原始报文 + 断电重启提示；用已生效配置里这只探头的总线、地址和第一个读取块', async () => {
    boxReplies({ status: 'OK', raw_frame_hex: '020304000040d0ab12' })
    const region = await openAndWait()
    expect(pondMutate.mock.calls[0][0]).toBe('/gateways/gw-1/diagnostic-reads')
    expect(pondMutate.mock.calls[0][2]).toMatchObject({ bus_id: 'rs485-1', address: 2, function: 3, start: 0, count: 2 })
    expect(await within(region).findByText('探头有回应')).toBeInTheDocument()
    expect(await within(region).findByText('溶解氧：6.5 mg/L')).toBeInTheDocument()
    expect(pondMutate.mock.calls[1][0]).toBe('/gateways/gw-1/diagnostic-reads/r1/preview')
    expect(within(region).getByText('查看原始报文').closest('details')).not.toHaveAttribute('open')
    expect(within(region).getByText('020304000040d0ab12')).toBeInTheDocument()
    expect(region).toHaveTextContent('探头能读到，若后台仍没有数据，可能是盒子采集还没按新配置启动，可先给盒子断电重启一次')
    // 下面照常列出每只探头的情况
    expect(screen.getByText('已收到 1 / 2 只探头的数据')).toBeInTheDocument()
  })

  it('超时无回应：“探头没有回应”+ 供电 / A·B / 共地 / 地址 / 波特率排查清单，可再读一次', async () => {
    boxReplies({ status: 'FAILED', error_code: 'SENSOR_RESPONSE_TIMEOUT' })
    const region = await openAndWait()
    expect(await within(region).findByText('探头没有回应')).toBeInTheDocument()
    const list = within(region).getByRole('list', { name: '排查清单' })
    expect(list).toHaveTextContent('10–30V')
    expect(list).toHaveTextContent('对调')
    expect(list).toHaveTextContent('共地')
    expect(list).toHaveTextContent('地址 2 一致')
    expect(list).toHaveTextContent('这里是 9600')
    expect(region).not.toHaveTextContent('SENSOR_RESPONSE_TIMEOUT')
    fireEvent.click(within(region).getByRole('button', { name: '再读一次' }))
    await waitFor(() => expect(pondMutate).toHaveBeenCalledTimes(2))
  })

  it('盒子离线（试读过期没人接）/ 配置未生效：各自给可读说明', async () => {
    boxReplies({ status: 'EXPIRED' })
    const first = render(<AddProbeGuide user={user} preset={checkPreset} />)
    const region = await panel()
    await waitFor(() => expect(pondMutate).toHaveBeenCalled())
    await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
    expect(await within(region).findByText('盒子没有回应：可能不在线，或盒子当前没在处理检查请求')).toBeInTheDocument()
    first.unmount()
    // 配置还没同步到盒子：不发起试读
    pondMutate.mockReset()
    const base = pondRead.getMockImplementation()!
    pondRead.mockImplementation(async (path: string) => path.endsWith('/configuration') ? { desired_revision: 4, reported_revision: 3, sync_status: 'WAITING_DEVICE', payload: JSON.stringify(config), node_id: 'n', binding_current: true } : base(path))
    render(<AddProbeGuide user={user} preset={checkPreset} />)
    expect(await within(await panel()).findByText(/盒子还没有应用最新的采集配置/)).toBeInTheDocument()
    expect(pondMutate).not.toHaveBeenCalled()
  })

  it('没有诊断读权限：不让盒子读，保持原来的通用原因，不显示会报错的按钮', async () => {
    const access = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'gateway:read'], route_permissions: [
      { path: '/api/iot/admin/v1/gateways/{gateway_id}/channel-telemetry', method: 'GET', permission_code: 'gateway:read', surface: 'BACKEND' },
      { path: '/api/iot/admin/v1/gateways/{gateway_id}/runtime-status', method: 'GET', permission_code: 'gateway:read', surface: 'BACKEND' },
    ] } as unknown as FunctionAccess
    render(<PermissionContext.Provider value={access}><AddProbeGuide user={user} preset={checkPreset} /></PermissionContext.Provider>)
    expect(await screen.findByText('已收到 1 / 2 只探头的数据')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: /^当场读一次/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '再读一次' })).not.toBeInTheDocument()
    expect(screen.getByText(/读取超时.*地址是不是 2/)).toBeInTheDocument()
    expect(pondMutate).not.toHaveBeenCalled()
  })
  it('认探头按“总线 + 地址”，不按编号：配置里的技术编号（a2）和设备中心的实物编号不同也能找到；同地址不同总线不会认错', async () => {
    boxReplies({ status: 'FAILED', error_code: 'SENSOR_RESPONSE_TIMEOUT' })
    const base = pondRead.getMockImplementation()!
    const twoBuses = { ...config, buses: [...config.buses, { bus_id: 'rs485-2', baudrate: 4800, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [...config.devices, { ...device('b2', 2, 'c9'), bus_id: 'rs485-2' }] }
    pondRead.mockImplementation(async (path: string) => path.endsWith('/configuration') ? { desired_revision: 3, reported_revision: 3, sync_status: 'APPLIED', payload: JSON.stringify(twoBuses), node_id: 'n', binding_current: true } : base(path))
    render(<AddProbeGuide user={user} preset={{ ...checkPreset, sensorBus: 'rs485-2' }} />)
    await panel()
    await waitFor(() => expect(pondMutate).toHaveBeenCalled())
    expect(pondMutate.mock.calls[0][2]).toMatchObject({ bus_id: 'rs485-2', address: 2 })
  })

  it('两路都有地址 2、没带是哪一路：让用户选，不按地址猜；选好才读', async () => {
    boxReplies({ status: 'FAILED', error_code: 'SENSOR_RESPONSE_TIMEOUT' })
    const base = pondRead.getMockImplementation()!
    const twoBuses = { ...config, buses: [...config.buses, { ...config.buses[0], bus_id: 'rs485-2' }], devices: [...config.devices, { ...device('b2', 2, 'c9'), bus_id: 'rs485-2' }] }
    pondRead.mockImplementation(async (path: string) => path.endsWith('/configuration') ? { desired_revision: 3, reported_revision: 3, sync_status: 'APPLIED', payload: JSON.stringify(twoBuses), node_id: 'n', binding_current: true } : base(path))
    render(<AddProbeGuide user={user} preset={{ ...checkPreset, sensorBus: undefined }} />)
    const region = within(await panel())
    // 核对完盒子配置才有按钮；核对时选择框已经在，但还不能选
    expect(await region.findByRole('button', { name: '当场读一次' })).toBeDisabled()
    const port = region.getByLabelText('接在哪一路')
    expect(port).toHaveValue('')
    expect(pondMutate).not.toHaveBeenCalled()
    // 列表里同地址的两只也分得清
    expect(screen.getByRole('button', { name: /^当场读一次：.*485 第 1 路（A1\/B1） · 地址 2$/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^当场读一次：.*485 第 2 路（A2\/B2） · 地址 2$/ })).toBeInTheDocument()
    fireEvent.change(port, { target: { value: 'rs485-2' } })
    fireEvent.click(region.getByRole('button', { name: '当场读一次' }))
    await waitFor(() => expect(pondMutate).toHaveBeenCalled())
    expect(pondMutate.mock.calls[0][2]).toMatchObject({ bus_id: 'rs485-2', address: 2 })
  })

  it('开发环境 StrictMode 先挂载再卸载一次：进来只发一次试读', async () => {
    boxReplies({ status: 'OK', raw_frame_hex: '0203' })
    render(<StrictMode><AddProbeGuide user={user} preset={checkPreset} /></StrictMode>)
    await panel()
    await waitFor(() => expect(pondMutate).toHaveBeenCalled())
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    expect(pondMutate.mock.calls.filter(([path]) => String(path).endsWith('/diagnostic-reads'))).toHaveLength(1)
  })

  it('运行状态很久没报告、但探头数据照常上来：照样发起试读（不按运行状态判盒子不在线）', async () => {
    boxReplies({ status: 'OK', raw_frame_hex: '0203' })
    const base = pondRead.getMockImplementation()!
    pondRead.mockImplementation(async (path: string) => path.endsWith('/runtime-status') ? { app_version: '1.1.0', queue_pending: 0, clock_valid: true, reported_at: new Date(Date.now() - 3 * 86400000).toISOString(), channels: [] } : base(path))
    const region = await openAndWait()
    expect(pondMutate.mock.calls[0][0]).toBe('/gateways/gw-1/diagnostic-reads')
    expect(await within(region).findByText('探头有回应')).toBeInTheDocument()
    expect(region).not.toHaveTextContent('不在线')
  })

  it('没有任何数据、也没有运行状态：仍然发起试读并等满；服务端过期时说“盒子没有回应”+ 盒子排查清单', async () => {
    boxReplies({ status: 'EXPIRED' })
    const base = pondRead.getMockImplementation()!
    pondRead.mockImplementation(async (path: string) => path.includes('/channel-telemetry') ? [] : path.endsWith('/runtime-status') ? { app_version: null, queue_pending: null, clock_valid: null, reported_at: null, channels: [] } : base(path))
    const region = await openAndWait()
    expect(pondMutate).toHaveBeenCalledTimes(1)
    expect(await within(region).findByText('盒子没有回应：可能不在线，或盒子当前没在处理检查请求')).toBeInTheDocument()
    // 服务端 90 秒过期：说“约 1.5 分钟”，不说 2 分钟
    expect(region).toHaveTextContent('等了约 1.5 分钟')
    expect(region).not.toHaveTextContent(/等了 ?2 分钟|最多等 ?2 分钟/)
    const list = within(region).getByRole('list', { name: '盒子排查清单' })
    expect(list).toHaveTextContent('电源灯')
    expect(list).toHaveTextContent('网络灯')
    expect(list).toHaveTextContent('断电重启')
  })

  it('服务端一直没给结论：轮询约 132 秒（留足服务端约 1.5 分钟过期的余量）后才停，给同样的说明', async () => {
    boxReplies({ status: 'SENT' })
    const region = await openAndWait()
    await act(async () => { await vi.advanceTimersByTimeAsync(120000) })
    expect(within(region).queryByText(/盒子没有回应/)).not.toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(12000) })
    expect(await within(region).findByText('盒子没有回应：可能不在线，或盒子当前没在处理检查请求')).toBeInTheDocument()
  })

  it('同一台盒子同一时间只读一只：有一只在读时，其他“当场读一次”先不能点并说明；读完恢复', async () => {
    boxReplies({ status: 'SENT' })
    const base = pondRead.getMockImplementation()!
    let finished = false
    pondRead.mockImplementation(async (path: string) => path.includes('/channel-telemetry') ? []
      : path.includes('/diagnostic-reads/') ? { request_id: 'r1', status: finished ? 'FAILED' : 'SENT', raw_frame_hex: null, error_code: finished ? 'SENSOR_RESPONSE_TIMEOUT' : null, observed_at_ms: null } : base(path))
    render(<AddProbeGuide user={user} preset={{ mode: 'probes', stationId: 'st-1', unitId: 'u1', gatewayId: 'gw-1' }} />)
    fireEvent.click(await screen.findByRole('button', { name: '下一步：确认收到数据' }))
    expect(await screen.findByText('已收到 0 / 2 只探头的数据')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '当场读一次：东侧测点 · 地址 1' }))
    await waitFor(() => expect(pondMutate).toHaveBeenCalledTimes(1))
    const other = screen.getByRole('button', { name: '当场读一次：东侧测点 · 地址 2' })
    expect(other).toBeDisabled()
    expect(other.closest('.install-actions')).toHaveTextContent('这台盒子正在检查另一只探头，稍等片刻')
    finished = true
    await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
    await waitFor(() => expect(screen.getByRole('button', { name: '当场读一次：东侧测点 · 地址 2' })).toBeEnabled())
    expect(pondMutate).toHaveBeenCalledTimes(1)
  })

  it('“查看为什么没数据”顶部正在读时，探头行的“当场读一次”也先不能点', async () => {
    boxReplies({ status: 'SENT' })
    render(<AddProbeGuide user={user} preset={checkPreset} />)
    await panel()
    await waitFor(() => expect(pondMutate).toHaveBeenCalledTimes(1))
    expect(screen.getByRole('button', { name: '当场读一次：东侧测点 · 地址 2' })).toBeDisabled()
  })

  it('服务端仍说这台盒子有试读在进行（DIAGNOSTIC_ALREADY_PENDING）：给同一句提示，不当报错', async () => {
    boxReplies({ status: 'OK' })
    pondMutate.mockReset().mockRejectedValue(Object.assign(new Error('试读未完成，请核对盒子状态或权限。'), { reasonCode: 'DIAGNOSTIC_ALREADY_PENDING' }))
    render(<AddProbeGuide user={user} preset={checkPreset} />)
    const region = await panel()
    expect(await within(region).findByText('这台盒子正在检查另一只探头，稍等片刻')).toBeInTheDocument()
    expect(region).not.toHaveTextContent('试读未完成')
    expect(within(region).getByRole('button', { name: '再读一次' })).toBeEnabled()
  })

  it('探头在采集配置里被停用：说清楚是停用了，不读', async () => {
    boxReplies({ status: 'OK' })
    const base = pondRead.getMockImplementation()!
    const disabled = { ...config, devices: [device('a1', 1, 'c1'), { ...device('a2', 2, 'c2'), enabled: false }] }
    pondRead.mockImplementation(async (path: string) => path.endsWith('/configuration') ? { desired_revision: 3, reported_revision: 3, sync_status: 'APPLIED', payload: JSON.stringify(disabled), node_id: 'n', binding_current: true } : base(path))
    render(<AddProbeGuide user={user} preset={checkPreset} />)
    expect(await within(await panel()).findByText(/被停用了/)).toBeInTheDocument()
    expect(pondMutate).not.toHaveBeenCalled()
  })

  it('第 3 步“确认收到数据”：每只等数据的探头旁有“当场读一次”，用同一套试读与大白话结果；已收到数据的没有', async () => {
    boxReplies({ status: 'FAILED', error_code: 'SENSOR_RESPONSE_TIMEOUT' })
    render(<AddProbeGuide user={user} preset={{ mode: 'probes', stationId: 'st-1', unitId: 'u1', gatewayId: 'gw-1' }} />)
    fireEvent.click(await screen.findByRole('button', { name: '下一步：确认收到数据' }))
    expect(await screen.findByText('已收到 1 / 2 只探头的数据')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: /^当场读一次/ })).not.toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: /^当场读一次：/ })).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: '当场读一次：东侧测点 · 地址 2' }))
    const region = await screen.findByRole('region', { name: '当场读一次：东侧测点 · 地址 2' })
    await waitFor(() => expect(pondMutate).toHaveBeenCalled())
    expect(pondMutate.mock.calls[0][2]).toMatchObject({ bus_id: 'rs485-1', address: 2 })
    await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
    expect(await within(region).findByText('探头没有回应')).toBeInTheDocument()
  })
})

it('收到数据后点“下一步：确认收到数据”不再记进度；离开再进来不问“继续上次”', async () => {
  const view = await reachProbes()
  fireEvent.click(screen.getByRole('button', { name: '替身：保存配置，等数据' }))
  fireEvent.click(screen.getByRole('button', { name: '替身：已收到这只探头的数据' }))
  fireEvent.click(screen.getByRole('button', { name: '下一步：确认收到数据' }))
  // 盒子上另一只老探头还在等数据（全部收到才会清的那条路走不到）
  expect(await screen.findByText('已收到 1 / 2 只探头的数据')).toBeInTheDocument()
  expect(guideSaved()).toBe(false)
  view.unmount()
  window.history.replaceState(null, '', '/?workspace=add-probe')
  render(<AddProbeGuide user={user} />)
  expect(await screen.findByLabelText('塘口')).toBeInTheDocument()
  expect(screen.queryByRole('group', { name: '上次加探头还没做完' })).not.toBeInTheDocument()
})

it('从“查看为什么没数据”转去加探头：本机还留着另一台盒子的进度时先问，不悄悄覆盖', async () => {
  writeProbeProgress('u-1', 'org-1', { stage: 'probes', at: Date.now(), probe: { step: 3, modelName: '溶氧探头' },
    ctx: { base: { id: 'st-1', code: 'S1', name: '示例基地', organizationId: 'org-1', status: 'ACTIVE' }, unitId: 'u1', unitName: '1号塘', gatewayId: 'gw-9', gatewayName: '9号盒子' } })
  render(<AddProbeGuide user={user} preset={{ mode: 'check', stationId: 'st-1', unitId: 'u1', gatewayId: 'gw-1' }} />)
  fireEvent.click(await screen.findByRole('button', { name: '上一步：加探头' }))
  const card = await resumeCard()
  expect(within(card).getByRole('button', { name: /^继续上次：9号盒子/ })).toBeInTheDocument()
  expect(readProbeProgress<{ ctx: { gatewayId: string } }>('u-1', 'org-1')?.value.ctx.gatewayId).toBe('gw-9')
  fireEvent.click(within(card).getByRole('button', { name: /^加一只新探头/ }))
  expect(await screen.findByText('接入新传感器流程：gw-1')).toBeInTheDocument()
})

it('嵌入流程的进度按盒子分开：给 1 号盒子从头加探头，不清同一口塘里别的盒子的进度', async () => {
  const other = TASK_KEY.replace(':box:gw-1', ':box:gw-2')
  sessionStorage.setItem(other, '{"keep":true}')
  seedTask(3)
  await reachProbes()
  expect(sessionStorage.getItem(TASK_KEY)).toBeNull()
  expect(sessionStorage.getItem(other)).toBe('{"keep":true}')
})
