// 公司管理：详情抽屉“编辑名称”（仅平台超级管理员）与行内“更多”整行可点。
import { readFileSync } from 'node:fs'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import OrganizationPage from './OrganizationPage'
import { resetCompanyNames, rememberCompanyNames, useCompanyNames } from '../companyContext'
import { AdminRequestError } from '../api/http'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, mutate } }))

const summary = { permission_owners: [], active_member_count: 2, station_count: 1, public_join_enabled: false }
const row = (name: string, version = 3) => ({ organization_id: 'o1', name, status: 'ACTIVE', version, management_summary: summary })
let current = row('东海渔业')

type Detail = { title: string; actions?: ReactNode } | null
function mount(roles = ['PLATFORM_SUPER_ADMIN']) {
  const details: Detail[] = []
  const onDetail = vi.fn((detail: Detail) => { details.push(detail) })
  render(<OrganizationPage actorId="u-admin" organizations={[]} roles={roles} onDetail={onDetail} renderTransition={() => <p>启用停用面板</p>} />)
  return { details, onDetail }
}
/** 打开公司详情，把抽屉里的操作区单独渲染出来（App 的抽屉另有测试）。 */
async function openActions(details: Detail[]) {
  fireEvent.click(await screen.findByRole('button', { name: '东海渔业' }))
  const actions = details.at(-1)?.actions
  render(<section aria-label="详情操作">{actions}</section>)
  return screen.getByRole('region', { name: '详情操作' })
}
function CompanyName() { const names = useCompanyNames(); return <output aria-label="缓存的公司名">{names.get('o1') ?? '无'}</output> }

beforeEach(() => {
  current = row('东海渔业')
  resetCompanyNames()
  read.mockReset().mockImplementation(async (path: string) => {
    if (path.startsWith('/organizations?')) return { items: [current], next_cursor: null, has_more: false }
    if (path === '/organizations/o1') return current
    return {}
  })
  mutate.mockReset()
})

it('平台超级管理员在详情里编辑名称：校验、去首尾空格、带版本提交；成功后关闭详情、刷新列表并更新公司名缓存', async () => {
  rememberCompanyNames([{ organization_id: 'o1', name: '东海渔业' }])
  render(<CompanyName />)
  mutate.mockImplementation(async (_path: string, _method: string, body: { name: string }) => { current = row(body.name, 4); return { organization_id: 'o1', name: body.name, version: 4 } })
  const { details, onDetail } = mount()
  const actions = await openActions(details)
  fireEvent.click(within(actions).getByRole('button', { name: '编辑名称' }))
  const input = within(actions).getByLabelText(/^公司名称/)
  expect(input).toHaveValue('东海渔业')
  fireEvent.change(input, { target: { value: '   ' } })
  fireEvent.click(within(actions).getByRole('button', { name: '保存名称' }))
  expect(within(actions).getByRole('alert')).toHaveTextContent('请填写公司名称')
  fireEvent.change(input, { target: { value: ' 东海渔业 ' } })
  fireEvent.click(within(actions).getByRole('button', { name: '保存名称' }))
  expect(within(actions).getByRole('alert')).toHaveTextContent('名称没有变化')
  expect(input).toHaveAttribute('maxlength', '256')
  fireEvent.change(input, { target: { value: '  东海渔业（舟山）  ' } })
  const reads = read.mock.calls.length
  fireEvent.click(within(actions).getByRole('button', { name: '保存名称' }))
  await waitFor(() => expect(screen.getByText('已把“东海渔业”改名为“东海渔业（舟山）”。')).toBeInTheDocument())
  expect(mutate).toHaveBeenCalledWith('/organizations/o1', 'PATCH', { name: '东海渔业（舟山）', version: 3 }, { version: 3 })
  expect(onDetail).toHaveBeenLastCalledWith(null)
  await waitFor(() => expect(read.mock.calls.length).toBeGreaterThan(reads))
  expect(await screen.findByRole('button', { name: '东海渔业（舟山）' })).toBeInTheDocument()
  expect(screen.getByRole('status', { name: '缓存的公司名' })).toHaveTextContent('东海渔业（舟山）')
})

it('版本冲突给出可读说明；结果不明时重读公司，名称已改好就算成功，不再提交第二次', async () => {
  mutate.mockRejectedValueOnce(new AdminRequestError('VERSION_CONFLICT', undefined, 'stale', 409))
  const { details } = mount()
  const actions = await openActions(details)
  fireEvent.click(within(actions).getByRole('button', { name: '编辑名称' }))
  fireEvent.change(within(actions).getByLabelText(/^公司名称/), { target: { value: '新名称' } })
  fireEvent.click(within(actions).getByRole('button', { name: '保存名称' }))
  expect(await within(actions).findByRole('alert')).toHaveTextContent('这家公司的资料刚被别人改过：请关闭详情、刷新列表后再改名')
  // 结果不明：服务端其实已经改好
  mutate.mockImplementationOnce(async () => { current = row('新名称', 4); throw new AdminRequestError('HTTP_503', undefined, 'unavailable', 503) })
  fireEvent.click(within(actions).getByRole('button', { name: '保存名称' }))
  await waitFor(() => expect(screen.getByText('已把“东海渔业”改名为“新名称”。')).toBeInTheDocument())
  expect(mutate).toHaveBeenCalledTimes(2)
  expect(read).toHaveBeenCalledWith('/organizations/o1')
})

it('结果不明且名称没改成：照实提示去刷新核对；其他错误按通用说明', async () => {
  mutate.mockRejectedValueOnce(new AdminRequestError('NETWORK_UNAVAILABLE', undefined, 'down', 0))
  const { details } = mount()
  const actions = await openActions(details)
  fireEvent.click(within(actions).getByRole('button', { name: '编辑名称' }))
  fireEvent.change(within(actions).getByLabelText(/^公司名称/), { target: { value: '新名称' } })
  fireEvent.click(within(actions).getByRole('button', { name: '保存名称' }))
  expect(await within(actions).findByRole('alert')).toHaveTextContent('改名结果还不确定')
  mutate.mockRejectedValueOnce(new AdminRequestError('FUNCTION_FORBIDDEN', undefined, 'forbidden', 403))
  fireEvent.click(within(actions).getByRole('button', { name: '保存名称' }))
  expect(await within(actions).findByRole('alert')).toHaveTextContent('当前账号没有此项权限')
  fireEvent.click(within(actions).getByRole('button', { name: '取消' }))
  expect(within(actions).getByRole('button', { name: '编辑名称' })).toBeInTheDocument()
})

it('不是平台超级管理员时详情里没有“编辑名称”', async () => {
  const access = await import('../PermissionContext')
  const owner = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access'], organization_id: 'o1', is_company_permission_owner: true, route_permissions: [] }
  const details: Detail[] = []
  render(<access.PermissionContext.Provider value={owner as never}><OrganizationPage actorId="u-1" organizations={[]} roles={['ORG_ADMIN']} onDetail={d => { details.push(d) }} renderTransition={() => null} /></access.PermissionContext.Provider>)
  const actions = await openActions(details)
  expect(within(actions).getByRole('button', { name: '人员与权限' })).toBeInTheDocument()
  expect(within(actions).queryByRole('button', { name: '编辑名称' })).not.toBeInTheDocument()
})

it('行内“更多”：整行都能点开（不只“更多”两个字），读屏名带公司名', async () => {
  mount()
  const more = await screen.findByText('更多', { selector: 'summary' })
  expect(more).toHaveAccessibleName('更多：东海渔业')
  await act(async () => { fireEvent.click(more) })
  const css = readFileSync('src/organizations/organizations.css', 'utf8')
  expect(css).toMatch(/\.org-more > summary \{[^}]*width: 100%[^}]*min-height: 32px/)
  expect(css).toMatch(/\.org-more > summary::-webkit-details-marker \{ display: none; \}/)
})

it('改名成功以服务端返回的名称为准（服务端可能规范化名称），不报“结果还不确定”', async () => {
  mutate.mockImplementation(async () => { current = row('ＡＢ渔业', 4); return { organization_id: 'o1', name: 'AB渔业', version: 4 } })
  const { details } = mount()
  const actions = await openActions(details)
  fireEvent.click(within(actions).getByRole('button', { name: '编辑名称' }))
  fireEvent.change(within(actions).getByLabelText(/^公司名称/), { target: { value: 'ＡＢ渔业' } })
  fireEvent.click(within(actions).getByRole('button', { name: '保存名称' }))
  await waitFor(() => expect(screen.getByText('已把“东海渔业”改名为“AB渔业”。')).toBeInTheDocument())
  expect(screen.queryByText(/改名结果还不确定/)).not.toBeInTheDocument()
  expect(mutate).toHaveBeenCalledTimes(1)
})

it('公司列表显示“类型”列：水产养殖 / 锦鲤', async () => {
  read.mockImplementation(async (path: string) => {
    if (path.startsWith('/organizations?')) return { items: [{ ...current, business_type: 'AQUACULTURE' }, { ...row('锦鲤一号'), organization_id: 'o2', business_type: 'KOI' }], next_cursor: null, has_more: false }
    return {}
  })
  mount()
  const koiRow = (await screen.findByRole('button', { name: '锦鲤一号' })).closest('tr')!
  expect(screen.getByRole('columnheader', { name: '类型' })).toBeInTheDocument()
  expect(within(koiRow).getByText('锦鲤')).toBeInTheDocument()
  const aquaRow = screen.getByRole('button', { name: '东海渔业' }).closest('tr')!
  expect(within(aquaRow).getByText('水产养殖')).toBeInTheDocument()
})

it('平台超级管理员在公司行“改类型”：弹窗确认文案、带版本 PATCH business_type，成功后提示并刷新列表', async () => {
  current = { ...row('东海渔业'), business_type: 'AQUACULTURE' } as typeof current
  mutate.mockImplementation(async () => { current = { ...row('东海渔业', 4), business_type: 'KOI' } as typeof current; return { organization_id: 'o1', name: '东海渔业', business_type: 'KOI', version: 4 } })
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '改类型' }))
  const dialog = screen.getByRole('alertdialog', { name: '把“东海渔业”改为锦鲤' })
  expect(dialog).toHaveTextContent('改为锦鲤后，这家公司的人下次进入小程序会看到锦鲤专用界面；原有的塘和预警设置不变。')
  expect(dialog).toHaveTextContent('当前类型：水产养殖')
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '改为锦鲤' })) })
  expect(mutate).toHaveBeenCalledWith('/organizations/o1', 'PATCH', { business_type: 'KOI', version: 3 }, { version: 3 })
  expect(await screen.findByText('已把“东海渔业”改为锦鲤。')).toBeInTheDocument()
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  const updated = (await screen.findByRole('button', { name: '东海渔业' })).closest('tr')!
  await waitFor(() => expect(within(updated).getByText('锦鲤')).toBeInTheDocument())
})

it('改类型：版本冲突给出可读说明；结果不明时重读公司，已改好就算成功，不再提交第二次', async () => {
  current = { ...row('东海渔业'), business_type: 'KOI' } as typeof current
  mutate.mockRejectedValueOnce(new AdminRequestError('VERSION_CONFLICT', undefined, 'stale', 409))
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '改类型' }))
  const dialog = screen.getByRole('alertdialog', { name: '把“东海渔业”改为水产养殖' })
  fireEvent.click(within(dialog).getByRole('button', { name: '改为水产养殖' }))
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('这家公司的资料刚被别人改过')
  mutate.mockImplementationOnce(async () => { current = { ...row('东海渔业', 4), business_type: 'AQUACULTURE' } as typeof current; throw new AdminRequestError('HTTP_503', undefined, 'unavailable', 503) })
  fireEvent.click(within(dialog).getByRole('button', { name: '改为水产养殖' }))
  expect(await screen.findByText('已把“东海渔业”改为水产养殖。')).toBeInTheDocument()
  expect(mutate).toHaveBeenCalledTimes(2)
  expect(read).toHaveBeenCalledWith('/organizations/o1')
})

it('点“超级管理员”那一列就能看名单、换人；还没有的也能点进去加', async () => {
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '超级管理员：还没有' }))
  expect(await screen.findByRole('dialog', { name: /东海渔业/ })).toBeInTheDocument()
})

it('不是平台超级管理员时公司行没有“改类型”', async () => {
  const access = await import('../PermissionContext')
  const owner = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access'], organization_id: 'o1', is_company_permission_owner: true, route_permissions: [] }
  current = { ...row('东海渔业'), business_type: 'KOI' } as typeof current
  render(<access.PermissionContext.Provider value={owner as never}><OrganizationPage actorId="u-1" organizations={[]} roles={['ORG_ADMIN']} onDetail={() => {}} renderTransition={() => null} /></access.PermissionContext.Provider>)
  expect(await screen.findByRole('button', { name: '东海渔业' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '改类型' })).not.toBeInTheDocument()
})

it('平台超级管理员在公司行里看到 AI 分析报告的开通状态（没有记录的公司算未开通）', async () => {
  const base = read.getMockImplementation()!
  read.mockImplementation(async (path: string) => path === '/organizations/ai-report-access'
    ? { items: [{ organization_id: 'other', enabled: true, version: 1, updated_at: null }] }
    : base(path))
  mount()
  const row = (await screen.findByRole('button', { name: '东海渔业' })).closest('tr') as HTMLElement
  expect(await within(row).findByText('未开通')).toBeInTheDocument()
  expect(within(row).getByRole('button', { name: '开通' })).toBeInTheDocument()
})

it('公司很多：读完所有页，按名称分页；能筛类型、按开通时间排；没读全就报错，不拿半份当全部', async () => {
  const all = Array.from({ length: 30 }, (_, i) => ({ ...row(`公司${30 - i}`), organization_id: `c${i}`, business_type: i % 10 ? 'AQUACULTURE' : 'KOI' }))
  let broken = false
  read.mockImplementation(async (path: string) => {
    if (!path.startsWith('/organizations?')) return {}
    if (path.includes('cursor=c2')) { if (broken) throw new AdminRequestError('NETWORK_UNAVAILABLE', undefined, 'down', 0); return { items: all.slice(18), next_cursor: null, has_more: false } }
    return { items: all.slice(0, 18), next_cursor: 'c2', has_more: true }
  })
  mount()
  const names = () => [...document.querySelectorAll('.org-link')].map(link => link.textContent)
  await waitFor(() => expect(names()).toHaveLength(20))
  expect(names().slice(0, 2)).toEqual(['公司1', '公司2'])
  fireEvent.change(screen.getByLabelText('排序'), { target: { value: 'opened' } })
  expect(names()[0]).toBe('公司1') // 最后开通的在前
  fireEvent.change(screen.getByLabelText('类型'), { target: { value: 'KOI' } })
  expect(names()).toEqual(['公司10', '公司20', '公司30'])
  broken = true
  cleanup()
  mount()
  expect(await screen.findByRole('alert')).toBeInTheDocument()
  expect(names()).toEqual([])
  expect(screen.queryByText(/还没有公司/)).not.toBeInTheDocument()
})
