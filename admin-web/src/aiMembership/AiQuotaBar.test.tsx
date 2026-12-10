// 顶栏 AI 额度细线：颜色分界、什么时候不显示、点开说明的文字与“查看额度”跳转、60 秒缓存与刷新。
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AdminTopbar, { resetTopbarContext } from '../AdminTopbar'
import { FarmClient } from '../api/farm'
import { PermissionContext } from '../PermissionContext'
import type { FunctionAccess } from '../functionPermissions'
import { FARM_COMPANY_EVENT } from '../pondBoard/useFarmCompany'
import { endDateText, type MembershipOverview } from './aiMembership.api'
import { AI_QUOTA_TTL_MS, quotaTone, readAiQuota, refreshAiQuota, resetAiQuota } from './aiQuota'

vi.mock('../api', () => ({ adminApi: { mode: 'api', changePassword: vi.fn(), listLogins: async () => [], read: async () => ({}) } }))

const overview = (patch: Partial<MembershipOverview> = {}): MembershipOverview => ({
  status: 'ACTIVE', expires_at: '2027-01-08T16:00:00+00:00', days_left: 31, percent: 47, warn: false, resets_at: '2026-12-13T16:00:00+00:00',
  bonus_notice: false, entitled_count: 1, can_manage: false, unavailable: false, ...patch,
})
/** 只属一家公司 org-a 的公司账号 */
const companyAccess = { organization_id: 'org-a', organization_permissions: [{ organization_id: 'org-a' }] } as unknown as FunctionAccess

function mockOverview(result: (path: string) => unknown) {
  return vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    const value = result(path)
    if (value instanceof Error) throw value
    return value as never
  })
}
const overviewCalls = (spy: ReturnType<typeof mockOverview>) => spy.mock.calls.filter(([path]) => /\/ai-membership$/.test(String(path)))

function renderTopbar({ platformAdmin = false, access = companyAccess }: { platformAdmin?: boolean; access?: FunctionAccess } = {}) {
  return render(<PermissionContext.Provider value={access}>
    <AdminTopbar user={{ displayName: '王师傅' }} context="甲水产公司" platformAdmin={platformAdmin} onLogout={vi.fn()} onPasswordChanged={vi.fn()} />
  </PermissionContext.Provider>)
}
const findBar = () => screen.findByRole('button', { name: /本周 AI 额度已用/ })

beforeEach(() => { resetAiQuota(); window.history.replaceState(null, '', '/') })
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); resetTopbarContext() })

describe('颜色分界（写死 50 / 80 / 90）', () => {
  it('49 绿、50 黄、79 黄、80 橙、89 橙、90 红、100 红', () => {
    expect([49, 50, 79, 80, 89, 90, 100].map(quotaTone)).toEqual(['ok', 'caution', 'caution', 'warn', 'warn', 'crit', 'crit'])
  })
  it.each([[49, 'ok'], [50, 'caution'], [80, 'warn'], [90, 'crit']])('细线 %i%% → %s，彩色长度等于百分比', async (percent, tone) => {
    mockOverview(path => path.endsWith('/ai-membership') ? overview({ percent }) : {})
    renderTopbar()
    const bar = await findBar()
    expect(bar).toHaveAttribute('data-tone', tone)
    expect(bar).toHaveAccessibleName(`本周 AI 额度已用 ${percent}%，点击查看说明`)
    expect(bar.querySelector<HTMLElement>('.ai-quota-bar__fill')!.style.width).toBe(`${percent}%`)
  })
  it('用完（100%）整条红；细线在顶栏里、是可聚焦的按钮', async () => {
    mockOverview(path => path.endsWith('/ai-membership') ? overview({ percent: 100 }) : {})
    renderTopbar()
    const bar = await findBar()
    expect(bar).toHaveAttribute('data-tone', 'crit')
    expect(bar.querySelector<HTMLElement>('.ai-quota-bar__fill')!.style.width).toBe('100%')
    expect(bar.tagName).toBe('BUTTON')
    expect(bar.closest('.topbar')).not.toBeNull()
    bar.focus()
    expect(bar).toHaveFocus()
  })
})

describe('什么时候不显示', () => {
  it('平台管理员：不显示，也不读 AI 会员', async () => {
    const spy = mockOverview(() => overview())
    renderTopbar({ platformAdmin: true })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
    expect(screen.queryByRole('button', { name: /本周 AI 额度已用/ })).not.toBeInTheDocument()
    expect(overviewCalls(spy)).toHaveLength(0)
  })
  it('保险查看账号：不显示，也不读 AI 会员', async () => {
    const spy = mockOverview(() => overview())
    renderTopbar({ access: { ...companyAccess, surface_mode: 'INSURER_SCREEN' } as FunctionAccess })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
    expect(screen.queryByRole('button', { name: /本周 AI 额度已用/ })).not.toBeInTheDocument()
    expect(overviewCalls(spy)).toHaveLength(0)
  })
  it('没有有效权益（percent=null）：不显示', async () => {
    const spy = mockOverview(path => path.endsWith('/ai-membership') ? overview({ status: 'NONE', percent: null, expires_at: null }) : {})
    renderTopbar()
    await waitFor(() => expect(overviewCalls(spy)).toHaveLength(1))
    await act(async () => {})
    expect(screen.queryByRole('button', { name: /本周 AI 额度已用/ })).not.toBeInTheDocument()
  })
  it('请求失败：不显示、不报错', async () => {
    const spy = mockOverview(path => path.endsWith('/ai-membership') ? new Error('HTTP_500') : {})
    renderTopbar()
    await waitFor(() => expect(overviewCalls(spy)).toHaveLength(1))
    await act(async () => {})
    expect(screen.queryByRole('button', { name: /本周 AI 额度已用/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
  it('多家公司且没选公司：不显示、不读；选了公司后按这家读', async () => {
    const spy = mockOverview(path => path === '/organizations/org-b/ai-membership' ? overview({ percent: 62 }) : {})
    renderTopbar({ access: { organization_permissions: [{ organization_id: 'org-a' }, { organization_id: 'org-b' }] } as unknown as FunctionAccess })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
    expect(overviewCalls(spy)).toHaveLength(0)
    act(() => { window.dispatchEvent(new CustomEvent(FARM_COMPANY_EVENT, { detail: 'org-b' })) })
    expect(await findBar()).toHaveAttribute('data-tone', 'caution')
  })
})

describe('点开说明', () => {
  it('标题、已用百分比、周一 00:00 重置、状态和到期日（最后一天）；不出现点数和金额；“查看额度”去 AI 会员页', async () => {
    mockOverview(path => path.endsWith('/ai-membership') ? overview({ percent: 47 }) : {})
    window.history.replaceState(null, '', '/?workspace=farm&company_id=org-a')
    const popstate = vi.fn()
    window.addEventListener('popstate', popstate)
    renderTopbar()
    fireEvent.click(await findBar())
    const dialog = screen.getByRole('dialog', { name: '本周 AI 额度' })
    expect(dialog).toHaveTextContent('本周已用 47%')
    expect(dialog).toHaveTextContent('每周一 00:00 重置')
    expect(dialog).toHaveTextContent('会员状态：已开通')
    expect(dialog).toHaveTextContent(`有效期至 ${endDateText('2027-01-08T16:00:00+00:00')}`)
    expect(endDateText('2027-01-08T16:00:00+00:00')).toBe('2027-01-08')
    expect(dialog).not.toHaveTextContent('本周 AI 已暂停')
    expect(dialog).not.toHaveTextContent(/点|元/)
    fireEvent.click(within(dialog).getByRole('button', { name: '查看额度' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    const query = new URLSearchParams(window.location.search)
    expect(query.get('workspace')).toBe('ai-membership')
    expect(query.get('company_id')).toBe('org-a')
    expect(popstate).toHaveBeenCalledTimes(1)
    window.removeEventListener('popstate', popstate)
  })
  it('用完时加一句“本周 AI 已暂停”；关闭按钮能关', async () => {
    mockOverview(path => path.endsWith('/ai-membership') ? overview({ percent: 100 }) : {})
    renderTopbar()
    fireEvent.click(await findBar())
    const dialog = screen.getByRole('dialog', { name: '本周 AI 额度' })
    expect(dialog).toHaveTextContent('本周已用 100%')
    expect(within(dialog).getByRole('note')).toHaveTextContent('本周 AI 已暂停，下周一自动恢复，也可以加量')
    fireEvent.click(within(dialog).getByRole('button', { name: '关闭' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})

describe('60 秒缓存', () => {
  it('同一家公司 60 秒内共用一次请求（含进行中的请求），过了 60 秒、换公司、刷新时重新取', async () => {
    const load = vi.fn(async (org: string) => ({ org }))
    const t0 = 1_000_000
    await Promise.all([readAiQuota('org-a', load, t0), readAiQuota('org-a', load, t0 + 10)])
    await readAiQuota('org-a', load, t0 + AI_QUOTA_TTL_MS - 1)
    expect(load).toHaveBeenCalledTimes(1)
    await readAiQuota('org-a', load, t0 + AI_QUOTA_TTL_MS)
    expect(load).toHaveBeenCalledTimes(2)
    await readAiQuota('org-b', load, t0 + AI_QUOTA_TTL_MS + 1)
    expect(load).toHaveBeenLastCalledWith('org-b')
    expect(load).toHaveBeenCalledTimes(3)
    refreshAiQuota()
    await readAiQuota('org-b', load, t0 + AI_QUOTA_TTL_MS + 2)
    expect(load).toHaveBeenCalledTimes(4)
  })
  it('请求失败按没有数据处理，同样 60 秒内不再打接口', async () => {
    const load = vi.fn(async () => { throw new Error('HTTP_500') })
    await expect(readAiQuota('org-a', load, 0)).resolves.toBeNull()
    await expect(readAiQuota('org-a', load, 1000)).resolves.toBeNull()
    expect(load).toHaveBeenCalledTimes(1)
  })
  it('两个顶栏同时挂着只请求一次；刷新事件（用完一次 AI、离开 AI 会员页）后重新取并更新颜色', async () => {
    let percent = 47
    const spy = mockOverview(path => path.endsWith('/ai-membership') ? overview({ percent }) : {})
    renderTopbar()
    renderTopbar()
    await waitFor(() => expect(screen.getAllByRole('button', { name: /本周 AI 额度已用 47%/ })).toHaveLength(2))
    expect(overviewCalls(spy)).toHaveLength(1)
    percent = 95
    act(() => refreshAiQuota())
    await waitFor(() => expect(screen.getAllByRole('button', { name: /本周 AI 额度已用 95%/ })).toHaveLength(2))
    expect(overviewCalls(spy)).toHaveLength(2)
    expect(screen.getAllByRole('button', { name: /本周 AI 额度已用/ })[0]).toHaveAttribute('data-tone', 'crit')
  })
})
