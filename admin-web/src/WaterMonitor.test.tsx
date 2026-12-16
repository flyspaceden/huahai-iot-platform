import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { adminApi } from './api'
import WaterMonitorWorkbench, { useWaterMonitor, verifyWaterSnapshot, type WaterSnapshot } from './WaterMonitor'
vi.mock('./api', () => ({ adminApi: { mode: 'api', read: vi.fn(), mutate: vi.fn(), restoreSession: vi.fn() } }))
const station = '00000000-0000-4000-8000-000000000001', channel = '00000000-0000-4000-8000-000000000002'
const rule = { metric_code: 41206, channel_id: channel, minimum: 5, maximum: null, duration_seconds: 60, recovery_seconds: 60, freshness_seconds: 120, max_gap_seconds: 90, min_samples: 2, hysteresis: 0.1 }
const fixture = (): ReturnType<typeof verifyWaterSnapshot> => ({
  station_id: station, source_type: 'DEVICE', data_truth: 'FIELD_UNVERIFIED', purpose: 'COMMISSIONING', version: 1, state_version: 4,
  config: { enabled: true, unit_name: '联调水桶', note: '历史联调', rules: [rule] },
  candidates: [{ gateway_id: 'gateway', channel_id: channel, metric_code: 41206, unit: 'mg/L', config_revision: 13, binding_revision: 1, point_name: '实际溶氧探头' }],
  metrics: [], readings: [{ channel_id: channel, metric_code: 41206, label: '溶解氧', unit: 'mg/L', value: 0, observed_at: '2026-09-29T12:00:00Z', quality: 'SUSPECT', calibration_state: 'UNVERIFIED', point_name: '实际溶氧探头' }],
  events: [{ id: 'saved', key: 'do', kind: 'range', label: '历史溶氧异常', detail: '原始异常依据', status: 'OPEN', first_seen_at: '2026-09-28T12:00:00Z' }],
  checked_at: null, retrieved_at: '2026-10-27T12:00:00Z', evaluation_mode: 'HISTORICAL_ONLY', read_only: true, current_evaluation_enabled: false, poll_seconds: 15,
})
beforeEach(() => { vi.mocked(adminApi.read).mockReset(); vi.mocked(adminApi.mutate).mockReset(); vi.mocked(adminApi.restoreSession).mockReset() })
it('精简时间旁时区小字，保留时分秒、空值和非法时间保护', () => {
  const data = fixture()
  data.retrieved_at = '2026-11-08T04:34:56Z'
  data.readings[0].observed_at = null
  data.events[0].first_seen_at = 'invalid-time'
  data.events[0].resolved_at = '2026-11-08T04:35:57Z'
  render(<WaterMonitorWorkbench stationId={station} snapshot={data} error="" refresh={() => {}} />)
  expect(screen.getByText(/读取 .*12:34:56/)).toBeVisible()
  expect(screen.getByText('采样 时间未确认')).toBeVisible()
  expect(screen.getByText('原开始 时间未确认')).toBeVisible()
  expect(screen.getByText(/原结束 .*12:35:57/)).toBeVisible()
  expect(screen.queryByText(/（北京）/)).not.toBeInTheDocument()
  expect(adminApi.mutate).not.toHaveBeenCalled()
})
it('保留零值、原采样时间和历史原状态，旧配置不再可编辑', () => {
  const data = fixture(), original = structuredClone(data)
  const refresh = vi.fn()
  render(<WaterMonitorWorkbench stationId={station} snapshot={data} error="" refresh={refresh} roles={['PLATFORM_SUPER_ADMIN']} />)
  expect(screen.getByText('0')).toBeInTheDocument()
  expect(screen.getByText('标定 待核验')).toBeInTheDocument()
  expect(screen.getByText('原未恢复')).toBeInTheDocument()
  expect(screen.getByText('旧联调评价已停用')).toBeInTheDocument()
  expect(screen.getByText(/当前预警请在预警设置中查看/)).toBeInTheDocument()
  expect(screen.queryByText('正常')).not.toBeInTheDocument()
  expect(screen.queryByText(/进行中/)).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /配置联调规则|保存联调规则/ })).not.toBeInTheDocument()
  expect(screen.queryByRole('img', { name: '真实水体采样曲线' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByText('历史配置'))
  expect(screen.getByText('历史联调')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '刷新观测与历史' }))
  expect(refresh).toHaveBeenCalledTimes(1)
  expect(data).toEqual(original)
  expect(adminApi.mutate).not.toHaveBeenCalled()
  expect(adminApi.restoreSession).not.toHaveBeenCalled()
})
it.each(['FUTURE_STATE', 'constructor', '__proto__'])('未知历史状态 %s 不显示为已恢复或泄露英文状态', status => {
  const data = fixture(); data.events[0].status = status
  render(<WaterMonitorWorkbench stationId={station} snapshot={data} error="" refresh={() => {}} />)
  expect(screen.getByText('原状态待核对')).toBeVisible()
  expect(screen.queryByText(status)).not.toBeInTheDocument()
  expect(screen.queryByText('原已恢复')).not.toBeInTheDocument()
  expect(data.events[0].status).toBe(status)
})
it('拒绝旧刷新评价、错误范围、模拟来源或混入当前判断的响应', () => {
  for (const change of [
    { source_type: 'TEST_GENERATOR' }, { station_id: 'another' }, { purpose: 'PRODUCTION' },
    { evaluation_mode: 'ON_REFRESH' }, { current_evaluation_enabled: true }, { read_only: false },
    { metrics: [{ status: 'normal' }] }, { checked_at: '2026-10-27T12:00:00Z' },
    { readings: [{ ...fixture().readings[0], value: NaN }] },
  ]) expect(() => verifyWaterSnapshot({ ...fixture(), ...change } as unknown as WaterSnapshot, station)).toThrow()
  expect(verifyWaterSnapshot(fixture(), station).readings[0].value).toBe(0)
})
it('读取失败时不把旧保存值当成当前观测', () => {
  render(<WaterMonitorWorkbench stationId={station} snapshot={fixture()} error="历史暂时无法读取" refresh={() => {}} />)
  expect(screen.getByRole('alert')).toHaveTextContent('历史暂时无法读取')
  expect(screen.queryByText('0')).not.toBeInTheDocument()
  expect(screen.queryByText('原未恢复')).not.toBeInTheDocument()
  expect(screen.queryByText('正常')).not.toBeInTheDocument()
})
it('新基地没有旧配置时明确无旧记录，既不初始化也不显示安全', () => {
  const data = fixture(); data.config = null; data.readings = []; data.events = []
  render(<WaterMonitorWorkbench stationId={station} snapshot={data} error="" refresh={() => {}} roles={['ORG_ADMIN']} />)
  expect(screen.getByText('没有保存的旧联调配置。')).toBeInTheDocument()
  expect(screen.getByText('没有保存的旧联调事件。')).toBeInTheDocument()
  expect(screen.getByText('暂无原关联探头的可用观测。')).toBeInTheDocument()
  expect(screen.queryByText(/自动加载初始规则/)).not.toBeInTheDocument()
  expect(adminApi.mutate).not.toHaveBeenCalled()
})
it('接口响应不在所选范围时显示中文错误并不显示观测值', async () => {
  vi.mocked(adminApi.read).mockResolvedValue({ ...fixture(), station_id: 'wrong' })
  function Harness() { const state = useWaterMonitor(station); return <p>{state.error || (state.snapshot ? '已读取' : '正在读取')}</p> }
  render(<Harness />)
  expect(await screen.findByText('水体观测与历史的来源、范围或格式无效')).toBeInTheDocument()
  expect(screen.queryByText('已读取')).not.toBeInTheDocument()
})
it('后台和大屏保留原有只读URL，不进行配置或状态写入', async () => {
  vi.mocked(adminApi.read).mockResolvedValue(fixture())
  function Harness({ surface }: { surface?: 'backend' | 'screen' }) { const state = useWaterMonitor(station, true, surface); return <p>{state.snapshot ? '已读取' : '正在读取'}</p> }
  const view = render(<Harness />); await screen.findByText('已读取')
  expect(adminApi.read).toHaveBeenCalledTimes(1)
  expect(adminApi.read).toHaveBeenLastCalledWith('/water-monitor?station_id=' + station)
  view.rerender(<Harness surface="screen" />)
  await waitFor(() => expect(adminApi.read).toHaveBeenCalledTimes(2))
  expect(adminApi.read).toHaveBeenLastCalledWith('/screen-overview/water-monitor?station_id=' + station)
  expect(adminApi.mutate).not.toHaveBeenCalled()
})

it('两路都有地址 1 时写全是哪一路；旁边只有一路的盒子仍是 485', () => {
  const data = fixture()
  const row = (gateway_id: string, bus_id: string, index: number) => ({ ...data.readings[0], channel_id: 'c' + index, point_name: '测点' + index, gateway_id, bus_id, modbus_address: 1 })
  data.readings = [row('two', 'rs485-1', 1), row('two', 'rs485-2', 2), row('one', 'rs485-1', 3)]
  data.events = [{ ...data.events[0], point_name: '旧记录', gateway_id: 'two', bus_id: 'rs485-1', modbus_address: 1 }]
  render(<WaterMonitorWorkbench stationId={station} snapshot={data} error="" refresh={() => {}} />)
  expect(screen.getByText('测点1 · two · 485 第 1 路（A1/B1） 地址 01')).toBeInTheDocument()
  expect(screen.getByText('测点2 · two · 485 第 2 路（A2/B2） 地址 01')).toBeInTheDocument()
  expect(screen.getByText('测点3 · one · 485 地址 01')).toBeInTheDocument()
  expect(screen.getByText('旧记录 · two · 485 第 1 路（A1/B1） 地址 01')).toBeInTheDocument()
})
