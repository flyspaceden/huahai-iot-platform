import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmDailyTotals from './FarmDailyTotals'
import type { FarmPage, FarmResource } from './farmTypes'

const partial = { business_date: '2026-11-08', event_type: 'TRANSFER', direction: 'IN', event_count: 2, count: null, weight_kg: '5.000', known_count: '200.000', known_weight_kg: '5.000', count_is_complete: false, weight_is_complete: true, feed_kg: null }
const complete = { ...partial, count: '0.000', known_count: '0.000', count_is_complete: true }
const format = (value: unknown, field: string) => field === 'direction' ? value === 'IN' ? '转入' : '方向待核对' : value === 'TRANSFER' ? '转塘' : '投喂'
const view = (value: FarmPage<FarmResource>, onPage = vi.fn().mockResolvedValue(undefined), cursor?: string) => <FarmDailyTotals value={value} onPage={onPage} cursor={cursor} format={format} renderRaw={raw => <pre>{JSON.stringify(raw)}</pre>} />

it('完整0保留精度，部分数量显示未知，小计和完整字段可展开且原对象不变', () => {
  const value = { items: [partial, complete], has_more: false, next_cursor: null }, before = structuredClone(value)
  render(view(value))
  const table = within(screen.getByRole('table', { name: '按日作业汇总' }))
  expect(table.getByRole('cell', { name: '未知' })).toBeVisible()
  expect(table.getByRole('cell', { name: '0.000' })).toBeVisible()
  expect(screen.getByText(/known_count/)).not.toBeVisible()
  fireEvent.click(screen.getByText('已记小计与完整资料'))
  expect(screen.getByText(/200.000/)).toBeVisible()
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

it('更多结果缺cursor时明确未完整，不显示假下一页', () => {
  render(view({ items: [partial], has_more: true, next_cursor: null }))
  expect(screen.getByText(/还有更多结果/)).toBeVisible()
  expect(screen.queryByRole('button', { name: '下一页' })).not.toBeInTheDocument()
})

it('分页失败保留当前数据、提示错误并可重试，不重复发同一点击', async () => {
  const onPage = vi.fn().mockRejectedValueOnce(new Error('test read error')).mockResolvedValue(undefined)
  render(view({ items: [partial], has_more: true, next_cursor: 'second' }, onPage))
  fireEvent.click(screen.getByRole('button', { name: '下一页' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('日汇总未能继续读取')
  expect(screen.getByRole('cell', { name: '2026-11-08' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '下一页' }))
  await waitFor(() => expect(onPage).toHaveBeenCalledTimes(2))
  expect(onPage).toHaveBeenLastCalledWith('second')
})

it('缺少items不是无记录，缺少更多状态也不冒充全部读取', () => {
  render(view({ has_more: undefined } as unknown as FarmPage<FarmResource>))
  expect(screen.getByRole('alert')).toHaveTextContent('未完整读取')
  expect(screen.getByText('更多结果状态尚未确认。')).toBeVisible()
  expect(screen.queryByText('本页暂无作业日汇总。')).not.toBeInTheDocument()
})
