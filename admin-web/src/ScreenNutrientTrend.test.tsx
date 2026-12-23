// 大屏点开氮磷钾卡片看历次化验值（2026-12-24）
import { fireEvent, render, screen, within } from '@testing-library/react'
import { useState } from 'react'
import { expect, it, vi } from 'vitest'
import NutrientTrendPanel from './ScreenNutrientTrend'
import ScreenFieldView from './ScreenFieldView'
import { catalogWith, fieldIds, fieldSnapshotFixture } from './screenField.fixtures'
import { parseScreenFieldSnapshot } from './screenFieldData'
vi.mock('./api/http', () => ({ request: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { read: vi.fn() } }))

type Fixture = ReturnType<typeof fieldSnapshotFixture>
function parsed(change: (raw: Fixture) => void = () => {}) {
  const raw = fieldSnapshotFixture()
  change(raw)
  return parseScreenFieldSnapshot(raw, catalogWith(['POND', 'FIELD']), fieldIds.a)
}
function Panel({ field = parsed(), start = 'nutrient:N' }: { field?: ReturnType<typeof parsed>; start?: string }) {
  const [focus, setFocus] = useState(start)
  return <NutrientTrendPanel field={field} message="" focus={focus} onFocus={setFocus} />
}

it('一次化验一个点、连成线，下面按日期新的在前列出每次的数值和等级', () => {
  render(<Panel />)
  const chart = screen.getByRole('img', { name: '碱解氮历次化验走势' })
  expect([...chart.querySelectorAll('.trend-point')].map(node => node.getAttribute('aria-label'))).toEqual(['2026-04-10，72.5 mg/kg，偏低', '2026-11-05，96 mg/kg，中等'])
  expect(chart.querySelectorAll('.trend-chart-line')).toHaveLength(1)
  const rows = within(screen.getByRole('table', { name: '历次化验值' })).getAllByRole('row').slice(1)
  expect(rows.map(row => within(row).getByRole('rowheader').textContent)).toEqual(['2026-11-05', '2026-04-10'])
  expect(rows[0]).toHaveTextContent('96')
  expect(rows[0]).toHaveTextContent('中等')
})

it('点别的格换一项；没化验的那次不画点，只有 1 次时说清楚', () => {
  render(<Panel />)
  fireEvent.click(screen.getByRole('button', { name: /速效钾/ }))
  expect(screen.getByRole('button', { name: /速效钾/ })).toHaveAttribute('aria-pressed', 'true')
  const chart = screen.getByRole('img', { name: '速效钾历次化验走势' })
  expect(chart.querySelectorAll('.trend-point')).toHaveLength(1)
  expect(chart.querySelector('.trend-chart-line')).toBeNull()
  expect(chart.innerHTML).not.toContain('NaN')
  expect(screen.getByText('只有 1 次化验，再有一次就能连成线。')).toBeInTheDocument()
})

it('鼠标移到点上：坐标轴标出数值和日期', () => {
  render(<Panel />)
  fireEvent.mouseEnter(document.querySelectorAll('.trend-point')[0])
  expect([...document.querySelectorAll('.trend-axis-marks text')].map(node => node.textContent)).toEqual(['72.5', '2026-04-10'])
})

it('刷新失败时写明原因，不一直写“正在读取”', () => {
  render(<NutrientTrendPanel field={null} message="读取失败，请稍后重试" onFocus={vi.fn()} />)
  expect(screen.getByRole('status')).toHaveTextContent('读取失败，请稍后重试')
})

it('没有历次化验值（旧后端、没开趋势栏目）时卡片不是按钮；日期写错的不收', () => {
  for (const change of [(raw: Fixture) => { delete (raw.nutrients as { trend?: unknown }).trend }, (raw: Fixture) => { raw.nutrients.trend = [] }]) {
    const view = render(<ScreenFieldView field={parsed(change)} unitName="" stationName="" testOnly={false} message="" map={null} alerts={null} onOpenReport={vi.fn()} onOpenTrend={vi.fn()} />)
    expect(screen.queryByRole('button', { name: /查看(碱解氮|有效磷|速效钾)走势/ })).toBeNull()
    view.unmount()
  }
  expect(() => parsed(raw => { raw.nutrients.trend[0].sampled_on = '2026/4/10' })).toThrow('SCREEN_POND_RESPONSE_INVALID')
})
