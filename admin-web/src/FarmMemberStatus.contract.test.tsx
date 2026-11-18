import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'

const company = '10000000-0000-4000-8000-000000000094'
const response = (data: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data } : { error: data }), { status, headers: { 'Content-Type': 'application/json' } })

function statusFixture(initialStatus: 'ACTIVE' | 'SUSPENDED', owner = true, responsibilities = false, linked = false) {
  let status = initialStatus, version = 1
  const writes: Array<Record<string, unknown>> = []
  const member = () => ({ organization_id: company, membership_id: 'staff', display_name: '养殖员工', role_code: 'FARMER', scope_mode: 'SCOPED', status, version,...(linked?{admin_user_id:'existing-iam-account'}:{}) })
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    const clean = String(input).split('?')[0]
    if (clean.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'synthetic-only' })
    if (clean.endsWith('/me/companies')) return response({ items: [{ organization_id: company, name: '成员状态验收公司' }], has_more: false })
    if (clean.endsWith('/auth/company-context')) return response({ access_token: 'synthetic-only' })
    if (clean.endsWith('/bootstrap')) return response({ organization: { organization_id: company, name: '成员状态验收公司' }, member: { user_id: 'actor', role_code: owner ? 'FARMER' : 'COMPANY_ADMIN', scope_mode: 'ALL', is_reviewer: false, is_company_permission_owner: owner, permissions: ['members.read', 'members.update', 'members.permission_manage',...(responsibilities?['members.responsibility_manage']:[])] }, stations: [], groups: [], units: [], species: [], warehouses: [], feed_products: [], feed_lots: [], capabilities: {}, business_timezones: {} })
    if (clean.endsWith('/members')) return response({ items: [member()], has_more: false })
    if (clean.endsWith('/members/staff/company-owner')) return response({ membership_id: 'staff', user_id: 'staff-user', version: 0, member_version: version, state: 'REVOKED', is_company_permission_owner: false, appointment_kind: 'WECHAT', can_manage_appointment: owner, can_manage_profile: false })
    if (clean.endsWith('/members/staff/scopes')) return response({ items: [], has_more: false })
    if (clean.endsWith('/members/staff') && init.method === 'PATCH') {
      const body = JSON.parse(String(init.body)); writes.push(body)
      // 与现有 MemberPatch 的 extra=forbid、允许字段及版本规则一致。
      if (!owner || Object.keys(body).some(key => !['client_command_id', 'expected_version', 'status'].includes(key)) || body.expected_version !== version) return response({ reason_code: 'VALIDATION_FAILED', message: '成员状态请求字段不正确。' }, 422)
      status = body.status; version++
      return response(member())
    }
    if (clean.endsWith('/members/staff')) return response(member())
    return response({ items: [], has_more: false })
  }))
  return { writes, get status() { return status }, get version() { return version } }
}

beforeEach(() => sessionStorage.clear())
afterEach(() => vi.unstubAllGlobals())
async function openCompany() {
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '成员状态验收公司' })
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  fireEvent.click(await screen.findByRole('button', { name: '公司与成员' }))
}
async function openMember() {
  await openCompany()
  fireEvent.click(await within(screen.getByRole('region', { name: '公司成员' })).findByRole('button', { name: '查看与设置' }))
  return within(await screen.findByRole('dialog', { name: '成员设置：养殖员工' }))
}

it.each(['ACTIVE', 'SUSPENDED'] as const)('最高负责人%s状态操作只发合法字段，成功回执后显示新状态', async initialStatus => {
  const f = statusFixture(initialStatus); const detail = await openMember()
  const title = initialStatus === 'ACTIVE' ? '停用成员' : '恢复成员'
  fireEvent.click(detail.getByRole('button', { name: title }))
  const dialog = within(screen.getByRole('dialog', { name: title }))
  expect(dialog.queryByLabelText('更正／撤销原因')).not.toBeInTheDocument()
  fireEvent.click(dialog.getByRole('button', { name: title }))
  await waitFor(() => expect(f.writes).toHaveLength(1))
  expect(Object.keys(f.writes[0]).sort()).toEqual(['client_command_id', 'expected_version', 'status'])
  expect(f.writes[0]).toMatchObject({ expected_version: 1, status: initialStatus === 'ACTIVE' ? 'SUSPENDED' : 'ACTIVE' })
  expect(f.writes[0].client_command_id).toBeTruthy()
  await waitFor(() => expect(screen.queryByRole('dialog', { name: title })).not.toBeInTheDocument())
  expect(f.status).toBe(initialStatus === 'ACTIVE' ? 'SUSPENDED' : 'ACTIVE'); expect(f.version).toBe(2)
  const latest = within(await screen.findByRole('dialog', { name: '成员设置：养殖员工' }))
  expect(latest.getByRole('button', { name: initialStatus === 'ACTIVE' ? '恢复成员' : '停用成员' })).toBeEnabled()
})

it('普通业务管理员即便带成员权限代码，也不能操作最高负责人专属的停用和恢复入口', async () => {
  const f = statusFixture('ACTIVE', false); await openCompany()
  expect(screen.queryByRole('region', { name: '公司成员' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '停用成员' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '恢复成员' })).not.toBeInTheDocument()
  expect(f.writes).toHaveLength(0)
})

it('成员日常职责设置默认可见，最高任免收在更多操作且展开仍使用原入口', async () => {
  const f=statusFixture('ACTIVE'); const detail=await openMember()
  expect(detail.getByRole('button',{name:'设置职责与工作范围'})).toBeVisible()
  const appointment=await detail.findByRole('button',{name:'任命公司总管理员',hidden:true})
  const more=detail.getByText('更多操作').closest('details')!
  expect(more).not.toHaveAttribute('open');expect(appointment).not.toBeVisible();expect(more).toContainElement(appointment)
  fireEvent.click(detail.getByText('更多操作'));expect(appointment).toBeVisible();fireEvent.click(appointment)
  expect(screen.getByRole('dialog',{name:'任命公司总管理员'})).toBeVisible();expect(f.writes).toHaveLength(0)
})

it('停用成员详情不挂个人塘分配，但职责与范围预设仍可编辑',async()=>{
 statusFixture('SUSPENDED',true,true);const detail=await openMember();expect(detail.getByRole('button',{name:'设置职责与工作范围'})).toBeVisible();expect(detail.queryByText('亲自负责的塘口（不改变可访问范围）')).not.toBeInTheDocument();expect(vi.mocked(fetch).mock.calls.some(([path])=>String(path).includes('/responsibility-resources'))).toBe(false)
})

it('关联后台账号的成员恢复只提示核对独立IAM范围入口，不自动发授权请求',async()=>{
 const f=statusFixture('SUSPENDED',true,false,true);const detail=await openMember();fireEvent.click(detail.getByRole('button',{name:'恢复成员'}));const dialog=within(screen.getByRole('dialog',{name:'恢复成员'}));expect(dialog.getByText('恢复公司成员后，后台账号的公司／基地范围及功能入口仍需重新配置或核对。')).toBeVisible();expect(f.writes).toHaveLength(0)
})
