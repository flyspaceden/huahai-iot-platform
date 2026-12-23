// 基地页：塘、地块、盒子、分组、停用恢复、启用、监测范围；一张表单几个请求时只重发没成功的；版本冲突先重读再说。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient } from '../api/farm'
import CompanyScope from '../CompanyScope'
import { resetCompanyNames } from '../companyContext'
import { resetCompanySelection } from '../companySelection'
import type { FunctionAccess } from '../functionPermissions'
import { PermissionContext } from '../PermissionContext'
import { reading } from '../test/devicesMock'
import type { BaseDetail, Unit, UnitBox, WeatherStation } from './places.api'
import PlacesWorkspace from './PlacesWorkspace'

const { adminApi, loadRegionMap } = vi.hoisted(() => ({ adminApi: { mode: 'api' as const, mutate: vi.fn() }, loadRegionMap: vi.fn() }))
vi.mock('../api', () => ({ adminApi }))
vi.mock('../stationLocation', async importOriginal => ({ ...await importOriginal<typeof import('../stationLocation')>(), loadRegionMap }))

const org = '20000000-0000-4000-8000-00000000000a', otherOrg = '20000000-0000-4000-8000-00000000000b', station = '10000000-0000-4000-8000-000000000001'
const root = `/organizations/${org}`
const ALL = ['structure.unit.create', 'structure.unit.update', 'structure.unit.move_group', 'structure.group.create', 'structure.group.update']
const group = (n: number, name: string, can_add = true) => ({ group_id: 'g' + n, name, status: 'ACTIVE' as const, version: 1, can_add })
const unit = (n: number, more: Partial<Unit> = {}): Unit => ({
  unit_id: 'u' + n, group_id: 'g1', unit_type: 'POND', name: `${n}号塘`, code: String(n), area_value: '5.000', area_unit: '亩', status: 'ACTIVE', version: 3,
  raising: null, crop_code: null, crop_name: null, soil_texture: null, field_capacity_pct: null, profile_version: 0, cycle_open: false, boxes: [], has_cameras: false, ...more,
})
const plot = (more: Partial<Unit> = {}) => unit(9, { unit_type: 'FIELD', name: '一号地', code: null, crop_code: 'LONGAN', crop_name: '龙眼', profile_version: 2, ...more })
const boxOn = (n: number, more: Partial<UnitBox> = {}): UnitBox => ({
  gateway_id: 'b' + n, name: n + '号盒子', label: '正常', attention: false, state: 'NORMAL', state_text: null, next_action: null, next_device_id: null, notices: [], onboarding: null, ...more,
})
const probeOn = (more: Partial<WeatherStation> = {}): WeatherStation => ({
  device_id: 'p1', name: '果园气象站', gateway_id: 'b1', gateway_name: '1号盒子', unit_id: 'u9', unit_name: '一号地', state: 'NORMAL', state_label: '正常', attention: false,
  readings: [reading({ label: '空气温度', value: 26.4, unit: '℃' })], ...more,
})
const monitoring = { enabled: true, bbox_wgs84: [111.9, 21.8, 112, 21.9] as [number, number, number, number], ownership_status: 'UNCONFIRMED' as const, revision: 1, updated_at: '2026-12-01T00:00:00Z' }
const region = { code: '441702', name: '江城区', center: [111.95, 21.85], geometry: { type: 'Polygon', coordinates: [[[111, 21], [113, 21], [113, 23], [111, 23], [111, 21]]] } }
const failure = (reasonCode: string, status: number, message = 'x') => Object.assign(new Error(message), { reasonCode, status })
const offline = () => failure('NETWORK_UNAVAILABLE', 0)

let base: BaseDetail, permissions: string[], adminCodes: string[]
/** 按“方法 路径”换掉默认回应。 */
let override: Record<string, (body: Record<string, unknown>) => unknown>
const request = vi.fn()
const writes = () => request.mock.calls.filter(([, method]) => method && method !== 'GET').map(([path, method, body]) => ({ call: `${method} ${String(path).replace(root, '')}`, body }))
const reads = () => request.mock.calls.filter(([path]) => String(path).endsWith('/bases/' + station)).length

async function respond(path: string, method = 'GET', body: Record<string, unknown> = {}): Promise<unknown> {
  if (path.startsWith('/me/companies')) return { items: [{ organization_id: org, name: '甲水产公司' }], has_more: false, next_cursor: null }
  const at = path.replace(root, ''), custom = override[`${method} ${at}`]
  if (custom) return custom(body)
  if (at === '/bootstrap') return { organization: { organization_id: org, name: '甲水产公司' }, member: { permissions } }
  if (at === '/crops') return { items: [{ code: 'LONGAN', name: '龙眼' }, { code: 'LYCHEE', name: '荔枝' }] }
  if (at === '/bases') return { items: [base] }
  if (at === '/bases/' + station) return structuredClone(base)
  if (method === 'GET') throw failure('RESOURCE_NOT_FOUND', 404)
  if (at === '/units') {
    const created = unit(base.units.length + 1, { ...body, group_id: String(body.group_id ?? 'g1') } as Partial<Unit>)
    base.units.push(created)
    return created
  }
  if (at === '/groups') { base.groups.push(group(base.groups.length + 1, String(body.name))); return base.groups.at(-1) }
  const target = base.units.find(item => at.startsWith('/units/' + item.unit_id))!
  if (at.endsWith('/field-profile')) { Object.assign(target, { crop_code: body.crop_code, crop_name: '荔枝', profile_version: target.profile_version + 1 }); return { unit_id: target.unit_id, version: target.profile_version } }
  const { client_command_id: _key, expected_version: _version, reason: _reason, ...changes } = body
  Object.assign(target, changes, { version: target.version + 1 })
  return at.endsWith('/group-moves') ? { unit: target } : target
}
function access(): FunctionAccess {
  const route = (path: string, method: string, permission_code: string) => ({ path: '/api/iot/admin/v1' + path, method, permission_code, surface: 'BACKEND' })
  const company = (organization_id: string, codes: string[]) => ({ organization_id, surface_mode: 'BACKEND_AND_SCREEN' as const, effective_permissions: ['surface.backend.access', ...codes], version: 1, is_company_permission_owner: false })
  const every = ['station:update', 'gateway:read', 'gateway:create']
  return {
    surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', ...every, ...adminCodes.filter(code => code === 'admin_job:create')],
    // 别家公司什么都能做，不能算到这家头上
    organization_permissions: [company(org, adminCodes), company(otherOrg, every)],
    route_permissions: [route('/stations/{station_code}', 'PATCH', 'station:update'), route('/gateway-onboardings', 'GET', 'gateway:read'), route('/gateway-onboardings', 'POST', 'gateway:create')],
  }
}
async function open(roles = ['ORG_ADMIN']) {
  window.history.replaceState(null, '', `/?workspace=stations&company_id=${org}&base_id=${station}`)
  const view = render(<PermissionContext.Provider value={access()}><CompanyScope><PlacesWorkspace roles={roles} /></CompanyScope></PermissionContext.Provider>)
  await screen.findByRole('heading', { level: 1, name: '东平基地' })
  return view
}
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
const fill = (name: string | RegExp, value: string) => fireEvent.change(screen.getByRole('textbox', { name }), { target: { value } })
const choose = (name: string | RegExp, value: string) => fireEvent.change(screen.getByRole('combobox', { name }), { target: { value } })
const row = (name: string) => screen.getByText(name).closest('li')!
const closed = () => waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
function menu() {
  const button = screen.queryByRole('button', { name: '更多' })
  if (!button) return []
  if (button.getAttribute('aria-expanded') === 'false') fireEvent.click(button)
  return screen.getAllByRole('menuitem').map(item => item.textContent)
}
const pick = (name: string) => { menu(); fireEvent.click(screen.getByRole('menuitem', { name })) }

beforeEach(() => {
  resetCompanySelection(); resetCompanyNames(); window.localStorage.clear()
  permissions = ALL; adminCodes = ['station:update', 'gateway:read', 'gateway:create']; override = {}
  base = {
    station_id: station, station_code: 'S1', name: '东平基地', status: 'ACTIVE', version: 4, province: '广东省', city: '阳江市', district: '江城区', address_detail: '东平镇',
    pond_count: 0, field_count: 0, boxes: { total: 0, attention: 0 }, latitude: 21.85, longitude: 111.95, remote_monitoring: monitoring, whole_station: true,
    groups: [group(1, '默认分组')], units: [], weather_sources: 0, weather_stations: [], station_boxes: [], weather_full: false, cameras: 0,
  }
  request.mockReset().mockImplementation(respond)
  adminApi.mutate.mockReset().mockImplementation(async (_path, _method, { version: _version, target_status, ...changes }) => {
    Object.assign(base, changes, target_status ? { status: target_status } : {}, { version: base.version + 1 })
    return { station_id: station, station_code: 'S1', organization_id: org, name: base.name, status: base.status, version: base.version }
  })
  loadRegionMap.mockReset().mockResolvedValue(region)
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(request as never)
})
afterEach(() => { vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

it('空基地先问建什么；建第一口塘不出现分组', async () => {
  base.groups = []
  await open()
  expect(screen.getByRole('heading', { name: '这个基地先建什么？' })).toBeInTheDocument()
  click('塘')
  expect(screen.queryByText(/分组/)).toBeNull()
  fill(/塘号/, '1'); fill(/面积/, '5'); click('保存')
  await closed()
  expect(writes()).toEqual([{ call: 'POST /units', body: { client_command_id: expect.any(String), station_id: station, unit_type: 'POND', code: '1', name: '1号塘', area_value: '5', area_unit: '亩' } }])
  await waitFor(() => expect(row('1号塘')).toBeInTheDocument())
  expect(within(row('1号塘')).getByRole('link', { name: '给1号塘加盒子' })).toBeInTheDocument()
})

it('塘号里已经写了“塘”，名字不再多加“号塘”', async () => {
  await open()
  click('塘'); fill(/塘号/, '9号塘'); click('保存')
  await closed()
  expect(writes()[0]!.body).toMatchObject({ name: '9号塘' })
})

it('新建地块一次请求带作物和土壤', async () => {
  await open()
  click('地块')
  await screen.findByRole('option', { name: '龙眼' })
  fill(/地块名称/, '一号地'); choose(/作物/, 'LONGAN'); fill(/面积/, '10.5'); choose('土壤质地', 'LOAM'); fill(/田间持水量/, '30'); click('保存')
  await closed()
  expect(writes()).toEqual([{ call: 'POST /units', body: { client_command_id: expect.any(String), station_id: station, unit_type: 'FIELD', name: '一号地', crop_code: 'LONGAN', area_value: '10.5', area_unit: '亩', soil_texture: 'LOAM', field_capacity_pct: '30' } }])
})

it('每行按盒子显示：没有盒子是“加盒子”，有盒子显示状态；两台各一条；停用的基地不能加', async () => {
  base.units = [unit(1), unit(2, { boxes: [boxOn(1)] }), unit(3, { boxes: [boxOn(2, { label: '离线', state: 'OFFLINE', attention: true }), boxOn(3, { label: '安装中', state: 'INSTALLING', attention: true })] }), unit(4, { boxes: null })]
  const view = await open()
  const query = (link: HTMLElement) => Object.fromEntries(new URL((link as HTMLAnchorElement).href).searchParams)
  expect(query(within(row('1号塘')).getByRole('link', { name: '给1号塘加盒子' }))).toEqual({ workspace: 'add-box', company_id: org, station_id: station, unit_id: 'u1' })
  expect(query(within(row('2号塘')).getByRole('link', { name: /正常/ }))).toEqual({ workspace: 'device', company_id: org, device_id: 'b1' })
  expect(within(row('3号塘')).getAllByRole('link').map(link => link.textContent)).toEqual(['2号盒子离线', '3号盒子安装中'])
  expect(within(row('4号塘')).queryByRole('link')).toBeNull()
  view.unmount()
  base.status = 'INACTIVE'
  const stopped = await open()
  expect(screen.queryByRole('link', { name: /加盒子/ })).toBeNull()
  expect(screen.queryByRole('button', { name: /新建/ })).toBeNull()
  stopped.unmount()
  // 只有别家公司能加盒子
  base.status = 'ACTIVE'; adminCodes = []
  await open()
  expect(screen.queryByRole('link', { name: /加盒子/ })).toBeNull()
})

const address = () => Object.fromEntries(new URLSearchParams(window.location.search))
it.each<[string, Partial<UnitBox>, Record<string, string>]>([
  ['查原因', { state: 'OFFLINE', next_action: 'DIAGNOSE' }, { workspace: 'device', device_id: 'b1', act: 'DIAGNOSE' }],
  ['当场读一次', { state: 'PROBE_NO_DATA', next_action: 'READ_NOW', next_device_id: 'p1' }, { workspace: 'device', device_id: 'b1', act: 'READ_NOW' }],
  ['加探头', { state: 'NO_PROBE', next_action: 'ADD_PROBE' }, { workspace: 'add-probe', device_id: 'b1' }],
  ['去接入排查', { state: 'ACCESS_STOPPED', next_action: 'TROUBLESHOOT' }, { workspace: 'access-check', q: 'b1' }],
  ['接着装', { state: 'INSTALLING', next_action: 'RESUME_INSTALL', onboarding: { session_id: 's', step: null, mine: true, actor_name: null, expires_at: '', restartable: false } }, { workspace: 'add-box', station_id: station, unit_id: 'u1', device_id: 'b1' }],
])('状态后面的按钮直接打开那件事：%s', async (label, box, target) => {
  adminCodes = ['gateway:create', 'sensor:create', ...(label === '去接入排查' ? ['admin_job:create'] : [])]
  base.units = [unit(1, { boxes: [boxOn(1, { label: '要处理', state_text: '这里有件事', attention: true, ...box })] })]
  await open()
  expect(row('1号塘')).toHaveTextContent('这里有件事')
  click(`${label}：1号盒子`)
  expect(address()).toEqual({ company_id: org, ...target })
})

it('没有权限、别人正在装：只有状态，没有按钮', async () => {
  adminCodes = ['gateway:create']
  base.units = [unit(1, { boxes: [boxOn(1, { state: 'NO_PROBE', next_action: 'ADD_PROBE' })] }),
    unit(2, { boxes: [boxOn(2, { state: 'INSTALLING', next_action: 'RESUME_INSTALL', onboarding: { session_id: 's', step: null, mine: false, actor_name: null, expires_at: '', restartable: false } })] })]
  await open()
  expect(screen.queryByRole('button', { name: /加探头|接着装/ })).toBeNull()
})

it('更多里有“加气象站”，没有塘和地块时也有；没有加探头权限的没有', async () => {
  adminCodes = ['sensor:create']
  const view = await open()
  expect(screen.getByRole('heading', { name: '这个基地先建什么？' })).toBeInTheDocument()
  pick('加气象站')
  expect(address()).toEqual({ workspace: 'add-weather', company_id: org, station_id: station })
  view.unmount()
  adminCodes = []
  await open()
  expect(menu()).not.toContain('加气象站')
})

it('气象站一段：列出探头、在哪台盒子、读数，点开是盒子页；看不到设备的人没有这一段', async () => {
  base.units = [plot()]; base.weather_sources = 1
  base.weather_stations = [probeOn(), probeOn({ device_id: 'p2', name: '二号气象站', state: 'NO_DATA', state_label: '没数据', attention: true, readings: [] })]
  const view = await open()
  const section = within(screen.getByRole('region', { name: '气象站' }))
  const [first, second] = section.getAllByRole('listitem')
  for (const text of ['果园气象站', '1号盒子', '一号地', '空气温度', '26.4 ℃']) expect(first).toHaveTextContent(text)
  expect(second).toHaveTextContent('没数据')
  expect(Object.fromEntries(new URL(within(first).getByRole<HTMLAnchorElement>('link').href).searchParams)).toEqual({ workspace: 'device', company_id: org, device_id: 'b1' })
  view.unmount()
  base.weather_stations = null
  await open()
  expect(screen.queryByRole('region', { name: '气象站' })).toBeNull()
})

it('单独装在基地上的盒子列在气象站一段；还没装好的能接着装；有它就不能停用基地', async () => {
  adminCodes = ['station:update', 'gateway:create', 'sensor:create']
  base.station_boxes = [{ ...boxOn(1), name: '气象盒子', state: 'NO_PROBE', label: '没探头', attention: true, next_action: 'ADD_PROBE' }]
  const view = await open()
  const section = within(screen.getByRole('region', { name: '气象站' }))
  expect(section.getByText('气象盒子')).toBeInTheDocument()
  pick('停用基地')
  expect(await screen.findByText('这个基地名下还有盒子，暂时不能停用。')).toBeInTheDocument()
  view.unmount()
  // 气象站已经列出来、又没事要做：不再单列盒子
  base.station_boxes = [boxOn(1)]
  base.weather_stations = [probeOn({ gateway_name: '气象盒子', unit_id: null, unit_name: '基地气象站' })]
  await open()
  const rows = within(screen.getByRole('region', { name: '气象站' })).getAllByRole('listitem')
  expect(rows).toHaveLength(1)
  expect(rows[0]).toHaveTextContent('气象盒子')
})

it('气象来源满了：写明没算进去，能去设置；没满不写；没有气象权限的人没有入口', async () => {
  const full = '气象来源已满 30 个，新加的没算进去'
  permissions = [...ALL, 'iot.weather.read']
  Object.assign(base, { units: [plot()], weather_stations: [probeOn()], weather_sources: 30 })
  const view = await open()
  expect(screen.queryByText(full)).toBeNull()
  view.unmount()
  base.weather_full = true
  const told = await open()
  expect(screen.getByText(full)).toBeInTheDocument()
  click('设置气象站')
  expect(await screen.findByRole('dialog', { name: '气象站' })).toBeInTheDocument()
  told.unmount()
  permissions = ALL
  await open()
  expect(screen.queryByText(full)).toBeNull()
})

it('两个以上分组才显示分组；换组走调组接口；没有调组权限只能看', async () => {
  base.units = [unit(1)]
  const one = await open()
  click('修改1号塘')
  expect(screen.queryByText(/分组/)).toBeNull()
  one.unmount()
  base.groups.push(group(2, '东区'))
  const two = await open()
  expect(row('1号塘')).toHaveTextContent('默认分组')
  click('修改1号塘'); choose('分组', 'g2'); click('保存')
  await closed()
  expect(writes()).toEqual([{ call: 'POST /units/u1/group-moves', body: { client_command_id: expect.any(String), expected_version: 3, group_id: 'g2', reason: '在基地页修改' } }])
  await waitFor(() => expect(row('1号塘')).toHaveTextContent('东区'))
  two.unmount()
  permissions = ['structure.unit.update']
  await open()
  click('修改1号塘')
  expect(screen.getByRole('combobox', { name: '分组' })).toBeDisabled()
})

it('修改不问原因，提交“在基地页修改”', async () => {
  base.units = [unit(1)]
  await open()
  click('修改1号塘')
  expect(screen.queryByRole('textbox', { name: /原因/ })).toBeNull()
  expect(screen.getByRole('textbox', { name: /面积/ })).toHaveValue('5')
  fill(/塘号/, '2'); fill(/面积/, '6'); click('保存')
  await closed()
  expect(writes()).toEqual([{ call: 'PATCH /units/u1', body: { client_command_id: expect.any(String), expected_version: 3, code: '2', name: '2号塘', area_value: '6', area_unit: '亩', reason: '在基地页修改' } }])
})

it('改塘又换组：第二步没成功时不说已保存，再点只发第二步，用第一步之后的版本', async () => {
  base.units = [unit(1)]; base.groups.push(group(2, '东区'))
  const move = 'POST /units/u1/group-moves'
  override[move] = () => { delete override[move]; throw offline() }
  await open()
  click('修改1号塘'); fill(/面积/, '6'); choose('分组', 'g2'); click('保存')
  expect(await screen.findByText('还不确定有没有保存成功，请再点一次。')).toBeInTheDocument()
  expect(screen.getByRole('dialog')).toBeInTheDocument()
  click('保存')
  await closed()
  const sent = writes()
  expect(sent.map(item => item.call)).toEqual(['PATCH /units/u1', move, move])
  expect(sent[1].body).toMatchObject({ expected_version: 4, group_id: 'g2' })
  expect(sent[2].body).toEqual(sent[1].body)
})

it('改地块又改作物：作物没存上时抽屉不关，再点只发作物', async () => {
  base.units = [plot()]
  const save = 'PUT /units/u9/field-profile'
  override[save] = () => { delete override[save]; throw failure('VALIDATION_FAILED', 422, '这个作物已停用') }
  await open()
  click('修改一号地')
  await screen.findByRole('option', { name: '荔枝' })
  fill(/地块名称/, '二号地'); choose(/作物/, 'LYCHEE'); click('保存')
  expect(await screen.findByRole('alert')).toHaveTextContent('作物还没保存')
  click('保存')
  await closed()
  const sent = writes()
  expect(sent.map(item => item.call)).toEqual(['PATCH /units/u9', save, save])
  expect(sent[2].body).toMatchObject({ expected_version: 2, crop_code: 'LYCHEE' })
})

it('停用：在养的塘先提醒；装着盒子时显示服务端的话；停用后能恢复', async () => {
  base.units = [unit(1, { raising: '草鱼', cycle_open: true })]
  const patch = 'PATCH /units/u1'
  override[patch] = () => { delete override[patch]; throw failure('UNIT_BOX_INSTALLED', 409, '这里还装着盒子，请先拆回或换到别的地方 · trace_id=t1') }
  await open()
  click('修改1号塘'); click('停用')
  const confirm = await screen.findByRole('alertdialog')
  expect(confirm).toHaveTextContent('这口塘还在养')
  fireEvent.click(within(confirm).getByRole('button', { name: '停用' }))
  expect(await within(confirm).findByText('这里还装着盒子，请先拆回或换到别的地方')).toBeInTheDocument()
  fireEvent.click(within(confirm).getByRole('button', { name: '停用' }))
  await closed()
  expect(writes().at(-1)!.body).toEqual({ client_command_id: expect.any(String), expected_version: 3, status: 'INACTIVE', reason: '在基地页修改' })
  fireEvent.click(await screen.findByRole('button', { name: '看已停用的（1）' }))
  click('恢复1号塘')
  await waitFor(() => expect(screen.queryByRole('button', { name: /已停用的/ })).toBeNull())
  expect(writes().at(-1)!.body).toMatchObject({ expected_version: 4, status: 'ACTIVE' })
})

it('刚建好但没启用：显示“还没启用”，“再试一次”只启用不重建', async () => {
  Object.assign(base, { status: 'INACTIVE', version: 1 })
  await open()
  expect(screen.getByText('还没启用')).toBeInTheDocument()
  click('再试一次')
  expect(await screen.findByRole('heading', { name: '这个基地先建什么？' })).toBeInTheDocument()
  expect(screen.queryByText('还没启用')).toBeNull()
  expect(adminApi.mutate.mock.calls.map(([path, method, body]) => [path, method, body])).toEqual([['/stations/S1/transition', 'POST', { target_status: 'ACTIVE', version: 1 }]])
})

it('停用基地：已停用的塘里还有盒子也不发请求；看不到盒子时由服务端决定；停用后能恢复', async () => {
  const sentence = '这个基地名下还有盒子，暂时不能停用。'
  base.units = [unit(1, { status: 'INACTIVE', boxes: [boxOn(1)] })]
  const view = await open()
  pick('停用基地')
  expect(await screen.findByText(sentence)).toBeInTheDocument()
  expect(within(screen.getByRole('alertdialog')).queryByRole('button', { name: '停用' })).toBeNull()
  expect(adminApi.mutate).not.toHaveBeenCalled()
  view.unmount()
  base.units[0].boxes = null
  adminApi.mutate.mockRejectedValueOnce(failure('STATION_ACTIVE_GATEWAYS_PRESENT', 409))
  await open()
  pick('停用基地')
  await waitFor(() => expect(screen.getByRole('button', { name: '停用' })).toBeEnabled())
  click('停用')
  expect(await screen.findByText(sentence)).toBeInTheDocument()
  adminApi.mutate.mockRejectedValueOnce(failure('STATION_GATEWAYS_INSTALLED_ELSEWHERE', 409))
  click('停用')
  expect(await screen.findByText(/现在装在别的基地/)).toBeInTheDocument()
  click('停用')
  expect(await screen.findByRole('button', { name: '恢复' })).toBeInTheDocument()
  expect(adminApi.mutate.mock.calls.at(-1)![2]).toEqual({ target_status: 'INACTIVE', version: 4 })
  expect(screen.getByText('已停用')).toBeInTheDocument()
})

it('只分到一个塘组的人：没有名称和位置、停用基地、分组；新建塘带自己的 group_id', async () => {
  Object.assign(base, { whole_station: false, groups: [group(5, '东区')], units: [unit(1, { group_id: 'g5' })] })
  const view = await open()
  expect(menu()).toEqual(['新建地块'])
  click('新建塘'); fill(/塘号/, '2'); click('保存')
  await closed()
  expect(writes()[0].body).toMatchObject({ group_id: 'g5' })
  expect(writes()[0].body).not.toHaveProperty('station_id')
  view.unmount()
  base.groups = [group(5, '东区', false)]
  await open()
  expect(screen.queryByRole('button', { name: /新建/ })).toBeNull()
  expect(menu()).toEqual([])
})

it('没有“基地设置”权限：没有名称和位置、卫星监测范围、停用基地', async () => {
  const items = ['名称和位置', '卫星监测范围', '停用基地']
  const view = await open()
  expect(menu()).toEqual(expect.arrayContaining(items))
  view.unmount()
  adminCodes = []
  await open()
  expect(menu().filter(item => items.includes(item!))).toEqual([])
})

it('卫星监测范围：没有归属确认项，平台人员和公司负责人保存都只交范围', async () => {
  const owner = await open()
  pick('卫星监测范围')
  await screen.findByLabelText('监测范围宽度（公里）')
  expect(screen.queryByRole('checkbox', { name: /已核实此范围归属/ })).toBeNull()
  owner.unmount()
  await open(['PLATFORM_SUPER_ADMIN'])
  pick('卫星监测范围')
  await screen.findByLabelText('监测范围宽度（公里）')
  expect(screen.queryByRole('checkbox', { name: /已核实此范围归属/ })).toBeNull()
  fireEvent.change(screen.getByLabelText('监测范围宽度（公里）'), { target: { value: '3' } })
  click('保存')
  await closed()
  expect(adminApi.mutate.mock.calls.map(([path, method, body]) => [path, method, body])).toEqual([
    ['/stations/S1', 'PATCH', { remote_monitoring: { enabled: true, bbox_wgs84: expect.any(Array), ownership_status: 'CONFIRMED' }, version: 4 }],
  ])
})

it('改基地碰到版本冲突：其实存上了就当成功；别人改的就换成新版本再核对', async () => {
  await open()
  const rename = async (name: string) => { pick('名称和位置'); await screen.findByLabelText('点击选择基地位置'); fill(/基地名称/, name); click('保存') }
  // 第一次存上了但回应丢了
  adminApi.mutate.mockImplementationOnce(async () => { Object.assign(base, { name: '西平基地', version: 5 }); throw offline() })
  adminApi.mutate.mockRejectedValueOnce(failure('VERSION_CONFLICT', 409))
  await rename('西平基地')
  await screen.findByText('还不确定有没有保存成功，请再点一次。')
  click('保存')
  await closed()
  expect(await screen.findByRole('heading', { level: 1, name: '西平基地' })).toBeInTheDocument()
  // 别人改了详细地址
  adminApi.mutate.mockImplementationOnce(async () => { Object.assign(base, { address_detail: '新镇', version: 6 }); throw failure('VERSION_CONFLICT', 409) })
  await rename('南平基地')
  expect(await screen.findByText('别人刚改过，请核对后再保存。')).toBeInTheDocument()
  expect(screen.getByRole('textbox', { name: /详细地址/ })).toHaveValue('新镇')
  expect(screen.getByRole('textbox', { name: /基地名称/ })).toHaveValue('南平基地')
  click('保存')
  await closed()
  expect(adminApi.mutate.mock.calls.at(-1)![2]).toEqual({ name: '南平基地', version: 6 })
})

it('保存后重读失败：说明已保存，能再读；迟到的旧内容不盖掉新的', async () => {
  base.units = [unit(1)]
  await open()
  const read = `GET /bases/${station}`
  const waiting: Array<{ resolve: (value: unknown) => void; reject: (reason: unknown) => void }> = []
  override[read] = () => new Promise((resolve, reject) => { waiting.push({ resolve, reject }) })
  click('修改1号塘'); fill(/面积/, '6'); click('保存')
  await waitFor(() => expect(waiting).toHaveLength(1))
  await act(async () => { waiting[0].reject(offline()) })
  expect(screen.getByRole('status')).toHaveTextContent('已保存，最新内容没有读出来。')
  expect(row('1号塘')).toBeInTheDocument()
  click('重新读取'); click('重新读取')
  const [, older, newer] = waiting
  await act(async () => { newer.resolve(structuredClone(base)) })
  expect(row('1号塘')).toHaveTextContent('6 亩')
  await act(async () => { older.resolve({ ...structuredClone(base), units: [unit(1)] }) })
  expect(row('1号塘')).toHaveTextContent('6 亩')
  expect(reads()).toBe(4)
})

it('分组：能加、能改名；更多菜单用 Esc 关掉，焦点回到按钮', async () => {
  base.units = [unit(1)]
  override['PATCH /groups/g1'] = body => Object.assign(base.groups[0], { name: body.name, version: 2 })
  await open()
  menu()
  expect(screen.getByRole('menuitem', { name: '名称和位置' })).toHaveFocus()
  fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
  expect(screen.queryByRole('menu')).toBeNull()
  expect(screen.getByRole('button', { name: '更多' })).toHaveFocus()
  pick('分组'); fill('新分组', '东区'); click('加上')
  fireEvent.click(await screen.findByRole('button', { name: '改名：默认分组' }))
  fill('分组名称', '西区'); click('保存')
  await waitFor(() => expect(screen.getByRole('button', { name: '改名：西区' })).toBeInTheDocument())
  expect(writes()).toEqual([
    { call: 'POST /groups', body: { client_command_id: expect.any(String), station_id: station, name: '东区' } },
    { call: 'PATCH /groups/g1', body: { client_command_id: expect.any(String), expected_version: 1, name: '西区' } },
  ])
})

it('基地不存在或看不到：一句话加回列表', async () => {
  override[`GET /bases/${station}`] = () => { throw failure('RESOURCE_NOT_FOUND', 404) }
  window.history.replaceState(null, '', `/?workspace=stations&company_id=${org}&base_id=${station}`)
  render(<PermissionContext.Provider value={access()}><CompanyScope><PlacesWorkspace roles={['ORG_ADMIN']} /></CompanyScope></PermissionContext.Provider>)
  expect(await screen.findByText('没有找到这个基地')).toBeInTheDocument()
  click('回到基地列表')
  expect(await screen.findByRole('heading', { level: 1, name: '基地' })).toBeInTheDocument()
})

/* —— 审查与浏览器走查后的修正 —— */
it('塘按名称排，数字按大小；已停用的也一样', async () => {
  base.units = [unit(1, { name: '南10号塘' }), unit(2, { name: '南2号塘' }), unit(3, { name: '南1号塘' }), unit(4, { name: '北2号塘', status: 'INACTIVE' }), unit(5, { name: '北1号塘', status: 'INACTIVE' })]
  await open()
  click('看已停用的（2）')
  expect(screen.getAllByRole('listitem').map(item => item.querySelector('strong')!.textContent)).toEqual(['南1号塘', '南2号塘', '南10号塘', '北1号塘', '北2号塘'])
})

it('塘和地块很多：分页、按塘或地块和状态筛、按面积排；建好的翻到它那一页', async () => {
  base.units = [...Array.from({ length: 24 }, (_, index) => unit(index + 1, { boxes: index === 22 ? [boxOn(1, { attention: true, state: 'OFFLINE', label: '离线' })] : [] })), plot({ unit_id: 'f1', area_value: '1', area_unit: '公顷' })]
  await open()
  const names = () => within(screen.getByRole('region', { name: '塘和地块' })).getAllByRole('listitem').map(item => item.querySelector('strong')!.textContent)
  expect(names()).toHaveLength(20)
  fireEvent.click(screen.getByRole('radio', { name: /^地块/ }))
  expect(names()).toEqual(['一号地'])
  fireEvent.click(screen.getByRole('radio', { name: /^全部/ }))
  choose('状态', 'NEED')
  expect(names()).toEqual(['23号塘'])
  choose('状态', '')
  // 1 公顷 = 15 亩，比 5 亩大
  choose('排序', 'area')
  expect(names()[0]).toBe('一号地')
  choose('排序', '')
  click('新建塘'); fill(/塘号/, '30'); click('保存')
  await closed()
  await waitFor(() => expect(names()).toContain('30号塘'))
  expect(names()).not.toContain('1号塘')
})

it('没有看养殖记录的权限：不写“空塘”，停用时不说塘是空的', async () => {
  base.units = [unit(1, { raising: null, cycle_open: null })]
  await open()
  expect(row('1号塘')).not.toHaveTextContent(/空塘|在养/)
  click('修改1号塘')
  click('停用')
  expect(await screen.findByRole('alertdialog')).toHaveTextContent('以前的数据都保留，随时可以恢复。请先确认塘里没有在养。')
})

it('停用塘前重读：抽屉打开后才开始养的也提醒；重读失败不给确认', async () => {
  base.units = [unit(1)]
  const read = `GET /bases/${station}`
  await open()
  click('修改1号塘')
  override[read] = () => { delete override[read]; throw offline() }
  click('停用')
  expect(await screen.findByText('最新情况没有读出来，请再点一次。')).toBeInTheDocument()
  expect(screen.queryByRole('alertdialog')).toBeNull()
  base.units[0].cycle_open = true
  click('停用')
  expect(await screen.findByRole('alertdialog')).toHaveTextContent('这口塘还在养')
})

it('停用塘碰到版本冲突：请再试一次，在养提醒跟着最新情况', async () => {
  base.units = [unit(1)]
  const patch = 'PATCH /units/u1'
  override[patch] = () => { delete override[patch]; Object.assign(base.units[0], { version: 8, cycle_open: true }); throw failure('VERSION_CONFLICT', 409) }
  await open()
  click('修改1号塘'); click('停用')
  const confirm = await screen.findByRole('alertdialog')
  expect(confirm).not.toHaveTextContent('还在养')
  fireEvent.click(within(confirm).getByRole('button', { name: '停用' }))
  expect(await within(confirm).findByText('别人刚改过，请再试一次。')).toBeInTheDocument()
  expect(confirm).toHaveTextContent('这口塘还在养')
})

it('改基地被说不在范围内：不说不能新建基地', async () => {
  adminApi.mutate.mockRejectedValueOnce(failure('SCOPE_FORBIDDEN', 403, 'SCOPE_FORBIDDEN'))
  base.status = 'INACTIVE'
  await open()
  click('恢复')
  expect(await screen.findByText('当前账号没有此项权限，请联系公司负责人。')).toBeInTheDocument()
})

it('恢复塘、启用基地碰到版本冲突也说“请再试一次”', async () => {
  base.units = [unit(1, { status: 'INACTIVE' })]
  const patch = 'PATCH /units/u1'
  override[patch] = () => { base.units[0].version += 1; throw failure('VERSION_CONFLICT', 409) }
  const view = await open()
  click('看已停用的（1）'); click('恢复1号塘')
  expect(await screen.findByText('别人刚改过，请再试一次。')).toBeInTheDocument()
  view.unmount()
  base.status = 'INACTIVE'
  adminApi.mutate.mockImplementationOnce(async () => { base.version += 1; throw failure('VERSION_CONFLICT', 409) })
  await open()
  click('恢复')
  expect(await screen.findByText('别人刚改过，请再试一次。')).toBeInTheDocument()
})

it('停用基地：打开时重读，盒子已被别人拆走就能停用', async () => {
  base.units = [unit(1, { boxes: [boxOn(1)] })]
  await open()
  base.units[0].boxes = []
  pick('停用基地')
  const stop = await within(screen.getByRole('alertdialog')).findByRole('button', { name: '停用' })
  await waitFor(() => expect(stop).toBeEnabled())
  expect(screen.queryByText('这个基地名下还有盒子，暂时不能停用。')).toBeNull()
  fireEvent.click(stop)
  expect(await screen.findByText('已停用')).toBeInTheDocument()
})

/** 地图按一下方向键移动约 100 米。 */
async function nudge(times = 1) {
  const map = await screen.findByLabelText('点击选择基地位置')
  for (let n = 0; n < times; n += 1) fireEvent.keyDown(map, { key: 'ArrowRight' })
}
const warning = '位置移出了卫星监测范围，保存后范围会重新设，归属要重新确认。'
it('改位置：还在监测范围里只交坐标；移出去先说明，再按默认范围重设', async () => {
  base.remote_monitoring = { ...monitoring, ownership_status: 'CONFIRMED' }
  const view = await open()
  pick('名称和位置'); await nudge()
  expect(screen.queryByText(warning)).toBeNull()
  click('保存')
  await closed()
  expect(Object.keys(adminApi.mutate.mock.calls[0][2]).sort()).toEqual(['latitude', 'longitude', 'version'])
  view.unmount()
  Object.assign(base, { longitude: 111.9995 })
  const outside = await open()
  pick('名称和位置'); await nudge(2)
  // 放在固定的底栏里，不滚动也看得见
  const notice = screen.getByText(warning)
  expect(notice).toHaveAttribute('role', 'status')
  expect(notice.closest('footer')).toContainElement(screen.getByRole('button', { name: '保存' }))
  click('保存')
  await closed()
  expect(adminApi.mutate.mock.calls[1][2].remote_monitoring).toMatchObject({ enabled: true, ownership_status: 'CONFIRMED' })
  outside.unmount()
  Object.assign(base, { longitude: 111.9995, remote_monitoring: { ...monitoring, enabled: false } })
  await open()
  pick('名称和位置'); await nudge(2)
  expect(screen.queryByText(warning)).toBeNull()
})

it('有监测范围的基地换了地区、地图又读不出来：不说可以先保存，保存时请人重新读取', async () => {
  await open()
  pick('名称和位置')
  await screen.findByLabelText('点击选择基地位置')
  loadRegionMap.mockRejectedValue(new Error('REGION_UNAVAILABLE'))
  choose('区县', '阳东区')
  await waitFor(() => expect(screen.getByRole('button', { name: '保存' })).toBeEnabled())
  expect(screen.getByRole('alert')).toHaveTextContent('地图暂时读不出来。')
  expect(screen.queryByText(/可以先保存/)).toBeNull()
  click('保存')
  expect(await screen.findByText('还没有位置，请点“重新读取”。')).toBeInTheDocument()
  expect(adminApi.mutate).not.toHaveBeenCalled()
  loadRegionMap.mockResolvedValue(region)
  click('重新读取')
  await screen.findByLabelText('点击选择基地位置')
  expect(screen.queryByText('还没有位置，请点“重新读取”。')).toBeNull()
  click('保存')
  await closed()
  expect(adminApi.mutate).toHaveBeenCalledTimes(1)
})

it('停用基地重读到盒子：按钮换成“知道了”，焦点还在框里', async () => {
  await open()
  pick('停用基地')
  const dialog = screen.getByRole('alertdialog'), stop = await within(dialog).findByRole('button', { name: '停用' })
  await waitFor(() => expect(stop).toBeEnabled())
  base.units = [unit(1, { boxes: [boxOn(1)] })]
  stop.focus(); fireEvent.click(stop)
  await waitFor(() => expect(within(dialog).getByRole('button', { name: '知道了' })).toHaveFocus())
})

it('建塘时别人刚加了分组：补出分组让人选，填过的还在', async () => {
  override['POST /units'] = () => { delete override['POST /units']; base.groups.push(group(2, '东区')); throw failure('GROUP_REQUIRED', 422, '这个基地有几个分组，请选一个') }
  await open()
  click('塘'); fill(/塘号/, '1'); fill(/面积/, '5'); click('保存')
  expect(await screen.findByText('这个基地有几个分组，请选一个')).toBeInTheDocument()
  expect(screen.getByRole('combobox', { name: '分组' })).toHaveValue('g1')
  expect(screen.getByRole('textbox', { name: /塘号/ })).toHaveValue('1')
  click('保存')
  await closed()
  expect(writes()[1].body).toMatchObject({ group_id: 'g1', code: '1', area_value: '5' })
  expect(writes()[1].body).not.toHaveProperty('station_id')
})

const camerasOf = (unitId: string) => `GET /units/${unitId}/cameras`
/** 一块地的摄像头资料：一个视角，用名字分清是哪块地的。 */
const cameraSection = (name: string) => ({
  unit: {}, can_edit: true, boxes: [], sample_trees: [],
  views: [{ view_id: 'v' + name, camera_id: 'c1', camera_no: 1, preset_no: null, purpose: 'PANORAMA', sample_tree_id: null, name, active: true, latest: null }],
})
const cameraReads = () => request.mock.calls.map(([path]) => String(path)).filter(path => path.endsWith('/cameras'))

it('没有相机：有在用地块和盒子就显示摄像头，有权限时能直接登记；“更多”里没有摄像头', async () => {
  base.units = [unit(1), plot({ boxes: [boxOn(1)] })]
  const box = { gateway_id: 'g1', name: '中间杆盒子', auth_status: 'ACTIVE', schedule: null, cameras: [], rounds_today: [] }
  override[camerasOf('u9')] = () => ({ ...cameraSection('x'), views: [], boxes: [box] })
  const view = await open()
  expect(await screen.findByText('还没有登记相机')).toBeInTheDocument()
  const section = within(screen.getByRole('region', { name: '摄像头' }))
  expect(menu()).not.toContain('摄像头')
  fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
  fireEvent.click(section.getByRole('button', { name: '登记相机' }))
  expect(await screen.findByRole('dialog', { name: '登记相机' })).toBeInTheDocument()
  view.unmount()
  permissions = ALL.filter(code => code !== 'structure.unit.update')
  await open()
  expect(await screen.findAllByText('还没有登记相机')).toHaveLength(1)
  expect(screen.queryByRole('button', { name: '登记相机' })).toBeNull()
  expect(menu()).not.toContain('摄像头')
})

it('看不到设备（boxes 为 null）但能登记：照样显示摄像头一段', async () => {
  base.units = [plot({ boxes: null })]; base.station_boxes = null; base.weather_stations = null
  override[camerasOf('u9')] = () => ({ ...cameraSection('x'), views: [] })
  await open()
  expect(await screen.findByText('还没有登记相机')).toBeInTheDocument()
  expect(screen.getByRole('region', { name: '摄像头' })).toBeInTheDocument()
})

it('没有相机也没有盒子、或只有塘：不显示摄像头、不请求', async () => {
  base.units = [unit(1), plot()]
  const view = await open()
  expect(screen.queryByRole('region', { name: '摄像头' })).toBeNull()
  view.unmount()
  base.units = [unit(1, { boxes: [boxOn(1)] })]
  await open()
  expect(screen.queryByRole('region', { name: '摄像头' })).toBeNull()
  expect(cameraReads()).toEqual([])
})

it('有相机：默认选有视角的地块；换地块后读新的，不留上一块的', async () => {
  base.cameras = 1
  base.units = [plot({ unit_id: 'f1', name: '1号地' }), plot({ unit_id: 'f2', name: '2号地', has_cameras: true }), plot({ unit_id: 'f3', name: '3号地', status: 'INACTIVE' })]
  let answer = (_: unknown) => {}
  override[camerasOf('f2')] = () => cameraSection('二号全景')
  override[camerasOf('f1')] = () => new Promise(resolve => { answer = resolve })
  await open()
  const section = within(await screen.findByRole('region', { name: '摄像头' }))
  expect((await section.findAllByText('二号全景')).length).toBeGreaterThan(0)
  expect(section.getByRole('combobox', { name: '地块' })).toHaveValue('f2')
  expect(section.getAllByRole('option').map(option => option.textContent)).toEqual(['1号地', '2号地'])
  choose('地块', 'f1')
  expect(section.queryByText('二号全景')).toBeNull()
  await waitFor(() => expect(cameraReads()).toHaveLength(2))
  await act(async () => answer(cameraSection('一号全景')))
  expect((await section.findAllByText('一号全景')).length).toBeGreaterThan(0)
})

it('摄像头这一段出错：只在段里报错，地块照常', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  base.cameras = 1; base.units = [plot({ has_cameras: true })]
  override[camerasOf('u9')] = () => ({ ...cameraSection('x'), views: [null] })
  await open()
  expect(await screen.findByRole('alert')).toHaveTextContent('摄像头没有打开')
  const section = within(screen.getByRole('region', { name: '摄像头' }))
  expect(section.getByRole('button', { name: '重新加载页面' })).toBeInTheDocument()
  expect(row('一号地')).toBeInTheDocument()
})

it('平台还没有摄像头功能（cameras 为 null）：不显示，“更多”里也没有', async () => {
  base.cameras = null; base.units = [plot()]
  await open()
  expect(screen.queryByRole('region', { name: '摄像头' })).toBeNull()
  expect(menu()).not.toContain('摄像头')
  expect(cameraReads()).toEqual([])
})
