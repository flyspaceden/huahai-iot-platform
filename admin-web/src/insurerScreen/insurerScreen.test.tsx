// 保险大屏：基地清单、轮廓投影、承保概况、只出现开放了的种类、预览带 as_insurer、登录落地、已不是保险人员。
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { loginDestination } from '../App'
import type { AuthenticatedUser } from '../types'
import InsurerScreen from './InsurerScreen'
import { insurerScreenApi, setInsurerScreenTransport, type Home, type InsurerScreenTransport, type SoilNutrients } from './insurerScreen.api'
import { insurerCameraSource } from './insurerCameraSource'
import { vi } from 'vitest'
import { alertStateText, bases, insurerAlertName, nutrientView, overview, project, sideOf } from './model'

type HomeUnit = Home['groups'][number]['units'][number]
const unit = (id: string, categories: string[], status: HomeUnit['status'] = null, offline: boolean | null = categories.includes('DEVICES') ? false : null): HomeUnit => ({
  unit_id: id, name: `${id} 号塘`, code: id, unit_type: 'POND', categories, valid_until: '2027-11-16', status, offline, readings: null,
})
const home = (units: HomeUnit[]): Home => ({
  insurer: { insurer_id: 'i1', name: '保险公司甲' },
  stats: { units: units.length, alerting: 0, offline: 0 },
  groups: [
    { organization: { id: 'o1', name: '华海公司' }, station: { station_id: 's1', name: '示例基地' }, units },
    { organization: { id: 'o1', name: '华海公司' }, station: { station_id: 's2', name: '空基地' }, units: [] },
  ],
})
const insurerUser = (insurer: { insurer_id: string; name: string } | null): AuthenticatedUser => ({
  displayName: '张三', roles: ['VIEWER'],
  functionAccess: { surface_mode: 'INSURER_SCREEN', effective_permissions: [], route_permissions: [], insurer },
})
const admin: AuthenticatedUser = { displayName: '平台', roles: ['PLATFORM_SUPER_ADMIN'] }

/** 按路径（去掉查询串）回答；记下每一次收到的完整路径。answers 里删掉的路径之后回 404。 */
function serve(answers: Record<string, unknown>) {
  const paths: string[] = []
  const transport: InsurerScreenTransport = {
    get: async <T,>(path: string) => {
      paths.push(path)
      const key = path.split('?')[0]
      if (key in answers) return answers[key] as T
      throw Object.assign(new Error('not found'), { status: 404 })
    },
    post: async <T,>(path: string) => { paths.push(path); throw Object.assign(new Error('not found'), { status: 404 }) as T },
    blob: async (path: string) => { paths.push(path); return new Blob([]) },
  }
  setInsurerScreenTransport(transport)
  return paths
}
const pondAnswers = (h: Home) => ({
  '/insurer/home': h,
  '/insurer/stations/s1/geometries': { items: h.groups[0].units.map(u => ({ unit_id: u.unit_id, name: u.name, unit_type: u.unit_type, geometry: null })) },
  '/insurer/units/u1': { unit_id: 'u1', name: 'u1 号塘', code: 'u1', unit_type: 'POND', area_value: 12, area_unit: '亩', station: { station_id: 's1', name: '示例基地' }, organization: { id: 'o1', name: '华海公司' }, categories: h.groups[0].units[0].categories, valid_until: '2027-11-16', status: 'ACTIVE', species: ['南美白对虾'], geometry: null },
  '/insurer/units/u1/readings': { available: true, items: [{ channel_key: 'g1~c1', metric_code: 41206, metric_name: '溶解氧', unit: 'mg/L', value_text: '6.2', observed_at: '2026-11-29T02:00:00Z', probe_name: '溶氧探头' }] },
  '/insurer/units/u1/readings/series': { range: '24h', points: [{ t: '2026-11-29T01:00:00Z', v: 6 }, { t: '2026-11-29T02:00:00Z', v: 6.2 }] },
})

afterEach(() => { setInsurerScreenTransport(null); window.history.replaceState(null, '', '/') })

it('bases 只列有可见单元的基地，标签是“公司 · 基地”', () => {
  const list = bases(home([unit('u1', ['PROFILE'])]))
  expect(list.map(item => item.label)).toEqual(['华海公司 · 示例基地'])
  expect(list[0].stationId).toBe('s1')
  expect(list[0].units.map(item => item.unit_id)).toEqual(['u1'])
})

it('project 把轮廓缩放进画布，没有轮廓的排成方块', () => {
  const square = (x: number, y: number) => [[x, y], [x + 0.001, y], [x + 0.001, y + 0.001], [x, y + 0.001], [x, y]]
  const size: [number, number] = [800, 480]
  const shapes = project([
    { unit_id: 'a', geometry: { shape: { type: 'Polygon', coordinates: [square(113.3, 22.1)] }, coordinate_system: 'WGS84' } },
    { unit_id: 'b', geometry: { shape: square(113.302, 22.1), coordinate_system: 'WGS84' } },
    { unit_id: 'c', geometry: null },
  ], size)
  expect(shapes.map(item => item.unitId)).toEqual(['a', 'b', 'c'])
  for (const item of shapes.slice(0, 2)) {
    expect(item.path).toMatch(/^M/)
    const numbers = item.path!.match(/-?\d+(\.\d+)?/g)!.map(Number)
    numbers.forEach((value, index) => { expect(value).toBeGreaterThanOrEqual(0); expect(value).toBeLessThanOrEqual(size[index % 2]) })
  }
  expect(shapes[2].path).toBeNull()
  expect(shapes[2].box.w).toBeGreaterThan(0)
  expect(shapes[2].box.y + shapes[2].box.h).toBeLessThanOrEqual(size[1])
})

it('overview 的在线数只算开了设备状态的塘口', () => {
  const [base] = bases(home([unit('u1', ['PROFILE', 'DEVICES']), unit('u2', ['PROFILE', 'DEVICES'], 'OFFLINE', true), unit('u3', ['PROFILE'])]))
  expect(overview(base)).toEqual({ units: 3, online: 1, alerting: null })
  // 又预警又离线：status 是 ALERTING，offline 仍为真 → 不算在线
  const [both] = bases(home([unit('u1', ['PROFILE', 'DEVICES', 'ALERTS'], 'ALERTING', true), unit('u2', ['PROFILE', 'DEVICES'])]))
  expect(overview(both)).toEqual({ units: 2, online: 1, alerting: 1 })
  const [plain] = bases(home([unit('u1', ['PROFILE'])]))
  expect(overview(plain).online).toBeNull()
})

it('只出现开放了的种类', async () => {
  const paths = serve(pondAnswers(home([unit('u1', ['PROFILE', 'READINGS'])])))
  window.history.replaceState(null, '', '/screens/insurer')
  render(<InsurerScreen user={insurerUser({ insurer_id: 'i1', name: '保险公司甲' })} onLogout={async () => {}} />)
  expect(await screen.findByRole('heading', { name: '读数' })).toBeInTheDocument()
  await screen.findByText('6.2')
  expect(screen.queryByRole('heading', { name: '预警' })).toBeNull()
  expect(screen.queryByRole('heading', { name: 'AI 分析' })).toBeNull()
  expect(screen.queryByRole('heading', { name: '报告和检测资料' })).toBeNull()
  expect(paths.some(path => /\/(alerts|ai|documents)(\?|\/|$)/.test(path))).toBe(false)
})

it('预览时每个请求都带 as_insurer，并显示预览提示', async () => {
  const paths = serve(pondAnswers(home([unit('u1', ['PROFILE', 'READINGS'])])))
  window.history.replaceState(null, '', '/screens/insurer?as_insurer=i1')
  render(<InsurerScreen user={admin} onLogout={async () => {}} />)
  expect(await screen.findByText(/预览：/)).toBeInTheDocument()
  await screen.findByText('6.2')
  await waitFor(() => expect(paths.some(path => path.includes('/readings/series'))).toBe(true))
  expect(paths.length).toBeGreaterThan(3)
  for (const path of paths) expect(path).toContain('as_insurer=i1')
})

it('保险电脑账号登录后落到保险大屏', () => {
  window.history.replaceState(null, '', '/organizations')
  expect(loginDestination(insurerUser({ insurer_id: 'i1', name: '保险公司甲' }), true)).toBe('/screens/insurer')
  expect(loginDestination(insurerUser(null), false)).toBe('/screens/insurer')
})

it('已不是保险人员时显示提示和退出', () => {
  const paths = serve({})
  window.history.replaceState(null, '', '/screens/insurer')
  render(<InsurerScreen user={insurerUser(null)} onLogout={async () => {}} />)
  expect(screen.getByText('已不能查看，请联系平台')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '退出' })).toBeInTheDocument()
  expect(paths).toEqual([])
})

/** 页面重新可见时会马上刷新一次（等同 60 秒到了）。 */
const refresh = () => act(async () => { document.dispatchEvent(new Event('visibilitychange')) })

it('首页变成 404（授权整体失效）后不再显示任何塘，改显示提示和退出', async () => {
  const answers: Record<string, unknown> = pondAnswers(home([unit('u1', ['PROFILE', 'READINGS'])]))
  serve(answers)
  window.history.replaceState(null, '', '/screens/insurer')
  render(<InsurerScreen user={insurerUser({ insurer_id: 'i1', name: '保险公司甲' })} onLogout={async () => {}} />)
  await screen.findByText('6.2')
  delete answers['/insurer/home']
  await refresh()
  expect(await screen.findByText('已不能查看，请联系平台')).toBeInTheDocument()
  expect(screen.queryByText('6.2')).toBeNull()
  expect(screen.queryByText('u1 号塘')).toBeNull()
  expect(screen.getByRole('button', { name: '退出' })).toBeInTheDocument()
})

it('右栏某块变成 404 后清空这一块，不保留旧数据', async () => {
  const answers: Record<string, unknown> = pondAnswers(home([unit('u1', ['PROFILE', 'READINGS'])]))
  serve(answers)
  window.history.replaceState(null, '', '/screens/insurer')
  render(<InsurerScreen user={insurerUser({ insurer_id: 'i1', name: '保险公司甲' })} onLogout={async () => {}} />)
  await screen.findByText('6.2')
  delete answers['/insurer/units/u1/readings']
  await refresh()
  await waitFor(() => expect(screen.queryByText('6.2')).toBeNull())
  expect(screen.getByRole('heading', { name: '读数' })).toBeInTheDocument()
})

/** 后端真实取值：display_state 是代码、handling 是 NONE/CLAIMED/HANDLED、设备状态是 NORMAL/DELAYED/OFFLINE。 */
const realAlert = (alert_id: string, condition: string, handling: string, display_state: string) => ({
  alert_id, unit_id: 'u1', unit_name: 'u1 号塘', station_name: '示例基地', organization_name: '华海公司', metric_name: '溶解氧', unit: 'mg/L',
  severity: 'WARNING', condition, handling, display_state, last_value: '3.1', peak_value: '2.8',
  opened_at: '2026-11-29T01:00:00Z', recovered_at: null, duration_minutes: 60,
})

it('预警行显示中文状态，不出现 CLAIMED 等后端代码', async () => {
  serve({
    ...pondAnswers(home([unit('u1', ['PROFILE', 'ALERTS'], 'ALERTING')])),
    '/insurer/alerts': { more: false, items: [realAlert('a1', 'ACTIVE', 'CLAIMED', 'CLAIMED'), realAlert('a2', 'ACTIVE', 'NONE', 'OPEN'), realAlert('a3', 'RECOVERED', 'NONE', 'AUTO_RECOVERED'), realAlert('a4', 'CLOSED', 'HANDLED', 'CLOSED')] },
  })
  window.history.replaceState(null, '', '/screens/insurer')
  render(<InsurerScreen user={insurerUser({ insurer_id: 'i1', name: '保险公司甲' })} onLogout={async () => {}} />)
  expect(await screen.findByText('溶解氧 · 养殖方处理中')).toBeInTheDocument()
  expect(screen.getByText('溶解氧 · 进行中')).toBeInTheDocument()
  expect(screen.getByText('溶解氧 · 已恢复')).toBeInTheDocument()
  expect(screen.getByText('溶解氧 · 已结束')).toBeInTheDocument()
  expect(screen.getAllByText(/^养殖方处理中 · /).length).toBe(1)
  expect(document.body.textContent).not.toMatch(/CLAIMED|OPEN|AUTO_RECOVERED|CLOSED|HANDLED/)
})

it('NORMAL 设备不是警示色，DELAYED 是警示色', async () => {
  serve({
    ...pondAnswers(home([unit('u1', ['PROFILE', 'DEVICES'])])),
    '/insurer/units/u1/devices': { available: true, items: [
      { name: '1 号盒子', status: 'NORMAL', status_label: '正常', last_data_at: '2026-11-29T02:00:00Z', probes: [{ name: '溶氧探头', metric_name: '溶解氧', status: 'DELAYED', status_label: '数据延迟', last_data_at: '2026-11-29T01:00:00Z' }] },
    ] },
  })
  window.history.replaceState(null, '', '/screens/insurer')
  render(<InsurerScreen user={insurerUser({ insurer_id: 'i1', name: '保险公司甲' })} onLogout={async () => {}} />)
  const normal = await screen.findByText('正常')
  expect(normal).toHaveClass('st-ok')
  expect(normal).not.toHaveClass('st-warn')
  expect(screen.getByText('数据延迟')).toHaveClass('st-warn')
})

it('曲线点的值是字符串（后端真实取值）时也能画出来，空值和非数字的点丢掉', async () => {
  serve({
    ...pondAnswers(home([unit('u1', ['PROFILE', 'READINGS'])])),
    '/insurer/units/u1/readings/series': { range: '24h', points: [
      { t: '2026-11-29T00:00:00Z', v: null }, { t: '2026-11-29T00:30:00Z', v: 'abc' },
      { t: '2026-11-29T01:00:00Z', v: '6' }, { t: '2026-11-29T02:00:00Z', v: '6.5' },
    ] },
  })
  window.history.replaceState(null, '', '/screens/insurer')
  render(<InsurerScreen user={insurerUser({ insurer_id: 'i1', name: '保险公司甲' })} onLogout={async () => {}} />)
  const chart = await screen.findByRole('img', { name: /溶解氧/ })
  expect(chart.querySelector('polyline')!.getAttribute('points')!.split(' ')).toHaveLength(2)
  expect(screen.getByText(/最低 6 · 最高 6.5/)).toBeInTheDocument()
  expect(screen.queryByText('这段时间没有数据。')).toBeNull()
})

it('资料每条标出分类名：资质证照 → 检测报告 → 其他资料，没有分类的旧资料算检测报告', async () => {
  serve({
    ...pondAnswers(home([unit('u1', ['PROFILE', 'DOCUMENTS'])])),
    '/insurer/units/u1/documents': { available: true, reports: [{ report_id: 'r1', title: '11 月养殖报告', report_type: 'MONTHLY', date_from: '2026-11-01', date_to: '2026-11-30', updated_at: '2026-11-29T02:00:00Z', asset_id: 'a0' }], lab_documents: [
      { document_id: 'd1', title: '苗种来源说明', category: 'OTHER', updated_at: '2026-11-29T02:00:00Z', asset_id: 'a1', content_type: 'application/pdf' },
      { document_id: 'd2', title: '旧水质单', updated_at: '2026-11-28T02:00:00Z', asset_id: 'a2', content_type: 'application/pdf' },
      { document_id: 'd3', title: '水产养殖证', category: 'QUALIFICATION', updated_at: '2026-11-27T02:00:00Z', asset_id: 'a3', content_type: 'application/pdf' },
      { document_id: 'd4', title: '药残检测', category: 'LAB_REPORT', updated_at: '2026-11-26T02:00:00Z', asset_id: 'a4', content_type: 'application/pdf' },
    ] },
  })
  window.history.replaceState(null, '', '/screens/insurer')
  render(<InsurerScreen user={insurerUser({ insurer_id: 'i1', name: '保险公司甲' })} onLogout={async () => {}} />)
  const panel = await screen.findByRole('region', { name: '报告和检测资料' })
  await waitFor(() => expect(panel.querySelectorAll('li')).toHaveLength(5))
  const lines = Array.from(panel.querySelectorAll('li')).map(li => li.querySelector('span')!.textContent!)
  expect(Array.from(panel.querySelectorAll('li b')).map(b => b.textContent)).toEqual(['11 月养殖报告', '水产养殖证', '旧水质单', '药残检测', '苗种来源说明'])
  expect(lines[1]).toContain('资质证照')
  expect(lines[2]).toContain('检测报告')
  expect(lines[3]).toContain('检测报告')
  expect(lines[4]).toContain('其他资料')
  expect(panel.textContent).not.toMatch(/QUALIFICATION|LAB_REPORT|OTHER/)
})

/* ———————— 地块（第 2 期）：土壤读数、设备、气象站实测 ———————— */

const field = (categories: string[], offline: boolean | null = categories.includes('DEVICES') ? false : null): HomeUnit => ({
  unit_id: 'f1', name: '荔枝一区', code: 'F1', unit_type: 'FIELD', categories, valid_until: '2027-11-16', status: null, offline, readings: null,
})
const MINUTE = 60_000
/** 后端 weather_observed.read 的真实形状：state 是 AVAILABLE / STALE / NO_DATA，雨量带 incomplete。 */
const OBSERVED = () => ({
  configured: true, station_name: '东湖基地气象站', items: [
    { code: 'air_temp', label: '空气温度', value_text: '23.4', unit: '℃', observed_at: new Date(Date.now() - 2 * MINUTE).toISOString(), state: 'AVAILABLE' },
    { code: 'humidity', label: '相对湿度', value_text: '71', unit: '%', observed_at: new Date(Date.now() - 2 * MINUTE).toISOString(), state: 'AVAILABLE' },
    { code: 'pressure', label: '大气压力', value_text: null, unit: 'hPa', observed_at: null, state: 'NO_DATA' },
    { code: 'wind_speed', label: '风速', value_text: '2.1', unit: 'm/s', observed_at: new Date(Date.now() - 95 * MINUTE).toISOString(), state: 'STALE' },
    { code: 'wind_dir', label: '风向', value_text: '东北', unit: null, observed_at: new Date(Date.now() - 2 * MINUTE).toISOString(), state: 'AVAILABLE' },
    { code: 'rain_24h', label: '近 24 小时雨量', value_text: '12.6', unit: 'mm', observed_at: new Date(Date.now() - 2 * MINUTE).toISOString(), state: 'AVAILABLE', incomplete: true },
    { code: 'light', label: '光照强度', value_text: '38200', unit: 'lux', observed_at: new Date(Date.now() - 40 * MINUTE).toISOString(), state: 'STALE' },
  ],
})
const fieldAnswers = (u: HomeUnit, observed: unknown = OBSERVED()) => ({
  '/insurer/home': home([u]),
  '/insurer/stations/s1/geometries': { items: [{ unit_id: 'f1', name: '荔枝一区', unit_type: 'FIELD', geometry: null }] },
  '/insurer/units/f1': { unit_id: 'f1', name: '荔枝一区', code: 'F1', unit_type: 'FIELD', area_value: 30, area_unit: '亩', station: { station_id: 's1', name: '东湖基地' }, organization: { id: 'o1', name: '示例农业' }, categories: u.categories, valid_until: '2027-11-16', status: 'ACTIVE', species: ['荔枝'], crop: { code: 'lychee', name: '荔枝' }, geometry: null },
  '/insurer/units/f1/readings': { available: true, items: [
    { channel_key: 'g1~sm', metric_code: 41302, metric_name: '土壤湿度', unit: '%VWC', value_text: '24.6', observed_at: '2026-12-05T02:00:00Z', probe_name: '土壤探头' },
    { channel_key: 'g1~st', metric_code: 41301, metric_name: '土壤温度', unit: '℃', value_text: '21.3', observed_at: '2026-12-05T02:00:00Z', probe_name: '土壤探头' },
  ] },
  '/insurer/units/f1/readings/series': { range: '24h', points: [{ t: '2026-12-05T01:00:00Z', v: '24.1' }, { t: '2026-12-05T02:00:00Z', v: '24.6' }] },
  '/insurer/units/f1/devices': { available: true, items: [{ name: '1 号采集盒', status: 'NORMAL', status_label: '正常', last_data_at: '2026-12-05T02:00:00Z', probes: [] }] },
  '/insurer/units/f1/weather': { station_name: '东湖基地', current: null, forecast: null, observed },
})
const openField = () => {
  window.history.replaceState(null, '', '/screens/insurer')
  render(<InsurerScreen user={insurerUser({ insurer_id: 'i1', name: '保险公司甲' })} onLogout={async () => {}} />)
}

it('地块面板显示土壤读数、设备和气象站实测', async () => {
  serve(fieldAnswers(field(['PROFILE', 'READINGS', 'DEVICES', 'WEATHER'])))
  openField()
  expect(await screen.findByRole('heading', { name: '土壤读数' })).toBeInTheDocument()
  expect(await screen.findByText('24.6')).toBeInTheDocument()
  expect(await screen.findByText('作物 荔枝 · 30 亩')).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: '设备状态' })).toBeInTheDocument()
  const weather = await screen.findByRole('region', { name: '气象站实测' })
  expect(await screen.findByText('近 24 小时雨量')).toBeInTheDocument()
  expect(weather.textContent).toContain('数据有中断，实际可能更多')
  expect(weather.textContent).toContain('1 小时前')
  expect(weather.textContent).toContain('40 分钟前')
  expect(weather.textContent).toContain('无数据')
  expect(weather.textContent).not.toMatch(/AVAILABLE|STALE|NO_DATA/)
  expect(screen.queryByText(/暂时只有档案/)).toBeNull()
  expect(screen.queryByRole('heading', { name: '读数' })).toBeNull()
})

it('地块没开的种类不出现，也不去请求', async () => {
  const paths = serve(fieldAnswers(field(['PROFILE', 'READINGS'])))
  openField()
  expect(await screen.findByRole('heading', { name: '土壤读数' })).toBeInTheDocument()
  await screen.findByText('24.6')
  expect(screen.queryByText('气象站实测')).toBeNull()
  expect(screen.queryByText('设备状态')).toBeNull()
  expect(paths.some(path => /\/(weather|devices|alerts|ai|documents)(\?|$)/.test(path))).toBe(false)
})

it('只开了档案的地块写明；气象站没配或读不到时整块写明', async () => {
  serve(fieldAnswers(field(['PROFILE'])))
  openField()
  expect(await screen.findByText('这个地块只开放了档案。')).toBeInTheDocument()
  cleanup()
  serve(fieldAnswers(field(['PROFILE', 'WEATHER']), { configured: false, station_name: null, items: [] }))
  openField()
  expect(await screen.findByText('这个基地还没有气象站')).toBeInTheDocument()
  cleanup()
  serve(fieldAnswers(field(['PROFILE', 'WEATHER']), { configured: true, items: [], error: true }))
  openField()
  expect(await screen.findByText('气象站实测暂时读不到')).toBeInTheDocument()
})

it('土壤 pH 的单位“—”不显示在数值旁和曲线标题里', async () => {
  const answers = fieldAnswers(field(['PROFILE', 'READINGS']))
  serve({ ...answers, '/insurer/units/f1/readings': { available: true, items: [
    { channel_key: 'g1~ph', metric_code: 41304, metric_name: '土壤pH', unit: '—', value_text: '5.6', observed_at: '2026-12-05T02:00:00Z', probe_name: '土壤探头' },
  ] } })
  openField()
  const panel = await screen.findByRole('region', { name: '土壤读数' })
  await screen.findByText('5.6')
  expect(await screen.findByRole('img', { name: /土壤pH/ })).toHaveAttribute('aria-label', '土壤pH · 近 24 小时')
  expect(panel.textContent).not.toContain('—')
})

it('在线数把开了设备状态的地块也算上', () => {
  const [base] = bases(home([unit('u1', ['PROFILE', 'DEVICES']), field(['PROFILE', 'DEVICES'])]))
  expect(overview(base).online).toBe(2)
  const [offline] = bases(home([unit('u1', ['PROFILE', 'DEVICES']), field(['PROFILE', 'DEVICES'], true)]))
  expect(overview(offline).online).toBe(1)
})

/* ———————— 地块（第 3 期）：土壤养分（氮磷钾）化验值 ———————— */

/** 后端 soil_nutrient_reads.latest 的真实形状（结构 B）：固定三项、顺序氮磷钾；没化验的项数值和级别为空。 */
const NUTRIENTS: SoilNutrients = {
  available: true, sampled_on: '2026-12-01', institution: '示例检测中心', document_id: 'd9', asset_id: 'a9', stale: false, basis: '全国第二次土壤普查养分分级',
  items: [
    { code: 'N', element: '氮', name: '碱解氮', value_text: '78', unit: 'mg/kg', grade: 4, grade_label: '四级偏低', hint: '氮偏低，建议补充氮肥，具体用量请农技人员确定' },
    { code: 'P', element: '磷', name: '有效磷', value_text: '18.5', unit: 'mg/kg', grade: 3, grade_label: '三级中等', hint: '磷含量中等' },
    { code: 'K', element: '钾', name: '速效钾', value_text: null, unit: 'mg/kg', grade: null, grade_label: null, hint: '这次化验没有这一项' },
  ],
}
const withDocuments = (u: HomeUnit, nutrients: unknown = NUTRIENTS) => ({
  ...fieldAnswers(u),
  '/insurer/units/f1/documents': { available: true, reports: [], lab_documents: [{ document_id: 'd9', title: '荔枝一区土壤化验单', category: 'LAB_REPORT', updated_at: '2026-12-02T02:00:00Z', asset_id: 'a9', content_type: 'application/pdf' }] },
  '/insurer/units/f1/soil-nutrients': nutrients,
})

it('地块面板显示氮磷钾化验值、分级和依据，卡片在资料列表上面', async () => {
  serve(withDocuments(field(['PROFILE', 'DOCUMENTS'])))
  openField()
  expect(await screen.findByText('土壤养分（氮磷钾）')).toBeInTheDocument()
  expect(await screen.findByText('四级偏低')).toBeInTheDocument()
  expect(screen.getByText(/依据：全国第二次土壤普查养分分级/)).toBeInTheDocument()
  expect(screen.getByText(/采样日期 2026-12-01 · 示例检测中心/)).toBeInTheDocument()
  expect(screen.getByText('氮偏低，建议补充氮肥，具体用量请农技人员确定')).toBeInTheDocument()
  const panel = screen.getByRole('region', { name: '报告和检测资料' })
  await waitFor(() => expect(panel.textContent).toContain('荔枝一区土壤化验单'))
  expect(panel.textContent!.indexOf('土壤养分（氮磷钾）')).toBeLessThan(panel.textContent!.indexOf('荔枝一区土壤化验单'))
  expect(screen.getByRole('button', { name: '查看化验单' })).toBeInTheDocument()
  expect(screen.queryByText(/国家标准|演示|养殖报告/)).toBeNull()
})

it('还没有化验时整块写明', async () => {
  serve(withDocuments(field(['PROFILE', 'DOCUMENTS']), { available: false, items: [] }))
  openField()
  expect(await screen.findByText('还没有化验数据')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '查看化验单' })).toBeNull()
})

it('nutrientView：没有化验、超过一年、缺一项、没填采样日期', () => {
  expect(nutrientView({ available: false, items: [] }).available).toBe(false)
  const v = nutrientView({ ...NUTRIENTS, stale: true })
  expect(v.dateText).toBe('采样日期 2026-12-01（已超过一年）')
  expect(v.basis).toBe('依据：全国第二次土壤普查养分分级')
  expect(v.cells.map(cell => cell.tone)).toEqual(['warn', 'plain', 'muted'])
  expect(v.cells[2]).toMatchObject({ element: '钾', valueText: '未检', tone: 'muted' })
  expect(v.assetId).toBe('a9')
  expect(nutrientView({ ...NUTRIENTS, sampled_on: null, stale: false }).dateText).toBe('采样日期未填')
  expect(nutrientView({ ...NUTRIENTS, basis: '国家标准' }).basis).toBe('依据：全国第二次土壤普查养分分级')
})

it('地块没开报告和检测资料就不出现，也不请求化验值', async () => {
  const paths = serve(withDocuments(field(['PROFILE', 'READINGS'])))
  openField()
  await screen.findByText('24.6')
  expect(screen.queryByText('土壤养分（氮磷钾）')).toBeNull()
  expect(paths.some(path => /soil-nutrients|documents/.test(path))).toBe(false)
})

it('塘口的报告和检测资料不请求化验值', async () => {
  const paths = serve({ ...pondAnswers(home([unit('u1', ['PROFILE', 'DOCUMENTS'])])), '/insurer/units/u1/documents': { available: true, reports: [], lab_documents: [] } })
  window.history.replaceState(null, '', '/screens/insurer')
  render(<InsurerScreen user={insurerUser({ insurer_id: 'i1', name: '保险公司甲' })} onLogout={async () => {}} />)
  expect(await screen.findByText('暂时没有报告和检测资料。')).toBeInTheDocument()
  expect(screen.queryByText('土壤养分（氮磷钾）')).toBeNull()
  expect(paths.some(path => path.includes('soil-nutrients'))).toBe(false)
})

/* ———————— 地块（第 4 期）：预警（土壤 + 基地天气）和种植记录 ———————— */

it('保险大屏的地块面板出现预警（土壤、全基地天气）和种植记录', async () => {
  // 后端 insurer_alerts.alert_view 的真实形状：多 title、place；天气预警 unit_name 为 null、unit_id 是跳转单元
  const soil = { ...realAlert('a1', 'ACTIVE', 'NONE', 'OPEN'), unit_id: 'f1', unit_name: '荔枝一区', metric_name: '土壤湿度', unit: '%', last_value: '14.8', title: '土壤预警', place: null }
  const rain = { ...realAlert('a2', 'ACTIVE', 'CLAIMED', 'CLAIMED'), unit_id: 'f1', unit_name: null, station_name: '东湖基地', metric_name: '雨量', unit: 'mm', last_value: '62', title: '暴雨预警', place: '东湖基地（全基地）' }
  const paths = serve({
    ...fieldAnswers(field(['PROFILE', 'ALERTS', 'RECORDS'])),
    '/insurer/alerts': { more: false, items: [soil, rain] },
    '/insurer/units/f1/alerts/a2': { ...rain, series: null },
    '/insurer/units/f1/records': { available: true, cycles: [], daily: [], events: { items: [], next_cursor: null }, planting: { next_cursor: null, items: [
      { record_id: 'p1', type_label: '施肥', occurred_at: '2026-12-03T01:00:00Z', note: '树盘开沟施肥', material_name: '复合肥', material_amount: '25 公斤', photo_count: 2, recorder_name: '基地管理员' },
    ] } },
  })
  openField()
  expect(await screen.findByRole('heading', { name: '种植记录' })).toBeInTheDocument()
  expect(await screen.findByText('施肥')).toBeInTheDocument()
  expect(screen.getByText('用料 复合肥 25 公斤')).toBeInTheDocument()
  expect(screen.getByText('附 2 张照片')).toBeInTheDocument()
  const panel = screen.getByRole('region', { name: '相关预警' })
  expect(await within(panel).findByText('土壤预警 · 土壤湿度 · 进行中')).toBeInTheDocument()
  expect(within(panel).getByText('东湖基地（全基地） · 暴雨预警 · 处理中')).toBeInTheDocument()
  // 右栏基地预警列表同样按种类写标题
  expect(screen.getByText('荔枝一区 · 土壤预警 · 土壤湿度')).toBeInTheDocument()
  // 天气预警的详情没有曲线
  fireEvent.click(within(panel).getByText('东湖基地（全基地） · 暴雨预警 · 处理中'))
  expect(await within(panel).findByText(/最严重/)).toBeInTheDocument()
  expect(within(panel).queryByRole('img')).toBeNull()
  expect(paths.some(path => path.startsWith('/insurer/units/f1/alerts/a2'))).toBe(true)
  const right = screen.getByRole('region', { name: '荔枝一区' }).parentElement!
  expect(right.textContent).not.toContain('塘')
})

test('预警种类优先看接口的 kind / unit_type，旧接口按 place / 标题兜底', () => {
  // 标题、place 故意给成会推断错的样子
  expect(sideOf({ kind: 'WEATHER', unit_type: null, title: '水质预警' })).toBe('WEATHER')
  expect(sideOf({ kind: 'WATER', unit_type: 'FIELD', title: '水质预警' })).toBe('FIELD')
  expect(sideOf({ kind: 'WATER', unit_type: 'POND', title: '土壤预警' })).toBe('POND')
  expect(sideOf({ place: '东湖基地（全基地）', title: '暴雨预警' })).toBe('WEATHER')
  expect(sideOf({ title: '土壤预警' })).toBe('FIELD')
  expect(sideOf({ title: '水质预警' })).toBe('POND')
  const claimed = { condition: 'ACTIVE', handling: 'CLAIMED' }
  expect(alertStateText({ ...claimed, kind: 'WATER', unit_type: 'FIELD', title: '水质预警' })).toBe('种植方处理中')
  expect(alertStateText({ ...claimed, kind: 'WEATHER', unit_type: null })).toBe('处理中')
  expect(alertStateText({ ...claimed, kind: 'WATER', unit_type: 'POND' })).toBe('养殖方处理中')
  expect(insurerAlertName({ unit_name: '荔枝一区', metric_name: '土壤湿度', title: '土壤预警', place: null, kind: 'WATER', unit_type: 'FIELD' }))
    .toBe('荔枝一区 · 土壤预警 · 土壤湿度')
})

/* ———————— 摄像头（大屏看相机照片 Task 7） ———————— */

const cameraField = (categories: string[], hasCameras: boolean): HomeUnit => ({ ...field(categories), has_cameras: hasCameras })

it('地块开了摄像头且有相机时出现“摄像头”按钮，点开是照片墙窗口', async () => {
  const paths = serve({ ...fieldAnswers(cameraField(['PROFILE', 'CAMERA'], true)), '/insurer/units/f1/cameras': { views: [] } })
  openField()
  const panel = await screen.findByRole('region', { name: '荔枝一区' })
  fireEvent.click(await within(panel).findByRole('button', { name: '摄像头' }))
  const dialog = await screen.findByRole('dialog', { name: '摄像头' })
  expect(within(dialog).getByText('当前地块：荔枝一区')).toBeInTheDocument()
  expect(await within(dialog).findByText('这块地还没有摄像头照片')).toBeInTheDocument()
  expect(paths).toContain('/insurer/units/f1/cameras')
  // 只开了档案和摄像头：不再写“只开放了档案”
  expect(screen.queryByText('这个地块只开放了档案。')).toBeNull()
})

it('没开摄像头或没有相机时不出现按钮，也不请求相机', async () => {
  for (const u of [cameraField(['PROFILE', 'READINGS'], true), cameraField(['PROFILE', 'READINGS', 'CAMERA'], false)]) {
    const paths = serve(fieldAnswers(u))
    openField()
    await screen.findByText('24.6')
    expect(screen.queryByRole('button', { name: '摄像头' })).toBeNull()
    expect(paths.some(path => path.includes('/cameras'))).toBe(false)
    cleanup()
  }
})

it('预览时相机请求也带 as_insurer', async () => {
  const paths = serve({ ...fieldAnswers(cameraField(['PROFILE', 'CAMERA'], true)), '/insurer/units/f1/cameras': { views: [] } })
  window.history.replaceState(null, '', '/screens/insurer?as_insurer=i1')
  render(<InsurerScreen user={admin} onLogout={async () => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '摄像头' }))
  await screen.findByText('这块地还没有摄像头照片')
  expect(paths).toContain('/insurer/units/f1/cameras?as_insurer=i1')
})

it('insurerCameraSource 取图：换凭据 → 带凭据下载 → blob 地址；被限速时等一会儿再试', async () => {
  vi.useFakeTimers()
  vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL: () => 'blob:photo' }))
  const calls: string[] = []
  let limited = true
  setInsurerScreenTransport({
    get: async () => { throw new Error('unused') },
    post: async <T,>(path: string) => { calls.push('post ' + path); if (limited) { limited = false; throw Object.assign(new Error('limited'), { status: 429 }) } return { url: '/api/iot/farm/v1/insurer/media/a1/download', headers: { 'X-Farm-Media-Grant': 'g1' }, expires_at: '' } as T },
    blob: async (path: string, headers: Record<string, string>) => { calls.push(`blob ${path} ${headers['X-Farm-Media-Grant']}`); return new Blob(['x']) },
  })
  try {
    const url = insurerCameraSource(insurerScreenApi('i1')).image('f1', 'a1', new AbortController().signal)
    await vi.advanceTimersByTimeAsync(1000)
    expect(await url).toBe('blob:photo')
    expect(calls).toEqual(['post /insurer/units/f1/media/a1/access?as_insurer=i1', 'post /insurer/units/f1/media/a1/access?as_insurer=i1', 'blob /insurer/media/a1/download?as_insurer=i1 g1'])
  } finally { vi.useRealTimers(); vi.unstubAllGlobals() }
})
