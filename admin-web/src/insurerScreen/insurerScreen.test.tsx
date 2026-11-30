// 保险大屏：基地清单、轮廓投影、承保概况、只出现开放了的种类、预览带 as_insurer、登录落地、已不是保险人员。
import { act, render, screen, waitFor } from '@testing-library/react'
import { loginDestination } from '../App'
import type { AuthenticatedUser } from '../types'
import InsurerScreen from './InsurerScreen'
import { setInsurerScreenTransport, type Home, type InsurerScreenTransport } from './insurerScreen.api'
import { bases, overview, project } from './model'

type HomeUnit = Home['groups'][number]['units'][number]
const unit = (id: string, categories: string[], status: HomeUnit['status'] = null, offline: boolean | null = categories.includes('DEVICES') ? false : null): HomeUnit => ({
  unit_id: id, name: `${id} 号塘`, code: id, unit_type: 'POND', categories, valid_until: '2027-11-16', status, offline, readings: null,
})
const home = (units: HomeUnit[]): Home => ({
  insurer: { insurer_id: 'i1', name: '保险公司甲' },
  stats: { units: units.length, alerting: 0, offline: 0 },
  groups: [
    { organization: { id: 'o1', name: '华海公司' }, station: { station_id: 's1', name: '永兴基地' }, units },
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
  '/insurer/units/u1': { unit_id: 'u1', name: 'u1 号塘', code: 'u1', unit_type: 'POND', area_value: 12, area_unit: '亩', station: { station_id: 's1', name: '永兴基地' }, organization: { id: 'o1', name: '华海公司' }, categories: h.groups[0].units[0].categories, valid_until: '2027-11-16', status: 'ACTIVE', species: ['南美白对虾'], geometry: null },
  '/insurer/units/u1/readings': { available: true, items: [{ channel_key: 'g1~c1', metric_code: 41206, metric_name: '溶解氧', unit: 'mg/L', value_text: '6.2', observed_at: '2026-11-29T02:00:00Z', probe_name: '溶氧探头' }] },
  '/insurer/units/u1/readings/series': { range: '24h', points: [{ t: '2026-11-29T01:00:00Z', v: 6 }, { t: '2026-11-29T02:00:00Z', v: 6.2 }] },
})

afterEach(() => { setInsurerScreenTransport(null); window.history.replaceState(null, '', '/') })

it('bases 只列有可见单元的基地，标签是“公司 · 基地”', () => {
  const list = bases(home([unit('u1', ['PROFILE'])]))
  expect(list.map(item => item.label)).toEqual(['华海公司 · 永兴基地'])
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
  alert_id, unit_id: 'u1', unit_name: 'u1 号塘', station_name: '永兴基地', organization_name: '华海公司', metric_name: '溶解氧', unit: 'mg/L',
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
