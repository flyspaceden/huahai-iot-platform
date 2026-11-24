import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { AdminSnapshot, AuthenticatedUser } from './types'
import * as http from './api/http'
import App from './App'
import {FarmClient} from './api/farm'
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
const createOnlyUser: AuthenticatedUser = {
  userId: 'create-only-user', displayName: '仅新增盒子账号', roles: ['VIEWER'],
  functionAccess: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'gateway:create'],
    route_permissions: [{ path: '/api/iot/admin/v1/gateway-onboardings', method: 'POST', permission_code: 'gateway:create', surface: 'BACKEND' }] },
}
function pondReads(sensors:Record<string,unknown>[]=[],latest:Record<string,unknown>[]=[]){adminApi.read.mockImplementation((path:string)=>Promise.resolve(path.startsWith('/ponds?')?{station_id:'10000000-0000-4000-8000-000000000001',items:[{unit_id:pondUnit,station_id:'10000000-0000-4000-8000-000000000001',organization_id:'20000000-0000-4000-8000-000000000001',code:'34',name:'34号塘',status:'ACTIVE'}],read_only:true,has_more:false}:path.startsWith('/ponds/')?{items:[],unit_id:pondUnit,has_more:false,read_only:true,operation:'sensor.read',minimal_relation:true}:path.startsWith('/sensors?')?sensors:path.startsWith('/telemetry/latest?')?latest:path.startsWith('/sensor-model-templates')?{published:[]}:[]))}
async function selectPond(){await screen.findByRole('option',{name:'34号塘'});fireEvent.change(screen.getByLabelText('当前塘口'),{target:{value:pondUnit}})}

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

  it.each(['activate', 'revoke'] as const)('塘级网关%s应用使用冻结code和当前版本，正文严格保持原审批绑定', async action => {
    const gatewayId = '40000000-0000-4000-8000-000000000001'
    const data = snapshot('网关版本基地')
    data.approvals = [{ id: 'approved-gateway-request', stationCode: 'S-1', type: '网关申请', target: 'DISPLAY-GATEWAY-CODE', applicant: '审批申请人', submittedAt: '', policy: '', status: '已批准', rawStatus: 'APPROVED', action: 'gateway.' + action, objectId: 'DISPLAY-GATEWAY-CODE', payloadHash: 'a'.repeat(64), source: 'ADMIN_MANAGED' }]
    data.moduleAvailability.approvals = true
    window.history.replaceState(null, '', '/?workspace=gateways&station_id=' + data.stations[0].id + '&unit_id=' + pondUnit)
    adminApi.restoreSession.mockResolvedValue({ displayName: '网关管理员', roles: ['ORG_ADMIN'] })
    adminApi.getSnapshot.mockResolvedValue(data)
    adminApi.read.mockImplementation((path: string) => Promise.resolve(path.startsWith('/ponds?')
      ? { station_id: data.stations[0].id, items: [{ unit_id: pondUnit, station_id: data.stations[0].id, organization_id: data.stations[0].organizationId, name: '版本塘', code: '1', status: 'ACTIVE' }], has_more: false, read_only: true }
      : path.startsWith('/ponds/') ? { operation: 'gateway.read', minimal_relation: false, unit_id: pondUnit, items: [{ gateway_id: gatewayId, unit_id: pondUnit, gateway_code: 'DISPLAY-GATEWAY-CODE', display_name: '已读版本网关', auth_status: 'ACTIVE', assignment_basis: 'REGISTERED_PLAN', assignment_state: 'HAS_DATA', control_eligible: false, version: 37 }], has_more: false, read_only: true } : []))
    await act(async () => { render(<App />) })
    fireEvent.click(await screen.findByRole('button', { name: '状态与高级维护' }))
    const dialog = within(await screen.findByRole('dialog', { name: '状态与高级维护' }))
    const title = action === 'activate' ? '应用网关激活申请' : '应用网关撤销申请'
    const summary = await dialog.findByText(title, { selector: 'summary' })
    fireEvent.click(summary)
    const panel = within(summary.closest('details')!)
    fireEvent.click(panel.getByRole('checkbox'))
    fireEvent.click(panel.getByRole('button', { name: '提交申请' }))
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledTimes(1))
    expect(adminApi.mutate).toHaveBeenCalledWith('/gateways/DISPLAY-GATEWAY-CODE/' + action + '?unit_id=' + pondUnit, 'POST', { change_request_id: 'approved-gateway-request', payload_hash: 'a'.repeat(64) }, expect.objectContaining({ version: 37, idempotencyKey: expect.any(String) }))
  })

  it.each(['missing-version', 'invalid-version', 'missing-approval', 'other-object', 'bad-hash', 'not-approved', 'uuid-not-code'] as const)('网关%s不开放激活撤销应用，也不猜版本或审批绑定', async missing => {
    const data = snapshot('网关版本基地'), gatewayId = '40000000-0000-4000-8000-000000000001'
    data.moduleAvailability.approvals = true
    if (missing !== 'missing-approval') data.approvals = ['activate', 'revoke'].map(action => ({ id: 'request-' + action, stationCode: 'S-1', type: '网关申请', target: 'DISPLAY-GATEWAY-CODE', applicant: '申请人', submittedAt: '', policy: '', status: '已批准', rawStatus: missing === 'not-approved' ? 'REJECTED' : 'APPROVED', action: 'gateway.' + action, objectId: missing === 'other-object' ? 'ANOTHER-GATEWAY-CODE' : missing === 'uuid-not-code' ? gatewayId : 'DISPLAY-GATEWAY-CODE', payloadHash: 'a'.repeat(missing === 'bad-hash' ? 63 : 64), source: 'ADMIN_MANAGED' }))
    window.history.replaceState(null, '', '/?workspace=gateways&station_id=' + data.stations[0].id + '&unit_id=' + pondUnit)
    adminApi.restoreSession.mockResolvedValue({ displayName: '网关管理员', roles: ['ORG_ADMIN'] })
    adminApi.getSnapshot.mockResolvedValue(data)
    adminApi.read.mockImplementation((path: string) => Promise.resolve(path.startsWith('/ponds?')
      ? { station_id: data.stations[0].id, items: [{ unit_id: pondUnit, station_id: data.stations[0].id, organization_id: data.stations[0].organizationId, name: '版本塘', code: '1', status: 'ACTIVE' }], has_more: false, read_only: true }
      : path.startsWith('/ponds/') ? { operation: 'gateway.read', minimal_relation: false, unit_id: pondUnit, items: [{ gateway_id: gatewayId, unit_id: pondUnit, gateway_code: 'DISPLAY-GATEWAY-CODE', display_name: '已读版本网关', auth_status: 'ACTIVE', assignment_basis: 'REGISTERED_PLAN', assignment_state: 'HAS_DATA', control_eligible: false, ...(missing === 'missing-version' ? {} : { version: missing === 'invalid-version' ? 0 : 37 }) }], has_more: false, read_only: true } : []))
    await act(async () => { render(<App />) })
    fireEvent.click(await screen.findByRole('button', { name: '状态与高级维护' }))
    const dialog = within(await screen.findByRole('dialog', { name: '状态与高级维护' }))
    expect(dialog.queryByRole('button', { name: /应用网关(激活|撤销)申请/ })).not.toBeInTheDocument()
    expect(dialog.getAllByText(['missing-version', 'invalid-version'].includes(missing) ? '对象版本不可用' : /尚未取得完整的审批绑定信息/).length).toBeGreaterThan(0)
    expect(adminApi.mutate).not.toHaveBeenCalled()
  })

  it.each([[403, 'SCOPE_FORBIDDEN'], [404, 'RESOURCE_NOT_FOUND'], [0, 'FUNCTION_PERMISSION_FORBIDDEN']] as const)('基础范围拒绝%s/%s清除私域行和已打开详情，保登录和明确重读入口', async (status, code) => {
    window.history.replaceState(null, '', '/?workspace=organizations')
    const before = snapshot('旧范围基地')
    before.organizations = [{ id: 'private-org', name: '权限前私域公司', status: 'ACTIVE', source: 'ADMIN_MANAGED', version: 1 }]
    adminApi.restoreSession.mockResolvedValue({ displayName: '当前账号', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockResolvedValue(before)
    await act(async () => { render(<App />) })
    fireEvent.click(await screen.findByRole('button', { name: /权限前私域公司/ }))
    expect(screen.getByRole('dialog')).toBeVisible()
    adminApi.getSnapshot.mockRejectedValueOnce(new http.AdminRequestError(code, undefined, undefined, status))
    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve() })
    await screen.findByRole('heading', { name: '管理数据暂不可用' })
    expect(screen.queryByRole('button', { name: /权限前私域公司/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('当前公司或基地访问范围已变化')
    expect(screen.getByText('当前账号')).toBeVisible()
    expect(adminApi.clearLocalSession).not.toHaveBeenCalled()
    expect(adminApi.logout).not.toHaveBeenCalled()
    adminApi.getSnapshot.mockResolvedValue({ ...before, organizations: [{ ...before.organizations[0], id: 'permitted-org', name: '重新授权公司' }] })
    fireEvent.click(screen.getByRole('button', { name: '重新加载数据' }))
    await screen.findByRole('button', { name: /重新授权公司/ })
    expect(screen.queryByText('权限前私域公司')).not.toBeInTheDocument()
    expect(adminApi.restoreSession).toHaveBeenCalledTimes(1)
  })

  it('基础集合500仍保留旧公司行和详情，并提示刷新失败', async () => {
    window.history.replaceState(null, '', '/?workspace=organizations')
    const before = snapshot('基地一')
    before.organizations = [{ id: 'retained-org', name: '网络失败保留公司', status: 'ACTIVE', source: 'ADMIN_MANAGED', version: 1 }]
    adminApi.restoreSession.mockResolvedValue({ displayName: '当前账号', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockResolvedValue(before)
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: /网络失败保留公司/ }))
    adminApi.getSnapshot.mockRejectedValueOnce(new http.AdminRequestError('ADMIN_HTTP_500', undefined, undefined, 500))
    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve() })
    expect(await screen.findByText(/数据刷新失败，当前仍保留上一次数据/)).toBeVisible()
    expect(screen.getByRole('button', { name: /网络失败保留公司/ })).toBeVisible()
    expect(screen.getByRole('dialog')).toBeVisible()
    expect(adminApi.clearLocalSession).not.toHaveBeenCalled()
  })

  it.each(['success', 'denied'] as const)('换账号后旧范围刷新迟到%s不能恢复旧私域或清空新用户', async outcome => {
    window.history.replaceState(null, '', '/?workspace=organizations')
    const old = snapshot('旧范围基地'), fresh = snapshot('新范围基地')
    old.organizations = [{ id: 'old-private', name: '旧用户私域公司', status: 'ACTIVE', source: 'ADMIN_MANAGED', version: 1 }]
    fresh.organizations = [{ ...old.organizations[0], id: 'new-private', name: '新用户授权公司' }]
    let resolveOld!: (value: AdminSnapshot) => void, rejectOld!: (error: Error) => void
    adminApi.restoreSession.mockResolvedValue({ displayName: '旧用户', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockResolvedValueOnce(old).mockImplementationOnce(() => new Promise<AdminSnapshot>((resolve, reject) => { resolveOld = resolve; rejectOld = reject })).mockResolvedValue(fresh)
    adminApi.login.mockResolvedValue({ mfaRequired: false, user: { displayName: '新用户', roles: ['ORG_ADMIN'] } })
    render(<App />)
    await screen.findByRole('button', { name: /旧用户私域公司/ })
    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve() })
    act(() => window.dispatchEvent(new Event('huahai-admin-session-ended')))
    fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
    fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
    await screen.findByRole('button', { name: /新用户授权公司/ })
    await act(async () => { if (outcome === 'success') resolveOld(old); else rejectOld(new http.AdminRequestError('SCOPE_FORBIDDEN', undefined, undefined, 403)) })
    expect(screen.getByRole('button', { name: /新用户授权公司/ })).toBeVisible()
    expect(screen.queryByText('旧用户私域公司')).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: '管理数据暂不可用' })).not.toBeInTheDocument()
    expect(adminApi.clearLocalSession).toHaveBeenCalledTimes(1)
  })

  it('检测档案切到公司同步URL，重载和重新登录保留当前页及基地塘口', async () => {
    const query = 'station_id=10000000-0000-4000-8000-000000000001&unit_id=' + pondUnit
    window.history.replaceState(null, '', '/?workspace=inspections&' + query + '#detail')
    const user = { displayName: '导航验收账号', roles: ['PLATFORM_SUPER_ADMIN'] }
    adminApi.restoreSession.mockResolvedValue(user)
    adminApi.login.mockResolvedValue({ mfaRequired: false, user })
    const view = render(<App />)
    await screen.findByRole('heading', { name: '检测档案' })
    openTools(); fireEvent.click(screen.getByRole('button', { name: '公司管理' }))
    await screen.findByRole('heading', { name: '公司管理' })
    expect(new URLSearchParams(window.location.search).get('workspace')).toBe('organizations')
    expect(new URLSearchParams(window.location.search).get('station_id')).toBe('10000000-0000-4000-8000-000000000001')
    expect(new URLSearchParams(window.location.search).get('unit_id')).toBe(pondUnit)
    expect(window.location.hash).toBe('#detail')
    const companyUrl = window.location.href
    view.unmount()
    render(<App />)
    await screen.findByRole('heading', { name: '公司管理' })
    act(() => window.dispatchEvent(new Event('huahai-admin-session-ended')))
    fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
    fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
    await screen.findByRole('heading', { name: '公司管理' })
    expect(window.location.href).toBe(companyUrl)
  })

  it('浏览器后退和前进按URL重读当前页，不留在旧公司页面', async () => {
    window.history.replaceState(null, '', '/?workspace=inspections&unit_id=' + pondUnit)
    adminApi.restoreSession.mockResolvedValue({ displayName: '导航账号', roles: ['PLATFORM_SUPER_ADMIN'] })
    render(<App />)
    await screen.findByRole('heading', { name: '检测档案' })
    openTools(); fireEvent.click(screen.getByRole('button', { name: '公司管理' }))
    await screen.findByRole('heading', { name: '公司管理' })
    act(() => window.history.back())
    await screen.findByRole('heading', { name: '检测档案' })
    expect(new URLSearchParams(window.location.search).get('workspace')).toBe('inspections')
    expect(new URLSearchParams(window.location.search).get('unit_id')).toBe(pondUnit)
    act(() => window.history.forward())
    await screen.findByRole('heading', { name: '公司管理' })
    expect(new URLSearchParams(window.location.search).get('workspace')).toBe('organizations')
  })

  async function openCompanyFromPage() {
    const data=snapshot('既有基地');let created=false
    adminApi.verifyMfa.mockResolvedValue({userId:'actor',displayName:'平台管理员',roles:['PLATFORM_SUPER_ADMIN']})
    adminApi.getSnapshot.mockImplementation(async()=>({...data,organizations:created?[{id:'new-company',name:'海丰水产',status:'ACTIVE',version:1,source:'ADMIN_MANAGED'}]:[]}))
    adminApi.read.mockImplementation(async(path:string)=>path.startsWith('/organizations?')?{items:created?[{organization_id:'new-company',name:'海丰水产',status:'ACTIVE',version:1,management_summary:{permission_owners:[{user_id:'boss',display_name:'张建国'}],active_member_count:1,station_count:0,public_join_enabled:false}}]:[],has_more:false,next_cursor:null}:{})
    adminApi.mutate.mockImplementation(async(path:string)=>{if(path==='/organizations/open'){created=true;return{organization_id:'new-company',name:'海丰水产',status:'ACTIVE',version:1,super_admin:{user_id:'boss',display_name:'张建国',phone_masked:'+86138****0000',reused:false}}}throw new Error('Unexpected write')})
    render(<App/>);await signIn();openTools();fireEvent.click(screen.getByRole('button',{name:'公司管理'}))
    fireEvent.click(await screen.findByRole('button',{name:'开通公司'}))
    const drawer=within(screen.getByRole('dialog',{name:'开通公司'}))
    fireEvent.change(drawer.getByLabelText('公司名称'),{target:{value:'海丰水产'}})
    fireEvent.change(drawer.getByLabelText('超级管理员姓名'),{target:{value:'张建国'}})
    fireEvent.change(drawer.getByLabelText('超级管理员手机号'),{target:{value:'13800000000'}})
    await act(async()=>{fireEvent.click(drawer.getByRole('button',{name:'开通'}))})
    expect(await drawer.findByText('海丰水产 已开通')).toBeVisible()
    return drawer
  }
  it('开通公司：一次提交公司与超级管理员，完成卡片无“启用公司”引导，名单立即出现新公司并高亮',async()=>{
    const drawer=await openCompanyFromPage()
    expect(adminApi.mutate).toHaveBeenCalledTimes(1)
    expect(adminApi.mutate).toHaveBeenCalledWith('/organizations/open','POST',{name:'海丰水产',super_admin_name:'张建国',super_admin_phone:'13800000000'},{idempotencyKey:expect.any(String)})
    expect(drawer.getByText('张建国')).toBeVisible();expect(drawer.getByText('138****0000')).toBeVisible()
    expect(screen.queryByRole('button',{name:'启用公司'})).not.toBeInTheDocument()
    expect(screen.queryByRole('button',{name:'新建公司'})).not.toBeInTheDocument()
    // 名单不加筛选：查找框保持空白，靠高亮找到新公司
    expect(screen.getByLabelText('查找公司')).toHaveValue('')
    expect(adminApi.read.mock.calls.some(call=>/[?&]q=/.test(String(call[0])))).toBe(false)
    fireEvent.click(drawer.getByRole('button',{name:'继续开通下一家'}))
    fireEvent.click(drawer.getByRole('button',{name:'关闭'}))
    const link=await screen.findByRole('button',{name:'海丰水产'})
    expect(link).toHaveAttribute('data-fresh','true')
    expect(within(link.closest('tr')!).getByText('张建国')).toBeVisible()
  })
  it('完成卡片“进入这家公司”打开公司详情，可直达本公司基地',async()=>{
    const drawer=await openCompanyFromPage()
    fireEvent.click(drawer.getByRole('button',{name:'进入这家公司'}))
    const detail=within(await screen.findByRole('dialog',{name:'海丰水产'}))
    fireEvent.click(detail.getByRole('button',{name:'管理基地'}))
    await screen.findByRole('heading',{name:'基地'})
    expect(new URLSearchParams(window.location.search).get('company_id')).toBe('new-company')
    expect(adminApi.mutate).toHaveBeenCalledTimes(1)
  })

  it('基地塘口入口直达同公司同基地的原结构页，不另选公司也不自动写业务',async()=>{
    const data=snapshot('甲基地');data.organizations=[{id:'org-a',name:'甲公司',status:'ACTIVE',version:1,source:'ADMIN_MANAGED'},{id:'org-b',name:'乙公司',status:'ACTIVE',version:1,source:'ADMIN_MANAGED'}];data.stations=[{...data.stations[0],id:'base-a',code:'BASE-A',name:'甲基地',organizationId:'org-a'},{...data.stations[0],id:'base-b',code:'BASE-B',name:'乙基地',organizationId:'org-b'}];adminApi.getSnapshot.mockResolvedValue(data);adminApi.verifyMfa.mockResolvedValue({userId:'actor',displayName:'平台管理员',roles:['PLATFORM_SUPER_ADMIN']});const farm=vi.spyOn(FarmClient.prototype,'request').mockImplementation(async(path:string)=>path.startsWith('/me/companies?')?{items:[{organization_id:'org-b',name:'乙公司'}],has_more:false,next_cursor:null}:path.endsWith('/bootstrap')?{organization:{organization_id:'org-b',name:'乙公司'},member:{user_id:'business-actor',role_code:'FARMER',permissions:['structure.unit.read','structure.group.read','structure.station.read']},stations:[{station_id:'base-b',name:'乙基地'}],groups:[],units:[],species:[],warehouses:[],feed_products:[],feed_lots:[],capabilities:{},business_timezones:{}}:path.endsWith('/pond-maps/options')?{stations:[{station_id:'base-b',name:'乙基地'}],groups:[]}:{items:[],has_more:false,next_cursor:null})
    render(<App/>);await signIn();fireEvent.click(screen.getByRole('button',{name:'基地'}));await screen.findByRole('heading',{name:'基地'});fireEvent.change(screen.getByLabelText('查看范围'),{target:{value:'all'}});const row=within(screen.getByText('乙基地',{selector:'td'}).closest('tr')!);const link=row.getByRole('link',{name:'塘口/地块'});expect(link).toHaveAttribute('href','/?workspace=farm&company_id=org-b&station_id=base-b&farm-section=structure');fireEvent.click(link);await screen.findByRole('region',{name:'塘档案管理'},{timeout:5000});expect(screen.getByLabelText('当前公司')).toHaveValue('org-b');expect(new URLSearchParams(window.location.search).get('station_id')).toBe('base-b');expect(screen.getByLabelText('生产管理功能')).toHaveValue('structure');expect(farm.mock.calls.some(call=>call[0]==='/organizations/org-b/bootstrap')).toBe(true);expect(farm.mock.calls.some(call=>call[0].includes('/organizations/org-a/'))).toBe(false);expect(adminApi.mutate).not.toHaveBeenCalled();farm.mockRestore()
  })

  it('公司详情聚焦概况并直达本公司基地；权限变化立即收回旧抽屉',async()=>{
    const data=snapshot('公司基地');data.organizations=[{id:'org-a',name:'公司甲',status:'ACTIVE',version:1,source:'ADMIN_MANAGED'}];data.stations[0].organizationId='org-a';data.stations[0].organization='公司甲'
    adminApi.getSnapshot.mockResolvedValue(data);adminApi.verifyMfa.mockResolvedValue({userId:'actor',displayName:'平台管理员',roles:['PLATFORM_SUPER_ADMIN']});adminApi.read.mockResolvedValue({items:[{organization_id:'org-a',name:'公司甲',status:'ACTIVE',version:1,management_summary:{permission_owners:[{user_id:'owner',display_name:'负责人甲'}],active_member_count:2,station_count:1,public_join_enabled:true}}],has_more:false,next_cursor:null})
    render(<App/>);await signIn();openTools(); fireEvent.click(screen.getByRole('button',{name:'公司管理'}));await screen.findByText('负责人甲');fireEvent.click(screen.getByRole('button',{name:'公司甲'}));let drawer=within(screen.getByRole('dialog'));expect(drawer.getByText('负责人甲')).toBeVisible();expect(drawer.getByText('资料来源')).toBeVisible();expect(drawer.queryByText(/编号/)).toBeNull();act(()=>window.dispatchEvent(new Event('huahai-permissions-changed')));expect(screen.queryByRole('dialog')).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'公司甲'}));drawer=within(screen.getByRole('dialog'));fireEvent.click(drawer.getByRole('button',{name:'管理基地'}));await screen.findByRole('heading',{name:'基地'});expect(new URLSearchParams(window.location.search).get('company_id')).toBe('org-a');expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('同页保存刷新不增加导航记录或改动基地塘口参数', async () => {
    window.history.replaceState(null, '', '/?workspace=organizations&station_id=base-context&unit_id=pond-context')
    const before = snapshot('基地一')
    before.organizations = [{ id: 'nav-company', name: '导航保存公司', status: 'INACTIVE', source: 'ADMIN_MANAGED', version: 1 }]
    adminApi.restoreSession.mockResolvedValue({ displayName: '导航账号', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockResolvedValue(before)
    adminApi.mutate.mockImplementation(async () => {
      adminApi.getSnapshot.mockResolvedValue({ ...before, organizations: [{ ...before.organizations[0], status: 'ACTIVE', version: 2 }] })
      return { status: 'ACTIVE', version: 2 }
    })
    render(<App />)
    fireEvent.click(await screen.findByText('更多')); fireEvent.click(await screen.findByText('启用公司'))
    const url = window.location.href, length = window.history.length
    fireEvent.click(screen.getByRole('button', { name: '启用' }))
    await screen.findByText('停用公司')
    expect(window.location.href).toBe(url)
    expect(window.history.length).toBe(length)
    expect(adminApi.mutate).toHaveBeenCalledTimes(1)
  })

  it('后退到新账号无权的旧栏目时降级且丢弃旧账号基地塘口上下文', async () => {
    const options = vi.spyOn(http, 'readOnboardingStations').mockResolvedValue([])
    adminApi.restoreSession.mockResolvedValue(createOnlyUser)
    try {
      render(<App />)
      await screen.findByRole('heading', { name: '加盒子' })
      window.history.replaceState(null, '', '/?workspace=inspections&station_id=old-user-base&unit_id=old-user-pond')
      act(() => window.dispatchEvent(new PopStateEvent('popstate')))
      await waitFor(() => expect(window.location.pathname + window.location.search).toBe('/gateway-onboarding'))
      await screen.findByRole('heading', { name: '加盒子' })
      expect(adminApi.getSnapshot).not.toHaveBeenCalled()
      expect(screen.queryByText('旧用户公司')).not.toBeInTheDocument()
    } finally { options.mockRestore() }
  })

  it.each([true, false])('仅新增账号登录保留有权深链；无链接时默认进入可用接入入口：%s', async deepLink => {
    const path = deepLink ? '/gateway-onboarding?station_id=base-deep&unit_id=pond-deep' : '/'
    window.history.replaceState(null, '', path)
    const options = vi.spyOn(http, 'readOnboardingStations').mockResolvedValue([])
    adminApi.login.mockResolvedValue({ mfaRequired: false, user: createOnlyUser })
    try {
      render(<App />)
      fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
      fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
      await screen.findByRole('heading', { name: '加盒子' })
      expect(window.location.pathname + window.location.search).toBe(deepLink ? path : '/gateway-onboarding')
      expect(adminApi.getSnapshot).not.toHaveBeenCalled()
      expect(createOnlyUser.roles).toEqual(['VIEWER'])
    } finally { options.mockRestore() }
  })

  it('仅新增账号不能保留无权探头目标，也不继承其旧基地塘口参数', async () => {
    window.history.replaceState(null, '', '/sensor-onboarding?station_id=old-base&unit_id=old-pond')
    const options = vi.spyOn(http, 'readOnboardingStations').mockResolvedValue([])
    adminApi.login.mockResolvedValue({ mfaRequired: false, user: createOnlyUser })
    try {
      render(<App />)
      fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
      fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
      await screen.findByRole('heading', { name: '加盒子' })
      expect(window.location.pathname + window.location.search).toBe('/gateway-onboarding')
      expect(options).toHaveBeenCalledWith(createOnlyUser.functionAccess, 'gateway:create')
      expect(adminApi.getSnapshot).not.toHaveBeenCalled()
    } finally { options.mockRestore() }
  })

  it('有新增探头权限的登录保留探头深链与塘口参数', async () => {
    const path = '/sensor-onboarding?station_id=base-deep&unit_id=pond-deep'
    window.history.replaceState(null, '', path)
    const options = vi.spyOn(http, 'readOnboardingStations').mockResolvedValue([])
    adminApi.login.mockResolvedValue({ mfaRequired: false, user: { ...createOnlyUser, displayName: '仅新增探头账号', functionAccess: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'sensor:create'], route_permissions: [{ path: '/api/iot/admin/v1/sensors', method: 'POST', permission_code: 'sensor:create', surface: 'BACKEND' }] } } })
    try {
      render(<App />)
      fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
      fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
      await screen.findByText('探头所属基地')
      expect(window.location.pathname + window.location.search).toBe(path)
      expect(adminApi.getSnapshot).not.toHaveBeenCalled()
      expect(options).toHaveBeenCalledWith(expect.objectContaining({ effective_permissions: ['surface.backend.access', 'sensor:create'] }), 'sensor:create')
    } finally { options.mockRestore() }
  })

  it('已在“加探头”时再点菜单里的“加探头”：重新进入引导（有上次的进度时会先问），不是原地不动', async () => {
    window.history.replaceState(null, '', '/?workspace=add-probe')
    const options = vi.spyOn(http, 'readOnboardingStations').mockResolvedValue([])
    adminApi.restoreSession.mockResolvedValue({ ...createOnlyUser, displayName: '加探头账号', functionAccess: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'sensor:create'], route_permissions: [{ path: '/api/iot/admin/v1/sensors', method: 'POST', permission_code: 'sensor:create', surface: 'BACKEND' }] } })
    try {
      render(<App />)
      expect(await screen.findByText('没有可以加探头的基地')).toBeInTheDocument()
      await waitFor(() => expect(options).toHaveBeenCalledTimes(1))
      fireEvent.click(within(screen.getByRole('navigation')).getByRole('button', { name: '加探头' }))
      await waitFor(() => expect(options).toHaveBeenCalledTimes(2))
      expect(await screen.findByText('没有可以加探头的基地')).toBeInTheDocument()
    } finally { options.mockRestore() }
  })

  it('从“查看为什么没数据”（地址栏带盒子与探头）再点菜单“加探头”：去掉这些参数，按菜单进入，不再发一次试读', async () => {
    window.history.replaceState(null, '', '/?workspace=add-probe&station_id=st-1&unit_id=u-1&gateway_id=g-1&check=1&sensor_bus=rs485-1&sensor_address=2')
    const options = vi.spyOn(http, 'readOnboardingStations').mockResolvedValue([])
    adminApi.restoreSession.mockResolvedValue({ ...createOnlyUser, displayName: '加探头账号', functionAccess: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'sensor:create'], route_permissions: [{ path: '/api/iot/admin/v1/sensors', method: 'POST', permission_code: 'sensor:create', surface: 'BACKEND' }] } })
    try {
      render(<App />)
      await waitFor(() => expect(options).toHaveBeenCalled())
      fireEvent.click(within(await screen.findByRole('navigation')).getByRole('button', { name: '加探头' }))
      await waitFor(() => expect(options.mock.calls.length).toBeGreaterThanOrEqual(2))
      const q = new URLSearchParams(window.location.search)
      expect(['gateway_id', 'check', 'sensor_bus', 'sensor_address'].filter(key => q.has(key))).toEqual([])
      expect(q.get('workspace')).toBe('add-probe')
      expect(adminApi.mutate).not.toHaveBeenCalled()
      expect(await screen.findByText('没有可以加探头的基地')).toBeInTheDocument()
    } finally { options.mockRestore() }
  })

  it('有权大屏登录保留原基地深链，仍由bootstrap正常读取', async () => {
    const path = '/screens/base/linked-base?unit_id=linked-pond'
    window.history.replaceState(null, '', path)
    adminApi.login.mockResolvedValue({ mfaRequired: false, user: { displayName: '大屏深链账号', roles: ['VIEWER'] } })
    adminApi.read.mockImplementation((url: string) => Promise.resolve(url.endsWith('/bootstrap')
      ? { screen: { station_name: '深链基地' }, station: { station_id: 'linked-base' }, revision: { revision_id: 'r', config: { title: '深链基地', modules: [], refresh_seconds: 30, trend_hours: 6 } } }
      : { revision_id: 'r', observations: [], alerts: [], module_status: {} }))
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
    fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
    await screen.findByRole('link', { name: '爱买买（新标签打开）' })
    expect(window.location.pathname + window.location.search).toBe(path)
    expect(adminApi.read).toHaveBeenCalledWith('/screens/linked-base/bootstrap', expect.any(AbortSignal))
    expect(adminApi.getSnapshot).not.toHaveBeenCalled()
  })

  it('农事登录保留原章节和公司上下文，不触发全局快照', async () => {
    const path = '/?workspace=farm&farm-section=reports&company_id=linked-company'
    window.history.replaceState(null, '', path)
    const farmRead = vi.spyOn(http, 'requestFarm').mockResolvedValue({})
    adminApi.login.mockResolvedValue({ mfaRequired: false, user: { displayName: '农事深链账号', roles: ['ORG_ADMIN'] } })
    try {
      render(<App />)
      fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
      fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
      // 首次转换懒加载模块；本例验证路由与公司上下文，不测转换耗时。
      await screen.findByRole('heading', { name: '报告中心' }, { timeout: 5000 })
      expect(window.location.pathname + window.location.search).toBe(path)
      expect(adminApi.getSnapshot).not.toHaveBeenCalled()
    } finally { farmRead.mockRestore() }
  })

  it('禁止旧角色接入目标时只降级一次，不让forbidden effect重复克隆用户', async () => {
    adminApi.restoreSession.mockResolvedValue({ displayName: '审计账号', roles: ['AUDITOR'] })
    const view = render(<App />)
    await screen.findByRole('heading', { name: '运营总览' })
    window.history.replaceState(null, '', '/gateway-onboarding?station_id=old-base')
    const replace = vi.spyOn(window.history, 'replaceState')
    try {
      view.rerender(<App />)
      await waitFor(() => expect(window.location.pathname).toBe('/'))
      await screen.findByRole('heading', { name: '运营总览' })
      // 降级跳转只发生一次；总览随后把解析出的默认基地写回地址栏（station_id）不算降级
      expect(replace.mock.calls.filter(([, , url]) => !/[?&]station_id=/.test(String(url)))).toHaveLength(1)
      expect(adminApi.restoreSession).toHaveBeenCalledTimes(1)
    } finally { replace.mockRestore() }
  })

  it('账号切换清除旧公司数据和草稿，不保留旧页上下文到新增账号', async () => {
    const channels: Array<{ onmessage: ((event: { data: unknown }) => void) | null }> = []
    vi.stubGlobal('BroadcastChannel', class { onmessage: ((event: { data: unknown }) => void) | null = null; constructor() { channels.push(this) } postMessage() {} close() {} })
    const options = vi.spyOn(http, 'readOnboardingStations').mockResolvedValue([])
    adminApi.restoreSession.mockResolvedValueOnce({ displayName: '旧平台账号', roles: ['PLATFORM_SUPER_ADMIN'] }).mockResolvedValue(createOnlyUser)
    try {
      render(<App />)
      await screen.findByRole('heading', { name: '运营总览' })
      openTools(); fireEvent.click(screen.getByRole('button', { name: '公司管理' }))
      fireEvent.click(await screen.findByRole('button', {name:'开通公司'}))
      fireEvent.change(screen.getByLabelText('公司名称'), { target: { value: '旧账户未提交草稿' } })
      await act(async () => { channels.find(channel => channel.onmessage)?.onmessage?.({ data: { type: 'auth-changed', tabId: 'other-tab' } }) })
      await screen.findByRole('heading', { name: '加盒子' })
      expect(window.location.pathname + window.location.search).toBe('/gateway-onboarding')
      expect(screen.queryByDisplayValue('旧账户未提交草稿')).not.toBeInTheDocument()
      expect(screen.queryByText('旧平台账号')).not.toBeInTheDocument()
      expect(adminApi.mutate).not.toHaveBeenCalled()
    } finally { options.mockRestore(); vi.unstubAllGlobals() }
  })

  it('VIEWER另获新增权限时顶部不标只读，原角色和授权保持', async () => {
    const user: AuthenticatedUser = { ...createOnlyUser, displayName: '可新增盒子的用户', functionAccess: { ...createOnlyUser.functionAccess!, effective_permissions: [...createOnlyUser.functionAccess!.effective_permissions, 'station:read'], route_permissions: [...createOnlyUser.functionAccess!.route_permissions!, { path: '/api/iot/admin/v1/overview', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' }] } }
    adminApi.restoreSession.mockResolvedValue(user)
    render(<App />)
    await screen.findByRole('heading', { name: '运营总览' })
    expect(screen.getByText('可新增盒子的用户')).toBeVisible()
    expect(screen.queryByText('只读用户', { exact: true })).not.toBeInTheDocument()
    openTools(); expect(screen.getByRole('button', { name: '新增网关接入' })).toBeInTheDocument()
    expect(user.roles).toEqual(['VIEWER'])
    expect(user.functionAccess?.effective_permissions).toContain('gateway:create')
  })

  it('检测档案读取悬挂后切回公司立即发起所需读取，旧页回晚不能覆盖公司', async () => {
    const current = snapshot('当前公司基地')
    current.organizations = [{ id: 'org-current', name: '刚保存公司', status: 'ACTIVE', source: 'ADMIN_MANAGED', version: 2 }]
    let finishBatch!: (value: AdminSnapshot) => void
    let batchSignal: AbortSignal | undefined
    adminApi.restoreSession.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockImplementation((options?: { modules?: string[]; signal?: AbortSignal }) => {
      if (options?.modules?.includes('inspections')) { batchSignal = options.signal; return new Promise<AdminSnapshot>(resolve => { finishBatch = resolve }) }
      return Promise.resolve(current)
    })
    render(<App />)
    await screen.findByRole('heading', { name: '运营总览' })
    fireEvent.click(screen.getByRole('button', { name: '检测档案' }))
    await waitFor(() => expect(finishBatch).toBeTypeOf('function'))
    expect(screen.queryByRole('heading', { name: '检测档案' })).not.toBeInTheDocument()
    openTools(); fireEvent.click(screen.getByRole('button', { name: '公司管理' }))
    expect(await screen.findByRole('button', { name: '刚保存公司' })).toBeVisible()
    expect(batchSignal?.aborted).toBe(true)
    expect(adminApi.getSnapshot).toHaveBeenLastCalledWith(expect.objectContaining({ modules: [] }))
    await act(async () => { finishBatch(snapshot('迟到的旧基地')) })
    expect(screen.getByRole('button', { name: '刚保存公司' })).toBeVisible()
    expect(screen.queryByText('迟到的旧基地')).not.toBeInTheDocument()
  })

  it('切页请求失败显示当前页错误，重试不回到旧页或显示空集合', async () => {
    adminApi.restoreSession.mockResolvedValue({ displayName: '管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockResolvedValue(snapshot('基地一'))
    render(<App />)
    await screen.findByRole('heading', { name: '运营总览' })
    adminApi.getSnapshot.mockRejectedValueOnce(new Error('ADMIN_NETWORK_UNAVAILABLE'))
    fireEvent.click(screen.getByRole('button', { name: '检测档案' }))
    expect(await screen.findByRole('heading', { name: '管理数据暂不可用' })).toBeVisible()
    expect(screen.queryByRole('heading', { name: '检测档案' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新加载数据' }))
    expect(await screen.findByRole('heading', { name: '检测档案' })).toBeVisible()
    expect(adminApi.getSnapshot).toHaveBeenLastCalledWith(expect.objectContaining({ modules: expect.arrayContaining(['inspections']) }))
  })

  it('当前检测档案权限撤回后清除旧列表和维护入口', async () => {
    const before = snapshot('基地一')
    before.inspections = [{ id: 'inspection-revoked', item: '旧授权检测', stationCode: 'S-1', batchId: 'batch-1', status: '待复核', attachment: '无', quarantine: '扫描通过', source: 'ADMIN_MANAGED', version: 1 }]
    adminApi.restoreSession.mockResolvedValue({ displayName: '管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.getSnapshot.mockResolvedValue(before)
    render(<App />)
    await screen.findByRole('heading', { name: '运营总览' })
    fireEvent.click(screen.getByRole('button', { name: '检测档案' }))
    await screen.findByText('旧授权检测')
    adminApi.getSnapshot.mockResolvedValue({ ...before, inspections: [], moduleAvailability: { ...before.moduleAvailability, inspections: false }, moduleReasons: { inspections: '无权限' } })
    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve() })
    await waitFor(() => expect(screen.queryByText('旧授权检测')).not.toBeInTheDocument())
    expect(screen.queryByText('新建检测档案')).not.toBeInTheDocument()
    expect(screen.getByText('当前账号无权查看此模块。')).toBeVisible()
  })

  it.each(['mixed', 'applied', 'unavailable'] as const)('总览待审批只计真实待审，且两处口径一致：%s', async scenario => {
    const data = snapshot('审批测试基地')
    const approval = { id: 'applied', stationCode: 'S-1', type: '已应用申请', target: 'GW-1', applicant: '测试员', submittedAt: '', policy: '', status: '已应用' as const, rawStatus: 'APPLIED', source: 'ADMIN_MANAGED' as const }
    data.approvals = [approval]
    if (scenario !== 'applied') data.approvals.push({ ...approval, id: 'pending', type: '真正待审申请', status: '待审批', rawStatus: 'PENDING_REVIEW' })
    data.approvals.push({ ...approval, id: 'unknown', type: '未知状态申请', status: '待审批', rawStatus: 'FUTURE_STATE' })
    data.moduleAvailability.approvals = scenario !== 'unavailable'
    data.telemetry = [{ id: 'reading', stationCode: 'S-1', sensorCode: 'sensor', metric: '溶氧', value: '5.2', observedAt: '', kind: '实时', source: 'DEVICE' }]
    adminApi.getSnapshot.mockResolvedValue(data)
    render(<App />)
    await signIn()
    const count = scenario === 'unavailable' ? '—' : scenario === 'mixed' ? '1' : '0'
    const fact = within(document.querySelector('.ov-kpis') as HTMLElement).getByRole('button', { name: /^待审批/ })
    expect(within(fact).getByText(count, { selector: 'strong' })).toBeVisible()
    expect(screen.getByText(`${count} 个申请待审核`)).toBeVisible()
    expect(screen.queryByText('已应用申请需要按审批策略处理')).not.toBeInTheDocument()
    expect(screen.queryByText('真正待审申请需要按审批策略处理') !== null).toBe(scenario === 'mixed')
    expect(adminApi.mutate).not.toHaveBeenCalled()
  })

  it('审计成功状态使用中文，保留事件和对象原编号', async () => {
    const data = snapshot('审计测试基地')
    data.audit = [{ id: 'audit-1', at: '2026-11-08 12:34:56', action: 'auth.session.custom', actor: '测试员', target: 'custom-target-01', result: 'SUCCESS', reasonCode: 'PROCESSED', source: 'ADMIN_MANAGED' }]
    adminApi.getSnapshot.mockResolvedValue(data)
    render(<App />)
    await signIn()
    openTools(); fireEvent.click(screen.getByRole('button', { name: '系统审计' }))
    expect(await screen.findByText('成功', { selector: '.ds-pill__text' })).toBeVisible()
    expect(screen.queryByText('SUCCESS')).not.toBeInTheDocument()
    expect(screen.getByText('auth.session.custom')).toBeVisible()
    expect(screen.getByText('custom-target-01')).toBeVisible()
    expect(adminApi.mutate).not.toHaveBeenCalled()
  })

  it('会话成功后先显示框架，切页立即读取新范围，同一页不重复请求', async () => {
    let finish!: (value: AdminSnapshot) => void
    adminApi.restoreSession.mockResolvedValue({ displayName: '管理员', roles: ['AUDITOR'] })
    adminApi.getSnapshot.mockImplementation(() => new Promise<AdminSnapshot>(resolve => { finish = resolve }))
    render(<App />)
    expect(await screen.findByRole('heading', { name: '已登录，正在更新管理数据' })).toBeInTheDocument()
    expect(screen.getByRole('navigation', { name: '主导航' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '退出' })).toBeInTheDocument()
    expect(screen.queryByText('尚无授权基地')).not.toBeInTheDocument()
    openTools(); fireEvent.click(screen.getByRole('button', { name: '实时与历史遥测' }))
    expect(screen.getByRole('button', { name: '实时与历史遥测' })).toHaveAttribute('aria-current', 'page')
    await act(async () => { vi.advanceTimersByTime(60_000); await Promise.resolve() })
    expect(adminApi.getSnapshot).toHaveBeenCalledTimes(2)
    expect(adminApi.getSnapshot).toHaveBeenLastCalledWith(expect.objectContaining({ modules: ['protocol'] }))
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
    // 顶栏不再写“已登录”占位；非平台管理员取不到公司名时显示中性占位，不显示“平台管理”
    expect(screen.queryByText('已登录')).not.toBeInTheDocument()
    expect(document.querySelector('.topbar .context')).not.toHaveTextContent('平台管理')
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
    await screen.findByRole('heading', { name: '微信扫码登录' })
    await act(async () => { finish(snapshot('旧资料')); await Promise.resolve() })
    expect(screen.getByRole('heading', { name: '微信扫码登录' })).toBeInTheDocument()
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

  it('切回标签时仅在页面资料超过刷新间隔后读取，保留已有内容', async () => {
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
    let now = Date.now()
    const clock = vi.spyOn(Date, 'now').mockImplementation(() => now)
    try {
      render(<App />)
      await signIn()
      await screen.findByRole('heading', { name: '基地一' })
      const initial = adminApi.getSnapshot.mock.calls.length

      fireEvent(document, new Event('visibilitychange'))
      expect(adminApi.getSnapshot).toHaveBeenCalledTimes(initial)

      visibility.mockReturnValue('hidden')
      await act(async () => { await vi.advanceTimersByTimeAsync(31_000) })
      expect(adminApi.getSnapshot).toHaveBeenCalledTimes(initial)

      visibility.mockReturnValue('visible')
      now += 31_000
      fireEvent(document, new Event('visibilitychange'))
      await waitFor(() => expect(adminApi.getSnapshot).toHaveBeenCalledTimes(initial + 1))
      expect(screen.getByRole('heading', { name: '基地一' })).toBeVisible()
      expect(screen.queryByText('正在更新当前页面资料…')).not.toBeInTheDocument()
    } finally {
      visibility.mockRestore()
      clock.mockRestore()
    }
  })

  it('接入消息按所选基地翻页，切换基地重置页码和旧页', async () => {
    const data = snapshot('基地一')
    const firstId = data.stations[0].id!
    const secondId = '10000000-0000-4000-8000-000000000002'
    data.stations.push({ ...data.stations[0], id: secondId, code: 'S-2', name: '基地二' })
    adminApi.getSnapshot.mockResolvedValue(data)
    const row = (id: string, station: string) => ({ message_id: id, station_id: station, station_code: station === firstId ? 'S-1' : 'S-2' })
    adminApi.readPage.mockImplementation(async (path: string) => {
      const args = new URL('http://test'+path).searchParams
      expect(args.get('limit')).toBe('20')
      if(args.get('station_id') === secondId) return { data: [row('message-b',secondId)], nextCursor: null }
      return args.has('cursor') ? { data:[row('message-next',firstId)],nextCursor:null } : {data:[row('message-first',firstId)],nextCursor:'next-page'}
    })
    render(<App />)
    await signIn()
    openTools(); fireEvent.click(screen.getByRole('button',{name:'接入消息与拒绝'}))
    await screen.findByRole('button',{name:'message-first'})
    fireEvent.click(screen.getByRole('button',{name:'下一页'}))
    await screen.findByRole('button',{name:'message-next'})
    expect(screen.getByRole('button',{name:'下一页'})).toBeDisabled()
    fireEvent.change(screen.getByLabelText('当前基地'),{target:{value:'S-2'}})
    await screen.findByRole('button',{name:'message-b'})
    expect(screen.queryByRole('button',{name:'message-next'})).not.toBeInTheDocument()
    expect(screen.getByRole('button',{name:'上一页'})).toBeDisabled()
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

  it('查看历史时暂停后台刷新，退出后恢复定时读取', async () => {
    pondReads()
    render(<App />)
    await signIn()
    fireEvent.click(screen.getByRole('button', { name: /数据新鲜度/ }))
    await selectPond()
    fireEvent.click(await screen.findByRole('button', { name: /^历史查询$/ }))

    const pausedAt = adminApi.getSnapshot.mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(adminApi.getSnapshot).toHaveBeenCalledTimes(pausedAt)

    fireEvent.click(screen.getByRole('button', { name: /^最新数据$/ }))
    await waitFor(() => expect(adminApi.getSnapshot).toHaveBeenCalledTimes(pausedAt + 1))
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    expect(adminApi.getSnapshot).toHaveBeenCalledTimes(pausedAt + 2)
  })

  it('尚未选塘是选择态，不把未请求的设备和采样误报失败或零数据', async () => {
    const data=snapshot('阳江永兴水产')
    data.stations[0]={...data.stations[0],freshness:'尚无观测记录',gatewayCount:17,sensorCount:15}
    data.moduleAvailability={...data.moduleAvailability,gateways:false,sensors:false,telemetry:false}
    data.moduleReasons={gateways:'请先选择塘口',sensors:'请先选择塘口',telemetry:'请先选择塘口'}
    adminApi.getSnapshot.mockResolvedValue(data)
    pondReads()
    render(<App />)
    await signIn()
    expect(screen.getByText('请选择塘口',{selector:'.status-band .status'})).toBeVisible()
    expect(screen.getByRole('heading',{name:'塘口采样'})).toBeVisible()
    expect(screen.getByRole('button',{name:'选择塘口查看采样'})).toBeVisible()
    for(const text of ['详情模块暂不可用','观测暂不可用','新鲜度不可用','尚未接入','尚未建档或接入','待核验'])expect(screen.queryByText(text)).not.toBeInTheDocument()
    expect(screen.queryByText(/0 项已读取观测/)).not.toBeInTheDocument()
    expect(document.querySelector('.status-band')).not.toHaveTextContent('尚无观测记录')
    expect(adminApi.read.mock.calls.every(([path])=>!/^\/(?:gateways|sensors|telemetry)(?:[/?]|$)/.test(String(path)))).toBe(true)
    fireEvent.click(screen.getByRole('button',{name:'选择塘口查看采样'}))
    expect(await screen.findByLabelText('当前塘口')).toHaveValue('')
    expect(adminApi.read.mock.calls.every(([path])=>!String(path).startsWith('/telemetry/latest'))).toBe(true)
    await selectPond()
    await waitFor(()=>expect(adminApi.read.mock.calls.some(([path])=>String(path).startsWith('/telemetry/latest?')&&String(path).includes('unit_id='+pondUnit))).toBe(true))
    expect(screen.getByText('按塘查看',{selector:'.status-band .status'})).toBeVisible()
    expect(adminApi.mutate).not.toHaveBeenCalled()
  })

  it.each(['无权限','模块暂不可用'] as const)('真实%s不被尚未选塘引导覆盖',async reason=>{
    const data=snapshot('基地一')
    data.moduleAvailability={...data.moduleAvailability,gateways:false,telemetry:false}
    data.moduleReasons={gateways:'请先选择塘口',telemetry:reason}
    adminApi.getSnapshot.mockResolvedValue(data)
    render(<App />)
    await signIn()
    expect(screen.getByRole('heading',{name:reason==='无权限'?'无权查看观测':'观测暂不可用'})).toBeVisible()
    expect(screen.queryByRole('button',{name:'选择塘口查看采样'})).not.toBeInTheDocument()
    expect(screen.getByText('待核验',{selector:'.status-band .status'})).toBeVisible()
    expect(screen.queryByText(/0 项已读取观测/)).not.toBeInTheDocument()
  })

  it('选择态不覆盖基地停用状态',async()=>{
    const data=snapshot('已停用基地')
    data.stations[0].status='INACTIVE'
    data.moduleAvailability={...data.moduleAvailability,gateways:false,telemetry:false}
    data.moduleReasons={gateways:'请先选择塘口',telemetry:'请先选择塘口'}
    adminApi.getSnapshot.mockResolvedValue(data)
    render(<App />)
    await signIn()
    expect(screen.getByText('已停用',{selector:'.status-band .status'})).toBeVisible()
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

  it('开通公司按真实 API 契约提交（带操作编号）并触发刷新', async () => {
    adminApi.verifyMfa.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.mutate.mockResolvedValue({organization_id:'new-company',name:'新组织',status:'ACTIVE',version:1,super_admin:{user_id:'u',display_name:'王',phone_masked:'+86139****0000',reused:true}})
    render(<App />)
    await signIn()
    openTools(); fireEvent.click(screen.getByRole('button', { name: '公司管理' }))
    fireEvent.click(await screen.findByRole('button', {name:'开通公司'}))
    fireEvent.change(screen.getByLabelText('公司名称'), { target: { value: '新组织' } })
    fireEvent.change(screen.getByLabelText('超级管理员姓名'), { target: { value: '王' } })
    fireEvent.change(screen.getByLabelText('超级管理员手机号'), { target: { value: '13900000000' } })
    const snapshots = adminApi.getSnapshot.mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: '开通' }))
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledWith('/organizations/open', 'POST', { name: '新组织', super_admin_name: '王', super_admin_phone: '13900000000' }, expect.objectContaining({ idempotencyKey: expect.any(String) })))
    await waitFor(() => expect(adminApi.getSnapshot.mock.calls.length).toBeGreaterThan(snapshots))
  })

  it('新建后未启用的公司可直接在维护页启用，携带原版本', async () => {
    adminApi.verifyMfa.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    const before = snapshot('基地一')
    before.organizations = [{ id: 'new-company', name: '功能验收公司', status: 'INACTIVE', version: 1, source: 'ADMIN_MANAGED' }]
    const after = { ...before, organizations: [{ ...before.organizations[0], status: 'ACTIVE', version: 2 }] }
    adminApi.getSnapshot.mockReset().mockResolvedValue(before)
    adminApi.mutate.mockImplementation(async () => {
      adminApi.getSnapshot.mockResolvedValue(after)
      return { status: 'ACTIVE', version: 2 }
    })
    render(<App />); await signIn()
    openTools(); fireEvent.click(screen.getByRole('button', { name: '公司管理' }))
    const enable = await screen.findByText('启用公司'); fireEvent.click(screen.getByText('更多'))
    let finishOldRefresh!: (value: AdminSnapshot) => void
    adminApi.getSnapshot.mockImplementationOnce(() => new Promise<AdminSnapshot>(resolve => { finishOldRefresh = resolve }))
    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve() })
    expect(adminApi.getSnapshot.mock.calls.length).toBeGreaterThan(2)
    expect(screen.queryByText('正在更新当前页面资料…')).not.toBeInTheDocument()
    expect(enable).toBeVisible()
    fireEvent.click(enable)
    fireEvent.click(screen.getByRole('button', { name: '启用' }))
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledWith('/organizations/new-company/transition', 'POST', { target_status: 'ACTIVE', version: 1 }, expect.objectContaining({ version: 1, idempotencyKey: expect.any(String) })))
    expect(await screen.findByText('停用公司')).toBeInTheDocument()
    expect(adminApi.getSnapshot).toHaveBeenLastCalledWith(expect.objectContaining({ modules: [] }))
    await act(async () => { finishOldRefresh(before) })
    expect(screen.queryByText('启用公司')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('停用公司'))
    fireEvent.click(screen.getByRole('button', { name: '确认停用' }))
    expect(adminApi.mutate).toHaveBeenCalledTimes(1)
    expect((await screen.findAllByRole('alert')).some(item=>item.textContent?.includes('请先确认'))).toBe(true)
  })

  it('新权限模式尚无基地时仍能看公司并进入首次基地建档', async () => {
    const empty = snapshot('基地一'); empty.stations = []
    empty.organizations = [{ id: 'new-company', name: '新公司', status: 'ACTIVE', version: 2, source: 'ADMIN_MANAGED' }]
    const functionAccess = { surface_mode: 'BACKEND_AND_SCREEN' as const, effective_permissions: ['surface.backend.access', 'organization:read', 'station:read', 'station:create'], route_permissions: [
      { path: '/api/iot/admin/v1/overview', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' },
      { path: '/api/iot/admin/v1/organizations', method: 'GET', permission_code: 'organization:read', surface: 'BACKEND' },
      { path: '/api/iot/admin/v1/stations', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' },
      { path: '/api/iot/admin/v1/stations', method: 'POST', permission_code: 'station:create', surface: 'BACKEND' },
    ] }
    adminApi.restoreSession.mockResolvedValue({ displayName: '公司负责人', roles: ['ORG_ADMIN'], functionAccess })
    adminApi.getSnapshot.mockReset().mockResolvedValue(empty)
    render(<App />)
    expect(await screen.findByRole('heading', { name: '运营总览' })).toBeVisible()
    openTools(); fireEvent.click(screen.getByRole('button', { name: '公司管理' }))
    expect(await screen.findByRole('button', { name: '新公司' })).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '基地' }))
    fireEvent.click(await screen.findByRole('button', { name: '新建基地' }))
    expect(await screen.findByRole('option', { name: '新公司' })).toBeInTheDocument()
  })

  it('登录页没有恢复码入口；服务端仍要求验证码时错误文案不泄露服务端原因码', async () => {
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
    await waitFor(() => expect(screen.getByLabelText('账号或手机号')).toBeInTheDocument())
    expect(document.body.textContent).not.toMatch(/恢复码|验证器/)
    fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
    await waitFor(() => expect(screen.getByLabelText('6 位验证代码')).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: '改用恢复码' })).not.toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/恢复码|验证器/)
    fireEvent.change(screen.getByLabelText('6 位验证代码'), { target: { value: '000000' } })
    adminApi.verifyMfa.mockRejectedValueOnce(new Error('AUTH_MFA_INVALID'))
    fireEvent.click(screen.getByRole('button', { name: '验证并进入' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('验证码不正确，请重试')
    expect(screen.queryByText(/AUTH_/)).not.toBeInTheDocument()
  })

  it('生产API返回直接认证时不显示六位验证码页面', async () => {
    adminApi.login.mockResolvedValueOnce({
      mfaRequired: false,
      user: { displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] },
    })
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
  await waitFor(() => expect(screen.getByLabelText('账号或手机号')).toBeInTheDocument())
    fireEvent.change(screen.getByLabelText('账号或手机号'), { target: { value: 'admin' } })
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
    expect(await screen.findByRole('heading', { name: '微信扫码登录' })).toBeInTheDocument()
    expect(screen.queryByText('管理数据暂不可用')).not.toBeInTheDocument()
    expect(adminApi.clearLocalSession).toHaveBeenCalled()
  })

  it('短信开通的账号在顶栏设置登录密码：成功轻提示，本次登录保留，之后会话结束时仍干净地回到登录页', async () => {
    adminApi.read.mockImplementation(async (path: string) => path === '/me' ? { user_id: 'sms-user', password_settable: true } : {})
    adminApi.mutate.mockResolvedValue({ status: 'PASSWORD_SET', revoked_sessions: 2 })
    render(<App />)
    await signIn()
    await waitFor(() => expect(adminApi.getSnapshot).toHaveBeenCalledTimes(1))
    fireEvent.click(await screen.findByRole('button', { name: '设置登录密码' }))
    expect(screen.queryByRole('button', { name: '修改密码' })).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('新密码'), { target: { value: 'abcd1234' } })
    fireEvent.change(screen.getByLabelText('再次输入'), { target: { value: 'abcd1234' } })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '设置密码' })) })
    expect(adminApi.mutate).toHaveBeenCalledWith('/auth/password/set', 'POST', { new_password: 'abcd1234' }, { idempotencyKey: expect.any(String) })
    expect(await screen.findByText('登录密码已设置，可以用手机号 + 密码登录；其他电脑上的登录已退出')).toBeVisible()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    // 本次登录保留：设置后下一次刷新仍在工作区
    const refreshes = adminApi.getSnapshot.mock.calls.length
    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve() })
    await waitFor(() => expect(adminApi.getSnapshot.mock.calls.length).toBeGreaterThan(refreshes))
    expect(screen.queryByRole('heading', { name: '微信扫码登录' })).not.toBeInTheDocument()
    // 会话之后因其他原因失效：下一次请求 401 → 回到登录页，不弹一串错误
    adminApi.getSnapshot.mockRejectedValue(Object.assign(new Error('会话已失效'), { reasonCode: 'AUTH_SESSION_REVOKED' }))
    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve() })
    expect(await screen.findByRole('heading', { name: '微信扫码登录' })).toBeInTheDocument()
    expect(screen.queryAllByRole('alert').filter(item => item.textContent?.trim() && !item.closest('.qr-login'))).toEqual([])
    expect(screen.queryByText('管理数据暂不可用')).not.toBeInTheDocument()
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
    openTools(); fireEvent.click(screen.getByRole('button', { name: '传感器' }))
    expect(screen.queryByText('修改传感器资料')).not.toBeInTheDocument()
    await selectPond()
    fireEvent.click(await screen.findByRole('tab', { name: '旧版档案' }))
    await screen.findByText('sensor-1')
    fireEvent.click(screen.getAllByRole('button', { name: '状态与高级维护' })[0])
    expect(screen.queryByText('修改传感器资料')).not.toBeInTheDocument()
    expect(await screen.findAllByText('变更传感器状态')).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: '核对资料格式' })).toHaveLength(1)
  })

  it('提交操作时会话失效也立即返回登录页', async () => {
    adminApi.verifyMfa.mockResolvedValue({ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] })
    adminApi.mutate.mockRejectedValueOnce(Object.assign(new Error('会话已失效'), { reasonCode: 'AUTH_SESSION_REVOKED' }))
    render(<App />)
    await signIn()
    openTools(); fireEvent.click(screen.getByRole('button', { name: '公司管理' }))
    fireEvent.click(await screen.findByRole('button', {name:'开通公司'}))
    fireEvent.change(screen.getByLabelText('公司名称'), { target: { value: '新组织' } })
    fireEvent.change(screen.getByLabelText('超级管理员姓名'), { target: { value: '王' } })
    fireEvent.change(screen.getByLabelText('超级管理员手机号'), { target: { value: '13900000000' } })
    fireEvent.click(screen.getByRole('button', { name: '开通' }))
    expect(await screen.findByRole('heading', { name: '微信扫码登录' })).toBeInTheDocument()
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
    expect(await screen.findByRole('heading', { name: '微信扫码登录' })).toBeInTheDocument()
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
 fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
 fireEvent.change(screen.getByLabelText('账号或手机号'), { target: { value: 'new-viewer' } })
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
 fireEvent.click(await screen.findByRole('button', { name: '账号密码登录' }))
 fireEvent.change(screen.getByLabelText('账号或手机号'), { target: { value: 'test-viewer' } })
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

  it.each(['PLATFORM_SUPER_ADMIN'])('全局账号页不受随机基地缩权或旧identity快照门禁影响：%s（后台登录账号只给平台超级管理员）',async role=>{
    window.history.replaceState({},'', '/?workspace=identity')
    const value=snapshot('其他公司基地');value.stations[0].organizationId='outside-org';value.moduleAvailability.identity=false
    const access={surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','iam:user:read','organization:read','station:read'],organization_permissions:[{organization_id:'own-org',surface_mode:'BACKEND_AND_SCREEN' as const,is_company_permission_owner:true,version:1,effective_permissions:['surface.backend.access','iam:user:read']}],route_permissions:[{path:'/api/iot/admin/v1/users',method:'GET',permission_code:'iam:user:read',surface:'BACKEND'},{path:'/api/iot/admin/v1/organizations',method:'GET',permission_code:'organization:read',surface:'BACKEND'},{path:'/api/iot/admin/v1/stations',method:'GET',permission_code:'station:read',surface:'BACKEND'}]}
    adminApi.restoreSession.mockResolvedValue({userId:'actor',displayName:'获授权管理者',roles:[role],functionAccess:access});adminApi.getSnapshot.mockResolvedValue(value)
    adminApi.read.mockImplementation(async(path:string)=>path.startsWith('/users?')?{items:[{user_id:'managed',login_name:'worker',display_name:'真实分页账号',status:'ACTIVE',roles:['VIEWER'],organization_scopes:['own-org'],station_scopes:[],version:1}],has_more:false,next_cursor:null}:{})
    render(<App/>);expect(await screen.findByRole('heading',{name:'后台登录账号'})).toBeVisible();expect(await screen.findByText('真实分页账号')).toBeVisible();expect(screen.queryByText('模块暂不可用')).not.toBeInTheDocument();expect(screen.queryByLabelText('当前基地')).not.toBeInTheDocument();expect(adminApi.getSnapshot).toHaveBeenCalledWith(expect.objectContaining({modules:[]}))
  })


it('公司基地上下文按所选公司授权，不被其他只读基地缩权；清除后恢复基地上下文',async()=>{
 const value=snapshot('甲公司只读基地');value.stations[0].organizationId='org-a';value.organizations=[{id:'org-a',name:'甲公司',status:'ACTIVE',source:'ADMIN_MANAGED'},{id:'org-b',name:'乙公司',status:'ACTIVE',source:'ADMIN_MANAGED'}]
 const access={surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','station:read','station:create'],organization_permissions:[{organization_id:'org-a',surface_mode:'BACKEND_AND_SCREEN' as const,is_company_permission_owner:false,version:1,effective_permissions:['surface.backend.access','station:read']},{organization_id:'org-b',surface_mode:'BACKEND_AND_SCREEN' as const,is_company_permission_owner:true,version:1,effective_permissions:['surface.backend.access','station:read','station:create']}],route_permissions:[{path:'/api/iot/admin/v1/stations',method:'GET',permission_code:'station:read',surface:'BACKEND'},{path:'/api/iot/admin/v1/stations',method:'POST',permission_code:'station:create',surface:'BACKEND'}]}
 window.history.replaceState({},'', '/?workspace=stations&company_id=org-b');adminApi.restoreSession.mockResolvedValue({userId:'actor',displayName:'乙公司负责人',roles:['ORG_ADMIN'],functionAccess:access});adminApi.getSnapshot.mockResolvedValue(value);render(<App/>);expect(await screen.findByRole('button',{name:'新建基地'})).toBeEnabled();expect(screen.queryByLabelText('当前基地')).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'查看全部授权基地'}));expect(screen.getByLabelText('当前基地')).toBeVisible();expect(screen.queryByRole('button',{name:'新建基地'})).not.toBeInTheDocument()
})
