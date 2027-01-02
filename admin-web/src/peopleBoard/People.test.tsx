// 人员页主流程（第四期）：添加人员（先查手机号）、已在本公司 / 已停用的人、场长只管本基地、通过申请带范围、解除微信、越界原因原样显示。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useState } from 'react'
import { FarmClient, FarmRequestError } from '../api/farm'
import { rolesApi } from '../roles/roles.api'
import { possibleDuplicates, type Member } from './api'
import PeopleWorkspace from './PeopleWorkspace'
import ScopePicker, { type ScopeDraft } from './ScopePicker'
import type { MemberAuthority, MemberItem } from './people.api'
import { openCompany } from '../test/farmCompany'

const SUPER: MemberAuthority = { kind: 'SUPER_ADMIN', station_ids: [], all_company: true, can_adjust: true, assignable_roles: ['COMPANY_ADMIN', 'MANAGER', 'TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER', 'SCREEN_VIEWER'], pending_count: 1 }
const MANAGER: MemberAuthority = { kind: 'STATION_MANAGER', station_ids: ['s1'], all_company: false, can_adjust: false, assignable_roles: ['TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER', 'SCREEN_VIEWER'], pending_count: 1 }

const member = (over: Partial<MemberItem>): MemberItem => ({
  membership_id: 'm1', user_id: 'u1', display_name: '张三', applicant_name: null, contact_phone: null, role_code: 'FARMER',
  status: 'ACTIVE', scope_mode: 'SCOPED', version: 3, identity_kind: 'APP_SEPARATE', admin_user_id: null, is_company_permission_owner: false,
  phone_masked: '+86138****0001', phone_verified: true, wechat_bound: true, can_manage: true, is_self: false,
  scope: { mode: 'UNITS', station_ids: [], unit_ids: ['p1'], label: '东平基地 1 个塘/地块' }, ...over,
})
const request = { request_id: 'r1', user_id: 'u9', applicant_name: '示例成员丙', contact_phone: null, phone_masked: '+86137****0002', note: '新来的投喂工', status: 'PENDING', version: 1, created_at: '2026-11-18T01:00:00Z', station_id: 's1', station_name: '东平基地' }

type Handler = (path: string, method: string, body: Record<string, unknown> | undefined) => unknown
function mount(options: { authority?: MemberAuthority; members?: MemberItem[]; handler?: Handler } = {}) {
  const calls: Array<[string, string, Record<string, unknown> | undefined]> = []
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
    const payload = body as Record<string, unknown> | undefined
    calls.push([path, method, payload])
    const custom = options.handler?.(path, method, payload)
    if (custom !== undefined) { if (custom instanceof Error) throw custom; return custom }
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '海丰水产' }], has_more: false, next_cursor: null }
    if (path.endsWith('/bootstrap')) return {
      member: { user_id: 'me', role_code: 'COMPANY_ADMIN', is_company_permission_owner: true, permissions: [] },
      stations: [{ station_id: 's1', name: '东平基地' }, { station_id: 's2', name: '西平基地' }],
      units: [{ unit_id: 'p1', name: '1号塘', station_id: 's1' }, { unit_id: 'p2', name: '2号塘', station_id: 's1' }, { unit_id: 'p3', name: '3号塘', station_id: 's2' }],
    }
    if (path.endsWith('/me/member-authority')) return options.authority ?? SUPER
    if (path.includes('/join-requests?')) return { items: [request] }
    if (path.endsWith('/members') && method === 'GET' || path.includes('/members?')) return { items: options.members ?? [member({})], has_more: false, next_cursor: null }
    return { ok: true }
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  render(<PeopleWorkspace />)
  return calls
}
const find = (calls: Array<[string, string, Record<string, unknown> | undefined]>, end: string, method?: string) => calls.find(([path, m]) => path.endsWith(end) && (!method || m === method))

beforeEach(() => openCompany('o'))
afterEach(() => { vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

async function fillAdd(name = '示例成员甲', phone = '13600000003') {
  fireEvent.click(await screen.findByRole('button', { name: '添加人员' }))
  const drawer = within(await screen.findByRole('dialog', { name: '添加人员' }))
  fireEvent.change(drawer.getByLabelText('姓名'), { target: { value: name } })
  fireEvent.change(drawer.getByLabelText('手机号'), { target: { value: phone } })
  fireEvent.click(drawer.getByLabelText('2号塘'))
  return drawer
}

it('超管添加人员：先查手机号，再带操作编号和范围添加；完成卡片 + 名单高亮新行', async () => {
  const added = member({ membership_id: 'm9', display_name: '示例成员甲', phone_masked: '+86136****0003', wechat_bound: false, phone_verified: false, scope: { mode: 'UNITS', station_ids: [], unit_ids: ['p2'], label: '东平基地 1 个塘/地块' } })
  let list = [member({})]
  const calls = mount({ handler: (path, method) => {
    if (path.endsWith('/members/phone-check')) return { outcome: 'NEW' }
    if (path.endsWith('/members') && method === 'POST') { list = [member({}), added]; return { outcome: 'CREATED', member: added } }
    if (path.includes('/members') && method === 'GET' && !path.includes('/members/')) return { items: list, has_more: false, next_cursor: null }
  } })
  const drawer = await fillAdd()
  fireEvent.click(drawer.getByRole('button', { name: '添加' }))
  expect(await screen.findByRole('status', { name: '已添加 示例成员甲' })).toBeVisible()
  expect(find(calls, '/members/phone-check')?.[2]).toEqual({ phone: '+8613600000003' })
  const post = find(calls, '/organizations/o/members', 'POST')!
  expect(post[2]).toMatchObject({ display_name: '示例成员甲', phone: '+8613600000003', role_code: 'FARMER', scope: { mode: 'UNITS', unit_ids: ['p2'] } })
  expect(post[2]?.client_command_id).toEqual(expect.any(String))
  expect(screen.getByRole('button', { name: '继续添加' })).toBeVisible()
  const table = screen.getByRole('table', { name: '人员名单' })
  await waitFor(() => expect(within(table).getByText('示例成员甲').closest('tr')).toHaveAttribute('data-tone', 'ok'))
})

it('公司超管打开人员页：不请求平台专属的职责定义（只读农事侧），名单照常出来', async () => {
  const platformRoles = vi.spyOn(rolesApi, 'roleDefinitions')
  const calls = mount()
  expect(await screen.findByRole('table', { name: '人员名单' })).toBeVisible()
  await waitFor(() => expect(find(calls, '/role-definitions')).toBeDefined())
  expect(platformRoles).not.toHaveBeenCalled()
})

it('手机号已在本公司：说明是谁、什么职责，并给 [改职责和范围]，不新增', async () => {
  const existing = member({})
  const calls = mount({ handler: path => path.endsWith('/members/phone-check') ? { outcome: 'ACTIVE_HERE', display_name: '张三', member: existing } : undefined })
  const drawer = await fillAdd('张三', '13800000001')
  fireEvent.click(drawer.getByRole('button', { name: '添加' }))
  expect(await drawer.findByText('这个手机号已在本公司：张三，养殖员')).toBeVisible()
  expect(find(calls, '/organizations/o/members', 'POST')).toBeUndefined()
  fireEvent.click(drawer.getByRole('button', { name: '改职责和范围' }))
  expect(await screen.findByRole('dialog', { name: '改职责和范围 · 张三' })).toBeVisible()
})

it('已停用的人：可恢复或“是另一个人”（先确认后果，再提交 NEW_PERSON）', async () => {
  const calls = mount({ handler: (path, method) => {
    if (path.endsWith('/members/phone-check')) return { outcome: 'STOPPED', display_name: '老周', stopped_here: true, can_be_new_person: true }
    if (path.endsWith('/members') && method === 'POST') return { outcome: 'NEW_PERSON', member: member({ membership_id: 'm7', display_name: '示例成员丁' }) }
  } })
  const drawer = await fillAdd('示例成员丁', '13700000005')
  fireEvent.click(drawer.getByRole('button', { name: '添加' }))
  expect(await drawer.findByText('这个手机号是已停用的 老周')).toBeVisible()
  expect(drawer.getByRole('button', { name: '恢复老周' })).toBeVisible()
  fireEvent.click(drawer.getByRole('button', { name: '是另一个人' }))
  const confirm = within(await screen.findByRole('alertdialog', { name: '是另一个人？' }))
  expect(confirm.getByText(/原来的 老周 保留全部记录，但不能再用这个手机号登录/)).toBeVisible()
  expect(find(calls, '/organizations/o/members', 'POST')).toBeUndefined()
  fireEvent.click(confirm.getByRole('button', { name: '确认是另一个人' }))
  await waitFor(() => expect(find(calls, '/organizations/o/members', 'POST')?.[2]).toMatchObject({ if_stopped: 'NEW_PERSON', phone: '+8613700000005' }))
})

it('手机号不能添加（NOT_ADDABLE）：查号就停下，提示联系平台，不透露原因、不提交添加', async () => {
  const calls = mount({ handler: path => path.endsWith('/members/phone-check') ? { outcome: 'NOT_ADDABLE' } : undefined })
  const drawer = await fillAdd('钱经理', '13900000007')
  fireEvent.click(drawer.getByRole('button', { name: '添加' }))
  expect(await drawer.findByText('这个手机号不能添加，请联系平台')).toBeVisible()
  expect(drawer.queryByText(/保险/)).not.toBeInTheDocument()
  expect(find(calls, '/organizations/o/members', 'POST')).toBeUndefined()
})

it('别家仍在用这个号：没有“是另一个人”，只能恢复', async () => {
  mount({ handler: path => path.endsWith('/members/phone-check') ? { outcome: 'STOPPED', display_name: '老周', stopped_here: true, can_be_new_person: false } : undefined })
  const drawer = await fillAdd('示例成员丁', '13700000005')
  fireEvent.click(drawer.getByRole('button', { name: '添加' }))
  expect(await drawer.findByRole('button', { name: '恢复老周' })).toBeVisible()
  expect(drawer.queryByRole('button', { name: '是另一个人' })).not.toBeInTheDocument()
})

it('场长：职责里没有“场长”和“公司超级管理员”，范围没有“全公司”，只列本基地', async () => {
  mount({ authority: MANAGER })
  fireEvent.click(await screen.findByRole('button', { name: '添加人员' }))
  const drawer = within(await screen.findByRole('dialog', { name: '添加人员' }))
  const cards = drawer.getByRole('radiogroup', { name: '职责' })
  expect(within(cards).getAllByRole('radio').map(card => card.getAttribute('aria-label'))).toEqual(['技术员', '养殖员', '仓管员', '设备员', '只看', '只看大屏'])
  const scope = drawer.getByRole('radiogroup', { name: '范围' })
  expect(within(scope).getAllByRole('radio').map(option => option.textContent)).toEqual(['整个基地', '指定的塘和地块'])
  expect(drawer.getByLabelText('1号塘')).toBeVisible()
  expect(drawer.queryByLabelText('3号塘')).not.toBeInTheDocument()
  fireEvent.click(within(scope).getByRole('radio', { name: '整个基地' }))
  expect(drawer.getByLabelText('东平基地')).toBeVisible()
  expect(drawer.queryByLabelText('西平基地')).not.toBeInTheDocument()
})

it('通过申请：同一套职责和范围，默认选申请的基地，按钮“通过并加入”，提交带 scope', async () => {
  const calls = mount({ handler: path => path.endsWith('/decision') ? { member: member({ membership_id: 'm5', display_name: '示例成员丙' }) } : undefined })
  const pending = await screen.findByRole('region', { name: '待批准' })
  expect(within(pending).getByText(/申请加入东平基地/)).toBeVisible()
  expect(within(pending).getByText(/137\*\*\*\*0002/)).toBeVisible()
  fireEvent.click(within(pending).getByRole('button', { name: '通过' }))
  const drawer = within(await screen.findByRole('dialog', { name: '通过申请 · 示例成员丙' }))
  expect(drawer.queryByLabelText('姓名')).not.toBeInTheDocument()
  expect(drawer.getByLabelText('东平基地')).toBeChecked()
  fireEvent.click(drawer.getByRole('button', { name: '通过并加入' }))
  await waitFor(() => expect(find(calls, '/join-requests/r1/decision')?.[2]).toMatchObject({ decision: 'APPROVED', role_code: 'FARMER', expected_version: 1, scope: { mode: 'STATIONS', station_ids: ['s1'] } }))
  expect(await screen.findByText('已通过：示例成员丙')).toBeVisible()
})

it('不通过必须写原因', async () => {
  const calls = mount()
  const pending = await screen.findByRole('region', { name: '待批准' })
  fireEvent.click(within(pending).getByRole('button', { name: '不通过' }))
  const dialog = within(await screen.findByRole('dialog', { name: '不通过 · 示例成员丙' }))
  fireEvent.click(dialog.getByRole('button', { name: '不通过' }))
  expect(await dialog.findByRole('alert')).toHaveTextContent('请写一句不通过的原因')
  fireEvent.change(dialog.getByLabelText('不通过的原因'), { target: { value: '不是本公司员工' } })
  fireEvent.click(dialog.getByRole('button', { name: '不通过' }))
  await waitFor(() => expect(find(calls, '/join-requests/r1/decision')?.[2]).toMatchObject({ decision: 'REJECTED', reason: '不是本公司员工' }))
})

it('人员资料：解除微信绑定先写明后果，确认后调用解绑', async () => {
  const calls = mount()
  fireEvent.click(within(await screen.findByRole('table', { name: '人员名单' })).getByText('张三'))
  const drawer = within(await screen.findByRole('dialog', { name: '张三' }))
  expect(drawer.getByText('东平基地 1 个塘/地块')).toBeVisible()
  fireEvent.click(drawer.getByRole('button', { name: '解除微信绑定' }))
  const confirm = within(await screen.findByRole('alertdialog', { name: '解除 张三 的微信绑定？' }))
  expect(confirm.getByText('对方手机上的小程序会立即退出，之后要重新验证手机号才能登录。')).toBeVisible()
  fireEvent.click(confirm.getByRole('button', { name: '解除绑定' }))
  await waitFor(() => expect(find(calls, '/members/m1/wechat-unbind', 'POST')?.[2]).toMatchObject({ expected_version: 3, client_command_id: expect.any(String) }))
})

it('改职责和范围被服务端拒绝（不只在你管的基地）：原样显示中文原因', async () => {
  const calls = mount({ authority: MANAGER, handler: (path, method) => path.endsWith('/assignment') && method === 'PUT'
    ? new FarmRequestError('MEMBER_OUTSIDE_STATION', '这个人不只在你管的基地，请由公司超级管理员处理', 403) : undefined })
  fireEvent.click(within(await screen.findByRole('table', { name: '人员名单' })).getByText('张三'))
  const drawer = within(await screen.findByRole('dialog', { name: '张三' }))
  fireEvent.click(drawer.getByRole('button', { name: '改职责和范围' }))
  const edit = within(await screen.findByRole('dialog', { name: '改职责和范围 · 张三' }))
  expect(edit.getByLabelText('1号塘')).toBeChecked()
  fireEvent.click(edit.getByRole('button', { name: '保存' }))
  expect(await edit.findByRole('alert')).toHaveTextContent('这个人不只在你管的基地，请由公司超级管理员处理')
  expect(find(calls, '/members/m1/assignment', 'PUT')?.[2]).toMatchObject({ role_code: 'FARMER', expected_version: 3, scope: { mode: 'UNITS', unit_ids: ['p1'] } })
})

it('停用被拒绝（最后一位超级管理员）：说明原因，不是无声失败', async () => {
  mount({ members: [member({ role_code: 'COMPANY_ADMIN', is_company_permission_owner: true })], handler: (_path, method) => method === 'PATCH'
    ? new FarmRequestError('LAST_SUPER_ADMIN', '公司至少要保留一位超级管理员，请先添加另一位超级管理员再操作', 409) : undefined })
  fireEvent.click(within(await screen.findByRole('table', { name: '人员名单' })).getByText('张三'))
  const drawer = within(await screen.findByRole('dialog', { name: '张三' }))
  expect(drawer.queryByRole('button', { name: '改职责和范围' })).not.toBeInTheDocument()
  fireEvent.click(drawer.getByRole('button', { name: '停用' }))
  fireEvent.click(within(await screen.findByRole('alertdialog', { name: '停用 张三？' })).getByRole('button', { name: '停用' }))
  expect(await drawer.findByRole('alert')).toHaveTextContent('公司至少要保留一位超级管理员，请先添加另一位超级管理员再操作')
})

it('不能管人：没有“添加人员”，也没有待批准', async () => {
  mount({ authority: { ...MANAGER, kind: 'NONE', station_ids: [], assignable_roles: [] }, members: [member({ can_manage: false })] })
  await screen.findByRole('table', { name: '人员名单' })
  expect(screen.queryByRole('button', { name: '添加人员' })).not.toBeInTheDocument()
  expect(screen.queryByRole('region', { name: '待批准' })).not.toBeInTheDocument()
})

it('同手机号、或同名但登录方式不同，提示可能是同一个人', () => {
  const base = (over: Partial<Member>) => member(over) as Member
  const result = possibleDuplicates([
    base({ membership_id: 'a', display_name: '王五', contact_phone: '138 0000 0003' }),
    base({ membership_id: 'b', display_name: '王五（后台）', contact_phone: '13800000003', identity_kind: 'IAM_SEPARATE' }),
    base({ membership_id: 'e', display_name: '孙七', contact_phone: null }),
  ])
  expect(result.get('a')?.map(m => m.membership_id)).toEqual(['b'])
  expect(result.has('e')).toBe(false)
})

it('只看大屏的成员：资料里没有“个人调整”；选“只看大屏”职责时范围没有“指定的塘和地块”', async () => {
  mount({ members: [member({ role_code: 'SCREEN_VIEWER', scope: { mode: 'STATIONS', station_ids: ['s1'], unit_ids: [], label: '东平基地' } })] })
  fireEvent.click(within(await screen.findByRole('table', { name: '人员名单' })).getByText('张三'))
  const profile = within(await screen.findByRole('dialog', { name: '张三' }))
  expect(profile.getByText('只看大屏')).toBeVisible()
  expect(profile.queryByRole('button', { name: '调整' })).not.toBeInTheDocument()
  fireEvent.click(profile.getByRole('button', { name: '改职责和范围' }))
  const scope = within(await screen.findByRole('radiogroup', { name: '范围' }))
  expect(scope.getAllByRole('radio').map(option => option.textContent)).toEqual(['全公司', '整个基地'])
})

function openScreens(options: Parameters<typeof mount>[0] = {}) {
  const calls = mount({ ...options, handler: (path, method, body) => {
    if (path.endsWith('/screen-accounts') && method === 'GET') return { items: [] }
    if (path.endsWith('/screen-accounts') && method === 'POST') return { screen_account_id: 'sa1', name: String(body?.name), login_name: String(body?.login_name), scope: { mode: 'STATIONS', station_ids: ['s2'], label: '西平基地' }, status: 'ACTIVE', last_login_at: null, can_manage: true }
    return options.handler?.(path, method, body)
  } })
  return calls
}

it('大屏幕账号：空列表说明下一步；新建抽屉提交名称、登录账号、密码和基地，错误码转成中文', async () => {
  const calls = openScreens()
  fireEvent.click(await screen.findByRole('tab', { name: '大屏幕' }))
  expect(await screen.findByText('还没有大屏幕账号')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '新建大屏幕账号' }))
  const drawer = within(await screen.findByRole('dialog', { name: '新建大屏幕账号' }))
  fireEvent.change(drawer.getByLabelText('名称'), { target: { value: '西平大厅屏' } })
  fireEvent.change(drawer.getByLabelText('登录账号'), { target: { value: 'xiping_hall' } })
  fireEvent.change(drawer.getByLabelText('密码'), { target: { value: 'short' } })
  fireEvent.click(drawer.getByRole('radio', { name: '整个基地' }))
  fireEvent.click(drawer.getByLabelText('西平基地'))
  fireEvent.click(drawer.getByRole('button', { name: '新建' }))
  expect(await drawer.findByText('密码至少 8 位')).toBeVisible()
  expect(find(calls, '/screen-accounts', 'POST')).toBeUndefined()
  fireEvent.change(drawer.getByLabelText('密码'), { target: { value: 'screen-pass-1' } })
  fireEvent.click(drawer.getByRole('button', { name: '新建' }))
  await waitFor(() => expect(find(calls, '/organizations/o/screen-accounts', 'POST')?.[2]).toEqual({ name: '西平大厅屏', login_name: 'xiping_hall', password: 'screen-pass-1', scope: { mode: 'STATIONS', station_ids: ['s2'] } }))
  expect(await screen.findByRole('status', { name: '西平大厅屏 已新建' })).toBeVisible()
})

it('大屏幕账号（场长）：基地选项只有自己的基地，没有“全公司”', async () => {
  openScreens({ authority: MANAGER })
  fireEvent.click(await screen.findByRole('tab', { name: '大屏幕' }))
  fireEvent.click(await screen.findByRole('button', { name: '新建大屏幕账号' }))
  const drawer = within(await screen.findByRole('dialog', { name: '新建大屏幕账号' }))
  expect(within(drawer.getByRole('radiogroup', { name: '范围' })).getAllByRole('radio').map(option => option.textContent)).toEqual(['整个基地'])
  expect(drawer.getByLabelText('东平基地')).toBeVisible()
  expect(drawer.queryByLabelText('西平基地')).not.toBeInTheDocument()
})

it('大屏幕账号：窄屏（≤600）每个账号一张卡片，操作按钮在卡片里', async () => {
  const original = window.matchMedia
  window.matchMedia = ((query: string) => ({ matches: query === '(max-width: 600px)', media: query, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia
  try {
    mount({ handler: (path, method) => path.endsWith('/screen-accounts') && method === 'GET'
      ? { items: [{ screen_account_id: 'sa1', name: '东平大厅屏', login_name: 'dp_hall_01', scope: { mode: 'STATIONS', station_ids: ['s1'], label: '东平基地' }, status: 'ACTIVE', last_login_at: null, can_manage: true }] }
      : undefined })
    fireEvent.click(await screen.findByRole('tab', { name: '大屏幕' }))
    const card = within(within(await screen.findByRole('list', { name: '大屏幕账号' })).getByRole('listitem'))
    expect(card.getByText('东平大厅屏')).toBeVisible()
    expect(card.getByText('东平基地')).toBeVisible()
    expect(card.getByRole('button', { name: '停用' })).toBeVisible()
    expect(screen.queryByRole('table', { name: '大屏幕账号' })).not.toBeInTheDocument()
  } finally { window.matchMedia = original }
})

it('操作提示几秒后自动消失', async () => {
  mount({ handler: (path, method) => {
    if (path.endsWith('/members/phone-check')) return { outcome: 'NEW' }
    if (path.endsWith('/members') && method === 'POST') return { outcome: 'CREATED', member: member({ membership_id: 'm9', display_name: '示例成员甲' }) }
  } })
  const drawer = await fillAdd()
  fireEvent.click(drawer.getByRole('button', { name: '添加' }))
  await screen.findByRole('status', { name: '已添加 示例成员甲' })
  fireEvent.click(screen.getByRole('button', { name: '完成' }))
  expect(await screen.findByText('已添加：示例成员甲')).toBeVisible()
  await waitFor(() => expect(screen.queryByText('已添加：示例成员甲')).toBeNull(), { timeout: 5000 })
}, 10000)

it('没登录过的人：可改姓名和手机号；名单每行有“修改”入口', async () => {
  const fresh = member({ wechat_bound: false, phone_verified: false, display_name: '示例成员己' })
  const calls = mount({ members: [fresh] })
  fireEvent.click(await screen.findByRole('button', { name: '查看 示例成员己' }))
  const drawer = within(await screen.findByRole('dialog', { name: '示例成员己' }))
  fireEvent.click(drawer.getByRole('button', { name: '改姓名和手机号' }))
  const form = within(await screen.findByRole('dialog', { name: '改姓名和手机号 · 示例成员己' }))
  fireEvent.change(form.getByLabelText('姓名'), { target: { value: '示例成员戊' } })
  fireEvent.change(form.getByLabelText('手机号'), { target: { value: '13300000009' } })
  fireEvent.click(form.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(find(calls, '/members/m1/name-phone', 'PATCH')?.[2]).toMatchObject({ expected_version: 3, display_name: '示例成员戊', phone: '+8613300000009' }))
})

it('登录过的人：手机号不能改，写明让本人在小程序里换；移出公司先确认', async () => {
  const calls = mount()
  fireEvent.click(await screen.findByRole('button', { name: '查看 张三' }))
  const drawer = within(await screen.findByRole('dialog', { name: '张三' }))
  fireEvent.click(drawer.getByRole('button', { name: '改姓名和手机号' }))
  const form = within(await screen.findByRole('dialog', { name: '改姓名和手机号 · 张三' }))
  expect(form.queryByLabelText('手机号')).toBeNull()
  expect(form.getByText(/只能由本人在小程序「我的」里更换/)).toBeVisible()
  fireEvent.click(form.getByRole('button', { name: '取消' }))
  fireEvent.click(drawer.getByRole('button', { name: '移出公司' }))
  const confirm = within(await screen.findByRole('alertdialog', { name: '把 张三 移出公司？' }))
  fireEvent.click(confirm.getByRole('button', { name: '移出公司' }))
  await waitFor(() => expect(find(calls, '/members/m1', 'PATCH')?.[2]).toMatchObject({ status: 'LEFT', expected_version: 3 }))
})

it('人很多：读完所有页再分页，“可能是同一个人”拿全部人比并排在最前；搜塘名找得到能看它的人；新加的人翻到所在页并标亮', async () => {
  const many = Array.from({ length: 45 }, (_, i) => member({ membership_id: `n${i}`, display_name: `成员${i}`, scope: { mode: 'UNITS', station_ids: [], unit_ids: [i === 30 ? 'p3' : 'p1'], label: '1 个塘/地块' } }))
  // 同一个人的两条，一条在第一页接口、一条在最后
  many[2] = { ...many[2], contact_phone: '13800000009' }; many[44] = { ...many[44], contact_phone: '138 0000 0009' }
  const added = member({ membership_id: 'm9', display_name: '示例成员甲' })
  let list = many
  const calls = mount({ handler: (path, method) => {
    if (path.endsWith('/members/phone-check')) return { outcome: 'NEW' }
    if (path.endsWith('/members') && method === 'POST') { list = [...many, added]; return { outcome: 'CREATED', member: added } }
    if (path.includes('/members?')) return path.includes('cursor=c2') ? { items: list.slice(25), has_more: false, next_cursor: null } : { items: list.slice(0, 25), has_more: true, next_cursor: 'c2' }
  } })
  const table = await screen.findByRole('table', { name: '人员名单' })
  const names = () => within(table).getAllByRole('button', { name: /^查看 / }).map(button => button.getAttribute('aria-label')!.slice(3))
  expect(names()).toHaveLength(20)
  expect(names().slice(0, 3)).toEqual(['成员2', '成员44', '成员0'])
  expect(within(table).getByText('可能和 成员44 是同一个人')).toBeVisible()
  expect(calls.filter(([path]) => path.includes('/members?'))).toHaveLength(2)

  fireEvent.change(screen.getByLabelText('搜索人员'), { target: { value: '3号塘' } })
  expect(names()).toEqual(['成员30'])
  const drawer = await fillAdd()
  fireEvent.click(drawer.getByRole('button', { name: '添加' }))
  await screen.findByRole('status', { name: '已添加 示例成员甲' })
  fireEvent.click(screen.getByRole('button', { name: '完成' }))
  await waitFor(() => expect(within(screen.getByRole('table', { name: '人员名单' })).getByText('示例成员甲').closest('tr')).toHaveAttribute('data-tone', 'ok'))
  expect(screen.getByLabelText('搜索人员')).toHaveValue('')
  expect(screen.getByRole('button', { name: '第 3 页' })).toHaveAttribute('aria-current', 'page')
})

it('待批准很多：读完所有页、数量对；处理一个后留在原来那一页', async () => {
  let waiting = Array.from({ length: 60 }, (_, i) => ({ ...request, request_id: `r${i}`, applicant_name: `申请人${i}` }))
  mount({ authority: { ...SUPER, pending_count: 60 }, handler: (path, method) => {
    if (path.includes('/join-requests?')) return path.includes('cursor=c2') ? { items: waiting.slice(50), has_more: false, next_cursor: null } : { items: waiting.slice(0, 50), has_more: waiting.length > 50, next_cursor: waiting.length > 50 ? 'c2' : null }
    if (path.endsWith('/decision') && method === 'POST') { waiting = waiting.filter(r => !path.includes(`/${r.request_id}/`)); return { ok: true } }
  } })
  const pending = within(await screen.findByRole('region', { name: '待批准' }))
  expect(pending.getByRole('heading')).toHaveTextContent('待批准（60）')
  fireEvent.click(pending.getByRole('button', { name: '第 2 页' }))
  expect(pending.getAllByRole('listitem')).toHaveLength(10)
  fireEvent.click(within(pending.getByText('申请人12').closest('li')!).getByRole('button', { name: '不通过' }))
  const dialog = within(await screen.findByRole('dialog', { name: '不通过 · 申请人12' }))
  fireEvent.change(dialog.getByLabelText('不通过的原因'), { target: { value: '不是本公司员工' } })
  fireEvent.click(dialog.getByRole('button', { name: '不通过' }))
  await waitFor(() => expect(pending.getByRole('heading')).toHaveTextContent('待批准（59）'))
  expect(pending.getByRole('button', { name: '第 2 页' })).toHaveAttribute('aria-current', 'page')
  expect(pending.queryByText('申请人12')).not.toBeInTheDocument()
})

it('塘很多：按基地折叠并写明选了几口；“全选”只选搜到的；搜索、折叠都不丢已选；“只看已选”里点错能勾回来', () => {
  const stations = [{ id: 's1', name: '东平基地' }, { id: 's2', name: '西平基地' }]
  const units = Array.from({ length: 40 }, (_, i) => ({ id: `p${i + 1}`, name: `${i + 1}号塘`, station_id: i < 30 ? 's1' : 's2' }))
  let latest: ScopeDraft = { mode: 'UNITS', station_ids: [], unit_ids: ['p2', 'gone'] }
  function Harness() {
    const [value, setValue] = useState(latest)
    latest = value
    return <ScopePicker value={value} onChange={setValue} role="FARMER" stations={stations} units={units} />
  }
  render(<Harness />)
  expect(screen.queryAllByRole('checkbox')).toHaveLength(0)
  expect(screen.getByRole('button', { name: '东平基地 已选 1 / 30' })).toBeVisible()
  expect(screen.getByText(/另外还选着 1 个塘\/地块，已停用或你看不到/)).toBeVisible()

  fireEvent.change(screen.getByLabelText('搜索塘/地块'), { target: { value: '西平 3' } })
  expect(screen.getAllByRole('checkbox')).toHaveLength(9) // 31–39 号
  fireEvent.click(screen.getByRole('button', { name: '全选搜到的 9 个塘/地块' }))
  expect(latest.unit_ids).toEqual(['p2', 'gone', ...Array.from({ length: 9 }, (_, i) => `p${i + 31}`)])
  expect(latest.mode).toBe('UNITS')

  fireEvent.click(screen.getByRole('button', { name: '只看已选（10）' }))
  expect(screen.getAllByRole('checkbox')).toHaveLength(10)
  fireEvent.click(screen.getByLabelText('2号塘'))
  expect(latest.unit_ids).not.toContain('p2')
  fireEvent.click(screen.getByLabelText('2号塘'))
  expect(latest.unit_ids).toContain('p2')
  fireEvent.click(screen.getByRole('button', { name: '只看已选（10）' }))
  fireEvent.click(screen.getByRole('button', { name: '西平基地 已选 9 / 10' }))
  expect(screen.getByRole('button', { name: '全选西平基地的 10 个塘/地块' })).toBeVisible()
  expect(screen.queryByLabelText('2号塘')).not.toBeInTheDocument()
})
