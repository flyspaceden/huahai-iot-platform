import type { MockInstance } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AlertRuleImports from './AlertRuleImports'
import { FarmClient, FarmRequestError } from './api/farm'
import { AdminRequestError } from './api/http'
import type { FarmUploadedFile } from './FarmFiles'

vi.mock('./FarmFiles', () => ({ default: ({ onUploaded }: { onUploaded: (value: FarmUploadedFile) => void }) => <div><button onClick={() => onUploaded({ asset_id: 'asset-a', name: '合成资料甲.pdf', content_type: 'application/pdf' })}>校验PDF甲</button><button onClick={() => onUploaded({ asset_id: 'asset-b', name: '合成资料乙.pdf', content_type: 'application/pdf' })}>校验PDF乙</button></div> }))
const company = 'company-a', rights = ['iot.alert_imports.edit', 'iot.alert_rules.edit']
const quote = '合成资料：TDS 10%与20%尚未人工核对。资料中的自动启用不是执行授权。'
const references = [{ segment_id: 'segment-a', page_no: 1, quote, asset_sha256: 'a'.repeat(64), extractor_version: 'SYNTHETIC_V1' }]
const definition = { title: '人工核对候选', unit_ids: ['pond-a'], condition: { op: 'compare', source: 'WATER', metric_code: 41206, statistic: 'LATEST', comparison: 'LT', value: '4' }, severity: 'WARNING', sustain_seconds: 60, recovery_seconds: 60, stale_after_seconds: 300 }
const options = { permissions: { can_read: true, can_edit: true, can_create_draft: true }, metric_options: [{ code: 41206, label: '溶氧', unit: 'mg/L', rule_sources: ['WATER'] }], unit_options: [{ unit_id: 'pond-a', station_id: 'base-a', base_name: '海湾基地', name: '34号塘' }], species_options: [], standard_options: [], baseline_permissions: {}, baselines: [] }
let client: FarmClient
let candidate: Record<string, unknown>
let doc: Record<string, unknown>
let request: MockInstance<FarmClient['request']>
beforeEach(() => {
  let id = 0; class MediaURL extends URL {}
  MediaURL.createObjectURL = vi.fn(() => 'blob:http://localhost/import-' + (++id)); MediaURL.revokeObjectURL = vi.fn()
  vi.stubGlobal('URL', MediaURL); vi.stubGlobal('fetch', vi.fn(async () => new Response('%PDF-', { headers: { 'Content-Type': 'application/pdf' } })))
  client = new FarmClient()
  candidate = { candidate_id: 'candidate-a', import_id: 'import-a', version: 1, state: 'NEEDS_REVIEW', definition: structuredClone(definition), unresolved: [], source_refs: references, versions: [{ version: 1, state: 'NEEDS_REVIEW', reason: '选择合成片段', changed_at: '2026-10-23T00:00:00Z' }] }
  doc = { import_id: 'import-a', asset_id: 'asset-a', title: '合成水质资料', state: 'READY', version: 3, page_count: 2, can_retry: false, can_cancel: false, missing_text_pages: [] }
  request = vi.spyOn(client, 'request').mockImplementation(async (path, method = 'GET', input) => {
    const body = input as Record<string, unknown>
    if (path.endsWith('/access-url')) return { url: '/api/iot/farm/v1' + path.replace(/\/access-url$/, '/download'), headers: { 'X-Farm-Media-Grant': 'a'.repeat(64) + '.' + 'b'.repeat(64) } }
    if (path.endsWith('/alert-rule-import-options')) return structuredClone(options)
    if (path.endsWith('/alert-rule-imports') && method === 'GET') return { items: [doc], has_more: false, next_cursor: null }
    if (path.endsWith('/alert-rule-imports/import-a') && method === 'GET') return { ...doc, candidates: [{ candidate_id: candidate.candidate_id, title: (candidate.definition as { title?: string }).title, version: candidate.version, state: candidate.state, source_pages: [1], unresolved_count: (candidate.unresolved as string[]).length }] }
    if (path.includes('/pages?page_no=')) return { import_id: path.includes('/import-b/') ? 'import-b' : 'import-a', page_no: Number(path.split('=').at(-1)), page_count: 2, segments: [{ segment_id: 'segment-a', page_no: 1, quote, position: 0 }] }
    if (path.endsWith('/alert-rule-import-candidates/candidate-a') && method === 'GET') return structuredClone(candidate)
    if (path.endsWith('/alert-rule-import-candidates/candidate-a') && method === 'PUT') { candidate = { ...candidate, version: Number(body.expected_version) + 1, state: 'NEEDS_REVIEW', definition: body.definition, unresolved: body.unresolved, versions: [...candidate.versions as object[], { version: Number(body.expected_version) + 1, state: 'NEEDS_REVIEW', reason: body.reason, changed_at: '2026-10-23T01:00:00Z' }] }; return structuredClone(candidate) }
    if (path.endsWith('/create-draft')) { candidate = { ...candidate, version: Number(body.expected_version) + 1, state: 'DRAFT_CREATED', rule_id: 'rule-a', rule_version: 1 }; return { rule_id: 'rule-a', version: 1, status: 'DRAFT', candidate_id: 'candidate-a', candidate_version: candidate.version, draft_definition: candidate.definition } }
    throw new Error('未声明的测试请求：' + method + ' ' + path)
  })
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })
function mount(granted = rights, selectedCompany = company) { return render(<AlertRuleImports client={client} company={selectedCompany} permissions={granted} />) }
async function openDocument() { fireEvent.click(await screen.findByRole('button', { name: '查看资料与候选' })); await screen.findByRole('checkbox', { name: '选择第1页片段1' }) }
async function openCandidate() { await openDocument(); fireEvent.click(await screen.findByRole('button', { name: '逐条核对候选' })); await screen.findByLabelText('规则名称'); return within(screen.getByRole('dialog')) }

it('只读资料权限可看本公司原文和候选，不借用规则、生产、天气或基线读取', async () => {
  const base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => path.endsWith('/alert-rule-import-options') ? { ...options, permissions: { can_read: true, can_edit: false, can_create_draft: false } } : base(path, method, body, signal))
  mount(['iot.alert_imports.read']); expect(screen.queryByRole('button', { name: '上传PDF' })).not.toBeInTheDocument(); fireEvent.click(await screen.findByRole('button', { name: '查看资料与候选' })); expect(await screen.findByText(quote)).toBeVisible(); fireEvent.click(screen.getByRole('button', { name: '查看候选' })); expect(await screen.findByLabelText('规则名称')).toBeDisabled(); expect(screen.queryByRole('button', { name: '核对并生成草稿' })).not.toBeInTheDocument(); expect(request.mock.calls.every(call => String(call[0]).includes('alert-rule-import'))).toBe(true)
})
it('人工选段只提交服务器segment_ids，候选不从原文自动填写阈值或启用', async () => {
  candidate = { ...candidate, definition: {}, versions: [] }
  const base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => path.endsWith('/candidates') && method === 'POST' ? structuredClone(candidate) : base(path, method, body, signal))
  mount(); await openDocument(); fireEvent.click(screen.getByRole('checkbox', { name: '选择第1页片段1' })); fireEvent.click(screen.getByRole('button', { name: '从已选 1 段建立候选' })); fireEvent.click(screen.getByRole('button', { name: '建立待核对候选' })); expect(await screen.findByLabelText('规则名称')).toHaveValue(''); expect(screen.getByLabelText('阈值')).toHaveValue(''); const body = request.mock.calls.find(call => String(call[0]).endsWith('/candidates') && call[1] === 'POST')?.[2] as Record<string, unknown>; expect(Object.keys(body).sort()).toEqual(['client_command_id', 'segment_ids']); expect(body.segment_ids).toEqual(['segment-a']); expect(request.mock.calls.some(call => /check|activate|create-draft/.test(String(call[0])))).toBe(false)
})
it('有import.edit无RULE_EDIT仍可核对保存；未知回执锁定并沿同一命令重试', async () => {
  let first = true; const bodies: unknown[] = [], base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => { if (path.endsWith('/alert-rule-import-options')) return { ...options, permissions: { can_read: true, can_edit: true, can_create_draft: false } }; if (method === 'PUT') { bodies.push(body); if (first) { first = false; throw new FarmRequestError('HTTP_200', '回执缺失', 200) } }; return base(path, method, body, signal) })
  mount(['iot.alert_imports.edit']); const modal = await openCandidate(); expect(modal.queryByRole('button', { name: '核对并生成草稿' })).not.toBeInTheDocument(); fireEvent.change(modal.getByLabelText('核对或修改原因'), { target: { value: '人工核对原文' } }); fireEvent.click(modal.getByRole('button', { name: '保存候选' })); expect(await screen.findByText('结果未确认，内容已锁定，请继续原请求。')).toBeVisible(); expect(modal.getByLabelText('规则名称')).toBeDisabled(); expect(modal.getByRole('button', { name: '返回资料' })).toBeDisabled(); fireEvent.keyDown(document, { key: 'Escape' }); expect(screen.getByRole('dialog')).toBeVisible(); fireEvent.click(modal.getByRole('button', { name: '继续原请求' })); expect(await screen.findByText('候选已保存。')).toBeVisible(); expect(bodies[1]).toEqual(bodies[0]); expect(request.mock.calls.some(call => /create-draft|activate/.test(String(call[0])))).toBe(false); expect(await screen.findByText('第 2 版 · 待逐条核对 · 10/23 09:00:00 · 人工核对原文')).toBeVisible()
})
it('核对后先保存候选再按新CAS生成DRAFT，不自动check或activate', async () => {
  mount(); const modal = await openCandidate(); fireEvent.change(modal.getByLabelText('核对或修改原因'), { target: { value: '已明确来源口径' } }); fireEvent.click(modal.getByRole('button', { name: '核对并生成草稿' })); expect(await screen.findByText('规则草稿已生成，尚未启用。')).toBeVisible(); const writes = request.mock.calls.filter(call => ['PUT', 'POST'].includes(String(call[1]))); expect(writes.map(call => [String(call[0]).split('/').at(-1), call[1]])).toEqual([['candidate-a', 'PUT'], ['create-draft', 'POST']]); expect(writes[1][2]).toMatchObject({ expected_version: 2 }); expect(request.mock.calls.some(call => /\/check|\/activate/.test(String(call[0])))).toBe(false)
})
it('未解决的待核对项不产生规则草稿，也不发起隐含保存或模型请求', async () => {
  mount(); const modal = await openCandidate(); fireEvent.change(modal.getByLabelText('待核对项（每行一项）'), { target: { value: '夜间范围与TDS计量口径未明确' } }); fireEvent.change(modal.getByLabelText('核对或修改原因'), { target: { value: '保留疑点' } }); fireEvent.click(modal.getByRole('button', { name: '核对并生成草稿' })); expect(await screen.findByText('请先解决待核对项，再生成规则草稿。')).toBeVisible(); expect(request.mock.calls.every(call => !['POST', 'PUT'].includes(String(call[1])))).toBe(true)
})
it.each(['farm', 'admin'])('%s 409保留本地输入与原因，对照远端条件后明确使用新CAS继续', async kind => {
  let first = true; const bodies: Array<Record<string, unknown>> = [], base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, input, signal) => { if (method === 'PUT') { bodies.push(input as Record<string, unknown>); if (first) { first = false; candidate = { ...candidate, version: 5, definition: { ...definition, title: '同事的新候选', condition: { ...definition.condition, value: '7' } } }; throw kind === 'admin' ? new AdminRequestError('VERSION_CONFLICT', undefined, '候选已有新版本', 409) : new FarmRequestError('VERSION_CONFLICT', '候选已有新版本', 409) } }; return base(path, method, input, signal) })
  mount(); const modal = await openCandidate(); fireEvent.change(modal.getByLabelText('规则名称'), { target: { value: '本地待保存候选' } }); fireEvent.change(modal.getByLabelText('核对或修改原因'), { target: { value: '我的核对原因' } }); fireEvent.click(modal.getByRole('button', { name: '保存候选' })); expect(await screen.findByText('当前服务器第 5 版')).toBeVisible(); expect(screen.getByText(/溶氧 最新值 低于 7 mg\/L/)).toBeVisible(); expect(modal.getByLabelText('规则名称')).toHaveValue('本地待保存候选'); expect(modal.getByLabelText('核对或修改原因')).toHaveValue('我的核对原因'); fireEvent.click(modal.getByRole('button', { name: '按当前版本继续核对' })); fireEvent.click(modal.getByRole('button', { name: '保存候选' })); expect(await screen.findByText('候选已保存。')).toBeVisible(); expect(bodies.map(body => body.expected_version)).toEqual([1, 5]); expect((bodies[1].definition as { title: string }).title).toBe('本地待保存候选')
})
it('公司切换立即隐藏旧原文与选择，迟到的旧页响应不会复活', async () => {
  let release!: (value: unknown) => void
  const held = new Promise(resolve => { release = resolve }), base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => path.includes('/company-b/') && path.endsWith('/alert-rule-imports') ? { items: [], has_more: false, next_cursor: null } : path.includes('/pages?') ? held : base(path, method, body, signal))
  const view = mount(); fireEvent.click(await screen.findByRole('button', { name: '查看资料与候选' })); await waitFor(() => expect(request.mock.calls.some(call => String(call[0]).includes('/pages?'))).toBe(true)); view.rerender(<AlertRuleImports client={client} company="company-b" permissions={rights} />); expect(screen.queryByText('合成水质资料')).not.toBeInTheDocument(); await act(async () => release({ import_id: 'import-a', page_no: 1, page_count: 2, segments: [{ segment_id: 'segment-a', page_no: 1, quote, position: 0 }] })); expect(screen.queryByText(quote)).not.toBeInTheDocument(); expect(await screen.findByText('当前没有导入资料。')).toBeVisible()
})
it('权限拒绝清除旧原文与核对弹窗，不沿用旧会话配置', async () => {
  const base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => { if (method === 'PUT') throw new FarmRequestError('SCOPE_FORBIDDEN', '权限已撤销', 403); return base(path, method, body, signal) })
  mount(); const modal = await openCandidate(); fireEvent.change(modal.getByLabelText('核对或修改原因'), { target: { value: '读取后撤权' } }); fireEvent.click(modal.getByRole('button', { name: '保存候选' })); expect(await screen.findByText('访问权限已变化，请重新读取公司资料。')).toBeVisible(); expect(screen.queryByText(quote)).not.toBeInTheDocument(); expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
it('更换PDF先清掉旧asset，校验新文件后只用新asset建立导入任务', async () => {
  const base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => path.endsWith('/alert-rule-imports') && method === 'POST' ? { ...doc, import_id: 'import-b', asset_id: 'asset-b', version: 1, state: 'QUEUED' } : path.endsWith('/alert-rule-imports/import-b') ? { ...doc, import_id: 'import-b', asset_id: 'asset-b', candidates: [] } : base(path, method, body, signal))
  mount(); fireEvent.click(await screen.findByRole('button', { name: '上传PDF' })); fireEvent.click(screen.getByRole('button', { name: '校验PDF甲' })); fireEvent.click(screen.getByRole('button', { name: '更换PDF' })); expect(screen.getByRole('button', { name: '保存资料并提取文字' })).toBeDisabled(); fireEvent.click(screen.getByRole('button', { name: '校验PDF乙' })); expect(screen.getByLabelText('资料名称')).toHaveValue('合成资料乙.pdf'); fireEvent.click(screen.getByRole('button', { name: '保存资料并提取文字' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument()); expect(request.mock.calls.find(call => String(call[0]).endsWith('/alert-rule-imports') && call[1] === 'POST')?.[2]).toMatchObject({ asset_id: 'asset-b', title: '合成资料乙.pdf' })
})
it('无文字层明确保留待处理状态，不给候选或OCR/模型伪入口', async () => {
  doc = { ...doc, state: 'TEXT_REQUIRED', can_cancel: false }
  mount(); fireEvent.click(await screen.findByRole('button', { name: '查看资料与候选' })); expect(await screen.findByText('本资料没有可读取的文字层，尚未生成候选。')).toBeVisible(); expect(screen.queryByRole('button', { name: '从已选 0 段建立候选' })).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '取消文字提取' })).not.toBeInTheDocument(); expect(request.mock.calls.every(call => call[1] === 'GET')).toBe(true)
})

it('历史按需分页并查看单版定义与原文，不覆盖当前输入、原因和CAS', async () => {
  candidate = { ...candidate, version: 60, versions: [{ version: 60, state: 'NEEDS_REVIEW', reason: '最新核对', changed_at: '2026-10-23T00:00:00Z' }], versions_has_more: true, versions_next_cursor: 'opaque cursor' }
  const base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => {
    if (path.endsWith('/versions?cursor=opaque%20cursor')) return { items: [{ version: 1, state: 'NEEDS_REVIEW', reason: '初次选段', changed_at: '2026-10-22T00:00:00Z' }], has_more: false, next_cursor: null }
    if (path.endsWith('/versions/1')) return { candidate_id: 'candidate-a', version: 1, state: 'NEEDS_REVIEW', reason: '初次选段', changed_at: '2026-10-22T00:00:00Z', definition: { ...definition, title: '历史候选', condition: { ...definition.condition, value: '2' } }, unresolved: ['当时仍有疑点'], source_refs: references }
    return base(path, method, body, signal)
  })
  mount(); const modal = await openCandidate(); fireEvent.change(modal.getByLabelText('规则名称'), { target: { value: '未保存的新输入' } }); fireEvent.change(modal.getByLabelText('核对或修改原因'), { target: { value: '尚未保存原因' } }); fireEvent.click(modal.getByRole('button', { name: '更多历史' })); fireEvent.click(await screen.findByRole('button', { name: '查看第 1 版' })); const historical = await screen.findByRole('region', { name: '候选第1版详情' }); expect(within(historical).getByText(/溶氧 最新值 低于 2 mg\/L/)).toBeVisible(); expect(within(historical).getByText(quote)).toBeVisible(); expect(within(historical).getByText('待核对项：当时仍有疑点')).toBeVisible(); expect(modal.getByLabelText('规则名称')).toHaveValue('未保存的新输入'); expect(modal.getByLabelText('核对或修改原因')).toHaveValue('尚未保存原因'); expect(modal.queryByRole('button', { name: '更多历史' })).not.toBeInTheDocument(); fireEvent.click(modal.getByRole('button', { name: '保存候选' })); expect(await screen.findByText('候选已保存。')).toBeVisible(); expect(request.mock.calls.find(call => call[1] === 'PUT')?.[2]).toMatchObject({ expected_version: 60, definition: { title: '未保存的新输入' }, reason: '尚未保存原因' })
})

it('已选RUNNING任务撤权后取消轮询且不继续读取明细', async () => {
  doc = { ...doc, state: 'RUNNING', can_retry: false, can_cancel: true }
  mount(); const select = await screen.findByRole('button', { name: '查看资料与候选' }); vi.useFakeTimers()
  try {
    await act(async () => { fireEvent.click(select) }); expect(screen.getAllByText('正在提取文字').length).toBeGreaterThan(0)
    await act(async () => { window.dispatchEvent(new Event('huahai-admin-session-ended')) })
    expect(screen.getByText('访问权限已变化，请重新读取公司资料。')).toBeVisible(); const count = request.mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) }); expect(request.mock.calls).toHaveLength(count)
  } finally { vi.useRealTimers() }
})
it('撤权使在飞原文页和原件链接失效，迟到响应不复活', async () => {
  let releasePage!: (value: unknown) => void, releaseUrl!: (value: unknown) => void
  const heldPage = new Promise(resolve => { releasePage = resolve }), heldUrl = new Promise(resolve => { releaseUrl = resolve }), base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => path.includes('/pages?') ? heldPage : path.includes('/access-url') ? heldUrl : base(path, method, body, signal))
  mount(); fireEvent.click(await screen.findByRole('button', { name: '查看资料与候选' })); fireEvent.click(await screen.findByRole('button', { name: '查看PDF原件' })); await waitFor(() => expect(request.mock.calls.some(call => String(call[0]).includes('/pages?'))).toBe(true)); const pageSignal = request.mock.calls.find(call => String(call[0]).includes('/pages?'))?.[3]
  act(() => window.dispatchEvent(new Event('huahai-alert-access-ended'))); expect(screen.getByText('访问权限已变化，请重新读取公司资料。')).toBeVisible(); expect(pageSignal?.aborted).toBe(true)
  await act(async () => { releasePage({ import_id: 'import-a', page_no: 1, page_count: 2, segments: [{ segment_id: 'segment-a', page_no: 1, quote, position: 0 }] }); releaseUrl({ url: '/private/late.pdf' }) }); expect(screen.queryByText(quote)).not.toBeInTheDocument(); expect(screen.queryByRole('link', { name: '打开PDF原件' })).not.toBeInTheDocument(); expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('PDF副本在关闭、撤权和卸载时释放', async () => {
  const view = mount(); await openDocument(); fireEvent.click(screen.getByRole('button', { name: '查看PDF原件' }))
  const first = await screen.findByRole('link', { name: '打开PDF原件' }), firstUrl = first.getAttribute('href')!
  expect(firstUrl).toMatch(/^blob:/)
  fireEvent.click(within(screen.getByRole('dialog', { name: '资料原件' })).getByRole('button', { name: '关闭编辑' }))
  expect(URL.revokeObjectURL).toHaveBeenCalledWith(firstUrl)
  fireEvent.click(screen.getByRole('button', { name: '查看PDF原件' })); const second = await screen.findByRole('link', { name: '打开PDF原件' }), secondUrl = second.getAttribute('href')!
  act(() => window.dispatchEvent(new Event('huahai-permissions-changed')))
  expect(URL.revokeObjectURL).toHaveBeenCalledWith(secondUrl); expect(screen.queryByRole('link', { name: '打开PDF原件' })).not.toBeInTheDocument()
  view.unmount()
})
it('原件读取中关闭弹窗，迟到副本被释放且不重开弹窗', async () => {
  let finish!: (url: string) => void
  vi.spyOn(client, 'mediaUrl').mockImplementation(() => new Promise(resolve => { finish = resolve }))
  mount(); await openDocument(); fireEvent.click(screen.getByRole('button', { name: '查看PDF原件' }))
  await waitFor(() => expect(finish).toBeTypeOf('function'))
  fireEvent.click(within(screen.getByRole('dialog', { name: '资料原件' })).getByRole('button', { name: '关闭编辑' }))
  await act(async () => finish('blob:http://localhost/late-closed-pdf'))
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:http://localhost/late-closed-pdf'); expect(screen.queryByRole('dialog', { name: '资料原件' })).not.toBeInTheDocument()
})
it.each(['切换公司', '关闭原件'] as const)('%s后旧PDF拒绝不广播撤权，不封锁当前资料', async action => {
  let fail!: (reason: unknown) => void, mediaSignal: AbortSignal | undefined
  vi.spyOn(client, 'mediaUrl').mockImplementation((_company, _asset, _purpose, signal) => { mediaSignal = signal; return new Promise((_resolve, reject) => { fail = reject }) })
  const broadcast = vi.fn(); window.addEventListener('huahai-alert-access-ended', broadcast)
  try {
    const view = mount(); await openDocument(); fireEvent.click(screen.getByRole('button', { name: '查看PDF原件' }))
    await waitFor(() => expect(fail).toBeTypeOf('function'))
    if (action === '切换公司') {
      view.rerender(<AlertRuleImports client={client} company="company-b" permissions={rights} />)
      await screen.findByRole('button', { name: '查看资料与候选' })
    } else fireEvent.click(within(screen.getByRole('dialog', { name: '资料原件' })).getByRole('button', { name: '关闭编辑' }))
    expect(mediaSignal?.aborted).toBe(true)
    await act(async () => fail(new FarmRequestError('SCOPE_FORBIDDEN', '旧资料已不可访问', 403)))
    expect(broadcast).not.toHaveBeenCalled(); expect(screen.queryByText('访问权限已变化，请重新读取公司资料。')).not.toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: '资料原件' })).not.toBeInTheDocument(); expect(screen.getByRole('button', { name: '上传PDF' })).toBeEnabled()
    if (action === '切换公司') await openDocument()
    expect(screen.getByText(quote)).toBeVisible()
  } finally { window.removeEventListener('huahai-alert-access-ended', broadcast) }
})
it('当前PDF资源拒绝仍撤销当前资料访问', async () => {
  vi.spyOn(client, 'mediaUrl').mockRejectedValue(new FarmRequestError('SCOPE_FORBIDDEN', '当前资料已不可访问', 403))
  mount(); await openDocument(); fireEvent.click(screen.getByRole('button', { name: '查看PDF原件' }))
  expect(await screen.findByText('访问权限已变化，请重新读取公司资料。')).toBeVisible()
  expect(screen.queryByText(quote)).not.toBeInTheDocument(); expect(screen.queryByRole('dialog', { name: '资料原件' })).not.toBeInTheDocument()
})
it.each([['MEDIA_ACCESS_INVALID', 403], ['MEDIA_ACCESS_EXPIRED', 410]] as const)('仅PDF授权失效%s时保留资料编辑权限，不当成公司撤权', async (reason, status) => {
  vi.spyOn(client, 'mediaUrl').mockRejectedValue(new FarmRequestError(reason, '文件访问授权失效，请重新读取', status))
  mount(); await openDocument(); fireEvent.click(screen.getByRole('button', { name: '查看PDF原件' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('文件访问授权失效')
  expect(screen.queryByText('访问权限已变化，请重新读取公司资料。')).not.toBeInTheDocument()
})

it.each([
  { status: 0, code: 'ADMIN_NETWORK_UNAVAILABLE' },
  { status: 200, code: 'HTTP_200' },
  { status: 408, code: 'REQUEST_TIMEOUT' },
  { status: 429, code: 'RATE_LIMITED' },
  { status: 503, code: 'DEPENDENCY_UNAVAILABLE' },
])('正常IAM候选保存结果未知保留原请求：$status $code', async ({ status, code }) => {
  let first = true
  const bodies: unknown[] = [], base = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body, signal) => {
    if (method === 'PUT') {
      bodies.push(body)
      if (first) { first = false; throw new AdminRequestError(code, undefined, '保存回执未确认', status) }
    }
    return base(path, method, body, signal)
  })
  mount(); const modal = await openCandidate()
  fireEvent.change(modal.getByLabelText('核对或修改原因'), { target: { value: '保留原操作' } })
  fireEvent.click(modal.getByRole('button', { name: '保存候选' }))
  expect(await screen.findByText('结果未确认，内容已锁定，请继续原请求。')).toBeVisible()
  expect(modal.getByLabelText('规则名称')).toBeDisabled()
  expect(modal.getByRole('button', { name: '返回资料' })).toBeDisabled()
  fireEvent.click(modal.getByRole('button', { name: '继续原请求' }))
  expect(await screen.findByText('候选已保存。')).toBeVisible()
  expect(bodies).toHaveLength(2); expect(bodies[1]).toEqual(bodies[0])
})
