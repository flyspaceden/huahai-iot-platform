import { act, fireEvent, render, screen } from '@testing-library/react'
import PondAlertCenter, { PondDiseaseDemo } from './PondAlertCenter'
import { FarmRequestError, type FarmClient } from './api/farm'
import type { PondAlertPage } from './pondAlertTypes'

const sound = vi.hoisted(() => ({ enable: vi.fn(async () => {}), play: vi.fn(() => true), stop: vi.fn(), close: vi.fn() }))
vi.mock('./pondAlarmSound', () => ({ PondAlarmSound: class { enable = sound.enable; play = sound.play; stop = sound.stop; close = sound.close } }))
const sample: PondAlertPage = { items: [{ alert_id: 'event-a', unit_id: 'unit-a', station_id: 'base-a', base_name: '滨海基地', pond_code: '34', pond_name: '34号塘', alert_type: 'METRIC_LOW', type_label: '溶氧偏低', severity: 'WARNING', status: 'ACTIVE', value: '2.1', unit: 'mg/L', threshold_text: '低于设置下限', triggered_at: '2026-10-19T00:00:00Z', observed_at: '2026-10-19T00:00:00Z', source_type: 'DEVICE', test_only: false, notification_generation: 1 }], health: { evaluation_state: 'RUNNING', last_evaluated_at: '2026-10-19T00:00:00Z', monitored_units: 1, units_without_sensors: 2, stale_units: 0, rule_count: 1 }, has_more: false }
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient
beforeEach(() => { vi.clearAllMocks(); sound.enable.mockResolvedValue(undefined); sound.play.mockReturnValue(true) })
afterEach(() => { vi.useRealTimers() })

it('部分规则未启动与已运行但依据不足分开显示', async () => {
  const page: PondAlertPage = { ...sample, health: { ...sample.health, evaluation_state: 'NOT_STARTED', started_rule_count: 1, pending_rule_count: 1, unknown_rule_count: 1 } }
  const request = vi.fn().mockResolvedValue(page)
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed />)
  expect(await screen.findByText('部分预警尚未启动 · 1项预警依据不足')).toBeVisible()
  expect(screen.queryByText('持续监测尚未启动')).not.toBeInTheDocument()
})
it('位置、塘号、类型优先显示，未接探头单列；不提供确认或处置', async () => {
  const request = vi.fn().mockResolvedValue(sample)
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed />)
  expect(await screen.findByText('34号塘')).toBeVisible()
  expect(screen.getByText('滨海基地')).toBeVisible(); expect(screen.getByText('溶氧偏低')).toBeVisible()
  expect(screen.getByText('未接入探头 2 塘')).toBeVisible()
  expect(screen.getByText('声音未开启')).toBeVisible()
  expect(sound.play).not.toHaveBeenCalled()
  expect(screen.queryByRole('button', { name: /确认|处置|已收到/ })).not.toBeInTheDocument()
  expect(request.mock.calls[0][0]).toBe('/organizations/company-a/alert-center?status=ACTIVE')
})
it.each([
  { name: '组合规则没有单一值时引导查看条件', alertType: 'RULE', value: null, expected: '查看条件计算结果', hasUnit: false },
  { name: '组合规则的零值保留数值和单位', alertType: 'RULE', value: 0, expected: '0', hasUnit: true },
  { name: '有效预报没有单一值时引导查看预报，不误写当前读数不可用', alertType: 'FORECAST', value: null, expected: '查看预报计算结果', hasUnit: false },
  { name: '预报零值保留数值和摄氏单位', alertType: 'FORECAST', value: 0, expected: '0', hasUnit: true },
  { name: '普通实测空值仍提示读数不可用', alertType: 'METRIC_LOW', value: null, expected: '当前读数不可用', hasUnit: false },
  { name: '普通实测缺失值仍提示读数不可用', alertType: 'METRIC_LOW', value: undefined, expected: '当前读数不可用', hasUnit: false },
])('预警卡摘要：$name', async ({ alertType, value, expected, hasUnit }) => {
  const unit = alertType === 'FORECAST' ? '℃' : 'mg/L'
  const payload = { ...sample, items: [{ ...sample.items[0], alert_type: alertType, value, unit }] }, before = structuredClone(payload), request = vi.fn().mockResolvedValue(payload), explanation = vi.fn()
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed onExplanation={explanation} />)
  const article = (await screen.findByText('34号塘')).closest('article')!
  const summary = article.querySelector('.pond-alert-value')!
  expect(summary.querySelector('strong')).toHaveTextContent(expected)
  expect(summary).toHaveTextContent('低于设置下限')
  expect(summary.textContent?.includes(unit)).toBe(hasUnit)
  if (alertType === 'RULE') expect(summary).not.toHaveTextContent('当前读数不可用')
  fireEvent.click(screen.getByRole('button', { name: '查看原因' }))
  expect(explanation).toHaveBeenCalledWith('event-a')
  expect(payload).toEqual(before); expect(request).toHaveBeenCalledTimes(1)
  expect(request.mock.calls[0][1]).toBe('GET'); expect(sound.play).not.toHaveBeenCalled()
})
it('轮询去重，个人本浏览器静音只针对本次generation，升级后重新响', async () => {
  vi.useFakeTimers(); let next = structuredClone(sample)
  const request = vi.fn().mockImplementation(async () => next)
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed />)
  await act(async () => {})
  fireEvent.click(screen.getByRole('button', { name: '开启声音' })); await act(async () => {})
  expect(sound.play).toHaveBeenCalledTimes(1)
  await act(async () => vi.advanceTimersByTimeAsync(5000)); expect(sound.play).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('button', { name: '关闭本次声音' }))
  expect(screen.getByText('本浏览器本次声音已关闭')).toBeVisible()
  await act(async () => vi.advanceTimersByTimeAsync(5000)); expect(sound.play).toHaveBeenCalledTimes(1)
  next = { ...sample, items: [{ ...sample.items[0], severity: 'CRITICAL', notification_generation: 2 }] }
  await act(async () => vi.advanceTimersByTimeAsync(5000)); expect(sound.play).toHaveBeenCalledTimes(2)
  expect(screen.getByText('紧急')).toBeVisible()
  expect(request.mock.calls.every(call => call[1] === 'GET')).toBe(true)
})
it('切换公司立即隐藏旧塘，丢弃旧响应并停止旧声音', async () => {
  let finish!: (value: PondAlertPage) => void
  const request = vi.fn().mockResolvedValueOnce(sample).mockImplementationOnce(() => new Promise(resolve => { finish = resolve })), client = clientFor(request)
  const view = render(<PondAlertCenter client={client} company="company-a" allowed />)
  await screen.findByText('34号塘'); fireEvent.click(screen.getByRole('button', { name: '开启声音' })); await act(async () => {})
  view.rerender(<PondAlertCenter client={client} company="company-b" allowed />)
  expect(screen.queryByText('34号塘')).not.toBeInTheDocument()
  expect(screen.getByText('声音未开启')).toBeVisible()
  view.rerender(<PondAlertCenter client={client} company="company-b" allowed={false} />)
  await act(async () => finish(sample))
  expect(screen.queryByText('34号塘')).not.toBeInTheDocument()
  expect(sound.close).toHaveBeenCalled()
})
it('权限错误清空已读数据并关闭声音，不保留旧绿灯', async () => {
  const request = vi.fn().mockResolvedValueOnce(sample).mockRejectedValueOnce(new FarmRequestError('SCOPE_FORBIDDEN', '无权读取', 403))
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed />)
  await screen.findByText('34号塘'); fireEvent.click(screen.getByRole('button', { name: '开启声音' })); await act(async () => {})
  fireEvent.click(screen.getByRole('button', { name: '重新读取' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('操作权限')
  expect(screen.queryByText('34号塘')).not.toBeInTheDocument()
  expect(screen.getByText('声音未开启')).toBeVisible()
  expect(screen.getByRole('button', { name: '开启声音' })).toBeDisabled()
})
it('屏端自定义授权REST读取，不使用农事公司上下文或匿名推送', async () => {
  const request = vi.fn(), readPage = vi.fn().mockResolvedValue(sample)
  render(<PondAlertCenter client={clientFor(request)} company="" allowed compact readPage={readPage} />)
  await screen.findByText('34号塘')
  expect(readPage).toHaveBeenCalledTimes(1); expect(request).not.toHaveBeenCalled()
})
it('测试事件不自动响；试听失败显示可见状态，不伪报已开启', async () => {
  sound.enable.mockRejectedValue(new Error('声音被浏览器阻止'))
  const request = vi.fn().mockResolvedValue({ ...sample, items: [{ ...sample.items[0], test_only: true }] })
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed />)
  await screen.findByText('本地测试'); fireEvent.click(screen.getByRole('button', { name: '开启声音' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('声音被浏览器阻止')
  expect(screen.getByText('声音未开启')).toBeVisible(); expect(sound.play).not.toHaveBeenCalled()
})
it('单基地权限只在页面提示一次基地，跨基地权限逐卡显示，旧响应保留基地', async () => {
  const single = { ...sample, location_context: { single_base: true, base_name: '滨海基地' }, items: [{ ...sample.items[0], show_base_name: false, location_label: '34号塘' }] }
  const request = vi.fn().mockResolvedValueOnce(single).mockResolvedValueOnce(sample), client = clientFor(request)
  const view = render(<PondAlertCenter client={client} company="company-a" allowed />)
  expect(await screen.findByText('当前基地：滨海基地')).toBeVisible()
  expect(screen.queryByText('滨海基地', { exact: true })).not.toBeInTheDocument(); expect(screen.getByText('34号塘')).toBeVisible()
  view.rerender(<PondAlertCenter client={client} company="company-b" allowed />)
  expect(await screen.findByText('滨海基地', { exact: true })).toBeVisible()
  expect(screen.queryByText('当前基地：滨海基地')).not.toBeInTheDocument()
})
it('预警类型字段缺失时拒绝响应，不触发includes崩溃', async () => {
  const request = vi.fn().mockResolvedValue({ ...sample, items: [{ ...sample.items[0], alert_type: undefined }] })
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed />)
  expect(await screen.findByRole('alert')).toHaveTextContent('未完整读取')
  expect(screen.queryByText('34号塘')).not.toBeInTheDocument()
})
it('声音启用迟到结果不能越过公司切换重新开声', async () => {
  let finish!: () => void; sound.enable.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const request = vi.fn().mockResolvedValue(sample), client = clientFor(request)
  const view = render(<PondAlertCenter client={client} company="company-a" allowed />)
  await screen.findByText('34号塘'); fireEvent.click(screen.getByRole('button', { name: '开启声音' }))
  view.rerender(<PondAlertCenter client={client} company="company-b" allowed />)
  await act(async () => finish())
  expect(screen.getByText('声音未开启')).toBeVisible(); expect(sound.play).not.toHaveBeenCalled()
})
const demo = { ...sample, mode: 'DEMO_ONLY', policy: { writes_formal_events: false, sends_wechat: false, diagnosis: false }, items: [{ ...sample.items[0], alert_type: 'PATHOGEN_RISK', type_label: '病毒风险演练', source_type: 'TEST_GENERATOR', test_only: true, observed_at: null }] }
it('病害演练仅本地显式手动读取，与声音/微信/正式统计完全隔离', async () => {
  const request = vi.fn().mockResolvedValue(demo)
  render(<PondDiseaseDemo client={clientFor(request)} company="company-a" local allowed />)
  expect(request).not.toHaveBeenCalled(); fireEvent.click(screen.getByRole('button', { name: '查看演练' }))
  expect(await screen.findByText('病毒风险演练')).toBeVisible()
  expect(screen.getByText('尚无现场病原检测结果')).toBeVisible()
  expect(request.mock.calls[0][0]).toBe('/organizations/company-a/alert-center/demo')
  expect(request).toHaveBeenCalledTimes(1); expect(sound.enable).not.toHaveBeenCalled(); expect(sound.play).not.toHaveBeenCalled()
  expect(screen.queryByRole('button', { name: /声音|通知|确认/ })).not.toBeInTheDocument()
})
it('非本地无演练入口；隔离标记缺失或含真实采样时间时拒绝演练', async () => {
  const request = vi.fn().mockResolvedValue({ ...demo, items: [{ ...demo.items[0], observed_at: '2026-10-19T00:00:00Z' }] }), client = clientFor(request)
  const view = render(<PondDiseaseDemo client={client} company="company-a" local={false} allowed />)
  expect(screen.queryByRole('button', { name: '查看演练' })).not.toBeInTheDocument(); expect(request).not.toHaveBeenCalled()
  view.rerender(<PondDiseaseDemo client={client} company="company-a" local allowed />)
  fireEvent.click(screen.getByRole('button', { name: '查看演练' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('隔离标记不完整'); expect(screen.queryByText('病毒风险演练')).not.toBeInTheDocument()
})
it('后台运行不代表全塘覆盖，200塘仅1塘配置时醒目显示未配置及未核实数量', async () => {
  const request = vi.fn().mockResolvedValue({ ...sample, health: { ...sample.health, unconfigured_units: 199, unknown_sensor_units: 199 } })
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed />)
  expect(await screen.findByText('监测覆盖待完善')).toBeVisible()
  expect(screen.getByText('基础预警未配置 199 塘')).toBeVisible()
  expect(screen.getByText('探头接入尚未核实 199 塘')).toBeVisible()
  expect(screen.getByText('后台监测运行中')).toBeVisible()
})
it('活动公司规则事件与基础配置缺口分别显示，不把已有事件当作监测运行证明', async () => {
  const value = { ...sample, items: [{ ...sample.items[0], alert_type: 'RULE', type_label: '组合条件预警' }], health: { ...sample.health, evaluation_state: 'NOT_STARTED', unconfigured_units: 1 } }
  const before = structuredClone(value), request = vi.fn().mockResolvedValue(value)
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed />)
  expect(await screen.findByText('基础预警未配置 1 塘')).toBeVisible()
  expect(screen.getByText('监测尚未启动')).toBeVisible()
  expect(screen.getByText('组合条件预警')).toBeVisible()
  expect(screen.queryByText('后台监测运行中')).not.toBeInTheDocument()
  expect(value).toEqual(before)
  expect(request.mock.calls.every(call => call[1] === 'GET')).toBe(true)
  expect(sound.play).not.toHaveBeenCalled()
})
it.each([false, true])('鱼种标准未齐与混养冲突在后台/大屏compact=%s可见，不生成额外声音', async compact => {
  const request = vi.fn().mockResolvedValue({ ...sample, items: [], health: { ...sample.health, standard_incomplete_units: 3, standard_conflict_units: 1 } })
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed compact={compact} />)
  expect(await screen.findByText('鱼种标准未齐 3塘')).toBeVisible(); expect(screen.getByText('混养标准冲突 1塘')).toBeVisible()
})
it('旧后端未提供鱼种标准覆盖数量时不能默认为零', async () => {
  const request = vi.fn().mockResolvedValue(sample)
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed />)
  expect(await screen.findByText('鱼种标准覆盖尚未核实')).toBeVisible(); expect(screen.queryByText('鱼种标准未齐 0塘')).not.toBeInTheDocument()
})
it('旧接口缺少覆盖字段时显示尚未核实，不补成0塘', async () => {
  const request = vi.fn().mockResolvedValue(sample)
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed />)
  expect(await screen.findByText('基础预警未配置塘数尚未核实')).toBeVisible()
  expect(screen.getByText('探头接入覆盖尚未核实')).toBeVisible()
  expect(screen.queryByText('基础预警未配置 0 塘')).not.toBeInTheDocument()
  expect(screen.queryByText('探头接入尚未核实 0 塘')).not.toBeInTheDocument()
})

it('地块没有塘口编号时按名称显示，整页预警不因此读取失败', async () => {
  const request = vi.fn().mockResolvedValue({ ...sample, items: [{ ...sample.items[0], pond_code: null, pond_name: '龙眼一区', type_label: '土壤湿度偏低' }] })
  render(<PondAlertCenter client={clientFor(request)} company="company-a" allowed />)
  expect(await screen.findByText('龙眼一区')).toBeVisible()
  expect(screen.queryByText(/预警数据未完整读取/)).toBeNull()
})
