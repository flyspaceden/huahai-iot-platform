import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { AdminSnapshot } from './types'
import App from './App'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// 分层侧栏里部分分组与三级（运维工具、高级）默认收起：要点组内页面先全部展开（组不存在时说明没有相应权限）
const openTools = () => { for (const head of [...document.querySelectorAll<HTMLElement>('.admin-nav-group-head[aria-expanded="false"], .admin-nav-sub-head[aria-expanded="false"]')]) fireEvent.click(head) }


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
    readPage: vi.fn(),
    mutate: vi.fn(),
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
async function selectPond(){await screen.findByRole('option',{name:'塘口 · 34号塘'});fireEvent.change(screen.getByLabelText('当前塘口或地块'),{target:{value:pondUnit}})}

async function signIn() {
  fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
  await waitFor(() => expect(screen.getByLabelText('账号或手机号')).toBeInTheDocument())
  fireEvent.change(screen.getByLabelText('账号或手机号'), { target: { value: 'viewer' } })
  fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
  await waitFor(() => expect(screen.getByLabelText('6 位验证代码')).toBeInTheDocument())
  fireEvent.change(screen.getByLabelText('6 位验证代码'), { target: { value: '123456' } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '验证并进入' })) })
  await screen.findByRole('heading', { name: '运营总览' })
}

describe('旧版档案按需读取', () => {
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
    adminApi.mutate.mockResolvedValue({})
    adminApi.read.mockResolvedValue({})
    adminApi.readPage.mockResolvedValue({data:[],nextCursor:null})
    adminApi.getSnapshot.mockReset()
    adminApi.getSnapshot.mockResolvedValue(snapshot('基地一'))
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.clearAllMocks()
  })

  it('旧版档案按需读取，不阻塞当前探头，读取期间不显示假空表', async () => {
    adminApi.verifyMfa.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockReset().mockResolvedValue(snapshot('基地一'))
    pondReads()
    const original = adminApi.read.getMockImplementation()!
    let resolveLegacy!: (rows: Record<string, unknown>[]) => void
    adminApi.read.mockImplementation((path: string, signal?: AbortSignal) => path.startsWith('/sensors?') ? new Promise(resolve => { resolveLegacy = resolve }) : original(path, signal))
    render(<App />); await signIn()
    openTools(); fireEvent.click(screen.getByRole('button', { name: '传感器' })); await selectPond()
    await screen.findByText('0 只当前探头')
    expect(adminApi.read.mock.calls.some(([path]) => String(path).startsWith('/sensors?'))).toBe(false)
    fireEvent.click(screen.getByRole('tab', { name: '旧版档案' }))
    expect(await screen.findByText('正在读取旧版档案…')).toBeVisible()
    await waitFor(() => expect(resolveLegacy).toBeDefined())
    await act(async () => resolveLegacy([{ sensor_id: 'legacy-id', sensor_code: 'legacy-on-demand', install_position: '旧探头', metric_code: 41206, status: 'ACTIVE', version: 1 }]))
    expect(await screen.findByText('legacy-on-demand')).toBeVisible()
    fireEvent.click(screen.getByRole('tab', { name: '旧版档案' }))
    expect(screen.getByText('legacy-on-demand')).toBeVisible()
    expect(screen.queryByText('正在读取旧版档案…')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '刷新传感器' }))
    await waitFor(() => expect(adminApi.read.mock.calls.filter(([path]) => String(path).startsWith('/sensors?'))).toHaveLength(2))
    expect(screen.getByText('正在读取旧版档案…')).toBeVisible()
    await act(async () => resolveLegacy([{ sensor_id: 'legacy-id', sensor_code: '刷新后的旧探头', version: 2 }]))
    expect(await screen.findByText('刷新后的旧探头')).toBeVisible()
    const call = adminApi.read.mock.calls.find(([path]) => String(path).startsWith('/sensors?'))!
    expect(String(call[0])).toContain('unit_id='+pondUnit)
  })

  it('离开旧版档案取消读取，失败可原地重试且返回当前页不预读', async () => {
    adminApi.verifyMfa.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockReset().mockResolvedValue(snapshot('基地一'))
    pondReads()
    const original = adminApi.read.getMockImplementation()!
    const pending: { resolve: (rows: Record<string, unknown>[]) => void; reject: (error: Error) => void; signal?: AbortSignal }[] = []
    adminApi.read.mockImplementation((path: string, signal?: AbortSignal) => path.startsWith('/sensors?') ? new Promise((resolve,reject) => pending.push({ resolve, reject, signal })) : original(path, signal))
    render(<App />); await signIn()
    openTools(); fireEvent.click(screen.getByRole('button', { name: '传感器' })); await selectPond()
    await screen.findByText('0 只当前探头')
    fireEvent.click(screen.getByRole('tab', { name: '旧版档案' }))
    await waitFor(() => expect(pending).toHaveLength(1))
    fireEvent.click(screen.getByRole('tab', { name: '当前探头' }))
    expect(pending[0].signal?.aborted).toBe(true)
    await act(async () => pending[0].resolve([{ sensor_id: 'old', sensor_code: 'stale-legacy', version: 1 }]))
    expect(screen.queryByText('stale-legacy')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: '旧版档案' }))
    await waitFor(() => expect(pending).toHaveLength(2))
    await act(async () => pending[1].reject(new Error('NETWORK')))
    expect(await screen.findByText('旧版档案读取失败，请重试')).toBeVisible()
    fireEvent.click(screen.getByRole('tab', { name: '旧版档案' }))
    expect(screen.getByText('旧版档案读取失败，请重试')).toBeVisible()
    expect(pending).toHaveLength(2)
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    await waitFor(() => expect(pending).toHaveLength(3))
    expect(screen.getByText('正在读取旧版档案…')).toBeVisible()
    await act(async () => pending[2].resolve([{ sensor_id: 'new', sensor_code: 'fresh-legacy', version: 2 }]))
    expect(await screen.findByText('fresh-legacy')).toBeVisible()
    openTools(); fireEvent.click(screen.getByRole('button', { name: '系统健康' }))
    await screen.findByRole('heading', { name: '系统健康' })
    openTools(); fireEvent.click(screen.getByRole('button', { name: '传感器' }))
    await screen.findByRole('tab', { name: '当前探头' })
    expect(pending).toHaveLength(3)
    expect(screen.getByRole('tab', { name: '当前探头' })).toHaveAttribute('aria-selected', 'true')
  })

  it('盒子目录稍后返回时保留已选择的旧版档案', async () => {
    adminApi.verifyMfa.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockReset().mockResolvedValue(snapshot('基地一'))
    pondReads()
    const original = adminApi.read.getMockImplementation()!
    let gateways!: (value: unknown) => void, legacy!: (value: Record<string,unknown>[]) => void
    adminApi.read.mockImplementation((path: string, signal?: AbortSignal) => path.startsWith('/ponds/') ? new Promise(resolve=>{gateways=resolve}) : path.startsWith('/sensors?') ? new Promise(resolve=>{legacy=resolve}) : original(path,signal))
    render(<App />);await signIn()
    openTools();fireEvent.click(screen.getByRole('button',{name:'传感器'}));await selectPond()
    fireEvent.click(await screen.findByRole('tab',{name:'旧版档案'}))
    await waitFor(()=>expect(legacy).toBeDefined())
    await act(async()=>gateways({items:[{gateway_id:'40000000-0000-4000-8000-000000000001',unit_id:pondUnit,gateway_code:'旧网关',auth_status:'ACTIVE',assignment_basis:'REGISTERED_PLAN',control_eligible:false}],unit_id:pondUnit,has_more:false,read_only:true,operation:'sensor.read',minimal_relation:true}))
    expect(screen.getByRole('tab',{name:'旧版档案'})).toHaveAttribute('aria-selected','true')
    expect(screen.getByText('正在读取旧版档案…')).toBeVisible()
    await act(async()=>legacy([{sensor_id:'legacy',sensor_code:'目录稍后返回',version:1}]))
    expect(await screen.findByText('目录稍后返回')).toBeVisible()
    expect(screen.getByRole('tab',{name:'旧版档案'})).toHaveAttribute('aria-selected','true')
  })

  it('更换塘口取消旧档案读取，旧响应不会进入新塘', async () => {
    adminApi.verifyMfa.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockReset().mockResolvedValue(snapshot('基地一'))
    pondReads()
    const other = '30000000-0000-4000-8000-000000000002'
    const original = adminApi.read.getMockImplementation()!
    const pending: { path: string; resolve: (rows: Record<string, unknown>[]) => void; signal?: AbortSignal }[] = []
    adminApi.read.mockImplementation((path: string, signal?: AbortSignal) => {
      if(path.startsWith('/sensors?'))return new Promise(resolve => pending.push({path,resolve,signal}))
      if(path.startsWith('/ponds?'))return Promise.resolve({station_id:'10000000-0000-4000-8000-000000000001',items:[pondUnit,other].map((id,i)=>({unit_id:id,station_id:'10000000-0000-4000-8000-000000000001',organization_id:'20000000-0000-4000-8000-000000000001',code:String(34+i),name:String(34+i)+'号塘',status:'ACTIVE'})),read_only:true,has_more:false})
      if(path.startsWith('/ponds/'))return Promise.resolve({items:[],unit_id:path.split('/')[2],has_more:false,read_only:true,operation:'sensor.read',minimal_relation:true})
      return original(path,signal)
    })
    render(<App />);await signIn()
    openTools();fireEvent.click(screen.getByRole('button',{name:'传感器'}));await selectPond()
    await screen.findByText('0 只当前探头')
    fireEvent.click(screen.getByRole('tab',{name:'旧版档案'}))
    await waitFor(()=>expect(pending).toHaveLength(1))
    fireEvent.change(screen.getByLabelText('当前塘口或地块'),{target:{value:other}})
    expect(pending[0].signal?.aborted).toBe(true)
    await act(async()=>pending[0].resolve([{sensor_id:'old-pond',sensor_code:'原塘旧档案',version:1}]))
    await screen.findByText('0 只当前探头')
    expect(screen.queryByText('原塘旧档案')).not.toBeInTheDocument()
    expect(pending).toHaveLength(1)
    fireEvent.click(screen.getByRole('tab',{name:'旧版档案'}))
    await waitFor(()=>expect(pending).toHaveLength(2))
    expect(pending[1].path).toContain('unit_id='+other)
    await act(async()=>pending[1].resolve([{sensor_id:'new-pond',sensor_code:'新塘旧档案',version:1}]))
    expect(await screen.findByText('新塘旧档案')).toBeVisible()
    expect(screen.queryByText('原塘旧档案')).not.toBeInTheDocument()
  })
})
