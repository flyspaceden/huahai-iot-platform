// 顶栏 AI 额度细线：颜色分界、什么时候不显示、细线公司与顶栏公司名一致、点开说明的文字与“查看额度”、
// 60 秒缓存、定时重取 / 隐藏标签页 / 卸载、换公司旧数据保护、刷新事件合并、识别结束时刷新。
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import AdminTopbar, { resetTopbarContext } from '../AdminTopbar'
import { FarmClient } from '../api/farm'
import { PermissionContext } from '../PermissionContext'
import type { FunctionAccess } from '../functionPermissions'
import { topbarCompany } from '../companyContext'
import { kbJob } from '../kbRecognition/testFixtures'
import { useKbJobPolling } from '../kbRecognition/useKbJobPolling'
import type { KbApi } from '../kbRecognition/kbRecognition.api'
import { endDateText, type MembershipOverview } from './aiMembership.api'
import { AI_QUOTA_CHANGED_EVENT, AI_QUOTA_REFRESH_DEBOUNCE_MS, AI_QUOTA_TTL_MS, quotaTone, readAiQuota, refreshAiQuota, resetAiQuota } from './aiQuota'

vi.mock('../api', () => ({ adminApi: { mode: 'api', changePassword: vi.fn(), listLogins: async () => [], read: async () => ({}) } }))

const overview = (patch: Partial<MembershipOverview> = {}): MembershipOverview => ({
  status: 'ACTIVE', expires_at: '2027-01-08T16:00:00+00:00', days_left: 31, percent: 47, warn: false, resets_at: '2026-12-13T16:00:00+00:00',
  bonus_notice: false, entitled_count: 1, can_manage: false, unavailable: false, ...patch,
})
const companyAccess = { organization_id: 'org-a', organization_permissions: [{ organization_id: 'org-a' }, { organization_id: 'org-b' }] } as unknown as FunctionAccess

function mockOverview(result: (path: string) => unknown) {
  return vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    const value = result(path)
    if (value instanceof Error) throw value
    return value as never
  })
}
const overviewCalls = (spy: ReturnType<typeof mockOverview>) => spy.mock.calls.filter(([path]) => /\/ai-membership$/.test(String(path)))

interface TopbarProps { platformAdmin?: boolean; access?: FunctionAccess; companyId?: string; context?: string; onOpen?: () => void }
const topbar = ({ platformAdmin = false, access = companyAccess, companyId = 'org-a', context = '甲水产公司', onOpen }: TopbarProps = {}) =>
  <PermissionContext.Provider value={access}>
    <AdminTopbar user={{ displayName: '王师傅' }} context={context} companyId={companyId} platformAdmin={platformAdmin} onLogout={vi.fn()} onPasswordChanged={vi.fn()} onOpenAiMembership={onOpen} />
  </PermissionContext.Provider>
const renderTopbar = (props: TopbarProps = {}) => render(topbar(props))
const findBar = () => screen.findByRole('button', { name: /本周 AI 额度已用/ })
const queryBar = () => screen.queryByRole('button', { name: /本周 AI 额度已用/ })
const settle = () => act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
function setHidden(value: boolean) {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => value ? 'hidden' : 'visible' })
}

beforeEach(() => { resetAiQuota(); resetTopbarContext(); setHidden(false) })
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); resetTopbarContext(); setHidden(false) })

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
    await settle()
    expect(queryBar()).not.toBeInTheDocument()
    expect(overviewCalls(spy)).toHaveLength(0)
  })
  it('保险查看账号：不显示，也不读 AI 会员', async () => {
    const spy = mockOverview(() => overview())
    renderTopbar({ access: { ...companyAccess, surface_mode: 'INSURER_SCREEN' } as FunctionAccess })
    await settle()
    expect(queryBar()).not.toBeInTheDocument()
    expect(overviewCalls(spy)).toHaveLength(0)
  })
  it('顶栏没有公司（多家公司未选、取不到公司名）：不显示、不读', async () => {
    const spy = mockOverview(() => overview())
    renderTopbar({ companyId: '', context: '' })
    await settle()
    expect(queryBar()).not.toBeInTheDocument()
    expect(overviewCalls(spy)).toHaveLength(0)
  })
  it('没有有效权益（percent=null）：不显示', async () => {
    const spy = mockOverview(path => path.endsWith('/ai-membership') ? overview({ status: 'NONE', percent: null, expires_at: null }) : {})
    renderTopbar()
    await waitFor(() => expect(overviewCalls(spy)).toHaveLength(1))
    await settle()
    expect(queryBar()).not.toBeInTheDocument()
  })
  it('请求失败：不显示、不报错', async () => {
    const spy = mockOverview(path => path.endsWith('/ai-membership') ? new Error('HTTP_500') : {})
    renderTopbar()
    await waitFor(() => expect(overviewCalls(spy)).toHaveLength(1))
    await settle()
    expect(queryBar()).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('细线的公司 = 顶栏显示的公司', () => {
  const names = new Map([['org-a', '甲水产公司'], ['org-b', '乙渔业公司']])
  const multi = { platformAdmin: false, names, allowedCompanyIds: new Set(['org-a', 'org-b']) }
  it('topbarCompany 的编号总是对应顶栏显示的公司名', () => {
    // 基地级页面：用所选基地的公司，不用地址栏残留的公司
    expect(topbarCompany({ ...multi, page: 'telemetry', companyId: 'org-b', station: { organizationId: 'org-a' } })).toEqual({ id: 'org-a', name: '甲水产公司' })
    // 公司级页面：用地址栏的公司
    expect(topbarCompany({ ...multi, page: 'ai-membership', companyId: 'org-b', station: { organizationId: 'org-a' } })).toEqual({ id: 'org-b', name: '乙渔业公司' })
    // 只属一家公司：地址栏残留别家公司也按自己这家
    expect(topbarCompany({ ...multi, page: 'alerts', companyId: 'org-b', soleCompanyId: 'org-a' })).toEqual({ id: 'org-a', name: '甲水产公司' })
    // 别家公司不在可访问范围：不认
    expect(topbarCompany({ ...multi, page: 'alerts', companyId: 'org-x', allowedCompanyIds: new Set(['org-a']) })).toEqual({ id: '', name: '' })
    // 平台管理员在平台页面：没有公司
    expect(topbarCompany({ platformAdmin: true, names, page: 'audit', companyId: 'org-a' })).toEqual({ id: '', name: '全部公司' })
  })
  it('顶栏换了公司，细线跟着换；新公司结果回来前不显示上一家的线', async () => {
    let releaseB: (value: MembershipOverview) => void = () => {}
    vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
      if (path === '/organizations/org-a/ai-membership') return overview({ percent: 30 }) as never
      if (path === '/organizations/org-b/ai-membership') return new Promise<MembershipOverview>(resolve => { releaseB = resolve }) as never
      return {} as never
    })
    const { rerender } = renderTopbar()
    expect(await findBar()).toHaveAttribute('data-tone', 'ok')
    rerender(topbar({ companyId: 'org-b', context: '乙渔业公司' }))
    expect(queryBar()).not.toBeInTheDocument()
    await act(async () => { releaseB(overview({ percent: 85 })) })
    expect(await findBar()).toHaveAttribute('data-tone', 'warn')
  })
})

describe('点开说明', () => {
  it('写明公司、已用百分比、周一 00:00 重置、状态和到期日（最后一天）；不出现点数和金额；“查看额度”交给外壳切页', async () => {
    mockOverview(path => path.endsWith('/ai-membership') ? overview({ percent: 47 }) : {})
    const onOpen = vi.fn()
    renderTopbar({ onOpen })
    fireEvent.click(await findBar())
    const dialog = screen.getByRole('dialog', { name: '本周 AI 额度' })
    expect(dialog.querySelector('.ai-quota-detail > p')).toHaveTextContent('公司：甲水产公司')
    expect(dialog).toHaveTextContent('本周已用 47%')
    expect(dialog).toHaveTextContent('每周一 00:00 重置')
    expect(dialog).toHaveTextContent('会员状态：已开通')
    expect(dialog).toHaveTextContent(`有效期至 ${endDateText('2027-01-08T16:00:00+00:00')}`)
    expect(endDateText('2027-01-08T16:00:00+00:00')).toBe('2027-01-08')
    expect(dialog).not.toHaveTextContent('本周 AI 已暂停')
    expect(dialog).not.toHaveTextContent(/点数|元|¥|积分|余额|剩余/)
    fireEvent.click(within(dialog).getByRole('button', { name: '查看额度' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(onOpen).toHaveBeenCalledTimes(1)
    expect(onOpen).toHaveBeenCalledWith('org-a')
  })
  it('用完时加一句“本周 AI 已暂停”；关闭按钮能关', async () => {
    mockOverview(path => path.endsWith('/ai-membership') ? overview({ percent: 100 }) : {})
    renderTopbar()
    fireEvent.click(await findBar())
    const dialog = screen.getByRole('dialog', { name: '本周 AI 额度' })
    expect(dialog).toHaveTextContent('本周已用 100%')
    expect(within(dialog).getByRole('note')).toHaveTextContent('本周 AI 已暂停，下周一自动恢复，也可以加量。')
    fireEvent.click(within(dialog).getByRole('button', { name: '关闭' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})

describe('60 秒缓存与刷新', () => {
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
  it('几乎同时的多次刷新合成一次通知', async () => {
    vi.useFakeTimers()
    const changed = vi.fn()
    window.addEventListener(AI_QUOTA_CHANGED_EVENT, changed)
    refreshAiQuota(); refreshAiQuota(); refreshAiQuota()
    expect(changed).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(AI_QUOTA_REFRESH_DEBOUNCE_MS)
    expect(changed).toHaveBeenCalledTimes(1)
    window.removeEventListener(AI_QUOTA_CHANGED_EVENT, changed)
  })
  it('两个顶栏同时挂着只请求一次；刷新后重新取并更新颜色', async () => {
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
  it('每次取完 60 秒再取；中途刷新后从刷新时重新计时；标签页隐藏时不取、回到前台立即取；卸载后不再取', async () => {
    vi.useFakeTimers()
    let percent = 10
    const spy = mockOverview(path => path.endsWith('/ai-membership') ? overview({ percent }) : {})
    const { unmount } = renderTopbar()
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(overviewCalls(spy)).toHaveLength(1)
    // 第 10 秒刷新：重新取，并从这里重新计 60 秒
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000 - AI_QUOTA_REFRESH_DEBOUNCE_MS); refreshAiQuota(); await vi.advanceTimersByTimeAsync(AI_QUOTA_REFRESH_DEBOUNCE_MS) })
    expect(overviewCalls(spy)).toHaveLength(2)
    await act(async () => { await vi.advanceTimersByTimeAsync(AI_QUOTA_TTL_MS - 1) })
    expect(overviewCalls(spy)).toHaveLength(2)
    percent = 60
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(overviewCalls(spy)).toHaveLength(3)
    expect(queryBar()).toHaveAttribute('data-tone', 'caution')
    // 隐藏：到点也不取
    setHidden(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(AI_QUOTA_TTL_MS * 2) })
    expect(overviewCalls(spy)).toHaveLength(3)
    // 回到前台：立即取
    setHidden(false)
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); await vi.advanceTimersByTimeAsync(0) })
    expect(overviewCalls(spy)).toHaveLength(4)
    unmount()
    await act(async () => { await vi.advanceTimersByTimeAsync(AI_QUOTA_TTL_MS * 3); refreshAiQuota(); await vi.advanceTimersByTimeAsync(AI_QUOTA_REFRESH_DEBOUNCE_MS) })
    expect(overviewCalls(spy)).toHaveLength(4)
  })
})

describe('刷新点', () => {
  it('拍照识别轮询到任务结束时通知细线刷新；还在跑时不通知', async () => {
    vi.useFakeTimers()
    const changed = vi.fn()
    window.addEventListener(AI_QUOTA_CHANGED_EVENT, changed)
    const states = ['RUNNING', 'SUCCEEDED'] as const
    let call = 0
    const api = { getJob: vi.fn(async () => kbJob({ job_id: 'j1', state: states[Math.min(call++, 1)] })) } as unknown as KbApi
    const initial = kbJob({ job_id: 'j1', state: 'QUEUED' })
    renderHook(() => useKbJobPolling(api, initial))
    await act(async () => { await vi.advanceTimersByTimeAsync(1000 + AI_QUOTA_REFRESH_DEBOUNCE_MS) })
    expect(api.getJob).toHaveBeenCalledTimes(1)
    expect(changed).not.toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(1000 + AI_QUOTA_REFRESH_DEBOUNCE_MS) })
    expect(api.getJob).toHaveBeenCalledTimes(2)
    expect(changed).toHaveBeenCalledTimes(1)
    window.removeEventListener(AI_QUOTA_CHANGED_EVENT, changed)
  })
})
