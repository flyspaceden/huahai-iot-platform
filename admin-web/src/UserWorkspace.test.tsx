import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { StrictMode } from 'react'
import { UserWorkspace } from './UserWorkspace'
import { adminApi as mockedApi } from './api'
import type { AdminSnapshot } from './types'
const { read, mutate, lookup } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn(), lookup: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
vi.mock('./api/userCommandResults', async importOriginal => ({ ...await importOriginal<typeof import('./api/userCommandResults')>(), lookupUserCommand: lookup }))
const receipt = (path: string, payload: Record<string, unknown>, status = 'DRAFT') => ({ request_id: 'request-1', action: path.endsWith('/roles') ? 'iam.role.assign' : 'iam.access.maintain', object_type: path.endsWith('/roles') ? 'admin_user' : 'admin_user_access', object_id: 'user-1', created_by: 'current-admin', version: status === 'APPLIED' ? 4 : 1, status, base_version: payload.base_version, expires_at: '2099-01-01T00:00:00Z', payload_hash: 'a'.repeat(64), scope_hash: 'b'.repeat(64), object_hash: 'c'.repeat(64), applied_by: status === 'APPLIED' ? 'current-admin' : null, applied_at: status === 'APPLIED' ? '2026-11-14T12:00:00Z' : null, reviews: status === 'APPLIED' ? [{ decision: 'APPROVE', payload_hash: 'a'.repeat(64) }] : [], payload: { role_code: payload.role_code ?? 'VIEWER', organization_ids: payload.organization_ids ?? [], station_ids: payload.station_ids ?? [], valid_until: payload.valid_until ?? null, ...payload } })
const roles = ['PLATFORM_SUPER_ADMIN']
const user = { user_id: 'user-1', login_name: 'operator', display_name: '服务器最新姓名', status: 'ACTIVE', version: 8, roles: ['VIEWER'], organization_scopes: ['org-1'], station_scopes: ['site-1'] }
const listResult = (rows = [{ ...user, display_name: '旧姓名' }], more = false, cursor: string | null = null) => ({ items: rows, has_more: more, next_cursor: cursor })
const catalog = [{ role_code: 'VIEWER', name: '只读用户', status: 'ACTIVE', is_system: true }, { role_code: 'INSPECTOR', name: '检测人员', status: 'ACTIVE', is_system: true }, { role_code: 'AUDITOR', name: '审计人员', status: 'ACTIVE', is_system: true }, { role_code: 'ORG_ADMIN', name: '机构管理员', status: 'DISABLED', is_system: true }]
const fixture = () => ({ identityUsers: [{ id: 'user-1', name: '旧姓名', login: 'operator', roles: ['VIEWER'], status: 'ACTIVE' }], organizations: [{ id: 'org-1', name: '华海机构' }], stations: [{ id: 'site-1', organizationId: 'org-1', name: '阳江基地' }] }) as AdminSnapshot
beforeEach(() => {
  read.mockReset(); mutate.mockReset(); lookup.mockReset(); lookup.mockRejectedValue({ status: 404, reasonCode: 'RESOURCE_NOT_FOUND' }); vi.spyOn(window, 'confirm').mockReturnValue(true)
  read.mockImplementation((path: string) => Promise.resolve(path.startsWith('/users?') ? listResult() : path === '/roles' ? catalog : path === '/me' ? { user_id: 'current-admin' } : user))
  mutate.mockImplementation((path: string, _method: string, payload: Record<string, unknown>) => Promise.resolve(path.endsWith('/roles') || path.endsWith('/access-changes') ? receipt(path, payload) : {}))
})
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })
async function open() { fireEvent.click((await screen.findAllByRole('button', { name: '查看与维护' }))[0]); await screen.findByDisplayValue('服务器最新姓名') }
function confirm() { fireEvent.click(screen.getByLabelText('我已核对目标用户、操作影响与授权范围')) }
function roleForm() {
  fireEvent.click(screen.getByRole('button', { name: '新增角色授权' }))
  fireEvent.change(screen.getByLabelText('角色'), { target: { value: 'INSPECTOR' } })
  fireEvent.change(screen.getByLabelText('授权原因'), { target: { value: '负责现场检测' } }); confirm()
}
it('读取最新详情与角色目录，姓名更新只提交真实版本和变化字段', async () => {
  render(<StrictMode><UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} /></StrictMode>)
  await open()
  expect(read).toHaveBeenCalledWith('/users/user-1'); expect(read).toHaveBeenCalledWith('/roles'); expect(read).toHaveBeenCalledWith('/me')
  fireEvent.change(screen.getByLabelText('显示名称'), { target: { value: '新姓名' } }); confirm()
  fireEvent.click(screen.getByRole('button', { name: '保存账户修改' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledWith('/users/user-1', 'PATCH', { display_name: '新姓名', version: 8 }, expect.objectContaining({ version: 8 })))
  expect(await screen.findByRole('status')).toHaveTextContent('账户资料已更新')
})
it('普通用户读目录被拒绝时清除列表，不用快照账号冒充服务端结果', async () => {
  read.mockRejectedValue({ reasonCode: 'SCOPE_FORBIDDEN' })
  render(<UserWorkspace data={fixture()} roles={['VIEWER']} onRefresh={vi.fn()} />)
  await screen.findByRole('alert'); expect(screen.queryByRole('button', { name: '查看与维护' })).not.toBeInTheDocument(); expect(screen.queryByText('旧姓名')).not.toBeInTheDocument(); expect(screen.queryByText('当前范围没有匹配用户。')).not.toBeInTheDocument()
})
it('角色只创建受控申请，提交中文选择对应ID且禁用目录失效角色', async () => {
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); roleForm()
  expect(screen.queryByRole('option', { name: '机构管理员' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledWith('/users/user-1/roles', 'POST', { role_code: 'INSPECTOR', organization_ids: ['org-1'], station_ids: ['site-1'], reason: '负责现场检测', base_version: 8 }, expect.objectContaining({ idempotencyKey: expect.any(String) })))
  expect(await screen.findByRole('status')).toHaveTextContent('原审批流程')
})
it('拒绝空基地和更新后失效scope，不隐式授权机构全部基地', async () => {
  const { rerender } = render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); roleForm()
  fireEvent.click(screen.getByLabelText('阳江基地')); confirm()
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('请选择机构和授权基地')
  fireEvent.click(screen.getByLabelText('阳江基地')); confirm()
  rerender(<UserWorkspace data={{ ...fixture(), stations: [] }} roles={roles} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('授权范围已变化'); expect(mutate).not.toHaveBeenCalled()
})
it('自身状态和自我提权被禁止，自身撤销需确认且结束会话', async () => {
  read.mockImplementation((path: string) => Promise.resolve(path.startsWith('/users?') ? listResult() : path === '/roles' ? catalog : path === '/me' ? { user_id: 'user-1' } : user))
  const ended = vi.fn(); window.addEventListener('huahai-admin-session-ended', ended)
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open()
  expect(screen.getByLabelText('账户状态')).toBeDisabled(); expect(screen.queryByRole('button', { name: '新增角色授权' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '撤销登录会话' }))
  fireEvent.click(screen.getByRole('button', { name: '确认撤销会话' })); expect(mutate).not.toHaveBeenCalled()
  confirm(); fireEvent.click(screen.getByRole('button', { name: '确认撤销会话' }))
  await waitFor(() => expect(ended).toHaveBeenCalledTimes(1)); window.removeEventListener('huahai-admin-session-ended', ended)
})
it('不确定角色请求锁住内容并同键重试，请求中不能重复提交', async () => {
  mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); roleForm()
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' })); await screen.findByRole('alert')
  expect(screen.getByLabelText('角色')).toBeDisabled()
  let resolve!: (value: unknown) => void; mutate.mockImplementationOnce(() => new Promise(r => { resolve = r }))
  fireEvent.click(await screen.findByRole('button', { name: '用原编号恢复提交' })); await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2)); fireEvent.click(screen.getByRole('button', { name: '正在提交…' }))
  expect(mutate).toHaveBeenCalledTimes(2); expect(mutate.mock.calls[0]).toEqual(mutate.mock.calls[1])
  await act(async () => resolve(receipt(mutate.mock.calls[1][0], mutate.mock.calls[1][2])))
})
it('非幂等会话撤销结果未知后阻止自动重放', async () => {
  mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_HTTP_502' })
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open()
  fireEvent.click(screen.getByRole('button', { name: '撤销登录会话' })); confirm()
  fireEvent.click(screen.getByRole('button', { name: '确认撤销会话' })); await screen.findByRole('alert')
  expect(screen.getByRole('button', { name: '请先核验上次操作' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '重新读取详情' })).toBeEnabled(); expect(mutate).toHaveBeenCalledTimes(1)
})
it('全局角色必须另外确认全局范围，并仅创建申请', async () => {
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open()
  fireEvent.click(screen.getByRole('button', { name: '新增角色授权' }))
  fireEvent.change(screen.getByLabelText('角色'), { target: { value: 'AUDITOR' } })
  fireEvent.change(screen.getByLabelText('授权原因'), { target: { value: '全局审计工作' } }); confirm()
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('必须明确确认全局授权')
  fireEvent.click(screen.getByLabelText('明确申请全局权限；该角色不能按普通基地人员理解')); confirm()
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  await waitFor(() => expect(mutate.mock.calls[0][2]).toMatchObject({ role_code: 'AUDITOR', organization_ids: [], station_ids: [] })); await screen.findByText('角色申请已创建，请在原审批流程提交并完成复核后生效。')
})
it('详情身份不匹配时禁止维护，授权撤回后关闭抽屉', async () => {
  read.mockImplementation((path: string) => Promise.resolve(path.startsWith('/users?') ? listResult() : path === '/roles' ? catalog : path === '/me' ? { user_id: 'current-admin' } : { ...user, user_id: 'wrong-user' }))
  const { rerender } = render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看与维护' })); await screen.findByRole('alert')
  expect(screen.queryByRole('button', { name: '保存账户修改' })).not.toBeInTheDocument()
  await act(async () => { rerender(<UserWorkspace data={fixture()} roles={['VIEWER']} onRefresh={vi.fn()} />); await Promise.resolve() })
  await screen.findByRole('alert'); expect(screen.queryByRole('button', { name: '保存账户修改' })).not.toBeInTheDocument()
})
it('服务端已应用时直接确认角色生效，不引导重复审批', async () => {
  mutate.mockImplementation((path: string, _method: string, payload: Record<string, unknown>) => Promise.resolve(receipt(path, payload, 'APPLIED')))
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); roleForm()
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  expect(await screen.findByRole('status')).toHaveTextContent('角色授权已生效')
})

it('无基地的新机构允许分配机构管理员，明确提交零基地而非全范围',async()=>{const empty={...fixture(),stations:[],organizations:[{id:'org-new',name:'阳江永兴农业',status:'ACTIVE',source:'ADMIN_MANAGED' as const}]};read.mockImplementation((path:string)=>Promise.resolve(path.startsWith('/users?')?listResult():path==='/roles'?[...catalog.filter(r=>r.role_code!=='ORG_ADMIN'),{role_code:'ORG_ADMIN',name:'机构管理员',status:'ACTIVE',is_system:true}]:path==='/me'?{user_id:'current-admin'}:{...user,organization_scopes:[],station_scopes:[]}));render(<UserWorkspace data={empty} roles={roles} onRefresh={vi.fn()}/>);await open();expect(screen.getByText('未分配具体基地范围')).toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'新增角色授权'}));fireEvent.change(screen.getByLabelText('角色'),{target:{value:'ORG_ADMIN'}});fireEvent.click(screen.getByLabelText('阳江永兴农业'));fireEvent.change(screen.getByLabelText('授权原因'),{target:{value:'先建立机构管理身份'}});expect(screen.getByText('未选择基地时，本次不新增基地访问权限。')).toBeVisible();confirm();fireEvent.click(screen.getByRole('button',{name:'保存角色授权'}));await waitFor(()=>expect(mutate).toHaveBeenCalledWith('/users/user-1/roles','POST',expect.objectContaining({role_code:'ORG_ADMIN',organization_ids:['org-new'],station_ids:[]}),expect.anything()));await screen.findByText('角色申请已创建，请在原审批流程提交并完成复核后生效。')})

it('超过六项才显示范围搜索，隐藏已选项不丢失授权',async()=>{const data=fixture();data.organizations=[...data.organizations,...Array.from({length:6},(_,i)=>({id:`other-${i}`,name:`其他机构${i}`}))] as AdminSnapshot['organizations'];data.stations=[...data.stations,...Array.from({length:6},(_,i)=>({id:`extra-${i}`,organizationId:'org-1',name:`其他基地${i}`}))] as AdminSnapshot['stations'];render(<UserWorkspace data={data} roles={roles} onRefresh={vi.fn()}/>);await open();roleForm();fireEvent.change(screen.getByLabelText('查找机构'),{target:{value:'其他机构'}});fireEvent.change(screen.getByLabelText('查找授权基地'),{target:{value:'其他基地'}});expect(screen.queryByLabelText('华海机构')).not.toBeInTheDocument();expect(screen.queryByLabelText('阳江基地')).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'保存角色授权'}));await waitFor(()=>expect(mutate.mock.calls[0][2]).toMatchObject({organization_ids:['org-1'],station_ids:['site-1']}));await screen.findByText('角色申请已创建，请在原审批流程提交并完成复核后生效。')})
it('少量范围不显示搜索，确认与提交同区域且仍须确认',async()=>{render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()}/>);await open();fireEvent.click(screen.getByRole('button',{name:'新增角色授权'}));expect(screen.queryByLabelText('查找机构')).not.toBeInTheDocument();expect(screen.queryByLabelText('查找授权基地')).not.toBeInTheDocument();expect(screen.getByLabelText('我已核对目标用户、操作影响与授权范围').closest('.user-form-footer')).toContainElement(screen.getByRole('button',{name:'保存角色授权'}));fireEvent.click(screen.getByRole('button',{name:'保存角色授权'}));expect(await screen.findByRole('alert')).toHaveTextContent('请先确认');expect(mutate).not.toHaveBeenCalled()})

it('只查看立即关闭，有草稿才确认；未知角色结果锁住关闭', async () => {
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open()
  fireEvent.click(screen.getByRole('button', { name: '关闭编辑' }))
  expect(window.confirm).not.toHaveBeenCalled(); expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  await open(); fireEvent.change(screen.getByLabelText('显示名称'), { target: { value: '未保存姓名' } })
  vi.mocked(window.confirm).mockReturnValueOnce(false)
  fireEvent.click(screen.getByRole('button', { name: '关闭编辑' })); expect(screen.getByRole('dialog')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '关闭编辑' })); expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  await open(); roleForm(); mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' })); await screen.findByRole('alert')
  expect(screen.getByRole('button', { name: '关闭编辑' })).toBeDisabled()
})
it('开户提交和未知结果禁止收起并向应用壳报告，按原请求恢复后解锁', async () => {
  let finish!: (value: unknown) => void
  mutate.mockImplementationOnce(() => new Promise((_, reject) => { finish = reject }))
  const pending = vi.fn(); render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} onPendingChange={pending} />)
  fireEvent.click(screen.getByRole('button', { name: '新增用户' }))
  fireEvent.change(screen.getByLabelText('姓名'), { target: { value: '开户姓名' } }); fireEvent.change(screen.getByLabelText('手机号'), { target: { value: '13800000000' } }); fireEvent.click(screen.getByLabelText('阳江基地'))
  fireEvent.click(screen.getByRole('button', { name: '创建邀请' }))
  expect(screen.getByRole('button', { name: '收起新增用户' })).toBeDisabled(); expect(pending).toHaveBeenLastCalledWith(true)
  await act(async () => finish({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' }))
  expect(screen.getByRole('button', { name: '收起新增用户' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '确认原请求结果' })); await screen.findByText(/邀请已创建/)
  expect(mutate.mock.calls[0]).toEqual(mutate.mock.calls[1]); await waitFor(() => { expect(screen.getByRole('button', { name: '收起新增用户' })).toBeEnabled(); expect(pending).toHaveBeenLastCalledWith(false) })
  fireEvent.click(screen.getByRole('button', { name: '收起新增用户' })); expect(window.confirm).not.toHaveBeenCalled()
})
it('真实服务端分页、筛选与稳定排序，不依赖快照账号数组', async () => {
  const requests: string[] = [], rows = [{ ...user, user_id: 'a', display_name: '甲人员', login_name: 'z', roles: ['PLATFORM_SUPER_ADMIN'] }, { ...user, user_id: 'b', display_name: '乙人员', login_name: 'a', status: 'DISABLED' }]
  read.mockImplementation((path: string) => { requests.push(path); const query = new URL(path, 'http://localhost').searchParams; return Promise.resolve(listResult(query.has('cursor') ? [rows[1]] : [rows[0]], !query.has('cursor'), query.has('cursor') ? null : 'next')) })
  render(<UserWorkspace data={{ ...fixture(), identityUsers: [] }} roles={roles} onRefresh={vi.fn()} />)
  expect(await screen.findByText('全部基地')).toBeVisible(); expect(requests[0]).toContain('sort=name'); expect(screen.getByText('本页 1 位账号')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '下一页' })); await screen.findByText('乙人员'); expect(requests.at(-1)).toContain('cursor=next')
  fireEvent.change(screen.getByLabelText('搜索账号'), { target: { value: '姓名' } }); await screen.findByText('甲人员'); expect(requests.at(-1)).toContain('q=%E5%A7%93%E5%90%8D'); expect(requests.at(-1)).not.toContain('cursor=')
  fireEvent.change(screen.getByLabelText('状态筛选'), { target: { value: 'ACTIVE' } }); await waitFor(() => expect(requests.at(-1)).toContain('status=ACTIVE'))
  fireEvent.change(screen.getByLabelText('角色筛选'), { target: { value: 'VIEWER' } }); await waitFor(() => expect(requests.at(-1)).toContain('role_code=VIEWER'))
  fireEvent.change(screen.getByLabelText('公司筛选'), { target: { value: 'org-1' } }); await waitFor(() => expect(requests.at(-1)).toContain('organization_id=org-1'))
  fireEvent.change(screen.getByLabelText('排序'), { target: { value: '-created_at' } }); await waitFor(() => expect(requests.at(-1)).toContain('sort=-created_at')); expect(requests.at(-1)).not.toContain('cursor=')
})
it('目录错误提供重读，不显示成0账号；畸形页不显示快照人员', async () => {
  read.mockResolvedValueOnce({ items: [], has_more: true, next_cursor: '' }).mockResolvedValueOnce(listResult())
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />)
  await screen.findByRole('alert'); expect(screen.queryByText('本页 0 位账号')).not.toBeInTheDocument(); expect(screen.queryByText('旧姓名')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重新读取账号' })); expect(await screen.findByText('旧姓名')).toBeVisible()
})
it('共用范围维护明确影响全部角色，清空范围发送独立维护申请而不重加角色', async () => {
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open()
  fireEvent.click(screen.getByRole('button', { name: '调整账号共用范围' })); expect(screen.getByLabelText('共用范围影响')).toHaveTextContent('影响此账号全部范围受限角色')
  fireEvent.click(screen.getByLabelText('华海机构')); fireEvent.change(screen.getByLabelText('授权原因'), { target: { value: '清除旧岗位访问范围' } }); confirm(); fireEvent.click(screen.getByRole('button', { name: '保存共用范围调整' }))
  await screen.findByText('维护申请已创建，需继续原审批流程，尚未生效。')
  expect(mutate).toHaveBeenCalledWith('/users/user-1/access-changes', 'POST', { operation: 'REPLACE_SCOPES', organization_ids: [], station_ids: [], reason: '清除旧岗位访问范围', base_version: 8 }, expect.objectContaining({ idempotencyKey: expect.any(String) }))
})
it('撤销已有角色仅发送选中角色，不附带共享范围或其他角色变更', async () => {
  mutate.mockImplementation((path: string, _method: string, payload: Record<string, unknown>) => Promise.resolve(receipt(path, payload, 'APPLIED'))); render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open()
  fireEvent.click(screen.getByRole('button', { name: '撤销既有角色' })); fireEvent.change(screen.getByLabelText('撤销角色'), { target: { value: 'VIEWER' } }); fireEvent.change(screen.getByLabelText('撤销原因'), { target: { value: '撤销原岗位角色' } }); confirm(); fireEvent.click(screen.getByRole('button', { name: '保存角色撤销申请' }))
  await screen.findByText('选中角色已撤销，共用范围和其他角色保留。')
  expect(mutate.mock.calls[0][2]).toEqual({ operation: 'REVOKE_ROLE', role_code: 'VIEWER', reason: '撤销原岗位角色', base_version: 8 })
})
it('维护申请未知后同原body/UUID核对，403只脱敏，真实原操作者恢复后继续原操作', async () => {
  mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' }).mockRejectedValueOnce({ reasonCode: 'SCOPE_FORBIDDEN', status: 403 })
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); fireEvent.click(screen.getByRole('button', { name: '撤销既有角色' })); fireEvent.change(screen.getByLabelText('撤销角色'), { target: { value: 'VIEWER' } }); fireEvent.change(screen.getByLabelText('撤销原因'), { target: { value: '原始敏感原因' } }); confirm(); fireEvent.click(screen.getByRole('button', { name: '保存角色撤销申请' }))
  fireEvent.click(await screen.findByRole('button', { name: '用原编号恢复提交' })); const verify = await screen.findByRole('button', { name: '重新核验账号访问' }); expect(screen.queryByDisplayValue('原始敏感原因')).not.toBeInTheDocument(); expect(screen.getByRole('button', { name: '关闭编辑' })).toBeDisabled()
  fireEvent.click(verify); fireEvent.click(await screen.findByRole('button', { name: '用原编号恢复提交' })); await screen.findByText('维护申请已创建，需继续原审批流程，尚未生效。')
  expect(mutate).toHaveBeenCalledTimes(3); expect(mutate.mock.calls[0]).toEqual(mutate.mock.calls[1]); expect(mutate.mock.calls[1]).toEqual(mutate.mock.calls[2])
})
it('首次维护403清账号详情和活动草稿，可关闭；不把拒绝说成已保存', async () => {
  mutate.mockRejectedValueOnce({ reasonCode: 'ROLE_FORBIDDEN', status: 403 }); render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); roleForm(); fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  await screen.findByRole('button', { name: '重新核验账号访问' }); expect(screen.queryByDisplayValue('服务器最新姓名')).not.toBeInTheDocument(); expect(screen.queryByDisplayValue('负责现场检测')).not.toBeInTheDocument(); expect(screen.getByRole('button', { name: '关闭编辑' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: '关闭编辑' })); expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
it('迟到目录403不能卸载已提交开户原命令', async () => {
  let rejectList!: (failure: unknown) => void, rejectWrite!: (failure: unknown) => void
  read.mockImplementationOnce(() => new Promise((_, reject) => { rejectList = reject })); mutate.mockImplementationOnce(() => new Promise((_, reject) => { rejectWrite = reject }))
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); fireEvent.click(screen.getByRole('button', { name: '新增用户' })); fireEvent.change(screen.getByLabelText('姓名'), { target: { value: '新账号' } }); fireEvent.change(screen.getByLabelText('手机号'), { target: { value: '13800000000' } }); fireEvent.click(screen.getByLabelText('阳江基地')); fireEvent.click(screen.getByRole('button', { name: '创建邀请' }))
  await act(async () => rejectList({ reasonCode: 'ROLE_FORBIDDEN', status: 403 })); expect(screen.getByLabelText('姓名')).toHaveValue('新账号'); expect(screen.getByRole('button', { name: '收起新增用户' })).toBeDisabled()
  await act(async () => rejectWrite({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })); fireEvent.click(screen.getByRole('button', { name: '确认原请求结果' })); await screen.findByText(/邀请已创建/); expect(mutate.mock.calls[0]).toEqual(mutate.mock.calls[1])
})
it('有明确503状态的非标准错误码仍冻结原授权请求，不能当作未写入重建', async () => {
  mutate.mockRejectedValueOnce({ reasonCode: 'SERVICE_UNAVAILABLE', status: 503 }); render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); roleForm(); fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  const retry = await screen.findByRole('button', { name: '用原编号恢复提交' }); expect(screen.getByRole('button', { name: '关闭编辑' })).toBeDisabled(); fireEvent.click(retry); await screen.findByText('角色申请已创建，请在原审批流程提交并完成复核后生效。'); expect(mutate.mock.calls[0]).toEqual(mutate.mock.calls[1])
})
it('history.state按真实账号恢复筛选排序与游标，只保存视图元数据', async () => {
  window.history.replaceState({ unrelated: '保留', huahaiUserDirectoryView: { accountId: 'actor-a', query: '历史搜索', companyFilter: 'org-1', roleFilter: 'VIEWER', statusFilter: 'ACTIVE', sort: '-created_at', cursor: 'saved-cursor', previousCursors: ['', 'older'] } }, '', '/')
  render(<UserWorkspace accountId="actor-a" data={fixture()} roles={roles} onRefresh={vi.fn()} />); await screen.findByText('旧姓名')
  expect(screen.getByLabelText('搜索账号')).toHaveValue('历史搜索'); expect(screen.getByLabelText('排序')).toHaveValue('-created_at'); expect(read.mock.calls[0][0]).toContain('cursor=saved-cursor'); expect(screen.getByText('第 3 页')).toBeVisible()
  expect(window.history.state.unrelated).toBe('保留'); expect(Object.keys(window.history.state.huahaiUserDirectoryView).sort()).toEqual(['accountId','companyFilter','cursor','previousCursors','query','roleFilter','sort','statusFilter'].sort()); expect(JSON.stringify(window.history.state)).not.toContain('旧姓名')
})
it('不同操作者忽略旧history视图，同组件换账号也不带入查询或人员', async () => {
  window.history.replaceState({ huahaiUserDirectoryView: { accountId: 'actor-a', query: '甲账号私有查询', sort: '-created_at', cursor: 'old', previousCursors: [''] } }, '', '/')
  const view = render(<UserWorkspace accountId="actor-a" data={fixture()} roles={roles} onRefresh={vi.fn()} />); await screen.findByText('旧姓名'); expect(screen.getByLabelText('搜索账号')).toHaveValue('甲账号私有查询')
  view.rerender(<UserWorkspace accountId="actor-b" data={fixture()} roles={roles} onRefresh={vi.fn()} />); await screen.findByText('旧姓名'); expect(screen.getByLabelText('搜索账号')).toHaveValue(''); expect(screen.getByLabelText('排序')).toHaveValue('name'); expect(read.mock.calls.at(-1)![0]).not.toContain('cursor='); expect(read.mock.calls.at(-1)![0]).not.toContain('q=')
})
it('恢复的服务端校验游标失效时返回首页重新鉴权查询，不死循环旧游标', async () => {
  window.history.replaceState({ huahaiUserDirectoryView: { accountId: 'actor', query: '继续原筛选', sort: 'name', cursor: 'expired', previousCursors: [''] } }, '', '/')
  read.mockRejectedValueOnce({ reasonCode: 'CURSOR_INVALID', status: 409 })
  render(<UserWorkspace accountId="actor" data={fixture()} roles={roles} onRefresh={vi.fn()} />); await screen.findByText('旧姓名')
  expect(read).toHaveBeenCalledTimes(2); expect(read.mock.calls[0][0]).toContain('cursor=expired'); expect(read.mock.calls[1][0]).not.toContain('cursor='); expect(read.mock.calls[1][0]).toContain('q='); expect(screen.getByText('列表位置已失效，已从首页重新读取。')).toBeVisible(); expect(window.history.state.huahaiUserDirectoryView.cursor).toBe('')
})
it('搜索实时输入但防抖300ms，正常查询保留旧行并禁点，不逐字清表', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] }); let finish!: (value: unknown) => void
  read.mockImplementation((path: string) => path.includes('q=') ? new Promise(resolve => { finish = resolve }) : Promise.resolve(listResult()))
  const view = render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await act(async () => { await Promise.resolve() })
  const search = screen.getByLabelText('搜索账号'); fireEvent.change(search, { target: { value: '王' } }); fireEvent.change(search, { target: { value: '王师傅' } })
  expect(search).toHaveValue('王师傅'); expect(read).toHaveBeenCalledOnce(); expect(screen.getByText('旧姓名')).toBeVisible(); expect(screen.getByRole('button', { name: '查看与维护' })).toBeDisabled()
  act(() => vi.advanceTimersByTime(299)); expect(read).toHaveBeenCalledOnce()
  await act(async () => { vi.advanceTimersByTime(1); await Promise.resolve() }); expect(read).toHaveBeenCalledTimes(2); expect(screen.getByText('旧姓名')).toBeVisible(); expect(screen.getByText('正在更新账号…')).toBeVisible()
  await act(async () => finish(listResult([{ ...user, display_name: '新查询结果' }]))); expect(screen.getByText('新查询结果')).toBeVisible(); expect(screen.queryByText('旧姓名')).not.toBeInTheDocument(); view.unmount()
})
it('中文组合输入期间不查半成品，结束组合后保持完整输入再防抖查询', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] }); const view = render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await act(async () => { await Promise.resolve() })
  const input = screen.getByLabelText('搜索账号'); fireEvent.compositionStart(input); fireEvent.change(input, { target: { value: '养' } }); act(() => vi.advanceTimersByTime(1000)); expect(read).toHaveBeenCalledOnce()
  fireEvent.change(input, { target: { value: '养殖负责人' } }); fireEvent.compositionEnd(input); expect(input).toHaveValue('养殖负责人'); act(() => vi.advanceTimersByTime(299)); expect(read).toHaveBeenCalledOnce(); await act(async () => { vi.advanceTimersByTime(1); await Promise.resolve() }); expect(read).toHaveBeenCalledTimes(2); expect(read.mock.calls[1][0]).toContain('q=%E5%85%BB%E6%AE%96%E8%B4%9F%E8%B4%A3%E4%BA%BA'); view.unmount()
})
it('演示模式继续使用快照本地搜索分页，不请求在线账号目录', () => {
  const originalMode = 'api'; Object.assign((mockedApi), { mode: 'demo' })
  try {
    const data = fixture(); data.identityUsers = Array.from({ length: 20 }, (_, i) => ({ ...data.identityUsers[0], id: `demo-${i}`, name: `人员${i}` }))
    render(<UserWorkspace data={data} roles={roles} onRefresh={vi.fn()} />); expect(read).not.toHaveBeenCalled(); expect(screen.getAllByRole('button', { name: '查看详情' })).toHaveLength(15); fireEvent.click(screen.getByRole('button', { name: '下一页' })); expect(screen.getAllByRole('button', { name: '查看详情' })).toHaveLength(5); fireEvent.change(screen.getByLabelText('搜索账号'), { target: { value: '人员19' } }); expect(screen.getAllByRole('button', { name: '查看详情' })).toHaveLength(1)
  } finally { Object.assign(mockedApi, { mode: originalMode }) }
})
it.each([{}, { request_id: 'bad', action: 'iam.access.maintain', object_type: 'admin_user_access', object_id: 'another-user', status: 'APPLIED' }])('维护回执缺失或错目标时不报保存、不关闭，保持原UUID/body核对 %j', async invalid => {
  mutate.mockResolvedValueOnce(invalid); render(<UserWorkspace accountId="current-admin" data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); fireEvent.click(screen.getByRole('button', { name: '撤销既有角色' })); fireEvent.change(screen.getByLabelText('撤销角色'), { target: { value: 'VIEWER' } }); fireEvent.change(screen.getByLabelText('撤销原因'), { target: { value: '核对真实回执' } }); confirm(); fireEvent.click(screen.getByRole('button', { name: '保存角色撤销申请' }))
  await screen.findByRole('button', { name: '用原编号恢复提交' }); expect(screen.getByRole('dialog')).toBeVisible(); expect(screen.getByRole('button', { name: '关闭编辑' })).toBeDisabled(); expect(screen.queryByText('选中角色已撤销，共用范围和其他角色保留。')).not.toBeInTheDocument()
  const frozen=mutate.mock.calls[0]; fireEvent.click(screen.getByRole('button', { name: '用原编号恢复提交' })); await screen.findByText('维护申请已创建，需继续原审批流程，尚未生效。'); expect(mutate.mock.calls[1]).toEqual(frozen)
})
it('同账号撤最高后未知维护不丢原命令，重新获得写资格仍核对原UUID/body', async () => {
  mutate.mockRejectedValueOnce({ reasonCode: 'NETWORK_UNAVAILABLE' }); const view=render(<UserWorkspace accountId="current-admin" data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); fireEvent.click(screen.getByRole('button', { name: '调整账号共用范围' })); fireEvent.change(screen.getByLabelText('授权原因'), { target: { value: '保留原操作原因' } }); confirm(); fireEvent.click(screen.getByRole('button', { name: '保存共用范围调整' })); await screen.findByRole('button', { name: '用原编号恢复提交' }); const frozen=mutate.mock.calls[0]
  view.rerender(<UserWorkspace accountId="current-admin" data={fixture()} roles={['VIEWER']} onRefresh={vi.fn()} />); await screen.findByText('当前为只读查看，资料与范围由服务器按当前资格读取。'); expect(screen.queryByDisplayValue('保留原操作原因')).not.toBeInTheDocument(); expect(screen.getByRole('button',{name:'关闭编辑'})).toBeDisabled(); expect(mutate).toHaveBeenCalledOnce()
  view.rerender(<UserWorkspace accountId="current-admin" data={fixture()} roles={roles} onRefresh={vi.fn()} />); const restore=await screen.findByRole('button',{name:'用原编号恢复提交'}); fireEvent.click(restore); await screen.findByText('维护申请已创建，需继续原审批流程，尚未生效。'); expect(mutate.mock.calls[1]).toEqual(frozen)
})
it('合法非平台读账号可看详情，不请求角色目录也没有写控件', async () => {
  render(<UserWorkspace accountId="reader" data={fixture()} roles={['ORG_ADMIN']} onRefresh={vi.fn()} />); fireEvent.click(await screen.findByRole('button',{name:'查看详情'})); await screen.findByRole('dialog',{name:'账号详情'}); await screen.findByText('当前为只读查看，资料与范围由服务器按当前资格读取。')
  expect(read).toHaveBeenCalledWith('/users/user-1'); expect(read).not.toHaveBeenCalledWith('/roles'); expect(read).not.toHaveBeenCalledWith('/me'); expect(screen.queryByRole('button',{name:'保存账户修改'})).not.toBeInTheDocument(); expect(screen.queryByLabelText('显示名称')).not.toBeInTheDocument(); fireEvent.click(screen.getByRole('button',{name:'关闭编辑'})); expect(mutate).not.toHaveBeenCalled()
})
it('旧key冲突优先GET持久化原申请，不把原APPLIED说成当前草稿已保存，也不另建命令', async () => {
  const original=receipt('/users/user-1/access-changes',{operation:'REVOKE_ROLE',role_code:'VIEWER',reason:'持久化旧原因',base_version:7})
  lookup.mockResolvedValueOnce({is_lookup:true,result_state:'SUCCEEDED',kind:'access-maintenance',target_user_id:'user-1',request_id:original.request_id,request_ref:'/api/iot/admin/v1/change-requests/'+original.request_id,original_request:original,current_request:{...original,status:'APPLIED',version:4}})
  mutate.mockRejectedValueOnce({reasonCode:'IDEMPOTENCY_KEY_REUSED',status:409}); render(<UserWorkspace accountId="current-admin" data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); fireEvent.click(screen.getByRole('button',{name:'撤销既有角色'})); fireEvent.change(screen.getByLabelText('撤销角色'),{target:{value:'VIEWER'}}); fireEvent.change(screen.getByLabelText('撤销原因'),{target:{value:'当前不同的新草稿'}}); confirm(); fireEvent.click(screen.getByRole('button',{name:'保存角色撤销申请'}))
  const panel=await screen.findByLabelText('持久化原申请'); expect(panel).toHaveTextContent('当前表单草稿未另行保存或应用'); expect(panel).toHaveTextContent('已应用'); expect(screen.queryByText('选中角色已撤销，共用范围和其他角色保留。')).not.toBeInTheDocument(); expect(mutate).toHaveBeenCalledOnce(); expect(lookup).toHaveBeenCalledWith('user-1','access-maintenance',mutate.mock.calls[0][3].idempotencyKey)
})

it('在途维护降权后网络未知仍保原命令，同账号恢复后只核对原UUID和body', async () => {
  let reject!: (reason: unknown) => void
  mutate.mockImplementationOnce(() => new Promise((_resolve, fail) => { reject = fail }))
  const view=render(<UserWorkspace accountId="current-admin" data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); fireEvent.click(screen.getByRole('button',{name:'调整账号共用范围'})); fireEvent.change(screen.getByLabelText('授权原因'),{target:{value:'在途原始原因'}}); confirm(); fireEvent.click(screen.getByRole('button',{name:'保存共用范围调整'})); await waitFor(()=>expect(mutate).toHaveBeenCalledOnce()); const frozen=mutate.mock.calls[0]
  view.rerender(<UserWorkspace accountId="current-admin" data={fixture()} roles={['VIEWER']} onRefresh={vi.fn()} />); await screen.findByText('当前为只读查看，资料与范围由服务器按当前资格读取。'); expect(screen.queryByDisplayValue('在途原始原因')).not.toBeInTheDocument(); expect(screen.getByRole('button',{name:'关闭编辑'})).toBeDisabled()
  await act(async()=>reject({reasonCode:'NETWORK_UNAVAILABLE'})); await screen.findByRole('button',{name:'核对原申请'}); expect(mutate).toHaveBeenCalledOnce(); expect(screen.getByRole('button',{name:'关闭编辑'})).toBeDisabled()
  view.rerender(<UserWorkspace accountId="current-admin" data={fixture()} roles={roles} onRefresh={vi.fn()} />); fireEvent.click(await screen.findByRole('button',{name:'用原编号恢复提交'})); await screen.findByText('维护申请已创建，需继续原审批流程，尚未生效。'); expect(mutate.mock.calls[1]).toEqual(frozen)
})

it('列表缺少具体范围元数据时明确待读取，全平台和已知范围保持原展示', async () => {
  read.mockResolvedValueOnce(listResult([{...user,organization_scopes:[],station_scopes:[]},{...user,user_id:'platform',display_name:'平台账号',roles:['PLATFORM_SUPER_ADMIN'],organization_scopes:[],station_scopes:[]},{...user,user_id:'known',display_name:'已知范围账号'}]))
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()}/>);expect(await screen.findByText('公司范围待读取')).toBeVisible();expect(screen.getByText('基地范围待读取')).toBeVisible();expect(screen.getByText('全部公司',{selector:'.user-range-summary span'})).toBeVisible();expect(screen.getByText('全部基地')).toBeVisible();expect(screen.getByText('华海机构',{selector:'.user-range-summary span'})).toBeVisible();expect(screen.getByText('1 个基地')).toBeVisible();expect(mutate).not.toHaveBeenCalled()
})

it('账号列表摘要按scope编号去重，重复授权周期不重复公司名或基地数且不改原数组',async()=>{
 const raw={...user,display_name:'重复范围账号',organization_scopes:['org-1','org-1','org-1'],station_scopes:['site-1','site-1','site-1']};read.mockResolvedValueOnce(listResult([raw]));render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()}/>);const row=within((await screen.findByText('重复范围账号')).closest('tr')!);expect(row.getByText('华海机构')).toBeVisible();expect(row.getByText('1 个基地')).toBeVisible();expect(row.queryByText('3 个基地')).not.toBeInTheDocument();expect(raw.organization_scopes).toEqual(['org-1','org-1','org-1']);expect(raw.station_scopes).toEqual(['site-1','site-1','site-1']);expect(mutate).not.toHaveBeenCalled()
})
