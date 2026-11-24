// 职责体系主流程：职责设置（按职责看 / 按类别看）→ 改动摘要与影响范围 → 保存；菜单只给平台；人员页 7 张职责卡片；个人调整。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AdminSidebar, { adminPageAllowed } from '../AdminSidebar'
import type { FunctionAccess } from '../functionPermissions'
import { adminApi } from '../api'
import { FarmClient } from '../api/farm'
import PeopleWorkspace from '../peopleBoard/PeopleWorkspace'
import RoleSettingsPage from './RoleSettingsPage'
import { BUILTIN_CATALOG, BUILTIN_ROLES, FACTORY_ROLE_ITEMS, adminRolesTransport, setRolesTransport } from './roles.api'

const roles = () => BUILTIN_ROLES.map(role => ({ ...role, item_keys: [...role.item_keys], people_count: role.role_code === 'FARMER' ? 42 : 5, company_count: 3 }))

/** 接到真实接口形状：adminApi.read / adminApi.mutate（mutate 的 idempotencyKey 由 http 层放进 Idempotency-Key 头）。 */
function mockAdmin(fresh?: () => ReturnType<typeof roles> | undefined) {
  setRolesTransport(adminRolesTransport)
  vi.spyOn(adminApi, 'read').mockImplementation(async (path: string) => {
    if (path === '/permission-items') return structuredClone(BUILTIN_CATALOG) as never
    if (path === '/role-definitions') return { items: fresh?.() ?? roles() } as never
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

it('菜单：人员高级设置、后台登录账号只给平台超级管理员（公司超级管理员、旧后台账号都看不到）', () => {
  const routes = [['/function-permissions', 'iam:user:read'], ['/users', 'iam:user:read']].map(([path, code]) => ({ path: '/api/iot/admin/v1' + path, method: 'GET', permission_code: code, surface: 'BACKEND' }))
  const owner: FunctionAccess = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'iam:user:read'], is_company_permission_owner: true, route_permissions: routes }
  for (const page of ['permissions', 'identity', 'roles'] as const) {
    expect(adminPageAllowed(page, owner)).toBe(false) // 公司超级管理员（即使带着旧授权码）
    expect(adminPageAllowed(page, undefined)).toBe(false) // 没有 route_permissions 的旧后台账号（如 ORG_ADMIN）
  }
  expect(adminPageAllowed('identity', owner, true)).toBe(true)
  const { unmount } = render(<AdminSidebar page="health" companyAccess={owner} />)
  for (const name of ['人员高级设置', '后台登录账号', '职责设置']) expect(screen.queryByRole('link', { name })).not.toBeInTheDocument()
  unmount()
  render(<AdminSidebar page="identity" platformAdmin />)
  for (const name of ['人员高级设置', '后台登录账号']) expect(screen.getByRole('link', { name })).toBeInTheDocument()
})

it('同码的项不单独开关：“查看接入消息与拒绝”跟随“看读数和曲线”，关主项时一起去掉', async () => {
  const mutate = mockAdmin()
  render(<RoleSettingsPage />)
  fireEvent.click(await screen.findByRole('switch', { name: '看读数和曲线' }))
  expect(changes()).toHaveTextContent('养殖员将去掉：看读数和曲线 · 影响')
  expect(changes()).not.toHaveTextContent('接入消息')
  fireEvent.click(screen.getByRole('radio', { name: /运维/ }))
  const follower = screen.getByRole('switch', { name: '查看接入消息与拒绝' })
  expect(follower).toBeDisabled()
  expect(follower).toHaveAttribute('aria-checked', 'false')
  expect(screen.getByText('跟随“看读数和曲线”')).toBeVisible()
  fireEvent.click(screen.getByRole('radio', { name: '按类别看' }))
  fireEvent.click(screen.getByRole('button', { name: /数据与大屏/ }))
  expect(screen.getByRole('button', { name: '养殖员 · 查看接入消息与拒绝' })).toBeDisabled()
  fireEvent.click(within(changes()).getByRole('button', { name: '保存' }))
  await waitFor(() => expect(mutate.mock.calls.some(([, method]) => method === 'PUT')).toBe(true))
  const keys = (mutate.mock.calls.find(([, method]) => method === 'PUT')![2] as { item_keys: string[] }).item_keys
  expect(keys).not.toContain('view_readings')
  expect(keys).not.toContain('ingest_messages')
})

it('版本冲突：重读后把自己的改动套到最新默认上，不把别人刚加的项冲掉；摘要只显示自己的改动', async () => {
  let reads = 0
  const mutate = mockAdmin(() => {
    reads += 1
    if (reads < 2) return undefined
    return roles().map(role => role.role_code === 'FARMER' ? { ...role, version: 2, item_keys: [...role.item_keys, 'harvest'] } : role)
  })
  let puts = 0
  mutate.mockImplementation(async (_path, method) => {
    if (method === 'PUT' && (puts += 1) === 1) throw Object.assign(new Error('conflict'), { reasonCode: 'VERSION_CONFLICT', status: 409 })
    return { version: 3, added: [], removed: [], people_count: 42, company_count: 3 } as never
  })
  render(<RoleSettingsPage />)
  fireEvent.click(await screen.findByRole('switch', { name: '补苗' }))
  fireEvent.click(within(changes()).getByRole('button', { name: '保存' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('刚被别人改过')
  await waitFor(() => expect(screen.getByRole('switch', { name: '捕捞' })).toHaveAttribute('aria-checked', 'true'))
  expect(changes()).toHaveTextContent('养殖员将增加：补苗 · 影响')
  expect(changes()).not.toHaveTextContent('捕捞')
  fireEvent.click(within(changes()).getByRole('button', { name: '保存' }))
  await waitFor(() => expect(puts).toBe(2))
  const second = mutate.mock.calls.filter(([, method]) => method === 'PUT')[1]
  expect(second[2]).toMatchObject({ expected_version: 2 })
  expect((second[2] as { item_keys: string[] }).item_keys).toEqual(expect.arrayContaining(['supplement', 'harvest']))
})

it('修改记录：按职责看时显示当前职责最近的改动（时间、谁、改名、增加 / 去掉）', async () => {
  mockAdmin()
  const read = vi.mocked(adminApi.read)
  const fallback = read.getMockImplementation()!
  read.mockImplementation(async (path: string) => {
    if (path === '/role-definitions/FARMER/events?limit=20') {
      return { items: [{ at: '2026-11-24T02:30:00Z', actor_name: '李平台', added: ['补苗'], removed: ['拍照上传'], renamed: { from: '养殖员', to: '养殖工' } }] } as never
    }
    return fallback(path) as never
  })
  render(<RoleSettingsPage />)
  const history = within(await screen.findByRole('region', { name: '修改记录' }))
  expect(await history.findByText('改名：养殖员 → 养殖工')).toBeVisible()
  expect(history.getByText(/李平台/)).toHaveTextContent('2026/11/24 10:30 · 李平台')
  expect(history.getByText('增加：补苗')).toBeVisible()
  expect(history.getByText('去掉：拍照上传')).toBeVisible()
})

it('职责改名：行内改名称后与项一起保存，PUT 带 name，不带没改的说明', async () => {
  const mutate = mockAdmin()
  render(<RoleSettingsPage />)
  fireEvent.click(await screen.findByRole('button', { name: '改名称和说明' }))
  fireEvent.change(screen.getByRole('textbox', { name: '名称' }), { target: { value: ' 养殖工 ' } })
  expect(changes()).toHaveTextContent('养殖员将改名为“养殖工”')
  fireEvent.click(within(changes()).getByRole('button', { name: '保存' }))
  await waitFor(() => expect(mutate.mock.calls.some(([, method]) => method === 'PUT')).toBe(true))
  const put = mutate.mock.calls.find(([, method]) => method === 'PUT')!
  expect(put[0]).toBe('/role-definitions/FARMER')
  expect(put[2]).toEqual({ item_keys: expect.arrayContaining([...FACTORY_ROLE_ITEMS.FARMER]), expected_version: 1, name: '养殖工' })
  expect(await screen.findByRole('status')).toHaveTextContent('已保存，立即生效：养殖工')
  expect(screen.getByRole('heading', { level: 2, name: '养殖工' })).toBeVisible()
})

it('人员名单：有个人调整的成员显示“养殖员 · 另加 N 项”', async () => {
  mountPeople({ owner: true, adjusted: 2 })
  const table = await screen.findByRole('table', { name: '人员名单' })
  const row = within(table).getByText('王小明').closest('tr') as HTMLElement
  expect(within(row).getByText('养殖员 · 另加 2 项')).toBeVisible()
})

function mountPeople(options: { owner?: boolean; adjusted?: number } = {}) {
  const calls: Array<[string, string, unknown]> = []
  const member = {
    membership_id: 'm1', user_id: 'u1', display_name: '王小明', applicant_name: null, contact_phone: '13800000001', role_code: 'FARMER', status: 'ACTIVE',
    scope_mode: 'SCOPED', version: 3, identity_kind: 'APP_SEPARATE', admin_user_id: null, is_company_permission_owner: false, farm_access_summary: { active_scope_count: 2 },
    adjusted_count: options.adjusted ?? 0, can_manage: true, scope: { mode: 'UNITS', station_ids: [], unit_ids: ['p1'], label: '1 口塘' },
  }
  const farmer = new Set(FACTORY_ROLE_ITEMS.FARMER)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
    calls.push([path, method, body])
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '海丰水产' }], has_more: false, next_cursor: null }
    if (path.endsWith('/bootstrap')) return { member: { user_id: 'me', role_code: options.owner ? 'COMPANY_ADMIN' : 'MANAGER', is_company_permission_owner: Boolean(options.owner), permissions: ['members.update'] }, units: [{ unit_id: 'p1', name: '1号塘', station_id: 's1' }], stations: [{ station_id: 's1', name: '东平基地' }] }
    if (path.endsWith('/adjustments') && method === 'GET') return { role_code: 'FARMER', version: 4, items: BUILTIN_CATALOG.items.map(item => ({ key: item.key, on: farmer.has(item.key), by_role: farmer.has(item.key), adjusted: false })) }
    if (path.endsWith('/me/member-authority')) return options.owner
      ? { kind: 'SUPER_ADMIN', station_ids: [], all_company: true, can_adjust: true, assignable_roles: ['COMPANY_ADMIN', 'MANAGER', 'TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER'], pending_count: 0 }
      : { kind: 'STATION_MANAGER', station_ids: [], all_company: true, can_adjust: false, assignable_roles: ['TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER'], pending_count: 0 }
    if (path.includes('/join-requests')) return { items: [] }
    if (path.includes('/members') && method === 'GET') return { items: [member, { ...member, membership_id: 'm0', user_id: 'u0', display_name: '张建国', role_code: 'COMPANY_ADMIN', scope_mode: 'ALL_COMPANY', is_company_permission_owner: true }], has_more: false, next_cursor: null }
    return { ok: true }
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  render(<PeopleWorkspace />)
  return calls
}

it('人员页改职责（场长）：职责卡片没有公司超级管理员和场长，选技术员保存走 assignment', async () => {
  const calls = mountPeople()
  const table = await screen.findByRole('table', { name: '人员名单' })
  fireEvent.click(within(table).getByText('王小明'))
  const profile = within(await screen.findByRole('dialog', { name: '王小明' }))
  // 不是超管：人员资料里没有个人调整
  expect(profile.queryByRole('button', { name: '调整' })).not.toBeInTheDocument()
  fireEvent.click(profile.getByRole('button', { name: '改职责和塘' }))
  const picker = within(await screen.findByRole('radiogroup', { name: '职责' }))
  expect(picker.getAllByRole('radio').map(card => card.getAttribute('aria-label'))).toEqual(['技术员', '养殖员', '仓管员', '设备员', '只看'])
  expect(picker.getByRole('radio', { name: '养殖员' })).toHaveAttribute('aria-checked', 'true')
  expect(screen.getByText(/能做/).closest('div')).toHaveTextContent('喂料')
  fireEvent.click(picker.getByRole('radio', { name: '技术员' }))
  expect(screen.getByLabelText('1号塘')).toBeChecked()
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(calls.some(([path]) => path.endsWith('/members/m1/assignment'))).toBe(true))
  expect(calls.find(([path]) => path.endsWith('/members/m1/assignment'))![2]).toMatchObject({ role_code: 'TECHNICIAN', expected_version: 3, scope: { mode: 'UNITS', unit_ids: ['p1'] } })
})

it('个人调整（公司超级管理员）：打开“捕捞”→ 摘要“将多给 1 项：捕捞”→ 保存只提交差异', async () => {
  const calls = mountPeople({ owner: true })
  fireEvent.click(within(await screen.findByRole('table', { name: '人员名单' })).getByText('王小明'))
  fireEvent.click(within(await screen.findByRole('dialog', { name: '王小明' })).getByRole('button', { name: '调整' }))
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
