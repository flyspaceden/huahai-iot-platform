import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { AdminSnapshot } from './types'
import App from './App'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { adminApi } = vi.hoisted(() => ({
  adminApi: {
    mode: 'api' as const,
    login: vi.fn(),
    verifyMfa: vi.fn(),
    verifyMfaRecovery: vi.fn(),
    restoreSession: vi.fn(),
    refreshSession: vi.fn(),
    logout: vi.fn(),
    changePassword: vi.fn(),
    getSnapshot: vi.fn(),
    read: vi.fn(),
    mutate: vi.fn(),
    prepareFeedingCommand: vi.fn(),
    clearLocalSession: vi.fn(),
  },
}))
vi.mock('./api', () => ({ adminApi }))

const snapshot = (name: string): AdminSnapshot => ({
  organizations: [],
  stations: [{id:'10000000-0000-4000-8000-000000000001',organizationId:'20000000-0000-4000-8000-000000000001', code: 'S-1', name, organization: '组织', status: 'ACTIVE', source: 'DEVICE', freshness: '刚刚', gatewayCount: 1, sensorCount: 1 }],
  gateways: [], sensors: [], approvals: [], advice: [], feedingPlans: [], audit: [], identityUsers: [], batches: [], inspections: [], telemetry: [], ingressMessages: [], securityAlerts: [], telemetryCorrections: [], protocolMetrics: [], protocolChanges: [], systemHealth: [], adminJobs: [], recoveryIntegrations: [],
  moduleAvailability: { gateways: true, sensors: true, approvals: false, advice: true, feeding: true, audit: true, identity: false, batches: true, inspections: true, telemetry: true, ingress: false, security: true, corrections: true, protocol: true, health: true, recovery: false },
})

const pondUnit='30000000-0000-4000-8000-000000000001'
function pondReads(sensors:Record<string,unknown>[]=[],latest:Record<string,unknown>[]=[]){adminApi.read.mockImplementation((path:string)=>Promise.resolve(path.startsWith('/ponds?')?{station_id:'10000000-0000-4000-8000-000000000001',items:[{unit_id:pondUnit,station_id:'10000000-0000-4000-8000-000000000001',organization_id:'20000000-0000-4000-8000-000000000001',code:'34',name:'34号塘',status:'ACTIVE'}],read_only:true,has_more:false}:path.startsWith('/ponds/')?{items:[],unit_id:pondUnit,has_more:false,read_only:true,operation:'sensor.read',minimal_relation:true}:path.startsWith('/sensors?')?sensors:path.startsWith('/telemetry/latest?')?latest:path.startsWith('/sensor-model-templates')?{published:[]}:[]))}
async function selectPond(){await screen.findByRole('option',{name:'34号塘'});fireEvent.change(screen.getByLabelText('当前塘口'),{target:{value:pondUnit}})}

async function signIn() {
  fireEvent.click(await screen.findByRole('button', { name: '使用原有密码账号登录' }))
  await waitFor(() => expect(screen.getByLabelText('登录名')).toBeInTheDocument())
  fireEvent.change(screen.getByLabelText('登录名'), { target: { value: 'viewer' } })
  fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
  await waitFor(() => expect(screen.getByLabelText('6 位验证代码')).toBeInTheDocument())
  fireEvent.change(screen.getByLabelText('6 位验证代码'), { target: { value: '123456' } })
  fireEvent.click(screen.getByRole('button', { name: '验证并进入' }))
  await screen.findByRole('heading', { name: '运营总览' })
}

describe('API 快照刷新', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '/')
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    adminApi.login.mockResolvedValue({ mfaRequired: true })
    adminApi.verifyMfa.mockResolvedValue({ displayName: '只读用户', roles: ['AUDITOR'] })
    adminApi.verifyMfaRecovery.mockResolvedValue({ displayName: '只读用户', roles: ['AUDITOR'] })
    adminApi.restoreSession.mockResolvedValue(null)
    adminApi.refreshSession.mockResolvedValue(undefined)
    adminApi.logout.mockResolvedValue(undefined)
    adminApi.changePassword.mockResolvedValue(undefined)
    adminApi.prepareFeedingCommand.mockRejectedValue(new Error('CONTROL_ROUTE_NOT_REGISTERED'))
    adminApi.mutate.mockResolvedValue({})
    adminApi.read.mockResolvedValue({})
    adminApi.getSnapshot.mockReset()
    adminApi.getSnapshot.mockResolvedValue(snapshot('基地一'))
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.clearAllMocks()
  })

  it('会话成功后先显示后台框架，数据未完成也能导航且不重复请求', async () => {
    let finish!: (value: AdminSnapshot) => void
    adminApi.restoreSession.mockResolvedValue({ displayName: '管理员', roles: ['AUDITOR'] })
    adminApi.getSnapshot.mockImplementation(() => new Promise<AdminSnapshot>(resolve => { finish = resolve }))
    render(<App />)
    expect(await screen.findByRole('heading', { name: '已登录，正在更新管理数据' })).toBeInTheDocument()
    expect(screen.getByRole('navigation', { name: '主导航' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '退出' })).toBeInTheDocument()
    expect(screen.queryByText('尚无授权基地')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '实时与历史遥测' }))
    expect(screen.getByRole('button', { name: '实时与历史遥测' })).toHaveAttribute('aria-current', 'page')
    await act(async () => { vi.advanceTimersByTime(60_000); await Promise.resolve() })
    expect(adminApi.getSnapshot).toHaveBeenCalledTimes(1)
    await act(async () => { finish(snapshot('基地一')); await Promise.resolve() })
    expect(screen.queryByRole('heading', { name: '已登录，正在更新管理数据' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '实时与历史遥测' })).toHaveAttribute('aria-current', 'page')
    window.history.replaceState(null, '', '/')
  })

  it('首次数据失败保留登录和导航，重试只加载数据', async () => {
    adminApi.restoreSession.mockResolvedValue({ displayName: '管理员', roles: ['AUDITOR'] })
    adminApi.getSnapshot.mockRejectedValueOnce(new Error('ADMIN_NETWORK_UNAVAILABLE')).mockResolvedValue(snapshot('基地一'))
    render(<App />)
    expect(await screen.findByRole('heading', { name: '管理数据暂不可用' })).toBeInTheDocument()
    expect(screen.getByText('已登录')).toBeInTheDocument()
    expect(screen.getByRole('navigation', { name: '主导航' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新加载数据' }))
    expect(await screen.findByRole('heading', { name: '运营总览' })).toBeInTheDocument()
    expect(adminApi.login).not.toHaveBeenCalled()
    expect(adminApi.restoreSession).toHaveBeenCalledTimes(1)
    expect(adminApi.getSnapshot).toHaveBeenCalledTimes(2)
  })

  it('数据仍在加载时退出，迟到的结果不能恢复已退出界面', async () => {
    let finish!: (value: AdminSnapshot) => void
    adminApi.restoreSession.mockResolvedValue({ displayName: '管理员', roles: ['AUDITOR'] })
    adminApi.getSnapshot.mockImplementation(() => new Promise<AdminSnapshot>(resolve => { finish = resolve }))
    render(<App />)
    await screen.findByRole('heading', { name: '已登录，正在更新管理数据' })
    fireEvent.click(screen.getByRole('button', { name: '退出' }))
    await screen.findByRole('heading', { name: '进入你的基地工作区' })
    await act(async () => { finish(snapshot('旧资料')); await Promise.resolve() })
    expect(screen.getByRole('heading', { name: '进入你的基地工作区' })).toBeInTheDocument()
    expect(screen.queryByText('旧资料')).not.toBeInTheDocument()
  })

  it('每30秒刷新一次，后台刷新失败时保留已有数据并提示', async () => {
    render(<App />)
    await signIn()
    await waitFor(() => expect(adminApi.getSnapshot).toHaveBeenCalledTimes(1))

    adminApi.getSnapshot.mockRejectedValueOnce(new Error('ADMIN_NETWORK_UNAVAILABLE'))
    await act(async () => {
      vi.advanceTimersByTime(30_000)
      await Promise.resolve()
    })
    expect(adminApi.getSnapshot).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('heading', { name: '基地一' })).toBeInTheDocument()
    expect(screen.getByText(/数据刷新失败，当前仍保留上一次数据/)).toBeInTheDocument()
  })

  it('同一刷新请求未完成时不并发发起下一次请求', async () => {
    let resolveRefresh!: (value: AdminSnapshot) => void
    adminApi.getSnapshot.mockReset()
    adminApi.getSnapshot.mockResolvedValueOnce(snapshot('基地一')).mockImplementationOnce(() => new Promise<AdminSnapshot>((resolve) => { resolveRefresh = resolve }))
    render(<App />)
    await signIn()
    await waitFor(() => expect(adminApi.getSnapshot).toHaveBeenCalledTimes(1))
    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve() })
    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve() })
    expect(adminApi.getSnapshot).toHaveBeenCalledTimes(2)
    await act(async () => { resolveRefresh(snapshot('基地二')); await Promise.resolve() })
    expect(screen.getByRole('heading', { name: '基地二' })).toBeInTheDocument()
  })

  it('基地来源缺失时显示来源不可用，不回退为测试数据', async () => {
    const missingSource = snapshot('基地一')
    missingSource.stations[0] = { ...missingSource.stations[0], source: undefined as never }
    adminApi.getSnapshot.mockReset()
    adminApi.getSnapshot.mockResolvedValue(missingSource)
    render(<App />)
    await signIn()
    expect(screen.getAllByText('来源待补充').length).toBeGreaterThan(0)
    expect(screen.queryByText(/测试生成数据/)).not.toBeInTheDocument()
  })

  it('经营主体表单按真实 API 契约提交并触发刷新', async () => {
    adminApi.verifyMfa.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    render(<App />)
    await signIn()
    fireEvent.click(screen.getByRole('button', { name: '经营主体' }))
    fireEvent.click(await screen.findByText('新建经营主体'))
    fireEvent.change(screen.getByLabelText('名称'), { target: { value: '新组织' } })
    fireEvent.click(screen.getByRole('button', { name: '提交申请' }))
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledWith('/organizations', 'POST', { name: '新组织' }, expect.objectContaining({ version: undefined })))
  })

  it('MFA 登录可以切换到恢复码且错误文案不泄露服务端原因码', async () => {
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: '使用原有密码账号登录' }))
  await waitFor(() => expect(screen.getByLabelText('登录名')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
    await waitFor(() => expect(screen.getByLabelText('6 位验证代码')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: '改用恢复码' }))
    fireEvent.change(screen.getByLabelText('一次性恢复码'), { target: { value: 'recovery-code' } })
    adminApi.verifyMfaRecovery.mockRejectedValueOnce(new Error('AUTH_MFA_RECOVERY_INVALID'))
    fireEvent.click(screen.getByRole('button', { name: '验证并进入' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('验证失败，请检查凭据或验证码后重试')
    expect(adminApi.verifyMfaRecovery).toHaveBeenCalledWith('recovery-code')
    expect(screen.queryByText(/AUTH_/)).not.toBeInTheDocument()
  })

  it('生产API返回直接认证时不显示六位验证码页面', async () => {
    adminApi.login.mockResolvedValueOnce({
      mfaRequired: false,
      user: { displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] },
    })
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: '使用原有密码账号登录' }))
  await waitFor(() => expect(screen.getByLabelText('登录名')).toBeInTheDocument())
    fireEvent.change(screen.getByLabelText('登录名'), { target: { value: 'admin' } })
    fireEvent.change(screen.getByLabelText('密码'), { target: { value: 'password' } })
    fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
    await screen.findByRole('heading', { name: '运营总览' })
    expect(screen.queryByLabelText('6 位验证代码')).not.toBeInTheDocument()
  })

  it('会话被撤销时自动返回登录页，不显示管理数据不可用', async () => {
    render(<App />)
    await signIn()
    await waitFor(() => expect(adminApi.getSnapshot).toHaveBeenCalledTimes(1))
    adminApi.getSnapshot.mockRejectedValueOnce(Object.assign(new Error('会话已失效'), { reasonCode: 'AUTH_SESSION_REVOKED' }))
    await act(async () => {
      vi.advanceTimersByTime(30_000)
      await Promise.resolve()
    })
    expect(await screen.findByRole('heading', { name: '进入你的基地工作区' })).toBeInTheDocument()
    expect(screen.queryByText('管理数据暂不可用')).not.toBeInTheDocument()
    expect(adminApi.clearLocalSession).toHaveBeenCalled()
  })

  it('检测档案使用中文结构化字段，不要求填写JSON', async () => {
    adminApi.verifyMfa.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    const data = snapshot('基地一')
    data.batches = [{ id: 'batch-1', internalId: 'batch-1', stationId: 'station-1', stationCode: 'S-1', name: '鲈鱼首批', species: '鲈鱼', status: '进行中', startedAt: '2026-09-01T00:00:00Z', source: 'ADMIN_MANAGED' }]
    adminApi.getSnapshot.mockResolvedValue(data)
    render(<App />)
    await signIn()
    fireEvent.click(screen.getByRole('button', { name: '检测档案' }))
    fireEvent.click(await screen.findByText('新建检测档案'))
    expect(screen.queryByText('检测结果 JSON')).not.toBeInTheDocument()
    fireEvent.change(screen.getByRole('combobox', { name: /生产批次/ }), { target: { value: 'batch-1' } })
    fireEvent.change(screen.getByLabelText('检测项目'), { target: { value: '水质检测' } })
    fireEvent.change(screen.getByLabelText('检测结论'), { target: { value: 'PASS' } })
    fireEvent.change(screen.getByLabelText('结论说明'), { target: { value: '指标符合要求' } })
    fireEvent.change(screen.getByLabelText('结果来源'), { target: { value: 'LAB' } })
    fireEvent.click(screen.getByRole('button', { name: '提交申请' }))
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledWith('/inspections', 'POST', {
      batch_id: 'batch-1',
      source_type: 'LAB',
      result_payload: expect.objectContaining({ item: '水质检测', result: 'PASS', conclusion: '指标符合要求' }),
    }, expect.objectContaining({ version: undefined })))
  })

  it('多个传感器只显示一组维护面板', async () => {
    const sensors = snapshot('基地一')
    sensors.sensors = [
      { code: 'sensor-1', name: '溶解氧传感器', stationCode: 'S-1', metric: '41206 · 溶解氧 mg/L', value: '6.8', status: '正常', calibration: '已标定', freshness: '刚刚', source: 'DEVICE', version: 1 },
      { code: 'sensor-2', name: '水温传感器', stationCode: 'S-1', metric: '41201 · 水温 ℃', value: '24.1', status: '正常', calibration: '已标定', freshness: '刚刚', source: 'DEVICE', version: 1 },
    ]
    adminApi.verifyMfa.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockReset()
    adminApi.getSnapshot.mockResolvedValue(sensors)
    pondReads([{sensor_id:'sensor-id-1',sensor_code:'sensor-1',metric_code:41206,status:'ACTIVE',version:1},{sensor_id:'sensor-id-2',sensor_code:'sensor-2',metric_code:41201,status:'ACTIVE',version:1}])
    render(<App />)
    await signIn()
    fireEvent.click(screen.getByRole('button', { name: '传感器' }))
    expect(screen.queryByText('修改传感器资料')).not.toBeInTheDocument()
    await selectPond()
    fireEvent.click(await screen.findByRole('tab', { name: '旧版档案' }))
    await screen.findByText('sensor-1')
    fireEvent.click(screen.getAllByRole('button', { name: '状态与高级维护' })[0])
    expect(screen.queryByText('修改传感器资料')).not.toBeInTheDocument()
    expect(await screen.findAllByText('变更传感器状态')).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: '正式提交（证据服务待接入）' })).toHaveLength(1)
  })

  it('提交操作时会话失效也立即返回登录页', async () => {
    adminApi.verifyMfa.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.mutate.mockRejectedValueOnce(Object.assign(new Error('会话已失效'), { reasonCode: 'AUTH_SESSION_REVOKED' }))
    render(<App />)
    await signIn()
    fireEvent.click(screen.getByRole('button', { name: '经营主体' }))
    fireEvent.click(await screen.findByText('新建经营主体'))
    fireEvent.change(screen.getByLabelText('名称'), { target: { value: '新组织' } })
    fireEvent.click(screen.getByRole('button', { name: '提交申请' }))
    expect(await screen.findByRole('heading', { name: '进入你的基地工作区' })).toBeInTheDocument()
    expect(screen.queryByText(/AUTH_SESSION_REVOKED/)).not.toBeInTheDocument()
  })

  it('修改密码是用户主动操作，成功后清理会话并返回登录页', async () => {
    render(<App />)
    await signIn()
    fireEvent.click(screen.getByRole('button', { name: '修改密码' }))
    const passwordDialog = await screen.findByRole('dialog', { name: '修改密码' })
    expect(passwordDialog).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('当前密码'), { target: { value: '123456Huahai!' } })
    fireEvent.change(screen.getByLabelText('新密码'), { target: { value: 'short' } })
    fireEvent.change(screen.getByLabelText('再次输入新密码'), { target: { value: 'short' } })
    fireEvent.click(within(passwordDialog).getByRole('button', { name: '修改密码' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('至少6位')
    expect(adminApi.changePassword).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText('新密码'), { target: { value: 'Huahai-Admin-2026!' } })
    fireEvent.change(screen.getByLabelText('再次输入新密码'), { target: { value: 'Huahai-Admin-2026!' } })
    fireEvent.click(within(passwordDialog).getByRole('button', { name: '修改密码' }))
    await waitFor(() => expect(adminApi.changePassword).toHaveBeenCalledWith({ currentPassword: '123456Huahai!', newPassword: 'Huahai-Admin-2026!' }))
    expect(await screen.findByRole('heading', { name: '进入你的基地工作区' })).toBeInTheDocument()
  })
  it('其他标签更换身份时先清空旧基地再恢复新会话', async () => {
    let receive: ((event: {data:unknown}) => void)|null = null
    vi.stubGlobal('BroadcastChannel',class {
      set onmessage(fn: (event:{data:unknown})=>void) { receive=fn }
      postMessage() {}
      close() {}
    })
    adminApi.getSnapshot.mockResolvedValue(snapshot('旧公司基地'))
    render(<App />)
    await signIn()
    expect(screen.getAllByText('旧公司基地').length).toBeGreaterThan(0)
    let finishRestore!: (user:{displayName:string;roles:string[]})=>void
    adminApi.restoreSession.mockReturnValue(new Promise(resolve=>{finishRestore=resolve}))
    adminApi.getSnapshot.mockResolvedValue(snapshot('新公司基地'))
    await act(async()=>{receive?.({data:{type:'auth-changed',tabId:'other-tab'}})})
    expect(screen.queryByText('旧公司基地')).not.toBeInTheDocument()
    await act(async()=>{finishRestore({displayName:'新公司用户',roles:['AUDITOR']})})
    await screen.findAllByText('新公司基地')
    expect(screen.queryByText('旧公司基地')).not.toBeInTheDocument()
    expect(adminApi.clearLocalSession).toHaveBeenCalled()
    vi.unstubAllGlobals()
  })

})

it('V2采样持续更新时不因旧传感器档案为空而显示离线或等待接入',async()=>{
 const data=snapshot('阳江永兴水产')
 data.gateways=[{id:'g-v2',code:'g-v2',name:'真实网关',stationCode:'S-1',serialNo:'v2',status:'正常',firmware:'2',lastSeen:'最后数据待核验',source:'DEVICE'}]
 data.sensors=[]
 data.moduleAvailability.sensors=false
 data.telemetry=[{id:'t-v2',stationCode:'S-1',sensorCode:'永兴1号塘',gatewayId:'g-v2',channelId:'c-v2',metric:'溶解氧',value:'3.92',observedAt:new Date().toISOString(),kind:'实时',source:'DEVICE'}]
 adminApi.restoreSession.mockResolvedValue({displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']})
 adminApi.getSnapshot.mockResolvedValue(data)
 pondReads([],[{station_id:data.stations[0].id,unit_id:pondUnit,gateway_id:'g-v2',channel_id:'c-v2',point_id:'point-v2',physical_asset_id:'physical-v2',asset_id:'asset-v2',metric_code:41206,unit:'mg/L',point_name:'永兴1号塘',observed_at:new Date().toISOString(),original:{value_text:'3.92',source_type:'DEVICE'}}])
 render(<App/>)
 expect(await screen.findByText('在线',{selector:'.status'})).toBeInTheDocument()
 expect(screen.getByRole('heading',{name:'数据已接入'})).toBeInTheDocument()
 expect(screen.queryByRole('heading',{name:'等待基地接入'})).not.toBeInTheDocument()
 expect(screen.queryByText('离线',{selector:'.status'})).not.toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:/数据新鲜度/}))
 await selectPond()
 expect(await screen.findByRole('cell',{name:'3.92 mg/L'})).toBeInTheDocument()
})

it('刷新失败保留的旧采样会自行变旧，不持续显示在线',async()=>{
 vi.useFakeTimers({toFake:['setInterval','clearInterval']})
 const epoch=Date.parse('2026-10-09T10:00:00+08:00')
 const clock=vi.spyOn(Date,'now').mockReturnValue(epoch)
 const data=snapshot('缓存基地')
 data.gateways=[{id:'g',code:'g',name:'网关',stationCode:'S-1',serialNo:'s',status:'正常',firmware:'2',lastSeen:'最后数据待核验',source:'DEVICE'}]
 data.telemetry=[{id:'t',stationCode:'S-1',sensorCode:'测点',gatewayId:'g',channelId:'c',metric:'水温',value:'28',observedAt:new Date(epoch).toISOString(),kind:'实时',source:'DEVICE'}]
 adminApi.restoreSession.mockResolvedValue({displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']})
 adminApi.getSnapshot.mockResolvedValueOnce(data).mockRejectedValue(new Error('NETWORK_UNAVAILABLE'))
 render(<App/>)
 try {
  expect(await screen.findByText('在线',{selector:'.status'})).toBeInTheDocument()
  clock.mockReturnValue(epoch+6*60000)
  await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
  expect(screen.getByText('数据较早',{selector:'.status'})).toBeInTheDocument()
  expect(screen.queryByText('在线',{selector:'.status'})).not.toBeInTheDocument()
 } finally {clock.mockRestore();vi.useRealTimers()}
})

it.each(['/screens/overview', '/screen-settings/stations/old-base', '/gateway-onboarding', '/sensor-onboarding'])('从旧入口 %s 登录新只读账号时按新账号范围着陆', async oldPath => {
 window.history.replaceState(null, '', oldPath)
 adminApi.getSnapshot.mockClear()
 adminApi.read.mockClear()
 adminApi.restoreSession.mockResolvedValue(null)
 adminApi.login.mockResolvedValue({ mfaRequired: false, user: { displayName: '新基地用户', roles: ['VIEWER'] } })
 adminApi.getSnapshot.mockResolvedValue(snapshot('旧基地'))
 adminApi.read.mockImplementation((path: string) => Promise.resolve(path === '/screens?limit=2&offset=0'
  ? { total: 1, items: [{ station_id: 'new-base', slug: 'new-base', status: 'ACTIVE', published_revision_id: 'r' }] }
  : path.endsWith('/bootstrap') ? { screen: { station_name: '新基地' }, station: { station_id: 'new-base' }, revision: { revision_id: 'r', config: { title: '新基地', modules: [], theme: 'forest', font_size: 'normal', layout: 'standard', refresh_seconds: 30, trend_hours: 6 } } }
  : { revision_id: 'r', observations: [], alerts: [], module_status: {} }))
 render(<App />)
 fireEvent.click(await screen.findByRole('button', { name: '使用原有密码账号登录' }))
 fireEvent.change(screen.getByLabelText('登录名'), { target: { value: 'new-viewer' } })
 fireEvent.change(screen.getByLabelText('密码'), { target: { value: '123456' } })
 fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
 await waitFor(() => expect(window.location.pathname).toBe('/screens/base/new-base'))
 expect(await screen.findByRole('link', { name: '爱买买（新标签打开）' })).toBeInTheDocument()
 expect(adminApi.read.mock.calls.every(([path]) => !String(path).includes('old-base'))).toBe(true)
 expect(adminApi.getSnapshot).not.toHaveBeenCalled()
})

it('另一个标签页切换账号时，旧网关页也转到新账号的授权基地', async () => {
 const channels: Array<{ onmessage: ((event: { data: unknown }) => void) | null }> = []
 vi.stubGlobal('BroadcastChannel', class {
  onmessage: ((event: { data: unknown }) => void) | null = null
  constructor() { channels.push(this) }
  postMessage() {}
  close() {}
 })
 try {
  window.history.replaceState(null, '', '/gateway-onboarding')
  adminApi.restoreSession.mockReset()
  adminApi.restoreSession.mockResolvedValueOnce({ displayName: '旧管理员', roles: ['PLATFORM_SUPER_ADMIN'] }).mockResolvedValue({ displayName: '新只读账号', roles: ['VIEWER'] })
  adminApi.read.mockImplementation((path: string) => Promise.resolve(path === '/screens?limit=2&offset=0'
    ? { total: 1, items: [{ station_id: 'new-base', slug: 'new-base', status: 'ACTIVE', published_revision_id: 'r' }] }
    : path.endsWith('/bootstrap') ? { screen: { station_name: '新基地' }, station: { station_id: 'new-base' }, revision: { revision_id: 'r', config: { title: '新基地', modules: [], theme: 'forest', font_size: 'normal', layout: 'standard', refresh_seconds: 30, trend_hours: 6 } } }
    : path.endsWith('/snapshot') ? { revision_id: 'r', observations: [], alerts: [], module_status: {} } : []))
  render(<App />)
  await waitFor(() => expect(adminApi.restoreSession).toHaveBeenCalledTimes(1))
  await screen.findByRole('button', { name: '退出' })
  await act(async () => { channels.find(channel => channel.onmessage)?.onmessage?.({ data: { type: 'auth-changed', tabId: 'other-tab' } }) })
  await waitFor(() => expect(window.location.pathname).toBe('/screens/base/new-base'))
  expect(await screen.findByText('新只读账号')).toBeInTheDocument()
  expect(screen.queryByText('没有新增网关权限')).not.toBeInTheDocument()
 } finally { vi.unstubAllGlobals() }
})
it('密码错误和临时锁定显示各自原因，不继续用同一句泛化错误', async () => {
 window.history.replaceState(null, '', '/')
 adminApi.restoreSession.mockResolvedValue(null)
 adminApi.login.mockRejectedValueOnce(new Error('AUTH_LOGIN_TEMPORARILY_LOCKED'))
 render(<App />)
 fireEvent.click(await screen.findByRole('button', { name: '使用原有密码账号登录' }))
 fireEvent.change(screen.getByLabelText('登录名'), { target: { value: 'test-viewer' } })
 fireEvent.change(screen.getByLabelText('密码'), { target: { value: '123456' } })
 fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
 expect(await screen.findByRole('alert')).toHaveTextContent('已临时锁定')
})

it.each(['/gateway-onboarding', '/sensor-onboarding'])('已有只读会话刷新旧入口 %s 时也自动返回授权基地', async oldPath => {
 window.history.replaceState(null, '', oldPath)
 adminApi.restoreSession.mockResolvedValue({ displayName: '当前只读账号', roles: ['VIEWER'] })
 adminApi.read.mockImplementation((path: string) => Promise.resolve(path === '/screens?limit=2&offset=0'
  ? { total: 1, items: [{ station_id: 'new-base', slug: 'new-base', status: 'ACTIVE', published_revision_id: 'r' }] }
  : path.endsWith('/bootstrap') ? { screen: { station_name: '新基地' }, station: { station_id: 'new-base' }, revision: { revision_id: 'r', config: { title: '新基地', modules: [], theme: 'forest', font_size: 'normal', layout: 'standard', refresh_seconds: 30, trend_hours: 6 } } }
  : { revision_id: 'r', observations: [], alerts: [], module_status: {} }))
 render(<App />)
 await waitFor(() => expect(window.location.pathname).toBe('/screens/base/new-base'))
 expect(await screen.findByRole('link', { name: '爱买买（新标签打开）' })).toBeInTheDocument()
 expect(screen.queryByText('当前账号没有新增网关权限。')).not.toBeInTheDocument()
})
