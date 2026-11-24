import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient, FarmRequestError } from '../api/farm'
import { possibleDuplicates, type Member } from './api'
import PeopleWorkspace from './PeopleWorkspace'

const member = (over: Partial<Member>): Member => ({
  membership_id: 'm1', user_id: 'u1', display_name: '张三', applicant_name: null, contact_phone: '13800000001', role_code: 'FARMER',
  status: 'ACTIVE', scope_mode: 'SCOPED', version: 3, identity_kind: 'APP_SEPARATE', admin_user_id: null,
  is_company_permission_owner: false, farm_access_summary: { active_scope_count: 1 }, ...over,
})
const request = { request_id: 'r1', user_id: 'u9', applicant_name: '李四', contact_phone: '13900000002', note: '新来的', status: 'PENDING', version: 1, created_at: '2026-11-18T01:00:00Z' }

function mount(members: Member[], permissions = ['members.join_review', 'members.update']) {
  const calls: Array<[string, string, unknown]> = []
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
    calls.push([path, method, body])
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '华海' }], has_more: false, next_cursor: null }
    if (path.endsWith('/bootstrap')) return { member: { permissions }, units: [{ unit_id: 'p1', name: '1号塘' }, { unit_id: 'p2', name: '2号塘' }], stations: [] }
    if (path.includes('/members') && method === 'GET' && path.endsWith('/scopes')) return { items: [{ unit_id: 'p1' }] }
    if (path.includes('/members') && method === 'GET') return { items: members, has_more: false, next_cursor: null }
    if (path.includes('/join-requests?')) return { items: [request] }
    return { ok: true }
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  render(<PeopleWorkspace />)
  return calls
}

afterEach(() => vi.restoreAllMocks())

it('通过申请：选职责和塘，一次保存', async () => {
  const calls = mount([member({})])
  const apply = await screen.findByRole('region', { name: '加入申请' })
  fireEvent.click(within(apply).getByRole('button', { name: '通过' }))
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('请至少选一口塘')
  fireEvent.click(screen.getByLabelText('2号塘'))
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已通过：李四'))
  const decision = calls.find(([path]) => path.endsWith('/join-requests/r1/decision'))
  expect(decision?.[2]).toMatchObject({ decision: 'APPROVED', role_code: 'FARMER', scope_mode: 'SCOPED', scopes: [{ unit_id: 'p2' }], expected_version: 1 })
})

it('全公司范围时自动带上审计说明，不用用户填写', async () => {
  const calls = mount([member({})])
  const list = await screen.findByRole('region', { name: '公司成员' })
  fireEvent.click(within(list).getByRole('button', { name: '改职责和塘' }))
  await waitFor(() => expect(screen.getByLabelText('1号塘')).toBeChecked())
  fireEvent.click(within(screen.getByRole('radiogroup', { name: '职责' })).getByRole('radio', { name: '场长' }))
  fireEvent.click(screen.getByLabelText('全公司所有塘'))
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已保存：张三'))
  const config = calls.find(([path]) => path.endsWith('/members/m1/configuration'))
  expect(config?.[2]).toMatchObject({ role_code: 'MANAGER', scope_mode: 'ALL_COMPANY', scopes: [], reason: '负责全公司', expected_version: 3 })
})

it('停用一步完成并带版本号', async () => {
  const calls = mount([member({})])
  const list = await screen.findByRole('region', { name: '公司成员' })
  fireEvent.click(within(list).getByRole('button', { name: '停用' }))
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已停用：张三'))
  const patch = calls.find(([path, method]) => method === 'PATCH' && path.endsWith('/members/m1'))
  expect(patch?.[2]).toMatchObject({ status: 'SUSPENDED', expected_version: 3 })
})

it('停用被服务端拒绝（最后一位超级管理员）：在页面上说明原因，不是无声失败', async () => {
  mount([member({ role_code: 'COMPANY_ADMIN', scope_mode: 'ALL_COMPANY', is_company_permission_owner: true })])
  const original = FarmClient.prototype.request
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async function (this: FarmClient, path: string, method = 'GET', body?: unknown) {
    if (method === 'PATCH') throw new FarmRequestError('LAST_SUPER_ADMIN', '公司至少要保留一位超级管理员，请先添加另一位超级管理员再操作', 409)
    return (original as (...args: unknown[]) => Promise<unknown>).call(this, path, method, body)
  })
  const list = await screen.findByRole('region', { name: '公司成员' })
  fireEvent.click(within(list).getByRole('button', { name: '停用' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('公司至少要保留一位超级管理员，请先添加另一位超级管理员再操作')
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
})

it('同手机号、或同名但登录方式不同，提示可能是同一个人', () => {
  const a = member({ membership_id: 'a', display_name: '王五', contact_phone: '138 0000 0003' })
  const b = member({ membership_id: 'b', display_name: '王五（后台）', contact_phone: '13800000003', identity_kind: 'IAM_SEPARATE' })
  const c = member({ membership_id: 'c', display_name: '赵六', contact_phone: null, identity_kind: 'IAM_SEPARATE' })
  const d = member({ membership_id: 'd', display_name: '赵六', contact_phone: null })
  const e = member({ membership_id: 'e', display_name: '孙七', contact_phone: null })
  const result = possibleDuplicates([a, b, c, d, e])
  expect(result.get('a')?.map(m => m.membership_id)).toEqual(['b'])
  expect(result.get('c')?.map(m => m.membership_id)).toEqual(['d'])
  expect(result.has('e')).toBe(false)
})

it('没有管理权限时只看名单', async () => {
  mount([member({})], [])
  await screen.findByRole('region', { name: '公司成员' })
  expect(screen.queryByRole('button', { name: '停用' })).not.toBeInTheDocument()
  expect(screen.queryByRole('region', { name: '加入申请' })).not.toBeInTheDocument()
})

it('不通过必须写原因；提示不再声称申请人能看到原因', async () => {
  const calls = mount([member({})])
  const apply = await screen.findByRole('region', { name: '加入申请' })
  fireEvent.click(within(apply).getByRole('button', { name: '不通过' }))
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('请写一句不通过的原因（会记入申请处理记录）')
  expect(alert).not.toHaveTextContent('申请人能看到')
  fireEvent.change(screen.getByLabelText('不通过的原因'), { target: { value: '不是本公司员工' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已处理：李四 暂不通过'))
  const decision = calls.find(([path]) => path.endsWith('/join-requests/r1/decision'))
  expect(decision?.[2]).toMatchObject({ decision: 'REJECTED', reason: '不是本公司员工', expected_version: 1 })
})
