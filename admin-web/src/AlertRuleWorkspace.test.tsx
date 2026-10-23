import type { MockInstance } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AlertRuleWorkspace from './AlertRuleWorkspace'
import { FarmClient, FarmRequestError } from './api/farm'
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
    if (path.includes('/weather-sources')) return { station_id: 'station-a', station_name: '东海基地', version: 0, state: 'CONFIGURATION_REQUIRED', observed: { state: 'NOT_CONFIGURED', point_ids: [] }, forecast: { state: 'NOT_CONFIGURED', provider: null }, permissions: { can_configure: false }, point_options: [], issues: [{ message: '气象来源尚未配置' }] }
    if (path.includes('/weather-forecast')) return { station_id: 'station-a', state: 'CONFIGURATION_REQUIRED', horizon_hours: 24, items: [], issued_at: null, valid_from: null, issues: [{ message: '天气预报来源尚未配置' }] }
    if (path.endsWith('/alert-simulations') && method === 'GET') return { items: [] }
    if (path.endsWith('/alert-simulations') && method === 'POST') return { simulation_id: 'sim-a', ...body, created_at: '2026-10-20T00:00:00Z', report: { test_only: true, formal_events_written: 0, outbox_written: 0, warnings: [], units: [{ unit_id: 'pond-a', sample_count: 0, result: { truth: 'UNKNOWN', missing: ['样本不足'] } }] } }
    if (path.includes('/alert-plan')) return { unit_id: 'pond-a', legacy: { rules: [], metric_options: metrics }, rules: [], issues: [], dependencies: [] }
    return { items: [] }
  })
})
function mount(granted = permissions, selectedCompany = company) { return render(<AlertRuleWorkspace key={selectedCompany} client={client} company={selectedCompany} stations={[station]} units={[unit]} species={[]} permissions={granted} local={false} onDevices={vi.fn()} />) }
async function newDraft() {
  fireEvent.click(screen.getByRole('button', { name: '规则库' })); fireEvent.click(await screen.findByRole('button', { name: '新建规则' })); await act(async () => { await Promise.resolve() })
  fireEvent.change(screen.getByLabelText('规则名称'), { target: { value: '试验规则' } }); fireEvent.click(screen.getByLabelText('34号塘')); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '核对试用' } })
}
it('总览分开配置、可判断和真实异常，缺口及无权限数量不补零', async () => {
  mount(); expect(await screen.findByText('底层测点未确认')).toBeVisible(); expect(screen.queryByText('有预测风险塘数')).not.toBeInTheDocument(); expect(screen.getByRole('columnheader', { name: '可判断塘数／适用塘数' })).toBeVisible(); expect(screen.getByText('0／1')).toBeVisible(); expect(screen.getByText('时间未提供', { exact: false })).toBeVisible(); expect(screen.getByText('当前范围暂无实际异常记录。')).toBeVisible()
})
it('仅编辑规则权限进入规则库，不把它当成预警读取权限', async () => {
  mount(['iot.alert_rules.edit']); expect(await screen.findByRole('heading', { name: '规则库' })).toBeVisible(); expect(screen.queryByRole('button', { name: '预警记录' })).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '总览' })).not.toBeInTheDocument()
})
it('空条件草稿摘要标为待完善，全部与任一空组都不显示可执行语义', async () => {
  stored = [{ ...rule, title: '手机验收·待完善规则', draft_definition: { ...definition, condition: { op: 'all', conditions: [] } } }]
  mount(['iot.alert_rules.edit']); expect(await screen.findByText('待完善条件')).toBeVisible(); expect(screen.queryByText('全部满足（）')).not.toBeInTheDocument(); expect(conditionPreview({ op: 'any', conditions: [] }, metrics)).toBe('待完善条件'); expect(conditionPreview({ op: 'all', conditions: [definition.condition, { op: 'any' }] }, metrics)).toContain('待完善条件')
})
it.each(['iot.alert_baselines.edit', 'iot.alert_baselines.confirm'])('仅有基线动作权限%s时可读取必要配置，不开放预警和气象读取', async permission => {
  mount([permission]); expect(await screen.findByRole('heading', { name: '人工基线' })).toBeVisible(); await screen.findByText('当前没有可见基线。规则引用确认后的固定版本。'); expect(Boolean(screen.queryByRole('button', { name: '新增基线候选' }))).toBe(permission.endsWith('.edit')); expect(screen.queryByRole('button', { name: '气象与预报' })).not.toBeInTheDocument(); expect(request.mock.calls.map(call => String(call[0]).split('/').at(-1))).toEqual(['alert-baselines'])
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
  mount(); fireEvent.click(screen.getByRole('button', { name: '气象与预报' })); fireEvent.change(screen.getByLabelText('气象基地'), { target: { value: 'station-a' } }); fireEvent.click(screen.getByRole('button', { name: '未来24小时' })); expect(await screen.findByText('未来24小时预报尚未配置。')).toBeVisible(); expect(screen.queryByRole('button', { name: '未来48小时' })).not.toBeInTheDocument(); expect(request.mock.calls.some(call => String(call[0]).endsWith('horizon_hours=24'))).toBe(true)
})
it('试算提交当前历史假设并明确缺数，不写正式事件', async () => {
  mount(); fireEvent.click(screen.getByRole('button', { name: '方案试算' })); await screen.findByRole('option', { name: '已核对溶氧规则 · 第1版' }); fireEvent.change(screen.getByLabelText('规则草稿'), { target: { value: 'rule-a' } }); fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-10-19T01:00' } }); fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-10-19T02:00' } }); fireEvent.click(screen.getByLabelText('34号塘')); fireEvent.change(screen.getByLabelText('试算目的'), { target: { value: '检查数据覆盖' } }); fireEvent.click(screen.getByRole('button', { name: '开始试算' })); expect(await screen.findByText('样本不足')).toBeVisible(); expect(screen.getByText('无法判断')).toBeVisible(); expect(request.mock.calls.find(call => call[1] === 'POST')?.[2]).toMatchObject({ mode: 'CURRENT_HYPOTHESIS', unit_ids: ['pond-a'] })
})
it('撤权后清空规则和表单，不继续展示旧公司资料', async () => {
  mount(); await newDraft(); act(() => window.dispatchEvent(new Event('huahai-permissions-changed'))); expect(screen.getByRole('alert')).toHaveTextContent('访问权限已变化'); expect(screen.queryByLabelText('规则名称')).not.toBeInTheDocument(); expect(screen.queryByText('试验规则')).not.toBeInTheDocument()
})
it('有权查看历史异常原因时按需读取冻结证据，关闭归还焦点', async () => {
  request.mockImplementation(async path => path.endsWith('/alert-overview') ? { summary: { abnormal_units: 1 }, units: [unit], rules: [], evaluated_at: null, active_alerts: [{ alert_id: 'event-a', unit_id: 'pond-a', severity: 'WARNING', type_label: '低氧', test_only: false, base_name: '东海基地', pond_name: '34号塘', value: '3', unit: 'mg/L' }] } : { alert_id: 'event-a', title: '低氧', unit_id: 'pond-a', read_only: true, summary: { current_value: '3', unit: 'mg/L' }, condition_result: { truth: 'UNKNOWN', missing: ['读数来源待核对'] }, evidence: {} })
  mount(); const open = await screen.findByRole('button', { name: '查看原因' }); open.focus(); fireEvent.click(open); expect(await screen.findByText('读数来源待核对')).toBeVisible(); fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '返回预警' })); await waitFor(() => expect(open).toHaveFocus())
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
  mount(); fireEvent.click(await screen.findByRole('button', { name: '查看原因' })); expect(await screen.findByText(/任一满足（塘水实测 溶氧 最新值 低于 4 mg\/L）/)).toBeVisible(); fireEvent.click(screen.getByText('当时采集与来源依据')); expect(screen.getByText('预测有效时间')).toBeVisible(); expect(screen.getAllByText('预报发布时间').length).toBeGreaterThan(0)
})
it('统计下钻保留基地和塘，只有预警读取权也能切预测记录', async () => {
  const measured = { alert_id: 'measured-a', unit_id: 'pond-a', station_id: 'station-a', base_name: '东海基地', pond_code: '34', pond_name: '34号塘', alert_type: 'RULE', type_label: '实测低氧', severity: 'WARNING', status: 'ACTIVE', source_type: 'DEVICE', test_only: false, triggered_at: '2026-10-22T00:00:00Z' }
  const predicted = { ...measured, alert_id: 'forecast-a', alert_type: 'FORECAST', type_label: '未来温度风险', source_type: 'WEATHER_FORECAST' }
  request.mockImplementation(async path => path.includes('/alert-overview') ? { summary: { abnormal_units: 1, forecast_risk_units: 1 }, units: [unit], rules: [], active_alerts: [measured, predicted], evaluated_at: null } : { items: [measured, predicted], has_more: false, health: { evaluation_state: 'RUNNING', last_evaluated_at: null, monitored_units: 1, units_without_sensors: 0, stale_units: 0, rule_count: 1 } })
  mount(['iot.alerts.read']); await screen.findByText('实测低氧'); fireEvent.change(screen.getByLabelText('基地'), { target: { value: 'station-a' } }); fireEvent.change(screen.getByLabelText('塘口'), { target: { value: 'pond-a' } }); fireEvent.click(await screen.findByRole('button', { name: /正在异常塘数/ })); expect(await screen.findByLabelText('预警塘口')).toHaveValue('pond-a'); expect(screen.getByLabelText('预警基地')).toHaveValue('station-a'); expect(await screen.findByText('实测低氧')).toBeVisible(); expect(screen.queryByText('未来温度风险')).not.toBeInTheDocument(); fireEvent.click(screen.getByRole('button', { name: '预测风险' })); expect(await screen.findByText('未来温度风险')).toBeVisible(); expect(screen.queryByText('实测低氧')).not.toBeInTheDocument(); expect(request.mock.calls.some(call => String(call[0]).includes('station_id=station-a') && String(call[0]).includes('unit_id=pond-a'))).toBe(true)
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
