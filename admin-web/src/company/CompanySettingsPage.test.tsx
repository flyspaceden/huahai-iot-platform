// 公司设置主流程：公开申请开关带版本保存、被别人改过显示最新值、添加超级管理员走后台接口（带操作编号）、非超管看不到。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient, FarmRequestError } from '../api/farm'
import CompanySettingsPage from './CompanySettingsPage'
import { openCompany } from '../test/farmCompany'

const admin = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read: admin.read, mutate: admin.mutate } }))

type Handler = (path: string, method: string, body: Record<string, unknown> | undefined) => unknown
function mount(options: { kind?: string; handler?: Handler } = {}) {
  const calls: Array<[string, string, Record<string, unknown> | undefined]> = []
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
    const payload = body as Record<string, unknown> | undefined
    calls.push([path, method, payload])
    const custom = options.handler?.(path, method, payload)
    if (custom !== undefined) { if (custom instanceof Error) throw custom; return custom }
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '海丰水产' }], has_more: false, next_cursor: null }
    if (path.endsWith('/bootstrap')) return { organization: { organization_id: 'o', name: '海丰水产' }, member: { user_id: 'me', role_code: 'COMPANY_ADMIN', is_company_permission_owner: options.kind !== 'STATION_MANAGER' }, stations: [], units: [] }
    if (path.endsWith('/me/member-authority')) return { kind: options.kind ?? 'SUPER_ADMIN', station_ids: [], all_company: true, can_adjust: true, assignable_roles: [], pending_count: 0 }
    if (path.endsWith('/directory-settings') && method === 'GET') return { organization_id: 'o', public_join_enabled: true, public_summary: '', version: 4 }
    if (path.endsWith('/directory-settings') && method === 'PATCH') return { organization_id: 'o', public_join_enabled: payload?.public_join_enabled, public_summary: '', version: 5 }
    return { ok: true }
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  admin.read.mockResolvedValue({ items: [{ user_id: 'u1', display_name: '示例负责人', phone_masked: '+86138****0000', wechat_bound: true, status: 'ACTIVE' }] })
  render(<CompanySettingsPage />)
  return calls
}
beforeEach(() => openCompany('o'))
afterEach(() => { vi.restoreAllMocks(); admin.read.mockReset(); admin.mutate.mockReset(); window.history.replaceState(null, '', '/') })

it('超管：公司名称只读；关掉公开申请开关时带版本保存', async () => {
  const calls = mount()
  expect(await screen.findByText('海丰水产', { selector: '.company-settings__name' })).toBeVisible()
  const toggle = await screen.findByRole('switch', { name: '允许在小程序里搜索到本公司并申请加入' })
  expect(toggle).toHaveAttribute('aria-checked', 'true')
  fireEvent.click(toggle)
  await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'false'))
  const patch = calls.find(([path, method]) => method === 'PATCH' && path.endsWith('/directory-settings'))!
  expect(patch[0]).toBe('/organizations/o/directory-settings')
  expect(patch[2]).toMatchObject({ expected_version: 4, public_join_enabled: false, client_command_id: expect.any(String) })
  expect(within(screen.getByRole('list', { name: '超级管理员名单' })).getByText('示例负责人')).toBeVisible()
})

it('开关被别人刚改过：提示是谁改的并显示最新值', async () => {
  let reads = 0
  mount({ handler: (path, method) => {
    if (path.endsWith('/directory-settings') && method === 'PATCH') return new FarmRequestError('VERSION_CONFLICT', '版本冲突', 409)
    if (path.endsWith('/directory-settings') && method === 'GET') { reads += 1; return { organization_id: 'o', public_join_enabled: reads === 1, public_summary: '', version: 4 + reads, updated_by_name: '示例成员乙' } }
  } })
  const toggle = await screen.findByRole('switch', { name: '允许在小程序里搜索到本公司并申请加入' })
  fireEvent.click(toggle)
  expect(await screen.findByRole('alert')).toHaveTextContent('这个设置刚被示例成员乙改过，已显示最新的设置。')
  expect(screen.getByRole('switch', { name: '允许在小程序里搜索到本公司并申请加入' })).toHaveAttribute('aria-checked', 'false')
})

it('添加超级管理员：姓名、手机号两项，提交到后台接口并带操作编号', async () => {
  mount()
  admin.mutate.mockResolvedValue({ user_id: 'u2', display_name: '示例成员丙', phone_masked: '+86139****1111', reused: false })
  const card = (await screen.findByRole('heading', { name: '超级管理员' })).closest('section')!
  fireEvent.click(within(card).getByRole('button', { name: '添加' }))
  const drawer = within(await screen.findByRole('dialog', { name: '超级管理员 · 海丰水产' }))
  fireEvent.change(drawer.getByLabelText('姓名'), { target: { value: '示例成员丙' } })
  fireEvent.change(drawer.getByLabelText('手机号'), { target: { value: '13911111111' } })
  fireEvent.click(drawer.getByRole('button', { name: '添加' }))
  expect(await drawer.findByText('示例成员丙 已添加为超级管理员')).toBeVisible()
  expect(admin.mutate).toHaveBeenCalledWith('/organizations/o/super-admins', 'POST', { name: '示例成员丙', phone: '13911111111' }, { idempotencyKey: expect.any(String) })
})

it('场长打开公司设置：只说明由公司超级管理员修改，不读设置', async () => {
  const calls = mount({ kind: 'STATION_MANAGER' })
  expect(await screen.findByText('公司设置只有公司超级管理员可以修改')).toBeVisible()
  expect(calls.some(([path]) => path.endsWith('/directory-settings'))).toBe(false)
  expect(screen.queryByRole('switch')).not.toBeInTheDocument()
})
