import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import QualityReportCenter from './QualityReportCenter'
import { FarmRequestError, type FarmClient } from './api/farm'
import type { QualityOptions, QualityReport } from './qualityReportTypes'

const permissions = { can_read: true, can_generate: true, can_download: true, can_read_lab: false, can_edit_lab: false, can_read_standards: false, can_configure_standards: false }
const options: QualityOptions = { unit_options: [{ unit_id: 'pond', unit_type: 'POND', can_generate: true, can_edit_lab: true, station_id: 'base', code: '34', name: '34号塘', base_name: '海湾基地', business_timezone: 'Asia/Shanghai', timezone_version: 2 }], batch_options: [], permissions }
const report: QualityReport = { report_id: 'report', report_type: 'POND_PERIOD', title: '34号塘养殖报告', unit_id: 'pond', batch_id: null, unit_ids: ['pond'], date_from: '2026-10-01', date_to: '2026-10-20', time_zone: 'Asia/Shanghai', latest_version: 1, pending_update: false, updated_at: '2026-10-20T00:00:00Z' }
function fixture(custom?: (path: string, method: string, body: unknown) => unknown) {
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
    const result = custom?.(path, method, body); if (result !== undefined) return result
    if (path.endsWith('/bootstrap')) return { member: { user_id: 'owner' } }
    if (path.endsWith('/quality-report-options')) return options
    if (method === 'POST' || path.includes('/sync/receipts/')) return { report_id: 'report', job_id: 'job', status: 'PENDING', replayed: false }
    if (path.includes('/quality-report-preview?')) return { available: true, counts: { production_records: 2, photos: 0, lab_documents: 0, valid_samples: null }, issues: [], data_cutoff_at: '2026-10-20T00:00:00Z' }
    if (path.includes('/quality-report-jobs/')) return { job_id: 'job', report_id: 'report', status: 'RUNNING', version: null, error: '', created_at: '', updated_at: '' }
    return { items: [report], has_more: false, next_cursor: null }
  })
  const client = { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  return { client, request }
}
function fill() {
  if (!screen.queryByLabelText('生成报告塘口')) fireEvent.click(screen.getByRole('button', { name: '生成报告' }))
  fireEvent.change(screen.getByLabelText('生成报告塘口'), { target: { value: 'pond' } })
  fireEvent.change(screen.getByLabelText('报告开始日期'), { target: { value: '2026-10-01' } })
  fireEvent.change(screen.getByLabelText('报告结束日期'), { target: { value: '2026-10-20' } })
}
it('用户明确继续先核对与重验，再原UUID原日期续存；普通核对仍只GET', async () => {
  let writes = 0
  const h = fixture((path, method) => { if (method === 'POST' && ++writes === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '回执丢失'); if (path.includes('/sync/receipts/')) throw new FarmRequestError('RESOURCE_NOT_FOUND', '原回执未见', 404) })
  render(<QualityReportCenter userId="owner" client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />)
  fill(); fireEvent.click(screen.getByRole('button', { name: '开始生成' })); fireEvent.click(await screen.findByRole('button', { name: '核对原操作结果' }))
  await screen.findByText('原回执未见'); expect(writes).toBe(1)
  fireEvent.click(screen.getByRole('button', { name: '继续本次保存' })); await waitFor(() => expect(writes).toBe(2))
  const calls = h.request.mock.calls.filter(([, method]) => method === 'POST'); expect(calls[1]).toEqual([calls[0][0], 'POST', calls[0][2], undefined])
})
it('实际续POST422保存失败原稿并解锁，GET422保留未知不解锁', async () => {
  sessionStorage.clear(); let writes = 0, get422 = true
  const h = fixture((path, method) => { if (method === 'POST') { if (++writes === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '回执丢失'); throw new FarmRequestError('VALIDATION_FAILED', '请核对日期', 422) } if (path.includes('/sync/receipts/')) throw new FarmRequestError(get422 ? 'VALIDATION_FAILED' : 'RESOURCE_NOT_FOUND', '原回执待核对', get422 ? 422 : 404) })
  render(<QualityReportCenter userId="owner" client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />)
  fill(); fireEvent.click(screen.getByRole('button', { name: '开始生成' })); fireEvent.click(await screen.findByRole('button', { name: '继续本次保存' })); await screen.findByText('原回执待核对'); expect(writes).toBe(1); expect(screen.getByLabelText('报告开始日期')).toBeDisabled()
  get422 = false; fireEvent.click(screen.getByRole('button', { name: '继续本次保存' })); await waitFor(() => expect(screen.getByLabelText('报告开始日期')).toBeEnabled())
  const original = h.request.mock.calls.find(([, method]) => method === 'POST')![2]
  expect(JSON.parse(sessionStorage.getItem('farm:quality-rejected:owner:A')!)[0].command.body).toEqual(original); expect(screen.getByLabelText('报告开始日期')).toHaveValue('2026-10-01'); expect(writes).toBe(2)
})
it('有报告汇总权限即可看列表，不借用生产原始明细', async () => {
  const h = fixture(), onOpen = vi.fn()
  render(<QualityReportCenter client={h.client} company="A" options={{ ...options, permissions: { ...permissions, can_generate: false } }} onOpen={onOpen} onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '阅读报告' })); expect(onOpen).toHaveBeenCalledWith('report')
  expect(screen.queryByRole('button', { name: '生成报告' })).not.toBeInTheDocument()
  expect(h.request.mock.calls.every(([path]) => path.includes('/quality-reports'))).toBe(true)
})
it('选塘和当地日期生成，带时区版本且不造UTC边界', async () => {
  const h = fixture()
  render(<QualityReportCenter client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />); fill()
  expect(screen.getByLabelText('报告开始日期')).toHaveValue('2026-10-01')
  fireEvent.click(screen.getByRole('button', { name: '开始生成' }))
  await screen.findByText('正在生成')
  expect(h.request).toHaveBeenCalledWith('/organizations/A/quality-reports', 'POST', expect.objectContaining({ client_command_id: expect.any(String), report_type: 'POND_PERIOD', unit_id: 'pond', date_from: '2026-10-01', date_to: '2026-10-20', expected_timezone_version: 2 }))
  expect(h.request.mock.calls.find(([, method]) => method === 'POST')![2]).not.toHaveProperty('occurred_at')
})
it('结果未知锁住范围，只GET原UUID回执，成功后才解锁', async () => {
  let attempts = 0
  const h = fixture((_, method) => { if (method === 'POST' && ++attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断') })
  const pending = vi.fn()
  render(<QualityReportCenter client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={pending} />); fill()
  fireEvent.click(screen.getByRole('button', { name: '开始生成' })); fireEvent.click(await screen.findByRole('button', { name: '核对原操作结果' }))
  await screen.findByText('正在生成')
  const bodies = h.request.mock.calls.filter(([, method]) => method === 'POST').map(([, , body]) => body)
  expect(bodies).toHaveLength(1); expect(h.request).toHaveBeenCalledWith('/organizations/A/sync/receipts/' + bodies[0].client_command_id, 'GET'); expect(pending).toHaveBeenCalledWith(true)
  expect(screen.getByLabelText('报告塘口')).toBeEnabled()
})
it('失败回执不会伪装成已生成，表单保留可修改', async () => {
  const h = fixture((_, method) => { if (method === 'POST') throw new FarmRequestError('TIMEZONE_REQUIRED', '请先设置基地时区', 422) })
  render(<QualityReportCenter client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />); fill(); fireEvent.click(screen.getByRole('button', { name: '开始生成' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('请先设置基地时区'); expect(screen.getByLabelText('报告开始日期')).toHaveValue('2026-10-01'); expect(screen.getByLabelText('报告塘口')).toBeEnabled()
  expect(screen.queryByLabelText('本次报告任务')).not.toBeInTheDocument()
})
it('列表读取失败和不完整分页保留失败态，不说当前没有报告', async () => {
  const h = fixture(() => ({ items: [], has_more: true, next_cursor: null }))
  render(<QualityReportCenter client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('资料未完整读取'); expect(screen.queryByText(/还没有报告/)).not.toBeInTheDocument()
})
it('只生成权限不请求报告列表，也不打开汇总', async () => {
  const h = fixture()
  render(<QualityReportCenter client={h.client} company="A" options={{ ...options, permissions: { ...permissions, can_read: false } }} onOpen={vi.fn()} onPendingChange={vi.fn()} />)
  expect(h.request).not.toHaveBeenCalled(); fill(); fireEvent.click(screen.getByRole('button', { name: '开始生成' })); await screen.findByText('正在生成')
  expect(screen.queryByRole('button', { name: '查看报告' })).not.toBeInTheDocument()
  expect(h.request.mock.calls.some(([path]) => path.includes('/quality-reports?'))).toBe(false)
})
it('已出报告存在新资料时保留旧版入口，不声称已更新完成', async () => {
  const h = fixture(() => ({ items: [{ ...report, pending_update: true }], has_more: false, next_cursor: null }))
  render(<QualityReportCenter client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />)
  expect(await screen.findByText('有新资料待更新')).toBeVisible(); expect(screen.getByText('第 1 版')).toBeVisible(); expect(screen.getByRole('button', { name: '阅读报告' })).toBeEnabled()
})
it('连续点击生成只发一笔命令', async () => {
  let resolve!: (value: unknown) => void
  const h = fixture((_, method) => method === 'POST' ? new Promise(done => { resolve = done }) : undefined)
  render(<QualityReportCenter client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />); fill()
  fireEvent.click(screen.getByRole('button', { name: '开始生成' })); fireEvent.submit(screen.getByRole('form', { name: '生成塘口报告' }))
  expect(h.request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(1)
  resolve({ report_id: 'report', job_id: 'job', status: 'PENDING', replayed: false }); await waitFor(() => expect(screen.getByText('正在生成')).toBeVisible())
})
it('批次入口只读自动报告，不借用生产目录，也不在打开页面时重复生成', async () => {
  const h = fixture()
  render(<QualityReportCenter client={h.client} company="A" options={{ ...options, batch_options: [{ batch_id: 'batch', can_generate: true, can_edit_lab: true, batch_code: '十月批次', species_name: '草鱼', status: 'COMPLETED', unit_ids: ['pond'], start_date: null, end_date: null }] }} onOpen={vi.fn()} onPendingChange={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: '批次报告' })); fireEvent.change(screen.getByLabelText('报告批次'), { target: { value: 'batch' } })
  await waitFor(() => expect(h.request).toHaveBeenCalledWith('/organizations/A/quality-reports?report_type=BATCH&limit=20&offset=0&sort=-created_at&batch_id=batch', 'GET', undefined, expect.any(AbortSignal)))
  expect(h.request.mock.calls.some(([, method]) => method === 'POST')).toBe(false); expect(screen.queryByRole('button', { name: '生成报告' })).not.toBeInTheDocument()
})
it('资料预检失败明确不能核对，仍可提交报告但不显示编造的零', async () => {
  const h = fixture(path => { if (path.includes('/quality-report-preview?')) throw new FarmRequestError('DEPENDENCY_NOT_READY', '当前暂不能核对采样', 503) })
  render(<QualityReportCenter client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />); fill()
  expect(await screen.findByRole('alert')).toHaveTextContent('当前暂不能核对采样'); expect(screen.getByRole('button', { name: '开始生成' })).toBeEnabled(); expect(screen.queryByText('有效采样')).not.toBeInTheDocument()
})
it.each([404, 403])('未知生成回执返回%s仍保留范围和原命令，绝不重发POST', async status => {
  const h = fixture((path, method) => { if (method === 'POST') throw new FarmRequestError('NETWORK_UNAVAILABLE', '中断'); if (path.includes('/sync/receipts/')) throw new FarmRequestError(status === 404 ? 'RESOURCE_NOT_FOUND' : 'SCOPE_FORBIDDEN', '暂不能核对', status) })
  render(<QualityReportCenter client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />); fill(); fireEvent.click(screen.getByRole('button', { name: '开始生成' })); fireEvent.click(await screen.findByRole('button', { name: '核对原操作结果' })); await waitFor(() => expect(h.request.mock.calls.some(([path]) => path.includes('/sync/receipts/'))).toBe(true))
  expect(h.request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(1); expect(screen.getByLabelText('报告开始日期')).toHaveValue('2026-10-01'); expect(screen.getByLabelText('报告开始日期')).toBeDisabled()
})
it('同基地只读塘可筛选和阅读，生成选择器只列服务端明确可写的塘', async () => {
  const h = fixture(), readOnly = { ...options.unit_options[0], unit_id: 'read-only', name: '35号塘', can_generate: false, can_edit_lab: false }
  render(<QualityReportCenter client={h.client} company="A" options={{ ...options, unit_options: [...options.unit_options, readOnly] }} onOpen={vi.fn()} onPendingChange={vi.fn()} />)
  expect(within(screen.getByLabelText('报告塘口')).getByRole('option', { name: '海湾基地 / 35号塘' })).toBeInTheDocument(); fireEvent.change(screen.getByLabelText('报告塘口'), { target: { value: 'read-only' } }); await screen.findByRole('button', { name: '阅读报告' }); fireEvent.click(screen.getByRole('button', { name: '生成报告' }))
  expect(within(screen.getByLabelText('生成报告塘口')).queryByRole('option', { name: '海湾基地 / 35号塘' })).not.toBeInTheDocument(); expect(screen.getByLabelText('生成报告塘口')).toHaveValue(''); expect(h.request.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
})
it('实际续存timezone409先重读当前设置并人工核对，再新UUID使用新版本保留日期', async () => {
  sessionStorage.clear(); let writes = 0, version = 2
  const h = fixture((path, method) => { if (path.includes('/sync/receipts/')) throw new FarmRequestError('RESOURCE_NOT_FOUND', '回执未见', 404); if (path.endsWith('/quality-report-options')) return { ...options, unit_options: options.unit_options.map(row => ({ ...row, timezone_version: version })) }; if (method === 'POST') { if (++writes === 1) { version = 3; throw new FarmRequestError('NETWORK_UNAVAILABLE', '原回执丢失') }; if (writes === 2) throw new FarmRequestError('VERSION_CONFLICT', '基地设置已有新版本', 409) } })
  render(<QualityReportCenter userId="owner" client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />); fill(); fireEvent.click(screen.getByRole('button', { name: '开始生成' })); fireEvent.click(await screen.findByRole('button', { name: '继续本次保存' })); fireEvent.click(await screen.findByRole('button', { name: '读取当前基地设置' })); await screen.findByText('海湾基地 · 北京时间 · 设置第 3 版'); expect(writes).toBe(2); expect(screen.getByRole('button', { name: '开始生成' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '已核对当前设置，保留日期' })); expect(writes).toBe(2); expect(screen.getByLabelText('报告开始日期')).toHaveValue('2026-10-01'); fireEvent.change(screen.getByLabelText('报告开始日期'), { target: { value: '2026-10-02' } }); fireEvent.click(screen.getByRole('button', { name: '开始生成' })); await waitFor(() => expect(writes).toBe(3)); const calls = h.request.mock.calls.filter(([, method]) => method === 'POST'); expect(calls[1][2]).toEqual(calls[0][2]); expect(calls[2][2]).toMatchObject({ expected_timezone_version: 3, date_from: '2026-10-02', date_to: '2026-10-20' }); expect(calls[2][2].client_command_id).not.toBe(calls[0][2].client_command_id)
})

it.each(['PENDING', 'FAILED'] as const)('恢复养殖但已有正式版时列表保留原统计期更正%s状态', async state => {
  const h = fixture(() => ({ items: [{ ...report, report_type: 'BATCH', awaiting_batch_completion: true, pending_update: true, update_state: state, update_error: '合成更正状态说明' }], has_more: false, next_cursor: null }))
  render(<QualityReportCenter client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />)
  expect(await screen.findByText(state === 'FAILED' ? '原统计期更正暂未完成，旧版仍可查看' : '原统计期有资料待更新，旧版仍可查看')).toBeVisible()
  expect(screen.getByText(/合成更正状态说明/)).toBeVisible()
  expect(screen.getByText('第 1 版')).toBeVisible()
  expect(screen.getByRole('button', { name: '阅读报告' })).toBeEnabled()
})

it('生成主操作在资料核对之后，仍关联原表单并只提交一次', async () => {
 const h=fixture();render(<QualityReportCenter client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()}/>);fill()
 await screen.findByLabelText('生成前资料核对')
 const button=screen.getByRole('button',{name:'开始生成'}) as HTMLButtonElement
 expect(button.form).toBe(screen.getByRole('form',{name:'生成塘口报告'}))
 expect(screen.getByLabelText('生成前资料核对').compareDocumentPosition(button)&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
 fireEvent.click(button);await waitFor(()=>expect(h.request.mock.calls.filter(([,method])=>method==='POST')).toHaveLength(1))
})

it('按页码翻报告并按报告名搜；自动重读只读眼前这一页，不弹回第一页；没有权限后收起并停下', async () => {
  vi.useFakeTimers()
  try {
    let refuse = false
    const h = fixture(path => { if (!path.includes('/quality-reports?')) return; if (refuse) throw new FarmRequestError('RESOURCE_NOT_FOUND', '无权', 403); const offset = Number(new URLSearchParams(path.split('?')[1]).get('offset')); return { items: [{ ...report, title: '第' + offset + '条起', latest_version: null, update_state: 'PENDING' }], total: 45, has_more: offset < 40, next_cursor: null } })
    const view = render(<QualityReportCenter client={h.client} company="A" options={options} onOpen={vi.fn()} onPendingChange={vi.fn()} />); await act(async () => {})
    fireEvent.click(screen.getByRole('button', { name: '第 3 页' })); await act(async () => {}); expect(screen.getByText('第40条起')).toBeVisible()
    const before = h.request.mock.calls.length; await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
    expect(h.request.mock.calls.length).toBe(before + 1); expect(h.request.mock.calls.at(-1)![0]).toContain('offset=40'); expect(screen.getByText('第40条起')).toBeVisible()
    fireEvent.change(screen.getByLabelText('搜索报告'), { target: { value: '34号' } }); await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    const query = new URLSearchParams(h.request.mock.calls.at(-1)![0].split('?')[1]); expect(query.get('q')).toBe('34号'); expect(query.get('offset')).toBe('0')
    refuse = true; await act(async () => { await vi.advanceTimersByTimeAsync(3000) }); expect(screen.queryByText('第0条起')).not.toBeInTheDocument(); expect(screen.getByRole('alert')).toBeVisible()
    const stopped = h.request.mock.calls.length; await act(async () => { await vi.advanceTimersByTimeAsync(9000) }); expect(h.request.mock.calls.length).toBe(stopped); view.unmount()
  } finally { vi.useRealTimers() }
})
