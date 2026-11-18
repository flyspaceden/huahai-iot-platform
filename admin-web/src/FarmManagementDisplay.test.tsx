import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'

const company = '10000000-0000-4000-8000-000000000092'
const response = (data: unknown) => new Response(JSON.stringify({ data }), { headers: { 'Content-Type': 'application/json' } })
afterEach(() => vi.unstubAllGlobals())
it.each([403, 500])('公司目录失败%s保留失败，只有身份拒绝给出身份核对指引', async status => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: { reason_code: status === 403 ? 'SCOPE_FORBIDDEN' : 'SERVICE_UNAVAILABLE', message: 'failure' } }), { status, headers: { 'Content-Type': 'application/json' } })))
  render(<FarmWorkspace />)
  const alert = await screen.findByRole('alert')
  if (status === 403) expect(alert).toHaveTextContent('当前身份暂不能读取公司目录，请联系公司负责人或平台管理员核对。')
  else expect(alert).not.toHaveTextContent('公司负责人或平台管理员')
  expect(screen.getByLabelText('当前公司')).toBeDisabled()
  expect(screen.queryByRole('navigation', { name: '生产管理分区' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '刷新工作台' })).toBeEnabled()
})

it('成员状态中文用于列表及搜索/详情，真实ACTIVE仍对应停用操作', async () => {
  const member = { membership_id: 'member-a', user_id: 'user-a', organization_id: company, display_name: '成员甲', status: 'ACTIVE', role_code: 'FARMER', scope_mode: 'SCOPED', version: 1 }
  vi.stubGlobal('fetch', vi.fn(async (input: string) => {
    const path = String(input)
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'fixture-csrf' })
    if (path.split('?')[0].endsWith('/me/companies')) return response({ items: [{ organization_id: company, name: '管理显示验收公司' }], has_more: false })
    if (path.endsWith('/auth/company-context')) return response({ access_token: 'fixture-context' })
    if (path.endsWith('/bootstrap')) return response({ organization: { organization_id: company, name: '管理显示验收公司' }, member: { user_id: 'owner', role_code: 'FARMER', scope_mode: 'ALL_COMPANY', is_company_permission_owner: true, permissions: ['members.read', 'members.permission_manage', 'members.update'] }, stations: [], groups: [], units: [], species: [], warehouses: [], feed_products: [], feed_lots: [], capabilities: {}, business_timezones: {} })
    if (path.endsWith('/members/member-a')) return response(member)
    if (/\/members(?:\?|$)/.test(path)) return response({ items: [member, { ...member, membership_id: 'member-b', user_id: 'user-b', display_name: '成员乙', status: 'SUSPENDED' }], has_more: false })
    return response({ items: [], has_more: false })
  }))
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '管理显示验收公司' })
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  fireEvent.click(await screen.findByRole('button', { name: '公司与成员' }))
  const table = await screen.findByRole('table', { name: '公司成员' })
  expect(await within(table).findByText('有效', { exact: true })).toBeVisible()
  expect(within(table).getByText('已停用', { exact: true })).toBeVisible()
  const section = screen.getByRole('region', { name: '公司成员' })
  fireEvent.change(within(section).getByRole('searchbox'), { target: { value: '有效' } })
  expect(within(table).getAllByRole('row')).toHaveLength(2)
  fireEvent.click(within(table).getByRole('button', { name: '查看详情' }))
  const detail = within(await screen.findByRole('dialog', { name: '成员设置：成员甲' }))
  expect(detail.getByText('有效', { exact: true })).toBeVisible()
  await waitFor(() => expect(detail.getByRole('button', { name: '停用成员' })).toBeEnabled())
  expect(detail.queryByRole('button', { name: '恢复成员' })).not.toBeInTheDocument()
})
