import type { MockInstance } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AlertRuleWorkspace from './AlertRuleWorkspace'
import { FarmClient, FarmRequestError } from './api/farm'
import { AdminRequestError } from './api/http'
import { conditionPreview } from './alertRuleCenterTypes'
import type { AlertLibraryRule, AlertRuleDefinition } from './alertRuleCenterTypes'

const company = 'company-a', unit = { unit_id: 'pond-a', station_id: 'station-a', name: '34号塘' }, station = { station_id: 'station-a', name: '东海基地' }
const metrics = [{ code: 41206, label: '溶氧', unit: 'mg/L' }]
const permissions = ['iot.alerts.read', 'iot.alerts.configure', 'iot.alert_rules.read', 'iot.alert_rules.edit', 'iot.alert_rules.activate', 'iot.alert_simulations.read', 'iot.alert_simulations.run', 'iot.alert_baselines.read', 'iot.alert_baselines.edit', 'iot.alert_baselines.confirm', 'iot.weather.read']
const definition: AlertRuleDefinition = { title: '已核对溶氧规则', condition: { op: 'compare', source: 'WATER', metric_code: 41206, statistic: 'LATEST', comparison: 'LT', value: '4' }, severity: 'WARNING', sustain_seconds: 60, recovery_seconds: 60, stale_after_seconds: 300, unit_ids: ['pond-a'] }
const rule: AlertLibraryRule = { rule_id: 'rule-a', title: definition.title, version: 1, status: 'DRAFT', draft_definition: definition, active_definition: null, active_version: null, permissions: { can_edit: true, can_activate: true } }
let client: FarmClient
let request: MockInstance<FarmClient['request']>
let stored: AlertLibraryRule[]
let savedBodies: Array<Record<string, unknown>>
beforeEach(() => {
  stored = [structuredClone(rule)]; savedBodies = []; client = new FarmClient()
  request = vi.spyOn(client, 'request').mockImplementation(async (path, method = 'GET', input) => {
    const body = input as Record<string, unknown>
    if (path.endsWith('/alert-overview')) return { permissions: {}, summary: { enabled_units: 1, incomplete_units: 1, abnormal_units: 0, forecast_risk_units: null }, units: [{ ...unit, issues: ['底层测点未确认'], unknown_rule_count: 1 }], rules: [{ rule_id: 'rule-a', title: '规则甲', active_version: 2, applicable_units: 1, judgeable_units: 0, unknown_units: 1 }], evaluated_at: null, active_alerts: [], active_alerts_has_more: false }
    if (path.endsWith('/alert-rules') && method === 'GET') return { items: stored, metric_options: metrics, unit_options: [unit], permissions: { can_read: true, can_edit: true, can_activate: true, can_read_baselines: true }, capabilities: { imports: false } }
    if (path.endsWith('/species-alert-standards')) return { standards: [] }
    if (path.endsWith('/alert-baselines')) return { items: [], unit_options: [unit], metric_options: metrics, permissions: {} }
    if (path.endsWith('/check')) return { valid: true, issues: [], dependencies: [], impact: { unit_count: 1 }, can_activate: true }
    if (path.endsWith('/activate')) { const next = { ...stored[0], version: Number(body.expected_version) + 1, status: 'ENABLED' as const, active_version: Number(body.expected_version) + 1, active_definition: stored[0].draft_definition }; stored = [next]; return next }
    if (path.endsWith('/alert-rules') && method === 'POST' || path.endsWith('/alert-rules/rule-a') && method === 'PUT') { savedBodies.push(body); const next = { ...rule, version: Number(body.expected_version) + 1, title: (body.definition as AlertRuleDefinition).title, draft_definition: body.definition as AlertRuleDefinition }; stored = [next]; return next }
    if (path.endsWith('/weather/stations')) return { items: [station] }
    if (path.includes('/weather-sources')) return { station_id: 'station-a', station_name: '东海基地', version: 0, state: 'CONFIGURATION_REQUIRED', observed: { state: 'NOT_CONFIGURED', point_ids: [] }, forecast: { state: 'NOT_CONFIGURED', provider: null }, permissions: { can_configure: false }, point_options: [], issues: [{ message: '气象来源尚未配置' }] }
    if (path.includes('/weather-forecast')) return { station_id: 'station-a', state: 'CONFIGURATION_REQUIRED', horizon_hours: 24, items: [], issued_at: null, valid_from: null, issues: [{ message: '天气预报来源尚未配置' }] }
    if (path.endsWith('/alert-simulation-options')) return { items: stored.map(row => ({ rule_id: row.rule_id, title: row.title, unit_ids: row.draft_definition.unit_ids })), unit_options: [unit], permissions: { can_run: true } }
    if (path.endsWith('/alert-simulations') && method === 'GET') return { items: [] }
    if (path.endsWith('/alert-simulations') && method === 'POST') return { simulation_id: 'sim-a', status: 'COMPLETED', ...body, created_at: '2026-10-20T00:00:00Z', report: { test_only: true, formal_events_written: 0, outbox_written: 0, warnings: [], units: [{ unit_id: 'pond-a', sample_count: 0, result: { truth: 'UNKNOWN', missing: ['样本不足'] } }] } }
    if (path.includes('/alert-plan')) return { unit_id: 'pond-a', legacy: { rules: [], metric_options: metrics }, rules: [], issues: [], dependencies: [] }
    return { items: [] }
  })
})
function mount(granted = permissions, selectedCompany = company, onPendingChange?: (pending: boolean) => void) { return render(<AlertRuleWorkspace key={selectedCompany} client={client} company={selectedCompany} stations={[station]} units={[unit]} species={[]} permissions={granted} local={false} onDevices={vi.fn()} onPendingChange={onPendingChange} />) }

it.each(['事件当时基地 · 34号塘', '34号塘', null])('原因详情直接展示获准的位置%s且保留零值和原版本', async location => {
  const event = { alert_id: 'event-location', unit_id: unit.unit_id, title: '低氧预警', alert_type: 'RULE', severity: 'WARNING', status: 'ACTIVE', test_only: false }
  request.mockImplementation(async path => path.endsWith('/alert-overview')
    ? { summary: { abnormal_units: 1 }, units: [unit], rules: [], active_alerts: [event] }
    : { ...event, read_only: true, location_label: location, rule_version: 2, summary: { current_value: 0, metric_label: '溶氧', unit: 'mg/L' }, condition_result: null, evidence: {} })
  mount(['iot.alerts.read'])
  fireEvent.click(await screen.findByRole('button', { name: '查看原因' }))
  const dialog = screen.getByRole('dialog')
  expect(await within(dialog).findByLabelText('预警位置')).toHaveTextContent(location || '塘口位置待核对')
  expect(within(dialog).getByText('0', { exact: true })).toBeVisible()
  expect(within(dialog).getByText('规则版本')).toBeVisible()
  expect(request.mock.calls.every(([, method]) => !method || method === 'GET')).toBe(true)
})

it('组合预警没有单一读数时引导查看计算结果，不把冻结的零值说成采集缺失', async () => {
  request.mockResolvedValue({ summary: { abnormal_units: 1 }, units: [unit], rules: [], active_alerts: [{ alert_id: 'event-combined', unit_id: unit.unit_id, alert_type: 'RULE', title: '本地组合预警', test_only: false, value: null, unit: 'mg/L', evidence: { condition_result: { truth: 'TRUE', values: [{ value: 0 }] } } }] })
  mount(['iot.alerts.read'])
  expect(await screen.findByText('查看条件计算结果')).toBeVisible()
  expect(screen.queryByText(/读数不可用/)).not.toBeInTheDocument()
  expect(screen.queryByText('mg/L', { exact: true })).not.toBeInTheDocument()
})

it('原因首屏突出塘号和类型，完整条件按需展开且不重复基地与无关时间', async () => {
  const event = { alert_id: 'event-context', unit_id: unit.unit_id, alert_type: 'RULE', title: '历史基地 · 34号塘 · 原规则', type_label: '组合条件预警', test_only: false }
  request.mockImplementation(async path => path.endsWith('/alert-overview')
    ? { summary: { abnormal_units: 1 }, units: [unit], rules: [], active_alerts: [event] }
    : { ...event, read_only: true, location_label: '34号塘', summary: { current_value: null, unit: 'mg/L', threshold: event.title }, condition_result: { truth: 'TRUE', inputs: [{ value: 0, metric_code: 41206 }] }, evidence: {} })
  mount(['iot.alerts.read'])
  fireEvent.click(await screen.findByRole('button', { name: '查看原因' }))
  const dialog = screen.getByRole('dialog')
  expect(await within(dialog).findByRole('heading', { level: 3, name: '组合条件预警' })).toBeVisible()
  expect(within(dialog).getByLabelText('预警位置')).toHaveTextContent('34号塘')
  expect(within(dialog).getByText('查看条件计算结果')).toBeVisible()
  const originalTitle = within(dialog).getByText('当时事件标题：' + event.title)
  expect(originalTitle).not.toBeVisible()
  fireEvent.click(within(dialog).getByText('当时采集与来源依据', { exact: true }))
  expect(originalTitle).toBeVisible()
  expect(within(dialog).queryByText('预报发布时间')).not.toBeInTheDocument()
  const conditions = within(dialog).getByText('当时条件判断', { exact: true })
  expect(conditions.closest('details')).not.toHaveAttribute('open')
  fireEvent.click(conditions)
  expect(within(dialog).getByText('0', { exact: true })).toBeVisible()
})
function historicalReport(detail: Record<string, unknown>) {
  const base = request.getMockImplementation()!, { report: _report, ...summary } = detail
  request.mockImplementation(async (path, method, body, signal) => {
    if (path.endsWith('/alert-simulations') && (!method || method === 'GET')) return { items: [summary] }
    if (path.endsWith('/alert-simulations/' + detail.simulation_id)) return detail
    return base(path, method, body, signal)
  })
}
async function newDraft() {
  fireEvent.click(screen.getByRole('button', { name: '规则库' })); fireEvent.click(await screen.findByRole('button', { name: '新建规则' })); await act(async () => { await Promise.resolve() })
  fireEvent.change(screen.getByLabelText('规则名称'), { target: { value: '试验规则' } }); fireEvent.click(screen.getByLabelText('34号塘')); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '核对试用' } })
}
it('总览分开配置、可判断和真实异常，缺口及无权限数量不补零', async () => {
  mount(); expect(await screen.findByText('底层测点未确认')).toBeVisible(); expect(screen.queryByText('有天气预测风险塘数')).not.toBeInTheDocument(); expect(screen.getByRole('columnheader', { name: '可判断塘数／适用塘数' })).toBeVisible(); expect(screen.getByText('0／1')).toBeVisible(); expect(screen.getByText('时间未提供', { exact: false })).toBeVisible(); expect(screen.getByText('当前范围暂无水质与组合预警记录。')).toBeVisible()
})
it('仅编辑规则权限进入规则库，不把它当成预警读取权限', async () => {
  mount(['iot.alert_rules.edit']); expect(await screen.findByRole('region', { name: '规则库' })).toBeVisible(); expect(screen.queryByRole('heading', { name: '规则库' })).not.toBeInTheDocument(); expect(screen.getByRole('button', { name: '规则库' })).toHaveAttribute('aria-current', 'page'); expect(screen.queryByRole('button', { name: '预警记录' })).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '总览' })).not.toBeInTheDocument()
})
it('空条件草稿摘要标为待完善，全部与任一空组都不显示可执行语义', async () => {
  stored = [{ ...rule, title: '手机验收·待完善规则', draft_definition: { ...definition, condition: { op: 'all', conditions: [] } } }]
  mount(['iot.alert_rules.edit']); expect(await screen.findByText('待完善条件')).toBeVisible(); expect(screen.queryByText('全部满足（）')).not.toBeInTheDocument(); expect(conditionPreview({ op: 'any', conditions: [] }, metrics)).toBe('待完善条件'); expect(conditionPreview({ op: 'all', conditions: [definition.condition, { op: 'any' }] }, metrics)).toContain('待完善条件')
})
it.each(['iot.alert_baselines.edit', 'iot.alert_baselines.confirm'])('仅有基线动作权限%s时可读取必要配置，不开放预警和气象读取', async permission => {
  mount([permission]); expect(await screen.findByRole('region', { name: '人工基线' })).toBeVisible(); await screen.findByText('当前没有可见基线。规则引用确认后的固定版本。'); expect(Boolean(screen.queryByRole('button', { name: '新增基线候选' }))).toBe(permission.endsWith('.edit')); expect(screen.queryByRole('button', { name: '气象与预报' })).not.toBeInTheDocument(); expect(request.mock.calls.map(call => String(call[0]).split('/').at(-1))).toEqual(['alert-baselines'])
})
it('仅气象配置权读取可配置基地和来源元数据，可保存来源但不请求预报或实况', async () => {
  request.mockImplementation(async (path, method) => {
    if (path.endsWith('/weather-source-options')) return { items: [{ station_id: 'config-base', name: '可配置基地', source_version: 3 }] }
    if (path.endsWith('/stations/config-base/weather-sources')) return method === 'PUT' ? { station_id: 'config-base', version: 4 } : { station_id: 'config-base', station_name: '可配置基地', version: 3, state: 'CONFIGURED', observed: { state: 'NOT_CONFIGURED', point_ids: [], items: [] }, forecast: { state: 'CONFIGURED', provider: 'TENCENT_LOCATION', batches: [] }, permissions: { can_configure: true, can_read_weather: false }, point_options: [], issues: [] }
    throw new FarmRequestError('SCOPE_FORBIDDEN', '天气事实无读取权', 403)
  })
  render(<AlertRuleWorkspace client={client} company={company} stations={[]} units={[]} species={[]} permissions={['iot.weather.configure']} local={false} onDevices={vi.fn()} />)
  expect(screen.getByRole('button', { name: '气象与预报' })).toBeVisible(); await screen.findByRole('option', { name: '可配置基地' }); fireEvent.change(screen.getByLabelText('气象基地'), { target: { value: 'config-base' } }); fireEvent.click(await screen.findByRole('button', { name: '设置气象来源' })); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '核对基地天气配置' } }); fireEvent.click(screen.getByRole('button', { name: '保存气象来源' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(request.mock.calls.find(call => call[1] === 'PUT')?.[2]).toMatchObject({ expected_version: 3, provider: 'TENCENT_LOCATION', reason: '核对基地天气配置' }); expect(screen.queryByRole('button', { name: '未来24小时' })).not.toBeInTheDocument(); expect(screen.queryByRole('heading', { name: '气象实测' })).not.toBeInTheDocument(); expect(screen.queryByRole('alert')).not.toBeInTheDocument(); expect(request.mock.calls.every(call => /\/(?:weather-source-options|weather-sources)$/.test(String(call[0])))).toBe(true)
})
it('未完成条件可保存草稿，不填隐含窗口或阈值且不自动生效', async () => {
  mount(); await newDraft(); expect(screen.getByLabelText('阈值')).toHaveValue(''); expect(screen.getByLabelText('异常持续（秒）')).toHaveValue(null); fireEvent.click(screen.getByRole('button', { name: '保存草稿' })); expect(await screen.findByText('草稿已保存。')).toBeVisible(); expect(savedBodies[0]).toMatchObject({ expected_version: 0, definition: { title: '试验规则', unit_ids: ['pond-a'], condition: { source: '', statistic: '', comparison: '', value: '' } } }); expect(request.mock.calls.some(call => String(call[0]).endsWith('/activate'))).toBe(false)
})
it('检查并生效按保存、检查、CAS生效顺序执行', async () => {
  mount(); await newDraft(); fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '检查并生效' })); expect(await screen.findByText('规则已生效。')).toBeVisible(); const paths = request.mock.calls.filter(call => ['POST', 'PUT'].includes(String(call[1]))).map(call => String(call[0]).split('/').at(-1)); expect(paths).toEqual(['alert-rules', 'check', 'activate']); expect(request.mock.calls.find(call => String(call[0]).endsWith('/activate'))?.[2]).toMatchObject({ expected_version: 1 })
})
it('保存未知锁定输入，并用同一请求与幂等键重试', async () => {
  let writes = 0
  request.mockImplementation(async (path, method, body) => { if (method === 'POST' && path.endsWith('/alert-rules')) { writes += 1; savedBodies.push(body as Record<string, unknown>); if (writes === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '断线'); return { ...rule, draft_definition: (body as { definition: AlertRuleDefinition }).definition } }; if (path.endsWith('/alert-rules')) return { items: [], metric_options: metrics, permissions: { can_edit: true }, capabilities: {} }; if (path.endsWith('/alert-overview')) return { summary: {}, units: [], rules: [], evaluated_at: null }; return { items: [] } })
  mount(); await newDraft(); fireEvent.click(screen.getByRole('button', { name: '保存草稿' })); expect(await screen.findByText('保存结果未知。内容已锁定，请用原操作重试。')).toBeVisible(); expect(screen.getByLabelText('规则名称')).toBeDisabled(); fireEvent.click(screen.getByRole('button', { name: '用原操作重试' })); expect(await screen.findByText('草稿已保存。')).toBeVisible(); expect(savedBodies).toHaveLength(2); expect(savedBodies[1]).toEqual(savedBodies[0])
})
it('当日振幅要求时区，窗口首末变化不冒充日变，基线使用固定版本', async () => {
  mount(); await newDraft(); fireEvent.change(screen.getByLabelText('统计方式'), { target: { value: 'DAY_RANGE' } }); expect(screen.getByLabelText('基地时区')).toHaveValue(''); expect(screen.queryByLabelText('窗口（秒）')).not.toBeInTheDocument(); expect(screen.getByRole('option', { name: '窗口首末变化' })).toBeInTheDocument(); fireEvent.change(screen.getByLabelText('统计方式'), { target: { value: 'DEVIATION_PERCENT' } }); expect(screen.getByLabelText('已确认基线版本')).toHaveValue(''); expect(screen.queryByLabelText('最少样本数')).not.toBeInTheDocument()
})
it('只呈现24小时预报，并保留未配置和来源缺口', async () => {
  mount(); fireEvent.click(screen.getByRole('button', { name: '气象与预报' })); await screen.findByRole('option', { name: '东海基地' }); fireEvent.change(screen.getByLabelText('气象基地'), { target: { value: 'station-a' } }); fireEvent.click(screen.getByRole('button', { name: '未来24小时' })); expect(await screen.findByText('未来24小时预报尚未配置。')).toBeVisible(); expect(screen.queryByRole('button', { name: '未来48小时' })).not.toBeInTheDocument(); expect(request.mock.calls.some(call => String(call[0]).endsWith('horizon_hours=24'))).toBe(true)
})
it('试算提交当前历史假设并明确缺数，不写正式事件', async () => {
  mount(); fireEvent.click(screen.getByRole('button', { name: '方案试算' })); await screen.findByRole('option', { name: '已核对溶氧规则 · 第1版' }); fireEvent.change(screen.getByLabelText('规则草稿'), { target: { value: 'rule-a' } }); fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-10-19T01:00' } }); fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-10-19T02:00' } }); fireEvent.click(screen.getByLabelText('34号塘')); fireEvent.change(screen.getByLabelText('试算目的'), { target: { value: '检查数据覆盖' } }); fireEvent.click(screen.getByRole('button', { name: '开始试算' })); expect(await screen.findByText('样本不足')).toBeVisible(); expect(screen.getByText('无法判断')).toBeVisible(); expect(request.mock.calls.find(call => call[1] === 'POST')?.[2]).toMatchObject({ mode: 'CURRENT_HYPOTHESIS', unit_ids: ['pond-a'] })
})
it('撤权后清空规则和表单，不继续展示旧公司资料', async () => {
  mount(); await newDraft(); act(() => window.dispatchEvent(new Event('huahai-permissions-changed'))); expect(screen.getByRole('alert')).toHaveTextContent('访问权限已变化'); expect(screen.queryByLabelText('规则名称')).not.toBeInTheDocument(); expect(screen.queryByText('试验规则')).not.toBeInTheDocument()
})
it('有权查看历史异常原因时按需读取冻结证据，关闭归还焦点', async () => {
  request.mockImplementation(async path => path.endsWith('/alert-overview') ? { summary: { abnormal_units: 1 }, units: [unit], rules: [], evaluated_at: null, active_alerts: [{ alert_id: 'event-a', unit_id: 'pond-a', severity: 'WARNING', type_label: '低氧', test_only: false, base_name: '东海基地', pond_name: '34号塘', value: '3', unit: 'mg/L' }] } : { alert_id: 'event-a', title: '低氧', unit_id: 'pond-a', read_only: true, summary: { current_value: '3', unit: 'mg/L' }, condition_result: { truth: 'UNKNOWN', missing: ['读数来源待核对'] }, evidence: {} })
  mount(); const open = await screen.findByRole('button', { name: '查看原因' }); open.focus(); fireEvent.click(open); fireEvent.click(await screen.findByText('当时条件判断', { exact: true })); expect(await screen.findByText('读数来源待核对')).toBeVisible(); fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '返回预警' })); await waitFor(() => expect(open).toHaveFocus())
})
it('人工基线确认提交固定候选版本，不把候选直接当成正式基线', async () => {
  const baseline = { baseline_id: 'baseline-a', version: 3, unit_id: 'pond-a', metric_code: 41206, value: '6', unit: 'mg/L', status: 'CANDIDATE', provenance: '人工核对', valid_from: '2026-10-20T00:00:00Z', valid_until: '2026-11-20T00:00:00Z' }
  request.mockImplementation(async (path, _method, _body) => { if (path.endsWith('/alert-baselines')) return { items: [baseline], unit_options: [unit], metric_options: metrics, permissions: {} }; if (path.endsWith('/confirm')) return { ...baseline, version: 4, status: 'CONFIRMED' }; return { summary: {}, units: [], rules: [] } })
  mount(); fireEvent.click(screen.getByRole('button', { name: '人工基线' })); fireEvent.click(await screen.findByRole('button', { name: '确认此基线' })); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '人工核对依据有效' } }); fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '确认此基线' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument()); expect(request.mock.calls.find(call => String(call[0]).endsWith('/confirm'))?.[2]).toMatchObject({ expected_version: 3, reason: '人工核对依据有效' })
})
it('读取拒绝会撤去旧配置，不残留编辑弹窗', async () => {
  mount(); await newDraft(); request.mockRejectedValueOnce(new FarmRequestError('SCOPE_FORBIDDEN', '权限已撤销', 403)); fireEvent.click(screen.getByRole('button', { name: '保存草稿' })); expect(await screen.findByText('访问权限已变化，请重新读取公司资料。')).toBeVisible(); expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
it('全部与任一切换保留子条件和阈值', async () => {
  stored = [{ ...rule, draft_definition: { ...definition, condition: { op: 'all', alignment_seconds: 60, conditions: [definition.condition, { ...definition.condition, value: '5' }] } } }]
  mount(); fireEvent.click(screen.getByRole('button', { name: '规则库' })); fireEvent.click(await screen.findByRole('button', { name: '编辑规则' })); await act(async () => { await Promise.resolve() }); fireEvent.change(screen.getByLabelText('条件关系0'), { target: { value: 'any' } }); expect(screen.getAllByLabelText('阈值（mg/L）').map(input => (input as HTMLInputElement).value)).toEqual(['4', '5']); fireEvent.change(screen.getByLabelText('条件关系0'), { target: { value: 'all' } }); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '保留原条件' } }); fireEvent.click(screen.getByRole('button', { name: '保存草稿' })); await screen.findByText('草稿已保存。'); expect(savedBodies[0]).toMatchObject({ definition: { condition: { op: 'all', alignment_seconds: 60, conditions: [{ value: '4' }, { value: '5' }] } } })
})
it('未知结果不能通过返回、关闭或Escape丢掉原请求', async () => {
  const base = request.getMockImplementation()!; request.mockImplementation(async (path, method, body, signal) => { if (method === 'POST') throw new FarmRequestError('NETWORK_UNAVAILABLE', '断线'); return base(path, method, body, signal) })
  mount(); await newDraft(); fireEvent.click(screen.getByRole('button', { name: '保存草稿' })); await screen.findByText('保存结果未知。内容已锁定，请用原操作重试。'); expect(within(screen.getByRole('dialog')).getByRole('button', { name: '返回' })).toBeDisabled(); fireEvent.click(screen.getByRole('button', { name: '关闭编辑' })); fireEvent.keyDown(document, { key: 'Escape' }); expect(screen.getByRole('dialog')).toBeInTheDocument(); expect(screen.getByRole('button', { name: '用原操作重试' })).toBeEnabled(); const unload = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(unload); expect(unload.defaultPrevented).toBe(true)
})
it('409保留本地草稿，对照当前版后以新CAS继续保存', async () => {
  const base = request.getMockImplementation()!; let first = true; const writes: Record<string, unknown>[] = []
  request.mockImplementation(async (path, method, body, signal) => { if (path.endsWith('/alert-rules/rule-a') && method === 'PUT') { writes.push(body as Record<string, unknown>); if (first) { first = false; throw new FarmRequestError('VERSION_CONFLICT', '版本已改变', 409) }; return { ...rule, version: 8, title: '本地新名称', draft_definition: (body as { definition: AlertRuleDefinition }).definition } }; if (path.endsWith('/alert-rules/rule-a') && (!method || method === 'GET')) return { ...rule, version: 7, draft_definition: { ...definition, title: '服务器新名称' } }; return base(path, method, body, signal) })
  mount(); fireEvent.click(screen.getByRole('button', { name: '规则库' })); fireEvent.click(await screen.findByRole('button', { name: '编辑规则' })); await act(async () => { await Promise.resolve() }); fireEvent.change(screen.getByLabelText('规则名称'), { target: { value: '本地新名称' } }); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '本人调整' } }); fireEvent.click(screen.getByRole('button', { name: '保存草稿' })); fireEvent.click(await screen.findByRole('button', { name: '按当前版本继续编辑' })); expect(screen.getByLabelText('规则名称')).toHaveValue('本地新名称'); expect(screen.getByLabelText('变更原因')).toHaveValue('本人调整'); fireEvent.click(screen.getByRole('button', { name: '保存草稿' })); await screen.findByText('草稿已保存。'); expect(writes.map(body => body.expected_version)).toEqual([1, 7])
})
it('基线当前候选仍可选择历史确认版，读取失败明确显示', async () => {
  const base = request.getMockImplementation()!; request.mockImplementation(async (path, method, body, signal) => { if (path.endsWith('/alert-baselines')) return { items: [{ baseline_id: 'base-a', version: 3, status: 'CANDIDATE' }] }; if (path.endsWith('/alert-baselines/base-a/versions')) return { items: [{ baseline_id: 'base-a', version: 2, status: 'CONFIRMED', unit_id: 'pond-a', metric_code: 41206, value: '6', unit: 'mg/L' }] }; return base(path, method, body, signal) })
  mount(); await newDraft(); fireEvent.change(screen.getByLabelText('数据来源'), { target: { value: 'WATER' } }); fireEvent.change(screen.getByLabelText('指标'), { target: { value: '41206' } }); fireEvent.change(screen.getByLabelText('统计方式'), { target: { value: 'DEVIATION_PERCENT' } }); expect(await screen.findByRole('option', { name: '6 mg/L · 第2版' })).toBeInTheDocument(); fireEvent.change(screen.getByLabelText('已确认基线版本'), { target: { value: 'base-a:2' } }); expect(screen.getByLabelText('已确认基线版本')).toHaveValue('base-a:2')
})
it('原因详情保留条件操作与预报发布及有效时间，版本弹窗显示定义', async () => {
  request.mockImplementation(async path => path.endsWith('/alert-overview') ? { summary: { forecast_risk_units: 1 }, units: [unit], rules: [], evaluated_at: null, active_alerts: [{ alert_id: 'event-a', unit_id: 'pond-a', alert_type: 'FORECAST', severity: 'WARNING', type_label: '天气风险', test_only: false }] } : { alert_id: 'event-a', alert_type: 'FORECAST', title: '天气风险', unit_id: 'pond-a', read_only: true, metric_options: metrics, summary: {}, observed_at: '2026-10-21T00:00:00Z', condition_result: { truth: 'UNKNOWN', condition: { op: 'any', conditions: [definition.condition] }, children: [{ truth: 'UNKNOWN', condition: definition.condition, missing: ['缺少读数'] }] }, evidence: { inputs: [{ issued_at: '2026-10-21T00:00:00Z', valid_at: '2026-10-21T02:00:00Z' }] } })
  mount(); fireEvent.click(await screen.findByRole('button', { name: '查看原因' })); fireEvent.click(await screen.findByText('当时条件判断', { exact: true })); expect(await screen.findByText(/任一满足（塘水实测 溶氧 最新值 低于 4 mg\/L）/)).toBeVisible(); fireEvent.click(screen.getByText('当时采集与来源依据')); expect(screen.getByText('预测有效时间')).toBeVisible(); expect(screen.getAllByText('预报发布时间').length).toBeGreaterThan(0)
})
it('统计下钻保留基地和塘，只有预警读取权也能切预测记录', async () => {
  const measured = { alert_id: 'measured-a', unit_id: 'pond-a', station_id: 'station-a', base_name: '东海基地', pond_code: '34', pond_name: '34号塘', alert_type: 'RULE', type_label: '实测低氧', severity: 'WARNING', status: 'ACTIVE', source_type: 'DEVICE', test_only: false, triggered_at: '2026-10-22T00:00:00Z' }
  const predicted = { ...measured, alert_id: 'forecast-a', alert_type: 'FORECAST', type_label: '未来温度风险', source_type: 'WEATHER_FORECAST' }
  request.mockImplementation(async path => path.includes('/alert-overview') ? { summary: { abnormal_units: 1, forecast_risk_units: 1 }, units: [unit], rules: [], active_alerts: [measured, predicted], evaluated_at: null } : { items: [measured, predicted], has_more: false, health: { evaluation_state: 'RUNNING', last_evaluated_at: null, monitored_units: 1, units_without_sensors: 0, stale_units: 0, rule_count: 1 } })
  mount(['iot.alerts.read']); await screen.findByText('实测低氧'); fireEvent.change(screen.getByLabelText('基地'), { target: { value: 'station-a' } }); fireEvent.change(screen.getByLabelText('塘口'), { target: { value: 'pond-a' } }); fireEvent.click(await screen.findByRole('button', { name: /正在预警塘数/ })); expect(await screen.findByLabelText('预警塘口')).toHaveValue('pond-a'); expect(screen.getByLabelText('预警基地')).toHaveValue('station-a'); expect(await screen.findByText('实测低氧')).toBeVisible(); expect(screen.queryByText('未来温度风险')).not.toBeInTheDocument(); fireEvent.click(screen.getByRole('button', { name: '预测风险' })); expect(await screen.findByText('未来温度风险')).toBeVisible(); expect(screen.queryByText('实测低氧')).not.toBeInTheDocument(); expect(request.mock.calls.some(call => String(call[0]).includes('station_id=station-a') && String(call[0]).includes('unit_id=pond-a'))).toBe(true)
})
it('基线读取失败保留具体错误，气象来源不作硬编码未配置结论', async () => {
  const base = request.getMockImplementation()!; request.mockImplementation(async (path, method, body, signal) => { if (path.endsWith('/alert-baselines')) throw new Error('基线服务暂不可用'); return base(path, method, body, signal) })
  mount(); await newDraft(); expect(await screen.findByText('基线读取失败：基线服务暂不可用')).toBeVisible(); fireEvent.change(screen.getByLabelText('数据来源'), { target: { value: 'WEATHER_FORECAST' } }); expect(screen.queryByText('气象来源尚未配置，该条件当前无法判断。')).not.toBeInTheDocument()
})
it('仅生效权可检查并生效已有草稿，不要求写草稿也不隐藏动作', async () => {
  const base = request.getMockImplementation()!; request.mockImplementation(async (path, method, body, signal) => { if (path.endsWith('/alert-rules') && (!method || method === 'GET')) return { items: [{ ...rule, permissions: { can_edit: false, can_activate: true } }], metric_options: metrics, unit_options: [unit], permissions: { can_read: false, can_edit: false, can_activate: true }, capabilities: {} }; return base(path, method, body, signal) })
  mount(['iot.alert_rules.activate']); fireEvent.click(await screen.findByRole('button', { name: '检查并生效' })); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '核对已保存规则后生效' } }); fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '检查并生效' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument()); expect(request.mock.calls.filter(call => call[1] === 'POST').map(call => String(call[0]).split('/').at(-1))).toEqual(['check', 'activate']); expect(request.mock.calls.some(call => call[1] === 'PUT')).toBe(false)
})
it('历史版本详情展开真实规则定义和组合操作', async () => {
  const base = request.getMockImplementation()!; request.mockImplementation(async (path, method, body, signal) => path.endsWith('/versions') ? { items: [{ version: 1, status: 'DRAFT', definition: { ...definition, title: '历史规则名称', condition: { op: 'any', conditions: [definition.condition], alignment_seconds: 60 } } }] } : base(path, method, body, signal))
  mount(); fireEvent.click(screen.getByRole('button', { name: '规则库' })); fireEvent.click(await screen.findByRole('button', { name: '查看版本' })); expect(await screen.findByText('历史规则名称')).toBeVisible(); expect(screen.getByText('任一满足（塘水实测 溶氧 最新值 低于 4 mg/L）')).toBeVisible(); expect(screen.getByText('异常持续（秒）')).toBeVisible()
})
it('来源指标仅列本期支持值，旧不支持指标保留并明确不可用', async () => {
  const base = request.getMockImplementation()!; const options = [...metrics, { code: 41101, label: '气温', unit: '℃' }, { code: 42101, label: '土壤温度', unit: '℃' }]
  request.mockImplementation(async (path, method, body, signal) => path.endsWith('/alert-rules') && (!method || method === 'GET') ? { items: [{ ...rule, draft_definition: { ...definition, condition: { ...definition.condition, metric_code: 42101 } } }], metric_options: options, unit_options: [unit], permissions: { can_read: true, can_edit: true, can_activate: true }, capabilities: {} } : base(path, method, body, signal))
  mount(); fireEvent.click(screen.getByRole('button', { name: '规则库' })); fireEvent.click(await screen.findByRole('button', { name: '编辑规则' })); await act(async () => { await Promise.resolve() }); expect(screen.getByLabelText('指标')).toHaveValue('42101'); expect(screen.getByRole('option', { name: '土壤温度（当前来源不支持）' })).toBeDisabled(); expect(screen.queryByRole('option', { name: '气温（℃）' })).not.toBeInTheDocument(); fireEvent.change(screen.getByLabelText('数据来源'), { target: { value: 'WEATHER_FORECAST' } }); expect(screen.getByLabelText('指标')).toHaveValue(''); expect(screen.getByRole('option', { name: '气温（℃）' })).toBeInTheDocument(); expect(screen.queryByRole('option', { name: '溶氧（mg/L）' })).not.toBeInTheDocument(); expect(screen.queryByRole('option', { name: '最新值' })).not.toBeInTheDocument()
})
it('比例与每小时变化预览使用对应单位，不把百分比显示成浓度', () => {
  expect(conditionPreview({ ...definition.condition, statistic: 'PERCENT_CHANGE', value: '10' }, metrics)).toContain('10 %'); expect(conditionPreview({ ...definition.condition, statistic: 'DEVIATION_PERCENT', value: '10' }, metrics)).not.toContain('mg/L'); expect(conditionPreview({ ...definition.condition, statistic: 'RATE_PER_HOUR', value: '2' }, metrics)).toContain('2 mg/L/小时')
})
it('曾经生效后停用的规则显示当前未启用，保留配置版本与停用事实', async () => {
  stored = [{ ...rule, version: 4, status: 'DISABLED', active_version: null, active_definition: null }]
  mount(); fireEvent.click(screen.getByRole('button', { name: '规则库' })); expect(await screen.findByText('当前未启用')).toBeVisible(); expect(screen.getByText('配置第 4 版')).toBeVisible(); expect(within(screen.getByText('当前未启用').closest('li')!).getByText('已禁用')).toBeVisible(); expect(screen.queryByText('尚未生效')).not.toBeInTheDocument()
})
it('证据与版本时间用既有北京时间格式，冻结原值和版本数字保持不变', async () => {
  const base = request.getMockImplementation()!, effective = '2026-10-23T01:14:03+00:00', changed = '2026-10-23T01:15:04+00:00', issued = '2026-10-23T01:16:05+00:00', valid = '2026-10-23T03:17:06+00:00'
  const history = { items: [{ version: 4, status: 'DISABLED', effective_at: effective, changed_at: changed, definition: { ...definition, title: 'ISO时间展示核对' }, evidence: { issued_at: issued, valid_at: valid, arrival_at: '2026-10-01', value: 1100 } }] }, frozen = structuredClone(history)
  request.mockImplementation(async (path, method, body, signal) => path.endsWith('/versions') ? history : base(path, method, body, signal))
  mount(); fireEvent.click(screen.getByRole('button', { name: '规则库' })); fireEvent.click(await screen.findByRole('button', { name: '查看版本' })); const dialog = within(await screen.findByRole('dialog')); expect(await dialog.findByText('10/23 09:14:03')).toBeVisible(); expect(dialog.getByText('10/23 09:15:04')).toBeVisible(); expect(dialog.getByText('10/23 09:16:05')).toBeVisible(); expect(dialog.getByText('10/23 11:17:06')).toBeVisible(); expect(dialog.getByText('2026-10-01')).toBeVisible(); expect(dialog.getByText('4', { exact: true })).toBeVisible(); expect(dialog.getByText('1100', { exact: true })).toBeVisible(); expect(dialog.queryByText(effective)).not.toBeInTheDocument(); expect(history).toEqual(frozen)
})

it('AS_WAS从专用历史元数据选择规则，历史引用塘可选且body不带definition', async () => {
  const base = request.getMockImplementation()!
  const historicalUnit = { unit_id: 'pond-old', name: '历史引用塘', base_name: '西湾基地' }
  request.mockImplementation(async (path, method, body, signal) => {
    if (path.endsWith('/alert-simulation-options')) return { items: [{ rule_id: 'rule-historical', title: '已停用历史规则', unit_ids: ['pond-old'] }], unit_options: [unit, historicalUnit], permissions: { can_run: true } }
    if (path.endsWith('/alert-simulations') && method === 'POST') return { simulation_id: 'aswas', status: 'COMPLETED', ...(body as object), report: { test_only: true, formal_events_written: 0, outbox_written: 0, units: [{ unit_id: 'pond-old', result: { truth: 'UNKNOWN', missing: ['当时阶段证据不足'] }, interval_initial_state: { state: 'UNKNOWN', started_before_interval: false } }], warnings: ['UNKNOWN_INTERNAL_WARNING'] } }
    return base(path, method, body, signal)
  })
  mount(); fireEvent.click(screen.getByRole('button', { name: '方案试算' })); fireEvent.change(screen.getByLabelText('回放方式'), { target: { value: 'AS_WAS' } }); await screen.findByRole('option', { name: '已停用历史规则' }); fireEvent.change(screen.getByLabelText('已保存规则'), { target: { value: 'rule-historical' } }); fireEvent.click(screen.getByLabelText('西湾基地 · 历史引用塘')); fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-10-19T01:00' } }); fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-10-19T02:00' } }); fireEvent.change(screen.getByLabelText('试算目的'), { target: { value: '核对当时配置' } }); fireEvent.click(screen.getByRole('button', { name: '开始试算' })); expect(await screen.findByText('当时阶段证据不足')).toBeVisible(); const body = request.mock.calls.find(call => call[1] === 'POST')?.[2] as Record<string, unknown>; expect(Object.keys(body).sort()).toEqual(['client_command_id', 'end_at', 'mode', 'reason', 'rule_id', 'start_at', 'unit_ids']); expect(body).toMatchObject({ mode: 'AS_WAS', rule_id: 'rule-historical', unit_ids: ['pond-old'] }); expect(body).not.toHaveProperty('definition'); expect(screen.getByText('区间初始状态无法判断')).toBeVisible(); expect(screen.queryByText('UNKNOWN_INTERNAL_WARNING')).not.toBeInTheDocument(); expect(screen.queryByText(/安全|无异常/)).not.toBeInTheDocument()
})
it('切换回放方式清结果和选择，UNKNOWN锁模式且沿同一原键重试', async () => {
  let first = true; const bodies: unknown[] = [], base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => { if (path.endsWith('/alert-simulations') && method === 'POST') { bodies.push(body); if (first) { first = false; throw new FarmRequestError('NETWORK_UNAVAILABLE', '断网') } }; return base(path, method, body, signal) })
  mount(); fireEvent.click(screen.getByRole('button', { name: '方案试算' })); await screen.findByRole('option', { name: '已核对溶氧规则 · 第1版' }); fireEvent.change(screen.getByLabelText('规则草稿'), { target: { value: 'rule-a' } }); fireEvent.click(screen.getByLabelText('34号塘')); fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-10-19T01:00' } }); fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-10-19T02:00' } }); fireEvent.change(screen.getByLabelText('试算目的'), { target: { value: '保留原命令' } }); fireEvent.click(screen.getByRole('button', { name: '开始试算' })); expect(await screen.findByRole('dialog')).toBeVisible(); expect(screen.getByLabelText('回放方式')).toBeDisabled(); fireEvent.keyDown(document, { key: 'Escape' }); expect(screen.getByRole('dialog')).toBeInTheDocument(); fireEvent.click(screen.getByRole('button', { name: '用原操作重试' })); await screen.findByText('样本不足'); expect(bodies[1]).toEqual(bodies[0]); fireEvent.change(screen.getByLabelText('回放方式'), { target: { value: 'AS_WAS' } }); await screen.findByRole('option', { name: definition.title }); expect(screen.queryByRole('region', { name: '试算结果' })).not.toBeInTheDocument(); expect(screen.getByLabelText('已保存规则')).toHaveValue('')
})
it('试算仅run权限不读取规则或历史规则目录，保持已有UI规则门禁', async () => {
  mount(['iot.alert_simulations.run']); expect(screen.getByLabelText('回放方式')).toBeEnabled(); fireEvent.change(screen.getByLabelText('回放方式'), { target: { value: 'AS_WAS' } }); await act(async () => { await Promise.resolve() }); expect(request.mock.calls.some(call => /alert-rules|alert-simulation-options/.test(String(call[0])))).toBe(false); expect(screen.getByRole('button', { name: '开始试算' })).toBeDisabled()
})
it('历史报告按模式标识，前置异常仅依显式证明显示，事后确认基线不冒充当时已确认', async () => {
  historicalReport({ simulation_id: 'old', status: 'COMPLETED', mode: 'AS_WAS', start_at: '2026-10-19T00:00:00Z', end_at: '2026-10-19T01:00:00Z', definition: { title: '历史版本规则' }, report: { test_only: true, formal_events_written: 0, outbox_written: 0, units: [{ unit_id: 'pond-a', sample_count: 2, interval_initial_state: { state: 'ACTIVE', started_before_interval: true }, result: { truth: 'TRUE', history_context: { late_confirmed_baselines: ['fixed-v2'] } } }], warnings: [] } })
  mount(['iot.alert_simulations.read']); expect(await screen.findByText(/按当时配置回放 · 历史版本规则/)).toBeVisible(); fireEvent.click(screen.getByRole('button', { name: '查看结果' })); expect(await screen.findByText('区间开始前已处于异常')).toBeVisible(); expect(screen.getByText('使用了事后确认且有效期覆盖该时段的基线。')).toBeVisible()
})

it('真实result嵌套初态和历史分段按冻结依据展开，UNKNOWN代码译中文', async () => {
  historicalReport({ simulation_id: 'nested', status: 'COMPLETED', mode: 'AS_WAS', start_at: '2026-10-19T00:00:00Z', end_at: '2026-10-19T01:00:00Z', report: { test_only: true, formal_events_written: 0, outbox_written: 0, units: [{ unit_id: 'pond-a', result: { truth: 'UNKNOWN', missing: [{ code: 'INITIAL_STATE_UNPROVEN' }], interval_initial_state: { state: 'UNKNOWN', started_before_interval: true }, history_context: { rule_version: 7, baseline_versions: { 'private-key': { version: 2 } } }, context_segments: [{ start_at: '2026-10-19T00:00:00Z', end_at: '2026-10-19T01:00:00Z', rule_version: 6, missing: [{ code: 'RULE_HISTORY_MISSING' }] }] } }], warnings: [] } })
  mount(['iot.alert_simulations.read']); fireEvent.click(await screen.findByRole('button', { name: '查看结果' })); expect(await screen.findByText('区间初始状态无法判断')).toBeVisible(); expect(screen.getByText('区间前证据不足，初始状态无法证明。')).toBeVisible(); expect(screen.queryByText('区间开始前已处于异常')).not.toBeInTheDocument(); fireEvent.click(screen.getByText('查看版本与判断依据')); expect(await screen.findByText('该时段缺少规则历史版本。')).toBeVisible(); expect(screen.getByText('基线版本')).toBeVisible(); expect(screen.queryByText('private-key')).not.toBeInTheDocument()
})

it('切公司卸载原试算上下文，旧POST迟到不复活报告或未知对话框', async () => {
  let finish!: (value: unknown) => void
  const held = new Promise(resolve => { finish = resolve }), base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => path.endsWith('/alert-simulations') && method === 'POST' ? held : path.includes('/company-b/') && path.endsWith('/alert-rules') ? { items: [], metric_options: metrics, unit_options: [], permissions: {}, capabilities: {} } : base(path, method, body, signal))
  const view = render(<AlertRuleWorkspace client={client} company={company} stations={[station]} units={[unit]} species={[]} permissions={permissions} local={false} onDevices={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: '方案试算' })); await screen.findByRole('option', { name: '已核对溶氧规则 · 第1版' }); fireEvent.change(screen.getByLabelText('规则草稿'), { target: { value: 'rule-a' } }); fireEvent.click(screen.getByLabelText('34号塘')); fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-10-19T01:00' } }); fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-10-19T02:00' } }); fireEvent.change(screen.getByLabelText('试算目的'), { target: { value: '旧公司试算' } }); fireEvent.click(screen.getByRole('button', { name: '开始试算' })); await screen.findByRole('dialog')
  view.rerender(<AlertRuleWorkspace client={client} company="company-b" stations={[]} units={[]} species={[]} permissions={permissions} local={false} onDevices={vi.fn()} />)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument(); const body = request.mock.calls.find(call => call[1] === 'POST')?.[2] as object
  await act(async () => { finish({ simulation_id: 'old', status: 'COMPLETED', ...body, report: { test_only: true, formal_events_written: 0, outbox_written: 0, units: [{ unit_id: 'pond-a', result: { truth: 'UNKNOWN', missing: ['旧公司报告'] } }] } }) }); expect(screen.queryByText('旧公司报告')).not.toBeInTheDocument(); expect(screen.queryByRole('region', { name: '试算结果' })).not.toBeInTheDocument()
})
it('可靠条件TRUE保持成立，局部历史配置UNKNOWN及初态UNKNOWN分别呈现', async () => {
  historicalReport({ simulation_id: 'or-proof', status: 'COMPLETED', mode: 'AS_WAS', report: { test_only: true, formal_events_written: 0, outbox_written: 0, units: [{ unit_id: 'pond-a', result: { truth: 'TRUE', history_context: { state: 'UNKNOWN', missing: [{ code: 'WEATHER_SOURCE_HISTORY_MISSING' }] }, interval_initial_state: { state: 'UNKNOWN', started_before_interval: false, requires_input_proof: true } } }], warnings: [] } })
  mount(['iot.alert_simulations.read']); fireEvent.click(await screen.findByRole('button', { name: '查看结果' })); expect(await screen.findByText('条件成立')).toBeVisible(); expect(await screen.findByText('区间初始状态无法判断')).toBeVisible(); expect(screen.queryByText('区间开始前已处于异常')).not.toBeInTheDocument()
})
it.each([
  ['CURRENT_HYPOTHESIS', { items: [null], unit_options: [unit], permissions: {} }],
  ['AS_WAS', { items: [null], unit_options: [unit], permissions: { can_run: true } }],
  ['AS_WAS', { items: [{ rule_id: 'bad', title: '损坏目录', unit_ids: ['outside'] }], unit_options: [unit], permissions: { can_run: true } }],
  ['AS_WAS', { items: [], unit_options: [unit], permissions: { can_run: 'true' } }],
])('试算%s损坏2xx选项进入中文读取失败，不展开null或越界目录', async (mode, payload) => {
  const base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => path.endsWith(mode === 'AS_WAS' ? '/alert-simulation-options' : '/alert-rules') ? payload : base(path, method, body, signal))
  mount(); fireEvent.click(screen.getByRole('button', { name: '方案试算' })); if (mode === 'AS_WAS') fireEvent.change(screen.getByLabelText('回放方式'), { target: { value: mode } }); expect(await screen.findByRole('alert')).toHaveTextContent('资料未完整读取'); expect(screen.getByRole('button', { name: '开始试算' })).toBeDisabled(); expect(screen.queryByText(/TypeError|Cannot read/)).not.toBeInTheDocument()
})
it('损坏2xx报告units含null保留原命令，并以同一键确认，不显示英文TypeError', async () => {
  const base = request.getMockImplementation()!; let first = true; const bodies: unknown[] = []
  request.mockImplementation(async (path, method, body, signal) => { if (path.endsWith('/alert-simulations') && method === 'POST') { bodies.push(body); if (first) { first = false; return { simulation_id: 'bad', status: 'COMPLETED', ...(body as object), report: { test_only: true, formal_events_written: 0, outbox_written: 0, units: [null] } } } }; return base(path, method, body, signal) })
  mount(); fireEvent.click(screen.getByRole('button', { name: '方案试算' })); await screen.findByRole('option', { name: '已核对溶氧规则 · 第1版' }); fireEvent.change(screen.getByLabelText('规则草稿'), { target: { value: 'rule-a' } }); fireEvent.click(screen.getByLabelText('34号塘')); fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-10-19T01:00' } }); fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-10-19T02:00' } }); fireEvent.change(screen.getByLabelText('试算目的'), { target: { value: '核对损坏回执' } }); fireEvent.click(screen.getByRole('button', { name: '开始试算' })); await screen.findByRole('dialog'); expect(screen.getByLabelText('回放方式')).toBeDisabled(); expect(screen.getByRole('alert')).toHaveTextContent('试算回执未确认'); fireEvent.click(screen.getByRole('button', { name: '用原操作重试' })); await screen.findByText('样本不足'); expect(bodies[1]).toEqual(bodies[0])
})

it('ASWAS actor有A与B但规则历史仅A时不显示从未关联B，旧当前请求不受影响', async () => {
  const base = request.getMockImplementation()!, other = { unit_id: 'pond-b', name: '未关联B塘' }
  request.mockImplementation(async (path, method, body, signal) => path.endsWith('/alert-simulation-options') ? { items: [{ rule_id: 'history-a', title: '仅关联A的历史规则', unit_ids: ['pond-a'] }], unit_options: [unit, other], permissions: { can_run: true } } : base(path, method, body, signal))
  mount(); fireEvent.click(screen.getByRole('button', { name: '方案试算' })); fireEvent.change(screen.getByLabelText('回放方式'), { target: { value: 'AS_WAS' } }); await screen.findByRole('option', { name: '仅关联A的历史规则' }); fireEvent.change(screen.getByLabelText('已保存规则'), { target: { value: 'history-a' } }); expect(screen.getByLabelText('34号塘')).toBeVisible(); expect(screen.queryByLabelText('未关联B塘')).not.toBeInTheDocument()
})

it('历史列表只读摘要，点击才读取冻结详情，拒绝损坏详情且不发写请求', async () => {
  historicalReport({ simulation_id: 'summary-only', status: 'COMPLETED', mode: 'AS_WAS', definition: { title: '摘要报告' }, report: { test_only: true, formal_events_written: 0, outbox_written: 0, units: [null] } })
  mount(['iot.alert_simulations.read']); const button = await screen.findByRole('button', { name: '查看结果' })
  expect(request.mock.calls.some(call => String(call[0]).endsWith('/summary-only'))).toBe(false)
  expect(screen.queryByRole('region', { name: '试算结果' })).not.toBeInTheDocument()
  fireEvent.click(button); expect(await screen.findByRole('alert')).toHaveTextContent('资料未完整读取')
  expect(screen.queryByRole('region', { name: '试算结果' })).not.toBeInTheDocument()
  expect(request.mock.calls.filter(call => String(call[0]).endsWith('/summary-only'))).toHaveLength(1)
  expect(request.mock.calls.every(call => !call[1] || call[1] === 'GET')).toBe(true)
})
it('切公司后晚到的历史报告不重新显示', async () => {
  historicalReport({ simulation_id: 'held', status: 'COMPLETED', mode: 'AS_WAS' })
  const base = request.getMockImplementation()!; let finish!: (value: unknown) => void
  request.mockImplementation(async (path, method, body, signal) => path.endsWith('/held') ? new Promise(resolve => { finish = resolve }) : base(path, method, body, signal))
  const view = mount(['iot.alert_simulations.read']); fireEvent.click(await screen.findByRole('button', { name: '查看结果' }))
  view.rerender(<AlertRuleWorkspace key="company-b" client={client} company="company-b" stations={[]} units={[]} species={[]} permissions={['iot.alert_simulations.read']} local={false} onDevices={vi.fn()} />)
  await act(async () => { finish({ simulation_id: 'held', status: 'COMPLETED', mode: 'AS_WAS', report: { test_only: true, formal_events_written: 0, outbox_written: 0, units: [{ unit_id: 'pond-a', result: { truth: 'UNKNOWN', missing: ['旧公司冻结报告'] } }] } }) })
  expect(screen.queryByText('旧公司冻结报告')).not.toBeInTheDocument(); expect(screen.queryByRole('region', { name: '试算结果' })).not.toBeInTheDocument()
})
it('历史详情读取撤权后清空报告及当前工作区', async () => {
  historicalReport({ simulation_id: 'denied', status: 'COMPLETED', mode: 'AS_WAS' })
  const base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => { if (path.endsWith('/denied')) throw new FarmRequestError('SCOPE_FORBIDDEN', '权限已撤销', 403); return base(path, method, body, signal) })
  mount(['iot.alert_simulations.read']); fireEvent.click(await screen.findByRole('button', { name: '查看结果' }))
  expect(await screen.findByText('访问权限已变化，请重新读取公司资料。')).toBeVisible(); expect(screen.queryByRole('region', { name: '试算结果' })).not.toBeInTheDocument()
})

it('历史报告使用冻结指标名及中文基线状态，区间累计后确认提示保留', async () => {
  historicalReport({ simulation_id: 'frozen', status: 'COMPLETED', mode: 'CURRENT_HYPOTHESIS', report: { test_only: true, formal_events_written: 0, outbox_written: 0, units: [{ unit_id: 'pond-a', result: { truth: 'UNKNOWN', condition: { ...definition.condition, metric_code: 49355 }, metric_bindings: [{ metric_code: 49355, metric_name: '冻结指标名称', metric_unit: 'mg/L', metric_version: 3 }], late_confirmed_baselines: [{ version: 2 }], history_context: { baseline_versions: { key: { version: 2, status: 'CONFIRMED' } } } } }] } })
  mount(['iot.alert_simulations.read']); fireEvent.click(await screen.findByRole('button', { name: '查看结果' })); expect(await screen.findByText('使用了事后确认且有效期覆盖该时段的基线。')).toBeVisible()
  fireEvent.click(screen.getByText('查看版本与判断依据')); expect(await screen.findByText(/塘水实测 冻结指标名称/)).toBeVisible(); expect(screen.getByText('已确认')).toBeVisible(); expect(screen.queryByText('CONFIRMED')).not.toBeInTheDocument(); expect(screen.queryByText('指标待选')).not.toBeInTheDocument()
})

it('新报告明确未实际用过后确认基线时，不把配置候选当作使用证明', async () => {
  historicalReport({ simulation_id: 'unused', status: 'COMPLETED', mode: 'CURRENT_HYPOTHESIS', report: { test_only: true, formal_events_written: 0, outbox_written: 0, units: [{ unit_id: 'pond-a', result: { truth: 'UNKNOWN', late_confirmed_baselines: [], history_context: { late_confirmed_baselines: [{ version: 2 }] } } }] } })
  mount(['iot.alert_simulations.read']); fireEvent.click(await screen.findByRole('button', { name: '查看结果' })); expect(await screen.findByText('无法判断')).toBeVisible(); expect(screen.queryByText('使用了事后确认且有效期覆盖该时段的基线。')).not.toBeInTheDocument()
})

it('仅测点配置权限直接进入独立目录，不索取生产或遥测', async () => {
  request.mockImplementation(async path => path.endsWith('/alert-point-options') ? { unit_options: [], permissions: { can_read: true, can_configure: true } } : { items: [] })
  mount(['iot.alert_points.configure']); expect(await screen.findByRole('heading', { name: '测点档案' })).toBeVisible(); expect(screen.getByRole('button', { name: '测点与水层' })).toHaveAttribute('aria-current', 'page')
  expect(request.mock.calls.every(call => String(call[0]).endsWith('/alert-point-options'))).toBe(true)
})
it('移位基线显示暂停提示，确认权可对原值重新确认而不获编辑权', async () => {
  const base = request.getMockImplementation()!, record = { baseline_id: 'position-base', version: 3, unit_id: unit.unit_id, metric_code: 41206, value: '4', unit: 'mg/L', status: 'CONFIRMED', provenance: '人工值保持', valid_from: '2026-10-20T00:00:00Z', valid_until: '2026-11-20T00:00:00Z', position_status: { state: 'PARTIAL' } }
  request.mockImplementation(async (path, method, body, signal) => path.endsWith('/alert-baselines') ? { items: [record], metric_options: metrics, unit_options: [unit], permissions: {} } : path.endsWith('/confirm') ? { ...record, version: 4, position_status: { state: 'READY' } } : base(path, method, body, signal))
  mount(['iot.alert_baselines.confirm']); expect(await screen.findByText('部分测点已移位，旧基线对这些测点暂停使用。')).toBeVisible(); expect(screen.queryByRole('button', { name: '建立新候选版本' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重新确认当前位置' })); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '已核对新位置适用此人工值' } }); fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '确认此基线' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(request.mock.calls.find(call => String(call[0]).endsWith('/confirm'))?.[2]).toMatchObject({ expected_version: 3, reason: '已核对新位置适用此人工值' })
  expect(Object.keys(request.mock.calls.find(call => String(call[0]).endsWith('/confirm'))?.[2] as object).sort()).toEqual(['client_command_id', 'expected_version', 'reason'])
})

it('规则按基地或塘名查找，筛选不清掉已选塘，非必填鱼种阶段默认折叠', async () => {
  const base = request.getMockImplementation()!, ponds = [{ ...unit, base_name: '甲基地' }, { unit_id: 'pond-b', name: '34号塘', base_name: '乙基地' }]
  request.mockImplementation(async (path, method, body, signal) => {
    if (path.endsWith('/alert-rules') && (!method || method === 'GET')) return { items: stored, metric_options: metrics, unit_options: ponds, permissions: { can_edit: true, can_activate: true }, capabilities: {} }
    return base(path, method, body, signal)
  })
  mount(); fireEvent.click(screen.getByRole('button', { name: '规则库' })); fireEvent.click(await screen.findByRole('button', { name: '新建规则' }))
  expect(screen.getByText('限定鱼种与阶段（选填）').closest('details')).not.toHaveAttribute('open')
  fireEvent.change(screen.getByLabelText('规则名称'), { target: { value: '跨基地规则' } }); fireEvent.click(screen.getByLabelText('甲基地 · 34号塘'))
  fireEvent.change(screen.getByLabelText('查找适用塘口'), { target: { value: '乙基地' } }); expect(screen.queryByLabelText('甲基地 · 34号塘')).not.toBeInTheDocument(); fireEvent.click(screen.getByLabelText('乙基地 · 34号塘'))
  expect(screen.getByText('已选 2 塘')).toBeVisible(); fireEvent.change(screen.getByLabelText('查找适用塘口'), { target: { value: '' } }); expect(screen.getByLabelText('甲基地 · 34号塘')).toBeChecked(); expect(screen.getByLabelText('乙基地 · 34号塘')).toBeChecked(); const preview = within(screen.getByRole('region', { name: '规则预览与检查' })); expect(preview.getByText('甲基地 · 34号塘')).toBeVisible(); expect(preview.getByText('乙基地 · 34号塘')).toBeVisible()
  fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '核对两基地授权范围' } }); fireEvent.click(screen.getByRole('button', { name: '保存草稿' })); await screen.findByText('草稿已保存。')
  expect(savedBodies[0]).toMatchObject({ definition: { unit_ids: ['pond-a', 'pond-b'] } }); expect(request.mock.calls.some(call => String(call[0]).endsWith('/activate'))).toBe(false)
})
it('公司标准与塘内鱼种分开显示，来回切换保留未保存公司草稿', async () => {
  const base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => path.endsWith('/species-alert-standards') ? {
    version: 1, standards: [{ standard_id: 'standard-a', species_id: 'fish-a', species_name: '草鱼', stage_name: '鱼苗', version: 1, limits: [{ metric_code: 41206, lower: '4', upper: null }] }],
    species_options: [{ species_id: 'fish-a', name: '草鱼' }], metric_options: metrics, unit_options: [], permissions: { can_manage_standards: true, can_manage_species: true }
  } : base(path, method, body, signal))
  mount([...permissions, 'iot.alerts.standard_configure', 'iot.alerts.species_configure']); fireEvent.click(screen.getByRole('button', { name: '品种与阶段' }))
  expect(await screen.findByRole('region', { name: '公司鱼种预警标准' })).toBeVisible(); expect(screen.queryByRole('heading', { level: 2 })).not.toBeInTheDocument(); expect(screen.queryByRole('region', { name: '塘内鱼种与预警标准' })).not.toBeInTheDocument()
  fireEvent.change(await screen.findByLabelText('标准1指标1最低要求'), { target: { value: '6' } }); fireEvent.change(screen.getByLabelText('公司标准设置原因'), { target: { value: '暂存现场修改' } })
  fireEvent.click(screen.getByRole('button', { name: '塘内鱼种' })); expect(screen.getByRole('region', { name: '塘内鱼种与预警标准' })).toBeVisible(); expect(screen.queryByRole('region', { name: '公司鱼种预警标准' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '公司标准' })); expect(screen.getByLabelText('标准1指标1最低要求')).toHaveValue(6); expect(screen.getByLabelText('公司标准设置原因')).toHaveValue('暂存现场修改'); expect(request.mock.calls.every(call => !['POST', 'PUT'].includes(String(call[1])))).toBe(true)
})
it('标准保存结果未知时留在原分区，重试确认后才可切换', async () => {
  const onPendingChange = vi.fn(), base = request.getMockImplementation()!, replies = { version: 1, standards: [], species_options: [], metric_options: metrics, unit_options: [], permissions: { can_manage_standards: true, can_manage_species: true } }, writes: unknown[] = []
  request.mockImplementation(async (path, method, body, signal) => {
    if (path.endsWith('/species-alert-standards')) {
      if (method === 'PUT') { writes.push(body); if (writes.length === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '断线'); return { ...replies, version: 2 } }
      return replies
    }
    return base(path, method, body, signal)
  })
  const view = mount([...permissions, 'iot.alerts.standard_configure'], company, onPendingChange); fireEvent.click(screen.getByRole('button', { name: '品种与阶段' })); fireEvent.change(await screen.findByLabelText('公司标准设置原因'), { target: { value: '确认当前标准目录' } }); fireEvent.click(screen.getByRole('button', { name: '保存公司鱼种标准' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试公司标准' }); expect(onPendingChange).toHaveBeenLastCalledWith(true)
  expect(screen.getByRole('button', { name: '塘内鱼种' })).toBeDisabled(); expect(screen.getByRole('button', { name: '公司标准' })).toBeDisabled(); expect(screen.getByLabelText('公司标准设置原因')).toBeDisabled()
  for (const name of ['规则库', '人工基线', '指标与探头']) { const navigation = screen.getByRole('button', { name }); expect(navigation).toBeDisabled(); fireEvent.click(navigation) }
  expect(screen.getByRole('region', { name: '公司鱼种预警标准' })).toBeVisible(); expect(request.mock.calls.some(call => String(call[0]).endsWith('/alert-rules'))).toBe(false)
  fireEvent.click(retry); expect(await screen.findByText('公司鱼种标准已保存，引用塘口已更新。')).toBeVisible(); await waitFor(() => expect(screen.getByRole('button', { name: '塘内鱼种' })).toBeEnabled()); expect(writes).toHaveLength(2); expect(writes[0]).toEqual(writes[1]); expect(screen.getByRole('button', { name: '规则库' })).toBeEnabled(); fireEvent.click(screen.getByRole('button', { name: '规则库' })); expect(await screen.findByRole('region', { name: '规则库' })).toBeVisible(); expect(onPendingChange).toHaveBeenLastCalledWith(false); view.unmount(); expect(onPendingChange).toHaveBeenLastCalledWith(false)
})

it.each([
  { status: 409, unknown: false }, { status: 422, unknown: false },
  { status: 408, unknown: true }, { status: 429, unknown: true }, { status: 503, unknown: true },
])('真实IAM试算HTTP$status按契约处理，未知=$unknown', async ({ status, unknown }) => {
  const base = request.getMockImplementation()!, bodies: Record<string, unknown>[] = []
  request.mockImplementation(async (path, method, body, signal) => {
    if (path.endsWith('/alert-simulations') && method === 'POST') {
      bodies.push(body as Record<string, unknown>)
      if (bodies.length === 1) throw new AdminRequestError('ADMIN_HTTP_' + status, undefined, '本次服务反馈', status)
    }
    return base(path, method, body, signal)
  })
  mount(); fireEvent.click(screen.getByRole('button', { name: '方案试算' }))
  await screen.findByRole('option', { name: '已核对溶氧规则 · 第1版' })
  fireEvent.change(screen.getByLabelText('规则草稿'), { target: { value: 'rule-a' } })
  fireEvent.click(screen.getByLabelText('34号塘'))
  fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-10-19T01:00' } })
  fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-10-19T02:00' } })
  fireEvent.change(screen.getByLabelText('试算目的'), { target: { value: '正常IAM错误分类验收' } })
  fireEvent.click(screen.getByRole('button', { name: '开始试算' }))
  if (unknown) {
    expect(await screen.findByRole('dialog')).toBeVisible()
    expect(screen.getByLabelText('结束时间')).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '用原操作重试' }))
  } else {
    expect(await screen.findByRole('alert')).toHaveTextContent('本次服务反馈')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByLabelText('结束时间')).toBeEnabled()
    fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-10-19T02:01' } })
    fireEvent.click(screen.getByRole('button', { name: '开始试算' }))
  }
  await screen.findByText('样本不足')
  expect(bodies).toHaveLength(2)
  if (unknown) expect(bodies[1]).toEqual(bodies[0])
  else {
    expect(bodies[1].client_command_id).not.toBe(bodies[0].client_command_id)
    expect(bodies[1].end_at).not.toBe(bodies[0].end_at)
  }
})

it('未来试算发送前给出可纠正的时间原因，不生成未知请求', async () => {
  const wall = (ms: number) => { const d = new Date(ms); return new Date(ms - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16) }
  mount(); fireEvent.click(screen.getByRole('button', { name: '方案试算' }))
  await screen.findByRole('option', { name: '已核对溶氧规则 · 第1版' })
  fireEvent.change(screen.getByLabelText('规则草稿'), { target: { value: 'rule-a' } })
  fireEvent.click(screen.getByLabelText('34号塘'))
  fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: wall(Date.now() - 3600000) } })
  fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: wall(Date.now() + 3600000) } })
  fireEvent.change(screen.getByLabelText('试算目的'), { target: { value: '未来时间不得回放' } })
  fireEvent.click(screen.getByRole('button', { name: '开始试算' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('历史试算结束时间不能晚于当前时间。')
  expect(screen.getByLabelText('结束时间')).toBeEnabled()
  expect(request.mock.calls.some(call => call[1] === 'POST')).toBe(false)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('总览实测与预测同时标出塘口和指标，已有指标的类型标题不重复',async()=>{
 const measured={alert_id:'measured-label',unit_id:'pond-a',station_id:'station-a',base_name:'东海基地',pond_code:'34',pond_name:'34号塘',alert_type:'LOW',type_label:'数值偏低',metric_label:'溶氧',title:'冻结原事件标题',severity:'WARNING',status:'ACTIVE',source_type:'DEVICE',test_only:false,value:'3.7',unit:'mg/L',threshold_text:'低于5',triggered_at:'2026-10-22T00:00:00Z'}
 const already={...measured,alert_id:'already-label',type_label:'溶氧数值偏低'}
 const forecast={...measured,alert_id:'forecast-label',alert_type:'FORECAST',type_label:'未来偏高',metric_label:'水温',source_type:'WEATHER_FORECAST',threshold_text:'高于32'}
 const rows=[measured,already,forecast],before=JSON.stringify(rows)
 request.mockResolvedValue({summary:{abnormal_units:1,forecast_risk_units:1},units:[unit],rules:[],active_alerts:rows,evaluated_at:null})
 mount(['iot.alerts.read'])
 const heading=await screen.findByRole('heading',{name:'溶氧 · 数值偏低'})
 expect(heading.closest('li')).toHaveTextContent('34号塘');expect(heading.closest('li')).toHaveTextContent('3.7 mg/L 低于5')
 expect(screen.getByRole('heading',{name:'溶氧数值偏低'})).toBeVisible();expect(screen.queryByText('溶氧 · 溶氧数值偏低')).not.toBeInTheDocument()
 expect(screen.getByText('水温 · 未来偏高 高于32').closest('li')).toHaveTextContent('34号塘')
 expect(JSON.stringify(rows)).toBe(before);expect(request.mock.calls.every(([,method])=>!method||method==='GET')).toBe(true)
})
