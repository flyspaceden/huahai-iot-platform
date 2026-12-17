// 塘卡片预警角标：按游标读完全部页（不止前 200 条），并且定时 / 回到前台 / 预警变化后刷新。
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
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

it('塘的情况没读到时点“重试”：只重读本页，饲料核销里选好没提交的批号还在', async () => {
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
  fireEvent.click(screen.getByRole('checkbox', { name: '只看我负责的塘' }))
  const retry = await screen.findByRole('button', { name: '重试' })
  cardsDown = false
  fireEvent.click(retry)
  await waitFor(() => expect(screen.queryByText('没有读取成功')).toBeNull())
  expect(await screen.findByRole('combobox', { name: '用的是哪批饲料' })).toHaveValue('s1')
  expect(bootstraps).toBe(1)
})
