import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient, FarmRequestError } from '../api/farm'
import AdminSidebar from '../AdminSidebar'
import AlertList from './AlertList'
import AlertDefaultsDialog from './AlertDefaultsDialog'
import { AlertPondSettings, TestSendCard } from './AlertSettings'
import { AdminRequestError } from '../api/http'
import { alertError, alertTitle, groupTimeline, measureOptions, measureOptionsFor, metricName, myOaState, recipientOaState, waveSummary, type AlertDetail, type AlertLog, type AlertRow, type UnitAlertSettings } from './api'
import { BADGE_FIRST_MS, useAlertBadge } from './useAlertBadge'
import { FARM_COMPANY_EVENT } from '../pondBoard/useFarmCompany'
import { openCompany } from '../test/farmCompany'

const row = (over: Partial<AlertRow>): AlertRow => ({
  alert_id: 'a1', unit_id: 'u1', unit_name: '1号塘', unit_code: null, station_name: '示例基地', kind: 'WATER', metric_code: 41206,
  metric_name: '溶解氧', unit: 'mg/L', severity: 'WARNING', condition: 'ACTIVE', handling: 'NONE', display_state: 'OPEN',
  last_value: '3.6', peak_value: '3.4', threshold_text: '低于预警下限 4', opened_at: '2026-11-18T03:00:00Z', recovered_at: null,
  duration_minutes: 12, claimed_by_name: null, claimed_at: null, handled_by_name: null, handled_at: null,
  claimed_by_me: false, handled_by_me: false, revision: 1, ...over,
})
const log = (over: Partial<AlertLog>): AlertLog => ({ log_id: 'l', at: '2026-11-18T03:00:00Z', kind: 'NOTE', actor_name: null, measures: [], note: null, photo_ids: [], payload: null, ...over })
const detailOf = (base: AlertRow, over: Partial<AlertDetail> = {}): AlertDetail => ({
  ...base, logs: [], deliveries: [], no_channel_users: [], series: [], suggestion: '开增氧机，暂停投喂，30 分钟后复看读数', ...over,
})

type Handler = (path: string, method: string, body: unknown) => unknown
function mockFarm(handler: Handler, permissions = ['iot.alerts.read', 'iot.alerts.configure']) {
  const calls: Array<[string, string, unknown]> = []
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
    calls.push([path, method, body])
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '华海' }], has_more: false, next_cursor: null }
    if (path.endsWith('/bootstrap')) return { member: { permissions }, units: [{ unit_id: 'u1', name: '1号塘' }, { unit_id: 'u2', name: '2号塘' }], stations: [] }
    const result = handler(path, method, body)
    if (result instanceof Error) throw result
    return result
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  return calls
}

beforeEach(() => openCompany('o'))
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); window.history.replaceState(null, '', '/') })

it('renders counts and critical first', async () => {
  const warning = row({ alert_id: 'w', unit_name: '5号塘', metric_name: '水质 pH', unit: null, last_value: '9.3', opened_at: '2026-11-18T04:00:00Z' })
  const critical = row({ alert_id: 'c', unit_name: '3号塘', severity: 'CRITICAL', last_value: '2.8', threshold_text: '低于严重下限 3' })
  mockFarm(path => (path.includes('/alerts?') ? { items: [warning, critical], counts: { active: 2, handling: 1, recovered_today: 5 }, next_cursor: null } : {}))
  render(<AlertList />)
  const items = await screen.findAllByRole('listitem')
  expect(items[0]).toHaveTextContent('3号塘 · 溶解氧')
  expect(within(items[0]).getByText('严重 · 进行中')).toBeInTheDocument()
  expect(within(items[0]).getByText('低于严重下限 3')).toBeInTheDocument()
  expect(items[1]).toHaveTextContent('5号塘 · pH')
  expect(within(screen.getByRole('group', { name: '进行中' })).getByText('2')).toBeInTheDocument()
  expect(within(screen.getByRole('group', { name: '处理中' })).getByText('1')).toBeInTheDocument()
  expect(within(screen.getByRole('group', { name: '今日已恢复' })).getByText('5')).toBeInTheDocument()
  // 切到“已结束”时按 status=ended 重新读取
  fireEvent.click(screen.getByRole('radio', { name: '已结束' }))
  await waitFor(() => expect(FarmClient.prototype.request).toHaveBeenCalledWith(expect.stringContaining('/alerts?status=ended'), ))
})

it('claim conflict shows who', async () => {
  const open = row({})
  const calls = mockFarm((path, method) => {
    if (method === 'POST' && path.endsWith('/claim')) return new FarmRequestError('ALREADY_CLAIMED', '已由李工处理', 409)
    if (path.includes('/alerts?')) return { items: [open], counts: { active: 1, handling: 0, recovered_today: 0 }, next_cursor: null }
    return {}
  })
  render(<AlertList />)
  const [item] = await screen.findAllByRole('listitem')
  fireEvent.click(within(item).getByRole('button', { name: /^我来处理：/ }))
  // 页面里还有 Toast 的空 role=alert 区域，按文字找到提示再确认它是 alert
  expect(await screen.findByText('已由李工处理')).toHaveAttribute('role', 'alert')
  const claim = calls.find(([path, method]) => method === 'POST' && path.endsWith('/claim'))
  expect(claim?.[0]).toBe('/organizations/o/alerts/a1/claim')
  expect(claim?.[2]).toMatchObject({ revision: 1 })
  expect(typeof (claim?.[2] as { client_command_id: unknown }).client_command_id).toBe('string')
  // 列表重新读取，看到当前状态
  await waitFor(() => expect(calls.filter(([path]) => path.includes('/alerts?')).length).toBeGreaterThan(1))
})

it('claim conflict inside the drawer shows who and refreshes the handler', async () => {
  const claimed = row({ display_state: 'CLAIMED', handling: 'CLAIMED', claimed_by_name: '李工', revision: 3 })
  let detailReads = 0
  mockFarm((path, method) => {
    if (method === 'POST' && path.endsWith('/handle')) return new FarmRequestError('ALREADY_CLAIMED', '已由李工处理，请刷新后再看', 409)
    if (path.includes('/alerts?')) return { items: [claimed], counts: { active: 0, handling: 1, recovered_today: 0 }, next_cursor: null }
    if (path.endsWith('/alerts/a1')) { detailReads += 1; return detailOf(claimed) }
    return {}
  })
  render(<AlertList />)
  const [item] = await screen.findAllByRole('listitem')
  expect(within(item).getByText('预警 · 李工处理中')).toBeInTheDocument()
  fireEvent.click(within(item).getByRole('button', { name: /^查看：/ }))
  const dialog = await screen.findByRole('dialog')
  expect(await within(dialog).findByText(/李工正在处理/)).toBeInTheDocument()
  fireEvent.click(within(dialog).getByLabelText('换水'))
  fireEvent.click(within(dialog).getByRole('button', { name: '已处理' }))
  expect(await within(dialog).findByText('已由李工处理，请刷新后再看')).toBeInTheDocument()
  await waitFor(() => expect(detailReads).toBe(2))
})

it('handle form requires a measure', async () => {
  const open = row({ revision: 2 })
  const calls = mockFarm((path, method) => {
    if (method === 'POST' && path.endsWith('/claim')) return detailOf({ ...open, display_state: 'CLAIMED', handling: 'CLAIMED', claimed_by_name: '王师傅', claimed_by_me: true, revision: 3 })
    if (method === 'POST' && path.endsWith('/handle')) return detailOf({ ...open, display_state: 'HANDLED', handling: 'HANDLED', handled_by_name: '我', revision: 4 })
    if (path.includes('/alerts?')) return { items: [open], counts: { active: 1, handling: 0, recovered_today: 0 }, next_cursor: null }
    if (path.endsWith('/alerts/a1')) return detailOf({ ...open, display_state: 'CLAIMED', handling: 'CLAIMED', claimed_by_name: '王师傅', claimed_by_me: true, revision: 3 })
    return {}
  })
  render(<AlertList />)
  const [item] = await screen.findAllByRole('listitem')
  fireEvent.click(within(item).getByRole('button', { name: /^我来处理：/ }))
  const dialog = await screen.findByRole('dialog')
  const submit = await within(dialog).findByRole('button', { name: '已处理' })
  // 自己认领的：不提示“王师傅正在处理…提交后改由你处理”
  expect(within(dialog).getByText(/你已认领这条预警/)).toBeInTheDocument()
  expect(within(dialog).queryByText(/正在处理。你也可以直接填写/)).not.toBeInTheDocument()
  fireEvent.click(submit)
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('请至少选一项处理措施')
  expect(calls.some(([path]) => path.endsWith('/handle'))).toBe(false)
  // 水质预警没有“同时生成报修工单”
  expect(within(dialog).queryByLabelText('同时生成报修工单')).not.toBeInTheDocument()
  fireEvent.click(within(dialog).getByLabelText('开增氧机'))
  fireEvent.click(within(dialog).getByLabelText('停止投喂'))
  fireEvent.change(within(dialog).getByLabelText('备注'), { target: { value: '开了 2 台增氧机' } })
  fireEvent.click(submit)
  await waitFor(() => expect(calls.some(([path]) => path.endsWith('/handle'))).toBe(true))
  const handle = calls.find(([path]) => path.endsWith('/handle'))!
  expect(handle[0]).toBe('/organizations/o/alerts/a1/handle')
  expect(handle[2]).toMatchObject({ revision: 3, measures: ['AERATOR_ON', 'STOP_FEED'], note: '开了 2 台增氧机', photo_ids: [], create_work_order: false })
})

it('device handle creates a repair order by default and shows why one was skipped', async () => {
  const device = row({ alert_id: 'd1', kind: 'DEVICE', metric_code: null, metric_name: '设备离线', unit: null, last_value: null, threshold_text: '网关离线 ≥ 30 分钟',
    display_state: 'CLAIMED', handling: 'CLAIMED', claimed_by_name: '我', claimed_by_me: true, revision: 5 })
  const calls = mockFarm((path, method) => {
    if (method === 'POST' && path.endsWith('/handle')) return { ...detailOf({ ...device, display_state: 'HANDLED', handling: 'HANDLED' }), work_order: { created: false, reason: '无权限创建报修单，请联系设备负责人' } }
    if (path.includes('/alerts?')) return { items: [device], counts: { active: 0, handling: 1, recovered_today: 0 }, next_cursor: null }
    if (path.endsWith('/alerts/d1')) return detailOf(device)
    return {}
  })
  render(<AlertList />)
  const [item] = await screen.findAllByRole('listitem')
  expect(within(item).getByText('离线')).toBeInTheDocument()
  fireEvent.click(within(item).getByRole('button', { name: /^查看：/ }))
  const dialog = await screen.findByRole('dialog')
  const order = await within(dialog).findByLabelText('同时生成报修工单')
  // 没选“设备检修”时不会生成：显示为未勾选且不可用，避免看起来像会开单
  expect(order).not.toBeChecked()
  expect(order).toBeDisabled()
  fireEvent.click(within(dialog).getByLabelText('设备检修'))
  expect(order).toBeEnabled()
  expect(order).toBeChecked() // 选了之后默认勾选
  fireEvent.click(within(dialog).getByRole('button', { name: '已处理' }))
  expect(await screen.findByText('已处理。报修单没有生成：无权限创建报修单，请联系设备负责人')).toBeInTheDocument()
  expect(calls.find(([path]) => path.endsWith('/handle'))?.[2]).toMatchObject({ measures: ['DEVICE_REPAIR'], create_work_order: true })
})

it('设备离线预警只给“设备检修 / 误报 / 其他”三项措施，水质预警保持原列表', async () => {
  expect(measureOptionsFor('DEVICE').map(([code]) => code)).toEqual(['DEVICE_REPAIR', 'FALSE_ALARM', 'OTHER'])
  expect(measureOptionsFor('WATER').map(([, label]) => label)).toEqual(['开增氧机', '换水', '停止投喂', '减少投喂', '用药', '设备检修', '误报', '其他'])
  const device = row({ alert_id: 'd2', kind: 'DEVICE', metric_code: null, metric_name: '设备离线', unit: null, last_value: null,
    display_state: 'CLAIMED', handling: 'CLAIMED', claimed_by_name: '我', claimed_by_me: true })
  mockFarm(path => {
    if (path.includes('/alerts?')) return { items: [device], counts: { active: 0, handling: 1, recovered_today: 0 }, next_cursor: null }
    if (path.endsWith('/alerts/d2')) return detailOf(device)
    return {}
  })
  render(<AlertList />)
  const [item] = await screen.findAllByRole('listitem')
  fireEvent.click(within(item).getByRole('button', { name: /^查看：/ }))
  const dialog = await screen.findByRole('dialog')
  const group = await within(dialog).findByRole('group', { name: '处理措施（可多选）' })
  expect(within(group).getAllByRole('checkbox').map(box => box.closest('label')?.textContent)).toEqual(['设备检修', '误报', '其他'])
  expect(within(dialog).queryByLabelText('开增氧机')).not.toBeInTheDocument()
  expect(within(dialog).queryByLabelText('换水')).not.toBeInTheDocument()
  expect(within(dialog).getByLabelText('同时生成报修工单')).toBeInTheDocument()
})

it('未认领预警可先查看：抽屉显示建议与时间线，处理区只有“我来处理”，认领后才出现措施表单', async () => {
  const open = row({ revision: 2 })
  const claimed = detailOf({ ...open, display_state: 'CLAIMED', handling: 'CLAIMED', claimed_by_name: '我', claimed_by_me: true, revision: 3 })
  const calls = mockFarm((path, method) => {
    if (method === 'POST' && path.endsWith('/claim')) return claimed
    if (path.includes('/alerts?')) return { items: [open], counts: { active: 1, handling: 0, recovered_today: 0 }, next_cursor: null }
    if (path.endsWith('/alerts/a1')) return detailOf(open, { logs: [log({ log_id: 'o', kind: 'OPENED' })] })
    return {}
  })
  render(<AlertList />)
  const [item] = await screen.findAllByRole('listitem')
  // 行内：主按钮“我来处理”旁边有次要按钮“查看”
  expect(within(item).getByRole('button', { name: /^我来处理：/ })).toBeInTheDocument()
  fireEvent.click(within(item).getByRole('button', { name: /^查看：/ }))
  const dialog = await screen.findByRole('dialog')
  expect(await within(dialog).findByText('开增氧机，暂停投喂，30 分钟后复看读数')).toBeInTheDocument()
  expect(within(within(dialog).getByRole('list', { name: '处理记录' })).getByText('开始预警')).toBeInTheDocument()
  // 只看不认领：没有措施表单，也没有发出认领请求
  expect(within(dialog).queryByRole('group', { name: '处理措施（可多选）' })).not.toBeInTheDocument()
  expect(within(dialog).queryByRole('button', { name: '已处理' })).not.toBeInTheDocument()
  expect(calls.some(([path, method]) => method === 'POST' && path.endsWith('/claim'))).toBe(false)
  fireEvent.click(within(dialog).getByRole('button', { name: '我来处理' }))
  expect(await within(dialog).findByRole('group', { name: '处理措施（可多选）' })).toBeInTheDocument()
  expect(within(dialog).getByRole('button', { name: '已处理' })).toBeInTheDocument()
  expect(calls.find(([path, method]) => method === 'POST' && path.endsWith('/claim'))?.[2]).toMatchObject({ revision: 2 })
})

it('detail warns about people without any channel and groups notification waves', async () => {
  const open = row({ severity: 'CRITICAL' })
  const notified = (id: string, user: string, channel: string, kind = 'NOTIFIED', purpose = 'OPEN', seq = 0) =>
    log({ log_id: id, kind, note: `${user}·${channel}`, payload: { user_id: user, channel, purpose, seq, reason: null } })
  const logs = [
    log({ log_id: 'o', kind: 'OPENED', payload: { severity: 'CRITICAL', threshold_text: '低于严重下限 3' } }),
    notified('n1', '王师傅', 'MINIAPP'), notified('n2', '王师傅', 'SMS'), notified('n3', '李工', 'MINIAPP'), notified('n4', '张三', 'SMS', 'NOTIFY_FAILED'),
    notified('r1', '王师傅', 'MINIAPP', 'NOTIFIED', 'REMIND', 1),
  ]
  mockFarm(path => {
    if (path.includes('/alerts?')) return { items: [{ ...open, display_state: 'HANDLED', handling: 'HANDLED' }], counts: { active: 0, handling: 1, recovered_today: 0 }, next_cursor: null }
    if (path.endsWith('/alerts/a1')) return detailOf(open, { logs, no_channel_users: ['张三', ''], deliveries: [
      { user_id: 'z3', user_name: '张三', channel: 'SMS', purpose: 'OPEN', status: 'FAILED', reason: '没有验证手机号', at: null },
      // 两个同名的“李工”：按 user_id 分开
      { user_id: 'l1', user_name: '李工', channel: 'MINIAPP', purpose: 'OPEN', status: 'SENT', reason: null, at: null },
      { user_id: 'l2', user_name: '李工', channel: 'MINIAPP', purpose: 'OPEN', status: 'SKIPPED', reason: '没有订阅次数', at: null },
    ] })
    return {}
  })
  render(<AlertList />)
  const [item] = await screen.findAllByRole('listitem')
  fireEvent.click(within(item).getByRole('button', { name: /^查看：/ }))
  const dialog = await screen.findByRole('dialog')
  // 空名字显示为“未命名成员”
  expect(await within(dialog).findByText('以下人员收不到提醒：张三、未命名成员')).toBeInTheDocument()
  const timeline = within(dialog).getByRole('list', { name: '处理记录' })
  // OPENED + 两个通知波次 = 3 行，而不是 6 行
  expect(within(timeline).getAllByRole('listitem')).toHaveLength(3)
  expect(within(timeline).getByText('开始提醒：已通知 2 人（小程序 2、短信 1），1 条失败')).toBeInTheDocument()
  const toggles = within(timeline).getAllByRole('button', { name: '查看明细' })
  fireEvent.click(toggles[0])
  expect(within(timeline).getByText('未送达：张三·SMS')).toBeInTheDocument()
  const results = within(dialog).getByRole('list', { name: '通知结果' })
  expect(within(results).getByText('没有验证手机号')).toBeInTheDocument()
  expect(within(results).getAllByText('李工')).toHaveLength(2)
})

it('groupTimeline merges per wave and keeps other entries in order', () => {
  const entries = groupTimeline([
    log({ log_id: '1', kind: 'OPENED' }),
    log({ log_id: '2', kind: 'NOTIFIED', payload: { user_id: 'u1', channel: 'MINIAPP', purpose: 'OPEN', seq: 0 } }),
    log({ log_id: '3', kind: 'CLAIMED', actor_name: '李工' }),
    log({ log_id: '4', kind: 'NOTIFIED', payload: { user_id: 'u2', channel: 'WECHAT_OA', purpose: 'OPEN', seq: 0 } }),
  ])
  expect(entries.map(e => (e.type === 'wave' ? 'wave' : e.log.kind))).toEqual(['OPENED', 'wave', 'CLAIMED'])
  const wave = entries[1]
  expect(wave.type === 'wave' && waveSummary(wave)).toBe('已通知 2 人（小程序 1、服务号 1）')
})

it('alertError shows the server message without the trace id (IAM session errors)', () => {
  expect(alertError(new AdminRequestError('ALREADY_CLAIMED', 'trace-123', '已由李工处理', 409))).toBe('已由李工处理')
  expect(alertError(new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE'))).toBe('网络不稳定，没有成功。填写的内容还在，请稍后再试。')
  expect(alertError(new AdminRequestError('SCOPE_FORBIDDEN', undefined, 'x', 403))).toBe('你没有这项操作的权限，请联系公司负责人开通。')
})

// ---------------------------------------------------------------- 提醒设置

const settings = (over: Partial<UnitAlertSettings> = {}): UnitAlertSettings => ({
  unit_id: 'u1', version: 4,
  items: [
    { metric_code: 41206, name: '溶解氧', unit: 'mg/L', enabled: true, configured: true, warn_low: '4', warn_high: null, crit_low: '3', crit_high: null, sustain_minutes: 5, probe_state: 'OK', last_value: '5.2', last_observed_at: '2026-11-18T03:00:00Z' },
    { metric_code: 41202, name: '水质 pH', unit: null, enabled: false, configured: false, warn_low: '6.5', warn_high: '9', crit_low: '6', crit_high: '9.5', sustain_minutes: 15, probe_state: 'UNBOUND', last_value: null, last_observed_at: null },
  ],
  recipients: [
    { user_id: 'r1', name: '王师傅', source: 'RESPONSIBLE', channels: { miniapp_remaining: 3, oa_bound: false, sms: true } },
    { user_id: 'r2', name: '李工', source: 'MANUAL', channels: { miniapp_remaining: 0, oa_bound: false, sms: false } },
  ],
  recipients_fallback: false, recipients_version: 987654321,
  metric_options: [{ code: 41206, name: '溶解氧', unit: 'mg/L' }, { code: 41202, name: '水质 pH', unit: null }, { code: 41207, name: '氨氮', unit: 'mg/L' }],
  ...over,
})
function mountPond(handler: Handler = () => undefined) {
  const client = new FarmClient()
  const calls: Array<[string, string, unknown]> = []
  vi.spyOn(client, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
    calls.push([path, method, body])
    const result = handler(path, method, body)
    if (result instanceof Error) throw result
    if (result !== undefined) return result
    if (path.endsWith('/alert-items')) return settings()
    if (path.includes('/members')) return { items: [{ membership_id: 'm3', user_id: 'r3', display_name: '赵六', status: 'ACTIVE' }], has_more: false, next_cursor: null }
    if (path.endsWith('/me/alert-channels')) return { miniapp: { configured: true, available: true, remaining: 2 }, oa: { configured: false, bound: false }, sms: { configured: true, phone_verified: true } }
    return {}
  })
  render(<AlertPondSettings client={client} org="o" unitId="u1" canConfigure />)
  return calls
}

it('settings warn must be wider', async () => {
  const calls = mountPond((path, method) => (method === 'PUT' && path.endsWith('/alert-items') ? settings({ version: 5 }) : undefined))
  const oxygen = await screen.findByRole('group', { name: '溶解氧' })
  // 严重下限必须比预警下限更低（预警范围比严重范围宽松）
  fireEvent.change(within(oxygen).getByLabelText('严重下限'), { target: { value: '4.5' } })
  fireEvent.click(screen.getByRole('button', { name: '保存提醒项' }))
  expect(await within(oxygen).findByRole('alert')).toHaveTextContent('严重下限必须比预警下限更低')
  expect(calls.some(([, method]) => method === 'PUT')).toBe(false)
  // 预警下限必须小于预警上限
  fireEvent.change(within(oxygen).getByLabelText('严重下限'), { target: { value: '3' } })
  fireEvent.change(within(oxygen).getByLabelText('预警上限'), { target: { value: '3.5' } })
  fireEvent.click(screen.getByRole('button', { name: '保存提醒项' }))
  expect(await within(oxygen).findByRole('alert')).toHaveTextContent('预警下限必须小于预警上限')
  expect(calls.some(([, method]) => method === 'PUT')).toBe(false)
  // 改对后保存：带 expected_version，整塘提交
  fireEvent.change(within(oxygen).getByLabelText('预警上限'), { target: { value: '' } })
  fireEvent.click(within(screen.getByRole('group', { name: 'pH' })).getByRole('switch', { name: '开启' }))
  fireEvent.click(screen.getByRole('button', { name: '保存提醒项' }))
  await waitFor(() => expect(calls.some(([, method]) => method === 'PUT')).toBe(true))
  const put = calls.find(([, method]) => method === 'PUT')!
  expect(put[0]).toBe('/organizations/o/units/u1/alert-items')
  expect(put[2]).toMatchObject({
    expected_version: 4,
    items: [
      { metric_code: 41206, enabled: true, warn_low: '4', warn_high: null, crit_low: '3', crit_high: null, sustain_minutes: 5 },
      { metric_code: 41202, enabled: true, warn_low: '6.5', warn_high: '9', crit_low: '6', crit_high: '9.5', sustain_minutes: 15 },
    ],
  })
  expect(await screen.findByRole('status')).toHaveTextContent('提醒项已保存')
})

it('settings require at least one item before saving', async () => {
  const calls = mountPond()
  await screen.findByRole('group', { name: '溶解氧' })
  fireEvent.click(screen.getByRole('button', { name: '移除溶解氧' }))
  fireEvent.click(screen.getByRole('button', { name: '移除pH' }))
  fireEvent.click(screen.getByRole('button', { name: '保存提醒项' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('请至少保留一项提醒')
  expect(calls.some(([, method]) => method === 'PUT')).toBe(false)
})

it('recipients save sends recipients_version and flags unreachable people', async () => {
  const calls = mountPond((path, method) => (method === 'PUT' && path.endsWith('/alert-recipients') ? settings({ recipients_version: 1 }) : undefined))
  const people = await screen.findByRole('list', { name: '接收人' })
  const li = within(people).getAllByRole('listitem')
  expect(li[0]).toHaveTextContent('小程序还能收 3 条 · 服务号未绑定 · 短信可用')
  expect(li[1]).toHaveTextContent('收不到任何提醒')
  await waitFor(() => expect(screen.getByLabelText('添加接收人')).toBeEnabled())
  fireEvent.change(screen.getByLabelText('添加接收人'), { target: { value: 'r3' } })
  fireEvent.click(screen.getByRole('button', { name: '添加接收人' }))
  await waitFor(() => expect(calls.some(([path, method]) => method === 'PUT' && path.endsWith('/alert-recipients'))).toBe(true))
  expect(calls.find(([path, method]) => method === 'PUT' && path.endsWith('/alert-recipients'))?.[2]).toMatchObject({ expected_version: 987654321, user_ids: ['r2', 'r3'] })
})

it('test send shows per-channel result', async () => {
  const client = new FarmClient()
  const request = vi.spyOn(client, 'request').mockImplementation(async (path: string, method = 'GET') => {
    if (path.endsWith('/me/alert-channels')) return { miniapp: { configured: true, available: true, remaining: 2 }, oa: { configured: false, bound: false }, sms: { configured: true, phone_verified: true } }
    if (method === 'POST' && path.endsWith('/alert-test')) return {
      results: [
        { channel: 'MINIAPP', status: 'SENT', reason: null },
        { channel: 'WECHAT_OA', status: 'NOT_CONFIGURED', reason: '服务号未配置' },
        { channel: 'SMS', status: 'FAILED', reason: '短信模板未审核' },
      ], status: 'DONE', replayed: false,
    }
    return {}
  })
  render(<TestSendCard client={client} org="o" />)
  expect(await screen.findByText('你的通知方式：小程序还能收 2 条 · 服务号未开通 · 短信可用')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '发送测试提醒' }))
  const results = await screen.findByRole('list', { name: '测试结果' })
  const items = within(results).getAllByRole('listitem')
  expect(items[0]).toHaveTextContent('小程序已送达')
  expect(items[1]).toHaveTextContent('服务号未配置服务号未配置')
  expect(items[2]).toHaveTextContent('短信失败短信模板未审核')
  const post = request.mock.calls.find(([path, method]) => method === 'POST' && String(path).endsWith('/alert-test'))
  expect(post?.[0]).toBe('/organizations/o/alert-test')
  expect(typeof (post?.[2] as { client_command_id: unknown }).client_command_id).toBe('string')
})

it('test send too frequent shows the server message', async () => {
  const client = new FarmClient()
  vi.spyOn(client, 'request').mockImplementation(async (path: string, method = 'GET') => {
    if (method === 'POST') throw new FarmRequestError('ALERT_TEST_TOO_FREQUENT', '测试提醒发得太频繁，请 30 秒后再试', 429)
    if (path.endsWith('/me/alert-channels')) throw new FarmRequestError('HTTP_500', 'x', 500)
    return {}
  })
  render(<TestSendCard client={client} org="o" />)
  fireEvent.click(screen.getByRole('button', { name: '发送测试提醒' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('测试提醒发得太频繁，请 30 秒后再试')
})

// ---------------------------------------------------------------- 侧栏红点

it('sidebar shows alerts badge', () => {
  const select = vi.fn()
  window.localStorage.removeItem('huahai.admin.navigation.groups.v2')
  render(<AdminSidebar page="overview" onSelect={select} badges={{ alerts: 3 }} />)
  // 分组默认收起：角标先上浮在“预警”组标题上，展开后显示在页面上
  fireEvent.click(screen.getByRole('button', { name: '预警（3 条进行中）' }))
  const entry = screen.getByRole('button', { name: '预警列表（3 条进行中）' })
  expect(within(entry).getByText('3')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '提醒设置' })).toBeInTheDocument()
  // “系统安全事件”在默认收起的“系统”组里
  fireEvent.click(screen.getByRole('button', { name: '系统' }))
  expect(screen.getByRole('button', { name: '系统安全事件' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '安全告警' })).not.toBeInTheDocument()
  fireEvent.click(entry)
  expect(select).toHaveBeenCalledWith('alerts')
})

it('sidebar hides the badge when nothing is open', () => {
  window.localStorage.removeItem('huahai.admin.navigation.groups.v2')
  render(<AdminSidebar page="overview" onSelect={vi.fn()} badges={{ alerts: 0 }} />)
  fireEvent.click(screen.getByRole('button', { name: '预警' }))
  expect(screen.getByRole('button', { name: '预警列表' })).toBeInTheDocument()
})

function Badge() {
  const count = useAlertBadge(true)
  return <output aria-label="红点">{count ?? '无'}</output>
}

it('badge polls the active count of the company in the address bar and pauses when hidden', async () => {
  vi.useFakeTimers()
  window.history.replaceState(null, '', '/?workspace=ponds&company_id=o9')
  let active = 4
  const request = vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    if (path.startsWith('/organizations/o9/alerts?')) return { items: [], counts: { active, handling: 0, recovered_today: 0 }, next_cursor: null }
    return {}
  })
  render(<Badge />)
  expect(screen.getByLabelText('红点')).toHaveTextContent('无')
  await act(async () => { await vi.advanceTimersByTimeAsync(BADGE_FIRST_MS) })
  expect(screen.getByLabelText('红点')).toHaveTextContent('4')
  expect(request).toHaveBeenCalledWith('/organizations/o9/alerts?status=active&limit=1')
  // 标签页隐藏时不读
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
  active = 6
  const before = request.mock.calls.length
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
  expect(request.mock.calls.length).toBe(before)
  // 回到前台立即刷新
  visibility.mockReturnValue('visible')
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')); await vi.advanceTimersByTimeAsync(0) })
  expect(screen.getByLabelText('红点')).toHaveTextContent('6')
})

// ---------------------------------------------------------------- 修复第 1 轮

it('load more is discarded when the status changes before it returns (I4)', async () => {
  const ended = row({ alert_id: 'e1', condition: 'RECOVERED', display_state: 'RECOVERED', unit_name: '已结束塘' })
  const active = row({ alert_id: 'n1', unit_name: '进行中塘' })
  let releaseMore: (value: unknown) => void = () => undefined
  mockFarm(path => {
    if (path.includes('cursor=c2')) return new Promise(resolve => { releaseMore = resolve })
    if (path.includes('status=ended')) return { items: [ended], counts: { active: 1, handling: 0, recovered_today: 1 }, next_cursor: 'c2' }
    if (path.includes('/alerts?')) return { items: [active], counts: { active: 1, handling: 0, recovered_today: 1 }, next_cursor: null }
    return {}
  })
  render(<AlertList />)
  await screen.findByText('进行中塘 · 溶解氧')
  fireEvent.click(screen.getByRole('radio', { name: '已结束' }))
  await screen.findByText('已结束塘 · 溶解氧')
  fireEvent.click(screen.getByRole('button', { name: '加载更多' }))
  fireEvent.click(screen.getByRole('radio', { name: '进行中' }))
  await screen.findByText('进行中塘 · 溶解氧')
  await act(async () => { releaseMore({ items: [row({ alert_id: 'old2', unit_name: '旧查询第二页' })], counts: { active: 9, handling: 9, recovered_today: 9 }, next_cursor: 'c3' }) })
  expect(screen.queryByText('旧查询第二页 · 溶解氧')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '加载更多' })).not.toBeInTheDocument()
  expect(within(screen.getByRole('group', { name: '进行中' })).getByText('1')).toBeInTheDocument()
})

it('auto refresh after load more keeps the loaded rows and only updates counts (M3)', async () => {
  let active = 1
  mockFarm(path => {
    if (path.includes('cursor=c2')) return { items: [row({ alert_id: 'p2', unit_name: '第二页塘' })], counts: { active, handling: 0, recovered_today: 0 }, next_cursor: null }
    if (path.includes('/alerts?')) return { items: [row({ alert_id: 'p1', unit_name: '第一页塘' })], counts: { active, handling: 0, recovered_today: 0 }, next_cursor: 'c2' }
    return {}
  })
  render(<AlertList />)
  await screen.findByText('第一页塘 · 溶解氧')
  fireEvent.click(screen.getByRole('button', { name: '加载更多' }))
  await screen.findByText('第二页塘 · 溶解氧')
  active = 7
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  await waitFor(() => expect(within(screen.getByRole('group', { name: '进行中' })).getByText('7')).toBeInTheDocument())
  expect(screen.getByText('第二页塘 · 溶解氧')).toBeInTheDocument()
  expect(screen.getByText(/列表暂停自动刷新/)).toBeInTheDocument()
})

it('quiet refresh failure keeps the list and says the data is stale (M4)', async () => {
  let fail = false
  mockFarm(path => {
    if (path.includes('/alerts?')) return fail ? new FarmRequestError('HTTP_502', 'x', 502) : { items: [row({})], counts: { active: 1, handling: 0, recovered_today: 0 }, next_cursor: null }
    return {}
  })
  render(<AlertList />)
  await screen.findByText('1号塘 · 溶解氧')
  fail = true
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  expect(await screen.findByText(/自动刷新没有成功/)).toHaveAttribute('role', 'status')
  expect(screen.getByText('1号塘 · 溶解氧')).toBeInTheDocument()
})

it('items save conflict keeps the draft, offers 载入最新, and the next save uses the fresh version (I1)', async () => {
  let conflictOnce = true, put = false
  const calls = mountPond((path, method) => {
    if (method === 'PUT' && path.endsWith('/alert-items')) {
      put = true
      if (conflictOnce) { conflictOnce = false; return new FarmRequestError('VERSION_CONFLICT', '这口塘的提醒设置刚被别人改过，已为你刷新', 409) }
      return settings({ version: 10 })
    }
    if (method === 'GET' && path.endsWith('/alert-items') && put) {
      return settings({ version: 9, items: [{ ...settings().items[0], warn_low: '4.2' }, settings().items[1]] })
    }
    return undefined
  })
  const oxygen = await screen.findByRole('group', { name: '溶解氧' })
  fireEvent.change(within(oxygen).getByLabelText('预警下限'), { target: { value: '5' } })
  fireEvent.click(screen.getByRole('button', { name: '保存提醒项' }))
  const notice = await screen.findByText('这口塘的提醒设置刚被别人改过，已为你刷新')
  expect(notice.closest('[role="alert"]')).toBeInTheDocument()
  // 草稿还在
  expect(within(screen.getByRole('group', { name: '溶解氧' })).getByLabelText('预警下限')).toHaveValue('5')
  fireEvent.click(screen.getByRole('button', { name: '保留我的修改' }))
  expect(screen.queryByText('这口塘的提醒设置刚被别人改过，已为你刷新')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '保存提醒项' }))
  await waitFor(() => expect(calls.filter(([, m]) => m === 'PUT')).toHaveLength(2))
  expect(calls.filter(([, m]) => m === 'PUT')[1][2]).toMatchObject({ expected_version: 9, items: [{ metric_code: 41206, warn_low: '5' }] })
})

it('items save conflict: 载入最新 replaces the draft with the server version (I1)', async () => {
  let put = false
  mountPond((path, method) => {
    if (method === 'PUT' && path.endsWith('/alert-items')) { put = true; return new FarmRequestError('VERSION_CONFLICT', '这口塘的提醒设置刚被别人改过，已为你刷新', 409) }
    if (put && path.endsWith('/alert-items')) return settings({ version: 9, items: [{ ...settings().items[0], warn_low: '4.2' }, settings().items[1]] })
    return undefined
  })
  const oxygen = await screen.findByRole('group', { name: '溶解氧' })
  fireEvent.change(within(oxygen).getByLabelText('预警下限'), { target: { value: '5' } })
  fireEvent.click(screen.getByRole('button', { name: '保存提醒项' }))
  fireEvent.click(await screen.findByRole('button', { name: '载入最新' }))
  expect(within(screen.getByRole('group', { name: '溶解氧' })).getByLabelText('预警下限')).toHaveValue('4.2')
})

it('untouched default items are not submitted (M16)', async () => {
  const calls = mountPond((path, method) => (method === 'PUT' && path.endsWith('/alert-items') ? settings({ version: 5 }) : undefined))
  const oxygen = await screen.findByRole('group', { name: '溶解氧' })
  fireEvent.change(within(oxygen).getByLabelText('持续（分钟）'), { target: { value: '10' } })
  fireEvent.click(screen.getByRole('button', { name: '保存提醒项' }))
  await waitFor(() => expect(calls.some(([, m]) => m === 'PUT')).toBe(true))
  const body = calls.find(([, m]) => m === 'PUT')![2] as { items: Array<{ metric_code: number }> }
  // 水质 pH 是没动过的预填项（configured:false），不提交
  expect(body.items.map(i => i.metric_code)).toEqual([41206])
})

it('recipients conflict reloads the list and version, so the next change succeeds (I2)', async () => {
  let puts = 0
  const calls = mountPond((path, method) => {
    if (method === 'PUT' && path.endsWith('/alert-recipients')) {
      puts += 1
      return puts === 1 ? new FarmRequestError('VERSION_CONFLICT', '这口塘的接收人刚被别人改过，已为你刷新', 409) : settings({ recipients_version: 3 })
    }
    if (method === 'GET' && path.endsWith('/alert-items') && puts > 0) return settings({ recipients_version: 2, recipients: [...settings().recipients, { user_id: 'r9', name: '新来的', source: 'MANUAL', channels: { miniapp_remaining: 1, oa_bound: false, sms: false } }] })
    return undefined
  })
  await waitFor(() => expect(screen.getByLabelText('添加接收人')).toBeEnabled())
  fireEvent.change(screen.getByLabelText('添加接收人'), { target: { value: 'r3' } })
  fireEvent.click(screen.getByRole('button', { name: '添加接收人' }))
  expect(await screen.findByText(/接收人刚被别人改过/)).toHaveAttribute('role', 'alert')
  expect(await screen.findByText('新来的')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('添加接收人'), { target: { value: 'r3' } })
  fireEvent.click(screen.getByRole('button', { name: '添加接收人' }))
  await waitFor(() => expect(puts).toBe(2))
  expect(calls.filter(([path, m]) => m === 'PUT' && path.endsWith('/alert-recipients'))[1][2]).toMatchObject({ expected_version: 2, user_ids: ['r2', 'r9', 'r3'] })
})

it('test results show 结果待确认 for a replayed SENDING channel (M5)', async () => {
  const client = new FarmClient()
  vi.spyOn(client, 'request').mockImplementation(async (path: string, method = 'GET') => {
    if (method === 'POST') return { results: [{ channel: 'SMS', status: 'SENDING', reason: null }], status: 'SENDING', replayed: true }
    if (path.endsWith('/me/alert-channels')) throw new FarmRequestError('HTTP_500', 'x', 500)
    return {}
  })
  render(<TestSendCard client={client} org="o" />)
  fireEvent.click(screen.getByRole('button', { name: '发送测试提醒' }))
  const items = within(await screen.findByRole('list', { name: '测试结果' })).getAllByRole('listitem')
  expect(items[0]).toHaveTextContent('短信结果待确认')
  expect(screen.queryByText('SENDING')).not.toBeInTheDocument()
})

it('badge follows the selected company and re-arms after a 403 (c / M1)', async () => {
  vi.useFakeTimers()
  window.history.replaceState(null, '', '/?workspace=ponds&company_id=oA')
  const request = vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    if (path.startsWith('/organizations/oA/alerts?')) throw new AdminRequestError('SCOPE_FORBIDDEN', undefined, undefined, 403)
    if (path.startsWith('/organizations/oB/alerts?')) return { items: [], counts: { active: 2, handling: 0, recovered_today: 0 }, next_cursor: null }
    return {}
  })
  render(<Badge />)
  await act(async () => { await vi.advanceTimersByTimeAsync(BADGE_FIRST_MS) })
  expect(screen.getByLabelText('红点')).toHaveTextContent('无')
  // A 公司没权限：之后不再读 A
  const afterDenied = request.mock.calls.length
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
  expect(request.mock.calls.filter(([path]) => String(path).startsWith('/organizations/oA/')).length).toBe(1)
  expect(request.mock.calls.length).toBe(afterDenied)
  // 切到 B 公司：立即读 B
  await act(async () => { window.dispatchEvent(new CustomEvent(FARM_COMPANY_EVENT, { detail: 'oB' })); await vi.advanceTimersByTimeAsync(0) })
  expect(screen.getByLabelText('红点')).toHaveTextContent('2')
})

it('指标名统一：“水质PH”“水质 pH”“pH”都显示为 pH，其他指标不变', () => {
  for (const name of ['水质PH', '水质 pH', 'pH', 'PH', 'pH值']) expect(metricName(name)).toBe('pH')
  expect(metricName('溶解氧')).toBe('溶解氧')
  expect(metricName('水质浊度')).toBe('水质浊度')
  expect(metricName(null)).toBe('')
})

it('公司默认值对话框的指标名与页面一致（pH）', async () => {
  mockFarm(path => (path.endsWith('/alert-defaults') ? {
    version: 1, metric_options: [{ code: 41202, name: '水质PH', unit: null }],
    items: [{ metric_code: 41202, name: '水质PH', unit: null, enabled: true, configured: true, warn_low: '6.5', warn_high: '9', crit_low: null, crit_high: null, sustain_minutes: 15 }],
  } : {}))
  render(<AlertDefaultsDialog client={new FarmClient()} org="o" onClose={vi.fn()} />)
  expect(await screen.findByRole('group', { name: 'pH' })).toBeInTheDocument()
  expect(screen.queryByText('水质PH')).not.toBeInTheDocument()
})

it('进入公司失败时通知顶栏与红点清掉上一家公司（M9）', async () => {
  window.history.replaceState(null, '', '/?company_id=o')
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '华海' }, { organization_id: 'p', name: '乙' }], has_more: false, next_cursor: null } as never
    return {} as never
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockRejectedValue(new FarmRequestError('SCOPE_FORBIDDEN', '没有这家公司的权限', 403))
  const events: unknown[] = []
  const listener = (event: Event) => events.push((event as CustomEvent).detail)
  window.addEventListener(FARM_COMPANY_EVENT, listener)
  render(<AlertList />)
  await waitFor(() => expect(events).toEqual(['']))
  window.removeEventListener(FARM_COMPANY_EVENT, listener)
})

// ---------------------------------------------------------------- 遗留项（2026-11-20）

it('已加载更多后自动刷新失败：给出“已过期”提示，列表保留', async () => {
  let fail = false
  mockFarm(path => {
    if (path.includes('cursor=c2')) return { items: [row({ alert_id: 'p2', unit_name: '第二页塘' })], counts: { active: 1, handling: 0, recovered_today: 0 }, next_cursor: null }
    if (path.includes('/alerts?')) return fail ? new FarmRequestError('HTTP_502', 'x', 502) : { items: [row({ alert_id: 'p1', unit_name: '第一页塘' })], counts: { active: 1, handling: 0, recovered_today: 0 }, next_cursor: 'c2' }
    return {}
  })
  render(<AlertList />)
  await screen.findByText('第一页塘 · 溶解氧')
  fireEvent.click(screen.getByRole('button', { name: '加载更多' }))
  await screen.findByText('第二页塘 · 溶解氧')
  fail = true
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  expect(await screen.findByText(/自动刷新没有成功.*计数和列表是/)).toHaveAttribute('role', 'status')
  expect(screen.getByText('第一页塘 · 溶解氧')).toBeInTheDocument()
  expect(screen.getByText('第二页塘 · 溶解氧')).toBeInTheDocument()
})

it('换筛选时立即解除“加载更多后暂停自动刷新”，新列表读取中自动刷新不写提示', async () => {
  let releaseEnded: (value: unknown) => void = () => undefined
  const calls = mockFarm(path => {
    if (path.includes('cursor=c2')) return { items: [row({ alert_id: 'p2', unit_name: '第二页塘' })], counts: { active: 1, handling: 0, recovered_today: 0 }, next_cursor: null }
    if (path.includes('status=ended')) return new Promise(resolve => { releaseEnded = resolve })
    if (path.includes('/alerts?')) return { items: [row({ alert_id: 'p1', unit_name: '第一页塘' })], counts: { active: 1, handling: 0, recovered_today: 0 }, next_cursor: 'c2' }
    return {}
  })
  render(<AlertList />)
  await screen.findByText('第一页塘 · 溶解氧')
  fireEvent.click(screen.getByRole('button', { name: '加载更多' }))
  await screen.findByText('第二页塘 · 溶解氧')
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  expect(await screen.findByText(/列表暂停自动刷新/)).toBeInTheDocument()
  // 切到“已结束”：暂停提示马上消失；新列表还在读取时，自动刷新不发请求、不写提示
  fireEvent.click(screen.getByRole('radio', { name: '已结束' }))
  expect(screen.queryByText(/列表暂停自动刷新/)).not.toBeInTheDocument()
  const before = calls.filter(([path]) => path.includes('/alerts?')).length
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  expect(calls.filter(([path]) => path.includes('/alerts?')).length).toBe(before)
  expect(screen.queryByText(/列表暂停自动刷新/)).not.toBeInTheDocument()
  await act(async () => { releaseEnded({ items: [row({ alert_id: 'e1', unit_name: '已结束塘', condition: 'RECOVERED', display_state: 'RECOVERED' })], counts: { active: 1, handling: 0, recovered_today: 1 }, next_cursor: null }) })
  await screen.findByText('已结束塘 · 溶解氧')
  // 新列表只有一页：自动刷新整体替换，不再显示暂停提示
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  await waitFor(() => expect(calls.filter(([path]) => path.includes('/alerts?')).length).toBe(before + 1))
  expect(screen.queryByText(/列表暂停自动刷新/)).not.toBeInTheDocument()
})

it('冲突提示说明“保留我的修改”会整体覆盖别人的修改，选择后保存按钮旁一直提示', async () => {
  let conflictOnce = true, put = false
  mountPond((path, method) => {
    if (method === 'PUT' && path.endsWith('/alert-items')) {
      put = true
      if (conflictOnce) { conflictOnce = false; return new FarmRequestError('VERSION_CONFLICT', '这口塘的提醒设置刚被别人改过，已为你刷新', 409) }
      return settings({ version: 10 })
    }
    if (method === 'GET' && path.endsWith('/alert-items') && put) return settings({ version: 9 })
    return undefined
  })
  const oxygen = await screen.findByRole('group', { name: '溶解氧' })
  fireEvent.change(within(oxygen).getByLabelText('预警下限'), { target: { value: '5' } })
  fireEvent.click(screen.getByRole('button', { name: '保存提醒项' }))
  const callout = (await screen.findByText('这口塘的提醒设置刚被别人改过，已为你刷新')).closest('[role="alert"]') as HTMLElement
  expect(callout).toHaveTextContent('整体覆盖')
  fireEvent.click(within(callout).getByRole('button', { name: '保留我的修改' }))
  const save = screen.getByRole('button', { name: '保存提醒项' })
  expect(save).toHaveAccessibleDescription('你选择了保留自己的修改：保存会覆盖别人刚保存的提醒设置。')
  fireEvent.click(save)
  expect(await screen.findByRole('status')).toHaveTextContent('提醒项已保存')
  expect(screen.queryByText(/保存会覆盖别人刚保存/)).not.toBeInTheDocument()
})

it('公司默认值冲突提示同样说明会整体覆盖', async () => {
  const client = new FarmClient()
  const defaults = { version: 2, items: settings().items, metric_options: settings().metric_options }
  vi.spyOn(client, 'request').mockImplementation(async (path: string, method = 'GET') => {
    if (method === 'PUT') throw new FarmRequestError('VERSION_CONFLICT', '公司默认值刚被别人改过', 409)
    if (path.endsWith('/alert-defaults')) return defaults
    return {}
  })
  render(<AlertDefaultsDialog client={client} org="o" onClose={() => undefined} onSaved={() => undefined} />)
  await screen.findByRole('group', { name: '溶解氧' })
  fireEvent.click(screen.getByRole('button', { name: '保存默认值' }))
  const callout = (await screen.findByText('公司默认值刚被别人改过')).closest('[role="alert"]') as HTMLElement
  expect(callout).toHaveTextContent('整体覆盖')
})

it('把已保存的提醒项全部移除时，提示改用开关而不是“不需要保存”', async () => {
  const calls = mountPond()
  await screen.findByRole('group', { name: '溶解氧' })
  fireEvent.click(screen.getByRole('button', { name: '移除溶解氧' }))
  fireEvent.click(screen.getByRole('button', { name: '保存提醒项' }))
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('已保存的提醒项不能全部移除')
  expect(alert).not.toHaveTextContent('不需要保存')
  expect(calls.some(([, method]) => method === 'PUT')).toBe(false)
})

it('兜底的公司负责人即使不在成员名单里，也能一步加为接收人', async () => {
  const calls = mountPond((path, method) => {
    if (method === 'PUT' && path.endsWith('/alert-recipients')) return settings({ recipients_version: 2 })
    if (path.endsWith('/alert-items')) return settings({
      recipients_fallback: true, recipients_version: 5,
      recipients: [{ user_id: 'boss', name: '陈总', source: 'MANAGER', channels: { miniapp_remaining: 1, oa_bound: false, sms: true } }],
    })
    return undefined
  })
  await waitFor(() => expect(screen.getByLabelText('添加接收人')).toBeEnabled())
  const select = screen.getByLabelText('添加接收人')
  expect(within(select).getByRole('option', { name: '陈总（公司负责人）' })).toBeInTheDocument()
  expect(within(select).getByRole('option', { name: '赵六' })).toBeInTheDocument()
  fireEvent.change(select, { target: { value: 'boss' } })
  fireEvent.click(screen.getByRole('button', { name: '添加接收人' }))
  await waitFor(() => expect(calls.some(([path, method]) => method === 'PUT' && path.endsWith('/alert-recipients'))).toBe(true))
  expect(calls.find(([path, method]) => method === 'PUT' && path.endsWith('/alert-recipients'))?.[2]).toMatchObject({ expected_version: 5, user_ids: ['boss'] })
})

// ---------------------------------------------------------------- 服务号绑定状态（第二轮 E.3）

it('服务号状态文字：本人按 wechat_oa（未开通/未绑定/已绑定/未关注），接收人按开通与 oa_bound', () => {
  const base = { miniapp: { configured: true, available: true, remaining: 1 }, oa: { configured: true, bound: false }, sms: { configured: true, phone_verified: true } }
  expect(myOaState({ ...base, wechat_oa: { enabled: false, bound: false, subscribed: null } })).toBe('disabled')
  expect(myOaState({ ...base, wechat_oa: { enabled: true, bound: false, subscribed: null } })).toBe('unbound')
  expect(myOaState({ ...base, wechat_oa: { enabled: true, bound: true, subscribed: null } })).toBe('bound')
  expect(myOaState({ ...base, wechat_oa: { enabled: true, bound: true, subscribed: false } })).toBe('unsubscribed')
  // 旧后端没有 wechat_oa：按原来的 oa 字段
  expect(myOaState({ ...base, oa: { configured: false, bound: false } })).toBe('disabled')
  expect(myOaState({ ...base, oa: { configured: true, bound: true } })).toBe('bound')
  const bound = { user_id: 'a', name: '甲', source: 'MANUAL' as const, channels: { miniapp_remaining: 0, oa_bound: true, sms: false } }
  expect(recipientOaState(bound, null)).toBe('bound')
  expect(recipientOaState(bound, { ...base, wechat_oa: { enabled: false, bound: false, subscribed: null } })).toBe('disabled')
  expect(recipientOaState({ ...bound, channels: { ...bound.channels, oa_bound: false } }, { ...base, wechat_oa: { enabled: true, bound: false, subscribed: null } })).toBe('unbound')
})

it('提醒设置：服务号已开通时接收人显示已绑定/未绑定，“你的通知方式”显示未关注服务号；未开通时全部显示服务号未开通且不算可达', async () => {
  let oa = { enabled: true, bound: true, subscribed: false as boolean | null }
  const calls = mountPond((path) => {
    if (path.endsWith('/me/alert-channels')) return { miniapp: { configured: true, available: true, remaining: 0 }, oa: { configured: true, bound: true }, sms: { configured: false, phone_verified: false }, wechat_oa: oa }
    if (path.endsWith('/alert-items')) return settings({
      recipients: [
        { user_id: 'r1', name: '王师傅', source: 'RESPONSIBLE', channels: { miniapp_remaining: 0, oa_bound: true, sms: false } },
        { user_id: 'r2', name: '李工', source: 'MANUAL', channels: { miniapp_remaining: 0, oa_bound: false, sms: false } },
      ],
    })
    return undefined
  })
  const people = await screen.findByRole('list', { name: '接收人' })
  await waitFor(() => expect(screen.getByText(/你的通知方式：/)).toHaveTextContent('未关注服务号'))
  const [wang, li] = within(people).getAllByRole('listitem')
  expect(wang).toHaveTextContent('服务号已绑定')
  expect(wang).not.toHaveTextContent('收不到任何提醒')
  expect(li).toHaveTextContent('服务号未绑定')
  expect(li).toHaveTextContent('收不到任何提醒')
  // 我的通知方式只读一次（接收人与测试提醒共用）
  expect(calls.filter(([path]) => path.endsWith('/me/alert-channels'))).toHaveLength(1)
  cleanup()
  oa = { enabled: false, bound: false, subscribed: null }
  mountPond((path) => {
    if (path.endsWith('/me/alert-channels')) return { miniapp: { configured: true, available: true, remaining: 0 }, oa: { configured: true, bound: true }, sms: { configured: false, phone_verified: false }, wechat_oa: oa }
    if (path.endsWith('/alert-items')) return settings({ recipients: [{ user_id: 'r1', name: '王师傅', source: 'RESPONSIBLE', channels: { miniapp_remaining: 0, oa_bound: true, sms: false } }] })
    return undefined
  })
  const list = await screen.findByRole('list', { name: '接收人' })
  await waitFor(() => expect(within(list).getByRole('listitem')).toHaveTextContent('服务号未开通'))
  expect(within(list).getByRole('listitem')).toHaveTextContent('收不到任何提醒')
  expect(screen.getByText(/你的通知方式：/)).toHaveTextContent('服务号未开通')
})

it('接收人行：已绑定且 oa_subscribed=false 显示未关注服务号且不算可达；字段缺失或 null 仍按已绑定', async () => {
  const ch = (over: Record<string, unknown>) => ({ miniapp_remaining: 0, oa_bound: true, sms: false, ...over })
  const r = (over: Record<string, unknown>) => ({ user_id: 'x', name: '甲', source: 'MANUAL' as const, channels: ch(over) })
  const on = { miniapp: { configured: true, available: true, remaining: 0 }, oa: { configured: true, bound: false }, sms: { configured: false, phone_verified: false }, wechat_oa: { enabled: true, bound: false, subscribed: null } }
  expect(recipientOaState(r({ oa_subscribed: false }), on)).toBe('unsubscribed')
  expect(recipientOaState(r({ oa_subscribed: null }), on)).toBe('bound')
  expect(recipientOaState(r({}), on)).toBe('bound')
  expect(recipientOaState(r({ oa_bound: false, oa_subscribed: false }), on)).toBe('unbound')
  mountPond((path) => {
    if (path.endsWith('/me/alert-channels')) return on
    if (path.endsWith('/alert-items')) return settings({ recipients: [
      { user_id: 'r1', name: '王师傅', source: 'RESPONSIBLE', channels: ch({ oa_subscribed: false }) },
      { user_id: 'r2', name: '李工', source: 'MANUAL', channels: ch({}) },
    ] })
    return undefined
  })
  const list = await screen.findByRole('list', { name: '接收人' })
  const [wang, li] = within(list).getAllByRole('listitem')
  await waitFor(() => expect(wang).toHaveTextContent('未关注服务号'))
  expect(wang).toHaveTextContent('收不到任何提醒')
  expect(li).toHaveTextContent('服务号已绑定')
  expect(li).not.toHaveTextContent('收不到任何提醒')
})

// ---------------------------------------------------------------- 管理员解除服务号绑定（F3）

it('接收人已绑定服务号时可“解除服务号绑定”：先确认，DELETE 带命令编号，完成后重读名单', async () => {
  let unbound = false
  const recipients = () => [
    { user_id: 'r1', name: '王师傅', source: 'RESPONSIBLE' as const, channels: { miniapp_remaining: 3, oa_bound: !unbound, sms: true } },
    { user_id: 'r2', name: '李工', source: 'MANUAL' as const, channels: { miniapp_remaining: 1, oa_bound: false, sms: false } },
  ]
  const calls = mountPond((path, method) => {
    if (method === 'DELETE' && path.endsWith('/alert-recipients/r1/wechat-oa')) { unbound = true; return { user_id: 'r1', removed: true, unbound_by: 'admin', receipt_id: 'x', replayed: false } }
    if (path.endsWith('/alert-items')) return settings({ recipients: recipients() })
    return undefined
  })
  const people = await screen.findByRole('list', { name: '接收人' })
  const [wang, li] = within(people).getAllByRole('listitem')
  expect(within(li).queryByRole('button', { name: /^解除服务号绑定/ })).not.toBeInTheDocument()
  fireEvent.click(within(wang).getByRole('button', { name: '解除服务号绑定：王师傅' }))
  const dialog = await screen.findByRole('alertdialog', { name: '解除服务号绑定？' })
  expect(dialog).toHaveTextContent('王师傅在本公司收不到服务号的预警提醒')
  // 取消不调用
  fireEvent.click(within(dialog).getByRole('button', { name: '取消' }))
  expect(calls.some(([, m]) => m === 'DELETE')).toBe(false)
  fireEvent.click(within(wang).getByRole('button', { name: '解除服务号绑定：王师傅' }))
  fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: '解除绑定' }))
  await waitFor(() => expect(screen.getByText('已解除 王师傅 的服务号绑定。')).toBeInTheDocument())
  const del = calls.find(([, m]) => m === 'DELETE')!
  expect(del[0]).toBe('/organizations/o/alert-recipients/r1/wechat-oa')
  expect(typeof (del[2] as { client_command_id: unknown }).client_command_id).toBe('string')
  await waitFor(() => expect(within(screen.getByRole('list', { name: '接收人' })).getAllByRole('listitem')[0]).toHaveTextContent('服务号未绑定'))
  expect(screen.queryByRole('button', { name: /^解除服务号绑定/ })).not.toBeInTheDocument()
})

it('没有“提醒设置”权限时不显示解除按钮；接口拒绝时在确认框里说明', async () => {
  const client = new FarmClient()
  vi.spyOn(client, 'request').mockImplementation(async (path: string, method = 'GET') => {
    if (path.endsWith('/alert-items')) return settings({ recipients: [{ user_id: 'r1', name: '王师傅', source: 'RESPONSIBLE', channels: { miniapp_remaining: 3, oa_bound: true, sms: true } }] })
    if (method === 'DELETE') throw new FarmRequestError('SCOPE_FORBIDDEN', 'forbidden', 403)
    if (path.endsWith('/me/alert-channels')) return { miniapp: { configured: true, available: true, remaining: 2 }, oa: { configured: true, bound: false }, sms: { configured: true, phone_verified: true } }
    if (path.includes('/members')) return { items: [], has_more: false, next_cursor: null }
    return {}
  })
  const view = render(<AlertPondSettings client={client} org="o" unitId="u1" canConfigure={false} />)
  await screen.findByRole('list', { name: '接收人' })
  expect(screen.queryByRole('button', { name: /^解除服务号绑定/ })).not.toBeInTheDocument()
  view.unmount()
  render(<AlertPondSettings client={client} org="o" unitId="u1" canConfigure />)
  fireEvent.click(await screen.findByRole('button', { name: '解除服务号绑定：王师傅' }))
  fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: '解除绑定' }))
  expect(await within(screen.getByRole('alertdialog')).findByRole('alert')).toHaveTextContent('没有这项操作的权限')
})

// ---------------------------------------------------------------- 第 4 期：地块土壤预警、基地天气预警、地块提醒设置

it('天气预警只给天气措施，地块土壤预警给土壤措施，塘口不变；标题按种类', () => {
  expect(measureOptionsFor('WEATHER', null).map(([code]) => code)).toEqual(['DRAIN', 'REINFORCE', 'COLD_PROTECT', 'HEAT_PROTECT', 'FALSE_ALARM', 'OTHER'])
  expect(measureOptionsFor('WEATHER', null).map(([, label]) => label)).toEqual(['排水', '加固设施', '防寒保温', '遮阳降温', '误报', '其他'])
  expect(measureOptionsFor('WATER', 'FIELD').map(([code]) => code)).toEqual(['IRRIGATE', 'DRAIN', 'ADJUST_PH', 'DEVICE_REPAIR', 'FALSE_ALARM', 'OTHER'])
  expect(measureOptionsFor('WATER', 'POND')).toEqual(measureOptions)
  expect(alertTitle({ kind: 'WEATHER', unit_type: null, hazard: 'COLD' })).toBe('低温预警')
  expect(alertTitle({ kind: 'WATER', unit_type: 'FIELD', hazard: null })).toBe('土壤预警')
  expect(alertTitle({ kind: 'WATER', unit_type: 'POND', hazard: null })).toBe('水质预警')
})

it('预警列表：地块显示“土壤预警”，天气预警显示“基地（全基地）”；天气详情只给天气措施、没有曲线、不出现“设备”', async () => {
  // 后端 alert_cases._view 的真实形状：unit_type、hazard、title；天气预警 unit_id 为 null、station_name 是基地名
  const soil = row({ alert_id: 's1', unit_id: 'f1', unit_name: '荔枝一区', unit_type: 'FIELD', hazard: null, title: '土壤预警',
    metric_code: 41302, metric_name: '土壤湿度', unit: '%', last_value: '14.8', threshold_text: '低于预警下限 16（中旱，参照 GB/T 32136-2015）' })
  const weather = row({ alert_id: 'w1', unit_id: null, unit_name: null, unit_code: null, unit_type: null, hazard: 'RAIN', title: '暴雨预警', kind: 'WEATHER',
    metric_code: 41117, metric_name: '雨量', unit: 'mm', last_value: '62', threshold_text: '近 24 小时雨量 ≥ 50 mm（暴雨，参照 GB/T 28592-2012）',
    display_state: 'CLAIMED', handling: 'CLAIMED', claimed_by_name: '我', claimed_by_me: true })
  mockFarm(path => {
    if (path.includes('/alerts?')) return { items: [soil, weather], counts: { active: 2, handling: 1, recovered_today: 0 }, next_cursor: null }
    if (path.endsWith('/alerts/w1')) return detailOf(weather, { series: [], suggestion: '检查排水沟是否通畅' })
    return {}
  })
  render(<AlertList />)
  const items = await screen.findAllByRole('listitem')
  expect(items[0]).toHaveTextContent('荔枝一区 · 土壤预警 · 土壤湿度')
  expect(items[1]).toHaveTextContent('示例基地（全基地） · 暴雨预警')
  fireEvent.click(within(items[1]).getByRole('button', { name: /^查看：/ }))
  const dialog = await screen.findByRole('dialog')
  const group = await within(dialog).findByRole('group', { name: '处理措施（可多选）' })
  expect(within(group).getAllByRole('checkbox').map(box => box.closest('label')?.textContent)).toEqual(['排水', '加固设施', '防寒保温', '遮阳降温', '误报', '其他'])
  expect(within(dialog).queryByText('暂无近 2 小时曲线。')).not.toBeInTheDocument()
  expect(within(dialog).queryByLabelText('同时生成报修工单')).not.toBeInTheDocument()
  expect(dialog.textContent).not.toMatch(/设备|塘|WEATHER|RAIN/)
})

const fieldSettings = (): UnitAlertSettings => settings({
  unit_id: 'f1', version: 0, recipients: [], recipients_fallback: true,
  items: [
    { metric_code: 41302, name: '土壤湿度', unit: '%', enabled: true, configured: false, source: 'STANDARD',
      standard_text: '土壤湿度低于田间持水量的 50%（中旱）报预警，低于 40%（重旱）报严重，参照 GB/T 32136-2015',
      warn_low: '16.00', warn_high: null, crit_low: '12.80', crit_high: null, sustain_minutes: 60, probe_state: 'OK', last_value: '22.1', last_observed_at: '2026-12-07T03:00:00Z' },
    { metric_code: 41304, name: '土壤pH', unit: '—', enabled: true, configured: false, source: 'STANDARD',
      standard_text: '土壤 pH 低于 4.5（中度及以上酸化）或高于 9.0（中度及以上碱化）报预警，参照 HJ 964-2018',
      warn_low: '4.5', warn_high: '9.0', crit_low: null, crit_high: null, sustain_minutes: 60, probe_state: 'OK', last_value: '5.6', last_observed_at: '2026-12-07T03:00:00Z' },
    { metric_code: 41301, name: '土壤温度', unit: '℃', enabled: false, configured: false, source: null,
      warn_low: null, warn_high: null, crit_low: null, crit_high: null, sustain_minutes: 60, probe_state: 'OK', last_value: '21.3', last_observed_at: '2026-12-07T03:00:00Z' },
  ],
  metric_options: [{ code: 41301, name: '土壤温度', unit: '℃' }, { code: 41302, name: '土壤湿度', unit: '%' }, { code: 41303, name: '土壤电导率', unit: 'mS/cm' }, { code: 41304, name: '土壤pH', unit: '—' }],
})

it('提醒设置：地块的湿度、pH 显示“按国家标准”和依据，没改过的国标项不当自设线提交，页面不出现“塘”', async () => {
  const calls = mountPond((path, method) => {
    if (path.endsWith('/alert-items')) return method === 'PUT' ? { ...fieldSettings(), version: 1 } : fieldSettings()
    return undefined
  })
  expect((await screen.findAllByText('按国家标准')).length).toBe(2)
  expect(screen.getByText(/土壤 pH 低于 4\.5（中度及以上酸化）/)).toBeInTheDocument()
  // 国标项不能“移除”（移除也不会停报）；要停报用开关
  expect(screen.queryByRole('button', { name: '移除土壤湿度' })).toBeNull()
  // 只开土壤温度（自设）：国标两项没改过，不提交
  fireEvent.click(within(screen.getByRole('group', { name: '土壤温度' })).getByRole('switch', { name: '开启' }))
  fireEvent.change(within(screen.getByRole('group', { name: '土壤温度' })).getByLabelText('预警上限'), { target: { value: '35' } })
  fireEvent.click(screen.getByRole('button', { name: '保存提醒项' }))
  await waitFor(() => expect(calls.some(([, m]) => m === 'PUT')).toBe(true))
  const body = calls.find(([, m]) => m === 'PUT')![2] as { items: Array<{ metric_code: number }> }
  expect(body.items.map(i => i.metric_code)).toEqual([41301])
  expect(document.body.textContent).not.toContain('塘')
})
