// 探头型号：公司提的在最上面，处理完公司能选到；补名单资料；新增走 上传 → 核对 → 发布，试读先选盒子。
import { webcrypto } from 'node:crypto'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ModelRequest, PlatformModel } from '../devices/devices.api'
import { boxDetail, boxRow, deviceBoard, ids, probeRow, twoBusDetail } from '../test/devicesMock'
import { companies, metrics, modelRequest, modelTemplate, platformModel, requestId } from '../test/platformOpsMock'
import { switchCompany } from '../companySelection'
import { forgetLists } from '../design/useListView'
import { ProbeModels } from './ProbeModels'

const { api, request } = vi.hoisted(() => ({ api: { mode: 'api', read: vi.fn(), mutate: vi.fn() }, request: vi.fn() }))
vi.mock('../api', () => ({ adminApi: api }))
vi.mock('../api/http', async original => ({ ...await original<object>(), readAuthorizedCollection: async () => metrics }))
vi.mock('../api/farm', async original => ({ ...await original<object>(), FarmClient: class { request = request; companyContext = async () => ({}); organizationPath = (org: string, path: string) => `/organizations/${org}${path}` } }))
vi.mock('../companySelection', async original => ({ ...await original<object>(), useMyCompanies: () => ({ state: 'ready', companies, reload: () => {} }) }))
vi.mock('../SensorDocumentUploader', () => ({ default: ({ organizationId, onDraft }: { organizationId: string; onDraft: (id: string) => void }) => <button onClick={() => onDraft('d1')}>识别好了 {organizationId}</button> }))

const draft = (organization_id: string) => ({
  draft_id: 'd1', revision: 1, status: 'DRAFT', template_id: 'ph-new', organization_id, manufacturer: '某厂', model_name: 'PH-200', source_ref: '说明书第 2 页', description: '', candidate: modelTemplate('ph-new', 3, '—'), unresolved_issues: [], evidence: [],
  sample_frames: [{ sample_id: 's', block_id: 'read-1', raw_hex: '0103' }], sample_preview: [{ sample_id: 's', status: 'DECODED', values: { value: 7 } }],
})
let models: PlatformModel[], requests: ModelRequest[], drafts: object[]
const failure = (reasonCode: string, status: number) => Object.assign(new Error('x'), { reasonCode, status })
const own = { organization_id: ids.org, manufacturer: '某厂', model_name: 'EC-9', template: modelTemplate('ec-own', 1, '℃'), display_name: 'EC-9', use_kind: null, factory_address: null, address_profile: null, platform: false }

afterEach(() => { vi.useRealTimers() })
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-12-20T02:00:00Z') }) // 不是今年的日期会带年份，别跟着真日历变
  vi.stubGlobal('crypto', webcrypto); forgetLists(); window.localStorage.clear()
  window.history.replaceState(null, '', '/?workspace=probe-models&company_id=' + ids.org)
  models = [platformModel()]; requests = [modelRequest()]; drafts = []
  api.read.mockReset().mockImplementation(async (path: string) => {
    if (path.startsWith('/device-platform/sensor-models')) return { items: structuredClone(models) }
    if (path.startsWith('/device-platform/sensor-model-requests')) return { items: requests.filter(item => item.status === 'OPEN') }
    if (path.startsWith('/sensor-model-templates?')) return { published: path.includes(ids.org) ? [own, { ...own, platform: true, model_name: 'DO-100' }] : [], drafts: path.includes(ids.org) ? [{ ...draft(ids.org), draft_id: 'd2', model_name: '没核对完的', created_at: '2026-12-01T02:00:00Z' }, ...drafts] : [] }
    if (path.includes('/drafts/d2')) return { ...draft(ids.org), draft_id: 'd2', sample_frames: [], sample_preview: [] }
    if (path.includes('/drafts/')) return draft(ids.otherOrg)
    if (path.includes('/configuration')) return { desired_revision: 4, reported_revision: 4, sync_status: 'APPLIED', node_id: 'n', binding_current: true, payload: JSON.stringify({ schema: 'x', revision: 4, node_id: 'n', buses: [1, 2].map(n => ({ bus_id: 'rs485-' + n, baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 })), devices: [] }) }
    return { request_id: 'r', status: 'FAILED', error_code: 'SENSOR_RESPONSE_TIMEOUT', raw_frame_hex: null, observed_at_ms: null }
  })
  api.mutate.mockReset().mockImplementation(async (path: string, method: string, body: Record<string, never>) => {
    if (path.endsWith('/publish')) return { template_id: 'ph-new', version: 1 }
    if (path === '/device-platform/sensor-models') { const model = platformModel({ ...body as object, model_name: 'PH-200', version_lock: 1 }); models.push(model); return model }
    if (path.includes('/sensor-model-requests/')) { requests = requests.map(item => ({ ...item, ...body as object })); return requests[0] }
    if (method === 'PATCH') { models = models.map(item => ({ ...item, ...body as object, version_lock: item.version_lock + 1 })); return models[0] }
    return { request_id: 'r', status: 'SENT' }
  })
  request.mockReset().mockImplementation(async (path: string) => path.includes('/device-board/') ? path.includes(ids.twoBusBox) ? twoBusDetail() : boxDetail()
    : deviceBoard([boxRow('NORMAL'), boxRow('NORMAL', { device_id: ids.twoBusBox, gateway_id: ids.twoBusBox, name: '两路的盒子' }), boxRow('OFFLINE'), boxRow('NOT_INSTALLED'), probeRow()]))
})
afterEach(() => vi.unstubAllGlobals())
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
const asked = async () => within(await screen.findByRole('region', { name: '公司提的型号' }))
const type = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })
const calls = () => api.mutate.mock.calls.map(([path, method, body]) => [path, method, body])

it('公司提的在最上面；平台已有的直接选它，处理完不再列出', async () => {
  render(<ProbeModels />)
  const top = await asked()
  expect(top.getByText(/另一家公司/)).toBeInTheDocument()
  const table = screen.getByRole('table')
  expect(top.getByText('PH-200').compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(within(table).getByText('12 只')).toBeInTheDocument()
  expect(within(table).getByText('溶解氧')).toBeInTheDocument()
  fireEvent.click(top.getByRole('button', { name: /处理/ }))
  type('平台已有的型号', 'do-a@1'); press('就是这个')
  await waitFor(() => expect(screen.queryByRole('region', { name: '公司提的型号' })).not.toBeInTheDocument())
  expect(calls()).toEqual([['/device-platform/sensor-model-requests/' + requestId, 'PATCH', { status: 'DONE', template_id: 'do-a', template_version: 1 }]])
})

it('从登记新增：用提出的那家公司，核对、发布后加到名单，再把登记处理掉', async () => {
  render(<ProbeModels />)
  fireEvent.click((await asked()).getByRole('button', { name: /处理/ }))
  press('平台没有，新增一个')
  fireEvent.click(await screen.findByRole('button', { name: '识别好了 ' + ids.otherOrg }))
  fireEvent.click(await screen.findByRole('button', { name: '核对好了' }))
  expect(await screen.findByLabelText(/显示的名字/)).toBeInTheDocument()
  type(/显示的名字/, 'pH 电极'); type(/用在哪/, 'WATER'); type(/出厂地址/, '5')
  // 加到名单存上了、登记没处理成：再点只补后一步
  const normal = api.mutate.getMockImplementation()!
  api.mutate.mockImplementationOnce(normal).mockRejectedValueOnce(failure('NETWORK_UNAVAILABLE', 0))
  press('发布'); await screen.findByRole('alert'); press('发布')
  await screen.findByRole('table')
  const body = { organization_id: ids.otherOrg, template_id: 'ph-new', version: 1, display_name: 'pH 电极', use_kind: 'WATER', factory_address: 5, address_profile: null }
  const settle = ['/device-platform/sensor-model-requests/' + requestId, 'PATCH', { status: 'DONE', template_id: 'ph-new', template_version: 1 }]
  expect(calls().slice(1)).toEqual([['/device-platform/sensor-models', 'POST', body], settle, settle])
  await screen.findByText('pH 电极')
})

it('公司自己加的型号：补上资料加到平台名单；默认上次选的公司，能换', async () => {
  render(<ProbeModels />)
  fireEvent.click(await screen.findByRole('button', { name: /加到平台名单：EC-9/ }))
  expect(screen.queryByRole('button', { name: /加到平台名单：DO-100/ })).not.toBeInTheDocument()
  expect(screen.getByText('说明书第 2 页')).toBeInTheDocument(); expect(screen.getByText(/别写公司名和盒子编号/)).toBeInTheDocument()
  press('加上'); expect(api.mutate).not.toHaveBeenCalled()
  type(/显示的名字/, '电导率探头'); type(/用在哪/, 'SOIL'); type(/出厂地址/, '300'); press('加上')
  expect(screen.getByText('填 1 到 247 的数，不知道就空着')).toBeInTheDocument(); expect(api.mutate).not.toHaveBeenCalled()
  type(/出厂地址/, ''); type(/改地址型号/, 'SOIL5_ID_07D0_V1'); press('加上')
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(calls()).toEqual([['/device-platform/sensor-models', 'POST', { organization_id: ids.org, template_id: 'ec-own', version: 1, display_name: '电导率探头', use_kind: 'SOIL', factory_address: null, address_profile: 'SOIL5_ID_07D0_V1' }]])
  type('公司', ids.otherOrg)
  await screen.findByText('这家公司没有自己加的型号')
  expect(new URLSearchParams(window.location.search).get('company_id')).toBe(ids.otherOrg)
})

it('资料出处要改：已发布的改不了，建新版本改', async () => {
  render(<ProbeModels />)
  fireEvent.click(await screen.findByRole('button', { name: /加到平台名单：EC-9/ }))
  press('改出处')
  expect(await screen.findByLabelText('资料出处')).toHaveValue('说明书第 2 页')
  expect(screen.getByRole('heading', { name: '建新版本' })).toBeInTheDocument()
})

it('厂家还是“待人工确认”的旧型号：加到名单时当场填，不用建新版本', async () => {
  const normal = api.read.getMockImplementation()!
  api.read.mockImplementation(async (path: string) => path.startsWith('/sensor-model-templates?') ? { published: [{ ...own, manufacturer: '待人工确认' }], drafts: [] } : normal(path))
  render(<ProbeModels />)
  fireEvent.click(await screen.findByRole('button', { name: /加到平台名单：EC-9/ }))
  type(/显示的名字/, '电导率探头'); type(/用在哪/, 'SOIL')
  expect(screen.getByLabelText(/厂家/)).toHaveValue('')
  for (const value of ['', ' ', '待人工确认']) {
    type(/厂家/, value); press('加上')
    expect(screen.getByText('请填厂家，没有标注就写未标注厂家')).toBeVisible()
  }
  expect(api.mutate).not.toHaveBeenCalled()
  type(/厂家/, ' 填好的厂家 '); press('加上')
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(calls()).toEqual([['/device-platform/sensor-models', 'POST', expect.objectContaining({ version: 1, manufacturer: '填好的厂家' })]])
})

it('厂家填过的型号：加到名单时不再问', async () => {
  render(<ProbeModels />)
  fireEvent.click(await screen.findByRole('button', { name: /加到平台名单：EC-9/ }))
  expect(screen.queryByLabelText(/厂家/)).toBeNull()
  type(/显示的名字/, '电导率探头'); type(/用在哪/, 'SOIL'); press('加上')
  await waitFor(() => expect(api.mutate).toHaveBeenCalled())
  expect(calls()[0][2]).not.toHaveProperty('manufacturer')
})

it('加上新版本后，旧版不再给公司选', async () => {
  models = [platformModel({ template_id: 'ec-own' })]
  const published = { ...own, template: { ...own.template, version: 2 } }, normal = api.read.getMockImplementation()!
  api.read.mockImplementation(async (path: string) => path.startsWith('/sensor-model-templates?') ? { published: [own, published], drafts: [] } : normal(path))
  render(<ProbeModels />)
  fireEvent.click(await screen.findByRole('button', { name: /加到平台名单：EC-9/ }))
  type(/显示的名字/, '电导率探头'); type(/用在哪/, 'SOIL'); press('加上')
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(calls().map(([path, method, body]) => [path, method, method === 'PATCH' ? body : body.version])).toEqual([['/device-platform/sensor-models', 'POST', 2], ['/device-platform/sensor-models/ec-own/1', 'PATCH', { status: 'HIDDEN', version_lock: 4 }]])
})

it('登记已被别人处理：关掉后重读；返回不完整按结果不明，期间换公司先问', async () => {
  api.mutate.mockResolvedValueOnce(null).mockRejectedValueOnce(failure('STATE_TRANSITION_INVALID', 409))
  const ask = vi.spyOn(window, 'confirm').mockReturnValue(false)
  render(<ProbeModels />)
  fireEvent.click((await asked()).getByRole('button', { name: /处理/ }))
  type('平台已有的型号', 'do-a@1'); press('就是这个')
  await screen.findByText('还不确定有没有保存成功，请再点一次。')
  expect(switchCompany(ids.otherOrg)).toBe(false); expect(ask).toHaveBeenCalled(); ask.mockRestore()
  press('就是这个'); await waitFor(() => expect(screen.getByRole('button', { name: '取消' })).toBeEnabled())
  requests = []; press('取消')
  await waitFor(() => expect(screen.queryByRole('region', { name: '公司提的型号' })).not.toBeInTheDocument())
})

it('改名单资料：只交改过的；别人刚改过时重读，再点用新版本', async () => {
  render(<ProbeModels />)
  fireEvent.click(await screen.findByRole('button', { name: /改：溶解氧探头/ }))
  type(/显示的名字/, '溶解氧电极'); type(/出厂地址/, '')
  models = [platformModel({ version_lock: 6 })]
  api.mutate.mockRejectedValueOnce(failure('VERSION_CONFLICT', 409))
  press('保存'); await screen.findByText(/别人刚改过/); press('保存')
  await screen.findByText('溶解氧电极')
  expect(calls().map(call => call[2])).toEqual([{ display_name: '溶解氧电极', factory_address: null, version_lock: 4 }, { display_name: '溶解氧电极', factory_address: null, version_lock: 6 }])
})

it('试读先选一台盒子：两路的再选第几路，读的是选中的那台；填的内容不丢；来源旁边有提醒', async () => {
  render(<ProbeModels />)
  fireEvent.click(await screen.findByRole('button', { name: /接着核对：没核对完的/, hidden: true }))
  const source = await screen.findByLabelText('资料出处')
  expect(source).toHaveAccessibleDescription(/别写公司名和盒子编号/)
  expect(source.closest('details')).toBeNull()
  fireEvent.change(screen.getByLabelText('型号'), { target: { value: 'PH-200B' } })
  const box = screen.getByLabelText('试读用哪台盒子')
  expect(within(box).queryByText('没装的盒子')).not.toBeInTheDocument()
  expect(within(box).getByText('离线的盒子（离线）')).toBeDisabled()
  expect(screen.getByRole('button', { name: '检查连接' })).toBeDisabled()
  type('试读用哪台盒子', ids.twoBusBox)
  fireEvent.change(await screen.findByLabelText('接在哪一路'), { target: { value: 'rs485-2' } }); type('探头地址', '9')
  expect(screen.getByLabelText('型号')).toHaveValue('PH-200B')
  await waitFor(() => expect(screen.getByRole('button', { name: '检查连接' })).toBeEnabled()); press('检查连接')
  await waitFor(() => expect(api.mutate).toHaveBeenCalled())
  const [path, , body] = api.mutate.mock.calls[0]
  expect(path).toBe(`/gateways/${ids.twoBusBox}/diagnostic-reads?unit_id=${ids.unit}`)
  expect(body).toMatchObject({ bus_id: 'rs485-2', address: 9 })
})

it('没核对完的排在能用的后面、默认收起；同名的并成一行，点开再选是哪一份', async () => {
  drafts = [['a1', '2026-12-10T02:00:00Z'], ['a2', '2026-12-12T02:00:00Z'], ['a3', '2026-12-11T02:00:00Z']].map(([draft_id, created_at]) => ({ ...draft(ids.org), draft_id, model_name: '同一份说明书', created_at }))
  render(<ProbeModels />)
  const more = (await screen.findByText('没核对完 4 份')).closest('details')!
  expect(more.open).toBe(false)
  expect(screen.getByRole('button', { name: /加到平台名单：EC-9/ }).compareDocumentPosition(more) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  const same = within(more).getByText('同一份说明书').closest('details')!
  expect(within(more).getAllByText('同一份说明书')).toHaveLength(1)
  expect(same.open).toBe(false)
  expect(same.querySelector('summary')).toHaveTextContent(/3 份.*最近 12-12/)
  const own = within(same).getAllByRole('button', { hidden: true })
  expect(own.map(item => item.getAttribute('aria-label'))).toEqual(['12-12 10:00', '12-11 10:00', '12-10 10:00'].map(time => `接着核对：同一份说明书，${time}`))
  fireEvent.click(own[1])
  await waitFor(() => expect(api.read).toHaveBeenCalledWith('/sensor-model-templates/drafts/a3'))
})

it('并成一行的各写自己原来的型号写法；看完一份返回，原来展开的还展开着', async () => {
  drafts = [['a1', 'PH 200', '2026-12-12T02:00:00Z'], ['a2', 'ph200', '2026-12-11T02:00:00Z'], ['a3', 'PH 200', '2026-12-10T02:00:00Z']].map(([draft_id, model_name, created_at]) => ({ ...draft(ids.org), draft_id, model_name, created_at }))
  render(<ProbeModels />)
  fireEvent.click(await screen.findByText('没核对完 4 份'))
  const group = () => screen.getByText('PH 200').closest('details')!
  fireEvent.click(screen.getByText('PH 200'))
  expect(within(group()).getAllByRole('listitem').map(item => item.textContent)).toEqual([expect.not.stringMatching(/ph ?200/i), expect.stringContaining('ph200'), expect.not.stringMatching(/ph ?200/i)])
  await waitFor(() => expect(group().open).toBe(true))
  await act(async () => { await new Promise(resolve => setTimeout(resolve)) })
  press('接着核对：ph200，12-11 10:00')
  await screen.findByLabelText('资料出处')
  press('‹ 返回')
  const back = await screen.findByRole('button', { name: '接着核对：ph200，12-11 10:00' })
  expect(group().open).toBe(true)
  expect(screen.getByText('没核对完 4 份').closest('details')!.open).toBe(true)
  await waitFor(() => expect(back).toHaveFocus())
})

it('平台名单很多：按能测的项目搜，按状态筛', async () => {
  models = Array.from({ length: 30 }, (_, index) => platformModel({ template_id: `m${index}`, display_name: `探头 ${index}`, status: index < 3 ? 'HIDDEN' : 'LISTED', template: modelTemplate(`m${index}`, index === 1 ? 3 : 2) }))
  render(<ProbeModels />)
  const rows = () => within(screen.getByRole('region', { name: '平台名单' })).getAllByRole('button', { name: /^改：/ })
  await screen.findByRole('region', { name: '平台名单' })
  expect(rows()).toHaveLength(20)
  type('状态', 'HIDDEN'); expect(rows()).toHaveLength(3)
  type('搜索平台型号', 'pH'); expect(rows().map(item => item.getAttribute('aria-label'))).toEqual(['改：探头 1'])
})
