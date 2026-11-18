import { useContext } from 'react'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import CommandScreen from './CommandScreen'
import { PermissionContext } from './PermissionContext'
import { operationAllowed, type FunctionAccess } from './functionPermissions'

const { water } = vi.hoisted(() => ({ water: vi.fn(() => ({ snapshot: null, error: '', refresh: vi.fn() })) }))
vi.mock('./WaterMonitor', () => ({ useWaterMonitor: water }))
vi.mock('./CommandDiseasePreview', () => ({ default: () => null }))
vi.mock('./RemoteSensing', () => ({ default: () => null, useRemoteCatalog: () => ({ items: [], jobs: [], status: 'ready' }) }))
vi.mock('./ScreenMap', () => ({ default: () => null }))
vi.mock('./ScreenCapabilities', () => ({ default: () => {
  const access = useContext(PermissionContext)
  return <p>{operationAllowed(access, '/water-monitor/station/configure', 'POST', false) ? '可配置当前公司' : '当前公司只读'}</p>
} }))
vi.mock('./PlatformTelemetry', async () => ({ ...await vi.importActual('./PlatformTelemetry'), default: () => null }))
vi.mock('./PathogenKnowledge', () => ({ default: () => null }))
vi.mock('./AquaticFeedKnowledge', () => ({ default: () => null }))
vi.mock('./ScreenLunarCalendar', () => ({ default: () => null }))

it('大屏全屏按钮被浏览器拒绝后显示中文反馈，不影响原有大屏', async () => {
  const descriptor = Object.getOwnPropertyDescriptor(document.documentElement, 'requestFullscreen')
  Object.defineProperty(document.documentElement, 'requestFullscreen', { configurable: true, value: vi.fn().mockRejectedValue(new Error('TEST_ONLY_BROWSER_REJECTION')) })
  try {
    render(<CommandScreen scope="company" title="功能验收公司" stations={[]} selectedId="" data={null} />)
    fireEvent.click(screen.getByRole('button', { name: '进入全屏' }))
    expect(await screen.findByText('全屏切换失败，请重试')).toHaveAttribute('role', 'alert')
    expect(screen.getByRole('heading', { name: '功能验收公司' })).toBeVisible()
  } finally {
    if (descriptor) Object.defineProperty(document.documentElement, 'requestFullscreen', descriptor)
    else Reflect.deleteProperty(document.documentElement, 'requestFullscreen')
  }
})

it.each(['未读取', '无权查看', '未启用'])('旧基地屏预警详情在%s时不能显示为没有告警', async state => {
  const data = state === '未读取' ? null : { slug: 'base', boot: { revision: { revision_id: 'revision' } }, snapshot: { alerts: state === '无权查看' ? [{ title: '已撤权的旧告警', message: '旧内容' }] : [], module_status: { alerts: state === '无权查看' ? 'FORBIDDEN' : 'OK' } }, metrics: [], channels: [] }
  render(<CommandScreen scope="company" title="功能验收公司" stations={[]} selectedId="" data={data} config={state === '未启用' ? { modules: ['metrics'] } : undefined} />)
  fireEvent.click(screen.getByRole('button', { name: '查看全部预警与处置' }))
  const dialog = screen.getByRole('dialog')
  expect(within(dialog).queryByText('0', { selector: '.screen-alert-summary strong' })).not.toBeInTheDocument()
  expect(within(dialog).queryByText(/当前无待处置告警/)).not.toBeInTheDocument()
  expect(within(dialog).getByText(state === '未读取' ? /预警数据尚未读取/ : state === '无权查看' ? /当前无权查看此栏目/ : /本基地未启用此栏目/)).toBeVisible()
  fireEvent.click(within(dialog).getByRole('button', { name: '事件记录' }))
  expect(within(dialog).queryByText('已撤权的旧告警')).not.toBeInTheDocument()
})

it('大屏显式草稿仍按基地公司投影权限，且不读基地联调数据', async () => {
  const access: FunctionAccess = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:update'], route_permissions: [{ path: '/api/iot/admin/v1/water-monitor/{station_id}/configure', method: 'POST', permission_code: 'station:update', surface: 'BACKEND' }], organization_permissions: [
    { organization_id: 'a', surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:update'], grants: [], version: 1, is_company_permission_owner: false },
    { organization_id: 'b', surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access', 'screen:read'], grants: [], version: 1, is_company_permission_owner: false },
  ] }
  const stations = [{ station_id: 'a-station', station_name: 'A基地', organization_id: 'a', source_type: 'DEVICE' }, { station_id: 'b-station', station_name: 'B基地', organization_id: 'b', source_type: 'DEVICE' }]
  const view = render(<PermissionContext.Provider value={access}><CommandScreen scope="company" title="大屏" stations={stations} selectedId="a-station" data={null} preview /></PermissionContext.Provider>)
  await act(async () => {})
  fireEvent.click(screen.getByRole('button',{name:'基地感知能力'}))
  expect(screen.getByText('可配置当前公司')).toBeVisible()
  expect(water).toHaveBeenLastCalledWith('a-station', false, 'screen')
  view.rerender(<PermissionContext.Provider value={access}><CommandScreen scope="company" title="大屏" stations={stations} selectedId="b-station" data={null} preview /></PermissionContext.Provider>)
  fireEvent.click(screen.getByRole('button',{name:'基地感知能力'}))
  expect(screen.getByText('当前公司只读')).toBeVisible()
  expect(water).toHaveBeenLastCalledWith('b-station', false, 'screen')
  view.rerender(<PermissionContext.Provider value={access}><CommandScreen scope="company" title="大屏" stations={[{ ...stations[0], organization_id: undefined }]} selectedId="a-station" data={null} preview /></PermissionContext.Provider>)
  fireEvent.click(screen.getByRole('button',{name:'基地感知能力'}))
  expect(screen.getByText('当前公司只读')).toBeVisible()
})
