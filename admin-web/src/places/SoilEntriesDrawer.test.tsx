// 地块化验值：填一次、断网重发用同一个编号、改一次带版本号、别人先改过保留输入、停用；没有 lab.edit 没有入口。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient } from '../api/farm'
import { shanghaiToday } from '../labDocumentCategory'
import BasePage from './BasePage'
import type { BaseDetail, SoilEntry, Unit } from './places.api'

vi.mock('../api', () => ({ adminApi: { mode: 'api' as const, mutate: vi.fn() } }))

const org = '20000000-0000-4000-8000-00000000000a', station = '10000000-0000-4000-8000-000000000001'
const path = `/organizations/${org}/units/u1/soil-nutrient-entries`
const field: Unit = {
  unit_id: 'u1', group_id: 'g1', unit_type: 'FIELD', name: '示例地块1号', code: null, area_value: '5.000', area_unit: '亩', status: 'ACTIVE', version: 1, raising: null, crop_code: 'LONGAN', crop_name: '龙眼',
  soil_texture: null, field_capacity_pct: null, profile_version: 1, cycle_open: null, boxes: null, has_cameras: false,
}
const base: BaseDetail = {
  station_id: station, station_code: 'S1', name: '示例基地', status: 'ACTIVE', version: 1, province: null, city: null, district: null, address_detail: null, pond_count: 0, field_count: 1, boxes: null,
  latitude: null, longitude: null, remote_monitoring: null, whole_station: true, groups: [{ group_id: 'g1', name: '默认分组', status: 'ACTIVE', version: 1, can_add: true }],
  units: [field, { ...field, unit_id: 'u2', name: '示例塘', unit_type: 'POND' }, { ...field, unit_id: 'u3', name: '示例地块2号', status: 'INACTIVE' }], weather_sources: 0, weather_stations: null, station_boxes: null, weather_full: false, cameras: null,
}
const entry = (more: Partial<SoilEntry> = {}): SoilEntry => {
  const facts = { sampled_on: '2026-06-02', n_value: '88', p_value: null, k_value: '105', institution: null, status: 'ACTIVE' as const }
  return { entry_id: 'e1', unit_id: 'u1', version: 2, ...facts, created_at: '2026-06-03T01:00:00Z', created_by_name: '示例管理员', updated_at: '2026-06-04T01:00:00Z', updated_by_name: '示例管理员',
    history: [{ version: 2, at: '2026-06-04T01:00:00Z', actor_name: '示例管理员', before: { ...facts, n_value: '80' }, after: facts }, { version: 1, at: '2026-06-03T01:00:00Z', actor_name: '示例管理员', before: null, after: { ...facts, n_value: '80' } }], ...more }
}

let items: SoilEntry[], failures: unknown[]
const request = vi.fn()
const writes = () => request.mock.calls.filter(([, method]) => method && method !== 'GET')
async function respond(at: string, method = 'GET', body: Partial<SoilEntry> = {}) {
  if (at.endsWith('/bases/' + station)) return base
  if (method === 'GET') return { items: structuredClone(items), can_edit: true }
  if (failures.length) throw failures.shift()
  if (method === 'POST') { items.unshift(entry({ ...body, entry_id: 'e2', version: 1, status: 'ACTIVE', history: [] })); return items[0] }
  items[0] = { ...items[0]!, ...body, version: items[0]!.version + 1 }
  return items[0]
}
async function open(permissions = ['lab.edit']) {
  const client = new FarmClient()
  vi.spyOn(client, 'request').mockImplementation(request as never)
  render(<BasePage client={client} org={{ id: org, name: '示例公司' }} stationId={station} roles={[]} permissions={new Set(permissions)} isOwner={false} />)
  await screen.findByText('示例地块1号')
}
async function openDrawer() {
  await open()
  fireEvent.click(screen.getByRole('button', { name: '示例地块1号化验值' }))
  await screen.findByRole('button', { name: '保存' })
}
const fill = (name: string, value: string) => fireEvent.change(screen.getByRole('textbox', { name }), { target: { value } })
const save = () => fireEvent.click(screen.getByRole('button', { name: '保存' }))

beforeEach(() => { items = [entry()]; failures = []; request.mockReset().mockImplementation(respond) })
afterEach(() => { vi.restoreAllMocks() })

it('填一次：三项全空不发；断网后再点用同一个编号；存上后列出来', async () => {
  await openDrawer()
  save()
  expect(screen.getByRole('alert')).toHaveTextContent('至少填一项')
  expect(writes()).toHaveLength(0)
  fill('碱解氮', '96.0'); fill('有效磷', '18.5')
  failures = [Object.assign(new Error('x'), { reasonCode: 'NETWORK_UNAVAILABLE', status: 0 })]
  save()
  await screen.findByText(/还不确定有没有保存成功/)
  save()
  await screen.findByText('氮 96')
  const [first, second] = writes()
  expect(first).toEqual([path, 'POST', { client_command_id: expect.any(String), sampled_on: shanghaiToday(), n_value: '96', p_value: '18.5', k_value: null, institution: null }])
  expect(second).toEqual(first)
  expect(screen.getByRole('textbox', { name: '碱解氮' })).toHaveValue('')
})

it('改一次带版本号；别人先改过时重读、留住输入再保存', async () => {
  await openDrawer()
  expect(screen.getByText('碱解氮 80 → 88')).toBeInTheDocument()
  expect(screen.getByText('填写')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '修改 2026-06-02 的化验值' }))
  fill('碱解氮', '90')
  items = [entry({ version: 3, k_value: '110' })]
  failures = [Object.assign(new Error('x'), { reasonCode: 'VERSION_CONFLICT', status: 409 })]
  save()
  await screen.findByText('别人刚改过，请核对后再保存。')
  expect(screen.getByRole('textbox', { name: '碱解氮' })).toHaveValue('90')
  expect(screen.getByRole('textbox', { name: '速效钾' })).toHaveValue('110')
  save()
  await screen.findByText('氮 90')
  expect(writes().map(([, , body]) => body.expected_version)).toEqual([2, 3])
  expect(writes()[1]).toEqual([path + '/e1', 'PATCH', { client_command_id: expect.any(String), expected_version: 3, sampled_on: '2026-06-02', n_value: '90', p_value: null, k_value: '110', institution: null, status: 'ACTIVE' }])
})

it('停用先确认，之后可以恢复', async () => {
  await openDrawer()
  fireEvent.click(screen.getByRole('button', { name: '停用 2026-06-02 的化验值' }))
  expect(writes()).toHaveLength(0)
  fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: '停用' }))
  fireEvent.click(await screen.findByRole('button', { name: '恢复 2026-06-02 的化验值' }))
  await screen.findByRole('button', { name: '停用 2026-06-02 的化验值' })
  await waitFor(() => expect(writes().map(([, , body]) => [body.expected_version, body.status])).toEqual([[2, 'INACTIVE'], [3, 'ACTIVE']]))
})

it('塘和停用的地块没有入口', async () => {
  await open()
  fireEvent.click(screen.getByRole('button', { name: /看已停用的/ }))
  expect(screen.getAllByRole('button', { name: /化验值/ })).toHaveLength(1)
})

it('没有 lab.edit 不显示入口', async () => {
  await open(['lab.read', 'structure.unit.update'])
  expect(screen.queryByRole('button', { name: /化验值/ })).toBeNull()
})
