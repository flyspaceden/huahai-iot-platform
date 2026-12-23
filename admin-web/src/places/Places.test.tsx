// 基地列表和新建基地：列表一行一个基地；新建自动定位；结果不明时同一个编号重试；换公司后迟到的结果作废。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient } from '../api/farm'
import CompanyScope from '../CompanyScope'
import { resetCompanyNames } from '../companyContext'
import { resetCompanySelection } from '../companySelection'
import type { FunctionAccess } from '../functionPermissions'
import { PermissionContext } from '../PermissionContext'
import { openCompany } from '../test/farmCompany'
import PlacesWorkspace from './PlacesWorkspace'

const { adminApi, loadRegionMap } = vi.hoisted(() => ({ adminApi: { mode: 'api' as const, mutate: vi.fn() }, loadRegionMap: vi.fn() }))
vi.mock('../api', () => ({ adminApi }))
vi.mock('../stationLocation', async importOriginal => ({ ...await importOriginal<typeof import('../stationLocation')>(), loadRegionMap }))

const orgA = '20000000-0000-4000-8000-00000000000a', orgB = '20000000-0000-4000-8000-00000000000b'
const names: Record<string, string> = { [orgA]: '甲水产公司', [orgB]: '乙渔业公司' }
const id = (n: number) => `10000000-0000-4000-8000-00000000000${n}`
const base = (n: number, name: string, more: object = {}) => ({
  station_id: id(n), station_code: 'S' + n, name, status: 'ACTIVE', version: 2, province: '广东省', city: '茂名市', district: '高州市', address_detail: null,
  pond_count: 0, field_count: 0, boxes: { total: 0, attention: 0 }, ...more,
})
const created = { station_id: id(9), station_code: 'S9', organization_id: orgA, name: '新基地', status: 'ACTIVE', version: 2 }
const region = { code: '441702', name: '江城区', center: [111.968909, 21.859182], geometry: { type: 'Polygon', coordinates: [[[111, 21], [113, 21], [113, 23], [111, 23], [111, 21]]] } }

let bases: Record<string, unknown[]>, wholeCompany: boolean
const request = vi.fn()
const param = (key: string) => new URLSearchParams(window.location.search).get(key)
async function respond(path: string): Promise<unknown> {
  if (path.startsWith('/me/companies')) return { items: [orgA, orgB].map(org => ({ organization_id: org, name: names[org] })), has_more: false, next_cursor: null }
  const org = path.split('/')[2]
  if (path.endsWith('/bootstrap')) return { organization: { organization_id: org, name: names[org] }, member: { permissions: [] } }
  if (path.endsWith('/bases')) return { items: bases[org], whole_company: wholeCompany }
  const found = [...bases[org] as Array<{ station_id: string }>, created].find(item => path.endsWith('/bases/' + item.station_id))
  if (!found) throw Object.assign(new Error('没有找到'), { reasonCode: 'RESOURCE_NOT_FOUND', status: 404 })
  return { ...base(9, '新基地'), ...found, units: [], groups: [] }
}
const access = (create: boolean): FunctionAccess => {
  const codes = ['surface.backend.access', 'station:read', ...(create ? ['station:update'] : [])]
  return {
    surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:read', 'station:update'],
    organization_permissions: [{ organization_id: orgA, surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: codes, version: 1, is_company_permission_owner: false }],
    route_permissions: [{ path: '/api/iot/admin/v1/stations', method: 'POST', permission_code: 'station:update', surface: 'BACKEND' }],
  }
}
function open(extra = '', create = true) {
  window.history.replaceState(null, '', `/?workspace=stations&company_id=${orgA}${extra}`)
  return render(<PermissionContext.Provider value={access(create)}><CompanyScope><PlacesWorkspace roles={['ORG_ADMIN']} /></CompanyScope></PermissionContext.Provider>)
}
const row = async (name: string) => (await screen.findByRole('button', { name })).closest('li')!
async function fillNewBase(located = true) {
  fireEvent.click(await screen.findByRole('button', { name: '新建基地' }))
  const drawer = within(screen.getByRole('dialog', { name: '新建基地' }))
  const choose = (label: string, value: string) => fireEvent.change(drawer.getByRole('combobox', { name: label }), { target: { value } })
  fireEvent.change(drawer.getByRole('textbox', { name: /基地名称/ }), { target: { value: ' 新基地 ' } })
  choose('省份', '广东省'); choose('城市', '阳江市'); choose('区县', '江城区')
  const save = drawer.getByRole('button', { name: '保存' })
  if (located) await waitFor(() => expect(save).toBeEnabled())
  return save
}

beforeEach(() => {
  resetCompanySelection(); resetCompanyNames(); window.localStorage.clear()
  wholeCompany = true
  bases = {
    [orgA]: [
      base(1, '东平基地', { pond_count: 2, field_count: 1, boxes: { total: 3, attention: 1 }, city: '阳江市', district: '江城区', address_detail: '东平镇' }),
      base(2, '果园基地', { field_count: 1, boxes: { total: 1, attention: 0 } }),
      base(3, '空基地'),
      base(4, '看不到设备的基地', { boxes: null }),
      base(5, '旧基地', { status: 'INACTIVE' }),
    ],
    [orgB]: [base(6, '乙公司基地')],
  }
  request.mockReset().mockImplementation(respond)
  adminApi.mutate.mockReset().mockResolvedValue(created)
  loadRegionMap.mockReset().mockResolvedValue(region)
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(request as never)
})
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

it('一行一个基地：地址、几口塘几块地、设备情况；点一行进基地页', async () => {
  open()
  const first = await row('东平基地')
  expect(first).toHaveTextContent('广东省阳江市江城区东平镇')
  expect(first).toHaveTextContent('2 口塘 · 1 块地')
  expect(first).toHaveTextContent('1 台要处理')
  expect(await row('果园基地')).toHaveTextContent('正常')
  expect(await row('空基地')).toHaveTextContent('没有设备')
  expect(await row('看不到设备的基地')).not.toHaveTextContent(/没有设备|正常|要处理/)
  fireEvent.click(screen.getByRole('button', { name: '东平基地' }))
  expect(param('base_id')).toBe(id(1))
  expect(await screen.findByRole('heading', { level: 1, name: '东平基地' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '返回基地列表' }))
  expect(param('base_id')).toBeNull()
  expect(await row('果园基地')).toBeInTheDocument()
})

it('按名称和地址搜索；已停用的收在底部，跟着一起搜；多了分页', async () => {
  bases[orgA].push(...Array.from({ length: 20 }, (_, index) => base(7, `分场${index + 1}`, { station_id: 'more-' + index, city: '湛江市', district: '徐闻县' })))
  open()
  await row('东平基地')
  expect(screen.queryByRole('button', { name: '旧基地' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '看已停用的基地（1）' }))
  expect(await row('旧基地')).toHaveTextContent('已停用')
  expect(screen.queryByRole('button', { name: '分场20' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '下一页' }))
  expect(await row('分场20')).toBeInTheDocument()
  fireEvent.change(screen.getByRole('searchbox', { name: '搜索基地' }), { target: { value: '江城' } })
  expect(screen.getAllByRole('listitem')).toHaveLength(1)
  expect(await row('东平基地')).toBeInTheDocument()
})

it('新建基地：选完地区自动定位，保存后直接进这个基地', async () => {
  open()
  fireEvent.click(await fillNewBase())
  await waitFor(() => expect(param('base_id')).toBe(created.station_id))
  const [path, method, body] = adminApi.mutate.mock.calls[0]
  expect([path, method]).toEqual(['/stations', 'POST'])
  expect(body).toMatchObject({ organization_id: orgA, name: '新基地', station_type: 'MIXED', province: '广东省', city: '阳江市', district: '江城区', remote_monitoring: { enabled: true, ownership_status: 'CONFIRMED' } })
  // 区域图是国测局坐标，存的是 GPS 坐标，相差几百米
  expect(Math.abs(body.longitude - region.center[0])).toBeLessThan(0.01)
  expect(Math.abs(body.latitude - region.center[1])).toBeLessThan(0.01)
  expect(body).not.toHaveProperty('address_detail')
  expect(await screen.findByRole('heading', { level: 1, name: '新基地' })).toBeInTheDocument()
})

it('区域图都读不出来也能建：不带坐标', async () => {
  loadRegionMap.mockRejectedValue(new Error('REGION_UNAVAILABLE'))
  open()
  fireEvent.click(await fillNewBase())
  await waitFor(() => expect(param('base_id')).toBe(created.station_id))
  const body = adminApi.mutate.mock.calls[0][2]
  expect(body).not.toHaveProperty('latitude')
  expect(body).not.toHaveProperty('remote_monitoring')
  expect(loadRegionMap.mock.calls.map(([code]) => code)).toEqual(['441702', '441700', '440000'])
  expect(loadRegionMap).toHaveBeenCalledTimes(3)
})

it('结果不明时表单锁住，也不能重新读取地图', async () => {
  loadRegionMap.mockRejectedValue(new Error('REGION_UNAVAILABLE'))
  adminApi.mutate.mockRejectedValueOnce(Object.assign(new Error('x'), { reasonCode: 'NETWORK_UNAVAILABLE' }))
  open()
  const save = await fillNewBase()
  expect(screen.getByRole('button', { name: '重新读取' })).toBeEnabled()
  fireEvent.click(save)
  await screen.findByText('还不确定有没有保存成功，请再点一次。')
  expect(screen.getByRole('button', { name: '重新读取' })).toBeDisabled()
})

it('网断后再点保存用同一个编号', async () => {
  adminApi.mutate.mockRejectedValueOnce(Object.assign(new Error('x'), { reasonCode: 'NETWORK_UNAVAILABLE' }))
  open()
  const save = await fillNewBase()
  fireEvent.click(save)
  await screen.findByRole('alert')
  expect(screen.getByRole('textbox', { name: /基地名称/ })).toBeDisabled()
  fireEvent.click(save)
  await waitFor(() => expect(param('base_id')).toBe(created.station_id))
  const [first, second] = adminApi.mutate.mock.calls
  expect(second[3].idempotencyKey).toBe(first[3].idempotencyKey)
  expect(second[2]).toEqual(first[2])
})

/** 现在刷新页面，浏览器会不会先提醒。 */
const warnsOnLeave = () => !window.dispatchEvent(new Event('beforeunload', { cancelable: true }))
it('填了没存、保存中、结果不明时刷新页面会提醒；存好后不再提醒', async () => {
  let fail!: (reason: unknown) => void
  adminApi.mutate.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
  open()
  expect(warnsOnLeave()).toBe(false)
  const save = await fillNewBase()
  expect(warnsOnLeave()).toBe(true)
  fireEvent.click(save)
  expect(warnsOnLeave()).toBe(true)
  await act(async () => { fail(Object.assign(new Error('x'), { reasonCode: 'NETWORK_UNAVAILABLE' })) })
  expect(warnsOnLeave()).toBe(true)
  fireEvent.click(save)
  await waitFor(() => expect(param('base_id')).toBe(created.station_id))
  expect(warnsOnLeave()).toBe(false)
})

it('自动定位一共最多等 8 秒：之后能保存，迟到的位置不用', async () => {
  const pending: Array<{ resolve: (value: unknown) => void; reject: (reason: Error) => void }> = []
  loadRegionMap.mockImplementation(() => new Promise((resolve, reject) => { pending.push({ resolve, reject }) }))
  open()
  await row('东平基地')
  vi.useFakeTimers({ shouldAdvanceTime: true })
  const save = await fillNewBase(false)
  await act(() => vi.advanceTimersByTimeAsync(5_000))
  await act(async () => { pending[0].reject(new Error('REGION_UNAVAILABLE')) })
  expect(pending).toHaveLength(2)
  expect(save).toBeDisabled()
  await act(() => vi.advanceTimersByTimeAsync(3_100))
  expect(save).toBeEnabled()
  await act(async () => { pending[1].resolve(region) })
  fireEvent.click(save)
  await waitFor(() => expect(param('base_id')).toBe(created.station_id))
  expect(adminApi.mutate.mock.calls[0][2]).not.toHaveProperty('latitude')
  expect(pending).toHaveLength(2)
})

it('没有“基地设置”权限的人看不到“新建基地”', async () => {
  open('', false)
  await row('东平基地')
  expect(screen.queryByRole('button', { name: '新建基地' })).toBeNull()
})

it('只管部分基地的人看不到“新建基地”，一个基地都没有时也一样', async () => {
  wholeCompany = false
  const view = open()
  await row('东平基地')
  expect(screen.queryByRole('button', { name: '新建基地' })).toBeNull()
  view.unmount()
  bases[orgA] = []
  open()
  expect(await screen.findByText('还没有基地')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '新建基地' })).toBeNull()
})

it('数据库连着两次拒绝同一次提交：说没有保存成功，放开表单，再存换新编号', async () => {
  const rejected = () => Object.assign(new Error('x'), { reasonCode: 'DATABASE_OPERATION_REJECTED', status: 409 })
  const offline = Object.assign(new Error('x'), { reasonCode: 'NETWORK_UNAVAILABLE' })
  adminApi.mutate.mockRejectedValueOnce(rejected()).mockRejectedValueOnce(offline).mockRejectedValueOnce(rejected()).mockRejectedValueOnce(rejected())
  open()
  const save = await fillNewBase()
  const name = screen.getByRole('textbox', { name: /基地名称/ })
  // 中间断过网就不算连着两次
  for (const times of [1, 2, 3]) {
    fireEvent.click(save)
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledTimes(times))
    expect(await screen.findByText('还不确定有没有保存成功，请再点一次。')).toBeInTheDocument()
    await waitFor(() => expect(save).toBeEnabled())
    expect(name).toBeDisabled()
  }
  fireEvent.click(save)
  expect(await screen.findByText('没有保存成功，请稍后再试。')).toBeInTheDocument()
  expect(name).toBeEnabled()
  fireEvent.click(save)
  await waitFor(() => expect(param('base_id')).toBe(created.station_id))
  const keys = adminApi.mutate.mock.calls.map(call => call[3].idempotencyKey)
  expect(new Set(keys.slice(0, 4)).size).toBe(1)
  expect(keys[4]).not.toBe(keys[0])
})

it('新建基地被说不在范围内：告诉他只管部分基地', async () => {
  adminApi.mutate.mockRejectedValueOnce(Object.assign(new Error('SCOPE_FORBIDDEN'), { reasonCode: 'SCOPE_FORBIDDEN', status: 403 }))
  open()
  const save = await fillNewBase()
  fireEvent.click(save)
  expect(await screen.findByText('你只管部分基地，不能新建基地。')).toBeInTheDocument()
  expect(screen.getByRole('textbox', { name: /基地名称/ })).toBeEnabled()
})

it('建好了但没启用：照样打开这个基地，能再试一次', async () => {
  adminApi.mutate.mockResolvedValueOnce({ ...created, status: 'INACTIVE', version: 1 })
  bases[orgA].push(base(9, '新基地', { status: 'INACTIVE', version: 1 }))
  open()
  fireEvent.click(await fillNewBase())
  expect(await screen.findByRole('heading', { level: 1, name: '新基地' })).toBeInTheDocument()
  expect(param('base_id')).toBe(created.station_id)
  expect(screen.getByText('还没启用')).toBeInTheDocument()
})

it('别的页面带 station_id 过来：是这家公司的就打开，不是就显示列表', async () => {
  const view = open(`&station_id=${id(1)}`)
  expect(await screen.findByRole('heading', { level: 1, name: '东平基地' })).toBeInTheDocument()
  expect([param('base_id'), param('station_id')]).toEqual([id(1), null])
  view.unmount()
  open(`&station_id=${id(6)}`)
  expect(await row('东平基地')).toBeInTheDocument()
  expect([param('base_id'), param('station_id')]).toEqual([null, null])
})

it('换公司后，上一家迟到的新建结果不改地址栏、不打开基地', async () => {
  let finish!: (value: unknown) => void
  adminApi.mutate.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  open()
  fireEvent.click(await fillNewBase())
  await waitFor(() => expect(finish).toBeTypeOf('function'))
  openCompany(orgB)
  expect(await row('乙公司基地')).toBeInTheDocument()
  await act(async () => { finish(created) })
  expect(param('base_id')).toBeNull()
  expect(await row('乙公司基地')).toBeInTheDocument()
})
