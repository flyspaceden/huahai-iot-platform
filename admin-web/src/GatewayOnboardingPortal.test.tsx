import { webcrypto } from 'node:crypto'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import Portal from './GatewayOnboardingPortal'
import { FarmClient } from './api/farm'
import { resetCompanyNames } from './companyContext'
import { resetCompanySelection } from './companySelection'
import { gcjToWgs } from './stationLocation'
import { cityChoices, provinceKey } from './StationAddressFields'

const { collection, mutate, read, onboardingStations } = vi.hoisted(() => ({ collection: vi.fn(), onboardingStations:vi.fn(), mutate: vi.fn(),read:vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', mutate,read } }))
vi.mock('./api/http', () => ({ readAuthorizedCollection: collection,readOnboardingStations:onboardingStations }))
vi.mock('./GatewayOnboardingWorkspace', () => ({ default: ({ station }: { station: { name: string } }) => <div>接入基地：{station.name}</div> }))
vi.mock('./SensorConfigurationWorkspace', () => ({ default: () => <div>采集配置</div> }))
const manager = { displayName: '管理员', roles: ['PLATFORM_SUPER_ADMIN'] }
const stations = [
  { station_id: 's1', station_code: 'S1', name: '甲养殖场', organization_id: 'org', status: 'ACTIVE', province: '广东', city: '阳江', district: '阳东区', address_detail: '大沟镇一号塘' },
  { station_id: 's2', station_code: 'S2', name: '乙基地', organization_id: 'org', status: 'ACTIVE', province: '广西', city: '桂林市', district: '临桂区', address_detail: '稻田路88号' },
]
beforeEach(() => {
  onboardingStations.mockReset().mockImplementation(()=>collection('/stations'))
  read.mockReset().mockImplementation((path:string)=>Promise.resolve(path.startsWith('/ponds?')?{station_id:new URLSearchParams(path.split('?')[1]).get('station_id'),items:[{unit_id:'81000000-0000-4000-8000-000000000001',station_id:new URLSearchParams(path.split('?')[1]).get('station_id'),organization_id:'org',code:'34',name:'34号塘',status:'ACTIVE'}],has_more:false,read_only:true}:{items:[],unit_id:'81000000-0000-4000-8000-000000000001',has_more:false,read_only:true}));vi.clearAllMocks();vi.stubGlobal('crypto', webcrypto);window.history.replaceState({}, '', '/')
  vi.stubGlobal('fetch',vi.fn(async (url:string) => ({ok:true,text:async()=>JSON.stringify({features:[{properties:{adcode:Number(url.split('/').at(-1)?.replace('.json','')),name:'所选地区',center:[112.01,21.86]},geometry:{type:'Polygon',coordinates:[[[111,21],[113,21],[113,23],[111,23],[111,21]]]}}]})})))
  collection.mockImplementation(async (path: string) => path === '/stations' ? stations : [{ organization_id: 'org', name: '华海', status: 'ACTIVE' }])
  // 这些用例测的是原技术接入页面（默认已改为安装向导，技术页面用 ?classic=1 打开）
  window.history.replaceState(null, '', '/gateway-onboarding?classic=1')
})
afterEach(() => vi.unstubAllGlobals())
it('多个基地先明确选择，按省市区与具体地址查找后接入', async () => {
  render(<Portal user={manager} onLogout={vi.fn()} />)
  const selected = await screen.findByRole('combobox', { name: '所属基地' })
  expect(selected).toHaveTextContent('点击选择所属基地');expect(screen.queryByText(/接入基地：/)).not.toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: '按省份筛选' }), { target: { value: '广东省' } })
  expect(screen.queryByRole('option', { name: /乙基地/ })).not.toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: '按地级市筛选' }), { target: { value: '阳江市' } })
  fireEvent.change(screen.getByRole('combobox', { name: '按区县筛选' }), { target: { value: '阳东区' } })
  fireEvent.change(screen.getByRole('textbox', { name: '搜索基地或地址' }), { target: { value: '一号塘' } })
  expect(screen.getByText('找到 1 个授权基地。')).toBeInTheDocument()
  fireEvent.click(selected); fireEvent.click(screen.getByRole('option', { name: /甲养殖场/ }));expect(screen.queryByText('接入基地：甲养殖场')).not.toBeInTheDocument();await screen.findByRole('option',{name:'塘口 · 34号塘'});fireEvent.change(screen.getByLabelText('当前塘口或地块'),{target:{value:'81000000-0000-4000-8000-000000000001'}});expect(screen.getByText('接入基地：甲养殖场')).toBeInTheDocument()
})
it('共享导航不在加载时闪出全菜单，只用已授权基地和塘生成跳转', async () => {
  let finish!: (rows: unknown[]) => void
  onboardingStations.mockReturnValue(new Promise(resolve => { finish = resolve }))
  window.history.replaceState(null, '', '/gateway-onboarding?classic=1&station_id=s1&unit_id=foreign-pond')
  const access = { surface_mode: 'BACKEND_AND_SCREEN' as const,
    effective_permissions: ['surface.backend.access', 'gateway:create'], route_permissions: [
      { path: '/api/iot/admin/v1/gateway-onboardings', method: 'POST', permission_code: 'gateway:create', surface: 'BACKEND' },
      { path: '/api/iot/admin/v1/gateways', method: 'GET', permission_code: 'gateway:read', surface: 'BACKEND' },
    ] }
  render(<Portal user={{ displayName: '新增网关员工', roles: ['VIEWER'], functionAccess: access }} onLogout={vi.fn()} />)
  const nav = screen.getByRole('navigation', { name: '主导航' })
  expect(within(nav).queryAllByRole('link')).toHaveLength(0)
  await act(async () => finish(stations))
  await screen.findByRole('option', { name: '塘口 · 34号塘' })
  const link = within(nav).getByRole('link', { name: '新增网关接入' })
  expect(link).toHaveAttribute('aria-current', 'page')
  // 地址栏里别处的塘被丢弃；这个基地只有一个可访问塘，自动选中它
  await waitFor(() => expect(link).toHaveAttribute('href', '/gateway-onboarding?station_id=s1&unit_id=81000000-0000-4000-8000-000000000001'))
  expect(within(nav).queryByRole('link', { name: '网关' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('当前塘口或地块'), { target: { value: '81000000-0000-4000-8000-000000000001' } })
  expect(link).toHaveAttribute('href', '/gateway-onboarding?station_id=s1&unit_id=81000000-0000-4000-8000-000000000001')
  expect(link.getAttribute('href')).not.toContain('foreign')
  fireEvent.click(screen.getByRole('combobox', { name: '所属基地' }))
  fireEvent.click(screen.getByRole('option', { name: /甲养殖场/ }))
  expect(link).toHaveAttribute('href', '/gateway-onboarding?station_id=s1&unit_id=81000000-0000-4000-8000-000000000001')
  read.mockImplementation((path: string) => path.startsWith('/ponds?') ? new Promise(() => {}) : Promise.resolve({ items: [] }))
  fireEvent.click(screen.getByRole('combobox', { name: '所属基地' }))
  fireEvent.click(screen.getByRole('option', { name: /乙基地/ }))
  expect(link).toHaveAttribute('href', '/gateway-onboarding?station_id=s2')
})
it('明确只看大屏时接入页和导航均不开放后台入口', async () => {
  const access = { surface_mode: 'SCREEN_ONLY' as const,
    effective_permissions: ['surface.screen.access', 'screen:read'], route_permissions: [
      { path: '/api/iot/admin/v1/gateway-onboardings', method: 'POST', permission_code: 'gateway:create', surface: 'BACKEND' },
      { path: '/api/iot/admin/v1/gateway-onboardings', method: 'GET', permission_code: 'gateway:read', surface: 'BACKEND' },
    ] }
  render(<Portal user={{ displayName: '仅大屏员工', roles: ['VIEWER'], functionAccess: access }} onLogout={vi.fn()} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('没有查看或新增盒子接入记录的权限')
  expect(within(screen.getByRole('navigation', { name: '主导航' })).queryAllByRole('link')).toHaveLength(0)
  expect(onboardingStations).not.toHaveBeenCalled()
})
it('没有基地也可新建，联动地址保存并选中，保留默认未启用状态', async () => {
  collection.mockImplementation(async (path: string) => path === '/stations' ? [] : [{ organization_id: 'org', name: '华海', status: 'ACTIVE' }])
  let finish!: (v: unknown) => void
  mutate.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  render(<Portal user={manager} onLogout={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '新建基地' }))
  await waitFor(() => expect(screen.getByRole('combobox', { name: '经营主体' })).toHaveValue('org'))
  fireEvent.change(screen.getByRole('textbox', { name: '基地名称' }), { target: { value: '新养殖场' } })
  fireEvent.change(screen.getByRole('combobox', { name: '基地类型' }), { target: { value: 'AQUACULTURE' } })
  fireEvent.change(screen.getByRole('combobox', { name: '省份 / 自治区 / 直辖市' }), { target: { value: '广东省' } })
  fireEvent.change(screen.getByRole('combobox', { name: '地级市 / 地区 / 自治州' }), { target: { value: '阳江市' } })
  fireEvent.change(screen.getByRole('combobox', { name: '区 / 县 / 县级市' }), { target: { value: '阳东区' } })
  fireEvent.change(screen.getByRole('textbox', { name: '详细地址' }), { target: { value: '大沟镇海边村一号塘' } })
  fireEvent.click(await screen.findByRole('button', { name: '使用区域定位（待核验）' }))
  fireEvent.click(screen.getByRole('button', { name: '创建基地' }));fireEvent.click(screen.getByRole('button', { name: '正在创建…' }))
  expect(mutate).toHaveBeenCalledTimes(1)
  expect(mutate.mock.calls[0][2]).toEqual({ organization_id: 'org', name: '新养殖场', station_type: 'AQUACULTURE', province: '广东省', city: '阳江市', district: '阳东区', address_detail: '大沟镇海边村一号塘', longitude:Number(gcjToWgs([112.01,21.86])[0].toFixed(6)), latitude:Number(gcjToWgs([112.01,21.86])[1].toFixed(6)), remote_monitoring:expect.objectContaining({enabled:true,ownership_status:'UNCONFIRMED',bbox_wgs84:expect.any(Array)}) })
  const [west,south,east,north]=mutate.mock.calls[0][2].remote_monitoring.bbox_wgs84
  expect(west).toBeLessThan(mutate.mock.calls[0][2].longitude);expect(east).toBeGreaterThan(mutate.mock.calls[0][2].longitude)
  expect(south).toBeLessThan(mutate.mock.calls[0][2].latitude);expect(north).toBeGreaterThan(mutate.mock.calls[0][2].latitude)
  await act(async () => finish({ station_id: 'new', station_code: 'NEW', organization_id: 'org', name: '新养殖场', status: 'INACTIVE', province: '广东省', city: '阳江市', district: '阳东区', address_detail: '大沟镇海边村一号塘', longitude:Number(gcjToWgs([112.01,21.86])[0].toFixed(6)), latitude:Number(gcjToWgs([112.01,21.86])[1].toFixed(6)) }))
  expect(screen.getByRole('combobox', { name: '所属基地' })).toHaveTextContent('新养殖场')
  expect(screen.getByText(/尚未启用/)).toBeInTheDocument();await waitFor(()=>expect(screen.getByLabelText('当前塘口或地块')).toHaveValue('81000000-0000-4000-8000-000000000001'))
  expect(mutate).toHaveBeenCalledTimes(1)
})
it('基地操作员只选择已授权基地，不扩大基地创建权限', async () => {
  render(<Portal user={{ displayName: '操作员', roles: ['STATION_OPERATOR'] }} onLogout={vi.fn()} />)
  await screen.findByRole('combobox', { name: '所属基地' });expect(screen.queryByRole('button', { name: '新建基地' })).not.toBeInTheDocument()
  expect(collection).not.toHaveBeenCalledWith('/organizations')
})
it('空地址不会被当成北京，直辖市区县统一到市级选项', () => {
  expect(provinceKey(undefined)).toBe('');expect(provinceKey('广西')).toBe(provinceKey('广西壮族自治区'))
  expect(cityChoices('重庆市')).toHaveLength(1)
  expect(cityChoices('重庆市')[0].children?.some(d => d.name === '巫山县')).toBe(true)
})

it.each(['ADMIN_NETWORK_UNAVAILABLE', 'INTERNAL_ERROR', 'UNKNOWN_ERROR'])('创建结果 %s 时保留原内容和幂等键，不允许关闭后另建', async reasonCode => {
  collection.mockImplementation(async (path: string) => path === '/stations' ? [] : [{ organization_id: 'org', name: '华海', status: 'ACTIVE' }])
  mutate.mockRejectedValueOnce({ reasonCode }).mockResolvedValueOnce({ station_id: 'new', station_code: 'NEW', organization_id: 'org', name: '新养殖场', status: 'INACTIVE' })
  render(<Portal user={manager} onLogout={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '新建基地' }))
  await waitFor(() => expect(screen.getByRole('combobox', { name: '经营主体' })).toHaveValue('org'))
  fireEvent.change(screen.getByRole('textbox', { name: '基地名称' }), { target: { value: '新养殖场' } })
  fireEvent.change(screen.getByRole('combobox', { name: '基地类型' }), { target: { value: 'AQUACULTURE' } })
  fireEvent.change(screen.getByRole('combobox', { name: '省份 / 自治区 / 直辖市' }), { target: { value: '广东省' } })
  fireEvent.change(screen.getByRole('combobox', { name: '地级市 / 地区 / 自治州' }), { target: { value: '阳江市' } })
  fireEvent.change(screen.getByRole('combobox', { name: '区 / 县 / 县级市' }), { target: { value: '阳东区' } })
  fireEvent.change(screen.getByRole('textbox', { name: '详细地址' }), { target: { value: '海边村一号塘' } })
  fireEvent.click(await screen.findByRole('button', { name: '使用区域定位（待核验）' }))
  fireEvent.click(screen.getByRole('button', { name: '创建基地' }))
  await screen.findByRole('button', { name: '重试确认创建结果' })
  expect(screen.getByRole('textbox', { name: '基地名称' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '取消' })).toBeDisabled()
  const lockedMap=screen.getByRole('application',{name:'点击选择基地位置'});expect(lockedMap).toHaveAttribute('aria-disabled','true');fireEvent.keyDown(lockedMap,{key:'ArrowRight'});fireEvent.keyDown(lockedMap,{key:'Enter'})
  fireEvent.click(screen.getByRole('button', { name: '关闭编辑' }))
  expect(screen.getByRole('dialog', { name: '新建基地' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重试确认创建结果' }))
  await waitFor(() => expect(screen.getByRole('combobox', { name: '所属基地' })).toHaveTextContent('新养殖场'))
  expect(mutate.mock.calls[1]).toEqual(mutate.mock.calls[0])
})

it('选中基地后单独显示完整名称、地址和档案状态', async () => {
  render(<Portal user={manager} onLogout={vi.fn()} />)
  const selected = await screen.findByRole('combobox', { name: '所属基地' })
  expect(screen.queryByRole('region', { name: '当前选中基地' })).not.toBeInTheDocument()
  fireEvent.click(selected); fireEvent.click(screen.getByRole('option', { name: /甲养殖场/ }))
  const card = screen.getByRole('region', { name: '当前选中基地' })
  expect(card).toHaveTextContent('甲养殖场')
  expect(card).toHaveTextContent('广东 / 阳江 / 阳东区 / 大沟镇一号塘')
  expect(card).toHaveTextContent('已启用')
})
it('基地名称先可选，详细地址明确按需读取且不换塘或扩大基地集合',async()=>{
 onboardingStations.mockResolvedValueOnce([{station_id:'s1',station_code:'s1',organization_id:'org',name:'甲养殖场',status:'ACTIVE',selection_only:true}])
 let finish!:(value:unknown)=>void
 onboardingStations.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}))
 render(<Portal user={manager} onLogout={vi.fn()}/>)
 const picker=await screen.findByRole('combobox',{name:'所属基地'})
 fireEvent.click(picker);fireEvent.click(screen.getByRole('option',{name:/甲养殖场/}))
 const pond=await screen.findByLabelText('当前塘口或地块');fireEvent.change(pond,{target:{value:'81000000-0000-4000-8000-000000000001'}})
 fireEvent.click(screen.getByRole('button',{name:'按详细地址查找（选填）'}))
 expect(picker).toBeEnabled();expect(pond).toHaveValue('81000000-0000-4000-8000-000000000001')
 await act(async()=>finish([{station_id:'s1',station_code:'different-business-code',organization_id:'org',name:'甲养殖场',province:'广东',address_detail:'泵房旁'},{station_id:'unauthorized',organization_id:'org',name:'不得加入'}]))
 expect(screen.getByRole('region',{name:'当前选中基地'})).toHaveTextContent('泵房旁')
 expect(screen.getByLabelText('当前塘口或地块')).toHaveValue('81000000-0000-4000-8000-000000000001')
 expect(screen.queryByText('不得加入')).not.toBeInTheDocument()
 expect(onboardingStations).toHaveBeenLastCalledWith(undefined,'gateway:create',true)
})

it('自定义基地选择支持键盘选择与 Escape 关闭', async () => {
  render(<Portal user={manager} onLogout={vi.fn()} />)
  const selected = await screen.findByRole('combobox', { name: '所属基地' })
  fireEvent.keyDown(selected, { key: 'ArrowDown' });expect(selected).toHaveAttribute('aria-expanded', 'true')
  fireEvent.keyDown(selected, { key: 'ArrowDown' });fireEvent.keyDown(selected, { key: 'Enter' })
  expect(selected).toHaveTextContent('甲养殖场');expect(selected).toHaveAttribute('aria-expanded', 'false')
  fireEvent.click(selected);fireEvent.keyDown(selected, { key: 'Escape' });expect(selected).toHaveAttribute('aria-expanded', 'false')
})

it('仅新增盒子权限使用必要基地目录，选择塘后进入首次接入，不要求基地档案权限', async () => {
  const access={surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','gateway:create'],route_permissions:[{path:'/api/iot/admin/v1/gateway-onboardings',method:'POST',permission_code:'gateway:create',surface:'BACKEND'}]}
  onboardingStations.mockResolvedValue([{station_id:'s1',station_code:'s1',organization_id:'org',name:'甲养殖场',status:'ACTIVE',selection_only:true}])
  render(<Portal user={{displayName:'接入人员',roles:['VIEWER'],functionAccess:access}} onLogout={vi.fn()} />)
  const selected=await screen.findByRole('combobox',{name:'所属基地'})
  expect(onboardingStations).toHaveBeenCalledWith(access,'gateway:create')
  expect(collection).not.toHaveBeenCalledWith('/stations')
  expect(screen.queryByText('地址未填写')).not.toBeInTheDocument()
  expect(screen.queryByLabelText('按省份筛选')).not.toBeInTheDocument()
  expect(screen.getByLabelText('搜索基地')).toBeInTheDocument()
  expect(selected).toHaveTextContent('甲养殖场')
  await screen.findByRole('option',{name:'塘口 · 34号塘'})
  fireEvent.change(screen.getByLabelText('当前塘口或地块'),{target:{value:'81000000-0000-4000-8000-000000000001'}})
  expect(screen.getByText('接入基地：甲养殖场')).toBeInTheDocument()
  expect(read.mock.calls.some(([path])=>String(path).includes('operation=gateway_create'))).toBe(true)
  expect(screen.queryByRole('button',{name:'新建基地'})).not.toBeInTheDocument()
})

it('创建基地目录失败清除入口，不回退全基地档案，也不把旧响应带入新账号', async () => {
  let finish!:(rows:unknown)=>void
  onboardingStations.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve})).mockRejectedValueOnce(new Error('denied'))
  const access={surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','gateway:create'],route_permissions:[{path:'/api/iot/admin/v1/gateway-onboardings',method:'POST',permission_code:'gateway:create',surface:'BACKEND'}]}
  const view=render(<Portal user={{displayName:'甲',roles:[],functionAccess:access}} onLogout={vi.fn()} />)
  view.rerender(<Portal user={{displayName:'乙',roles:[],functionAccess:access}} onLogout={vi.fn()} />)
  await screen.findByRole('alert')
  await act(async()=>finish(stations))
  expect(screen.queryByRole('combobox',{name:'所属基地'})).not.toBeInTheDocument()
  expect(collection).not.toHaveBeenCalledWith('/stations')
  expect(read).not.toHaveBeenCalled()
})
it('只有查看与维护权限仍可选塘进入旧接入记录，不要求新增权限',async()=>{
  const access={surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','gateway:read','gateway:update'],route_permissions:[{path:'/api/iot/admin/v1/gateway-onboardings',method:'GET',permission_code:'gateway:read',surface:'BACKEND'},{path:'/api/iot/admin/v1/gateway-onboardings',method:'POST',permission_code:'gateway:create',surface:'BACKEND'}]}
  onboardingStations.mockResolvedValue([{station_id:'s1',station_code:'s1',organization_id:'org',name:'维护基地',status:'ACTIVE',selection_only:true}])
  render(<Portal user={{displayName:'维护人员',roles:['VIEWER'],functionAccess:access}} onLogout={vi.fn()}/>)
  await screen.findByRole('option',{name:'塘口 · 34号塘'})
  fireEvent.change(screen.getByLabelText('当前塘口或地块'),{target:{value:'81000000-0000-4000-8000-000000000001'}})
  expect(screen.getByText('接入基地：维护基地')).toBeInTheDocument()
  expect(read.mock.calls.some(([path])=>String(path).includes('operation=gateways'))).toBe(true)
  expect(read.mock.calls.some(([path])=>String(path).includes('operation=gateway_create'))).toBe(false)
})
it('跨公司在甲公司可新增、乙公司只维护时，按所选公司切换塘目录能力',async()=>{
  const access={surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','gateway:create','gateway:read','gateway:update'],route_permissions:[{path:'/api/iot/admin/v1/gateway-onboardings',method:'GET',permission_code:'gateway:read',surface:'BACKEND'},{path:'/api/iot/admin/v1/gateway-onboardings',method:'POST',permission_code:'gateway:create',surface:'BACKEND'}],organization_permissions:[{organization_id:'org-a',surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','gateway:create'],version:1,is_company_permission_owner:false},{organization_id:'org-b',surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','gateway:read','gateway:update'],version:1,is_company_permission_owner:false}]}
  onboardingStations.mockResolvedValue([{station_id:'s-a',station_code:'A',organization_id:'org-a',name:'甲公司基地',status:'ACTIVE',selection_only:true},{station_id:'s-b',station_code:'B',organization_id:'org-b',name:'乙公司基地',status:'ACTIVE',selection_only:true}])
  read.mockImplementation(async(path:string)=>{const id=new URLSearchParams(path.split('?')[1]).get('station_id');return {station_id:id,items:[{unit_id:'81000000-0000-4000-8000-000000000001',station_id:id,organization_id:id==='s-a'?'org-a':'org-b',code:'34',name:'34号塘',status:'ACTIVE'}],has_more:false,read_only:true}})
  render(<Portal user={{displayName:'跨公司员工',roles:[],functionAccess:access}} onLogout={vi.fn()}/>)
  const picker=await screen.findByRole('combobox',{name:'所属基地'});fireEvent.click(picker);fireEvent.click(screen.getByRole('option',{name:'甲公司基地'}))
  await waitFor(()=>expect(read.mock.calls.some(([path])=>String(path).includes('station_id=s-a&operation=gateway_create'))).toBe(true))
  fireEvent.click(picker);fireEvent.click(screen.getByRole('option',{name:'乙公司基地'}))
  await waitFor(()=>expect(read.mock.calls.some(([path])=>String(path).includes('station_id=s-b&operation=gateways'))).toBe(true))
  expect(read.mock.calls.some(([path])=>String(path).includes('station_id=s-b&operation=gateway_create'))).toBe(false)
})



it('新增网关接入独立页（整页加载）顶栏显示本账号公司名，不显示全部公司', async () => {
  resetCompanySelection(); resetCompanyNames()
  const request = vi.spyOn(FarmClient.prototype, 'request').mockResolvedValue({ items: [{ organization_id: 'org', name: '华海水产公司' }], has_more: false, next_cursor: null } as never)
  render(<Portal user={{ displayName: '接入员', roles: ['STATION_OPERATOR'] }} onLogout={vi.fn()} />)
  const bar = document.querySelector<HTMLElement>('.topbar')!
  expect(bar).not.toHaveTextContent('全部公司')
  expect(await within(bar).findByText('公司：华海水产公司')).toBeInTheDocument()
  expect(bar).not.toHaveTextContent('全部公司')
  request.mockRestore(); resetCompanyNames()
})

it('旧“新增网关接入”地址默认打开安装新盒子向导；?classic=1 才是技术接入页面', async () => {
  window.history.replaceState(null, '', '/gateway-onboarding?station_id=s1')
  const view = render(<Portal user={manager} onLogout={vi.fn()} />)
  expect(await screen.findByRole('heading', { name: '加盒子' })).toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: '选择基地与塘口' })).not.toBeInTheDocument()
  expect(screen.getByRole('link', { name: '返回设备中心' })).toHaveAttribute('href', '/?workspace=devices')
  expect(await screen.findByRole('link', { name: '使用技术接入页面' })).toHaveAttribute('href', expect.stringContaining('/gateway-onboarding?classic=1&station_id=s1'))
  view.unmount()
  window.history.replaceState(null, '', '/gateway-onboarding?classic=1')
  render(<Portal user={manager} onLogout={vi.fn()} />)
  expect(await screen.findByRole('heading', { name: '选择基地与塘口' })).toBeInTheDocument()
})
