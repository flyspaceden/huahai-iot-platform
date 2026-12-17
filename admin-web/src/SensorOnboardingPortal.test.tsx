import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient } from './api/farm'
import { resetCompanyNames } from './companyContext'
import { resetCompanySelection } from './companySelection'
import Portal from './SensorOnboardingPortal'
import App from './App'
const { collection, appApi, onboardingStations } = vi.hoisted(() => ({ collection: vi.fn(), onboardingStations:vi.fn(), appApi: { mode: 'api', read:vi.fn(), restoreSession: vi.fn(), getSnapshot: vi.fn(), clearLocalSession: vi.fn(), refreshSession: vi.fn() } }))
vi.mock('./api', () => ({ adminApi: appApi }))
vi.mock('./api/http', () => ({ readAuthorizedCollection: collection,readOnboardingStations:onboardingStations }))
vi.mock('./SensorOnboardingWorkspace', () => ({ default: ({ station, roles }: { station: { id: string; name: string }; roles: string[] }) => <section aria-label="接入流程">{station.name} / {station.id} / {roles.join(',')}</section> }))
const user = { displayName: '测试操作员', roles: ['STATION_OPERATOR'] }
const station = { station_id: 's1', organization_id: 'org1', station_code: 'S1', name: '基地一', source_type: 'DEVICE', status: 'ACTIVE' }
beforeEach(() => {
  onboardingStations.mockReset().mockImplementation(()=>collection('/stations'))
  appApi.read.mockReset().mockResolvedValue({station_id:'s1',items:[],has_more:false,read_only:true})
  appApi.restoreSession.mockReset().mockResolvedValue(user)
  appApi.getSnapshot.mockReset().mockRejectedValue(new Error('BULK_TELEMETRY_TIMEOUT'))
  window.history.replaceState(null, '', '/sensor-onboarding?station_id=s1')
  collection.mockReset().mockImplementation((path: string) => Promise.resolve(path === '/stations' ? [station] : path === '/gateways' ? [{ gateway_id: 'g1', station_id: 's1', node_id: 'node1', gateway_code: 'G1' }] : [{ code: 41101, name: '空气温度', unit: '℃', protocol_version: '2.1', registry_status: 'ACTIVE' }]))
})
afterEach(() => window.history.replaceState(null, '', '/'))

it('已登录操作员直达接入入口，不执行全管理快照且不误跳大屏', async () => {
  render(<App />)
  expect(await screen.findByRole('region', { name: '接入流程' })).toHaveTextContent('STATION_OPERATOR')
  expect(appApi.getSnapshot).not.toHaveBeenCalled()
  expect(collection.mock.calls.map(call => call[0])).toEqual(['/stations', '/metrics'])
})

it('独立入口只读取基地和型号指标目录，不预载全量读数或审计模块', async () => {
  render(<Portal user={user} onLogout={vi.fn()} />)
  expect(await screen.findByRole('region', { name: '接入流程' })).toHaveTextContent('基地一 / s1 / STATION_OPERATOR')
  expect(collection.mock.calls.map(call => call[0])).toEqual(['/stations', '/metrics'])
  expect(screen.getByRole('combobox', { name: '探头所属基地' })).toHaveValue('s1')
  expect(screen.getByRole('navigation', { name: '主导航' })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: '接入新传感器' })).toHaveAttribute('aria-current', 'page')
  expect(screen.getByRole('link', { name: '传感器采集配置' })).toHaveAttribute('href', '/?station_id=s1&workspace=sensor-config')
})

it('未授权的URL基地不自动选择其他基地，也不泄露其信息', async () => {
  window.history.replaceState(null, '', '/sensor-onboarding?station_id=foreign')
  render(<Portal user={user} onLogout={vi.fn()} />)
  await screen.findByRole('option', { name: '基地一' })
  expect(screen.getByRole('combobox', { name: '探头所属基地' })).toHaveValue('')
  expect(screen.queryByRole('region', { name: '接入流程' })).not.toBeInTheDocument()
})

it('切换所属基地重新挂载当前接入任务并保留可复制的基地地址', async () => {
  collection.mockImplementation((path: string) => Promise.resolve(path === '/stations' ? [station, { ...station, station_id: 's2', station_code: 'S2', name: '基地二' }] : []))
  render(<Portal user={user} onLogout={vi.fn()} />)
  await screen.findByRole('region', { name: '接入流程' })
  fireEvent.change(screen.getByRole('combobox', { name: '探头所属基地' }), { target: { value: 's2' } })
  expect(screen.getByRole('region', { name: '接入流程' })).toHaveTextContent('基地二 / s2')
  expect(window.location.search).toBe('?station_id=s2')
})

it('必要资料失败不伪装成基地为空，显示重试并隐藏配置入口', async () => {
  collection.mockRejectedValue(new Error('timeout'))
  render(<Portal user={user} onLogout={vi.fn()} />)
  expect(screen.getByRole('navigation', { name: '主导航' }).querySelectorAll('a,button')).toHaveLength(0)
  expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法读取')
  expect(screen.getByRole('navigation', { name: '主导航' }).querySelectorAll('a,button')).toHaveLength(0)
  expect(screen.queryByRole('combobox', { name: '探头所属基地' })).not.toBeInTheDocument()
  expect(screen.queryByText('当前账号没有可见基地')).not.toBeInTheDocument()
  collection.mockImplementation((path: string) => Promise.resolve(path === '/stations' ? [station] : []))
  fireEvent.click(screen.getByRole('button', { name: '重新读取接入资料' }))
  await waitFor(() => expect(screen.getByRole('region', { name: '接入流程' })).toHaveTextContent('s1'))
})

it('仅新增探头权限复用窄基地目录，不为选择基地读取完整档案或全塘设备', async () => {
  const access={surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','sensor:create'],route_permissions:[{path:'/api/iot/admin/v1/sensors',method:'POST',permission_code:'sensor:create',surface:'BACKEND'}]}
  onboardingStations.mockResolvedValue([{station_id:'s1',organization_id:'org1',station_code:'s1',name:'基地一',source_type:'DEVICE',status:'ACTIVE',selection_only:true}])
  render(<Portal user={{displayName:'新增探头人员',roles:['VIEWER'],functionAccess:access}} onLogout={vi.fn()} />)
  await screen.findByRole('option',{name:'基地一'})
  expect(onboardingStations).toHaveBeenCalledWith(access,'sensor:create')
  expect(collection.mock.calls.map(call=>call[0])).toEqual([])
  expect(appApi.read.mock.calls.some(([path])=>String(path).includes('operation=sensor_create'))).toBe(true)
  expect(appApi.read.mock.calls.some(([path])=>String(path).startsWith('/gateways'))).toBe(false)
})
it('带公司/基地/塘/盒子的首次链接须重验公司匹配，不能从错公司意图自动恢复基地',async()=>{
 window.history.replaceState(null,'','/sensor-onboarding?initial=true&organization_id=foreign&station_id=s1&unit_id=81000000-0000-4000-8000-000000000001&gateway_id=box')
 render(<Portal user={user} onLogout={vi.fn()}/>)
 await screen.findByRole('option',{name:'基地一'});expect(screen.getByLabelText('探头所属基地')).toHaveValue('');expect(appApi.read).not.toHaveBeenCalled();expect(screen.queryByRole('region',{name:'接入流程'})).not.toBeInTheDocument()
})

it('接入新传感器独立页（整页加载）顶栏显示本账号公司名，不显示全部公司', async () => {
  resetCompanySelection(); resetCompanyNames()
  const request = vi.spyOn(FarmClient.prototype, 'request').mockResolvedValue({ items: [{ organization_id: 'org1', name: '示例养殖合作社' }], has_more: false, next_cursor: null } as never)
  render(<Portal user={user} onLogout={vi.fn()} />)
  const bar = document.querySelector<HTMLElement>('.topbar')!
  expect(bar).not.toHaveTextContent('全部公司')
  expect(await within(bar).findByText('公司：示例养殖合作社')).toBeInTheDocument()
  expect(bar).not.toHaveTextContent('全部公司')
  expect(request.mock.calls.filter(([path]) => String(path).startsWith('/me/companies'))).toHaveLength(1)
  request.mockRestore(); resetCompanyNames()
})
