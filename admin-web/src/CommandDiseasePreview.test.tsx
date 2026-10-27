import DiseaseDemoWorkbench, { type DemoEnvelope } from './DiseaseDemoWorkbench'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { adminApi } from './api'
import CommandDiseasePreview from './CommandDiseasePreview'
import { PermissionContext } from './PermissionContext'
import type { FunctionAccess } from './functionPermissions'

vi.mock('./api', () => ({
  adminApi: { mode: 'api', read: vi.fn(), mutate: vi.fn(), restoreSession: vi.fn() },
}))

const scenario = { id: 'plant_irrigation', sector: 'plant', label: '灌溉水参数越界', summary: '测试 pH 异常后的标准与病害线索。' }
const fixture = () => ({
  run_id: 'a'.repeat(32), scenario, sector: 'plant', step: 2, max_step: 36, seed: 42,
  observed_at: '2026-09-28T11:00:00+00:00', source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY',
  host: '番茄', unit: '演示温室 1',
  metrics: [{ key: 'irrigation_ph', label: '灌溉用水pH', unit: '', value: 9.07, quality: 'GOOD' }],
  signals: [{ id: 'tylcv', title: '番茄黄化曲叶病毒环境线索', level: 'watch', reason: '没有植株检测结果。', probability: null, source: { label: '环境线索', note: '需要现场复核。' } }],
  rules: [{ id: 'ph', label: '灌溉水pH', status: 'breach', detail: 'pH 9.07；允许5.5–8.5', source: { id: 'GB', clause: '3.1' } }],
  events: [{ id: 'event-1', label: '灌溉水异常', status: 'OPEN', severity: '严重预警', detail: 'pH 已超出范围', first_seen_at: '2026-09-28T10:00:00+00:00', ack: null }],
  tasks: [{ id: 'task-1', text: '复核灌溉水', status: 'OPEN', event_id: 'event-1' }],
  trace: [{ at: '2026-09-28T10:00:00+00:00', values: { leaf_wet_hours: 4 }, quality: { leaf_wet_hours: 'GOOD' } }, { at: '2026-09-28T11:00:00+00:00', values: { leaf_wet_hours: 8 }, quality: { leaf_wet_hours: 'GOOD' } }],
  audit: [], scope_note: '仅演示已核对条款。', simulation_note: '不是现场采样。',
})
const stationId = '00000000-0000-4000-8000-000000000001'
const remote = () => ({
  station_id: stationId, source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY',
  scenarios: [scenario], states: { plant: { version: 1, snapshot: fixture() } },
})

beforeEach(() => {
  vi.mocked(adminApi.read).mockReset()
  vi.mocked(adminApi.mutate).mockReset()
  vi.mocked(adminApi.restoreSession).mockReset()
  HTMLDialogElement.prototype.showModal = vi.fn(function (this: HTMLDialogElement) { this.open = true })
  HTMLDialogElement.prototype.close = vi.fn(function (this: HTMLDialogElement) { this.open = false })
})
afterEach(() => vi.unstubAllGlobals())

it('opens the preview-layout workbench while keeping demo events separate from real alerts', async () => {
  vi.stubGlobal('fetch', vi.fn().mockImplementation(async (url: string) => ({
    ok: true,
    json: async () => url.endsWith('/scenarios') ? { scenarios: [scenario] } : fixture(),
  })))
  render(<CommandDiseasePreview previewEnabled />)
  expect(await screen.findByText(/pH 9.07；允许5.5–8.5/)).toBeInTheDocument()
  expect(screen.queryByText('TEST_ONLY 模拟数据，不代表当前基地现场；不计入本站待处置数。')).not.toBeInTheDocument()
  expect(screen.getByText('独立演示')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '查看预警详情' }))
  expect(screen.getByRole('heading', { name: '本小时观测' })).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: '时间曲线' })).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: '标准规则' })).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: '事件与巡检' })).toBeInTheDocument()
  expect(screen.getByRole('img', { name: /叶面湿润时长过去2小时曲线/ })).toBeInTheDocument()
  expect(screen.getByText(/概率：未校准/)).toBeInTheDocument()
  expect(document.querySelector('iframe')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '返回大屏' }))
  expect(HTMLDialogElement.prototype.close).toHaveBeenCalledTimes(1)
})

it('refuses a non-demo payload', async () => {
  vi.stubGlobal('fetch', vi.fn().mockImplementation(async (url: string) => ({
    ok: true,
    json: async () => url.endsWith('/scenarios') ? { scenarios: [scenario] } : { ...fixture(), source_type: 'DEVICE' },
  })))
  render(<CommandDiseasePreview previewEnabled />)
  expect(await screen.findByText('演示数据来源或格式无效')).toBeInTheDocument()
  expect(screen.queryByText(/pH 9.07/)).not.toBeInTheDocument()
})

it('reads only the selected authorized station and writes through versioned admin API', async () => {
  vi.stubGlobal('location', { hostname: 'iot-admin.huahainongke.com' })
  vi.mocked(adminApi.read).mockResolvedValue(remote())
  vi.mocked(adminApi.restoreSession).mockResolvedValue({ displayName: '管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
  vi.mocked(adminApi.mutate).mockResolvedValue({ station_id: stationId, sector: 'plant', version: 2, snapshot: fixture() })
  render(<CommandDiseasePreview stationId={stationId} remoteEnabled />)
  fireEvent.click(screen.getByRole('button', { name: '模拟回放' }))
  expect(await screen.findByText(/灌溉水参数越界/)).toBeInTheDocument()
  expect(adminApi.read).toHaveBeenCalledWith('/screen-overview/disease-demo?station_id=' + stationId)
  fireEvent.click(screen.getByRole('button', { name: '查看预警详情' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '载入并重置场景' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '载入并重置场景' }))
  await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledWith(
    '/disease-demo/' + stationId + '/plant/reset', 'POST',
    { scenario_id: 'plant_irrigation', seed: 42 }, { version: 1 },
  ))
  expect(document.querySelector('iframe')).toBeNull()
})

it('keeps replay controls read-only for viewer roles', async () => {
  vi.stubGlobal('location', { hostname: 'iot-admin.huahainongke.com' })
  vi.mocked(adminApi.read).mockResolvedValue(remote())
  vi.mocked(adminApi.restoreSession).mockResolvedValue({ displayName: '访客', roles: ['VIEWER'] })
  render(<CommandDiseasePreview stationId={stationId} remoteEnabled />)
  fireEvent.click(screen.getByRole('button', { name: '模拟回放' }))
  await screen.findByText(/灌溉水参数越界/)
  fireEvent.click(screen.getByRole('button', { name: '查看预警详情' }))
  expect(await screen.findByText(/当前账户只读/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '载入并重置场景' })).toBeDisabled()
  expect(adminApi.mutate).not.toHaveBeenCalled()
})

it('rejects a response scoped to a different station', async () => {
  vi.stubGlobal('location', { hostname: 'iot-admin.huahainongke.com' })
  vi.mocked(adminApi.read).mockResolvedValue({ ...remote(), station_id: '00000000-0000-4000-8000-000000000002' })
  render(<CommandDiseasePreview stationId={stationId} remoteEnabled />)
  fireEvent.click(screen.getByRole('button', { name: '模拟回放' }))
  expect(await screen.findByText('演示数据来源、基地范围或格式无效')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '查看预警详情' })).toBeDisabled()
})

it('shows a brief severe-event pulse and stays absent when disabled', async () => {
  vi.stubGlobal('fetch', vi.fn().mockImplementation(async (url: string) => ({
    ok: true, json: async () => url.endsWith('/scenarios') ? { scenarios: [scenario] } : fixture(),
  })))
  const { unmount } = render(<CommandDiseasePreview previewEnabled />)
  const heading = await screen.findByText('水产与种植病害预警')
  expect(heading.closest('section')).toHaveAttribute('data-risk', 'critical')
  unmount()
  render(<CommandDiseasePreview />)
  expect(screen.queryByText('水产与种植病害预警')).not.toBeInTheDocument()
})

it('shows the old commissioning entry as read-only facts without a current risk judgment', async () => {
  vi.mocked(adminApi.restoreSession).mockResolvedValue({ displayName: '访客', roles: ['VIEWER'] })
  vi.stubGlobal('location', { hostname: 'iot-admin.huahainongke.com' })
  vi.mocked(adminApi.read).mockImplementation(async (path: string) => path.startsWith('/screen-overview/water-monitor') ? {
    station_id: stationId, source_type: 'DEVICE', data_truth: 'FIELD_UNVERIFIED', purpose: 'COMMISSIONING',
    version: 0, state_version: 0, config: null, candidates: [], metrics: [], readings: [], events: [],
    checked_at: null, retrieved_at: '2026-10-27T12:00:00Z', evaluation_mode: 'HISTORICAL_ONLY', read_only: true, current_evaluation_enabled: false, poll_seconds: 15,
  } : remote())
  render(<CommandDiseasePreview stationId={stationId} deviceSource />)
  expect(await screen.findByText('暂无原关联探头的可用观测')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '查看观测与历史' }).closest('section')).toHaveAttribute('data-risk', 'unknown')
  expect(adminApi.read).toHaveBeenCalledWith('/screen-overview/water-monitor?station_id=' + stationId)
  fireEvent.click(screen.getByRole('button', { name: '查看观测与历史' }))
  expect(screen.getByText('旧联调评价已停用')).toBeInTheDocument()
  expect(screen.queryByText('配置联调规则')).not.toBeInTheDocument()
  expect(adminApi.mutate).not.toHaveBeenCalled()
})
it.each([
  ['VIEWER', 'BACKEND_AND_SCREEN', true],
  ['ORG_ADMIN', 'BACKEND_AND_SCREEN', false],
  ['ORG_ADMIN', 'SCREEN_ONLY', false],
] as const)('uses explicit permissions for %s on %s replay controls (allowed=%s)', async (role, surface, allowed) => {
  vi.stubGlobal('location', { hostname: 'iot-admin.huahainongke.com' })
  const access: FunctionAccess = { surface_mode: surface, effective_permissions: ['surface.backend.access', ...(allowed || surface === 'SCREEN_ONLY' ? ['station:update'] : [])], route_permissions: ['reset', 'advance', 'ack', 'complete-task'].map(operation => ({ path: '/api/iot/admin/v1/disease-demo/{station_id}/{sector}/' + operation, method: 'POST', permission_code: 'station:update', surface: 'BACKEND' })) }
  vi.mocked(adminApi.read).mockResolvedValue(remote())
  vi.mocked(adminApi.restoreSession).mockResolvedValue({ displayName: '测试成员', roles: [role], functionAccess: access })
  vi.mocked(adminApi.mutate).mockResolvedValue({ station_id: stationId, sector: 'plant', version: 2, snapshot: fixture() })
  render(<PermissionContext.Provider value={access}><CommandDiseasePreview stationId={stationId} remoteEnabled deviceSource={false} /></PermissionContext.Provider>)
  const opener = screen.getByRole('button', { name: '查看预警详情' })
  await waitFor(() => expect(opener).toBeEnabled())
  fireEvent.click(opener)
  const reset = await screen.findByRole('button', { name: '载入并重置场景' })
  for (const name of ['载入并重置场景', '前进 1 小时', '自动播放', '确认事件', '完成任务']) {
    const button = screen.getByRole('button', { name })
    if (allowed) expect(button).toBeEnabled()
    else expect(button).toBeDisabled()
  }
  fireEvent.click(reset)
  if (allowed) await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledWith('/disease-demo/' + stationId + '/plant/reset', 'POST', { scenario_id: 'plant_irrigation', seed: 42 }, { version: 1 }))
  else expect(adminApi.mutate).not.toHaveBeenCalled()
})


it('未知演练规则状态显示待核对，测试来源保留且原状态不改写', () => {
  vi.mocked(adminApi.restoreSession).mockResolvedValue(null)
  const current = remote() as unknown as DemoEnvelope
  current.states.plant!.snapshot.rules[0].status = 'FUTURE_RULE_STATE'
  current.states.plant!.snapshot.rules.push(...['constructor', '__proto__'].map(status => ({ ...current.states.plant!.snapshot.rules[0], id: status, label: '未知状态规则' + status, status })))
  render(<DiseaseDemoWorkbench current={current} stationId={stationId} localPreview={false} onChange={() => {}} />)
  expect(screen.getAllByText('状态待核对')).toHaveLength(3); expect(screen.queryByText('FUTURE_RULE_STATE')).not.toBeInTheDocument()
  expect(screen.getByText('模拟数据 · 仅测试')).toBeVisible(); expect(current.states.plant!.snapshot.rules[0].status).toBe('FUTURE_RULE_STATE')
  expect(adminApi.mutate).not.toHaveBeenCalled()
})
