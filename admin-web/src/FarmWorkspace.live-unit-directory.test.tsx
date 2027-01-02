import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'
import { openCompany } from './test/farmCompany'

const company = '10000000-0000-4000-8000-000000000093'
const station = { station_id: 'base', name: '目录同步基地' }
const pond = (id: string, name: string, stationId = 'base') => ({ unit_id: id, station_id: stationId, group_id: 'group', unit_type: 'POND', name, code: id, status: 'ACTIVE', version: 1 })
const response = (data: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data } : { error: data }), { status, headers: { 'Content-Type': 'application/json' } })
const page = (items: unknown[] = []) => response({ items, has_more: false })

function fixture() {
  let units = [pond('a', '甲塘'), pond('b', '乙塘')], groupName = '原管理组', saved = false, reads = 0, hold = false
  let release: (() => void) | undefined, loseResponse = false
  const writes: Array<Record<string, unknown>> = []
  const group = () => ({ group_id: 'group', station_id: 'base', name: groupName, status: 'ACTIVE', version: 1 })
  const map = { map_id: 'map', station_id: 'base', title: '目录同步塘图', asset_id: 'asset', version: 1, latest_job: null }
  const item = { item_id: 'item', job_id: 'job', code_text: '0034', normalized_code: '0034', area_text: '24亩', area_value: '24', area_unit: '亩', bbox: [.1, .2, .3, .4], uncertainties: [], source_text: '0034 24亩', state: 'NEEDS_REVIEW', reason_codes: [], version: 1, allowed_actions: ['CREATE'], matched_unit: null }
  class MediaURL extends URL {}
  MediaURL.createObjectURL = vi.fn(() => 'blob:http://localhost/synthetic-map'); MediaURL.revokeObjectURL = vi.fn()
  vi.stubGlobal('URL', MediaURL)
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    const path = String(input), clean = path.split('?')[0]
    if (clean.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'synthetic-only' })
    if (clean.endsWith('/me/companies')) return page([{ organization_id: company, name: '目录同步公司' }])
    if (clean.endsWith('/auth/company-context')) return response({ access_token: 'synthetic-only' })
    if (clean.endsWith('/bootstrap')) {
      reads++
      const value = response({ organization: { organization_id: company, name: '目录同步公司' }, member: { user_id: 'owner', role_code: 'COMPANY_ADMIN', scope_mode: 'ALL', is_reviewer: false, permissions: ['structure.unit.read', 'structure.unit.create', 'structure.group.update', 'production.read', 'production.observation', 'production.transfer'] }, stations: [station, { station_id: 'other', name: '另一基地' }], groups: [group()], units, species: [], warehouses: [], feed_products: [], feed_lots: [], capabilities: { pond_maps: true, counting: false, photo_upload: false, iot_read: false }, business_timezones: { base: 'Asia/Shanghai' } })
      return hold ? new Promise<Response>(resolve => { release = () => resolve(value) }) : value
    }
    if (clean.endsWith('/pond-maps/options')) return response({ stations: [station], groups: [group()], capabilities: { upload: true, analyze: true, resolve: true, create_unit: true, provider_configured: true } })
    if (clean.endsWith('/pond-maps')) return page([map])
    if (clean.endsWith('/pond-maps/map')) return response({ map, items: [saved ? { ...item, state: 'CREATED', unit_id: 'new', allowed_actions: [] } : item], latest_job: null })
    if (clean.endsWith('/pond-map-items/item/resolve') && init.method === 'POST') { saved = true; units = [...units, pond('new', '新建塘')]; return response({ item: { ...item, state: 'CREATED', unit_id: 'new' } }) }
    if (clean.endsWith('/media/asset/access-url')) return response({ url: `/api/iot/farm/v1/organizations/${company}/media/asset/download`, headers: { 'X-Farm-Media-Grant': 'a'.repeat(64) + '.' + 'b'.repeat(64) } })
    if (clean.endsWith('/media/asset/download')) return new Response('synthetic local image', { headers: { 'Content-Type': 'image/png' } })
    if (/\/groups\/group(?:\/corrections)?$/.test(clean) && ['PATCH', 'POST'].includes(init.method ?? '')) { groupName = JSON.parse(String(init.body)).name; return response({ ...group(), version: 2 }) }
    if (/\/units\/[^/]+\/cycles$/.test(clean)) { const id = clean.split('/').at(-2); return page([{ cycle_id: id + '-cycle', unit_id: id, state: 'OPEN', opened_at: '2026-10-01T00:00:00Z' }]) }
    if (clean.endsWith('/production/events') && init.method === 'POST') {
      writes.push(JSON.parse(String(init.body)))
      if (loseResponse && writes.length === 1) throw new TypeError('测试注入响应中断')
      return response({ record_id: 'record', revision: 1, effect_status: 'POSTED', review_status: 'PENDING', discrepancies: [] })
    }
    if (clean.includes('/sync/receipts/')) return response({ reason_code: 'RESOURCE_NOT_FOUND', message: '尚无回执' }, 404)
    if (clean.endsWith('/overview-settings')) return response({ version: 0, metric_codes: [41206], metric_options: [{ code: 41206, label: '溶氧', unit: 'mg/L' }] })
    return page()
  }))
  return { writes, get reads() { return reads }, setUnits(next: typeof units) { units = next }, delay() { hold = true }, lose() { loseResponse = true }, async pending() { await waitFor(() => expect(release).toBeTypeOf('function')) }, async release() { hold = false; await act(async () => release!()) } }
}

beforeEach(() => sessionStorage.clear())
afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })
async function openWorkspace() {
  render(<FarmWorkspace />)
  openCompany(company)
  await screen.findByRole('navigation', { name: '生产管理分区' })
}
function openProduction(transfer = false) {
  fireEvent.click(screen.getByRole('button', { name: '批次与作业' }))
  const title = transfer ? '记录分塘／转塘' : '记录生产作业'
  fireEvent.click(screen.getByRole('button', { name: title }))
  const dialog=within(screen.getByRole('dialog', { name: title })); if(!transfer)fireEvent.change(dialog.getByLabelText('作业类型'),{target:{value:'OBSERVATION'}}); return dialog
}

it('塘图确认后延迟目录到达，同一已填作业表单得到新塘且保留备注', async () => {
  const f = fixture(); await openWorkspace()
  fireEvent.click(screen.getByRole('button', { name: '基地分布图' }))
  fireEvent.click(await screen.findByRole('button', { name: /目录同步塘图/ }))
  await screen.findByAltText('目录同步塘图原图')
  fireEvent.click(screen.getByRole('button', { name: /0034 原识别 24亩 待核对/ }))
  fireEvent.change(screen.getByLabelText('核对所属管理组'), { target: { value: 'group' } })
  fireEvent.change(screen.getByLabelText('核对原因'), { target: { value: '核对合成图' } })
  f.delay(); fireEvent.click(screen.getByRole('button', { name: '确认新建塘档案' }))
  await screen.findByText('核对结果已保存。'); await f.pending()
  const dialog = openProduction()
  fireEvent.change(dialog.getByLabelText('备注'), { target: { value: '目录更新中填写的现场备注' } })
  expect(dialog.queryByRole('option', { name: /新建塘/ })).not.toBeInTheDocument()
  await f.release()
  expect(await dialog.findByRole('option', { name: /新建塘/ })).toHaveValue('new')
  expect(dialog.getByLabelText('备注')).toHaveValue('目录更新中填写的现场备注')
  fireEvent.change(dialog.getByLabelText('生产单元'), { target: { value: 'new' } })
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: 'OBSERVATION' } })
  fireEvent.click(dialog.getByRole('button', { name: '记录生产作业' }))
  await waitFor(() => expect(f.writes).toHaveLength(1))
  expect(f.writes[0]).toMatchObject({ unit_id: 'new', note: '目录更新中填写的现场备注', event_type: 'OBSERVATION' })
})

it('打开的转塘表单更新同基地目标选项，保留源轮次、已填目标及数量', async () => {
  const f = fixture(); await openWorkspace(); const dialog = openProduction(true)
  fireEvent.change(dialog.getByLabelText('源塘'), { target: { value: 'a' } })
  await waitFor(() => expect(dialog.getByLabelText('来源塘期')).toHaveValue('a-cycle'))
  fireEvent.change(dialog.getByLabelText('目标塘1'), { target: { value: 'b' } })
  fireEvent.change(dialog.getByLabelText('实际转出数量'), { target: { value: '10' } })
  fireEvent.change(dialog.getByLabelText('目标塘1实际转入数量'), { target: { value: '10' } })
  fireEvent.change(dialog.getByLabelText('备注'), { target: { value: '分塘现场备注' } })
  f.setUnits([pond('a', '甲塘新名'), pond('b', '乙塘'), pond('new', '新增同基地塘'), pond('other-pond', '另基地塘', 'other')]); f.delay()
  fireEvent.click(screen.getByRole('button', { name: '刷新工作台' })); await f.pending(); await f.release()
  const target = within(dialog.getByLabelText('目标塘1'))
  expect(await target.findByRole('option', { name: /新增同基地塘/ })).toHaveValue('new')
  expect(target.queryByRole('option', { name: /另基地塘/ })).not.toBeInTheDocument()
  expect(dialog.getByLabelText('来源塘期')).toHaveValue('a-cycle')
  expect(dialog.getByLabelText('目标塘1')).toHaveValue('b')
  expect(dialog.getByLabelText('目标塘1实际转入数量')).toHaveValue('10')
  expect(dialog.getByLabelText('备注')).toHaveValue('分塘现场备注')
})

it('目录晚到不重写未知结果的原转塘命令、数量和备注', async () => {
  const f = fixture(); await openWorkspace(); const dialog = openProduction(true)
  fireEvent.change(dialog.getByLabelText('源塘'), { target: { value: 'a' } })
  await waitFor(() => expect(dialog.getByLabelText('来源塘期')).toHaveValue('a-cycle'))
  for (const [label, value] of [['目标塘1', 'b'], ['实际转出数量', '10'], ['目标塘1实际转入数量', '10'], ['备注', '冻结的现场备注']]) fireEvent.change(dialog.getByLabelText(label), { target: { value } })
  f.setUnits([pond('a', '甲塘新名'), pond('b', '乙塘'), pond('new', '目录新增塘')]); f.delay()
  fireEvent.click(screen.getByRole('button', { name: '刷新工作台' })); await f.pending(); f.lose()
  fireEvent.click(dialog.getByRole('button', { name: '记录分塘／转塘' }))
  await f.release()
  await dialog.findByRole('button', { name: '用原操作重试' }); expect(f.writes).toHaveLength(1)
  expect(await within(dialog.getByLabelText('目标塘1')).findByRole('option', { name: /目录新增塘/ })).toHaveValue('new')
  expect(dialog.getByLabelText('备注')).toHaveValue('冻结的现场备注')
  expect(dialog.getByLabelText('来源塘期')).toHaveValue('a-cycle')
  fireEvent.click(dialog.getByRole('button', { name: '用原操作重试' }))
  await waitFor(() => expect(f.writes).toHaveLength(2))
  expect(f.writes[1]).toEqual(f.writes[0])
  expect(f.writes[0].client_command_id).toBeTruthy()
})

it('目录撤销所选生产塘授权后不能提交旧选择，其余草稿保留', async () => {
  const f = fixture(); await openWorkspace(); const dialog = openProduction()
  fireEvent.change(dialog.getByLabelText('生产单元'), { target: { value: 'a' } })
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: 'OBSERVATION' } })
  fireEvent.change(dialog.getByLabelText('备注'), { target: { value: '需保留的草稿' } })
  f.setUnits([pond('b', '乙塘')]); f.delay(); fireEvent.click(screen.getByRole('button', { name: '刷新工作台' })); await f.pending(); await f.release()
  fireEvent.submit(dialog.getByRole('button', { name: '记录生产作业' }).closest('form')!)
  expect(await dialog.findByRole('alert')).toHaveTextContent('所选塘或地块已不在当前授权范围，请重新选择。')
  expect(dialog.getByLabelText('备注')).toHaveValue('需保留的草稿'); expect(f.writes).toHaveLength(0)
})

it('管理组更名保存后直接新增塘，选项使用新名称且不需手动刷新', async () => {
  const f = fixture(); await openWorkspace()
  fireEvent.click(screen.getByRole('button', { name: '高级：分组与采样位置' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '新增塘' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '管理组与采样位置' })); fireEvent.click(screen.getByRole('button', { name: /^编辑管理组：/ }))
  const dialog = within(screen.getByRole('dialog', { name: '编辑管理组' }))
  fireEvent.change(dialog.getByLabelText('管理组名称'), { target: { value: '已更名管理组' } })
  f.delay()
  fireEvent.click(dialog.getByRole('button', { name: '编辑管理组' }))
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '编辑管理组' })).not.toBeInTheDocument())
  await f.pending()
  try { expect(screen.queryByRole('button', { name: '新增塘' })).not.toBeInTheDocument() } finally { await f.release() }
  fireEvent.click(await screen.findByRole('button', { name: '塘档案' }))
  fireEvent.click(await screen.findByRole('button', { name: '新增塘' }))
  expect(await within(screen.getByLabelText('塘所属管理组')).findByRole('option', { name: /已更名管理组/ })).toHaveValue('group')
  expect(within(screen.getByLabelText('塘所属管理组')).queryByRole('option', { name: /原管理组/ })).not.toBeInTheDocument()
})
