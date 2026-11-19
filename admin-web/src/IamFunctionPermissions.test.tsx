import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import IamFunctionPermissions from './IamFunctionPermissions'
vi.mock('./api', () => ({ adminApi: { mode: 'api' } }))
const response = (data: unknown) => new Response(JSON.stringify({ data: data && typeof data === 'object' && 'items' in data && !('has_more' in data) ? { ...data, has_more: false, next_cursor: null } : data }), { headers: { 'Content-Type': 'application/json' } })
afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })
it.each([false, true])('按公司授权普通成员，最高身份只展示全部权限（最高=%s）', async highest => {
  const writes: Array<{ path: string; body: Record<string, unknown> }> = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/me')) return response({ roles: ['PLATFORM_SUPER_ADMIN'] })
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'fresh' })
    if (path.endsWith('/function-permissions') && !path.includes('/organizations/')) return response({ items: [{ code: 'sensor:update', group: 'sensor', label: '传感器 · 修改' }, { code: 'telemetry:read', group: 'telemetry', label: '遥测 · 查看' }] })
    if (path.includes('/organizations?')) return response([{ organization_id: 'company-a', name: '公司甲' }, { organization_id: 'company-b', name: '公司乙' }])
    if (path.includes('/function-users?')) return response({ items: [{ user_id: 'a', display_name: '张三', login_name: 'zhang', organization_scopes: ['company-a'], roles: ['VIEWER'] }] })
    if (path.endsWith('/permission-owners')) return response({ items: [] })
    if (path.includes('/users?')) return response([{ user_id: 'a', display_name: '张三', login_name: 'zhang', organization_scopes: ['company-a'], roles: ['VIEWER'] }, { user_id: 'b', display_name: '李四', login_name: 'li', organization_scopes: ['company-b'], roles: ['VIEWER'] }])
    const state = { user_id: 'a', organization_id: 'company-a', version: 1, grants: [{ permission_code: 'telemetry:read', allowed: false }], effective_permissions: [], surface_mode: 'BACKEND_AND_SCREEN', is_company_permission_owner: highest }
    if (init.method === 'PUT') { const body = JSON.parse(String(init.body)); writes.push({ path, body }); return response({ ...state, version: 2, grants: body.grants, surface_mode: body.surface_mode }) }
    return response(state)
  }))
  render(<IamFunctionPermissions />)
  await screen.findByRole('option', { name: '公司甲' })
  fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company-a' } })
  expect(await screen.findByText('张三')).toBeVisible()
  expect(screen.queryByText('李四')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '查看功能权限' }))
  if (highest) {
    expect(await screen.findByText('本公司全部权限')).toBeVisible()
    expect(screen.queryByLabelText('可进入的界面')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '保存功能权限' })).not.toBeInTheDocument()
    expect(writes).toHaveLength(0)
    return
  }
  fireEvent.change(await screen.findByLabelText('可进入的界面'), { target: { value: 'SCREEN_ONLY' } })
  fireEvent.change(screen.getByLabelText('传感器 · 修改'), { target: { value: 'allow' } })
  fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '仅调整本公司目标用户' } })
  fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await waitFor(() => expect(writes).toHaveLength(1))
  expect(writes[0].path).toBe('/api/iot/admin/v1/organizations/company-a/users/a/function-permissions')
  expect(writes[0].body).toMatchObject({ expected_version: 1, surface_mode: 'SCREEN_ONLY', reason: '仅调整本公司目标用户', grants: [{ permission_code: 'telemetry:read', allowed: false }, { permission_code: 'sensor:update', allowed: true }, { permission_code: 'surface.backend.access', allowed: false }, { permission_code: 'surface.screen.access', allowed: true }] })
  await screen.findByText('功能权限已保存。')
})
it('最高负责人身份按公司逐项判断，不把A的最高身份用于只读B', async () => {
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    if (path.endsWith('/function-permissions')) return response({ items: [] })
    if (path.includes('/organizations?')) return response([{ organization_id: 'a', name: 'A公司' }, { organization_id: 'b', name: 'B公司' }])
    if (path.endsWith('/me')) return response({ roles: ['VIEWER'], function_access: { is_company_permission_owner: true, organization_permissions: [{ organization_id: 'a', is_company_permission_owner: true }, { organization_id: 'b', is_company_permission_owner: false }] } })
    return response({ items: [] })
  }))
  render(<IamFunctionPermissions />)
  expect(await screen.findByRole('option', { name: 'A公司' })).toBeVisible()
  expect(screen.queryByRole('option', { name: 'B公司' })).not.toBeInTheDocument()
})
it('先任命接任者再撤销旧负责人，每次只修改指定人员关系并带版本', async () => {
  let owners = [{ user_id: 'old', display_name: '现任负责人', state: 'ACTIVE', version: 1 }]
  const writes: Array<{ path: string; body: Record<string, unknown> }> = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'csrf' })
    if (path.endsWith('/function-permissions')) return response({ items: [] })
    if (path.includes('/organizations?')) return response([{ organization_id: 'company', name: '授权公司' }])
    if (path.endsWith('/me')) return response({ roles: ['VIEWER'], function_access: { organization_id: 'company', is_company_permission_owner: true } })
    if (path.includes('/function-users?')) return response({ items: [{ user_id: 'old', display_name: '现任负责人', login_name: 'old' }, { user_id: 'next', display_name: '接任负责人', login_name: 'next' }] })
    if (path.endsWith('/permission-owners')) return response({ items: owners })
    if (init.method === 'PUT') {
      const body = JSON.parse(String(init.body)); writes.push({ path, body })
      owners = path.endsWith('/next') ? [...owners, { user_id: 'next', display_name: '接任负责人', state: 'ACTIVE', version: 1 }] : owners.map(owner => owner.user_id === 'old' ? { ...owner, state: 'REVOKED', version: 2 } : owner)
      return response({ state: body.state, user_id: path.split('/').at(-1), organization_id: 'company', version: Number(body.expected_version) + 1 })
    }
    return response({ items: [] })
  }))
  render(<IamFunctionPermissions />)
  await screen.findByRole('option', { name: '授权公司' })
  fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company' } })
  await screen.findByText('接任负责人')
  fireEvent.click(screen.getByRole('tab', { name: '公司最高负责人' }))
  fireEvent.change(screen.getByLabelText('任命或撤销原因'), { target: { value: '隔离演练交接' } })
  fireEvent.click(screen.getByRole('button', { name: '任命最高负责人' }))
  await waitFor(() => expect(writes).toHaveLength(1))
  await screen.findByText('公司最高负责人关系已更新；人员功能权限与资源范围分别保留。')
  const oldRow = screen.getByText('现任负责人').closest('tr')!
  fireEvent.click(oldRow.querySelector('button')!)
  await waitFor(() => expect(writes).toHaveLength(2))
  expect(writes[0]).toMatchObject({ path: '/api/iot/admin/v1/organizations/company/permission-owners/next', body: { expected_version: 0, state: 'ACTIVE', reason: '隔离演练交接' } })
  expect(writes[1]).toMatchObject({ path: '/api/iot/admin/v1/organizations/company/permission-owners/old', body: { expected_version: 1, state: 'REVOKED', reason: '隔离演练交接' } })
  expect(writes.every(write => !('grants' in write.body))).toBe(true)
})

function permissionFixture(onWrite?: (receipt: Record<string, unknown>, attempt: number) => Response | Promise<Response>) {
  const writes: Array<{ path: string; body: Record<string, unknown> }> = []
  const state = { user_id: 'a', organization_id: 'company-a', version: 1, grants: [{ permission_code: 'telemetry:read', allowed: false }], effective_permissions: [], surface_mode: 'BACKEND_AND_SCREEN' }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/me')) return response({ roles: ['PLATFORM_SUPER_ADMIN'] })
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'fresh' })
    if (path.endsWith('/function-permissions') && !path.includes('/organizations/')) return response({ items: [{ code: 'sensor:update', group: 'sensor', label: '传感器 · 修改' }, { code: 'telemetry:read', group: 'telemetry', label: '遥测 · 查看' }] })
    if (path.includes('/organizations?')) return response([{ organization_id: 'company-a', name: '公司甲' }, { organization_id: 'company-b', name: '公司乙' }])
    if (path.includes('/function-users?')) return response({ items: [{ user_id: 'a', display_name: '张三', login_name: 'zhang' }, { user_id: 'b', display_name: '李四', login_name: 'li' }] })
    if (path.endsWith('/permission-owners')) return response({ items: [] })
    if (init.method === 'PUT') { const body = JSON.parse(String(init.body)); writes.push({ path, body }); const receipt = { ...state, version: 2, grants: body.grants, surface_mode: body.surface_mode }; return onWrite ? onWrite(receipt, writes.length) : response(receipt) }
    return response(state)
  }))
  return writes
}

async function openPermissions(onPendingChange?: (pending: boolean) => void) {
  render(<IamFunctionPermissions onPendingChange={onPendingChange} />); await screen.findByRole('option', { name: '公司甲' })
  fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company-a' } }); const row = (await screen.findByText('张三')).closest('tr')!
  fireEvent.click(row.querySelector('button')!); await screen.findByLabelText('可进入的界面')
}

it('IAM未保存编辑锁关闭与切公司／人员，仍可填原因；明确放弃恢复全部外层字段', async () => {
  const writes = permissionFixture(); await openPermissions()
  fireEvent.change(screen.getByLabelText('可进入的界面'), { target: { value: 'SCREEN_ONLY' } }); fireEvent.change(screen.getByLabelText('传感器 · 修改'), { target: { value: 'allow' } }); fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '待保存原因' } })
  expect(screen.getByLabelText('权限所属公司')).toBeDisabled(); expect(screen.getByRole('button', { name: '关闭编辑' })).toBeDisabled(); expect(screen.getByLabelText('权限变更原因')).toBeEnabled()
  fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' }); expect(screen.getByRole('dialog')).toBeVisible(); expect(screen.getByText('李四').closest('tr')!.querySelector('button')).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '放弃未保存权限' })); expect(screen.getByLabelText('可进入的界面')).toHaveValue(''); expect(screen.getByLabelText('权限变更原因')).toHaveValue(''); expect(screen.getByLabelText('传感器 · 修改')).toHaveValue('baseline'); expect(screen.getByLabelText('权限所属公司')).toBeEnabled(); expect(writes).toHaveLength(0)
  fireEvent.click(screen.getByRole('button', { name: '关闭编辑' })); expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('IAM未知权限写入不能ESC或换公司／人员，界面和原因冻结，重试仍是原body及UUID', async () => {
  const pending = vi.fn(), writes = permissionFixture((receipt, attempt) => { if (attempt === 1) throw new Error('连接中断'); return response(receipt) }); await openPermissions(pending)
  fireEvent.change(screen.getByLabelText('可进入的界面'), { target: { value: 'SCREEN_ONLY' } }); fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '原始操作原因' } }); fireEvent.change(screen.getByLabelText('传感器 · 修改'), { target: { value: 'allow' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试权限' }); expect(pending).toHaveBeenLastCalledWith(true)
  expect(screen.getByLabelText('可进入的界面')).toBeDisabled(); expect(screen.getByLabelText('权限变更原因')).toBeDisabled(); expect(screen.getByRole('button', { name: '放弃未保存权限' })).toBeDisabled(); expect(screen.getByLabelText('权限所属公司')).toBeDisabled()
  fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' }); expect(screen.getByRole('dialog')).toBeVisible(); expect(screen.getByText('李四').closest('tr')!.querySelector('button')).toBeDisabled()
  fireEvent.click(retry); await screen.findByText('功能权限已保存。'); expect(writes).toHaveLength(2); expect(writes[0]).toEqual(writes[1]); expect(writes[1].path).toContain('/company-a/users/a/function-permissions'); await waitFor(() => expect(pending).toHaveBeenLastCalledWith(false))
})

it.each([{ user_id: 'b' }, { organization_id: 'company-b' }, { version: 1 }, { surface_mode: 'BACKEND_AND_SCREEN' }, { grants: [] }, { grants: [{ permission_code: 'sensor:update', allowed: true }, { permission_code: 'sensor:update', allowed: true }] }, { effective_permissions: [1] }])('IAM不匹配回执保持原操作，不把错误目标／权限当成功%j', async patch => {
  const writes = permissionFixture(receipt => response({ ...receipt, ...patch })); await openPermissions()
  fireEvent.change(screen.getByLabelText('可进入的界面'), { target: { value: 'SCREEN_ONLY' } }); fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '核对权限' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await screen.findByRole('button', { name: '用原操作重试权限' }); expect(writes).toHaveLength(1); expect(screen.getByRole('dialog')).toBeVisible(); expect(screen.queryByText('功能权限已保存。')).not.toBeInTheDocument()
})

it('IAM空原因在本地校验，不发请求也不锁成未知，补填后可以正常保存', async () => {
  const writes = permissionFixture(); await openPermissions(); fireEvent.change(screen.getByLabelText('传感器 · 修改'), { target: { value: 'allow' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await screen.findByText('请填写权限变更原因。'); expect(writes).toHaveLength(0); await waitFor(() => expect(screen.getByLabelText('权限变更原因')).toBeEnabled()); expect(screen.queryByRole('button', { name: '用原操作重试权限' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '现已核对原因' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' })); await screen.findByText('功能权限已保存。'); expect(writes).toHaveLength(1)
})

it('最高负责人关系提交期间向外层报告待保存，成功后解除，不改变关系写入', async () => {
  let finish!: (response: Response) => void
  const pending = vi.fn(), writes: Record<string, unknown>[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'csrf' })
    if (path.endsWith('/function-permissions')) return response({ items: [] })
    if (path.includes('/organizations?')) return response([{ organization_id: 'company', name: '授权公司' }])
    if (path.endsWith('/me')) return response({ roles: ['VIEWER'], function_access: { organization_id: 'company', is_company_permission_owner: true } })
    if (path.includes('/function-users?')) return response({ items: [{ user_id: 'next', display_name: '接任负责人', login_name: 'next' }] })
    if (path.endsWith('/permission-owners')) return response({ items: [] })
    if (init.method === 'PUT') { writes.push(JSON.parse(String(init.body))); return new Promise<Response>(resolve => { finish = resolve }) }
    return response({ items: [] })
  }))
  const view = render(<IamFunctionPermissions onPendingChange={pending} />)
  await screen.findByRole('option', { name: '授权公司' }); fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company' } }); await screen.findByText('接任负责人'); fireEvent.click(screen.getByRole('tab', { name: '公司最高负责人' })); fireEvent.change(screen.getByLabelText('任命或撤销原因'), { target: { value: '本地交接' } }); fireEvent.click(screen.getByRole('button', { name: '任命最高负责人' }))
  await waitFor(() => expect(pending).toHaveBeenLastCalledWith(true)); finish(response({ state: 'ACTIVE', user_id: 'next', organization_id: 'company', version: 1 })); await screen.findByText('公司最高负责人关系已更新；人员功能权限与资源范围分别保留。'); await waitFor(() => expect(pending).toHaveBeenLastCalledWith(false)); expect(writes).toEqual([{ client_command_id: expect.any(String), expected_version: 0, state: 'ACTIVE', reason: '本地交接' }])
  view.unmount(); expect(pending).toHaveBeenLastCalledWith(false)
})

it('公司人员延迟读取不冒充0人，切公司后旧回执不结束新公司的加载', async () => {
 const pending: Record<string,(value:Response)=>void> = {}
 vi.stubGlobal('fetch',vi.fn(async(path:string)=>{
  if(path.endsWith('/me'))return response({roles:['PLATFORM_SUPER_ADMIN']})
  if(path.endsWith('/function-permissions'))return response({items:[]})
  if(path.includes('/organizations?'))return response([{organization_id:'a',name:'A公司'},{organization_id:'b',name:'B公司'}])
  if(path.endsWith('/permission-owners'))return response({items:[]})
  if(path.includes('/function-users?'))return new Promise<Response>(resolve=>{pending[path.includes('/organizations/a/')?'a':'b']=resolve})
  throw Error(path)
 }))
 render(<IamFunctionPermissions/>);await screen.findByRole('option',{name:'A公司'})
 fireEvent.change(screen.getByLabelText('权限所属公司'),{target:{value:'a'}})
 await waitFor(()=>expect(pending.a).toBeTypeOf('function'))
 expect(screen.getByText('正在读取本公司人员…')).toBeVisible();expect(screen.queryByText('本公司暂无可管理人员')).not.toBeInTheDocument();expect(screen.queryByText(/本页 0 人/)).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'下一页'})).not.toBeInTheDocument()
 fireEvent.change(screen.getByLabelText('权限所属公司'),{target:{value:'b'}});await waitFor(()=>expect(pending.b).toBeTypeOf('function'))
 pending.a(response({items:[{user_id:'a1',display_name:'A的旧人员',organization_scopes:['a'],roles:['VIEWER']}]}))
 await waitFor(()=>expect(screen.getByText('正在读取本公司人员…')).toBeVisible());expect(screen.queryByText('A的旧人员')).not.toBeInTheDocument()
 pending.b(response({items:[{user_id:'b1',display_name:'B的人员',organization_scopes:['b'],roles:['VIEWER']}]}))
 expect(await screen.findByText('B的人员')).toBeVisible();expect(screen.queryByText('正在读取本公司人员…')).not.toBeInTheDocument();expect(screen.getByText(/本页 1 人/)).toBeVisible()
})

function ownerFixture({ unknown = false, refreshStatus = 0 }: { unknown?: boolean; refreshStatus?: number } = {}) {
  const writes: Array<{ path: string; body: unknown }> = []; let reads = 0
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'fresh' })
    if (path.endsWith('/me')) return response({ roles: ['PLATFORM_SUPER_ADMIN'] })
    if (path.endsWith('/function-permissions')) return response({ items: [] })
    if (path.includes('/organizations?')) return response([{ organization_id: 'company-a', name: '公司甲' }, { organization_id: 'company-b', name: '公司乙' }])
    if (path.includes('/function-users?')) return response({ items: [{ user_id: 'a', display_name: '张三', login_name: 'zhang' }] })
    if (path.endsWith('/permission-owners')) { reads++; if (reads > 1 && refreshStatus) return new Response(JSON.stringify({ error: { reason_code: refreshStatus === 403 ? 'ROLE_FORBIDDEN' : 'HTTP_500', message: '读取失败' } }), { status: refreshStatus, headers: { 'Content-Type': 'application/json' } }); return response({ items: [] }) }
    if (init.method === 'PUT') { const body = JSON.parse(String(init.body)); writes.push({ path, body }); if (unknown && writes.length === 1) throw new Error('回包丢失'); return response({ user_id: 'a', organization_id: 'company-a', version: 1, state: body.state }) }
    throw new Error(path)
  }))
  return { writes, reads: () => reads }
}
async function openOwners() {
  render(<IamFunctionPermissions />); await screen.findByRole('option', { name: '公司甲' })
  fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company-a' } }); await screen.findByText('张三')
  fireEvent.click(screen.getByRole('tab', { name: '公司最高负责人' })); fireEvent.change(screen.getByLabelText('任命或撤销原因'), { target: { value: '本次原始任命原因' } })
}
it.each([500, 403])('任免PUT已确认而GET%s失败时只提供重读，禁止重新发送任免', async refreshStatus => {
  const fixture = ownerFixture({ refreshStatus }); await openOwners()
  fireEvent.click(screen.getByRole('button', { name: '任命最高负责人' }))
  expect(await screen.findByText('公司最高负责人关系已更新；人员功能权限与资源范围分别保留。')).toBeVisible()
  expect(await screen.findByRole('alert')).toHaveTextContent('任免已保存')
  expect(screen.queryByRole('button', { name: '核对原任免操作' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重新读取负责人名单' }))
  await waitFor(() => expect(fixture.reads()).toBe(3)); expect(fixture.writes).toHaveLength(1)
  expect(screen.getByLabelText('权限所属公司')).toBeEnabled()
})
it('任免未知锁原公司、人员与原因，原编号原body恢复，切公司后不带旧原因', async () => {
  const fixture = ownerFixture({ unknown: true }); await openOwners()
  fireEvent.click(screen.getByRole('button', { name: '任命最高负责人' }))
  const retry = await screen.findByRole('button', { name: '核对原任免操作' })
  expect(screen.getByLabelText('权限所属公司')).toBeDisabled(); expect(screen.getByLabelText('任命或撤销原因')).toBeDisabled(); expect(screen.getByRole('tab', { name: '功能权限' })).toBeDisabled()
  fireEvent.click(retry); await screen.findByText('公司最高负责人关系已更新；人员功能权限与资源范围分别保留。')
  expect(fixture.writes).toHaveLength(2); expect(fixture.writes[0]).toEqual(fixture.writes[1])
  await waitFor(() => expect(screen.getByLabelText('权限所属公司')).toBeEnabled())
  fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company-b' } }); expect(screen.getByLabelText('任命或撤销原因')).toHaveValue('')
})
it.each([500, 403])('权限详情GET%s结束加载；500可重读、403清理敏感对象', async status => {
  permissionFixture(); const base = vi.mocked(fetch).getMockImplementation()!; let failed = true
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/users/') && path.endsWith('/function-permissions') && failed) return new Response(JSON.stringify({ error: { reason_code: status === 403 ? 'ROLE_FORBIDDEN' : 'HTTP_500', message: '权限读取失败' } }), { status, headers: { 'Content-Type': 'application/json' } })
    return base(path, init)
  }))
  render(<IamFunctionPermissions />); await screen.findByRole('option', { name: '公司甲' }); fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company-a' } })
  fireEvent.click((await screen.findByText('张三')).closest('tr')!.querySelector('button')!)
  if (status === 403) { await screen.findByText('已无权读取该人员权限。'); expect(screen.queryByRole('dialog')).not.toBeInTheDocument(); expect(screen.queryByText('张三')).not.toBeInTheDocument() }
  else { const retry = await screen.findByRole('button', { name: '重新读取当前权限' }); expect(screen.queryByText('正在读取当前权限…')).not.toBeInTheDocument(); failed = false; fireEvent.click(retry); expect(await screen.findByLabelText('可进入的界面')).toBeEnabled() }
})
it.each(['company-a', 'outside-company'])('URL公司上下文仅接受当前可管理目录：%s', async target => {
  permissionFixture(); window.history.replaceState(null, '', '/?company_id=' + target)
  render(<IamFunctionPermissions />); await screen.findByRole('option', { name: '公司甲' })
  if (target === 'company-a') { await screen.findByText('张三'); expect(screen.getByLabelText('权限所属公司')).toHaveValue('company-a'); fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company-b' } }); expect(new URL(window.location.href).searchParams.get('company_id')).toBe('company-b') }
  else expect(screen.getByLabelText('权限所属公司')).toHaveValue('')
})
it('既有单项入口限制就地标明；重新选择入口可一次替换旧覆盖', async () => {
  const writes = permissionFixture(); const base = vi.mocked(fetch).getMockImplementation()!
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    const reply = await base(path, init)
    if (path.includes('/users/') && path.endsWith('/function-permissions') && init.method !== 'PUT') {
      const body = await reply.json(); return response({ ...body.data, effective_permissions: ['surface.screen.access'], grants: [...body.data.grants, { permission_code: 'surface.backend.access', allowed: false }] })
    }
    return reply
  }))
  await openPermissions(); expect(screen.getByLabelText('可进入的界面')).toHaveValue('')
  expect(screen.getByText(/存在单项入口限制/)).toBeVisible();expect((screen.getByRole('option',{name:'现有入口有单项限制'})as HTMLOptionElement).selected).toBe(true)
  fireEvent.change(screen.getByLabelText('可进入的界面'), { target: { value: 'BACKEND_AND_SCREEN' } }); fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '恢复明确选择的入口' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await screen.findByText('功能权限已保存。'); expect(writes[0].body.grants).toEqual([{ permission_code: 'telemetry:read', allowed: false }, { permission_code: 'surface.backend.access', allowed: true }, { permission_code: 'surface.screen.access', allowed: true }])
})
it.each(['permission', 'owner'])('首次%s PUT403清受限资料与活动草稿', async kind => {
  permissionFixture(); const base = vi.mocked(fetch).getMockImplementation()!
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => init.method === 'PUT' ? new Response(JSON.stringify({ error: { reason_code: 'SCOPE_FORBIDDEN', message: '已撤权' } }), { status: 403 }) : base(path, init)))
  if (kind === 'permission') { await openPermissions(); fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '敏感草稿' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument()) }
  else { await openOwners(); fireEvent.click(screen.getAllByRole('button', { name: '任命最高负责人' })[0]); await screen.findByText(/任免权限已失效/) }
  expect(screen.queryByText('张三')).not.toBeInTheDocument(); expect(screen.queryByText('李四')).not.toBeInTheDocument(); expect(screen.queryByDisplayValue('敏感草稿')).not.toBeInTheDocument()
})
it('权限未知后PUT403隐藏资料，原操作者真实核验后仍按原UUID/body恢复', async () => {
  let writes = 0, denied = false; const bodies: string[] = []
  permissionFixture(); const base = vi.mocked(fetch).getMockImplementation()!
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/me')) return response({ user_id: 'original-actor', roles: ['PLATFORM_SUPER_ADMIN'] })
    if (init.method === 'PUT') { bodies.push(String(init.body)); writes++; if (writes === 1) throw Error('连接丢失'); if (writes === 2) { denied = true; return new Response(JSON.stringify({ error: { reason_code: 'SCOPE_FORBIDDEN' } }), { status: 403 }) } }
    if (denied && init.method !== 'PUT' && path.includes('/users/')) denied = false
    return base(path, init)
  }))
  await openPermissions(); fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '原敏感原因' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' })); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试权限' }))
  const authorize = await screen.findByRole('button', { name: '重新核验原操作权限' }); expect(screen.queryByText('张三')).not.toBeInTheDocument(); expect(screen.queryByDisplayValue('原敏感原因')).not.toBeInTheDocument(); expect(screen.getByLabelText('权限所属公司')).toBeDisabled()
  fireEvent.click(authorize); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试权限' })); await screen.findByText('功能权限已保存。'); expect(bodies).toHaveLength(3); expect(new Set(bodies).size).toBe(1)
})
it('任免未知后PUT403隐藏名单，重新核验后保留原任免UUID和body', async () => {
  let writes = 0; const bodies: string[] = []
  const fixture = ownerFixture(); const base = vi.mocked(fetch).getMockImplementation()!
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/me')) return response({ user_id: 'original-actor', roles: ['PLATFORM_SUPER_ADMIN'] })
    if (init.method === 'PUT') { bodies.push(String(init.body)); if (++writes === 1) throw Error('连接丢失'); if (writes === 2) return new Response(JSON.stringify({ error: { reason_code: 'SCOPE_FORBIDDEN' } }), { status: 403 }) }
    return base(path, init)
  }))
  await openOwners(); fireEvent.click(screen.getByRole('button', { name: '任命最高负责人' })); fireEvent.click(await screen.findByRole('button', { name: '核对原任免操作' }))
  const authorize = await screen.findByRole('button', { name: '重新核验任免权限' }); expect(screen.queryByText('张三')).not.toBeInTheDocument(); expect(screen.getByLabelText('任命或撤销原因')).toHaveValue(''); expect(screen.getByLabelText('权限所属公司')).toBeDisabled()
  fireEvent.click(authorize); fireEvent.click(await screen.findByRole('button', { name: '核对原任免操作' })); await screen.findByText('公司最高负责人关系已更新；人员功能权限与资源范围分别保留。'); expect(new Set(bodies).size).toBe(1); expect(fixture.writes).toHaveLength(1)
})
it('任免PUT成功但名单GET200畸形仍只重读，不崩溃或误称写入失败', async () => {
  const fixture = ownerFixture(); const base = vi.mocked(fetch).getMockImplementation()!; let reads = 0
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.endsWith('/permission-owners') && ++reads > 1 ? response({}) : base(path, init)))
  await openOwners(); fireEvent.click(screen.getByRole('button', { name: '任命最高负责人' })); await screen.findByText('公司最高负责人关系已更新；人员功能权限与资源范围分别保留。'); expect(await screen.findByRole('alert')).toHaveTextContent('任免已保存'); expect(screen.getByRole('button', { name: '重新读取负责人名单' })).toBeEnabled(); expect(fixture.writes).toHaveLength(1)
})
it('服务端查询与游标翻页只读当前页，筛选排序均回第一页', async () => {
  const reads: string[] = []; permissionFixture(); const base = vi.mocked(fetch).getMockImplementation()!
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/function-users?')) { reads.push(path); const query = new URL(path, 'http://localhost').searchParams; return response({ items: [{ user_id: query.has('cursor') ? 'next' : 'first', display_name: query.has('cursor') ? '下一页人员' : '首页人员' }], has_more: !query.has('cursor'), next_cursor: query.has('cursor') ? null : 'second' }) }
    return base(path, init)
  }))
  render(<IamFunctionPermissions />); await screen.findByRole('option', { name: '公司甲' }); fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company-a' } }); await screen.findByText('首页人员'); expect(reads).toHaveLength(1); expect(reads[0]).toContain('sort=name')
  fireEvent.click(screen.getByRole('button', { name: '下一页' })); await screen.findByText('下一页人员'); expect(reads.at(-1)).toContain('cursor=second'); expect(screen.queryByText('首页人员')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('搜索本公司人员'), { target: { value: '张' } }); await screen.findByText('首页人员'); expect(reads.at(-1)).toContain('q=%E5%BC%A0'); expect(reads.at(-1)).not.toContain('cursor=')
  fireEvent.change(screen.getByLabelText('账号状态筛选'), { target: { value: 'ACTIVE' } }); await waitFor(() => expect(reads.at(-1)).toContain('status=ACTIVE'))
  fireEvent.change(screen.getByLabelText('后台角色筛选'), { target: { value: 'VIEWER' } }); await waitFor(() => expect(reads.at(-1)).toContain('role_code=VIEWER'))
  fireEvent.change(screen.getByLabelText('公司人员排序'), { target: { value: '-created_at' } }); await waitFor(() => expect(reads.at(-1)).toContain('sort=-created_at')); expect(reads.at(-1)).not.toContain('cursor=')
})
it('服务端筛选失败不显示0人或沿用旧列表，重选筛选后恢复当前页', async () => {
  permissionFixture(); const base = vi.mocked(fetch).getMockImplementation()!
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.includes('/function-users?') && path.includes('q=') ? new Response(JSON.stringify({ error: { reason_code: 'HTTP_500', message: '查询失败' } }), { status: 500 }) : base(path, init)))
  render(<IamFunctionPermissions />); await screen.findByRole('option', { name: '公司甲' }); fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company-a' } }); await screen.findByText('张三')
  fireEvent.change(screen.getByLabelText('搜索本公司人员'), { target: { value: '失败查询' } }); await screen.findByRole('alert'); expect(screen.queryByText('张三')).not.toBeInTheDocument(); expect(screen.queryByText('本公司暂无可管理人员')).not.toBeInTheDocument(); expect(screen.queryByText(/本页 0 人/)).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('搜索本公司人员'), { target: { value: '' } }); expect(await screen.findByText('张三')).toBeVisible()
})
it('未知权限操作重新授权时换操作者不重放原命令', async () => {
  let actor = 'original', writes = 0; permissionFixture(); const base = vi.mocked(fetch).getMockImplementation()!
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/me')) return response({ user_id: actor, roles: ['PLATFORM_SUPER_ADMIN'] })
    if (init.method === 'PUT') { if (++writes === 1) throw Error('连接丢失'); return new Response(JSON.stringify({ error: { reason_code: 'SCOPE_FORBIDDEN' } }), { status: 403 }) }
    return base(path, init)
  }))
  await openPermissions(); fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '原原因' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' })); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试权限' })); const verify = await screen.findByRole('button', { name: '重新核验原操作权限' })
  actor = 'another-actor'; fireEvent.click(verify); await screen.findByText('请由原操作者重新登录后核对，不能换账号重放。'); expect(writes).toBe(2); expect(screen.getByLabelText('权限所属公司')).toBeDisabled(); expect(screen.queryByDisplayValue('原原因')).not.toBeInTheDocument()
})
it('后台最高身份跳转仅在获准公司目录按people_user_id定位，并打开最高分区，不自动任免', async () => {
  const reads: string[] = []; const fixture = ownerFixture(); const base = vi.mocked(fetch).getMockImplementation()!
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => { if (path.includes('/function-users?')) reads.push(path); return base(path, init) }))
  window.history.replaceState(null, '', '/?company_id=company-a&people_user_id=a&people_owner_view=1')
  render(<IamFunctionPermissions />); await screen.findByText('张三')
  expect(screen.getByLabelText('权限所属公司')).toHaveValue('company-a'); expect(reads[0]).toContain('q=a'); expect(screen.getByLabelText('任命或撤销原因')).toHaveValue(''); expect(screen.getByRole('button', { name: '任命最高负责人' })).toBeDisabled(); expect(fixture.writes).toHaveLength(0)
  fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company-b' } }); expect(new URL(window.location.href).searchParams.get('people_user_id')).toBeNull()
})
it('平台最高目标只读展示强制全权，不提供无效SCREEN_ONLY或deny编辑',async()=>{
 permissionFixture(); const base=vi.mocked(fetch).getMockImplementation()!; vi.stubGlobal('fetch',vi.fn(async(path:string,init:RequestInit={})=>path.includes('/function-users?')?response({items:[{user_id:'a',display_name:'平台最高',roles:['PLATFORM_SUPER_ADMIN']}]}):base(path,init)))
 render(<IamFunctionPermissions/>); await screen.findByRole('option',{name:'公司甲'}); fireEvent.change(screen.getByLabelText('权限所属公司'),{target:{value:'company-a'}}); fireEvent.click((await screen.findByText('平台最高')).closest('tr')!.querySelector('button')!); await screen.findByText(/普通功能覆盖不限制平台最高身份/); expect(screen.queryByLabelText('可进入的界面')).not.toBeInTheDocument(); expect(screen.queryByRole('button',{name:'保存功能权限'})).not.toBeInTheDocument()
})
it('原最高绑定不在当前function-users页仍独立可撤，不混进普通功能候选',async()=>{
 const writes:unknown[]=[]; const fixture=ownerFixture(); const base=vi.mocked(fetch).getMockImplementation()!; vi.stubGlobal('fetch',vi.fn(async(path:string,init:RequestInit={})=>{
  if(path.endsWith('/permission-owners'))return response({items:[{user_id:'ghost',display_name:'原绑定账号',state:'ACTIVE',version:3}]})
  if(init.method==='PUT'){writes.push(JSON.parse(String(init.body)));return response({user_id:'ghost',organization_id:'company-a',state:'REVOKED',version:4})}
  return base(path,init)
 })); await openOwners(); expect(screen.getByText('原绑定账号')).toBeVisible(); fireEvent.click(screen.getByRole('button',{name:'撤销原最高任命'})); await screen.findByText('公司最高负责人关系已更新；人员功能权限与资源范围分别保留。'); expect(writes).toEqual([{expected_version:3,state:'REVOKED',reason:'本次原始任命原因',client_command_id:expect.any(String)}]); expect(fixture.writes).toHaveLength(0)
})

it('自身最高撤销确认后立即清本地最高缓存和名单，不用旧读取重显受限人员', async () => {
 let revoked=false
 vi.stubGlobal('fetch',vi.fn(async(path:string,init:RequestInit={})=>{
  if(path.endsWith('/auth/session/bootstrap'))return response({csrf_token:'csrf'})
  if(path.endsWith('/function-permissions'))return response({items:[]})
  if(path.includes('/organizations?'))return response([{organization_id:'company',name:'授权公司'}])
  if(path.endsWith('/me'))return response({user_id:'self',roles:['VIEWER'],function_access:{organization_id:'company',is_company_permission_owner:true}})
  if(init.method==='PUT'){revoked=true;return response({state:'REVOKED',user_id:'self',organization_id:'company',version:2})}
  if(path.includes('/function-users?'))return response({items:[{user_id:'self',display_name:'本人最高',login_name:'self'}]})
  if(path.endsWith('/permission-owners')){if(revoked)throw Error('撤销后不应继续取受限名单');return response({items:[{user_id:'self',state:'ACTIVE',version:1}]})}
  throw Error(path)
 }))
 render(<IamFunctionPermissions/>);await screen.findByRole('option',{name:'授权公司'});fireEvent.change(screen.getByLabelText('权限所属公司'),{target:{value:'company'}});await screen.findByText('本人最高');fireEvent.click(screen.getByRole('tab',{name:'公司最高负责人'}));fireEvent.change(screen.getByLabelText('任命或撤销原因'),{target:{value:'已有接任者后撤本人'}});fireEvent.click(screen.getByRole('button',{name:'撤销最高负责人'}));await screen.findByText('公司最高负责人关系已更新；人员功能权限与资源范围分别保留。');expect(screen.queryByText('当前为本公司最高负责人')).not.toBeInTheDocument();expect(screen.queryByText('本人最高')).not.toBeInTheDocument();expect(screen.queryByRole('option',{name:'授权公司'})).not.toBeInTheDocument()
})

it('禁用角色继承且无有效入口时默认占位，正常明确选择Full才写两条入口且不改inherit',async()=>{
 const writes=permissionFixture(receipt=>response({...receipt,inherit_role_permissions:false,effective_permissions:['surface.backend.access','surface.screen.access']}));const base=vi.mocked(fetch).getMockImplementation()!;vi.stubGlobal('fetch',vi.fn(async(path:string,init:RequestInit={})=>{const reply=await base(path,init);if(path.includes('/users/')&&path.endsWith('/function-permissions')&&init.method!=='PUT'){const body=await reply.json();return response({...body.data,inherit_role_permissions:false,grants:[],effective_permissions:[],surface_mode:'BACKEND_AND_SCREEN'})}return reply}));await openPermissions();const select=screen.getByLabelText('可进入的界面');expect(select).toHaveValue('');expect((screen.getByRole('option',{name:'尚未开通，请选择'})as HTMLOptionElement).selected).toBe(true);expect(writes).toHaveLength(0);fireEvent.change(select,{target:{value:'BACKEND_AND_SCREEN'}});fireEvent.change(screen.getByLabelText('权限变更原因'),{target:{value:'明确开通后台与大屏入口'}});fireEvent.click(screen.getByRole('button',{name:'保存功能权限'}));await screen.findByText('功能权限已保存。');expect(writes).toHaveLength(1);expect(writes[0].body.grants).toEqual([{permission_code:'surface.backend.access',allowed:true},{permission_code:'surface.screen.access',allowed:true}]);expect(writes[0].body).not.toHaveProperty('inherit_role_permissions');expect(writes[0].body.surface_mode).toBe('BACKEND_AND_SCREEN')
})
