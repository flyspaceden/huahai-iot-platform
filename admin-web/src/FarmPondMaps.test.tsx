import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmPondMaps from './FarmPondMaps'
import { FarmRequestError, FarmClient } from './api/farm'
import { AdminRequestError } from './api/http'

vi.mock('./FarmFiles', () => ({ default: ({ onUploaded, disabled, onBusyChange }: { onUploaded: (file: unknown) => void; disabled?: boolean; onBusyChange?: (busy: boolean) => void }) => <><button type="button" disabled={disabled} onClick={() => onUploaded({ asset_id: 'asset', name: '基地分布图.png', content_type: 'image/png' })}>测试选择已校验图片</button><button type="button" disabled={disabled} onClick={() => onBusyChange?.(true)}>测试上传开始</button><button type="button" onClick={() => onBusyChange?.(false)}>测试上传结束</button></> }))
const options = { stations: [{ station_id: 'base', name: '青山基地' }], groups: [{ group_id: 'group', station_id: 'base', name: '第一组' }], capabilities: { upload: true, analyze: true, resolve: true, create_unit: true, provider_configured: true } }
const map = { map_id: 'map', station_id: 'base', title: '青山基地塘图', asset_id: 'asset', version: 1, latest_job: null }
const item = { item_id: 'item', job_id: 'job', code_text: '0034', area_text: '24亩', area_value: '24', area_unit: '亩', bbox: [0.1, 0.2, 0.3, 0.4], uncertainties: [], source_text: '0034 24亩', state: 'NEEDS_REVIEW', reason_codes: ['AREA_CONFLICT'], version: 2, allowed_actions: ['CORRECT_AREA', 'KEEP_EXISTING', 'IGNORE'], matched_unit: { unit_id: 'unit', code: '0034', area_value: '22', area_unit: '亩', version: 7 } }
const clientFor = (request: ReturnType<typeof vi.fn>) => { const client = new FarmClient(); client.request = request; return client }
const grant = 'a'.repeat(64) + '.' + 'b'.repeat(64)
beforeEach(() => {
  let id = 0; class MediaURL extends URL {}
  MediaURL.createObjectURL = vi.fn(() => 'blob:http://localhost/map-' + (++id)); MediaURL.revokeObjectURL = vi.fn()
  vi.stubGlobal('URL', MediaURL); vi.stubGlobal('fetch', vi.fn(async () => new Response('synthetic map bytes', { headers: { 'Content-Type': 'image/png' } })))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })
function fixture(custom?: (url: string, method?: string, body?: unknown) => unknown) {
  const request = vi.fn().mockImplementation(async (url: string, method?: string, body?: unknown) => {
    const result = custom?.(url, method, body); if (result !== undefined) return result
    if (url.endsWith('/options')) return options
    if (url.endsWith('/pond-maps')) return { items: [map], has_more: false, next_cursor: null }
    if (url.endsWith('/pond-maps/map')) return { map, items: [item], latest_job: null }
    if (url.endsWith('/access-url')) return { url: '/api/iot/farm/v1' + url.replace(/\/access-url$/, '/download'), headers: { 'X-Farm-Media-Grant': grant } }
    throw new Error('Unexpected request: ' + url)
  })
  return { request, client: clientFor(request) }
}
async function selectMap() { fireEvent.click(await screen.findByRole('button', { name: /青山基地塘图/ })); await screen.findByAltText('青山基地塘图原图') }

it.each([
  ['CREATE', '确认新建塘档案', true],
  ['CORRECT_CODE', '确认更正塘号', true],
  ['CORRECT_AREA', '确认更正面积', true],
  ['KEEP_EXISTING', '保留原档案', false],
  ['IGNORE', '忽略此项', false],
])('%s成功后仅在塘档案变化时通知父目录', async (decision, button, changed) => {
  const row = { ...item, matched_unit: decision === 'CREATE' ? null : item.matched_unit, allowed_actions: [decision] }
  const h = fixture((url, method) => url.endsWith('/pond-maps/map') ? { map, items: [row], latest_job: null } : url.endsWith('/resolve') && method === 'POST' ? { item: row } : undefined)
  const onSaved = vi.fn()
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" onSaved={onSaved} />); await selectMap()
  fireEvent.click(screen.getByRole('button', { name: decision === 'CREATE' ? /0034 原识别 24亩 待核对/ : /0034 22 亩 待核对/ }))
  if (decision === 'CREATE') fireEvent.change(screen.getByLabelText('核对所属管理组'), { target: { value: 'group' } })
  if (decision === 'CORRECT_CODE') fireEvent.change(screen.getByLabelText('核对塘号'), { target: { value: '0035' } })
  fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '核对原图后确认' } })
  expect(onSaved).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: String(button) }))
  await screen.findByText('核对结果已保存。')
  await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(changed ? 1 : 0))
})

it('未知建塘回执不通知父目录，原命令确认成功后才通知一次', async () => {
  const row = { ...item, matched_unit: null, allowed_actions: ['CREATE'] }
  let attempts = 0
  const h = fixture((url, method) => {
    if (url.endsWith('/pond-maps/map')) return { map, items: [row], latest_job: null }
    if (url.endsWith('/resolve') && method === 'POST') { if (++attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '断线'); return { item: row } }
  })
  const onSaved = vi.fn()
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" onSaved={onSaved} />); await selectMap()
  fireEvent.click(screen.getByRole('button', { name: /0034 原识别 24亩 待核对/ }))
  fireEvent.change(screen.getByLabelText('核对所属管理组'), { target: { value: 'group' } }); fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '原图确认' } })
  fireEvent.click(screen.getByRole('button', { name: '确认新建塘档案' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试' })
  expect(onSaved).not.toHaveBeenCalled(); expect(screen.getByLabelText('核对原因')).toHaveValue('原图确认')
  fireEvent.click(retry); await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))
  const writes = h.request.mock.calls.filter(([url]) => url.endsWith('/resolve'))
  expect(writes).toHaveLength(2); expect(writes[1][2]).toEqual(writes[0][2])
})

it('确认后整图新回执更新另一同号候选的匹配，保留其未提交面积与原因', async () => {
  const first = { ...item, matched_unit: null, reason_codes: [], allowed_actions: ['CREATE'] }
  const second = { ...first, item_id: 'same-code-second', area_text: '26亩', area_value: '26' }
  const created = { unit_id: 'new-unit', code: '0034', area_value: '24', area_unit: '亩', version: 1 }
  let confirmed = false
  const h = fixture((url, method) => {
    if (url.endsWith('/pond-maps/map')) return { map: { ...map, default_group_id: 'group' }, items: confirmed ? [{ ...first, state: 'CREATED', matched_unit: created, allowed_actions: [] }, { ...second, matched_unit: created, allowed_actions: ['CORRECT_AREA', 'KEEP_EXISTING', 'IGNORE'] }] : [first, second], latest_job: null }
    if (url.endsWith('/resolve') && method === 'POST') { confirmed = true; return { item: { ...first, state: 'CREATED', matched_unit: created } } }
  })
  const saved = vi.fn(), pending = vi.fn()
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" onSaved={saved} onPendingChange={pending} />); await selectMap()
  fireEvent.click(screen.getByRole('button', { name: /0034 原识别 26亩 待核对/ })); fireEvent.change(screen.getByLabelText('核对面积'), { target: { value: '27' } }); fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '另一项尚待人工核对' } })
  fireEvent.click(screen.getByRole('button', { name: /0034 原识别 24亩 待核对/ })); fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '确认第一项原图' } }); fireEvent.click(screen.getByRole('button', { name: '确认新建塘档案' }))
  await screen.findByText('0034 · 已建档'); expect(saved).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('button', { name: /0034 24 亩 待核对/ }))
  expect(screen.getByText('当前档案：0034 · 24 亩')).toBeVisible(); expect(screen.getByLabelText('核对面积')).toHaveValue('27'); expect(screen.getByLabelText('核对原因')).toHaveValue('另一项尚待人工核对')
  expect(screen.getByRole('button', { name: '保留原档案' })).toBeEnabled(); expect(screen.queryByRole('button', { name: '确认新建塘档案' })).not.toBeInTheDocument(); expect(pending).toHaveBeenLastCalledWith(true)
  expect(h.request.mock.calls.filter(([url]) => url.endsWith('/resolve'))).toHaveLength(1)
})

it('号标记保留在原文，未建档的编号展示和新建表单采用服务端规范编号', async () => {
  const row = { ...item, code_text: '0034#', normalized_code: '0034', source_text: '0034# 24亩', matched_unit: null, allowed_actions: ['CREATE'], reason_codes: ['RESULT_FORMAT_REQUIRES_REVIEW'] }
  const h = fixture((url, method) => url.endsWith('/pond-maps/map') ? { map, items: [row], latest_job: null } : url.endsWith('/resolve') && method === 'POST' ? { item: { ...row, state: 'CREATED' } } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
  fireEvent.click(screen.getByRole('button', { name: /^0034 原识别 24亩 待核对$/ }))
  expect(screen.getByLabelText('核对塘号')).toHaveValue('0034')
  fireEvent.click(screen.getByText('原图识别依据'))
  expect(screen.getByText('原识别文字：0034# 24亩')).toBeVisible()
  expect(screen.getByText('识别信息不完整，需核对')).toBeVisible()
  fireEvent.change(screen.getByLabelText('核对所属管理组'), { target: { value: 'group' } })
  fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '核对原图编号与面积' } })
  fireEvent.click(screen.getByRole('button', { name: '确认新建塘档案' }))
  await waitFor(() => expect(h.request).toHaveBeenCalledWith('/organizations/A/pond-map-items/item/resolve', 'POST', expect.objectContaining({ code: '0034', decision: 'CREATE' }), expect.any(AbortSignal)))
  expect(row.code_text).toBe('0034#')
})

it('未知识别和档案状态显示中文，用户塘号中的字母保持原样', async () => {
  const job = { job_id: 'job', map_id: 'map', state: 'NEW_JOB_STATE', version: 1 }
  const h = fixture(url => url.endsWith('/pond-maps') ? { items: [{ ...map, latest_job: job }], has_more: false, next_cursor: null } : url.endsWith('/pond-maps/map') ? { map, latest_job: job, items: [{ ...item, state: 'NEW_ITEM_STATE', matched_unit: { ...item.matched_unit, code: 'A-0034' } }] } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
  fireEvent.click(screen.getByRole('button', { name: /A-0034 22 亩 档案状态待核对/ }))
  expect(screen.getByText('当前档案：A-0034 · 22 亩')).toBeVisible()
  expect(screen.getAllByText(/识别状态待核对/).length).toBeGreaterThan(0)
  expect(screen.queryByText(/NEW_JOB_STATE|NEW_ITEM_STATE/)).not.toBeInTheDocument()
})

it('同公司只读成员可看原图、塘号面积，完全不读取生产或传感器', async () => {
  const h = fixture(url => url.endsWith('/options') ? { ...options, capabilities: { upload: false, analyze: false, resolve: false, create_unit: false, provider_configured: false } } : url.endsWith('/pond-maps/map') ? { map, items: [{ ...item, allowed_actions: [] }], latest_job: null } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
  fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ }))
  expect(screen.getByText('当前档案：0034 · 22 亩')).toBeVisible()
  expect(screen.getByText('当前仅可查看')).toBeVisible(); expect(screen.queryByLabelText('核对原因')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '保存基地图' })).not.toBeInTheDocument()
  expect(h.request.mock.calls.every(([url]) => !/workspace|production|telemetry|alerts|units\//.test(url))).toBe(true)
  expect(screen.getByAltText('青山基地塘图原图').getAttribute('src')).toMatch(/^blob:/)
})
it('面积冲突先显示原档案，显式核对才携带双版本和原因提交', async () => {
  const h = fixture((url, method) => url.endsWith('/resolve') && method === 'POST' ? { item: { ...item, state: 'CORRECTED', version: 3 } } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ }))
  expect(h.request.mock.calls.some(([url]) => url.endsWith('/resolve'))).toBe(false)
  expect(screen.getByText('当前档案：0034 · 22 亩')).toBeVisible(); expect(screen.getByLabelText('核对塘号')).toHaveAttribute('readonly'); expect(screen.getByRole('link', { name: '放大原图' })).toHaveAttribute('rel', 'noreferrer')
  fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '核对新测量面积' } }); fireEvent.click(screen.getByRole('button', { name: '确认更正面积' }))
  await waitFor(() => expect(h.request).toHaveBeenCalledWith('/organizations/A/pond-map-items/item/resolve', 'POST', expect.objectContaining({ expected_version: 2, expected_unit_version: 7, decision: 'CORRECT_AREA', area_value: '24', area_unit: '亩', reason: '核对新测量面积' }), expect.any(AbortSignal)))
})
it('未配置真实模型时保存图片与识别分开，不能显示伪成功', async () => {
  const h = fixture(url => url.endsWith('/options') ? { ...options, capabilities: { ...options.capabilities, provider_configured: false } } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
  expect(screen.getByRole('button', { name: '识别塘号与面积' })).toBeDisabled()
  expect(screen.getByText(/识别服务尚未配置/)).toBeVisible(); expect(screen.getByRole('button', { name: '测试选择已校验图片' })).toBeEnabled()
  expect(h.request.mock.calls.some(([url]) => url.includes('analysis-jobs'))).toBe(false)
})
it.each([
  { name: '识别服务未配置', analyze: true, provider_configured: false },
  { name: '成员无识别权限', analyze: false, provider_configured: true },
])('无识别任务的塘图在$name时显示中性空状态', async ({ analyze, provider_configured }) => {
  const h = fixture(url => url.endsWith('/options') ? { ...options, capabilities: { ...options.capabilities, analyze, provider_configured } } : url.endsWith('/pond-maps/map') ? { map, items: [], latest_job: null } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
  expect(screen.getByText('暂无塘号与面积')).toBeVisible()
  expect(screen.queryByText('点击“识别塘号与面积”开始')).not.toBeInTheDocument()
  if (analyze) expect(screen.getByRole('button', { name: '识别塘号与面积' })).toBeDisabled()
  else expect(screen.queryByRole('button', { name: '识别塘号与面积' })).not.toBeInTheDocument()
  expect(h.request.mock.calls.some(([url]) => url.includes('analysis-jobs'))).toBe(false)
})
it('不确定的分析请求只能用相同command及payload重试，不能重开付费任务', async () => {
  let attempts = 0
  const h = fixture((url, method) => {
    if (url.endsWith('/analysis-jobs') && method === 'POST') { attempts++; if (attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '连接中断'); return { job_id: 'job', map_id: 'map', state: 'QUEUED', version: 1 } }
  })
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: '识别塘号与面积' }))
  fireEvent.click(await screen.findByRole('button', { name: '用原操作重试' }))
  await waitFor(() => expect(attempts).toBe(2))
  const posts = h.request.mock.calls.filter(([url]) => url.endsWith('/analysis-jobs')); expect(posts[0][2]).toEqual(posts[1][2]); expect(posts[0][2].client_command_id).toBeTruthy()
})
it('未知供应商结果不提供重新调用按钮；目录分页能够载入后续图', async () => {
  const h = fixture(url => url.endsWith('/pond-maps') ? { items: [map], has_more: true, next_cursor: 'next' } : url.includes('?cursor=next') ? { items: [{ ...map, map_id: 'second', title: '后页基地图' }], has_more: false, next_cursor: null } : url.endsWith('/pond-maps/map') ? { map, items: [item], latest_job: { job_id: 'job', map_id: 'map', state: 'UNKNOWN', version: 2 } } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
  expect(screen.getByText('未取得可用识别结果')).toBeVisible(); expect(screen.queryByRole('button', { name: '识别塘号与面积' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '更多基地图' })); expect(await screen.findByRole('button', { name: /后页基地图/ })).toBeVisible()
})
it('切公司后不展示旧图及迟到签链，拒绝外站媒体地址', async () => {
  let finish!: (value: unknown) => void
  const h = fixture(url => url === '/organizations/A/pond-maps/map' ? new Promise(resolve => { finish = resolve }) : url === '/organizations/B/pond-maps' ? { items: [], has_more: false, next_cursor: null } : undefined)
  const view = render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />)
  fireEvent.click(await screen.findByRole('button', { name: /青山基地塘图/ }))
  view.rerender(<FarmPondMaps userId="actor-a" client={h.client} company="B" />); await screen.findByText('还没有基地图')
  await act(async () => finish({ map, items: [item], latest_job: null }))
  expect(screen.queryByText('0034')).not.toBeInTheDocument(); expect(screen.queryByAltText('青山基地塘图原图')).not.toBeInTheDocument()
  expect(h.request.mock.calls.some(([url]) => url === '/organizations/A/media/asset/access-url')).toBe(false)
})
it('未知公司切换晚图不会替换当前图，外站私链不能被加载', async () => {
  const h = fixture(url => url.endsWith('/access-url') ? { url: 'https://external.invalid/private/photo' } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); fireEvent.click(await screen.findByRole('button', { name: /青山基地塘图/ }))
  expect(await screen.findByRole('alert')).toHaveTextContent('文件访问地址不属于当前业务服务')
  expect(screen.queryByAltText('青山基地塘图原图')).not.toBeInTheDocument()
})
it('真实后台409保留输入、阻止以旧版本再次更正，重新读取后恢复核对', async () => {
  const h = fixture((url, method) => { if (url.endsWith('/resolve') && method === 'POST') throw new AdminRequestError('VERSION_CONFLICT', undefined, '版本冲突') })
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ }))
  fireEvent.change(screen.getByLabelText('核对面积'), { target: { value: '25' } }); fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '现场确认' } }); fireEvent.click(screen.getByRole('button', { name: '确认更正面积' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('塘号已占用，或资料有更新'); expect(screen.getByLabelText('核对面积')).toHaveValue('25'); expect(screen.getByRole('button', { name: '确认更正面积' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重新读取结果' })); await waitFor(() => expect(screen.getByLabelText('核对面积')).toHaveValue('25'))
  expect(screen.getByLabelText('核对原因')).toHaveValue('现场确认')
  await waitFor(() => expect(screen.getByRole('button', { name: '确认更正面积' })).toBeEnabled())
})
it('空塘号候选保留原文并允许补齐，不能因null崩溃', async () => {
  const h = fixture(url => url.endsWith('/pond-maps/map') ? { map, items: [{ ...item, code_text: null, area_text: null, matched_unit: null, allowed_actions: ['CREATE', 'IGNORE'] }], latest_job: null } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: /塘号待核对 面积待核对/ }))
  expect(screen.getByLabelText('核对塘号')).toHaveValue(''); expect(screen.getByRole('button', { name: '确认新建塘档案' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('核对塘号'), { target: { value: '0035' } }); fireEvent.change(screen.getByLabelText('核对所属管理组'), { target: { value: 'group' } }); fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '人工核对原图' } })
  expect(screen.getByRole('button', { name: '确认新建塘档案' })).toBeEnabled()
})
it('真实后台403清旧图和所有编辑入口，不进入原命令无限重试', async () => {
  const h = fixture((url, method) => { if (url.endsWith('/resolve') && method === 'POST') throw new AdminRequestError('SCOPE_FORBIDDEN', undefined, '权限已撤销') })
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ }))
  fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '核对' } }); fireEvent.click(screen.getByRole('button', { name: '保留原档案' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('操作权限')
  expect(screen.queryByRole('button', { name: '用原操作重试' })).not.toBeInTheDocument(); expect(screen.queryByAltText('青山基地塘图原图')).not.toBeInTheDocument(); expect(screen.queryByLabelText('核对原因')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '重新读取塘图权限' })).toBeEnabled()
})
it('重新读取时的迟到结果不覆盖后来选择的另一项及编辑', async () => {
  let resolve!: (value: unknown) => void, reads = 0
  const second = { ...item, item_id: 'second', code_text: '0035', area_text: '28亩', area_value: '28', matched_unit: { ...item.matched_unit, unit_id: 'second-unit', code: '0035' } }
  const h = fixture(url => { if (url.endsWith('/pond-maps/map')) { reads++; if (reads === 2) return new Promise(done => { resolve = done }); return { map, items: [item, second], latest_job: null } } })
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ }))
  fireEvent.click(screen.getByRole('button', { name: '重新读取结果' })); fireEvent.click(screen.getByRole('button', { name: /0035 22 亩 待核对/ }))
  fireEvent.change(screen.getByLabelText('核对面积'), { target: { value: '29' } }); fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '第二塘核对' } })
  await act(async () => resolve({ map, items: [item, second], latest_job: null }))
  expect(screen.getByLabelText('核对塘号')).toHaveValue('0035'); expect(screen.getByLabelText('核对面积')).toHaveValue('29'); expect(screen.getByLabelText('核对原因')).toHaveValue('第二塘核对')
})
it('重新读取或签图失权也移除当前公司读副本', async () => {
  let reads = 0
  const h = fixture(url => { if (url.endsWith('/pond-maps/map')) { reads++; if (reads === 2) throw new AdminRequestError('AUTH_REQUIRED'); return { map, items: [item], latest_job: null } } })
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: '重新读取结果' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('会话已失效'); expect(screen.queryByAltText('青山基地塘图原图')).not.toBeInTheDocument(); expect(screen.queryByText('0034')).not.toBeInTheDocument()
})
it.each(['AUTH_REQUIRED', 'SCOPE_FORBIDDEN'])('分页%s也清除原图、目录和写入口', async code => {
  const h = fixture(url => { if (url.endsWith('/pond-maps')) return { items: [map], has_more: true, next_cursor: 'next' }; if (url.includes('?cursor=next')) throw new AdminRequestError(code) })
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: '更多基地图' }))
  await screen.findByRole('alert'); expect(screen.queryByAltText('青山基地塘图原图')).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '保存基地图' })).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: /青山基地塘图/ })).not.toBeInTheDocument()
})

it('保留原档案仍携带静态塘版本CAS，不要求面积写权限',async()=>{
 const h=fixture((url,method)=>url.endsWith('/pond-maps/map')?{map,items:[{...item,allowed_actions:['KEEP_EXISTING']}],latest_job:null}:url.endsWith('/resolve')&&method==='POST'?{item:{...item,state:'KEPT_EXISTING'}}:undefined)
 render(<FarmPondMaps userId="actor-a" client={h.client} company="A"/>);await selectMap();fireEvent.click(screen.getByRole('button',{name:/0034 22 亩 待核对/}));expect(screen.queryByLabelText('核对面积')).not.toBeInTheDocument()
 fireEvent.change(screen.getByLabelText('核对原因'),{target:{value:'原档案正确'}});fireEvent.click(screen.getByRole('button',{name:'保留原档案'}))
 await waitFor(()=>expect(h.request).toHaveBeenCalledWith('/organizations/A/pond-map-items/item/resolve','POST',expect.objectContaining({decision:'KEEP_EXISTING',expected_unit_version:7,expected_version:2}),expect.any(AbortSignal)))
})
it.each([false, true])('生产详情入口依服务端当前塘权限%s，不从地图可见推断授权', async canOpen => {
 const h=fixture(url=>url.endsWith('/pond-maps/map')?{map,items:[{...item,can_open_unit:canOpen}],latest_job:null}:undefined),open=vi.fn()
 render(<FarmPondMaps userId="actor-a" client={h.client} company="A" onOpenUnit={open}/>);await selectMap();fireEvent.click(screen.getByRole('button',{name:/0034 22 亩 待核对/}))
 if(canOpen){fireEvent.click(screen.getByRole('button',{name:'查看生产详情'}));expect(open).toHaveBeenCalledWith('unit')}
 else expect(screen.queryByRole('button',{name:'查看生产详情'})).not.toBeInTheDocument()
 expect(h.request.mock.calls.some(([url])=>url.includes('/units/'))).toBe(false)
})
it('待核对原因使用现场可理解的文字，不展示内部代码',async()=>{
 const h=fixture(url=>url.endsWith('/pond-maps/map')?{map,items:[{...item,reason_codes:['DEFAULT_GROUP_REQUIRED','STRUCTURE_TYPE_CONFLICT'],uncertainties:['AREA_UNIT_UNREADABLE']}],latest_job:null}:undefined)
 render(<FarmPondMaps userId="actor-a" client={h.client} company="A"/>);await selectMap();fireEvent.click(screen.getByRole('button',{name:/0034 22 亩 待核对/}))
 expect(screen.getByText(/所属管理组未确定/)).toHaveTextContent('该编号已有其他类型的生产单元');expect(screen.getByText(/识别疑点/)).toHaveTextContent('面积单位不清晰')
 expect(screen.queryByText(/DEFAULT_GROUP_REQUIRED/)).not.toBeInTheDocument()
})
it('风险字段隐藏未知英文并保留中文，真实英文图名塘号和识别原文不翻译', async () => {
  const englishMap = { ...map, title: 'Green Farm Map' }, englishRisk = 'Many pond labels are small and may contain OCR errors.'
  const row = { ...item, code_text: 'A-0034', source_text: 'Original pond A-0034 24mu', matched_unit: { ...item.matched_unit, code: 'A-0034' }, reason_codes: ['DUPLICATE_IMAGE_LOCATION', 'PROVIDER_QUALITY_REQUIRES_REVIEW', 'CROP_COVERAGE_REQUIRES_REVIEW', 'CROP_OWNERSHIP_CONFLICT', 'GLOBAL_UNCERTAINTY_REQUIRES_REVIEW', 'REGION_UNCERTAINTY_REQUIRES_REVIEW', 'UNKNOWN_INTERNAL_CODE', englishRisk, '局部文字偏小，请核对'], uncertainties: ['some lower-case risk', 'constructor', '此处单位模糊，请核对'] }
  const before = JSON.stringify(row)
  const h = fixture(url => url.endsWith('/pond-maps') ? { items: [englishMap], has_more: false, next_cursor: null } : url.endsWith('/pond-maps/map') ? { map: englishMap, items: [row], latest_job: null } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />)
  fireEvent.click(await screen.findByRole('button', { name: /Green Farm Map/ })); await screen.findByAltText('Green Farm Map原图')
  fireEvent.click(screen.getByRole('button', { name: /A-0034 22 亩 待核对/ }))
  expect(screen.getAllByText('Green Farm Map').some(node => node.classList.contains('pond-map-current-title'))).toBe(true)
  expect(screen.queryByRole('heading')).not.toBeInTheDocument()
  expect(screen.getByText('当前档案：A-0034 · 22 亩')).toBeVisible()
  fireEvent.click(screen.getByText('原图识别依据'))
  expect(screen.getByText('原识别文字：Original pond A-0034 24mu')).toBeVisible()
  expect(screen.getByText(/不同塘号的原图位置重复/)).toHaveTextContent('局部文字偏小，请核对')
  expect(screen.getByText(/不同塘号的原图位置重复/)).toHaveTextContent('识别质量待核对')
  expect(screen.getByText(/不同塘号的原图位置重复/)).toHaveTextContent('部分分区未完整识别')
  expect(screen.getByText(/不同塘号的原图位置重复/)).toHaveTextContent('分区边界标签需核对')
  expect(screen.getByText(/不同塘号的原图位置重复/)).toHaveTextContent('整张原图存在识别疑点')
  expect(screen.getByText(/不同塘号的原图位置重复/)).toHaveTextContent('该分区存在识别疑点')
  expect(screen.getByText(/^识别疑点：/)).toHaveTextContent('识别信息待核对 · 识别信息待核对 · 此处单位模糊，请核对')
  expect(screen.queryByText(/Many pond labels|PROVIDER_QUALITY_REQUIRES_REVIEW|CROP_COVERAGE_REQUIRES_REVIEW|CROP_OWNERSHIP_CONFLICT|GLOBAL_UNCERTAINTY_REQUIRES_REVIEW|REGION_UNCERTAINTY_REQUIRES_REVIEW|UNKNOWN_INTERNAL_CODE|some lower-case risk|constructor/)).not.toBeInTheDocument()
  expect(JSON.stringify(row)).toBe(before)
})
it('更正塘号独立授权，不要求面积核对权限，不发送面积或管理组字段',async()=>{
 const h=fixture((url,method)=>url.endsWith('/options')?{...options,capabilities:{...options.capabilities,resolve:false,correct_code:true}}:url.endsWith('/pond-maps/map')?{map,items:[{...item,state:'AUTO_CREATED',allowed_actions:['CORRECT_CODE']}],latest_job:null}:url.endsWith('/resolve')&&method==='POST'?{item:{...item,state:'CORRECTED'}}:undefined)
 render(<FarmPondMaps userId="actor-a" client={h.client} company="A"/>);await selectMap();fireEvent.click(screen.getByRole('button',{name:/0034 22 亩 已建档/}))
 expect(screen.getByLabelText('核对塘号')).not.toHaveAttribute('readonly');expect(screen.queryByLabelText('核对面积')).not.toBeInTheDocument();expect(screen.getByRole('button',{name:'确认更正塘号'})).toBeDisabled()
 fireEvent.change(screen.getByLabelText('核对塘号'),{target:{value:'0036'}});fireEvent.change(screen.getByLabelText('核对原因'),{target:{value:'核对原图后改正编号'}});fireEvent.click(screen.getByRole('button',{name:'确认更正塘号'}))
 await waitFor(()=>expect(h.request).toHaveBeenCalledWith('/organizations/A/pond-map-items/item/resolve','POST',{client_command_id:expect.any(String),expected_version:2,expected_unit_version:7,decision:'CORRECT_CODE',code:'0036',reason:'核对原图后改正编号'},expect.any(AbortSignal)))
})
it('更正后的当前档案编号优先显示，原始OCR编号仍保留对照',async()=>{
 const h=fixture(url=>url.endsWith('/pond-maps/map')?{map,items:[{...item,state:'CORRECTED',matched_unit:{...item.matched_unit,code:'0036',version:8},allowed_actions:[]}],latest_job:null}:undefined)
 render(<FarmPondMaps userId="actor-a" client={h.client} company="A"/>);await selectMap();fireEvent.click(screen.getByRole('button',{name:/0036 22 亩 已更正/}));fireEvent.click(screen.getByText('原图识别依据'));expect(screen.getByText('原识别编号：0034 · 当前档案编号：0036')).toBeVisible();expect(screen.getByText('当前档案：0036 · 22 亩')).toBeVisible();expect(screen.getByText('已关联塘')).toHaveTextContent('1')
})

it.each(['25.500', '0.000'])('面积更正后清单优先当前档案%s，原识别面积保留为辅助依据',async value=>{
 const h=fixture(url=>url.endsWith('/pond-maps/map')?{map,items:[{...item,state:'CORRECTED',matched_unit:{...item.matched_unit,area_value:value,version:8},allowed_actions:[]}],latest_job:null}:undefined)
 render(<FarmPondMaps userId="actor-a" client={h.client} company="A"/>);await selectMap();fireEvent.click(screen.getByRole('button',{name:new RegExp('0034 '+value+' 亩 已更正')}))
 expect(screen.getByText('当前档案：0034 · '+value+' 亩')).toBeVisible();fireEvent.click(screen.getByText('原图识别依据'));expect(screen.getByText('原识别面积：24亩')).toBeVisible()
})

it('格式失败明确显示没有可用结果，不把无条目误写成待核对', async () => {
  const job = { job_id: 'job', map_id: 'map', state: 'UNKNOWN', version: 4, error_code: 'POND_MAP_RESULT_INVALID', status_label: '识别输出未通过校验', status_message: '原图已保存，本次没有可用结果。' }
  const h = fixture(url => url.endsWith('/pond-maps/map') ? { map, items: [], latest_job: job } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
  expect(screen.getByText('识别输出未通过校验')).toBeVisible()
  expect(screen.getByText('原图已保存，本次没有可用结果。')).toBeVisible()
  expect(screen.queryByText('识别结果尚未生成')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '识别塘号与面积' })).not.toBeInTheDocument()
})

it('只读轮询等到候选应用完成，保留原图且不再次发起识别', async () => {
  let polls = 0
  const running = { job_id: 'job', map_id: 'map', state: 'RUNNING', version: 2, apply_state: 'PENDING' }
  const h = fixture(url => url.endsWith('/pond-maps/map') ? { map, items: [], latest_job: running } : url.endsWith('/pond-map-jobs/job') ? { ...running, state: 'SUCCEEDED', version: ++polls + 2, apply_state: polls === 1 ? 'PENDING' : 'REVIEW_REQUIRED', items: polls === 1 ? [] : [item] } : undefined)
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
    await act(async () => { await vi.advanceTimersByTimeAsync(4000) })
    expect(polls).toBe(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(4000) })
    expect(polls).toBe(2)
    expect(screen.getByRole('button', { name: /0034 22 亩 待核对/ })).toBeVisible()
    await act(async () => { await vi.advanceTimersByTimeAsync(8000) })
    expect(polls).toBe(2)
    expect(h.request.mock.calls.filter(([url]) => url.endsWith('/access-url'))).toHaveLength(1)
    expect(h.request.mock.calls.some(([url]) => url.endsWith('/analysis-jobs'))).toBe(false)
  } finally { vi.useRealTimers() }
})

it('旧公司轮询的迟到结果不恢复旧图、条目或写入口', async () => {
  let finish!: (value: unknown) => void
  const running = { job_id: 'job', map_id: 'map', state: 'RUNNING', version: 2 }
  const h = fixture(url => url === '/organizations/A/pond-maps/map' ? { map, items: [], latest_job: running } : url === '/organizations/A/pond-map-jobs/job' ? new Promise(resolve => { finish = resolve }) : url === '/organizations/B/pond-maps' ? { items: [], has_more: false, next_cursor: null } : undefined)
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    const view = render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
    await act(async () => { await vi.advanceTimersByTimeAsync(4000) })
    expect(finish).toBeTypeOf('function')
    await act(async () => { view.rerender(<FarmPondMaps userId="actor-a" client={h.client} company="B" />) })
    await act(async () => finish({ ...running, state: 'SUCCEEDED', items: [item] }))
    expect(screen.queryByAltText('青山基地塘图原图')).not.toBeInTheDocument()
    expect(screen.queryByText('0034')).not.toBeInTheDocument()
  } finally { vi.useRealTimers() }
})


it.each([['QUEUED', 'PENDING'], ['SUCCEEDED', 'PENDING']])('持续%s/%s只读进度达到上限后停止，手动读取才重新观察', async (state, apply_state) => {
  let polls = 0
  const pending = { job_id: 'job', map_id: 'map', state, apply_state, version: 2 }
  const h = fixture(url => url.endsWith('/pond-maps/map') ? { map, items: [], latest_job: pending } : url.endsWith('/pond-map-jobs/job') ? (++polls, { ...pending, items: [] }) : undefined)
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
    for (let i = 0; i < 180; i++) await act(async () => { await vi.advanceTimersByTimeAsync(4000) })
    expect(polls).toBe(180)
    expect(screen.getByRole('alert')).toHaveTextContent('已暂停自动刷新')
    await act(async () => { await vi.advanceTimersByTimeAsync(12000) })
    expect(polls).toBe(180)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新读取结果' })) })
    await act(async () => { await vi.advanceTimersByTimeAsync(4000) })
    expect(polls).toBe(181)
    expect(h.request.mock.calls.some(([url]) => url.endsWith('/analysis-jobs'))).toBe(false)
  } finally { vi.useRealTimers() }
})

it.each([['group', 'group'], ['other-base-group', ''], ['deleted-group', '']])('仅预填本图仍在当前基地目录中的管理组%s', async (default_group_id, expected) => {
  const row = { ...item, matched_unit: null, allowed_actions: ['CREATE'] }
  const h = fixture(url => url.endsWith('/options') ? { ...options, groups: [...options.groups, { group_id: 'other-base-group', station_id: 'other-base', name: '别处管理组' }] } : url.endsWith('/pond-maps/map') ? { map: { ...map, default_group_id }, items: [row], latest_job: null } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: /0034 原识别 24亩 待核对/ }))
  expect(screen.getByLabelText('核对所属管理组')).toHaveValue(expected)
  expect(h.request.mock.calls.some(([url]) => url.endsWith('/resolve'))).toBe(false)
})

it('核对成功才提供下一项，显式点击只切换草稿，管理组沿用当前图且不自动确认', async () => {
  const rows = [{ ...item, matched_unit: null, allowed_actions: ['CREATE'], reason_codes: [] }, { ...item, item_id: 'next-item', code_text: '0035', area_value: '28', area_text: '28亩', matched_unit: null, allowed_actions: ['CREATE'], reason_codes: [] }]
  let confirmed = false
  const h = fixture((url, method) => {
    if (url.endsWith('/resolve') && method === 'POST') { confirmed = true; return { item: { ...rows[0], state: 'CREATED', version: 3 } } }
    if (url.endsWith('/pond-maps/map')) return { map: { ...map, default_group_id: 'group' }, items: confirmed ? [{ ...rows[0], state: 'CREATED', allowed_actions: [] }, rows[1]] : rows, latest_job: null }
  })
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: /0034 原识别 24亩 待核对/ }))
  expect(screen.queryByRole('button', { name: '下一项待核对' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '已逐项查看原图' } }); fireEvent.click(screen.getByRole('button', { name: '确认新建塘档案' }))
  const next = await screen.findByRole('button', { name: '下一项待核对' })
  expect(screen.getByText('0034 · 已建档')).toBeVisible(); expect(h.request.mock.calls.filter(([url]) => url.endsWith('/resolve'))).toHaveLength(1)
  fireEvent.click(next)
  expect(screen.getByLabelText('核对塘号')).toHaveValue('0035'); expect(screen.getByLabelText('核对面积')).toHaveValue('28'); expect(screen.getByLabelText('核对所属管理组')).toHaveValue('group'); expect(screen.getByLabelText('核对原因')).toHaveValue('')
  expect(h.request.mock.calls.filter(([url]) => url.endsWith('/resolve'))).toHaveLength(1)
  expect(screen.getByRole('region', { name: '核对塘档案' }).parentElement).toBe(screen.getByRole('region', { name: '塘号与面积' }).parentElement)
})

it('切候选和切图后保留各自未提交内容，不会把第一项的更正带给第二项', async () => {
  const second = { ...item, item_id: 'second', code_text: '0035', area_value: '28', matched_unit: { ...item.matched_unit, code: '0035' } }, other = { ...map, map_id: 'other-map', title: '另一张基地图' }
  const h = fixture(url => url.endsWith('/pond-maps') ? { items: [map, other], has_more: false, next_cursor: null } : url.endsWith('/pond-maps/map') ? { map, items: [item, second], latest_job: null } : url.endsWith('/pond-maps/other-map') ? { map: other, items: [], latest_job: null } : undefined)
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ }))
  fireEvent.change(screen.getByLabelText('核对面积'), { target: { value: '25' } }); fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '第一项尚未提交' } })
  fireEvent.click(screen.getByRole('button', { name: /0035 22 亩 待核对/ })); expect(screen.getByLabelText('核对面积')).toHaveValue('28'); expect(screen.getByLabelText('核对原因')).toHaveValue('')
  fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '第二项尚未提交' } })
  fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ })); expect(screen.getByLabelText('核对面积')).toHaveValue('25'); expect(screen.getByLabelText('核对原因')).toHaveValue('第一项尚未提交')
  fireEvent.click(screen.getByRole('button', { name: /另一张基地图/ })); await screen.findByAltText('另一张基地图原图')
  await selectMap(); fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ })); expect(screen.getByLabelText('核对面积')).toHaveValue('25'); expect(screen.getByLabelText('核对原因')).toHaveValue('第一项尚未提交')
  fireEvent.click(screen.getByRole('button', { name: /0035 22 亩 待核对/ })); expect(screen.getByLabelText('核对原因')).toHaveValue('第二项尚未提交')
  expect(h.request.mock.calls.some(([url]) => url.endsWith('/resolve'))).toBe(false)
})

it('塘图未保存核对锁父导航，明确放弃才恢复原候选且不写业务数据', async () => {
  const h = fixture(), pending = vi.fn()
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" onPendingChange={pending} />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ }))
  expect(pending).toHaveBeenLastCalledWith(false)
  fireEvent.change(screen.getByLabelText('核对面积'), { target: { value: '25' } }); expect(pending).toHaveBeenLastCalledWith(true)
  fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '未提交内容' } }); fireEvent.click(screen.getByRole('button', { name: '放弃未保存核对' }))
  expect(pending).toHaveBeenLastCalledWith(false); expect(screen.getByLabelText('核对面积')).toHaveValue('24'); expect(screen.getByLabelText('核对原因')).toHaveValue('')
  expect(h.request.mock.calls.some(([url]) => url.endsWith('/resolve'))).toBe(false)
})

it('未知核对和冲突不跳到下一项，父级在未知结果与上传期间保持锁定并在卸载释放', async () => {
  const pending = vi.fn()
  const h = fixture((url, method) => { if (url.endsWith('/resolve') && method === 'POST') throw new FarmRequestError('NETWORK_UNAVAILABLE', '连接中断') })
  const view = render(<FarmPondMaps userId="actor-a" client={h.client} company="A" onPendingChange={pending} />); await selectMap()
  fireEvent.click(screen.getByRole('button', { name: '测试上传开始' })); expect(pending).toHaveBeenLastCalledWith(true)
  fireEvent.click(screen.getByRole('button', { name: '测试上传结束' })); expect(pending).toHaveBeenLastCalledWith(false)
  fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ })); fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '查看原图后确认' } }); fireEvent.click(screen.getByRole('button', { name: '保留原档案' }))
  await screen.findByRole('button', { name: '用原操作重试' }); expect(pending).toHaveBeenLastCalledWith(true)
  expect(screen.getByRole('button', { name: '放弃未保存核对' })).toBeDisabled()
  expect(screen.getByRole('button', { name: /青山基地塘图/ })).toBeDisabled(); expect(screen.queryByRole('button', { name: '下一项待核对' })).not.toBeInTheDocument()
  view.unmount(); expect(pending).toHaveBeenLastCalledWith(false)
})

it('识别未知后401隐藏私图并保留原命令，同actor恢复权限后仍只重试原任务', async () => {
  let attempts = 0, actor = 'actor-b', canAnalyze = false
  const h = fixture((url, method) => {
    if (url.endsWith('/bootstrap')) return { organization: { organization_id: 'A' }, member: { user_id: actor, permissions: canAnalyze ? ['pond_maps.analyze'] : [] } }
    if (url.endsWith('/options')) return { ...options, capabilities: { ...options.capabilities, analyze: canAnalyze } }
    if (url.endsWith('/analysis-jobs') && method === 'POST') { if (++attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '断线'); if (attempts === 2) throw new FarmRequestError('HTTP_401', '会话过期', 401); return { job_id: 'original-job', map_id: 'map', state: 'QUEUED', version: 1 } }
  })
  canAnalyze = true
  const pending = vi.fn(); render(<FarmPondMaps userId="actor-a" client={h.client} company="A" onPendingChange={pending} />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: '识别塘号与面积' })); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试' })); await screen.findByRole('button', { name: '重新读取塘图权限' })
  expect(screen.queryByAltText('青山基地塘图原图')).not.toBeInTheDocument(); expect(screen.getByRole('button', { name: '用原操作重试' })).toBeDisabled(); expect(pending).toHaveBeenLastCalledWith(true)
  fireEvent.click(screen.getByRole('button', { name: '重新读取塘图权限' })); await screen.findByText('登录身份已变化，请恢复原账号后核对本次塘图操作。'); expect(attempts).toBe(2)
  actor = 'actor-a'; canAnalyze = false; fireEvent.click(screen.getByRole('button', { name: '重新读取塘图权限' })); await screen.findByText('原操作权限尚未恢复，原请求已保留。'); expect(screen.getByRole('button', { name: '用原操作重试' })).toBeDisabled()
  canAnalyze = true; fireEvent.click(screen.getByRole('button', { name: '重新读取塘图权限' })); await waitFor(() => expect(screen.getByRole('button', { name: '用原操作重试' })).toBeEnabled()); expect(attempts).toBe(2)
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试' })); await screen.findByText('已加入识别队列。')
  const writes = h.request.mock.calls.filter(([url]) => url.endsWith('/analysis-jobs')); expect(writes).toHaveLength(3); expect(writes[0][2]).toEqual(writes[1][2]); expect(writes[0][2]).toEqual(writes[2][2]); expect(pending).toHaveBeenLastCalledWith(false)
})

it('读取塘图403只隐藏服务器资料，多个本地草稿仍保留且明确放弃才解除父锁', async () => {
  let denied = false
  const second = { ...item, item_id: 'second', code_text: '0035', matched_unit: { ...item.matched_unit, code: '0035' } }
  const h = fixture(url => { if (url.endsWith('/pond-maps/map')) { if (denied) throw new FarmRequestError('SCOPE_FORBIDDEN', '权限变化', 403); return { map, items: [item, second], latest_job: null } } })
  const pending = vi.fn(); render(<FarmPondMaps userId="actor-a" client={h.client} company="A" onPendingChange={pending} />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ })); fireEvent.change(screen.getByLabelText('核对面积'), { target: { value: '25' } }); fireEvent.click(screen.getByRole('button', { name: /0035 22 亩 待核对/ })); fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '未提交' } })
  denied = true; fireEvent.click(screen.getByRole('button', { name: '重新读取结果' })); await screen.findByRole('button', { name: '重新读取塘图权限' })
  expect(screen.queryByAltText('青山基地塘图原图')).not.toBeInTheDocument(); expect(screen.queryByLabelText('核对原因')).not.toBeInTheDocument(); expect(screen.getByText('未保存核对 2 项')).toBeVisible(); expect(pending).toHaveBeenLastCalledWith(true)
  fireEvent.click(screen.getByRole('button', { name: '放弃未保存核对' })); expect(pending).toHaveBeenLastCalledWith(false); expect(h.request.mock.calls.some(([url]) => url.endsWith('/resolve'))).toBe(false)
})

it('核对未知后403仍保存冻结item和双版本，恢复后重试不依赖已清掉的当前详情', async () => {
  let attempts = 0
  const h = fixture((url, method) => {
    if (url.endsWith('/bootstrap')) return { organization: { organization_id: 'A' }, member: { user_id: 'actor-a', permissions: ['pond_maps.resolve'] } }
    if (url.endsWith('/resolve') && method === 'POST') { if (++attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '断线'); if (attempts === 2) throw new FarmRequestError('HTTP_403', '权限撤销', 403); return { item: { ...item, state: 'KEPT_EXISTING' } } }
  })
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap(); fireEvent.click(screen.getByRole('button', { name: /0034 22 亩 待核对/ })); fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '保持原资料' } }); fireEvent.click(screen.getByRole('button', { name: '保留原档案' })); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试' })); await screen.findByRole('button', { name: '重新读取塘图权限' })
  expect(screen.getByRole('button', { name: '放弃未保存核对' })).toBeDisabled(); fireEvent.click(screen.getByRole('button', { name: '重新读取塘图权限' })); await waitFor(() => expect(screen.getByRole('button', { name: '用原操作重试' })).toBeEnabled()); fireEvent.click(screen.getByRole('button', { name: '用原操作重试' })); await screen.findByText('核对结果已保存。')
  const writes = h.request.mock.calls.filter(([url]) => url.endsWith('/resolve')); expect(writes).toHaveLength(3); expect(writes[0][2]).toEqual(writes[1][2]); expect(writes[0][2]).toEqual(writes[2][2]); expect(writes[2][2]).toMatchObject({ expected_version: 2, expected_unit_version: 7, decision: 'KEEP_EXISTING' })
})

it('只释放本组件原图副本：刷新替换、撤权和卸载均回收', async () => {
  const h = fixture(), view = render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />)
  await selectMap(); const first = screen.getByAltText('青山基地塘图原图').getAttribute('src')!
  fireEvent.click(screen.getByRole('button', { name: '重新读取结果' }))
  await waitFor(() => expect(screen.getByAltText('青山基地塘图原图').getAttribute('src')).not.toBe(first))
  expect(URL.revokeObjectURL).toHaveBeenCalledWith(first)
  const second = screen.getByAltText('青山基地塘图原图').getAttribute('src')!
  act(() => window.dispatchEvent(new Event('huahai-permissions-changed')))
  expect(screen.queryByAltText('青山基地塘图原图')).not.toBeInTheDocument(); expect(URL.revokeObjectURL).toHaveBeenCalledWith(second)
  fireEvent.click(screen.getByRole('button', { name: '重新读取结果' })); await screen.findByAltText('青山基地塘图原图')
  const last = screen.getByAltText('青山基地塘图原图').getAttribute('src')!
  view.unmount(); expect(URL.revokeObjectURL).toHaveBeenCalledWith(last)
})
it('跨公司后迟到的已下载Blob立即回收，不复活旧图', async () => {
  const h = fixture(url => url === '/organizations/B/pond-maps' ? { items: [], has_more: false, next_cursor: null } : undefined)
  let finish!: (url: string) => void
  vi.spyOn(h.client, 'mediaUrl').mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const view = render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />)
  fireEvent.click(await screen.findByRole('button', { name: /青山基地塘图/ })); await waitFor(() => expect(finish).toBeTypeOf('function'))
  view.rerender(<FarmPondMaps userId="actor-a" client={h.client} company="B" />); await screen.findByText('还没有基地图')
  await act(async () => finish('blob:http://localhost/late-company-a'))
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:http://localhost/late-company-a'); expect(screen.queryByAltText('青山基地塘图原图')).not.toBeInTheDocument()
})
it('仅原图授权过期或无效时仍可读取当前目录，不误报整页权限撤销', async () => {
  const h = fixture(); vi.spyOn(h.client, 'mediaUrl').mockRejectedValue(new FarmRequestError('MEDIA_ACCESS_INVALID', '文件访问授权无效，请重新读取', 403))
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); fireEvent.click(await screen.findByRole('button', { name: /青山基地塘图/ }))
  expect(await screen.findByRole('alert')).toHaveTextContent('文件访问授权无效'); expect(screen.getByRole('button', { name: /青山基地塘图/ })).toBeVisible()
  expect(screen.getByRole('button', { name: '识别塘号与面积' })).toBeEnabled()
})
it('待核对在前、每页 20 项；翻页筛选轮询都不丢草稿也不跳页，点地图能翻到那一行', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    const running = { job_id: 'job', map_id: 'map', state: 'RUNNING', version: 1 }
    const rows = Array.from({ length: 50 }, (_, index) => ({ ...item, item_id: 'i' + index, code_text: 'P' + index, matched_unit: null, allowed_actions: ['CREATE'], state: index < 5 ? 'AUTO_CREATED' : 'NEEDS_REVIEW', bbox: [index / 100, 0.1, index / 100 + 0.01, 0.2] }))
    let polls = 0
    const h = fixture(url => url.endsWith('/pond-maps/map') ? { map, items: rows, latest_job: running } : url.endsWith('/pond-map-jobs/job') ? (++polls, { ...running, items: rows.map(row => ({ ...row })) }) : undefined)
    const { container } = render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
    const shown = () => [...container.querySelectorAll('.pond-map-row strong')].map(node => node.textContent)
    expect(shown()).toHaveLength(20); expect(shown()[0]).toBe('P5')
    fireEvent.click(screen.getByRole('button', { name: /^P6 / })); fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '写到一半' } })
    fireEvent.click(screen.getByRole('button', { name: '第 3 页' })); expect(shown().at(-1)).toBe('P4')
    await act(async () => { await vi.advanceTimersByTimeAsync(4100) })
    expect(polls).toBe(1); expect(shown().at(-1)).toBe('P4'); expect(screen.getByLabelText('核对原因')).toHaveValue('写到一半')
    const box = [...container.querySelectorAll('.pond-map-image rect')].find(node => node.textContent === 'P30')!
    fireEvent.click(box); expect(shown()).toContain('P30'); expect(screen.getByRole('button', { name: /^P30 / })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(screen.getByRole('radio', { name: /^已核对/ })); expect(shown()).toHaveLength(5)
    fireEvent.click(screen.getByRole('button', { name: '回到 P6' }))
    expect(shown()).toContain('P6'); expect(screen.getByLabelText('核对原因')).toHaveValue('写到一半')
  } finally { vi.useRealTimers() }
})
it('下一项待核对在别的页时翻过去', async () => {
  const rows = Array.from({ length: 30 }, (_, index) => ({ ...item, item_id: 'i' + index, code_text: 'P' + index, matched_unit: null, allowed_actions: ['CREATE', 'IGNORE'] }))
  let done = false
  const items = () => done ? rows.map((row, index) => index === 25 ? { ...row, state: 'IGNORED', allowed_actions: [] } : row) : rows
  const h = fixture((url, method) => { if (url.endsWith('/resolve') && method === 'POST') { done = true; return { item: { ...rows[25], state: 'IGNORED' } } } if (url.endsWith('/pond-maps/map')) return { map, items: items(), latest_job: null } })
  render(<FarmPondMaps userId="actor-a" client={h.client} company="A" />); await selectMap()
  fireEvent.click(screen.getByRole('button', { name: '第 2 页' })); fireEvent.click(screen.getByRole('button', { name: /^P25 / }))
  fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '不是塘' } }); fireEvent.click(screen.getByRole('button', { name: '忽略此项' }))
  fireEvent.click(await screen.findByRole('button', { name: '下一项待核对' }))
  expect(screen.getByRole('button', { name: /^P0 / })).toHaveAttribute('aria-pressed', 'true')
})
