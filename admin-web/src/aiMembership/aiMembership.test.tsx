// 公司侧 AI 会员主流程：普通成员没有办理按钮；勾两个塘看价格（请求带这两个编号、显示应付）；没有权益不显示百分比条；提交后列表出现“待确认到账”。
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { FarmClient } from '../api/farm'
import AiMembershipPage from './AiMembershipPage'
import { aiDenialText } from '../aiDenial'
import { endDateText, type MembershipOrder, type MembershipOverview } from './aiMembership.api'
import { AI_QUOTA_CHANGED_EVENT } from './aiQuota'
import { confirmLeave } from '../companySelection'
import { openCompany } from '../test/farmCompany'

type Handler = (path: string, method: string, body: Record<string, unknown> | undefined) => unknown
const overview = (patch: Partial<MembershipOverview> = {}): MembershipOverview => ({
  status: 'ACTIVE', expires_at: '2027-01-08T16:00:00+00:00', days_left: 31, percent: 47, warn: false, resets_at: '2026-12-13T16:00:00+00:00',
  bonus_notice: false, entitled_count: 1, can_manage: true, unavailable: false, ...patch,
})
const objects = [
  { unit_id: 'p1', name: '1 号塘', unit_type: 'POND', verified: true, category_code: 'FISH', category_name: '养鱼', area_value: '16', area_unit: 'MU', units: 16, monthly_fen: 16000, entitled: false, entitled_until: null },
  { unit_id: 'p2', name: '2 号塘', unit_type: 'POND', verified: true, category_code: 'FISH', category_name: '养鱼', area_value: '10', area_unit: 'MU', units: 10, monthly_fen: 10000, entitled: false, entitled_until: null },
  { unit_id: 'p3', name: '3 号塘', unit_type: 'POND', verified: false, category_code: null, category_name: null, area_value: null, area_unit: null, units: null, monthly_fen: null, entitled: false, entitled_until: null },
]
const pendingOrder: MembershipOrder = {
  order_id: 'ord-1', order_no: 'A1', tenant_id: 'o', kind: 'OPEN', cycle: 'YEAR', status: 'PENDING', list_fen: 260000, discount_fen: 26000,
  promotion_name: '首单优惠', payable_fen: 234000, paid_fen: null, covers_from: null, covers_until: null, hold_until: '2026-12-17T16:00:00+00:00',
  addon_ratio: null, created_by_kind: 'COMPANY', created_at: '2026-12-10T02:00:00+00:00', confirmed_at: null,
  items: [{ object_id: 'p1', display_name: '1 号塘', category_code: 'FISH', area_value: '16', area_unit: 'MU', units: 16, unit_price_fen: 1000, subtotal_fen: 160000 }],
}

function mount(handler: Handler) {
  const calls: Array<[string, string, Record<string, unknown> | undefined]> = []
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
    const payload = body as Record<string, unknown> | undefined
    calls.push([path, method, payload])
    const custom = handler(path, method, payload)
    if (custom !== undefined) { if (custom instanceof Error) throw custom; return custom }
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '示例养殖公司' }], has_more: false, next_cursor: null }
    if (path.endsWith('/bootstrap')) return { organization: { organization_id: 'o', name: '示例养殖公司' }, member: { user_id: 'me', role_code: 'COMPANY_ADMIN' }, stations: [], units: [] }
    if (path.endsWith('/ai-membership/objects')) return { items: objects }
    if (path.endsWith('/ai-membership/orders') && method === 'GET') return { items: [] }
    return { ok: true }
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  render(<AiMembershipPage />)
  return calls
}
beforeEach(() => openCompany('o'))
afterEach(() => { vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

it('普通成员：只看总览和一句说明，没有任何办理按钮', async () => {
  mount(path => path.endsWith('/ai-membership') ? overview({ can_manage: false }) : undefined)
  expect(await screen.findByText('开通、续费、加量由公司管理员办理。')).toBeVisible()
  expect(screen.getByRole('progressbar', { name: '本周已用' })).toHaveAttribute('aria-valuenow', '47')
  expect(screen.getByText('周一 0 点重置')).toBeVisible()
  for (const name of ['开通', '续费', '加塘', '加量', '撤回申请']) expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: '我的申请' })).not.toBeInTheDocument()
})

it('没有有效权益（percent=null）：不显示百分比条', async () => {
  mount(path => path.endsWith('/ai-membership') ? overview({ status: 'NONE', percent: null, expires_at: null, days_left: null, entitled_count: 0 }) : undefined)
  expect(await screen.findByText('开通后可以使用拍照识别、报告 AI 解读等功能。')).toBeVisible()
  expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  expect(screen.queryByText('周一 0 点重置')).not.toBeInTheDocument()
})

it('开通：勾两个塘看价格，请求带这两个编号并显示应付；提交后列表出现“待确认到账”', async () => {
  let submitted = false
  const calls = mount((path, method) => {
    if (path.endsWith('/ai-membership')) return overview({ status: 'NONE', percent: null, expires_at: null, days_left: null, entitled_count: 0 })
    if (path.endsWith('/ai-membership/quote')) return { list_fen: 260000, discount_fen: 26000, payable_fen: 234000, covers_from: null, covers_until: null, promotion: { code: 'FIRST_ORDER', name: '首单优惠' }, items: pendingOrder.items }
    if (path.endsWith('/ai-membership/orders') && method === 'POST') { submitted = true; return pendingOrder }
    if (path.endsWith('/ai-membership/orders') && method === 'GET') return { items: submitted ? [pendingOrder] : [] }
  })
  fireEvent.click(await screen.findByRole('button', { name: '开通' }))
  const panel = (await screen.findByRole('heading', { name: '开通 AI 会员' })).closest('section')!
  expect(await within(panel).findByRole('checkbox', { name: /3 号塘/ })).toBeDisabled()
  expect(within(panel).getByText('待平台核定，暂时不能开通')).toBeVisible()
  fireEvent.click(within(panel).getByRole('checkbox', { name: /1 号塘/ }))
  fireEvent.click(within(panel).getByRole('checkbox', { name: /2 号塘/ }))
  fireEvent.click(within(panel).getByRole('radio', { name: '年付' }))
  fireEvent.click(within(panel).getByRole('button', { name: '看价格' }))
  expect(await within(panel).findByText('2,340 元')).toBeVisible()
  expect(within(panel).getByText('首单优惠')).toBeVisible()
  const quote = calls.find(([path]) => path.endsWith('/ai-membership/quote'))!
  expect(quote[0]).toBe('/organizations/o/ai-membership/quote')
  expect(quote[1]).toBe('POST')
  expect(quote[2]).toEqual({ kind: 'OPEN', cycle: 'YEAR', object_ids: ['p1', 'p2'] })

  fireEvent.click(within(panel).getByRole('button', { name: '提交申请' }))
  expect(await screen.findByText('已提交，平台确认到账后生效。')).toBeVisible()
  const create = calls.find(([path, method]) => method === 'POST' && path.endsWith('/ai-membership/orders'))!
  expect(create[2]).toMatchObject({ kind: 'OPEN', cycle: 'YEAR', object_ids: ['p1', 'p2'], client_command_id: expect.any(String) })
  const orders = (await screen.findByRole('heading', { name: '我的申请' })).closest('section')!
  expect(await within(orders).findByText('待确认到账')).toBeVisible()
  expect(within(orders).getByRole('button', { name: '撤回申请' })).toBeVisible()
})

it('看价格后改成年付：迟到的月付价格不显示，也不给“提交申请”', async () => {
  let answer!: (value: unknown) => void
  mount(path => {
    if (path.endsWith('/ai-membership')) return overview({ status: 'NONE', percent: null, expires_at: null, days_left: null, entitled_count: 0 })
    if (path.endsWith('/ai-membership/quote')) return new Promise(resolve => { answer = resolve })
  })
  fireEvent.click(await screen.findByRole('button', { name: '开通' }))
  const panel = (await screen.findByRole('heading', { name: '开通 AI 会员' })).closest('section')!
  fireEvent.click(await within(panel).findByRole('checkbox', { name: /1 号塘/ }))
  fireEvent.click(within(panel).getByRole('button', { name: '看价格' }))
  fireEvent.click(within(panel).getByRole('radio', { name: '年付' }))
  await act(async () => answer({ list_fen: 16000, discount_fen: 0, payable_fen: 16000, covers_from: null, covers_until: null, promotion: null, items: [] }))
  expect(within(panel).queryByText('160 元')).not.toBeInTheDocument()
  expect(within(panel).queryByRole('button', { name: '提交申请' })).not.toBeInTheDocument()
  expect(within(panel).getByRole('button', { name: '看价格' })).toBeEnabled()
})

it('快到期：剩 0 天显示“今天到期”', async () => {
  mount(path => path.endsWith('/ai-membership') ? overview({ status: 'EXPIRING', days_left: 0 }) : undefined)
  expect(await screen.findByText('今天到期')).toBeVisible()
  expect(screen.queryByText(/还有 0 天/)).not.toBeInTheDocument()
})

it('报告 AI 解读被 AI 会员拦下：三种原因各一句话，其他码不处理', () => {
  expect(aiDenialText('AI_NOT_ENTITLED')).toContain('还没开通 AI 会员')
  expect(aiDenialText('AI_EXPIRED')).toContain('已到期')
  expect(aiDenialText('AI_QUOTA_EXHAUSTED')).toContain('周一 0 点重置')
  expect(aiDenialText('EXECUTION_FAILED')).toBeNull()
})

it('到期类时刻按“最后一天”显示：次日 0 点（北京时间）不含，减 1 毫秒取日期', () => {
  expect(endDateText('2027-12-10T00:00:00+08:00')).toBe('2027-12-09')
  expect(endDateText('2027-01-08T16:00:00+00:00')).toBe('2027-01-08')
  expect(endDateText('2026-12-17T15:30:00+08:00')).toBe('2026-12-17')
  expect(endDateText('2027-01-08')).toBe('2027-01-08')
  expect(endDateText(null)).toBe('—')
})

it('总览“有效期至”和申请“保留到”显示最后一天，不晚一天', async () => {
  mount(path => {
    if (path.endsWith('/ai-membership')) return overview()
    if (path.endsWith('/ai-membership/orders')) return { items: [pendingOrder] }
    return undefined
  })
  expect(await screen.findByText('2027-01-08')).toBeVisible()
  expect(screen.queryByText('2027-01-09')).not.toBeInTheDocument()
  expect(await screen.findByText(/保留到 2026-12-17/)).toBeVisible()
})

it('离开 AI 会员页（可能办了加量或开通）：通知顶栏 AI 额度细线重新取', async () => {
  const changed = vi.fn()
  window.addEventListener(AI_QUOTA_CHANGED_EVENT, changed)
  mount(path => path.endsWith('/ai-membership') ? overview() : undefined)
  expect(await screen.findByText('2027-01-08')).toBeVisible()
  expect(changed).not.toHaveBeenCalled()
  cleanup()
  await vi.waitFor(() => expect(changed).toHaveBeenCalledTimes(1))
  window.removeEventListener(AI_QUOTA_CHANGED_EVENT, changed)
})

it('只点开续费、加量没填东西，离开不问；改了选择才问', async () => {
  const ask = vi.spyOn(window, 'confirm').mockReturnValue(false)
  mount(path => path.endsWith('/ai-membership') ? overview() : path.endsWith('/objects') ? { items: objects.map((item, index) => ({ ...item, entitled: index === 0 })) } : undefined)
  fireEvent.click(await screen.findByRole('button', { name: '加量' }))
  expect(confirmLeave()).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '续费' }))
  const first = await screen.findByRole('checkbox', { name: /1 号塘/ })
  expect(first).toBeChecked()
  expect(confirmLeave()).toBe(true); expect(ask).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('checkbox', { name: /2 号塘/ }))
  expect(confirmLeave()).toBe(false)
})

it('几十口塘：搜索后全选只选符合条件的，翻页、清空搜索不丢；算价按全部已选，提交前列出名字', async () => {
  const many = Array.from({ length: 30 }, (_, n) => ({ ...objects[0], unit_id: `u${n + 1}`, name: `${n + 1} 号塘`, units: 2, ...(n === 29 ? { verified: false } : {}) }))
  const calls = mount(path => {
    if (path.endsWith('/ai-membership')) return overview({ status: 'NONE', percent: null, expires_at: null, days_left: null, entitled_count: 0 })
    if (path.endsWith('/objects')) return { items: [...many].reverse() }
    if (path.endsWith('/quote')) return { list_fen: 100, discount_fen: 0, payable_fen: 100, covers_from: null, covers_until: null, promotion: null, items: [] }
  })
  fireEvent.click(await screen.findByRole('button', { name: '开通' }))
  // 认数字排，2 号塘在 10 号塘前面；待核定的在最后一页
  expect((await screen.findAllByRole('checkbox')).slice(0, 3).map(box => box.closest('label')!.textContent)).toEqual(['1 号塘（塘）', '2 号塘（塘）', '3 号塘（塘）'])
  expect(screen.getAllByRole('checkbox')).toHaveLength(20)
  fireEvent.click(screen.getByRole('checkbox', { name: /^1 号塘/ }))
  fireEvent.change(screen.getByRole('searchbox', { name: '搜索塘和地块' }), { target: { value: '2' } })
  // 2、12、20–29 号
  fireEvent.click(screen.getByRole('button', { name: '全选符合条件的（12）' }))
  fireEvent.click(screen.getByRole('button', { name: '清空筛选' }))
  fireEvent.click(screen.getByRole('button', { name: '下一页' }))
  expect(screen.getByText('已选 13 个 · 26 单元')).toBeVisible()
  expect(screen.getByRole('group', { name: '已选的' })).toHaveTextContent('1 号塘、2 号塘、12 号塘、20 号塘')
  fireEvent.click(screen.getByRole('button', { name: '只看已选（13）' }))
  expect(screen.getAllByRole('checkbox')).toHaveLength(13)
  fireEvent.click(screen.getByRole('button', { name: '看价格' }))
  await screen.findByRole('button', { name: '提交申请' })
  const ids = calls.find(([path]) => path.endsWith('/quote'))![2]!.object_ids as string[]
  expect([...ids].sort()).toEqual(['u1', 'u2', 'u12', ...Array.from({ length: 10 }, (_, n) => `u${n + 20}`)].sort())
})

it('两个基地都有“1号塘”：每项带基地名，能按基地筛，只勾其中一口', async () => {
  const two = ['东基地', '西基地'].flatMap((station, s) => [1, 2, 3].map(n => ({ ...objects[0], unit_id: `s${s}-${n}`, name: n === 1 ? '1号塘' : `${station[0]}${n}号塘`, station_name: station })))
  const calls = mount(path => {
    if (path.endsWith('/ai-membership')) return overview({ status: 'NONE', percent: null, expires_at: null, days_left: null, entitled_count: 0 })
    if (path.endsWith('/objects')) return { items: [...two].reverse() }
    if (path.endsWith('/quote')) return { list_fen: 100, discount_fen: 0, payable_fen: 100, covers_from: null, covers_until: null, promotion: null, items: [] }
  })
  fireEvent.click(await screen.findByRole('button', { name: '开通' }))
  expect((await screen.findAllByRole('checkbox')).map(box => box.closest('label')!.textContent)).toEqual(
    ['东基地 · 1号塘（塘）', '东基地 · 东2号塘（塘）', '东基地 · 东3号塘（塘）', '西基地 · 1号塘（塘）', '西基地 · 西2号塘（塘）', '西基地 · 西3号塘（塘）'])
  fireEvent.change(screen.getByRole('combobox', { name: '基地' }), { target: { value: '西基地' } })
  expect(screen.getAllByRole('checkbox')).toHaveLength(3)
  fireEvent.click(screen.getByRole('checkbox', { name: '西基地 · 1号塘（塘）' }))
  fireEvent.click(screen.getByRole('checkbox', { name: '西基地 · 西2号塘（塘）' }))
  fireEvent.click(screen.getByRole('button', { name: '清空筛选' }))
  expect(screen.getByRole('checkbox', { name: '东基地 · 1号塘（塘）' })).not.toBeChecked()
  // 重名的带基地，不重名的不带
  expect(screen.getByRole('group', { name: '已选的' })).toHaveTextContent('已选 2 个：西基地 1号塘、西2号塘')
  fireEvent.click(screen.getByRole('button', { name: '看价格' }))
  await screen.findByRole('button', { name: '提交申请' })
  expect([...calls.find(([path]) => path.endsWith('/quote'))![2]!.object_ids as string[]].sort()).toEqual(['s1-1', 's1-2'])
})
