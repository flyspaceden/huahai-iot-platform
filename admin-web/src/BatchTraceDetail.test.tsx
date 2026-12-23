import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import BatchTraceDetail from './BatchTraceDetail'
import FarmWorkspace from './FarmWorkspace'
import simulatedResponse from './test/fixtures/batch-trace-simulated.json'
import { openCompany } from './test/farmCompany'

const names = new Map([['pond-a', '甲塘'], ['pond-b', '乙塘'], ['fish', '鲈鱼']])
const fixture = () => ({
  batch: { batch_id: 'batch-uuid', batch_code: '秋季鲈鱼第一批', species_id: 'fish', status: 'ACTIVE', start_date: '2026-10-01', end_date: null, lifecycle_issue_state: 'NONE', lineage_version: 3, template_version: 1 },
  cycles: [
    { cycle_id: 'cycle-a-uuid', unit_id: 'pond-a', station_id: 'base', state: 'OPEN', opened_at: '2026-10-01T00:00:00Z', closed_at: null, close_record_id: null, date_issue_codes: [] as string[] },
    { cycle_id: 'cycle-b-uuid', unit_id: 'pond-b', station_id: 'base', state: 'OPEN', opened_at: '2026-10-05T00:00:00Z', closed_at: null, close_record_id: null, date_issue_codes: [] as string[] },
  ],
  intakes: [{ intake_id: 'intake-uuid', intake_kind: 'STOCK', arrival_at: '2026-10-01T00:00:00Z', station_id: 'base', supplier_name: '本地苗场', source_reference: '进苗凭据001' }],
  edges: [{ edge_id: 'edge-uuid', from_cycle_id: 'cycle-a-uuid', to_cycle_id: 'cycle-b-uuid', occurred_at: '2026-10-05T00:00:00Z', station_id: 'base' }],
  lifecycle_events: [] as Record<string, unknown>[],
  source_contexts: [
    { cycle_id: 'cycle-a-uuid', basis: 'DIRECT', interpretation_version: 2, valid_from: '2026-10-01T00:00:00Z', valid_until: '2026-10-02T00:00:00Z' },
    { cycle_id: 'cycle-b-uuid', basis: 'TRANSFER_CONTEXT', interpretation_version: 3, valid_from: '2026-10-02T00:00:00Z', valid_until: null },
  ],
  source_precision: 'UNIT_CYCLE_ONLY',
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); sessionStorage.clear(); window.history.replaceState(null, '', '/') })

it('国内时间去掉时区后缀并保留秒，日期不补时间、未知时区明确回退且不猜缺失偏移', () => {
  const value = { ...fixture(), batch: { ...fixture().batch, station_id: 'base' } }
  value.cycles[0].opened_at = '2026-09-30T16:00:07.123Z'
  value.cycles[1].opened_at = '2026-10-05T00:00:59'
  value.intakes[0].arrival_at = '2026-10-01T08:12:43+08:00'
  value.edges[0].occurred_at = '2026-10-05T00:00:59Z'
  const { container, rerender } = render(<BatchTraceDetail value={value} names={names} timezones={{ base: 'Asia/Shanghai' }} />)
  const cycles = within(screen.getByRole('region', { name: '各塘轮次' }))
  expect(cycles.getByText('2026-10-01 00:00:07')).toBeVisible()
  expect(cycles.getByText('时间待核对')).toBeVisible()
  expect(within(screen.getByRole('region', { name: '放养来源与供应商' })).getByText('2026-10-01 08:12:43')).toBeVisible()
  expect(within(screen.getByRole('region', { name: '转塘关系' })).getByText('2026-10-05 08:00:59')).toBeVisible()
  expect(within(screen.getByRole('region', { name: '批次概况' })).getByText('2026-10-01')).toBeVisible()
  expect(container.textContent).not.toContain('北京时间')
  const fallbackZones: Record<string, string>[] = [{ base: 'UNKNOWN' }, {}]
  for (const timezones of fallbackZones) {
    rerender(<BatchTraceDetail value={value} names={names} timezones={timezones} />)
    expect(cycles.getByText('2026-09-30 16:00 协调世界时')).toBeVisible()
    expect(cycles.getByText('时间待核对')).toBeVisible()
  }
  const download = screen.getByRole('link', { name: '下载原始资料' })
  expect(JSON.parse(decodeURIComponent(download.getAttribute('href')!.split(',').slice(1).join(',')))).toEqual(value)
})

it('正式流程模拟响应：两塘正常养殖、一次转塘、五条来源版本，完整编号默认折叠', () => {
  const value = simulatedResponse.data
  const catalog = new Map([[value.cycles[0].unit_id, '已授权甲塘'], [value.cycles[1].unit_id, '已授权乙塘']])
  render(<BatchTraceDetail value={value} names={catalog} timezones={{ [value.batch.station_id]: 'Asia/Shanghai' }} />)
  expect(screen.getByRole('heading', { name: '罗非鱼批次' })).toBeVisible()
  expect(screen.getByText(value.batch.batch_code)).not.toBeVisible()
  expect(screen.getAllByText('养殖中').filter(element => !element.closest('details'))).toHaveLength(3)
  expect(screen.queryByText('状态待核对')).not.toBeInTheDocument()
  const routes = screen.getByRole('region', { name: '转塘关系' })
  expect(within(routes).getByText(/已授权甲塘.*11:54/)).toBeVisible()
  expect(within(routes).getByText(/已授权乙塘.*12:09/)).toBeVisible()
  expect(screen.getByText('来源关联历史（5 条）')).not.toBeVisible()
  expect(within(screen.getByRole('region', { name: '放养来源与供应商' })).getByText('功能验收模拟供应商')).toBeVisible()
  for (const node of document.querySelectorAll('.batch-trace dt, .batch-trace summary')) expect(node.textContent).not.toMatch(/[a-z_]/i)
  expect(screen.queryByText('记录数量')).not.toBeInTheDocument()
})

it('主视图显示批次、供应商和塘间流转，不展开内部编号，也不编造来源存量', () => {
  render(<BatchTraceDetail value={fixture()} names={names} timezones={{ base: 'Asia/Shanghai' }} />)
  expect(screen.getByRole('heading', { name: '秋季鲈鱼第一批' })).toBeVisible()
  expect(within(screen.getByRole('region', { name: '批次概况' })).getByText('鲈鱼')).toBeVisible()
  expect(screen.getAllByText('养殖中').filter(element => element.closest('details') === null)).toHaveLength(3)
  expect(screen.queryByText('状态待核对')).not.toBeInTheDocument()
  expect(within(screen.getByRole('region', { name: '放养来源与供应商' })).getByText('本地苗场')).toBeVisible()
  const route = screen.getByRole('region', { name: '转塘关系' })
  expect(within(route).getByText(/甲塘.*2026-10-01 08:00/)).toBeVisible()
  expect(within(route).getByText(/乙塘.*2026-10-05 08:00/)).toBeVisible()
  expect(screen.getByText('批次编号')).not.toBeVisible()
  expect(screen.getByText('batch-uuid')).not.toBeVisible()
  expect(screen.queryByText('记录数量')).not.toBeInTheDocument()
  expect(screen.getByText(/混养后的存量、死亡与捕捞未分摊/)).toBeVisible()
  for (const raw of ['NONE', 'DIRECT', 'TRANSFER_CONTEXT', 'UNIT_CYCLE_ONLY', 'OPEN', 'template_version', 'created_from_record_id']) expect(screen.queryByText(raw, { exact: true })).not.toBeInTheDocument()
})

it('保留作废轮次、日期矛盾及当前结束依据冲突，不伪装成养殖中', () => {
  const value = fixture()
  value.batch.lifecycle_issue_state = 'CLOSURE_CONFLICT'
  value.cycles[0].state = 'VOIDED'
  value.cycles[1].state = 'CONFLICT'
  value.cycles[1].date_issue_codes = ['EVENT_BEFORE_CYCLE_START']
  render(<BatchTraceDetail value={value} names={names} />)
  const cycleSection = screen.getByRole('region', { name: '各塘轮次' })
  expect(within(cycleSection).getByText('已作废')).toBeVisible()
  expect(within(cycleSection).getByText('结束依据冲突')).toBeVisible()
  expect(within(cycleSection).getByText('开始前仍有作业')).toBeVisible()
  expect(screen.getByText(/有 2 个轮次存在冲突/)).toBeVisible()
})

it('缺少授权名称或关联轮次时明确缺失，不把编号或另一塘冒充名称', () => {
  const value = fixture()
  value.edges[0].to_cycle_id = 'missing-cycle'
  render(<BatchTraceDetail value={value} names={new Map([['pond-a', 'pond-a']])} />)
  expect(within(screen.getByRole('region', { name: '各塘轮次' })).getAllByText('塘名称未取得')).toHaveLength(2)
  expect(within(screen.getByRole('region', { name: '转塘关系' })).getByText('轮次资料未取得')).toBeVisible()
  expect(screen.getByText('missing-cycle')).not.toBeVisible()
})

it('未知状态与不完整响应显式待核对，不抛错或输出对象原码', () => {
  const value = fixture()
  value.cycles[0].state = 'NEW_STATE'
  render(<BatchTraceDetail value={{ ...value, intakes: null, edges: [null] }} names={names} />)
  expect(screen.getByText('批次资料未完整读取，请关闭后重新打开。')).toBeVisible()
  expect(within(screen.getByRole('region', { name: '各塘轮次' })).getByText('状态待核对')).toBeVisible()
  expect(screen.queryByText('NEW_STATE')).not.toBeInTheDocument()
})

it('来源版本、原始编号和完整资料按需保留，解释版本结束不冒充离塘', () => {
  const value = fixture()
  render(<BatchTraceDetail value={value} names={names} />)
  fireEvent.click(screen.getByText('来源版本与内部关联资料'))
  fireEvent.click(screen.getByText('来源关联历史（2 条）'))
  expect(screen.getByText('直接放养')).toBeVisible()
  expect(screen.getByText('转塘带入')).toBeVisible()
  expect(screen.getAllByText('解释版本结束')[0]).toBeVisible()
  expect(screen.getByText(/来源解释版本的结束不代表鱼已离塘/)).toBeVisible()
  const download = screen.getByRole('link', { name: '下载原始资料' })
  expect(JSON.parse(decodeURIComponent(download.getAttribute('href')!.split(',').slice(1).join(',')))).toEqual(value)
})

it('最近状态依据按关联编号读取，历史冲突仍可见，首放原因保留中文', () => {
  const value = fixture()
  value.lifecycle_events = [
    { lifecycle_event_id: 'old', action: 'CLOSURE_CONFLICT', reason_code: 'INITIAL_STOCK_RESTORE_NEW_CYCLE_CONFLICT', occurred_at: '2026-10-02T00:00:00Z', relevant_cycles: [] },
    { lifecycle_event_id: 'latest', action: 'AUTO_REOPEN', reason_code: 'INITIAL_STOCK_SOURCE_RESTORED', occurred_at: '2026-10-03T00:00:00Z', relevant_cycles: [] },
  ]
  render(<BatchTraceDetail value={{ ...value, batch: { ...value.batch, last_lifecycle_event_id: 'latest' } }} names={names} />)
  const section = screen.getByRole('region', { name: '结束与恢复依据' })
  expect(within(section).getByText(/首放已更正回原塘，原轮恢复；/)).toBeVisible()
  fireEvent.click(screen.getByText('结束与恢复历史（2 条，含冲突记录）'))
  expect(within(section).getByText('原轮恢复时已有其他轮次，请核对')).toBeVisible()
})

it('未取得生命周期关联事件时不擅自选择最后一条代替', () => {
  const value = fixture()
  value.lifecycle_events = [{ lifecycle_event_id: 'old', action: 'AUTO_COMPLETE', reason_code: 'ALL_DESTINATIONS_CLOSED' }]
  render(<BatchTraceDetail value={{ ...value, batch: { ...value.batch, last_lifecycle_event_id: 'missing' } }} names={names} />)
  expect(screen.getByText('最近状态变化的依据未取得。')).toBeVisible()
  for (const element of screen.getAllByText('全部去向结束')) expect(element).not.toBeVisible()
})

it('FarmWorkspace 批次入口使用专用详情且只读一次相同追溯响应', async () => {
  const calls: string[] = [], company = '10000000-0000-4000-8000-000000000001'
  const data = (value: unknown) => new Response(JSON.stringify({ data: value }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    calls.push(path)
    if (path.endsWith('/auth/session/bootstrap')) return data({ csrf_token: 'csrf' })
    if (path.split('?')[0].endsWith('/me/companies')) return data({ items: [{ organization_id: company, name: '模拟公司' }], has_more: false, next_cursor: null })
    if (path.endsWith('/auth/company-context')) return data({ access_token: 'scoped' })
    if (path.endsWith('/bootstrap')) return data({ organization: { organization_id: company, name: '模拟公司' }, member: { user_id: 'member', role_code: 'FARMER', permissions: ['production.read'] }, stations: [], groups: [], units: [{ unit_id: 'pond-a', name: '甲塘' }, { unit_id: 'pond-b', name: '乙塘' }], species: [{ species_id: 'fish', name: '鲈鱼' }], warehouses: [], feed_products: [], feed_lots: [], capabilities: {}, business_timezones: {} })
    if (path.endsWith('/overview-settings')) return data({ version: 0, metric_codes: [], metric_options: [] })
    if (path.endsWith('/batches/batch-uuid')) return data(fixture())
    if (path.split('?')[0].endsWith('/batches')) return data({ items: [fixture().batch], has_more: false, next_cursor: null })
    return data({ items: [], has_more: false, next_cursor: null })
  }))
  render(<FarmWorkspace />)
  openCompany(company)
  fireEvent.click(await screen.findByRole('button', { name: '批次与作业' })); fireEvent.click(await screen.findByRole('button', { name: '批次追溯' }))
  const list = await screen.findByRole('region', { name: '批次追溯' })
  fireEvent.click(await within(list).findByRole('button', { name: '查看详情' }))
  expect(await screen.findByRole('region', { name: '批次概况' })).toBeVisible()
  await waitFor(() => expect(calls.filter(path => path.endsWith('/batches/batch-uuid'))).toHaveLength(1))
  expect(calls.some(path => path.endsWith('/trace'))).toBe(false)
  expect(screen.queryByText('版本与历史')).not.toBeInTheDocument()
})
