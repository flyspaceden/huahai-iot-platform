import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import PermissionWorkspace from './PermissionWorkspace'
vi.mock('./api', () => ({ adminApi: { mode: 'api' } }))
const row = (company: string) => ({ request_id: 'join-' + company, organization_id: company, organization_name: company === 'alpha' ? '甲公司' : '乙公司', user_id: 'user-' + company, applicant_name: company === 'alpha' ? '甲申请人' : '乙申请人', display_name: '昵称', contact_phone: null, status: 'PENDING', created_at: '2026-11-12T09:08:07+08:00', version: 1 })
const json = (value: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data: value } : { error: value }), { status, headers: { 'Content-Type': 'application/json' } })
const page = (items: unknown[]) => json({ items, has_more: false, next_cursor: null })
let approved: boolean, fail: boolean, inboxReads: number, memberVersion: number, role: string
beforeEach(() => {
  window.history.replaceState({},'', '/?workspace=permissions')
  approved = false; fail = false; inboxReads = 0; memberVersion = 1; role = 'FARMER'
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    const base = path.split('?')[0]
    if (path.endsWith('/auth/session/bootstrap')) return json({ csrf_token: 'test-only' })
    if (base.endsWith('/me/companies')) return page([{ organization_id: 'alpha', name: '甲公司' }, { organization_id: 'beta', name: '乙公司' }])
    if (base.endsWith('/me/managed-join-requests')) { inboxReads++; return page(approved ? [row('alpha')] : [row('alpha'), row('beta')]) }
    if (path.endsWith('/auth/company-context')) return json({ access_token: 'test-only' })
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return json({ organization: { organization_id: 'beta', name: '乙公司' }, member: { user_id: 'actor', role_code: 'COMPANY_ADMIN', scope_mode: 'ALL_COMPANY', is_company_permission_owner: true, is_reviewer: false, permissions: ['members.read', 'members.update', 'members.join_review', 'members.permission_manage'] }, stations: [], groups: [], units: [], species: [], templates: [], warehouses: [], feed_products: [], feed_lots: [], permission_catalog: [], capabilities: {}, business_timezones: {} })
    if (base.endsWith('/join-requests')) return page(approved ? [] : [row('beta')])
    if (base.endsWith('/join-requests/join-beta/decision')) { if (fail) return json({ reason_code: 'SERVICE_UNAVAILABLE', message: '稍后核对' }, 503); approved = true; return json({ request_id: 'join-beta', user_id: 'user-beta', status: 'REJECTED', version: 2 }) }
    const member = () => ({ membership_id: 'worker', organization_id: 'beta', user_id: 'worker-user', display_name: '张工', role_code: role, status: 'ACTIVE', scope_mode: 'SCOPED', version: memberVersion })
    if(base.endsWith('/permission-resources'))return json({stations:[],groups:[],units:[],warehouses:[]})
    if(base.endsWith('/members/worker/permissions'))return json({membership_id:'worker',version:memberVersion,grants:[],effective_permissions:[]})
    if(base.endsWith('/members/worker/configuration')){role=JSON.parse(String(init.body)).role_code;memberVersion++;return json({...member(),configured:['role'],farm_access_summary:{state:'ACTIVE',scope:'UNCONFIGURED'}})}
    if (base.endsWith('/members')) return page([member()])
    if (base.endsWith('/members/worker')) { if (init.method === 'PATCH') { role = JSON.parse(String(init.body)).role_code; memberVersion++ } return json(member()) }
    return page([])
  }))
})
afterEach(() => vi.unstubAllGlobals())
async function start() { render(<PermissionWorkspace />); await within(screen.getByRole('region', { name: '加入申请' })).findByText('乙申请人'); fireEvent.click(screen.getByRole('button',{name:'公司成员与工作范围'})); fireEvent.click(screen.getByRole('button',{name:'选择公司管理'})); await screen.findByRole('option', { name: '乙公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: 'beta' } }); await within(await screen.findByRole('region', { name: '加入申请' })).findByText('乙申请人') }
async function decide() { fireEvent.click(within(screen.getByRole('region', { name: '加入申请' })).getByRole('button', { name: '查看详情' })); const dialog = within(await screen.findByRole('dialog', { name: '处理公司加入申请' })); fireEvent.change(dialog.getByLabelText('处理决定'), { target: { value: 'REJECTED' } }); fireEvent.change(dialog.getByLabelText('未通过原因'), { target: { value: '资料未通过' } }); await waitFor(()=>expect(dialog.getByRole('button',{name:'确认未通过'})).toBeEnabled());fireEvent.click(dialog.getByRole('button', { name: '确认未通过' })); return dialog }
it('公司区审批已确认后顶部移除已处理申请，当前公司和其他公司申请保持', async () => {
  await start(); await decide(); await waitFor(()=>expect(screen.getByRole('button',{name:'加入申请'})).toBeEnabled());fireEvent.click(screen.getByRole('button',{name:'加入申请'})); const inbox = within(screen.getByRole('region', { name: '加入申请' })); await waitFor(() => expect(inbox.queryByText('乙申请人')).not.toBeInTheDocument()); expect(await inbox.findByText('甲申请人')).toBeVisible(); expect(new URLSearchParams(window.location.search).get('company_id')).toBe('beta'); expect(inboxReads).toBe(2)
})
it('公司区审批未知结果不刷新或移除顶部待办', async () => {
  await start(); fail = true; const dialog = await decide(); await dialog.findByRole('button', { name: '核对本次结果' }); expect(screen.getByRole('button',{name:'加入申请'})).toBeDisabled(); expect(inboxReads).toBe(1); expect(screen.getByLabelText('当前公司')).toHaveValue('beta')
})
it('非加入审批的成员职责保存不额外读取顶部待办', async () => {
  await start(); fireEvent.click(within(screen.getByRole('region', { name: '公司成员' })).getByRole('button', { name: '查看与设置' })); const member = within(await screen.findByRole('dialog', { name: '成员设置：张工' })); fireEvent.click(member.getByRole('button', { name: '设置职责与工作范围' })); const dialog = within(await screen.findByRole('dialog', { name: '设置成员权限' })); await waitFor(()=>expect(dialog.getByLabelText('职责')).toBeEnabled());fireEvent.change(dialog.getByLabelText('职责'), { target: { value: 'MANAGER' } }); fireEvent.click(dialog.getByRole('button', { name: '保存成员配置' })); const saved = within(await screen.findByRole('dialog', { name: '成员设置：张工' })); await saved.findByText('生产管理员'); expect(inboxReads).toBe(1); expect(screen.getByLabelText('当前公司')).toHaveValue('beta')
})

it('换操作者立即清旧申请人资料，再按新身份读取',async()=>{const view=render(<PermissionWorkspace actorId="actor-a"/>);await screen.findByText('乙申请人');approved=true;view.rerender(<PermissionWorkspace actorId="actor-b"/>);expect(screen.queryByText('乙申请人')).not.toBeInTheDocument();await screen.findByText('甲申请人');expect(screen.queryByText('乙申请人')).not.toBeInTheDocument()})
