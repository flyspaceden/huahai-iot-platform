import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import QualityReportCenter from './QualityReportCenter'
import QualityReportDetail from './QualityReportDetail'
import { reportDetail, reportOptions } from './qualityReportTestFixtures'
import type { FarmClient } from './api/farm'

beforeEach(() => { vi.useFakeTimers(); Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' }) })
afterEach(() => { cleanup(); vi.clearAllTimers(); vi.useRealTimers(); Reflect.deleteProperty(document, 'visibilityState') })
const flush = () => act(async () => {})
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
function createClient(request: ReturnType<typeof vi.fn>) { return { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient }
it('恢复养殖的批次等待再结批只低频读最新metadata，原统计末界保留且历史不跟新', async () => {
  let reads = 0
  const result = reportDetail(); result.report = { ...result.report, report_type: 'BATCH', batch_status: 'ACTIVE', awaiting_batch_completion: true, pending_update: true, current_job_id: 'old-job', update_state: 'FAILED' }; result.version = null
  const request = vi.fn(async (path: string, _method = 'GET') => { reads++; if (path.includes('quality-report-jobs')) throw Error('等待结批不应追旧任务'); return result })
  const view = render(<QualityReportDetail client={createClient(request)} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />); await flush()
  expect(screen.getByText(/仍在养殖，完整批次报告待再次结批/)).toBeVisible(); expect(screen.queryByText(/本次报告生成失败/)).not.toBeInTheDocument(); await advance(3000); expect(reads).toBe(1); await advance(27000); expect(reads).toBe(2)
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' }); act(() => document.dispatchEvent(new Event('visibilitychange'))); await flush(); await advance(60000); expect(reads).toBe(2)
  expect(request.mock.calls.every(([, method]) => method === 'GET')).toBe(true); view.unmount(); expect(vi.getTimerCount()).toBe(0)
})

it('已知任务自动GET直至成功/失败，刷新列表一次；hidden暂停且从不新建命令', async () => {
  for (const terminal of ['SUCCEEDED', 'FAILED']) {
    let jobs = 0, lists = 0
    const request = vi.fn(async (path: string, method = 'GET') => {
      if (method === 'POST') return { report_id: 'report', job_id: 'job', status: 'PENDING', replayed: false }
      if (path.includes('/quality-report-jobs/')) return { job_id: 'job', report_id: 'report', status: ++jobs === 1 ? 'RUNNING' : terminal, version: terminal === 'SUCCEEDED' ? 1 : null, error: terminal === 'FAILED' ? '本地测试生成失败' : '' }
      if (path.includes('/quality-report-preview?')) return { available: true, counts: { production_records: 0, photos: 0, lab_documents: 0, valid_samples: null }, issues: [], data_cutoff_at: '' }
      lists++; return { items: [{ ...reportDetail().report, latest_version: jobs > 1 && terminal === 'SUCCEEDED' ? 1 : null, pending_update: true, update_state: jobs > 1 ? terminal === 'FAILED' ? 'FAILED' : 'CURRENT' : 'PENDING' }], has_more: false, next_cursor: null }
    })
    const view = render(<QualityReportCenter client={createClient(request)} company="A" options={reportOptions} onOpen={vi.fn()} onPendingChange={vi.fn()} />); await flush()
    fireEvent.click(screen.getByRole('button', { name: '生成报告' })); fireEvent.change(screen.getByLabelText('生成报告塘口'), { target: { value: 'pond' } }); fireEvent.change(screen.getByLabelText('报告开始日期'), { target: { value: '2026-10-01' } }); fireEvent.change(screen.getByLabelText('报告结束日期'), { target: { value: '2026-10-20' } }); fireEvent.click(screen.getByRole('button', { name: '开始生成' })); await flush()
    expect(jobs).toBe(1); expect(screen.queryByText('有新资料待更新')).not.toBeInTheDocument()
    if (terminal === 'FAILED') { Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' }); act(() => document.dispatchEvent(new Event('visibilitychange'))); await flush(); await advance(6000); expect(jobs).toBe(1); Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' }); act(() => document.dispatchEvent(new Event('visibilitychange'))); await flush() }
    else { const before = lists; await advance(3000); expect(lists).toBe(before + 1) }
    expect(jobs).toBe(2); const completedLists = lists; await advance(12000); expect(jobs).toBe(2); expect(lists).toBe(completedLists); expect(request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(1)
    if (terminal === 'FAILED') expect(screen.getAllByText('生成失败').length).toBeGreaterThan(0); view.unmount()
  }
})

it('当前详情轻读已知job后自动读回正式版，明确历史版不轮询或跳新', async () => {
  let jobs = 0, currentReads = 0
  const request = vi.fn(async (path: string) => {
    if (path.includes('/quality-report-jobs/')) return { job_id: 'job', report_id: 'report', status: ++jobs === 1 ? 'RUNNING' : 'SUCCEEDED', version: 2, error: '' }
    const result = reportDetail()
    if (path.includes('/versions?')) return { items: [{ version: 2 }, { version: 1 }], has_more: false, next_cursor: null }
    if (path.endsWith('/versions/1')) return { ...result, report: { ...result.report, current_job_id: 'job', update_state: 'RUNNING', pending_update: true }, version: { ...result.version!, version: 1, title: '原正式报告' } }
    currentReads++; return jobs < 2 ? { ...result, report: { ...result.report, current_job_id: 'job', update_state: 'RUNNING', latest_version: null }, version: null } : { ...result, report: { ...result.report, current_job_id: 'job', update_state: 'CURRENT', pending_update: false } }
  })
  const view = render(<QualityReportDetail client={createClient(request)} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />); await flush(); expect(jobs).toBe(1)
  await advance(3000); expect(jobs).toBe(2); expect(currentReads).toBe(2); expect(screen.getByText('系统正式版')).toBeVisible(); await advance(9000); expect(currentReads).toBe(2)
  await act(async () => { const element = screen.getByText('版本历史').closest('details')!; element.open = true; fireEvent(element, new Event('toggle')) }); fireEvent.click(screen.getByRole('button', { name: '阅读第 1 版' })); await flush(); expect(screen.getByRole('heading', { name: '原正式报告' })).toBeVisible(); const calls = request.mock.calls.length
  await advance(12000); expect(request).toHaveBeenCalledTimes(calls); expect(jobs).toBe(2); view.unmount(); expect(vi.getTimerCount()).toBe(0)
})

it('冷进入已有排队报告自动GET到终态，不靠本页生成且不创建命令', async () => {
  let lists = 0
  const request = vi.fn(async (_path: string, _method = 'GET') => ({ items: [{ ...reportDetail().report, latest_version: ++lists > 1 ? 1 : null, pending_update: lists === 1, update_state: lists > 1 ? 'CURRENT' : 'PENDING', current_job_id: 'existing-job' }], has_more: false, next_cursor: null }))
  const view = render(<QualityReportCenter client={createClient(request)} company="A" options={reportOptions} onOpen={vi.fn()} onPendingChange={vi.fn()} />)
  await flush(); expect(lists).toBe(1); expect(screen.getByText('排队生成')).toBeVisible()
  await advance(3000); expect(lists).toBe(2); expect(screen.getByText('第 1 版')).toBeVisible()
  await advance(12000); expect(lists).toBe(2); expect(request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
  view.unmount(); expect(vi.getTimerCount()).toBe(0)
})
it('冷列表隐藏和非当前页暂停，换公司丢弃迟到结果，撤权卸载结束GET', async () => {
  let a = 0, b = 0, hold = false, release: ((value: unknown) => void) | undefined
  const result = (company: string) => ({ items: [{ ...reportDetail().report, title: company + '公司报告', latest_version: company === 'B' ? 1 : null, pending_update: company === 'A', update_state: company === 'A' ? 'PENDING' : 'CURRENT' }], has_more: false, next_cursor: null })
  const request = vi.fn((path: string, _method = 'GET') => { if (path.startsWith('/organizations/A/')) { a++; if (hold) return new Promise(resolve => { release = resolve }); return Promise.resolve(result('A')) }; b++; return Promise.resolve(result('B')) })
  const props = { client: createClient(request), company: 'A', options: reportOptions, onOpen: vi.fn(), onPendingChange: vi.fn() }
  const view = render(<QualityReportCenter {...props} />); await flush(); expect(a).toBe(1)
  view.rerender(<QualityReportCenter {...props} active={false} />); await flush(); await advance(6000); expect(a).toBe(1)
  view.rerender(<QualityReportCenter {...props} />); await flush(); expect(a).toBe(2)
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' }); act(() => document.dispatchEvent(new Event('visibilitychange'))); await flush(); await advance(6000); expect(a).toBe(2)
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' }); act(() => document.dispatchEvent(new Event('visibilitychange'))); await flush(); expect(a).toBe(3)
  hold = true; await advance(3000); expect(a).toBe(4)
  view.rerender(<QualityReportCenter {...props} company="B" />); await flush(); expect(b).toBe(1)
  await act(async () => release!(result('A'))); expect(screen.getByText('B公司报告')).toBeVisible(); expect(screen.queryByText('A公司报告')).not.toBeInTheDocument()
  await advance(6000); expect(a).toBe(4); expect(b).toBe(1)
  view.rerender(<QualityReportCenter {...props} company="B" options={{ ...reportOptions, permissions: { ...reportOptions.permissions, can_read: false } }} />); await flush(); await advance(6000); expect(b).toBe(1); expect(screen.queryByText('B公司报告')).not.toBeInTheDocument()
  expect(request.mock.calls.every(([, method]) => method === 'GET')).toBe(true); view.unmount(); expect(vi.getTimerCount()).toBe(0)
})
it('批次冷列表等待再结批不冒充失败或排队，不快轮询并在结批后结束元数据刷新', async () => {
  let batchReads = 0
  const request = vi.fn(async (path: string, _method = 'GET') => {
    const batch = path.includes('report_type=BATCH'); if (!batch) return { items: [], has_more: false, next_cursor: null }
    batchReads++; return { items: [{ ...reportDetail().report, report_type: 'BATCH', latest_version: batchReads > 1 ? 1 : null, pending_update: batchReads === 1, update_state: batchReads > 1 ? 'CURRENT' : 'FAILED', awaiting_batch_completion: batchReads === 1, batch_status: batchReads > 1 ? 'COMPLETED' : 'ACTIVE', update_error: '旧任务失败不作当前结论' }], has_more: false, next_cursor: null }
  })
  const view = render(<QualityReportCenter client={createClient(request)} company="A" options={reportOptions} onOpen={vi.fn()} onPendingChange={vi.fn()} />); await flush(); fireEvent.click(screen.getByRole('button', { name: '批次报告' })); await flush()
  expect(screen.getByText('等待再次结批')).toBeVisible(); expect(screen.queryByText('生成失败')).not.toBeInTheDocument(); expect(screen.queryByText('旧任务失败不作当前结论')).not.toBeInTheDocument(); await advance(3000); expect(batchReads).toBe(1); await advance(27000); expect(batchReads).toBe(2); expect(screen.getByText('第 1 版')).toBeVisible(); await advance(60000); expect(batchReads).toBe(2); expect(request.mock.calls.every(([, method]) => method === 'GET')).toBe(true); view.unmount(); expect(vi.getTimerCount()).toBe(0)
})

it.each(['PENDING', 'RUNNING'] as const)('J1处于%s后被J2接替并成功，旧任务回执停止轮询', async initialState => {
  let writes = 0, jobs = 0
  const request = vi.fn(async (path: string, method = 'GET') => {
    if (method === 'POST') { writes++; return { report_id: 'report', job_id: 'j1', status: 'PENDING', replayed: false } }
    if (path.includes('/quality-report-jobs/')) {
      expect(path).toContain('/j1')
      return { job_id: 'j1', report_id: 'report', status: ++jobs === 1 ? initialState : 'FAILED', version: null, error: jobs === 1 ? '将自动重试' : '已有较新资料，本任务已被新任务接替，请查看最新报告' }
    }
    if (path.includes('/quality-report-preview?')) return { available: true, counts: { production_records: 0, photos: 0, lab_documents: 0, valid_samples: null }, issues: [], data_cutoff_at: '' }
    return { items: jobs >= 2 ? [{ ...reportDetail().report, latest_version: 2, pending_update: false, update_state: 'CURRENT', current_job_id: 'j2' }] : [], has_more: false, next_cursor: null }
  })
  const view = render(<QualityReportCenter client={createClient(request)} company="A" options={reportOptions} onOpen={vi.fn()} onPendingChange={vi.fn()} />)
  await flush(); fireEvent.click(screen.getByRole('button', { name: '生成报告' }))
  fireEvent.change(screen.getByLabelText('生成报告塘口'), { target: { value: 'pond' } })
  fireEvent.change(screen.getByLabelText('报告开始日期'), { target: { value: '2026-10-01' } })
  fireEvent.change(screen.getByLabelText('报告结束日期'), { target: { value: '2026-10-20' } })
  fireEvent.click(screen.getByRole('button', { name: '开始生成' })); await flush()
  expect(jobs).toBe(1)
  await advance(3000)
  expect(screen.getByText('已有较新资料，本任务已被新任务接替，请查看最新报告')).toBeVisible()
  expect(screen.getByText('第 2 版')).toBeVisible()
  expect(jobs).toBe(2)
  const settled = request.mock.calls.length
  await advance(15000)
  expect(request).toHaveBeenCalledTimes(settled); expect(writes).toBe(1)
  view.unmount(); expect(vi.getTimerCount()).toBe(0)
})
