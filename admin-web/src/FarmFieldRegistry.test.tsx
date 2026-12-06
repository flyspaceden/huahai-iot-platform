import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmFieldRegistry from './FarmFieldRegistry'
import { FarmRequestError, type FarmClient } from './api/farm'

const PARENTS = { stations: [{ station_id: 's1', name: '示例基地' }], groups: [{ group_id: 'g1', station_id: 's1', name: '一组' }] }
const FIELD_UNIT = { unit_id: 'f1', station_id: 's1', group_id: 'g1', unit_type: 'FIELD', name: '荔枝一区', area_value: null, area_unit: null, status: 'ACTIVE', version: 1 }
const PROFILE = { unit_id: 'f1', crop_code: 'lychee', crop_name: '荔枝', soil_texture: null, field_capacity_pct: null, version: 1 }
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
    if (key === 'GET /units?limit=50') return { items: [], has_more: false, next_cursor: null }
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

it('选“其他”要填作物名称，田间持水量超过 100 不提交', async () => {
  const m = mockClient({})
  render(<FarmFieldRegistry client={m.client} company="org" permissions={permissions} />)
  await fillNew()
  fireEvent.change(screen.getByLabelText('作物'), { target: { value: 'other' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('请填写作物名称')
  fireEvent.change(screen.getByLabelText('作物名称'), { target: { value: '百香果' } })
  fireEvent.change(screen.getByLabelText('田间持水量'), { target: { value: '120' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('不超过 100'))
  expect(m.writes()).toEqual([])
})
