// 职责体系主流程：职责设置（按职责看 / 按类别看）→ 改动摘要与影响范围 → 保存；菜单只给平台；人员页 7 张职责卡片；个人调整。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AdminSidebar from '../AdminSidebar'
import { adminApi } from '../api'
import { FarmClient } from '../api/farm'
import PeopleWorkspace from '../peopleBoard/PeopleWorkspace'
import RoleSettingsPage from './RoleSettingsPage'
import { BUILTIN_CATALOG, BUILTIN_ROLES, FACTORY_ROLE_ITEMS, adminRolesTransport, setRolesTransport } from './roles.api'

const roles = () => BUILTIN_ROLES.map(role => ({ ...role, item_keys: [...role.item_keys], people_count: role.role_code === 'FARMER' ? 42 : 5, company_count: 3 }))

/** 接到真实接口形状：adminApi.read / adminApi.mutate（mutate 的 idempotencyKey 由 http 层放进 Idempotency-Key 头）。 */
function mockAdmin() {
  setRolesTransport(adminRolesTransport)
  vi.spyOn(adminApi, 'read').mockImplementation(async (path: string) => {
    if (path === '/permission-items') return structuredClone(BUILTIN_CATALOG) as never
    if (path === '/role-definitions') return { items: roles() } as never
    throw new Error('unexpected ' + path)
  })
  return vi.spyOn(adminApi, 'mutate').mockImplementation(async (path: string, _method, payload) => ({
    version: 2, added: [], removed: [], people_count: 42, company_count: 3, path, payload,
  }) as never)
}

afterEach(() => { vi.restoreAllMocks(); setRolesTransport(null) })

const changes = () => screen.getByRole('region', { name: '改动摘要' })

it('按职责看：切到养殖员、打开“补苗”，底部显示改动与影响范围，保存带版本号与幂等键', async () => {
  const mutate = mockAdmin()
  render(<RoleSettingsPage />)
  fireEvent.click(await screen.findByRole('button', { name: /养殖员/ }))
  expect(within(changes()).getByText('没有改动')).toBeVisible()
  fireEvent.click(screen.getByRole('switch', { name: '补苗' }))
  expect(changes()).toHaveTextContent('养殖员将增加：补苗 · 影响 3 家公司 42 人')
  fireEvent.click(within(changes()).getByRole('button', { name: '保存' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledWith('/role-definitions/FARMER', 'PUT', expect.anything(), expect.anything()))
  const put = mutate.mock.calls.find(([, method]) => method === 'PUT')!
  expect(put[2]).toEqual({ item_keys: expect.arrayContaining([...FACTORY_ROLE_ITEMS.FARMER, 'supplement']), expected_version: 1 })
  expect((put[2] as { item_keys: string[] }).item_keys).toHaveLength(FACTORY_ROLE_ITEMS.FARMER.length + 1)
  expect(put[3]).toEqual({ idempotencyKey: expect.stringMatching(/\S{8,}/) })
  expect(await screen.findByRole('status')).toHaveTextContent('已保存，立即生效：养殖员（3 家公司 42 人）')
  expect(within(changes()).getByText('没有改动')).toBeVisible()
})

it('按类别看：点矩阵格子同样进入改动摘要；公司超级管理员一栏只读', async () => {
  mockAdmin()
  render(<RoleSettingsPage />)
  fireEvent.click(await screen.findByRole('radio', { name: '按类别看' }))
  expect(screen.getByRole('button', { name: '公司超级管理员 · 补苗' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '养殖员 · 补苗' }))
  expect(screen.getByRole('button', { name: '养殖员 · 补苗' })).toHaveAttribute('aria-pressed', 'true')
  expect(changes()).toHaveTextContent('养殖员将增加：补苗 · 影响 3 家公司 42 人')
})

it('菜单：只有平台超级管理员看到“职责设置”', () => {
  const { unmount } = render(<AdminSidebar page="people" />)
  expect(screen.queryByRole('link', { name: '职责设置' })).not.toBeInTheDocument()
  unmount()
  render(<AdminSidebar page="people" platformAdmin />)
  expect(screen.getByRole('link', { name: '职责设置' })).toHaveAttribute('href', '/?workspace=roles')
})

function mountPeople(options: { owner?: boolean } = {}) {
  const calls: Array<[string, string, unknown]> = []
  const member = {
    membership_id: 'm1', user_id: 'u1', display_name: '王小明', applicant_name: null, contact_phone: '13800000001', role_code: 'FARMER', status: 'ACTIVE',
    scope_mode: 'SCOPED', version: 3, identity_kind: 'APP_SEPARATE', admin_user_id: null, is_company_permission_owner: false, farm_access_summary: { active_scope_count: 2 },
  }
  const farmer = new Set(FACTORY_ROLE_ITEMS.FARMER)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
    calls.push([path, method, body])
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '海丰水产' }], has_more: false, next_cursor: null }
    if (path.endsWith('/bootstrap')) return { member: { user_id: 'me', role_code: options.owner ? 'COMPANY_ADMIN' : 'MANAGER', is_company_permission_owner: Boolean(options.owner), permissions: ['members.update'] }, units: [{ unit_id: 'p1', name: '1号塘' }], stations: [] }
    if (path.endsWith('/adjustments') && method === 'GET') return { role_code: 'FARMER', version: 4, items: BUILTIN_CATALOG.items.map(item => ({ key: item.key, on: farmer.has(item.key), by_role: farmer.has(item.key), adjusted: false })) }
    if (path.endsWith('/scopes')) return { items: [{ unit_id: 'p1' }] }
    if (path.includes('/members') && method === 'GET') return { items: [member], has_more: false, next_cursor: null }
    return { ok: true }
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  render(<PeopleWorkspace />)
  return calls
}

it('人员页改职责：弹出 7 张职责卡片（公司超级管理员不能在这里选），选场长保存', async () => {
  const calls = mountPeople()
  const list = await screen.findByRole('region', { name: '公司成员' })
  expect(within(list).queryByRole('button', { name: '个人调整' })).not.toBeInTheDocument()
  fireEvent.click(within(list).getByRole('button', { name: '改职责和塘' }))
  const picker = within(await screen.findByRole('radiogroup', { name: '职责' }))
  expect(picker.getAllByRole('radio').map(card => card.getAttribute('aria-label'))).toEqual(['公司超级管理员', '场长', '技术员', '养殖员', '仓管员', '设备员', '只看'])
  expect(picker.getByRole('radio', { name: '养殖员' })).toHaveAttribute('aria-checked', 'true')
  expect(picker.getByRole('radio', { name: '公司超级管理员' })).toBeDisabled()
  expect(screen.getByText(/能做/).closest('div')).toHaveTextContent('喂料')
  fireEvent.click(picker.getByRole('radio', { name: '场长' }))
  expect(screen.getByText(/能做/).closest('div')).toHaveTextContent('放苗')
  await waitFor(() => expect(screen.getByLabelText('1号塘')).toBeChecked())
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(calls.some(([path]) => path.endsWith('/members/m1/configuration'))).toBe(true))
  expect(calls.find(([path]) => path.endsWith('/members/m1/configuration'))![2]).toMatchObject({ role_code: 'MANAGER', expected_version: 3 })
})

it('个人调整（公司超级管理员）：打开“捕捞”→ 摘要“将多给 1 项：捕捞”→ 保存只提交差异', async () => {
  const calls = mountPeople({ owner: true })
  const list = await screen.findByRole('region', { name: '公司成员' })
  fireEvent.click(within(list).getByRole('button', { name: '个人调整' }))
  const drawer = within(await screen.findByRole('dialog', { name: '个人调整 · 王小明' }))
  const harvest = await drawer.findByRole('switch', { name: '捕捞' })
  expect(harvest).toHaveAttribute('aria-checked', 'false')
  expect(drawer.getByText('和养殖员的默认权限一样')).toBeVisible()
  fireEvent.click(harvest)
  expect(drawer.getByText('将多给 1 项：捕捞')).toBeVisible()
  expect(drawer.getByText('多给')).toBeVisible()
  fireEvent.click(drawer.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(calls.some(([path, method]) => method === 'PUT' && path.endsWith('/members/m1/adjustments'))).toBe(true))
  const put = calls.find(([path, method]) => method === 'PUT' && path.endsWith('/members/m1/adjustments'))!
  expect(put[0]).toBe('/organizations/o/members/m1/adjustments')
  expect(put[2]).toMatchObject({ adjust: { harvest: true }, expected_version: 4 })
  expect(await screen.findByText('已保存：王小明 的个人调整')).toBeVisible()
})
