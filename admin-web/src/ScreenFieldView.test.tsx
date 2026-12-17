import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import CommandScreen from './CommandScreen'
import { PermissionContext } from './PermissionContext'
import type { FunctionAccess } from './functionPermissions'
import { pondCritical, pondIds, pondSnapshot } from './screenPond.fixtures'
import { catalogWith, emptyFieldSnapshotFixture, fieldIds, fieldSnapshotFixture } from './screenField.fixtures'
import type { ScreenPondCatalog } from './screenPondData'
const api = vi.hoisted(() => ({ mode: 'api', request: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { get mode() { return api.mode } } }))
vi.mock('./api/http', () => ({ request: api.request }))
vi.mock('./WaterMonitor', () => ({ useWaterMonitor: () => ({ snapshot: null, error: '', refresh: vi.fn() }) }))
vi.mock('./CommandDiseasePreview', () => ({ default: () => null }))
vi.mock('./RemoteSensing', () => ({ default: () => null, useRemoteCatalog: () => ({ items: [], jobs: [], status: 'ready' }) }))
vi.mock('./ScreenMap', () => ({ default: () => null }))
vi.mock('./ScreenCapabilities', () => ({ default: () => null }))
vi.mock('./PlatformTelemetry', async () => ({ ...await vi.importActual('./PlatformTelemetry'), default: () => null }))
vi.mock('./PathogenKnowledge', () => ({ default: () => null }))
vi.mock('./AquaticFeedKnowledge', () => ({ default: () => null }))
vi.mock('./ScreenLunarCalendar', () => ({ default: () => null }))
const access: FunctionAccess = { surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access', 'screen:read'], organization_permissions: [{ organization_id: pondIds.organization, surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access', 'screen:read'], version: 1, is_company_permission_owner: false }] }
const stations = [{ station_id: pondIds.base, station_name: '滨海基地', organization_id: pondIds.organization, source_type: 'DEVICE', screen_status: 'ACTIVE', published_revision_id: pondIds.revision }]
let catalog: ScreenPondCatalog, fieldSnapshot: unknown
beforeEach(() => {
  api.mode = 'api'; window.localStorage.clear(); vi.stubEnv('VITE_ADMIN_MODE', 'api')
  catalog = catalogWith(['POND', 'FIELD']); fieldSnapshot = fieldSnapshotFixture()
  api.request.mockReset()
  api.request.mockImplementation((path: string) => {
    if (path.endsWith('/ponds')) return Promise.resolve(catalog)
    if (path.includes('pond-critical-alerts')) return Promise.resolve(pondCritical(new URLSearchParams(path.split('?')[1]).get('exclude_unit_id') ?? ''))
    const unit = path.split('/ponds/')[1].split('/')[0]
    return Promise.resolve(unit === fieldIds.a ? fieldSnapshot : pondSnapshot(unit))
  })
})
afterEach(() => { vi.unstubAllEnvs() })
const renderCommand = () => render(<PermissionContext.Provider value={access}><CommandScreen account={{ farmEnabled: true, displayName: '看屏人', roles: ['VIEWER'] }} scope="company" title="公司大屏" stations={stations} selectedId={pondIds.base} data={null} /></PermissionContext.Provider>)
const paths = () => api.request.mock.calls.map(([path]) => String(path))

it('选择框分塘口、地块两组；只有塘口时没有地块组、提示照旧', async () => {
  const view = renderCommand()
  await screen.findByRole('option', { name: '荔枝一区' })
  expect(screen.getByRole('group', { name: '地块' })).toBeInTheDocument()
  expect(screen.getByRole('group', { name: '塘口' })).toBeInTheDocument()
  expect(screen.getAllByText('请选择塘口或地块查看数据').length).toBeGreaterThan(0)
  view.unmount()
  catalog = catalogWith(['POND'])
  renderCommand()
  await screen.findByRole('option', { name: '34号塘' })
  expect(screen.queryByRole('group')).toBeNull()
  expect(screen.getByLabelText('选择塘口')).toBeInTheDocument()
  expect(screen.getAllByText('请选择塘口查看数据').length).toBeGreaterThan(0)
})

it('选地块：显示地块画面各块，不出现“塘”，不请求曲线和增氧建议', async () => {
  renderCommand()
  await screen.findByRole('option', { name: '荔枝一区' })
  fireEvent.change(screen.getByLabelText('选择塘口或地块'), { target: { value: fieldIds.a } })
  expect(await screen.findByText('土壤实时读数（探头）')).toBeInTheDocument()
  const view = screen.getByLabelText('地块画面')
  await waitFor(() => expect(within(view).getByText('22.4')).toBeInTheDocument())
  expect(within(view).getByText('土壤养分（氮磷钾）')).toBeInTheDocument()
  expect(within(view).getByText('气象站实时读数')).toBeInTheDocument()
  expect(within(view).getByText('同基地各地块一览（化验值，mg/kg）')).toBeInTheDocument()
  expect(within(view).getByText('氮中等，磷缺乏，钾偏低。')).toBeInTheDocument()
  expect(within(view).getByText('90–120 为中等')).toBeInTheDocument()
  // 只有“基地其他紧急”里别的塘口自己的名字（35号塘）带“塘”，地块自己的各块不出现
  expect(view.textContent!.replace('35号塘', '')).not.toMatch(/塘/)
  // 本地块预警摘要排在“基地其他紧急”前面（DOM 顺序，不靠 CSS）
  const main = within(view).getByRole('region', { name: '本地块预警摘要' }), other = within(view).getByRole('region', { name: '本基地其他位置紧急摘要' })
  expect(main.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(within(main).getByText(/土壤湿度偏低/)).toBeInTheDocument()
  // 用户 12-08 定：气象站读数在左栏（土壤读数之后），右栏只有地图和预警
  const [left, right] = Array.from(view.querySelectorAll<HTMLElement>('.sf-grid > .sf-column'))
  expect(Array.from(left.children).map(el => el.getAttribute('aria-label'))).toEqual(['土壤实时读数（探头）', '气象站实时读数', '土壤养分（氮磷钾）', '同基地各地块一览（化验值，mg/kg）'])
  expect(within(right).queryByText('气象站实时读数')).toBeNull()
  expect(right.children).toHaveLength(2)
  expect(right.querySelector('.command-map-panel')).toBe(right.children[0])
  expect(right.children[1]).toContainElement(main)
  // 用户 12-08 定：地块画面雨量名称写“24 小时雨量”，不写“近 24 小时雨量”
  const weather = within(left).getByRole('region', { name: '气象站实时读数' })
  expect(within(weather).getByText('24 小时雨量')).toHaveAttribute('title', '24 小时雨量')
  expect(within(weather).queryByText(/近 24 小时雨量/)).toBeNull()
  expect(screen.queryByText('施肥建议')).toBeNull()
  expect(screen.queryByRole('button', { name: /增氧/ })).toBeNull()
  expect(screen.queryByLabelText('当前塘口监测概览')).toBeNull()
  expect(paths().some(path => /series|history-channels|include_advice=true/.test(path))).toBe(false)
})

it('空地块三块都写清楚；未加入大屏配置的状态有中文提示', async () => {
  fieldSnapshot = emptyFieldSnapshotFixture()
  const first = renderCommand()
  await screen.findByRole('option', { name: '荔枝一区' })
  fireEvent.change(screen.getByLabelText('选择塘口或地块'), { target: { value: fieldIds.a } })
  expect(await screen.findByText('还没有化验数据')).toBeInTheDocument()
  expect(screen.getByText('本基地没有配气象站')).toBeInTheDocument()
  expect(screen.getAllByText('无数据')).toHaveLength(4)
  first.unmount()
  fieldSnapshot = { ...fieldSnapshotFixture(), weather: { configured: true, items: [] }, module_status: { readings: 'NOT_PUBLISHED', weather: 'NOT_PUBLISHED', nutrients: 'OK', alerts: 'OK' } }
  renderCommand()
  await waitFor(() => expect(screen.getByText('土壤读数尚未加入大屏配置')).toBeInTheDocument())
  expect(screen.getByText('气象站读数尚未加入大屏配置')).toBeInTheDocument()
})

it('无权看化验和预警时，一览表和预警摘要都写清楚', async () => {
  const full = fieldSnapshotFixture()
  fieldSnapshot = { ...full, nutrients: { available: false, items: [] }, alerts: { items: [], has_more: false, module_status: 'FORBIDDEN' }, module_status: { ...full.module_status, nutrients: 'FORBIDDEN', alerts: 'FORBIDDEN' } }
  renderCommand()
  await screen.findByRole('option', { name: '荔枝一区' })
  fireEvent.change(screen.getByLabelText('选择塘口或地块'), { target: { value: fieldIds.a } })
  await waitFor(() => expect(screen.getAllByText('当前无权查看化验数据')).toHaveLength(2))
  expect(screen.queryByText('未化验')).toBeNull()
  expect(within(screen.getByRole('region', { name: '本地块预警摘要' })).getByText('当前无权查看本地块预警')).toBeInTheDocument()
})

it('地块没有塘口编号时，本基地其他紧急预警照常读出来，不写“读取失败”', async () => {
  // 线上真实情况：地块的 pond_code 是 null；本地块自己的严重预警也在这份里，要去掉
  const critical = (unit: string, name: string, alert: string) => ({ ...pondCritical().items[0], alert_id: alert, unit_id: unit, pond_code: null, pond_name: name, type_label: '重旱' })
  const own = critical(fieldIds.a, '荔枝一区', fieldIds.alert)
  let items = [own, critical(fieldIds.b, '荔枝二区', fieldIds.weatherAlert)]
  const base = api.request.getMockImplementation()!
  api.request.mockImplementation((path: string) => path.includes('pond-critical-alerts') ? Promise.resolve({ ...pondCritical(), items }) : base(path))
  const open = async () => {
    const view = renderCommand()
    await screen.findByRole('option', { name: '荔枝一区' })
    fireEvent.change(screen.getByLabelText('选择塘口或地块'), { target: { value: fieldIds.a } })
    return view
  }
  const first = await open()
  const other = await screen.findByRole('region', { name: '本基地其他位置紧急摘要' })
  await waitFor(() => expect(within(other).getByText(/荔枝二区/)).toBeInTheDocument())
  expect(within(other).queryByText(/荔枝一区/)).toBeNull()
  expect(screen.queryByText('本基地其他紧急预警读取失败')).toBeNull()
  first.unmount()
  window.localStorage.clear()
  items = [own]
  await open()
  expect(await screen.findByText('本基地其他位置暂无紧急预警')).toBeInTheDocument()
})

it('气象站带二氧化碳时多一格，没带的仍是七格', async () => {
  const full = fieldSnapshotFixture()
  const co2 = { code: 'co2', label: '二氧化碳', value_text: '757', unit: 'ppm', observed_at: new Date().toISOString(), state: 'AVAILABLE' as const }
  fieldSnapshot = { ...full, weather: { ...full.weather, items: [...full.weather.items, co2] } }
  const first = renderCommand()
  await screen.findByRole('option', { name: '荔枝一区' })
  fireEvent.change(screen.getByLabelText('选择塘口或地块'), { target: { value: fieldIds.a } })
  const tile = (await screen.findByText('二氧化碳')).closest('.sf-tile')!
  expect(tile).toHaveTextContent('757ppm')
  expect(tile.parentElement!.children).toHaveLength(8)
  expect(tile.parentElement).toHaveClass('sf-tiles--weather-more')
  first.unmount()
  fieldSnapshot = full
  renderCommand()
  const light = (await screen.findByText('光照强度')).closest('.sf-tile')!
  expect(light.parentElement!.children).toHaveLength(7)
  expect(light.parentElement).not.toHaveClass('sf-tiles--weather-more')
})
