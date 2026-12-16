import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { AssetDialog, AssetWorkspace } from './AssetWorkspace'
import type { AdminSnapshot } from './types'
import { StrictMode } from 'react'
import { PermissionContext } from './PermissionContext'
import { renderPond, testPondQuery } from './test/pondScope'
const { mutate } = vi.hoisted(() => ({ mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', mutate } }))
afterEach(() => vi.unstubAllGlobals())
function fixture(): AdminSnapshot {
  return {
    organizations: [{ id: 'org-id', name: '华海', status: 'ACTIVE', source: 'ADMIN_MANAGED' }],
    stations: ['甲', '乙'].map((name, i) => ({ id: `station-${i}`, code: `S${i}`, name: `${name}基地`, organization: '华海', organizationId: 'org-id', stationType: 'AQUACULTURE', status: 'ACTIVE', source: 'ADMIN_MANAGED', freshness: '待核验', gatewayCount: 1, sensorCount: 0, version: 2 })),
    gateways: [0, 1].map(i => ({ id: `gw-id-${i}`, code: `GW${i}`, nodeId: `node${i}`, name: `网关${i}`, stationId: `station-${i}`, stationCode: `S${i}`, serialNo: `SN${i}`, status: '正常', rawStatus: 'ACTIVE', firmware: '未知', lastSeen: '未知', source: 'ADMIN_MANAGED', version: 2 })),
    sensors: [], batches: [], approvals: [], advice: [], feedingPlans: [], audit: [], identityUsers: [], inspections: [], telemetry: [], ingressMessages: [], securityAlerts: [], telemetryCorrections: [], protocolChanges: [], systemHealth: [], adminJobs: [], recoveryIntegrations: [],
    protocolMetrics: [{ code: '41201', name: '水温', unit: '℃', version: '2.1', status: '生效', source: 'ADMIN_MANAGED' }],
    moduleAvailability: { gateways: true, sensors: true, approvals: true, advice: true, feeding: true, audit: true, identity: true, batches: true, inspections: true, telemetry: true, ingress: true, security: true, corrections: true, protocol: true, health: true, recovery: true },
  }
}
const roles = ['PLATFORM_SUPER_ADMIN']
it('批次已知品种代码显示中文，真实自定义名称、编号和编辑原值保留', () => {
  const data = fixture()
  data.batches = ['grass_carp', 'silver_carp', '自育 Custom-01', 'constructor'].map((species, i) => ({ id: `batch-custom-${i}`, name: `原批次-${i}`, stationCode: 'S0', species, status: '进行中', startedAt: '', source: 'MANUAL', version: 2 }))
  render(<AssetWorkspace kind="batches" data={data} roles={roles} onRefresh={vi.fn()} />)
  for (const label of ['草鱼', '鲢鱼', '自育 Custom-01', 'constructor', '原批次-0']) expect(screen.getByText(label)).toBeVisible()
  expect(screen.queryByText('grass_carp')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('搜索生产批次'), { target: { value: 'batch-custom-0' } })
  fireEvent.click(screen.getByRole('button', { name: '编辑' }))
  expect(screen.getByLabelText('养殖或种植品种')).toHaveValue('grass_carp')
  expect(data.batches[0]).toMatchObject({ id: 'batch-custom-0', species: 'grass_carp' })
  expect(mutate).not.toHaveBeenCalled()
})
it('农事批次由塘期管理，即使动作权限已授予也不能从旧编辑或状态入口修改', () => {
  const data = fixture(); data.batches = [{ id: 'farm-batch', name: '草鱼农事批次', farmManaged: true, stationCode: 'S0', species: '草鱼', status: '进行中', startedAt: '', version: 2, source: 'MANUAL' }, { id: 'legacy-batch', name: '原批次', farmManaged: false, stationCode: 'S0', species: '鲈鱼', status: '计划中', startedAt: '', version: 2, source: 'MANUAL' }]
  render(<PermissionContext value={{ surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'batch:update'], route_permissions: [{ path: '/api/iot/admin/v1/batches/{id}', method: 'PATCH', permission_code: 'batch:update', surface: 'BACKEND' }] }}><AssetWorkspace kind="batches" data={data} roles={['VIEWER']} onRefresh={vi.fn()} maintenance={() => <p>旧状态维护</p>} /></PermissionContext>)
  expect(screen.getAllByRole('button', { name: '编辑' })[0]).toBeDisabled()
  expect(screen.getAllByRole('button', { name: '状态与高级维护' })[0]).toBeDisabled()
  expect(screen.getAllByRole('button', { name: '编辑' })[1]).toBeEnabled()
  expect(screen.getByRole('link', { name: '打开批次与作业' })).toHaveAttribute('href', '/?workspace=farm&farm-section=production')
  expect(mutate).not.toHaveBeenCalled()
})
beforeEach(() => { mutate.mockReset(); mutate.mockResolvedValue({ gateway_code: 'generated-gateway' }) })
it('当前塘的跨基地网关仅提交序列号和版本', async () => {
  const data = fixture(), onRefresh = vi.fn()
  data.gateways[0].technicalStationId = 'old-site'
  renderPond(<AssetWorkspace kind="gateways" data={data} currentStationCode="S0" roles={roles} onRefresh={onRefresh} />)
  fireEvent.click(screen.getByRole('button', { name: '更正序列号' }))
  expect(screen.getByLabelText('设备序列号')).toHaveValue('SN0')
  fireEvent.change(screen.getByLabelText('设备序列号'), { target: { value: 'NEW-SN' } })
  fireEvent.click(screen.getByRole('button', { name: '保存修改' }))
  await waitFor(() => expect(onRefresh).toHaveBeenCalledOnce())
  expect(mutate).toHaveBeenCalledExactlyOnceWith(testPondQuery('/gateways/GW0'), 'PATCH',
    { serial_no: 'NEW-SN', version: 2 }, expect.objectContaining({ version: 2 }))
})
it('网关使用基地真实ID，省略系统生成编码，防止重复点击', async () => {
  let resolve!: (v: unknown) => void
  mutate.mockImplementation(() => new Promise(r => { resolve = r }))
  render(<AssetWorkspace kind="gateways" data={fixture()} currentStationCode="S0" roles={roles} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: '新建网关' }))
  expect(screen.getByLabelText('所属基地')).toHaveValue('station-0')
  expect(screen.queryByLabelText('基地 ID')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('设备序列号'), { target: { value: 'REAL-SN' } })
  fireEvent.click(screen.getByRole('button', { name: '创建档案' }))
  fireEvent.click(screen.getByRole('button', { name: '正在保存…' }))
  expect(mutate).toHaveBeenCalledTimes(1)
  expect(mutate.mock.calls[0][2]).toEqual({ station_id: 'station-0', serial_no: 'REAL-SN' })
  await act(async () => resolve({ gateway_code: 'G-new' }))
  expect(await screen.findByText(/G-new/)).toBeInTheDocument()
})
it('切换基地清除网关选择，指标名称转换成协议编码', async () => {
  render(<AssetWorkspace kind="sensors" data={fixture()} currentStationCode="S0" roles={roles} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: '新建传感器' }))
  fireEvent.change(screen.getByLabelText('采集网关'), { target: { value: 'gw-id-0' } })
  fireEvent.change(screen.getByLabelText('所属基地'), { target: { value: 'station-1' } })
  expect(screen.getByLabelText('采集网关')).toHaveValue('')
  expect(screen.queryByRole('option', { name: 'GW0（SN0）' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('采集网关'), { target: { value: 'gw-id-1' } })
  fireEvent.change(screen.getByLabelText('监测指标'), { target: { value: '41201' } })
  fireEvent.click(screen.getByRole('button', { name: '创建档案' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledWith('/sensors', 'POST', { gateway_id: 'gw-id-1', metric_code: 41201 }, expect.anything()))
})
it('编辑回填且仅发送修改字段与版本', async () => {
  render(<AssetWorkspace kind="stations" data={fixture()} currentStationCode="S0" roles={roles} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: '编辑' }))
  expect(screen.getByLabelText('基地名称')).toHaveValue('甲基地')
  fireEvent.change(screen.getByLabelText('基地名称'), { target: { value: '甲基地新名' } })
  fireEvent.click(screen.getByRole('button', { name: '保存修改' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledWith('/stations/S0', 'PATCH', { name: '甲基地新名', version: 2 }, expect.objectContaining({ version: 2 })))
})
it('相同内容失败重试使用同一幂等键', async () => {
  mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })
  render(<AssetWorkspace kind="batches" data={fixture()} currentStationCode="S0" roles={roles} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: '新建生产批次' }))
  fireEvent.change(screen.getByLabelText('养殖或种植品种'), { target: { value: '鲈鱼' } })
  fireEvent.click(screen.getByRole('button', { name: '创建档案' }))
  await screen.findByRole('alert')
  fireEvent.click(screen.getByRole('button', { name: '创建档案' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2))
  expect(mutate.mock.calls[0][3].idempotencyKey).toEqual(mutate.mock.calls[1][3].idempotencyKey)
})
it('只读账号不能建档，缺失内部ID不回退业务编号', () => {
  const data = fixture(); data.stations.forEach(s => { delete s.id })
  const { rerender } = render(<AssetWorkspace kind="gateways" data={data} currentStationCode="S0" roles={['VIEWER']} onRefresh={vi.fn()} />)
  expect(screen.queryByRole('button', { name: '新建网关' })).not.toBeInTheDocument()
  rerender(<AssetWorkspace kind="gateways" data={data} currentStationCode="S0" roles={roles} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: '新建网关' }))
  expect(screen.getByLabelText('所属基地')).toHaveValue('')
  expect(screen.queryByRole('option', { name: '甲基地' })).not.toBeInTheDocument()
})
it('全局基地切换关闭旧编辑、全部授权范围可查看其他基地', () => {
  const data = fixture()
  const { rerender } = render(<AssetWorkspace kind="stations" data={data} currentStationCode="S0" roles={roles} onRefresh={vi.fn()} />)
  fireEvent.change(screen.getByLabelText('查看范围'), { target: { value: 'all' } })
  expect(screen.getByText('乙基地')).toBeInTheDocument()
  fireEvent.click(screen.getAllByRole('button', { name: '编辑' })[0])
  rerender(<AssetWorkspace kind="stations" data={data} currentStationCode="S1" roles={roles} onRefresh={vi.fn()} />)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
it('StrictMode下保存仍结束，基地操作员无新建基地权限', async () => {
  const { rerender } = render(<StrictMode><AssetWorkspace kind="gateways" data={fixture()} currentStationCode="S0" roles={roles} onRefresh={vi.fn()} /></StrictMode>)
  fireEvent.click(screen.getByRole('button', { name: '新建网关' }))
  fireEvent.click(screen.getByRole('button', { name: '创建档案' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  rerender(<AssetWorkspace kind="stations" data={fixture()} currentStationCode="S0" roles={['STATION_OPERATOR']} onRefresh={vi.fn()} />)
  expect(screen.queryByRole('button', { name: '新建基地' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '编辑' })).toBeEnabled()
})

it('长基地编号缩略显示，复制仍写入完整原编号', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
  const data = fixture(), code = 'HH-ST-133f414a534a98309591c6ef6fe2493f40875641aec87950'
  data.stations[0].code = code
  try {
    render(<AssetWorkspace kind="stations" data={data} currentStationCode={code} roles={roles} onRefresh={vi.fn()} />)
    expect(screen.getByText('HH-ST-…c87950')).toBeVisible()
    expect(screen.queryByText(code, { exact: true })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '复制甲基地的基地编号' }))
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(code))
    expect(await screen.findByRole('status')).toHaveTextContent('已复制完整编号')
    expect(mutate).not.toHaveBeenCalled()
  } finally { vi.unstubAllGlobals() }
})
it('复制被拒绝时提供完整编号手动复制，不显示已复制', async () => {
  vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText: vi.fn().mockRejectedValue(new Error('denied')) } })
  try {
    render(<AssetWorkspace kind="stations" data={fixture()} currentStationCode="S0" roles={roles} onRefresh={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: '复制甲基地的基地编号' }))
    expect(await screen.findByLabelText('甲基地的基地编号全文')).toHaveTextContent('S0')
    expect(screen.queryByText('已复制')).not.toBeInTheDocument()
  } finally { vi.unstubAllGlobals() }
})

it('新建基地通过地址与地图记录坐标，未选点不能保存', async () => {
  mutate.mockResolvedValue({ station_code: 'NEW', status: 'ACTIVE' })
  vi.stubGlobal('fetch',vi.fn(async (url:string) => ({ok:true,text:async()=>JSON.stringify({features:[{properties:{adcode:Number(url.split('/').at(-1)?.replace('.json','')),name:'江城区',center:[111.968909,21.859182]},geometry:{type:'Polygon',coordinates:[[[111,21],[113,21],[113,23],[111,23],[111,21]]]}}]})})))
  render(<AssetWorkspace kind="stations" data={fixture()} currentStationCode="S0" roles={roles} onRefresh={vi.fn()} />)
  fireEvent.change(screen.getByLabelText('搜索基地'), { target: { value: '甲' } })
  fireEvent.click(screen.getByRole('button',{name:'新建基地'}))
  expect(screen.queryByLabelText('现场纬度')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('基地名称'),{target:{value:'新基地'}})
  fireEvent.change(screen.getByLabelText('基地类型'),{target:{value:'AQUACULTURE'}})
  fireEvent.change(screen.getByLabelText('省份 / 自治区 / 直辖市'),{target:{value:'广东省'}})
  fireEvent.change(screen.getByLabelText('地级市 / 地区 / 自治州'),{target:{value:'阳江市'}})
  fireEvent.change(screen.getByLabelText('区 / 县 / 县级市'),{target:{value:'江城区'}})
  fireEvent.change(screen.getByLabelText('详细地址'),{target:{value:'平冈农场'}})
  fireEvent.click(screen.getByRole('button',{name:'创建档案'}))
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.click(await screen.findByRole('button',{name:'使用区域定位（待核验）'}))
  fireEvent.click(screen.getByRole('button',{name:'创建档案'}))
  await waitFor(()=>expect(mutate).toHaveBeenCalledTimes(1))
  expect(mutate.mock.calls[0][2]).toMatchObject({name:'新基地',province:'广东省',city:'阳江市',district:'江城区',address_detail:'平冈农场',latitude:expect.any(Number),longitude:expect.any(Number)})
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(screen.getByLabelText('查看范围')).toHaveValue('all')
  expect(screen.getByLabelText('搜索基地')).toHaveValue('')
  expect(screen.getByText('乙基地')).toBeVisible()
  expect(screen.getByText('基地“新基地”已创建，可以接入设备。')).toHaveAttribute('role', 'status')
})

it('地址改回原值后恢复已保存定位，改名称不清空原坐标', async () => {
  const data=fixture();Object.assign(data.stations[0],{province:'广东省',city:'阳江市',district:'江城区',addressDetail:'原塘区',latitude:21.731234,longitude:111.901234})
  render(<AssetWorkspace kind="stations" data={data} currentStationCode="S0" roles={roles} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByRole('button',{name:'编辑'}))
  fireEvent.change(screen.getByLabelText('详细地址'),{target:{value:'新塘区'}})
  fireEvent.change(screen.getByLabelText('详细地址'),{target:{value:'原塘区'}})
  fireEvent.change(screen.getByLabelText('基地名称'),{target:{value:'更新名称'}})
  fireEvent.click(screen.getByRole('button',{name:'保存修改'}))
  await waitFor(()=>expect(mutate).toHaveBeenCalledWith('/stations/S0','PATCH',{name:'更新名称',version:2},expect.objectContaining({version:2})))
})


it('关闭保护变化后Escape和关闭按钮都使用最新状态，不卸载结果未确认的弹窗', () => {
  const close = vi.fn()
  const view = render(<AssetDialog title="保存保护" onClose={close}><button>当前操作</button></AssetDialog>)
  view.rerender(<AssetDialog title="保存保护" closeDisabled onClose={close}><button>当前操作</button></AssetDialog>)
  fireEvent.keyDown(document, { key: 'Escape' }); fireEvent.click(screen.getByRole('button', { name: '关闭编辑' })); expect(close).not.toHaveBeenCalled()
  const unload = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(unload); expect(unload.defaultPrevented).toBe(true)
  view.rerender(<AssetDialog title="保存保护" onClose={close}><button>当前操作</button></AssetDialog>)
  fireEvent.keyDown(document, { key: 'Escape' }); expect(close).toHaveBeenCalledOnce()
})
it('重复SN与版本冲突分开提示，保留输入供直接更正',async()=>{
 mutate.mockRejectedValueOnce({reasonCode:'GATEWAY_SERIAL_CONFLICT'});renderPond(<AssetWorkspace kind="gateways" data={fixture()} currentStationCode="S0" roles={roles} onRefresh={vi.fn()}/>);fireEvent.click(screen.getByRole('button',{name:'更正序列号'}));fireEvent.change(screen.getByLabelText('设备序列号'),{target:{value:'EXISTING-SN'}});fireEvent.click(screen.getByRole('button',{name:'保存修改'}));expect(await screen.findByRole('alert')).toHaveTextContent('该序列号已被其他盒子使用，请核对机身序列号');expect(screen.queryByText('记录已被修改，请关闭编辑并刷新后重新核对。')).not.toBeInTheDocument();expect(screen.getByLabelText('设备序列号')).toHaveValue('EXISTING-SN');expect(screen.getByLabelText('设备序列号')).toBeEnabled();expect(mutate).toHaveBeenCalledTimes(1)
})

it('从公司进入基地时只列本公司并在新建时预填公司，清除筛选恢复授权基地',()=>{
 const data=fixture();data.organizations.push({id:'other-org',name:'其他公司',status:'ACTIVE',source:'ADMIN_MANAGED'});data.stations[1].organizationId='other-org';data.stations[1].organization='其他公司'
 render(<AssetWorkspace kind="stations" data={data} organizationId="org-id" currentStationCode="S1" roles={roles} onRefresh={vi.fn()}/>);expect(screen.getByText('甲基地')).toBeVisible();expect(screen.queryByText('乙基地')).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'新建基地'}));expect(screen.getByRole('combobox',{name:/经营主体/})).toHaveValue('org-id');expect(screen.queryByRole('option',{name:'其他公司'})).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'关闭编辑'}));fireEvent.click(screen.getByRole('button',{name:'查看全部授权基地'}));expect(screen.getByText('乙基地')).toBeVisible();
})
it('明确公司已失权或未加载时不退成其他公司基地，也不能误建',()=>{const data=fixture();render(<AssetWorkspace kind="stations" data={data} organizationId="not-readable" roles={roles} onRefresh={vi.fn()}/>);expect(screen.queryByText('甲基地')).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'新建基地'})).not.toBeInTheDocument();expect(screen.getByRole('alert')).toHaveTextContent('当前公司未加载或访问范围已变化')})

it('塘口快捷入口只按平台或本公司真实最高显示，不从设备或IAM普通角色猜生产权限',()=>{
 const data=fixture(),view=render(<PermissionContext value={{surface_mode:'BACKEND_AND_SCREEN',effective_permissions:['surface.backend.access','station:update'],route_permissions:[{path:'/api/iot/admin/v1/stations/{id}',method:'PATCH',permission_code:'station:update',surface:'BACKEND'}]}}><AssetWorkspace kind="stations" data={data} roles={['ORG_ADMIN','STATION_OPERATOR']} onRefresh={vi.fn()}/></PermissionContext>);expect(screen.queryByRole('link',{name:'塘口/地块'})).not.toBeInTheDocument();view.rerender(<PermissionContext value={{surface_mode:'BACKEND_AND_SCREEN',effective_permissions:[],organization_id:'org-id',is_company_permission_owner:true}}><AssetWorkspace kind="stations" data={data} roles={['VIEWER']} onRefresh={vi.fn()}/></PermissionContext>);expect(screen.getAllByRole('link',{name:'塘口/地块'})).toHaveLength(2)
})

it('基地页按公司筛选时，“新建基地”只看这家公司能否新建；不筛选时沿用合并权限', () => {
  const data = fixture()
  data.organizations = [{ id: 'org-x', name: '甲水产', status: 'ACTIVE', source: 'ADMIN_MANAGED' }, { id: 'org-y', name: '乙渔业', status: 'ACTIVE', source: 'ADMIN_MANAGED' }]
  data.stations = data.stations.map((station, i) => ({ ...station, organizationId: i ? 'org-y' : 'org-x' }))
  const routes = [{ path: '/api/iot/admin/v1/stations', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' }, { path: '/api/iot/admin/v1/stations', method: 'POST', permission_code: 'station:create', surface: 'BACKEND' }]
  const backend = ['surface.backend.access', 'station:read']
  const access = { surface_mode: 'BACKEND_AND_SCREEN' as const, effective_permissions: [...backend, 'station:create'], route_permissions: routes, organization_permissions: [
    { organization_id: 'org-x', surface_mode: 'BACKEND_AND_SCREEN' as const, effective_permissions: [...backend, 'station:create'], version: 1, is_company_permission_owner: false },
    { organization_id: 'org-y', surface_mode: 'BACKEND_AND_SCREEN' as const, effective_permissions: backend, version: 1, is_company_permission_owner: false },
  ] }
  const view = (organizationId?: string) => render(<PermissionContext.Provider value={access}><AssetWorkspace kind="stations" data={data} roles={['ORG_ADMIN']} organizationId={organizationId} onRefresh={vi.fn()} /></PermissionContext.Provider>)
  const y = view('org-y')
  expect(screen.queryByRole('button', { name: '新建基地' })).not.toBeInTheDocument()
  expect(screen.getByText('乙基地')).toBeInTheDocument()
  y.unmount()
  const x = view('org-x')
  expect(screen.getByRole('button', { name: '新建基地' })).toBeEnabled()
  x.unmount()
  view()
  expect(screen.getByRole('button', { name: '新建基地' })).toBeEnabled()
})

describe('AssetDialog（多页共用弹窗）迁到设计底子', () => {
  it('外框是就地渲染的 design 抽屉：带 asset-editor 作用域，关闭按钮名“关闭编辑”，Esc 关闭，点遮罩不关闭', async () => {
    const onClose = vi.fn()
    const { container } = render(<main><AssetDialog title="新建基地" onClose={onClose}><label>名称<input /></label></AssetDialog></main>)
    const dialog = screen.getByRole('dialog', { name: '新建基地' })
    expect(dialog).toHaveClass('ds-drawer', 'ds-drawer--lg', 'asset-editor')
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    // 就地渲染：仍在页面 main 里，旧内容样式（.app-shell main …）继续生效
    expect(container.querySelector('main')).toContainElement(dialog)
    fireEvent.click(document.querySelector('.ds-scrim')!)
    expect(onClose).not.toHaveBeenCalled()
    fireEvent.keyDown(screen.getByLabelText('名称'), { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: '关闭编辑' }))
    expect(onClose).toHaveBeenCalledTimes(2)
  })

  it('结果未确认时禁止关闭，并在离开页面前提示', async () => {
    const onClose = vi.fn()
    render(<AssetDialog title="上传检测资料" closeDisabled onClose={onClose}><input aria-label="备注" /></AssetDialog>)
    expect(screen.getByRole('button', { name: '关闭编辑' })).toBeDisabled()
    fireEvent.keyDown(screen.getByLabelText('备注'), { key: 'Escape' })
    expect(onClose).not.toHaveBeenCalled()
    const event = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
  })
})
