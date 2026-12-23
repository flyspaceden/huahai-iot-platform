import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import QualityReportDetail from './QualityReportDetail'
import { FarmRequestError, type FarmClient } from './api/farm'
import { reportDetail } from './qualityReportTestFixtures'

function fixture(value = reportDetail(), custom?: (path: string) => unknown) {
  const request = vi.fn().mockImplementation(async (path: string) => {
    const result = custom?.(path); if (result !== undefined) return result
    if (path.includes('/versions?')) return { items: [{ version: 2 }, { version: 1 }], next_cursor: null, has_more: false }
    if (path.endsWith('/versions/1')) return { ...value, version: { ...value.version, version: 1, title: '原正式报告', time_zone: 'America/New_York', date_from: '2026-09-01', date_to: '2026-09-20' } }
    return value
  })
  return { request, client: { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path, mediaUrl: vi.fn().mockResolvedValue('blob:report') } as unknown as FarmClient }
}
it('报告显示已记转塘重量与缺失记录，原报告不增加虚构重量', async () => {
  const detail = reportDetail()
  Object.assign(detail.version!.summary.production, {
    transfer_in_weight_kg: '12.5', transfer_in_missing_weight_lines: 1,
    transfer_out_weight_kg: null, transfer_out_missing_weight_lines: 2,
  })
  const previous = reportDetail()
  previous.version!.version = 1
  previous.version!.title = '原正式报告'
  const h = fixture(detail, path => path.endsWith('/versions/1') ? previous : undefined)
  render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  const transferIn = await screen.findByText('已记转入重量（公斤）')
  expect(transferIn.closest('tr')).toHaveTextContent('12.5（1 条未记录重量）')
  expect(screen.getByText('已记转出重量（公斤）').closest('tr')).toHaveTextContent('未记录（2 条未记录重量）')
  const summary = await screen.findByText('版本历史')
  await act(async () => { const element = summary.closest('details')!; element.open = true; fireEvent(element, new Event('toggle')) })
  fireEvent.click(await screen.findByRole('button', { name: '阅读第 1 版' }))
  await screen.findByRole('heading', { name: '原正式报告' })
  expect(screen.queryByText('已记转入重量（公斤）')).not.toBeInTheDocument()
})
it('报告读者保留条款页码，只有标准读取权限才可打开该版本的物理页', async () => {
  const detail = reportDetail(), assetId = '10000000-0000-4000-8000-000000000001'
  detail.permissions.can_read_standards = false
  detail.version!.summary.lab.results[0].comparisons = [{ standard_id: 'standard', standard_version: 1, standard_number: '合成标准', clause_page: 2, outcome: 'PASS', reason: '人工核对条款', source_evidence_state: 'MANUALLY_VERIFIED', source_attachment: { asset_id: assetId, sha256: 'aa'.repeat(32), byte_size: 100, page_count: 3, content_type: 'application/pdf', index_version: 'STANDARD_PDF_PAGE_INDEX_V1' } }]
  const props = { company: 'A', reportId: 'report', onBack: vi.fn(), onEvidence: vi.fn() }
  const denied = fixture(detail)
  const view = render(<QualityReportDetail client={denied.client} {...props} />)
  expect(await screen.findByText('合成标准 / 第 1 版 / 原文第 2 页')).toBeInTheDocument()
  expect(screen.queryByText('标准原文')).not.toBeInTheDocument()
  const allowed = fixture({ ...detail, permissions: { ...detail.permissions, can_read_standards: true } })
  view.rerender(<QualityReportDetail client={allowed.client} {...props} />)
  for (const title of ['检测结果', '标准对照', '标准原文']) {
    const summary = await screen.findByText(title, { selector: 'summary' })
    if (!summary.closest('details')?.open) fireEvent.click(summary)
  }
  const openOriginal = await screen.findByRole('button', { name: '查看 合成标准 / 第 1 版 / 原文第 2 页' })
  expect(openOriginal).toBeVisible()
  fireEvent.click(openOriginal)
  expect(await screen.findByTitle('合成标准 / 第 1 版 / 原文第 2 页')).toHaveAttribute('src', 'blob:report#page=2')
  expect(allowed.client.mediaUrl).toHaveBeenCalledWith('A', assetId, 'VIEW', expect.any(AbortSignal))
})
it('汇总和综合解读可读，原始记录无权限时只显示引用索引', async () => {
  const detail = reportDetail(); detail.permissions.can_download = false
  const h = fixture(detail), onEvidence = vi.fn()
  render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={onEvidence} />)
  await screen.findByText('本区间已记录投喂，仍有资料待核对。'); expect(screen.getByText('123.4500 公斤')).toBeInTheDocument(); expect(screen.getByText('10月1日投喂记录')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '查看原始依据' })).not.toBeInTheDocument(); expect(screen.getByRole('button', { name: '查看报告 PDF' })).toBeVisible(); expect(screen.queryByRole('button', { name: '下载 PDF' })).not.toBeInTheDocument()
  expect(h.request.mock.calls.every(([path]) => path.includes('/quality-reports/'))).toBe(true)
})
it('只有服务端明确可打开的依据才提供原始入口，点后才读', async () => {
  const detail = reportDetail(); detail.version!.evidence[0] = { ...detail.version!.evidence[0], can_open: true, path: '/records/record' }
  const h = fixture(detail), onEvidence = vi.fn(); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={onEvidence} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看资料依据' }))
  expect(screen.getByText('资料依据', { selector: 'summary' })).toHaveFocus()
  expect(screen.getByText('资料与版本', { selector: 'summary' }).closest('details')).toHaveAttribute('open')
  fireEvent.click(screen.getByRole('button', { name: '查看原始依据' }))
  expect(onEvidence).toHaveBeenCalledWith(detail.version!.evidence[0]); expect(h.request.mock.calls.some(([path]) => path.includes('/records/'))).toBe(false)
})
it('未知存量不写零，未检出不写合格，样本比例不冒充时间覆盖', async () => {
  const h = fixture(); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  await screen.findByText('本区间已记录投喂，仍有资料待核对。'); expect(screen.getByText('缺少适用条款')).toBeInTheDocument(); expect(screen.getByText('未检出')).toBeInTheDocument(); expect(screen.getByText('mg/kg')).toBeInTheDocument(); expect(screen.getAllByText('未提供').length).toBeGreaterThan(0); expect(screen.queryByText(/80%|合格率/)).not.toBeInTheDocument()
})
it('旧版阅读保留原时区日期和文件，不使用当前报告日期替换', async () => {
  const h = fixture(); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  const summary = await screen.findByText('版本历史'); await act(async () => { const element = summary.closest('details')!; element.open = true; fireEvent(element, new Event('toggle')) })
  fireEvent.click(await screen.findByRole('button', { name: '阅读第 1 版' })); await screen.findByRole('heading', { name: '原正式报告' })
  expect(screen.getByText('2026-09-01 至 2026-09-20 · 纽约时间')).toBeVisible(); expect(screen.getByText('已有新版')).toBeVisible(); expect(h.request).toHaveBeenCalledWith('/organizations/A/quality-reports/report/versions/1', 'GET', undefined, expect.any(AbortSignal))
})
it('综合解读失败仍展示确定性统计，不能说模型解读已完成', async () => {
  const detail = reportDetail(); detail.version!.narrative = { ...detail.version!.narrative, state: 'REJECTED', items: [], reason: '综合解读未通过事实核对，采用统计报告。' }
  const h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  await screen.findByText('综合解读未通过事实核对，采用统计报告。'); expect(screen.getByText('123.4500 公斤')).toBeInTheDocument(); expect(screen.queryByLabelText('综合解读')).not.toBeInTheDocument()
})
it('报告撤权读取失败不保留旧汇总或PDF入口', async () => {
  let denied = false
  const h = fixture(reportDetail(), () => { if (denied) throw new FarmRequestError('SCOPE_FORBIDDEN', '权限已撤销', 403) })
  render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />); await screen.findByText('本区间已记录投喂，仍有资料待核对。'); denied = true; fireEvent.click(screen.getByRole('button', { name: '刷新报告' }))
  await screen.findByRole('alert'); await waitFor(() => expect(screen.queryByText('123.4500 公斤')).not.toBeInTheDocument()); expect(screen.queryByRole('button', { name: '查看报告 PDF' })).not.toBeInTheDocument()
})
it('有新资料但更新失败时明确显示失败，保留原正式版可读', async () => {
  const detail = reportDetail(); detail.report.update_state = 'FAILED'; detail.report.update_error = '文件渲染失败，请稍后重试。'
  const h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  expect(await screen.findByText(/有新资料，更新失败，原出具版本保留。/)).toHaveTextContent('文件渲染失败'); expect(screen.getByText('系统正式版')).toBeVisible(); expect(screen.getByRole('button', { name: '查看报告 PDF' })).toBeEnabled()
})
it('同指标多探头分别显示极值和位置，日夜分组来自服务端且不编时间覆盖', async () => {
  const detail = reportDetail()
  const common = { unit_id: 'pond', point_id: 'point', gateway_id: 'box', channel_id: 'channel', metric_code: 41206, label: '溶氧', unit: 'mg/L', position_version: 1, sample_count: 5, valid_count: 4, excluded_count: 1, minimum: '1.20', maximum: '5.70', mean: '3.10', range: '4.50', first_at: null, last_at: null, max_gap_seconds: null, coverage_seconds: null, coverage_state: 'UNKNOWN' as const, daily: [{ date: '2026-10-01', sample_count: 4, minimum: '1.20', maximum: '5.70', mean: '3.10', range: '4.50', periods: [{ name: '夜间', sample_count: 2, minimum: '1.20', maximum: '2.30', mean: '1.75' }] }] }
  detail.version!.summary.monitoring.channels = [{ ...common, key: 'surface' }, { ...common, key: 'bottom', position_version: 2, minimum: '0.90' }]
  const before = JSON.stringify(detail)
  const h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  await screen.findByText('本区间已记录投喂，仍有资料待核对。'); expect(screen.getByText('1.20 mg/L')).toBeInTheDocument(); expect(screen.getByText('0.90 mg/L')).toBeInTheDocument(); expect(screen.getAllByText('2026-10-01 · 夜间')).toHaveLength(2)
  expect(screen.getByText('溶氧 · 4 条有效采样 · 位置第 1 版')).toBeInTheDocument(); expect(screen.getByText('溶氧 · 4 条有效采样 · 位置第 2 版')).toBeInTheDocument(); expect(screen.queryByText(/覆盖率|80%/)).not.toBeInTheDocument(); expect(JSON.stringify(detail)).toBe(before)
})
it('水体及产品全部适用条款逐项展示，首条符合不掩盖后续不符合', async () => {
  const detail = reportDetail(), pass = { standard_id: 'first', standard_version: 1, standard_number: '已核标准甲', clause_page: 3, outcome: 'PASS' as const, reason: '第一条符合。' }, fail = { standard_id: 'second', standard_version: 2, standard_number: '已核标准乙', clause_page: 5, outcome: 'FAIL' as const, reason: '第二条不符合。' }
  detail.version!.summary.monitoring.standard_comparisons = [{ ...fail, channel_key: '探头位置段乙', metric_code: 41206, label: '溶氧', unit: 'mg/L' }]
  detail.version!.summary.lab.results[0] = { ...detail.version!.summary.lab.results[0], outcome: 'FAIL', reason: '其中一条适用标准不符合。', comparisons: [pass, fail] }
  const h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  await screen.findByText('本区间已记录投喂，仍有资料待核对。'); expect(screen.getByText('水体标准逐项对照')).toBeInTheDocument(); expect(screen.getByText('产品全部适用条款')).toBeInTheDocument(); expect(screen.getByText('探头位置段乙')).toBeInTheDocument(); expect(screen.getByText('已核标准甲 / 第 1 版 / 原文第 3 页')).toBeInTheDocument(); expect(screen.getAllByText('已核标准乙 / 第 2 版 / 原文第 5 页')).toHaveLength(2); expect(screen.getAllByText('第二条不符合。')).toHaveLength(2)
})
it('天气只显示已存预报背景，预警用冻结位置及触发恢复，不虚构连续超限时长', async () => {
  const detail = reportDetail(); detail.version!.summary.weather = { state: 'SAVED_FORECAST', station_count: 1, forecast_batches: 2, forecast_points: 24, invalid_fields: 1, temperature_min_c: null, temperature_max_c: '31.20', basis: '已保存预报数值范围，不代表实际发生天气', observed_state: 'NOT_AGGREGATED', issues: [{ code: 'MISSING', message: '部分预报字段缺失。' }] }; detail.version!.summary.alerts = { count: 1, items: [{ event_id: 'event', unit_id: 'pond', base_name: '发生时基地', unit_name: '发生时9号塘', title: '溶氧过低', alert_type: 'LOW_OXYGEN', severity: 'CRITICAL', status: 'ACTIVE', triggered_at: '2026-10-10T00:00:00Z', recovered_at: null, rule_version: 3, duration_state: 'UNPROVEN', duration_seconds: 777 }] }
  const h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />); await screen.findByText('本区间已记录投喂，仍有资料待核对。'); expect(screen.getByText('31.20 ℃')).toBeInTheDocument(); expect(screen.getByText('已保存预报数值范围，不代表实际发生天气')).toBeInTheDocument(); expect(screen.getByText('气象站实测尚未合并到本报告。')).toBeInTheDocument(); expect(screen.getByText('部分预报字段缺失。')).toBeInTheDocument(); expect(screen.getByText('发生时基地 / 发生时9号塘')).toBeInTheDocument(); expect(screen.getByText('溶氧过低')).toBeInTheDocument(); expect(screen.getByText('未记录恢复')).toBeInTheDocument(); expect(screen.getByText('持续依据未确认')).toBeInTheDocument(); expect(screen.queryByText('777 秒')).not.toBeInTheDocument(); expect(h.request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
})
it('领退料只示期间流水，阶段基线只示资料状态，混养不伪称批次精确分摊', async () => {
  const detail = reportDetail(); detail.version!.summary.production.statistics_scope = 'POND_CONTEXT_NOT_BATCH_ALLOCATION'; detail.version!.summary.inventory = { company_direct_issue_kg: '100.000', base_direct_issue_kg: '50.50', allocated_kg: '30.0', returned_kg: '10.0', current_unused_kg: null, basis: '期间流水，不作为库存余额。' }; detail.version!.summary.context = { stages: { state: 'HAS_REFERENCES', changes: 4, date_only_changes: 1, later_recorded_changes: 2, unknown_standard_changes: 1, basis: '保留实际日期精度，不把仅日期补成零点。' }, baselines: { versions: 3, reconfirm_required: 1, unknown: 1, reference_only: 1, basis: '引用已保存版本，不重新产生历史预警。' } }
  const h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />); await screen.findByText('本区间已记录投喂，仍有资料待核对。'); expect(screen.getByText('以下为来源所经塘口的共同养殖资料，未分摊到本批次。')).toBeInTheDocument(); expect(screen.getByText('期间流水，不作为库存余额。')).toBeInTheDocument(); expect(screen.getByText('100.000')).toBeInTheDocument(); expect(screen.getByText('50.50')).toBeInTheDocument(); expect(screen.getByText('期末未用量').closest('tr')).toHaveTextContent('本报告未汇集'); expect(screen.getByText('需要重新确认').closest('tr')).toHaveTextContent('1'); expect(screen.getByText('引用已保存版本，不重新产生历史预警。')).toBeInTheDocument(); expect(h.request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
})

it('阅读首屏先给缺采样与样本不符项，方法限制独立并只保留四个主区', async () => {
  const detail = reportDetail(); detail.version!.test_only = true; detail.version!.summary.monitoring.valid_samples = 0
  detail.version!.summary.limitations = [{ code: 'COMPARISON_NOT_IMPLEMENTED', message: '本版未作上期对比。', evidence_ids: [] }]
  detail.version!.summary.lab.failed_sample_results = 1
  detail.version!.summary.lab.results[0] = { ...detail.version!.summary.lab.results[0], outcome: 'INSUFFICIENT', reason: '塘级样本不能代表整批。', sample_outcome: 'FAIL', sample_reason: '样本项目超过已核上限。', subject_scope: 'POND_CONTEXT_SAMPLE', scope_note: '仅代表送检样本，不代表整批。' }
  const h = fixture(detail); const { container } = render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  expect(await screen.findByText('合成测试资料')).toBeVisible(); expect(screen.getByText('本报告未汇集有效采样，暂不能判断水质状况。')).toBeVisible(); expect(screen.getByText('检测样本中有 1 项不符合适用条款。')).toBeVisible()
  expect([...container.querySelectorAll('.quality-main-group > summary')].map(item => item.textContent)).toEqual(['监测与预警', '生产与饲料', '检测结果', '资料与版本'])
  const issues = screen.getAllByText('资料缺项与待核')[0].closest('div')!; expect(issues).toHaveTextContent('1 项')
  expect(screen.getByText('本版未作上期对比。').closest('details')?.firstElementChild).toHaveTextContent('报告方法')
  expect(screen.getByText('综合解读').closest('details')).not.toHaveAttribute('open'); expect(screen.queryByText('养殖记录')).not.toBeInTheDocument()
  expect(screen.getByText('样本项目超过已核上限。')).toBeInTheDocument(); expect(screen.getByText('仅代表送检样本，不代表整批。')).toBeInTheDocument()
  expect(h.request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
})
it('样本日期精度与机构范围按快照显示，NO_DATA引用不补时刻或推断整批', async () => {
  const detail = reportDetail(); detail.version!.summary.lab.documents = [{ document_id: 'lab', document_version: 2, title: '机构报告甲', institution: '机构甲', report_number: '机构-19', sample_number: '样本-1', sample_matrix: '鱼肉', species_name: '已检测鱼种', sampled_at: null, sample_date: '2026-10-09', sampling_day_local: '2026-10-09', sampling_timezone: 'Asia/Shanghai', date_precision: 'DATE_ONLY', unit_id: 'pond', batch_id: null, subject_scope: 'POND_CONTEXT_SAMPLE', scope_note: '仅代表送检样本，不代表整批。' }]
  detail.version!.narrative = { ...detail.version!.narrative, state: 'NO_DATA', items: [], reason: '缺少核心数据，未调用模型。', evidence: [{ id: 'count', label: '已记录照片数', value: 3, unit: '张' }] }
  const before = JSON.stringify(detail), h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  await screen.findByText('机构报告甲 · 第 2 版'); expect(screen.getByText('2026-10-09')).toBeInTheDocument(); expect(screen.queryByText(/2026-10-09.*00:00/)).not.toBeInTheDocument(); expect(screen.getByText('仅代表送检样本，不代表整批。')).toBeInTheDocument()
  expect(screen.getByText('缺少核心数据，未调用模型。')).toBeInTheDocument(); expect(within(screen.getByText('已记录照片数').closest('div')!).getByText('3 张')).toBeInTheDocument(); expect(JSON.stringify(detail)).toBe(before)
})

it('当日报告首屏统计截至冻结time_to，不把较晚资料截止当养殖区间末界', async () => {
  const detail = reportDetail(); detail.version!.date_from = detail.version!.date_to = '2026-10-29'; detail.version!.time_to = '2026-10-29T06:17:14.123456Z'; detail.version!.data_cutoff_at = '2026-10-30T06:17:14.654321Z'
  const before = JSON.stringify(detail), h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  const boundary = await screen.findByText(/记录统计至：/); expect(boundary).toBeVisible(); expect(boundary).toHaveTextContent('2026年10月29日 14:17 · 北京时间'); expect(boundary).not.toHaveTextContent('10月30日'); expect(screen.getByText('2026-10-29T06:17:14.123456Z')).toBeInTheDocument(); expect(JSON.stringify(detail)).toBe(before)
})

it('条款显示冻结记录值与标准界限两侧单位，旧版不套新单位且原文不重复拼接', async () => {
  const detail = reportDetail(), base = { standard_id: 's', standard_version: 1, standard_number: '已核条款', clause_page: 1, outcome: 'INSUFFICIENT' as const, reason: '单位未完整对应', value: '8', unit: 'µg/kg', lower: null, upper: '5', standard_unit: 'mg/kg' }
  detail.version!.summary.lab.results[0] = { ...detail.version!.summary.lab.results[0], raw_result: '8 µg/kg', unit: 'µg/kg', comparisons: [base, { ...base, standard_number: '旧版条款', standard_unit: undefined }] }
  detail.version!.summary.monitoring.standard_comparisons = [{ ...base, standard_number: '水体条款', channel_key: '测点甲', label: '溶氧', metric_code: 41206, value: undefined, minimum: '4.2', maximum: '8.0', unit: 'mg/L', standard_unit: 'mg/L', lower: '5', upper: '8' }]
  const before = JSON.stringify(detail), h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  await screen.findByRole('table', { name: '产品全部适用条款' })
  const lab = screen.getByRole('table', { name: '产品检测结果' }); const rawCells = within(lab).getAllByRole('cell'); expect(rawCells[1]).toHaveTextContent(/^8 µg\/kg$/); expect(rawCells[2]).toHaveTextContent(/^µg\/kg$/)
  const row = screen.getByText('已核条款 / 第 1 版 / 原文第 1 页').closest('tr')!; expect(row).toHaveTextContent('8 µg/kg'); expect(row).toHaveTextContent('不高于 5 mg/kg'); expect(row).toHaveTextContent('资料不足')
  expect(screen.getByText('旧版条款 / 第 1 版 / 原文第 1 页').closest('tr')).toHaveTextContent('条款单位未记录')
  const water = screen.getByRole('table', { name: '水体标准逐项对照' }); expect(water).toHaveTextContent('最低 4.2 mg/L；最高 8.0 mg/L'); expect(water).toHaveTextContent('不低于 5；不高于 8 mg/L')
  expect(JSON.stringify(detail)).toBe(before); expect(h.request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
})
it('环境有效样本不能替代零水质证据；恢复批次仅更正原范围不移动末界', async () => {
  const detail = reportDetail(); detail.report.report_type = 'BATCH'; detail.report.awaiting_batch_completion = true; detail.version!.scope = { batch_status: 'ACTIVE', period_correction_only: true }; detail.version!.summary.monitoring.valid_samples = 0
  detail.version!.summary.weather = { state: 'NO_SAVED_FORECAST', station_count: 1, forecast_batches: 0, forecast_points: 0, invalid_fields: 0, temperature_min_c: null, temperature_max_c: null, basis: '已保存预报数值范围，不代表实际发生天气', observed_state: 'AVAILABLE', issues: [], observed: { scope: 'CONFIGURED_GOVERNED_ENVIRONMENT_METRICS', sample_count: 2, valid_samples: 2, basis: '基地环境实测不代表塘水质或预报', stations: [] } }
  const before = JSON.stringify(detail), h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  await screen.findByText('本报告未汇集有效采样，暂不能判断水质状况。'); expect(screen.getByText('基地环境实测不代表塘水质或预报')).toBeInTheDocument(); expect(screen.getByText(/本版批次状态：养殖中 · 仅更正原统计范围/)).toBeInTheDocument(); expect(screen.getByText(detail.version!.time_to)).toBeInTheDocument(); expect(JSON.stringify(detail)).toBe(before); expect(h.request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
})

it('未核标准依据只标填报页码和录入条款，保留机构原文及人工已核条款', async () => {
  const detail = reportDetail(), incomplete = { standard_id: 'incomplete', standard_version: 1, standard_number: '待核条款', clause_page: 3, value: '8', unit: 'µg/kg', standard_unit: 'µg/kg', upper: '10', outcome: 'INSUFFICIENT' as const, reason: '标准依据不完整', source_evidence_state: 'INCOMPLETE' as const }, verified = { ...incomplete, standard_id: 'verified', standard_number: '人工已核条款', clause_page: 5, outcome: 'PASS' as const, reason: '人工核实依据', source_evidence_state: 'MANUALLY_VERIFIED' as const }
  detail.version!.summary.lab.results[0] = { ...detail.version!.summary.lab.results[0], raw_result: '机构原文：合格', outcome: 'INSUFFICIENT', reason: '标准依据不完整', comparisons: [incomplete, verified] }
  detail.version!.summary.monitoring.standard_comparisons = [{ ...incomplete, channel_key: 'channel', metric_code: 41206, label: '溶氧', unit: 'mg/L' }]
  const before = JSON.stringify(detail), h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  await screen.findByText('本区间已记录投喂，仍有资料待核对。')
  expect(screen.getByRole('table', { name: '录入的对照条款' })).toBeInTheDocument(); expect(screen.queryByRole('table', { name: '产品全部适用条款' })).not.toBeInTheDocument()
  expect(screen.getAllByText('待核条款 / 第 1 版 / 填报页码 3 页')).toHaveLength(2); expect(screen.queryByText('待核条款 / 第 1 版 / 原文第 3 页')).not.toBeInTheDocument(); expect(screen.getByText('人工已核条款 / 第 1 版 / 原文第 5 页')).toBeInTheDocument(); expect(screen.getByText('机构原文：合格')).toBeInTheDocument(); expect(screen.getAllByText('标准依据不完整').length).toBeGreaterThan(0); expect(JSON.stringify(detail)).toBe(before)
})

it('全部人工核实的来源保留原文页码和完整条款标题', async () => {
  const detail = reportDetail(), verified = { standard_id: 'verified', standard_version: 1, standard_number: '人工已核', clause_page: 2, outcome: 'PASS' as const, reason: '人工核实依据', source_evidence_state: 'MANUALLY_VERIFIED' as const }
  detail.version!.summary.lab.results[0] = { ...detail.version!.summary.lab.results[0], comparisons: [verified] }
  const h = fixture(detail); render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  await screen.findByText('本区间已记录投喂，仍有资料待核对。'); expect(screen.getByRole('table', { name: '产品全部适用条款' })).toBeInTheDocument(); expect(screen.getByText('人工已核 / 第 1 版 / 原文第 2 页')).toBeInTheDocument(); expect(screen.queryByRole('table', { name: '录入的对照条款' })).not.toBeInTheDocument()
})

it.each(['PENDING', 'FAILED'] as const)('仍在养的已有正式版显示原统计期更正%s而不要求等再次结批', async state => {
  const detail = reportDetail()
  detail.report = { ...detail.report, report_type: 'BATCH', awaiting_batch_completion: true, pending_update: true, update_state: state, update_error: state === 'FAILED' ? '合成更正失败原因' : '将自动重试' }
  const h = fixture(detail)
  render(<QualityReportDetail client={h.client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  expect(await screen.findByText(/仍在养殖，完整批次报告待再次结批/)).toHaveTextContent(state === 'FAILED' ? '原统计期更正暂未完成，旧版仍可查看' : '原统计期有资料待更新，旧版仍可查看')
  expect(screen.getByText(/仍在养殖，完整批次报告待再次结批/)).toHaveTextContent(detail.report.update_error!)
  expect(screen.getByRole('button', { name: '查看报告 PDF' })).toBeEnabled()
  expect(h.request.mock.calls.every(([, method]) => method === undefined || method === 'GET')).toBe(true)
})

it('历史天气的部分时段及供应商未提供字段按服务端限制展示', async () => {
  const detail = reportDetail()
  detail.version!.summary.weather = { state: 'SAVED_FORECAST', station_count: 1, forecast_batches: 1, forecast_points: 22, invalid_fields: 0, temperature_min_c: '20', temperature_max_c: '20', basis: '已保存预报，不代表实际发生的天气', observed_state: 'NO_CONFIGURED_SOURCE', issues: [
    { code: 'WEATHER_FORECAST_COVERAGE_PARTIAL', message: '1 批已保存预报仅覆盖部分时段或有缺口，不代表完整24／48小时预报' },
    { code: 'WEATHER_FORECAST_PROVIDER_FIELDS_MISSING', message: '部分已保存预报未提供气压、湿度、风速、降水量，未补零或推算' },
  ] }
  render(<QualityReportDetail client={fixture(detail).client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  expect(await screen.findByText(/不代表完整24／48小时预报/)).toBeInTheDocument()
  expect(screen.getByText(/未补零或推算/)).toBeInTheDocument()
  expect(screen.getByText('22')).toBeInTheDocument()
})



it('资料依据和检测结果分页看，按结果能直接筛出不符合的，依据序号翻页后接着数', async () => {
  const value = reportDetail(), result = value.version!.summary.lab.results[0]
  value.version!.evidence = Array.from({ length: 45 }, (_, i) => ({ ...value.version!.evidence[0], id: 'e' + i, label: '依据' + (i + 1) }))
  value.version!.summary.lab.results = Array.from({ length: 23 }, (_, i) => ({ ...result, name: '项目' + (i + 1), outcome: i === 22 ? 'FAIL' as const : 'PASS' as const }))
  const client = { request: vi.fn().mockResolvedValue(value), organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  render(<QualityReportDetail client={client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  expect(await screen.findByText('依据20')).toBeInTheDocument(); expect(screen.queryByText('依据21')).toBeNull()
  fireEvent.click(within(screen.getByRole('navigation', { name: '资料依据翻页', hidden: true })).getByRole('button', { name: '第 2 页', hidden: true }))
  expect(screen.getByText('依据21').closest('li')).toHaveAttribute('value', '21')
  expect(screen.queryByRole('cell', { name: '项目23', hidden: true })).toBeNull()
  fireEvent.click(within(screen.getByRole('radiogroup', { name: '产品检测结果', hidden: true })).getByRole('radio', { name: '不符合 1', hidden: true }))
  expect(screen.getByRole('cell', { name: '项目23', hidden: true })).toBeInTheDocument(); expect(screen.queryByRole('cell', { name: '项目1', hidden: true })).toBeNull()
})
