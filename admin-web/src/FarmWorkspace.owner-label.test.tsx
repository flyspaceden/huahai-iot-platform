import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'

const company = '10000000-0000-4000-8000-000000000001'
const owner = { membership_id: 'owner-member', organization_id: company, user_id: 'owner-user', display_name: '曾尉峰', is_company_permission_owner: true, role_code: 'FARMER', scope_mode: 'SCOPED', status: 'ACTIVE', version: 1 }
const ordinary = { membership_id: 'ordinary-member', organization_id: company, user_id: 'ordinary-user', display_name: '普通测试成员', is_company_permission_owner: false, role_code: 'FARMER', scope_mode: 'SCOPED', status: 'ACTIVE', version: 1 }
const response = (value: unknown) => new Response(JSON.stringify({ data: value }), { status: 200, headers: { 'Content-Type': 'application/json' } })

it('公司最高列表和详情显示中文最高身份与全部范围，普通成员和原始编辑值保持原合同', async () => {
  sessionStorage.clear()
  const writes: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    const method = init.method ?? 'GET'
    if (method !== 'GET') writes.push(method + ':' + path)
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'synthetic-csrf' })
    if (path.split('?')[0].endsWith('/me/companies')) return response({ items: [{ organization_id: company, name: '标注测试公司' }], has_more: false })
    if (path.endsWith('/bootstrap')) return response({ organization: { organization_id: company, name: '标注测试公司' }, member: { user_id: 'admin', role_code: 'FARMER', scope_mode: 'SCOPED', is_company_permission_owner: true, permissions: ['members.read', 'members.permission_manage', 'members.update'] }, stations: [], groups: [], units: [], species: [], warehouses: [], feed_products: [], feed_lots: [], capabilities: {}, business_timezones: {} })
    if (path.endsWith('/members')) return response({ items: [owner, ordinary], has_more: false })
    if (path.endsWith('/members/owner-member/company-owner')) return response({ membership_id: owner.membership_id, user_id: owner.user_id, version: 1, member_version: 1, state: 'ACTIVE', is_company_permission_owner: true, appointment_kind: 'WECHAT', can_manage_appointment: false, can_manage_profile: false })
    if (path.endsWith('/members/owner-member')) return response(owner)
    if (path.endsWith('/members/ordinary-member')) return response(ordinary)
    return response({ items: [], has_more: false })
  }))
  try {
    render(<FarmWorkspace />)
    await screen.findByRole('option', { name: '标注测试公司' })
    fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
    await screen.findByRole('navigation', { name: '生产管理分区' })
    fireEvent.click(screen.getByRole('button', { name: '公司与成员' }))
    const table = await screen.findByRole('table', { name: '公司成员' })
    const ownerRow = within(table).getByText('曾尉峰').closest('tr')!
    expect(within(ownerRow).getByRole('cell', { name: '公司总管理员' })).toBeVisible()
    expect(within(ownerRow).getByRole('cell', { name: '公司全部范围' })).toBeVisible()
    const ordinaryRow = within(table).getByText('普通测试成员').closest('tr')!
    expect(within(ordinaryRow).getByRole('cell', { name: '成员' })).toBeVisible()
    expect(within(ordinaryRow).getByRole('cell', { name: '按授权范围' })).toBeVisible()
    expect(within(table).queryByText('is_company_permission_owner')).not.toBeInTheDocument()
    fireEvent.click(within(ownerRow).getByRole('button', { name: '查看详情' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).queryByText('is_company_permission_owner')).not.toBeInTheDocument()
    expect(within(dialog).getAllByText('公司总管理员').length).toBeGreaterThan(0)
    expect(within(dialog).getByText('公司全部范围')).toBeVisible()
    expect(within(dialog).queryByRole('button', { name: '保存成员职责' })).not.toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: '关闭编辑' }))
    fireEvent.click(within(ordinaryRow).getByRole('button', { name: '查看详情' }))
    const ordinaryDialog = await screen.findByRole('dialog')
    fireEvent.click(within(ordinaryDialog).getByRole('button', { name: '保存成员职责' }))
    expect(await screen.findByLabelText('公司职责')).toHaveValue('FARMER')
    expect(screen.getByLabelText('授权模式')).toHaveValue('SCOPED')
    expect(owner.role_code).toBe('FARMER')
    expect(owner.scope_mode).toBe('SCOPED')
    expect(writes.filter(value => value.includes('/members/'))).toEqual([])
  } finally { cleanup(); vi.unstubAllGlobals() }
})
