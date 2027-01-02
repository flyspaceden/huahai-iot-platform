// 塘卡片预警角标：按游标读完全部页（不止前 200 条），并且定时 / 回到前台 / 预警变化后刷新。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient } from '../api/farm'
import { notifyAlertsChanged } from '../alerts/api'
import { pondApi } from './api'
import PondBoardWorkspace, { POND_ALERT_POLL_MS, summarizePondAlerts } from './PondBoardWorkspace'
import { openCompany } from '../test/farmCompany'

const alertRow = (id: string, unit: string, severity: 'WARNING' | 'CRITICAL' = 'WARNING') => ({ alert_id: id, unit_id: unit, severity })
const counts = { active: 0, handling: 0, recovered_today: 0 }

beforeEach(() => openCompany('o'))
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); window.history.replaceState(null, '', '/') })

it('summarizePondAlerts 按游标读完每种状态的全部页，同一条预警只算一次', async () => {
  const client = new FarmClient()
  const paths: string[] = []
  vi.spyOn(client, 'request').mockImplementation(async (path: string) => {
    paths.push(path)
    const q = new URL(path, 'http://x').searchParams
    if (q.get('status') === 'active' && !q.get('cursor')) return { items: Array.from({ length: 200 }, (_, i) => alertRow(`a${i}`, 'u1')), counts, next_cursor: 'p2' }
    if (q.get('status') === 'active' && q.get('cursor') === 'p2') return { items: [alertRow('a200', 'u2', 'CRITICAL')], counts, next_cursor: null }
    if (q.get('status') === 'handling') return { items: [alertRow('a0', 'u1'), alertRow('h1', 'u2')], counts, next_cursor: 'p2' }
    return { items: [], counts, next_cursor: null }
  })
  const summary = await summarizePondAlerts(client, 'o')
  expect(summary).toEqual({ u1: { count: 200, critical: false }, u2: { count: 2, critical: true } })
  expect(paths.filter(p => p.includes('status=active'))).toHaveLength(2)
  expect(paths.filter(p => p.includes('status=handling'))).toHaveLength(2)
})

it('summarizePondAlerts 遇到不前进的游标时停止，不会死循环', async () => {
  const client = new FarmClient()
  const request = vi.spyOn(client, 'request').mockResolvedValue({ items: [], counts, next_cursor: 'same' })
  await summarizePondAlerts(client, 'o')
  expect(request.mock.calls.length).toBe(4) // 每种状态：首页 + 带 same 游标一页后停止
})

it('塘总览的预警角标定时刷新、预警变化后立即刷新、标签页隐藏时不读', async () => {
  let active = 1
  let alertReads = 0
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '华海' }], has_more: false, next_cursor: null }
    if (path.endsWith('/bootstrap')) return { member: { permissions: ['iot.alerts.read'] }, units: [], stations: [] }
    if (path.includes('/pond-board')) {
      return { date: '2026-11-18', items: [{ unit_id: 'u1', station_id: 's', group_id: null, name: '1号塘', code: null, responsible: false, status: 'EMPTY', cycle: null, today: { date: '2026-11-18', feed_kg: null, mortality_count: null, record_count: 0 } }] }
    }
    if (path.includes('/alerts?')) {
      alertReads += 1
      const status = new URL(path, 'http://x').searchParams.get('status')
      return { items: status === 'active' ? Array.from({ length: active }, (_, i) => alertRow(`a${i}`, 'u1')) : [], counts, next_cursor: null }
    }
    return {}
  })
  const setInterval = vi.spyOn(window, 'setInterval')
  render(<PondBoardWorkspace />)
  expect(await screen.findByText('1 条预警')).toBeInTheDocument()
  // 定时器周期
  expect(setInterval.mock.calls.some(([, ms]) => ms === POND_ALERT_POLL_MS)).toBe(true)
  // 预警页认领/处理后派发的事件：立即重读
  active = 3
  await act(async () => { notifyAlertsChanged() })
  expect(await screen.findByText('3 条预警')).toBeInTheDocument()
  // 标签页隐藏：定时回调不读
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
  const before = alertReads
  const tick = setInterval.mock.calls.find(([, ms]) => ms === POND_ALERT_POLL_MS)![0] as () => void
  await act(async () => { tick() })
  expect(alertReads).toBe(before)
  // 回到前台：立即重读
  visibility.mockReturnValue('visible')
  active = 5
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  await waitFor(() => expect(screen.getByText('5 条预警')).toBeInTheDocument())
})

it('塘和地块的情况没读到时点“重试”：只重读本页，饲料核销里选好没提交的批号还在', async () => {
  let cardsDown = false, bootstraps = 0
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    if (path.endsWith('/bootstrap')) { bootstraps += 1; return { member: { permissions: ['records.correct', 'inventory.read'] }, units: [], stations: [] } }
    if (path.includes('/pond-board') && cardsDown) throw Object.assign(new Error('x'), { reasonCode: 'NETWORK_UNAVAILABLE', status: 0 })
    return { items: [] }
  })
  vi.spyOn(pondApi, 'unreconciled').mockResolvedValue({ items: [{ record_id: 'r1', unit_id: 'u1', unit_name: '1号塘', occurred_at: '2026-12-16T02:00:00Z', feed_name: '草鱼料', quantity_kg: '5' }] } as never)
  vi.spyOn(pondApi, 'feedSources').mockResolvedValue({ items: [{ source_id: 's1', feed_name: '草鱼料', lot_number: 'L1', occurred_at: '2026-12-15T02:00:00Z', source_quantity_kg: '50' }] } as never)
  render(<PondBoardWorkspace />)
  fireEvent.click(await screen.findByRole('tab', { name: '饲料核销' }))
  await screen.findByRole('option', { name: /L1/ })
  fireEvent.change(screen.getByRole('combobox', { name: '用的是哪批饲料' }), { target: { value: 's1' } })
  cardsDown = true
  fireEvent.click(screen.getByRole('checkbox', { name: '只看我负责的塘/地块' }))
  const retry = await screen.findByRole('button', { name: '重试' })
  cardsDown = false
  fireEvent.click(retry)
  await waitFor(() => expect(screen.queryByText('没有读取成功')).toBeNull())
  expect(await screen.findByRole('combobox', { name: '用的是哪批饲料' })).toHaveValue('s1')
  expect(bootstraps).toBe(1)
})

const openTab = async (permissions: string[], name: string) => {
  const paths: string[] = []
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    paths.push(path)
    if (path.endsWith('/bootstrap')) return { member: { permissions, is_reviewer: true }, units: [], stations: [{ station_id: 's1', name: '一号基地' }, { station_id: 's2', name: '二号基地' }] }
    return { items: [] }
  })
  render(<PondBoardWorkspace />)
  fireEvent.click(await screen.findByRole('tab', { name }))
  return paths
}

it('饲料核销：按笔分页，一笔几种料不拆开；翻页、搜索后选好没提交的批号还在；换基地按基地读', async () => {
  const line = (n: number, over = {}) => ({ record_id: `r${n}`, unit_id: 'u1', unit_name: '1号塘', occurred_at: new Date(Date.UTC(2026, 11, 1, n)).toISOString(), feed_name: n === 25 ? '虾料' : '草鱼料', quantity_kg: '5', ...over })
  const unreconciled = vi.spyOn(pondApi, 'unreconciled').mockResolvedValue({ items: [line(1), line(1, { feed_name: '罗非料', quantity_kg: '3' }), ...Array.from({ length: 24 }, (_, i) => line(i + 2))], has_more: true } as never)
  const sources = vi.spyOn(pondApi, 'feedSources').mockResolvedValue({ items: [{ source_id: 's1', feed_name: '草鱼料', lot_number: 'L1', occurred_at: '2026-12-15T02:00:00Z', source_quantity_kg: '50' }] } as never)
  await openTab(['records.correct', 'inventory.read'], '饲料核销')
  expect(await screen.findByText(/草鱼料 5 公斤、罗非料 3 公斤/)).toBeInTheDocument()
  expect(screen.getByText('只显示最早的 25 笔，核销后会继续出现。')).toBeInTheDocument()
  await screen.findAllByRole('option', { name: /L1/ })
  const picks = () => screen.getAllByRole('combobox', { name: '用的是哪批饲料' })
  expect(picks()).toHaveLength(20)
  fireEvent.change(picks()[0], { target: { value: 's1' } })
  fireEvent.click(screen.getByRole('button', { name: '第 2 页' }))
  expect(picks()).toHaveLength(5)
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: '虾料' } })
  expect(picks()).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: '清空筛选' }))
  expect(picks()[0]).toHaveValue('s1')
  expect(sources).toHaveBeenCalledTimes(1)
  fireEvent.change(screen.getByRole('combobox', { name: '基地' }), { target: { value: 's2' } })
  await waitFor(() => expect(unreconciled).toHaveBeenLastCalledWith(expect.anything(), 'o', 's2'))
})

it('待确认：10 组一页、最近的在前，一组的记录都在同一页；可以往前看 62 天', async () => {
  const day = (n: number) => `2026-12-${String(n).padStart(2, '0')}`
  const record = (id: string) => ({ record_id: id, record_kind: 'FEED', revision_id: id, revision: 1, occurred_at: '2026-12-01T02:00:00Z', note: null, count: null, weight_kg: null, feed_kg: '5', flags: [] })
  const reviewDays = vi.spyOn(pondApi, 'reviewDays').mockResolvedValue({ items: Array.from({ length: 12 }, (_, i) => ({ unit_id: 'u1', unit_name: '1号塘', date: day(i + 1), records: [record(`a${i}`), record(`b${i}`)], flagged_count: 0 })) })
  await openTab(['records.review'], '待确认')
  const buttons = await screen.findAllByRole('button', { name: '确认这 2 条' })
  expect(buttons).toHaveLength(10)
  expect(screen.getAllByRole('heading', { level: 3 })[0]).toHaveTextContent('1号塘 · 2026-12-12')
  fireEvent.click(screen.getByRole('button', { name: '第 2 页' }))
  expect(screen.getAllByRole('button', { name: '确认这 2 条' })).toHaveLength(2)
  fireEvent.click(screen.getByRole('radio', { name: '近 62 天' }))
  await waitFor(() => expect(reviewDays).toHaveBeenLastCalledWith(expect.anything(), 'o', undefined, 62))
})

it('塘卡片 20 张一页，能只看有待办的；塘详情的记录按页读，不重算上半部分', async () => {
  const pond = (n: number) => ({ unit_id: `u${n}`, station_id: 's1', group_id: null, name: `${n}号塘`, code: null, responsible: n === 25, status: 'STOCKED',
    cycle: { cycle_id: `c${n}`, species: '草鱼', opened_at: '2026-10-01T00:00:00Z', days: n, opening_balance: false, fish_per_jin: null, conflict: false, stock: { count: '10', weight_kg: null, basis: 'EXACT' }, unreconciled_feeds: n === 3 ? 2 : 0 },
    today: { date: '2026-12-22', feed_kg: null, mortality_count: null, record_count: 0 } })
  const paths: string[] = []
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    paths.push(path)
    if (path.endsWith('/bootstrap')) return { member: { permissions: [] }, units: [], stations: [] }
    if (path.includes('/pond-board/units/')) return path.includes('offset=')
      ? { items: Array.from({ length: 10 }, (_, i) => ({ record_id: `r${i}`, record_kind: 'FEED', occurred_at: '2025-12-01T02:00:00Z', feed_kg: '5', count: null, weight_kg: null, note: null })), total: 30, has_more: true, next_cursor: null }
      : { ...pond(3), totals: null, timeline: [] }
    return { date: '2026-12-22', items: Array.from({ length: 25 }, (_, i) => pond(i + 1)) }
  })
  render(<PondBoardWorkspace />)
  const names = () => screen.getAllByRole('button', { name: /^查看/ }).map(button => button.getAttribute('title'))
  await screen.findByRole('button', { name: '查看25号塘详情' })
  expect(names()).toHaveLength(20)
  expect(names().slice(0, 3)).toEqual(['25号塘', '1号塘', '2号塘'])
  fireEvent.click(screen.getByRole('radio', { name: /^有预警或待办/ }))
  expect(names()).toEqual(['3号塘'])
  fireEvent.click(screen.getByRole('button', { name: '查看3号塘详情' }))
  const drawer = await screen.findByRole('dialog')
  expect(await within(drawer).findAllByText('2025-12-01 10:00')).toHaveLength(10)
  fireEvent.click(within(drawer).getByRole('button', { name: '第 2 页' }))
  await waitFor(() => expect(paths.at(-1)).toBe('/organizations/o/pond-board/units/u3?limit=10&offset=10'))
  fireEvent.click(within(drawer).getByRole('radio', { name: '待核销' }))
  await waitFor(() => expect(paths.at(-1)).toBe('/organizations/o/pond-board/units/u3?limit=10&offset=0&todo=reconcile'))
  expect(paths.filter(path => path.endsWith('/pond-board/units/u3'))).toHaveLength(1)
})

it('种植地块：不写“空塘”、没有放苗，预警照常显示；空塘筛选里没有它', async () => {
  const unit = (unit_id: string, name: string, more: object = {}) => ({ unit_id, station_id: 's1', group_id: null, name, code: null, unit_type: 'POND', responsible: false,
    status: 'EMPTY', cycle: null, today: { date: '2026-12-24', feed_kg: null, mortality_count: null, record_count: 0 }, ...more })
  const stocked = { status: 'STOCKED', cycle: { cycle_id: 'c1', species: '草鱼', opened_at: '2026-12-01T00:00:00Z', days: 24, opening_balance: false, fish_per_jin: null, conflict: false, stock: { count: '10', weight_kg: null, basis: 'EXACT' }, unreconciled_feeds: 0 } }
  const items = [unit('p1', '1号塘'), unit('f1', '龙眼1号', { unit_type: 'FIELD' }), unit('p2', '2号塘', stocked),
    ...Array.from({ length: 10 }, (_, i) => unit(`e${i}`, `${i + 11}号塘`))]  // 行数少时筛选条自己收起
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    if (path.endsWith('/bootstrap')) return { member: { permissions: ['production.stock', 'iot.alerts.read'] }, units: [], stations: [], species: [], feed_products: [] }
    if (path.includes('/pond-board/units/')) return path.includes('offset=')
      ? { items: [], total: 0, has_more: false, next_cursor: null }
      : { ...items.find(item => path.includes(item.unit_id)), totals: null, timeline: [] }
    if (path.includes('/alerts')) return { items: path.includes('status=active') ? [{ alert_id: 'a1', unit_id: 'f1', severity: 'CRITICAL' }] : [], next_cursor: null }
    return { date: '2026-12-24', items }
  })
  render(<PondBoardWorkspace />)
  const card = (await screen.findByRole('button', { name: '查看龙眼1号详情' })).closest('li')!
  expect(await within(card).findByText('1 条预警')).toBeInTheDocument()
  expect(within(card).getByText('种植地块')).toBeInTheDocument()
  expect(within(card).queryByText(/空塘/)).toBeNull()
  expect(within(card).queryByRole('button', { name: '放苗' })).toBeNull()
  expect(within(screen.getByRole('button', { name: '查看1号塘详情' }).closest('li')!).getByRole('button', { name: '放苗' })).toBeInTheDocument()

  fireEvent.click(screen.getByRole('button', { name: '查看龙眼1号详情' }))
  const drawer = await screen.findByRole('dialog')
  expect(await within(drawer).findByText('种植地块')).toBeInTheDocument()
  expect(within(drawer).queryByText('这口塘现在是空的')).toBeNull()
  fireEvent.click(within(drawer).getByRole('button', { name: /关闭/ }))

  fireEvent.click(screen.getByRole('radio', { name: /^空塘/ }))
  expect(screen.queryByRole('button', { name: '查看龙眼1号详情' })).toBeNull()
  expect(screen.getByRole('button', { name: '查看1号塘详情' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('radio', { name: /^地块/ }))
  expect(screen.getAllByRole('button', { name: /^查看/ })).toHaveLength(1)
})
