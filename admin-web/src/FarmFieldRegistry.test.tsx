import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmFieldRegistry from './FarmFieldRegistry'
import { FarmRequestError, type FarmClient } from './api/farm'

const PARENTS = { stations: [{ station_id: 's1', name: '示例基地' }], groups: [{ group_id: 'g1', station_id: 's1', name: '一组' }] }
const FIELD_UNIT = { unit_id: 'f1', station_id: 's1', group_id: 'g1', unit_type: 'FIELD', name: '荔枝一区', area_value: null, area_unit: null, status: 'ACTIVE', version: 1 }
const PROFILE = { unit_id: 'f1', crop_code: 'lychee', crop_name: '荔枝', soil_texture: null, field_capacity_pct: null, version: 1 }
const CROPS = { items: [{ code: 'lychee', name: '荔枝' }, { code: 'longan', name: '龙眼' }, { code: 'c_0123456789ab', name: '百香果' }] }
const permissions = ['structure.unit.read', 'structure.unit.create', 'structure.unit.update']
type Call = { key: string; body?: Record<string, unknown> }

/** 按“方法 路径”给假回执；读列表默认给空。 */
function mockClient(routes: Record<string, unknown | (() => unknown)>) {
  const calls: Call[] = []
  const request = vi.fn(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    const key = method + ' ' + path.replace('/organizations/org', '')
    calls.push({ key, body })
    if (key in routes) { const value = routes[key]; return typeof value === 'function' ? value() : value }
    if (key === 'GET /pond-maps/options') return PARENTS
    if (key === 'GET /units?limit=200') return { items: [], has_more: false, next_cursor: null }
    if (key === 'GET /crops') return CROPS
    throw new Error('unexpected ' + key)
  })
  const client = { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  return { calls, client, writes: () => calls.filter(call => !call.key.startsWith('GET ')) }
}
async function fillNew() {
  fireEvent.click(await screen.findByRole('button', { name: '新建地块' }))
  fireEvent.change(screen.getByLabelText('地块名称'), { target: { value: '荔枝一区' } })
  fireEvent.change(screen.getByLabelText('管理组'), { target: { value: 'g1' } })
  fireEvent.change(screen.getByLabelText('作物'), { target: { value: 'lychee' } })
}

it('新建地块：先建单元再存作物', async () => {
  const m = mockClient({ 'POST /units': FIELD_UNIT, 'PUT /units/f1/field-profile': PROFILE })
  render(<FarmFieldRegistry client={m.client} company="org" permissions={permissions} />)
  await fillNew()
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByText('地块已建好。')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /荔枝一区/ })).toHaveTextContent('荔枝')
  expect(m.writes().map(call => call.key)).toEqual(['POST /units', 'PUT /units/f1/field-profile'])
  expect(m.writes()[0].body).toMatchObject({ unit_type: 'FIELD', name: '荔枝一区', group_id: 'g1' })
  expect(m.writes()[1].body).toMatchObject({ expected_version: 0, crop_code: 'lychee', soil_texture: null, field_capacity_pct: null })
  expect(m.writes()[1].body).not.toHaveProperty('crop_name')
  expect(screen.queryByLabelText('作物')).not.toBeInTheDocument()
})

it('作物没存上时说清楚地块已建好，并留在列表里', async () => {
  const m = mockClient({ 'POST /units': FIELD_UNIT, 'PUT /units/f1/field-profile': () => { throw new FarmRequestError('HTTP_500', '服务暂不可用', 500) } })
  render(<FarmFieldRegistry client={m.client} company="org" permissions={permissions} />)
  await fillNew()
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('地块已建好，作物还没保存，请在列表里点这个地块再保存一次。')
  expect(screen.getByRole('button', { name: /荔枝一区/ })).toHaveTextContent('未填写')
})

it('作物下拉读平台清单、没有“其他”，不再提交作物名称；田间持水量超过 100 不提交', async () => {
  const m = mockClient({})
  render(<FarmFieldRegistry client={m.client} company="org" permissions={permissions} />)
  await fillNew()
  const crop = screen.getByLabelText('作物')
  expect(within(crop).getAllByRole('option').map(option => option.textContent)).toEqual(['请选择', '荔枝', '龙眼', '百香果'])
  expect(within(crop).queryByRole('option', { name: '其他' })).not.toBeInTheDocument()
  expect(screen.queryByLabelText('作物名称')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('田间持水量'), { target: { value: '120' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('不超过 100'))
  expect(m.writes()).toEqual([])
  expect(m.calls.some(call => call.key === 'GET /crops')).toBe(true)
})

it('编辑已有地块：它的作物已停用时下拉里仍显示，标“已停用”，保存时照原样带回', async () => {
  const OLD = { ...PROFILE, crop_code: 'c_ffffffffffff', crop_name: '火龙果', crop_status: 'DISABLED' }
  const m = mockClient({ 'GET /units?limit=200': { items: [FIELD_UNIT], has_more: false, next_cursor: null }, 'GET /units/f1/field-profile': OLD, 'PUT /units/f1/field-profile': { ...OLD, version: 2 } })
  render(<FarmFieldRegistry client={m.client} company="org" permissions={permissions} />)
  const row = await screen.findByRole('button', { name: /荔枝一区/ })
  await waitFor(() => expect(row).toHaveTextContent('火龙果（已停用）'))
  fireEvent.click(row)
  const crop = await screen.findByLabelText('作物')
  expect(crop).toHaveValue('c_ffffffffffff')
  expect(within(crop).getByRole('option', { name: '火龙果（已停用）' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByText('地块档案已保存。')).toBeInTheDocument()
  expect(m.writes().at(-1)!.body).toMatchObject({ expected_version: 1, crop_code: 'c_ffffffffffff' })
  expect(m.writes().at(-1)!.body).not.toHaveProperty('crop_name')
})

it('读地块档案失败时列表写“未读取”，不写“未填写”', async () => {
  const m = mockClient({ 'GET /units?limit=200': { items: [FIELD_UNIT], has_more: false, next_cursor: null }, 'GET /units/f1/field-profile': () => { throw new FarmRequestError('HTTP_500', '服务暂不可用', 500) } })
  render(<FarmFieldRegistry client={m.client} company="org" permissions={permissions} />)
  const row = await screen.findByRole('button', { name: /荔枝一区/ })
  await waitFor(() => expect(row).toHaveTextContent('未读取'))
  expect(row).toHaveTextContent(/^荔枝一区未读取面积未填写/)
})

it('每页 20 块、按名称认数字排；作物只读眼前这一页；翻页不丢正在改的内容，点一下能回去', async () => {
  const fields = Array.from({ length: 45 }, (_, index) => ({ ...FIELD_UNIT, unit_id: 'f' + (45 - index), name: `${45 - index}号地` }))
  const m = mockClient({ 'GET /units?limit=200': { items: fields.slice(0, 30), has_more: true, next_cursor: 'n' }, 'GET /units?limit=200&cursor=n': { items: fields.slice(30), has_more: false, next_cursor: null }, ...Object.fromEntries(fields.map(row => [`GET /units/${row.unit_id}/field-profile`, { ...PROFILE, unit_id: row.unit_id }])) })
  render(<FarmFieldRegistry client={m.client} company="org" permissions={permissions} />)
  const read = () => m.calls.filter(call => call.key.endsWith('/field-profile')).map(call => call.key.split('/')[2])
  await waitFor(() => expect(read()).toEqual(Array.from({ length: 20 }, (_, index) => 'f' + (index + 1))))
  fireEvent.click(await screen.findByRole('button', { name: /^2号地 ?荔枝/ }))
  fireEvent.change(await screen.findByLabelText('地块名称'), { target: { value: '改到一半' } })
  fireEvent.click(screen.getByRole('button', { name: '第 3 页' }))
  await waitFor(() => expect(screen.getByRole('button', { name: /^45号地 ?荔枝/ })).toBeVisible())
  expect(read()).not.toContain('f30')
  expect(screen.getByLabelText('地块名称')).toHaveValue('改到一半')
  fireEvent.click(screen.getByRole('button', { name: /^45号地/ }))
  expect(screen.getByRole('alert')).toHaveTextContent('未保存')
  fireEvent.click(screen.getByRole('button', { name: '回到这块地' }))
  expect(await screen.findByRole('button', { name: /^2号地/ })).toBeVisible()
  expect(screen.getByLabelText('地块名称')).toHaveValue('改到一半')
})
