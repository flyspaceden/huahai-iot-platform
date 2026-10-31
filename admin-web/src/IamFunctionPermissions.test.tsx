import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import IamFunctionPermissions from './IamFunctionPermissions'
vi.mock('./api', () => ({ adminApi: { mode: 'api' } }))
const response = (data: unknown) => new Response(JSON.stringify({ data }), { headers: { 'Content-Type': 'application/json' } })
afterEach(() => vi.unstubAllGlobals())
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
  expect(writes[0].body).toMatchObject({ expected_version: 1, surface_mode: 'SCREEN_ONLY', reason: '仅调整本公司目标用户', grants: [{ permission_code: 'telemetry:read', allowed: false }, { permission_code: 'sensor:update', allowed: true }] })
  await screen.findByText('功能权限已保存；实际可用资源仍以公司和基地范围为准。')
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
      return response({ state: body.state })
    }
    return response({ items: [] })
  }))
  render(<IamFunctionPermissions />)
  await screen.findByRole('option', { name: '授权公司' })
  fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company' } })
  await screen.findByText('接任负责人')
  fireEvent.click(screen.getByRole('button', { name: '公司最高负责人' }))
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
  fireEvent.keyDown(document, { key: 'Escape' }); expect(screen.getByRole('dialog')).toBeVisible(); expect(screen.getByText('李四').closest('tr')!.querySelector('button')).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '放弃未保存权限' })); expect(screen.getByLabelText('可进入的界面')).toHaveValue('BACKEND_AND_SCREEN'); expect(screen.getByLabelText('权限变更原因')).toHaveValue(''); expect(screen.getByLabelText('传感器 · 修改')).toHaveValue('baseline'); expect(screen.getByLabelText('权限所属公司')).toBeEnabled(); expect(writes).toHaveLength(0)
  fireEvent.click(screen.getByRole('button', { name: '关闭编辑' })); expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('IAM未知权限写入不能ESC或换公司／人员，界面和原因冻结，重试仍是原body及UUID', async () => {
  const pending = vi.fn(), writes = permissionFixture((receipt, attempt) => { if (attempt === 1) throw new Error('连接中断'); return response(receipt) }); await openPermissions(pending)
  fireEvent.change(screen.getByLabelText('可进入的界面'), { target: { value: 'SCREEN_ONLY' } }); fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '原始操作原因' } }); fireEvent.change(screen.getByLabelText('传感器 · 修改'), { target: { value: 'allow' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试权限' }); expect(pending).toHaveBeenLastCalledWith(true)
  expect(screen.getByLabelText('可进入的界面')).toBeDisabled(); expect(screen.getByLabelText('权限变更原因')).toBeDisabled(); expect(screen.getByRole('button', { name: '放弃未保存权限' })).toBeDisabled(); expect(screen.getByLabelText('权限所属公司')).toBeDisabled()
  fireEvent.keyDown(document, { key: 'Escape' }); expect(screen.getByRole('dialog')).toBeVisible(); expect(screen.getByText('李四').closest('tr')!.querySelector('button')).toBeDisabled()
  fireEvent.click(retry); await screen.findByText('功能权限已保存；实际可用资源仍以公司和基地范围为准。'); expect(writes).toHaveLength(2); expect(writes[0]).toEqual(writes[1]); expect(writes[1].path).toContain('/company-a/users/a/function-permissions'); await waitFor(() => expect(pending).toHaveBeenLastCalledWith(false))
})

it.each([{ user_id: 'b' }, { organization_id: 'company-b' }, { version: 1 }, { surface_mode: 'BACKEND_AND_SCREEN' }, { grants: [] }, { grants: [{ permission_code: 'sensor:update', allowed: true }, { permission_code: 'sensor:update', allowed: true }] }, { effective_permissions: [1] }])('IAM不匹配回执保持原操作，不把错误目标／权限当成功%j', async patch => {
  const writes = permissionFixture(receipt => response({ ...receipt, ...patch })); await openPermissions()
  fireEvent.change(screen.getByLabelText('可进入的界面'), { target: { value: 'SCREEN_ONLY' } }); fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '核对权限' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await screen.findByRole('button', { name: '用原操作重试权限' }); expect(writes).toHaveLength(1); expect(screen.getByRole('dialog')).toBeVisible(); expect(screen.queryByText('功能权限已保存；实际可用资源仍以公司和基地范围为准。')).not.toBeInTheDocument()
})

it('IAM空原因在本地校验，不发请求也不锁成未知，补填后可以正常保存', async () => {
  const writes = permissionFixture(); await openPermissions(); fireEvent.change(screen.getByLabelText('传感器 · 修改'), { target: { value: 'allow' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await screen.findByText('请填写权限变更原因。'); expect(writes).toHaveLength(0); await waitFor(() => expect(screen.getByLabelText('权限变更原因')).toBeEnabled()); expect(screen.queryByRole('button', { name: '用原操作重试权限' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '现已核对原因' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' })); await screen.findByText('功能权限已保存；实际可用资源仍以公司和基地范围为准。'); expect(writes).toHaveLength(1)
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
  await screen.findByRole('option', { name: '授权公司' }); fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company' } }); await screen.findByText('接任负责人'); fireEvent.click(screen.getByRole('button', { name: '公司最高负责人' })); fireEvent.change(screen.getByLabelText('任命或撤销原因'), { target: { value: '本地交接' } }); fireEvent.click(screen.getByRole('button', { name: '任命最高负责人' }))
  await waitFor(() => expect(pending).toHaveBeenLastCalledWith(true)); finish(response({ state: 'ACTIVE' })); await screen.findByText('公司最高负责人关系已更新；人员功能权限与资源范围分别保留。'); await waitFor(() => expect(pending).toHaveBeenLastCalledWith(false)); expect(writes).toEqual([{ client_command_id: expect.any(String), expected_version: 0, state: 'ACTIVE', reason: '本地交接' }])
  view.unmount(); expect(pending).toHaveBeenLastCalledWith(false)
})
