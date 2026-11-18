import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { StrictMode } from 'react'
import { UserWorkspace } from './UserWorkspace'
import type { AdminSnapshot } from './types'
const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const roles = ['PLATFORM_SUPER_ADMIN']
const user = { user_id: 'user-1', login_name: 'operator', display_name: '服务器最新姓名', status: 'ACTIVE', version: 8, roles: ['VIEWER'], organization_scopes: ['org-1'], station_scopes: ['site-1'] }
const catalog = [{ role_code: 'VIEWER', name: '只读用户', status: 'ACTIVE', is_system: true }, { role_code: 'INSPECTOR', name: '检测人员', status: 'ACTIVE', is_system: true }, { role_code: 'AUDITOR', name: '审计人员', status: 'ACTIVE', is_system: true }, { role_code: 'ORG_ADMIN', name: '机构管理员', status: 'DISABLED', is_system: true }]
const fixture = () => ({ identityUsers: [{ id: 'user-1', name: '旧姓名', login: 'operator', roles: ['VIEWER'], status: 'ACTIVE' }], organizations: [{ id: 'org-1', name: '华海机构' }], stations: [{ id: 'site-1', organizationId: 'org-1', name: '阳江基地' }] }) as AdminSnapshot
beforeEach(() => {
  read.mockReset(); mutate.mockReset(); vi.spyOn(window, 'confirm').mockReturnValue(true)
  read.mockImplementation((path: string) => Promise.resolve(path === '/roles' ? catalog : path === '/me' ? { user_id: 'current-admin' } : user))
  mutate.mockResolvedValue({ request_id: 'request-1' })
})
afterEach(() => vi.restoreAllMocks())
async function open() { fireEvent.click(screen.getAllByRole('button', { name: '查看与维护' })[0]); await screen.findByDisplayValue('服务器最新姓名') }
function confirm() { fireEvent.click(screen.getByLabelText('我已核对目标用户、操作影响与授权范围')) }
function roleForm() {
  fireEvent.click(screen.getByRole('button', { name: '分配角色' }))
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
it('普通用户没有维护权限，列表搜索分页不渲染每人的表单', () => {
  const data = fixture(); data.identityUsers = Array.from({ length: 20 }, (_, i) => ({ ...data.identityUsers[0], id: `u-${i}`, name: `人员${i}` }))
  render(<UserWorkspace data={data} roles={['VIEWER']} onRefresh={vi.fn()} />)
  expect(screen.getAllByRole('button', { name: '查看与维护' })).toHaveLength(15)
  expect(screen.getAllByRole('button', { name: '查看与维护' })[0]).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '下一页' })); expect(screen.getAllByRole('button', { name: '查看与维护' })).toHaveLength(5)
  fireEvent.change(screen.getByLabelText('搜索用户'), { target: { value: '人员19' } }); expect(screen.getAllByRole('button', { name: '查看与维护' })).toHaveLength(1)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
it('角色只创建受控申请，提交中文选择对应ID且禁用目录失效角色', async () => {
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); roleForm()
  expect(screen.queryByRole('option', { name: '机构管理员' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledWith('/users/user-1/roles', 'POST', { role_code: 'INSPECTOR', organization_ids: ['org-1'], station_ids: ['site-1'], reason: '负责现场检测', base_version: 8 }, expect.objectContaining({ idempotencyKey: expect.any(String) })))
  expect(await screen.findByRole('status')).toHaveTextContent('角色尚未生效')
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
  read.mockImplementation((path: string) => Promise.resolve(path === '/roles' ? catalog : path === '/me' ? { user_id: 'user-1' } : user))
  const ended = vi.fn(); window.addEventListener('huahai-admin-session-ended', ended)
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open()
  expect(screen.getByLabelText('账户状态')).toBeDisabled(); expect(screen.getByRole('button', { name: '分配角色' })).toBeDisabled()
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
  fireEvent.click(screen.getByRole('button', { name: '确认原角色申请结果' })); fireEvent.click(screen.getByRole('button', { name: '正在提交…' }))
  expect(mutate).toHaveBeenCalledTimes(2); expect(mutate.mock.calls[0]).toEqual(mutate.mock.calls[1])
  await act(async () => resolve({ request_id: 'request-1' }))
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
  fireEvent.click(screen.getByRole('button', { name: '分配角色' }))
  fireEvent.change(screen.getByLabelText('角色'), { target: { value: 'AUDITOR' } })
  fireEvent.change(screen.getByLabelText('授权原因'), { target: { value: '全局审计工作' } }); confirm()
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('必须明确确认全局授权')
  fireEvent.click(screen.getByLabelText('明确申请全局权限；该角色不能按普通基地人员理解')); confirm()
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  await waitFor(() => expect(mutate.mock.calls[0][2]).toMatchObject({ role_code: 'AUDITOR', organization_ids: [], station_ids: [] }))
})
it('详情身份不匹配时禁止维护，授权撤回后关闭抽屉', async () => {
  read.mockImplementation((path: string) => Promise.resolve(path === '/roles' ? catalog : path === '/me' ? { user_id: 'current-admin' } : { ...user, user_id: 'wrong-user' }))
  const { rerender } = render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: '查看与维护' })); await screen.findByRole('alert')
  expect(screen.queryByRole('button', { name: '保存账户修改' })).not.toBeInTheDocument()
  rerender(<UserWorkspace data={fixture()} roles={['VIEWER']} onRefresh={vi.fn()} />)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
it('服务端已应用时直接确认角色生效，不引导重复审批', async () => {
  mutate.mockResolvedValue({ request_id: 'request-direct', status: 'APPLIED' })
  render(<UserWorkspace data={fixture()} roles={roles} onRefresh={vi.fn()} />); await open(); roleForm()
  fireEvent.click(screen.getByRole('button', { name: '保存角色授权' }))
  expect(await screen.findByRole('status')).toHaveTextContent('角色授权已生效，无需再审批')
})

it('无基地的新机构允许分配机构管理员，明确提交零基地而非全范围',async()=>{const empty={...fixture(),stations:[],organizations:[{id:'org-new',name:'阳江永兴农业'}]};read.mockImplementation((path:string)=>Promise.resolve(path==='/roles'?[...catalog.filter(r=>r.role_code!=='ORG_ADMIN'),{role_code:'ORG_ADMIN',name:'机构管理员',status:'ACTIVE',is_system:true}]:path==='/me'?{user_id:'current-admin'}:{...user,organization_scopes:[],station_scopes:[]}));render(<UserWorkspace data={empty} roles={roles} onRefresh={vi.fn()}/>);await open();expect(screen.getByText('未分配具体基地范围')).toBeVisible();fireEvent.click(screen.getByRole('button',{name:'分配角色'}));fireEvent.change(screen.getByLabelText('角色'),{target:{value:'ORG_ADMIN'}});fireEvent.click(screen.getByLabelText('阳江永兴农业'));fireEvent.change(screen.getByLabelText('授权原因'),{target:{value:'先建立机构管理身份'}});expect(screen.getByText('未选择基地时，本次不新增基地访问权限。')).toBeVisible();confirm();fireEvent.click(screen.getByRole('button',{name:'保存角色授权'}));await waitFor(()=>expect(mutate).toHaveBeenCalledWith('/users/user-1/roles','POST',expect.objectContaining({role_code:'ORG_ADMIN',organization_ids:['org-new'],station_ids:[]}),expect.anything()))})
