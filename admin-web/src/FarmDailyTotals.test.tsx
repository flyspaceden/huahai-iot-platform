import { fireEvent, render, screen, within } from '@testing-library/react'
import FarmDailyTotals from './FarmDailyTotals'
import type { FarmPage, FarmResource } from './farmTypes'

const partial = { business_date: '2026-11-08', event_type: 'TRANSFER', direction: 'IN', event_count: 2, count: null, weight_kg: '5.000', known_count: '200.000', known_weight_kg: '5.000', count_is_complete: false, weight_is_complete: true, feed_kg: null }
const complete = { ...partial, count: '0.000', known_count: '0.000', count_is_complete: true }
const format = (value: unknown, field: string) => field === 'direction' ? value === 'IN' ? '转入' : '方向待核对' : value === 'TRANSFER' ? '转塘' : '投喂'
const view = (value: FarmPage<FarmResource>, scope = 'pond-a') => <FarmDailyTotals value={value} scope={scope} format={format} />

it('完整0保留精度，部分数量显示未知并写明已记小计，原对象不变', () => {
  const value = { items: [partial, complete], has_more: false, next_cursor: null }, before = structuredClone(value)
  render(view(value))
  const table = within(screen.getByRole('table', { name: '按日作业汇总' }))
  expect(table.getByRole('cell', { name: '未知 已记 200.000' })).toBeVisible()
  expect(table.getByRole('cell', { name: '0.000' })).toBeVisible()
  expect(value).toEqual(before)
})

it('投喂空鱼数量不是0/库存，未知投喂公斤不造0', () => {
  const feed = { ...partial, event_type: 'FEED', count: null, weight_kg: null, feed_kg: null }
  render(view({ items: [feed], has_more: false, next_cursor: null }))
  const row = screen.getAllByRole('row')[1]
  expect(within(row).getAllByRole('cell', { name: '—' })).toHaveLength(2)
  expect(within(row).getByRole('cell', { name: '未知' })).toBeVisible()
  expect(within(row).queryByRole('cell', { name: '0' })).not.toBeInTheDocument()
})

it('接口说还有没给完的，明确写出未完整，不显示假下一页', () => {
  render(view({ items: [partial], has_more: true, next_cursor: null }))
  expect(screen.getByText(/还有更多结果/)).toBeVisible()
  expect(screen.queryByRole('button', { name: '下一页' })).not.toBeInTheDocument()
})

it('新的在前、一页 20 条，按作业筛选；换塘后不带着上一口塘的筛选', () => {
  const items = Array.from({ length: 25 }, (_, index) => ({ ...partial, business_date: '2026-10-' + String(index + 1).padStart(2, '0'), event_type: index < 2 ? 'FEED' : 'TRANSFER' }))
  const page = { items, has_more: false, next_cursor: null }, { rerender } = render(view(page))
  expect(screen.getAllByRole('row')).toHaveLength(21); expect(screen.getAllByRole('row')[1]).toHaveTextContent('2026-10-25')
  fireEvent.click(screen.getByRole('button', { name: '下一页' }))
  expect(screen.getAllByRole('row')).toHaveLength(6); expect(screen.getAllByRole('row')[5]).toHaveTextContent('2026-10-01')
  fireEvent.change(screen.getByLabelText('作业'), { target: { value: 'FEED' } })
  expect(screen.getAllByRole('row')).toHaveLength(3)
  rerender(view(page, 'pond-b'))
  expect(screen.getAllByRole('row')).toHaveLength(21)
})

it('缺少items不是无记录，缺少更多状态也不冒充全部读取', () => {
  render(view({ has_more: undefined } as unknown as FarmPage<FarmResource>))
  expect(screen.getByRole('alert')).toHaveTextContent('未完整读取')
  expect(screen.getByText('更多结果状态尚未确认。')).toBeVisible()
  expect(screen.queryByText('还没有作业日汇总')).not.toBeInTheDocument()
})
