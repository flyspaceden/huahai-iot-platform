import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import AerationAdviceCard, { validAerationAdvice } from './AerationAdviceCard'
import fixtures from './test/aeration-fixtures.json'

const id = fixtures.high.station_id
const now = new Date(fixtures.high.generated_at)
const copy = () => structuredClone(fixtures.high)

describe('增氧建议只读卡', () => {
  it('keeps the card visible when a fresh response is newer than the one-second display clock', () => {
    const view = render(<AerationAdviceCard value={fixtures.high} stationId={id} now={new Date(now.getTime() - 800)} />)
    expect(screen.getByRole('heading', { name: '现在建议开5台' })).toBeVisible()
    view.rerender(<AerationAdviceCard value={fixtures.high} stationId={id} now={now} />)
    expect(screen.getByRole('heading', { name: '现在建议开5台' })).toBeVisible()
  })

  it('does not apply a prediction outside the allowed future clock tolerance', () => {
    render(<AerationAdviceCard value={fixtures.high} stationId={id} now={new Date(now.getTime() - 31000)} />)
    expect(screen.queryByText('现在建议开5台')).not.toBeInTheDocument()
  })

  it('keeps the baseline visible on read failure even when the display clock lags the response', () => {
    render(<AerationAdviceCard value={fixtures.high} stationId={id} now={new Date(now.getTime() - 800)} readError />)
    expect(screen.getByRole('heading', { name: '现在建议开7台' })).toBeVisible()
    expect(screen.getByText('未来24小时预计省0度')).toBeVisible()
  })
  it('renders backend predictions, switch time and energy without controls', () => {
    render(<AerationAdviceCard value={fixtures.high} stationId={id} now={now} />)
    expect(screen.getByRole('heading', { name: '现在建议开5台' })).toBeVisible()
    expect(screen.getByText('22:00预计调至7台')).toBeVisible()
    expect(screen.getByText('未来24小时预计省9度')).toBeVisible()
    expect(screen.getByText('原来157.5度 → 建议方案148.5度')).toBeVisible()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('查看依据与全天安排'))
    expect(screen.getByText(/预测台数不表示设备已开机/)).toBeVisible()
    expect(screen.getByText(/台数变化对传氧与水流的影响尚未识别/)).toBeVisible()
  })

  it('replaces counts and does not clamp negative savings into a positive benefit', () => {
    const view = render(<AerationAdviceCard value={fixtures.high} stationId={id} now={now} />)
    view.rerender(<AerationAdviceCard value={fixtures.low} stationId={id} now={new Date(fixtures.low.generated_at)} />)
    expect(screen.getByRole('heading', { name: '现在建议开7台' })).toBeVisible()
    expect(screen.getByText('未来24小时预计多用4.5度')).toBeVisible()
    expect(screen.getByText('预计增耗2.9%')).toBeVisible()
    expect(screen.getByText('10:15复查，再决定开关')).toBeVisible()
    expect(screen.queryByText('10:30预计调至1台')).not.toBeInTheDocument()
    expect(screen.queryByText('未来24小时预计省9度')).not.toBeInTheDocument()
  })

  it.each(['expired', 'error'] as const)('withdraws the old reduction on %s', kind => {
    render(<AerationAdviceCard value={fixtures.high} stationId={id}
      now={kind === 'expired' ? new Date(now.getTime() + 60000) : now} readError={kind === 'error'} />)
    expect(screen.getByRole('heading', { name: '现在建议开7台' })).toBeVisible()
    expect(screen.getByText('未来24小时预计省0度')).toBeVisible()
    expect(screen.getByText('读数未更新，按原安排预测')).toBeVisible()
    expect(screen.queryByText('未来24小时预计省9度')).not.toBeInTheDocument()
  })

  it('clears the other base immediately and never reuses a previous base prediction', () => {
    const view = render(<AerationAdviceCard value={fixtures.high} stationId={id} now={now} />)
    view.rerender(<AerationAdviceCard value={fixtures.high} stationId="other-base" now={now} />)
    expect(screen.queryByRole('region', { name: '增氧建议' })).not.toBeInTheDocument()
  })

  it.each([
    (v: ReturnType<typeof copy>) => { v.control_enabled = true as false },
    (v: ReturnType<typeof copy>) => { v.schedule[0].count = 99 },
    (v: ReturnType<typeof copy>) => { v.predicted_kwh = NaN },
    (v: ReturnType<typeof copy>) => { v.predicted_kwh = 1 },
    (v: ReturnType<typeof copy>) => { v.saved_kwh = 100 },
    (v: ReturnType<typeof copy>) => { v.saved_percent = 99 },
    (v: ReturnType<typeof copy>) => { v.schedule[1].start_at = v.schedule[0].start_at },
    (v: ReturnType<typeof copy>) => { v.horizon_end_at = v.generated_at },
  ])('rejects malformed or contradictory advice', change => {
    const value = copy(); change(value)
    expect(validAerationAdvice(value, id)).toBe(false)
  })

  it('stops rendering a forecast after its entire horizon has passed', () => {
    render(<AerationAdviceCard value={fixtures.high} stationId={id} now={new Date(now.getTime() + 86400000)} />)
    expect(screen.queryByRole('region', { name: '增氧建议' })).not.toBeInTheDocument()
  })
})
