import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import IamFunctionPermissions from './IamFunctionPermissions'
vi.mock('./api', () => ({ adminApi: { mode: 'api' } }))
const response = (data: unknown) => new Response(JSON.stringify({ data }), { headers: { 'Content-Type': 'application/json' } })
afterEach(() => vi.unstubAllGlobals())
it('按公司选择人员，保存大屏限制和具体动作且保留未编辑的禁止项', async () => {
  const writes: Array<{ path: string; body: Record<string, unknown> }> = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/me')) return response({ roles: ['PLATFORM_SUPER_ADMIN'] })
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'fresh' })
    if (path.endsWith('/function-permissions') && !path.includes('/organizations/')) return response({ items: [{ code: 'sensor:update', group: 'sensor', label: '传感器 · 修改' }, { code: 'telemetry:read', group: 'telemetry', label: '遥测 · 查看' }] })
    if (path.includes('/organizations?')) return response([{ organization_id: 'company-a', name: '公司甲' }, { organization_id: 'company-b', name: '公司乙' }])
    if (path.includes('/function-users?')) return response({ items: [{ user_id: 'a', display_name: '张三', login_name: 'zhang', organization_scopes: ['company-a'], roles: ['VIEWER'] }] })
    if (path.endsWith('/permission-owners')) return response({ items: [] })
    if (path.includes('/users?')) return response([{ user_id: 'a', display_name: '张三', login_name: 'zhang', organization_scopes: ['company-a'], roles: ['VIEWER'] }, { user_id: 'b', display_name: '李四', login_name: 'li', organization_scopes: ['company-b'], roles: ['VIEWER'] }])
    const state = { user_id: 'a', organization_id: 'company-a', version: 1, grants: [{ permission_code: 'telemetry:read', allowed: false }], effective_permissions: [], surface_mode: 'BACKEND_AND_SCREEN' }
    if (init.method === 'PUT') writes.push({ path, body: JSON.parse(String(init.body)) })
    return response(state)
  }))
  render(<IamFunctionPermissions />)
  await screen.findByRole('option', { name: '公司甲' })
  fireEvent.change(screen.getByLabelText('权限所属公司'), { target: { value: 'company-a' } })
  expect(await screen.findByText('张三')).toBeVisible()
  expect(screen.queryByText('李四')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '查看功能权限' }))
  fireEvent.change(await screen.findByLabelText('可进入的界面'), { target: { value: 'SCREEN_ONLY' } })
  fireEvent.change(screen.getByLabelText('传感器 · 修改'), { target: { value: 'allow' } })
  fireEvent.change(screen.getByLabelText('权限变更原因'), { target: { value: '仅调整本公司目标用户' } })
  fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await waitFor(() => expect(writes).toHaveLength(1))
  expect(writes[0].path).toBe('/api/iot/admin/v1/organizations/company-a/users/a/function-permissions')
  expect(writes[0].body).toMatchObject({ expected_version: 1, surface_mode: 'SCREEN_ONLY', reason: '仅调整本公司目标用户', grants: [{ permission_code: 'telemetry:read', allowed: false }, { permission_code: 'sensor:update', allowed: true }] })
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
