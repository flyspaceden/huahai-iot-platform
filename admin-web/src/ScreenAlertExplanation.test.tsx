import { act, fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import ScreenAlertExplanation from './ScreenAlertExplanation'
const api = vi.hoisted(() => ({ request: vi.fn() }))
vi.mock('./api/http', () => ({ request: api.request }))
// 与后端 screen_ponds.alert_explanation 的真实响应同形：{alert, logs[{at,kind,measure_labels}]}，不含处理人与备注
const detail = (unit = 'pond-a', over: Record<string, unknown> = {}) => ({
  alert_id: 'risk-a', unit_id: unit, station_id: 'base-a', read_only: true,
  alert: { alert_id: 'risk-a', title: '溶解氧严重预警', severity: 'CRITICAL', status: 'ACTIVE', handling: 'HANDLED', threshold_text: '低于 3 mg/L', value: '2.6', unit: 'mg/L', triggered_at: '2026-11-19T01:00:00Z', recovered_at: null, ...over },
  logs: [
    { at: '2026-11-19T01:00:00Z', kind: 'OPENED', measure_labels: [] },
    { at: '2026-11-19T01:20:00Z', kind: 'HANDLED', measure_labels: ['开增氧机', '停止投喂'] },
  ],
})
it('大屏预警说明展示状态、触发条件、数值和处理时间线', async () => {
  api.request.mockResolvedValue(detail()); const back = vi.fn()
  render(<ScreenAlertExplanation stationId="base-a" unitId="pond-a" alertId="risk-a" onBack={back} />)
  expect(await screen.findByRole('heading', { name: '溶解氧严重预警' })).toBeVisible()
  expect(screen.getByText('触发条件', { selector: 'dt' }).nextElementSibling).toHaveTextContent('低于 3 mg/L')
  expect(screen.getByText('最近数值', { selector: 'dt' }).nextElementSibling).toHaveTextContent('2.6 mg/L')
  expect(screen.getByText('处理情况', { selector: 'dt' }).nextElementSibling).toHaveTextContent('已处理，观察中')
  const timeline = screen.getByRole('region', { name: '预警时间线' })
  expect(timeline).toHaveTextContent('开始预警')
  expect(timeline).toHaveTextContent('已处理：开增氧机、停止投喂')
  expect(api.request.mock.calls.at(-1)?.[0]).toBe('/screens/base-a/ponds/pond-a/alerts/risk-a/explanation')
  fireEvent.click(screen.getByRole('button', { name: '返回预警列表' })); expect(back).toHaveBeenCalledOnce()
})
it('切塘丢弃迟到请求，返回范围错误或撤权时不显示旧说明', async () => {
  let resolve!: (value: unknown) => void
  api.request.mockImplementationOnce(() => new Promise(r => { resolve = r })).mockResolvedValueOnce(detail('wrong-pond'))
  const view = render(<ScreenAlertExplanation stationId="base-a" unitId="pond-a" alertId="risk-a" onBack={vi.fn()} />)
  view.rerender(<ScreenAlertExplanation stationId="base-a" unitId="pond-b" alertId="risk-a" onBack={vi.fn()} />)
  await screen.findByRole('alert'); await act(async () => resolve(detail()))
  expect(screen.queryByText('溶解氧严重预警')).toBeNull()
  api.request.mockResolvedValueOnce(detail('pond-b')); fireEvent.click(screen.getByRole('button', { name: '重新读取原因' })); await screen.findByText('溶解氧严重预警')
  api.request.mockRejectedValueOnce({ status: 403, reasonCode: 'SCOPE_FORBIDDEN' }); fireEvent.click(screen.getByRole('button', { name: '重新读取原因' }))
  await screen.findByRole('alert'); expect(screen.queryByText('溶解氧严重预警')).toBeNull()
})
it('已恢复的预警显示恢复时间；设备预警没有数值时不显示数值行', async () => {
  api.request.mockResolvedValue(detail('pond-a', { status: 'RECOVERED', recovered_at: '2026-11-19T02:00:00Z', value: null, handling: 'NONE', title: '设备离线', threshold_text: '超过 30 分钟没有数据' }))
  render(<ScreenAlertExplanation stationId="base-a" unitId="pond-a" alertId="risk-a" onBack={vi.fn()} />)
  expect(await screen.findByRole('heading', { name: '设备离线' })).toBeVisible()
  expect(screen.getByText('当前状态', { selector: 'dt' }).nextElementSibling).toHaveTextContent('已恢复')
  expect(screen.getByText('恢复时间', { selector: 'dt' })).toBeVisible()
  expect(screen.queryByText('最近数值', { selector: 'dt' })).toBeNull()
})
it('响应里意外带来的处理人姓名与备注不会被渲染', async () => {
  const value = detail(); (value.logs[1] as Record<string, unknown>).actor_name = '王师傅'; (value.logs[1] as Record<string, unknown>).note = '已开增氧机 2 台'
  api.request.mockResolvedValue(value)
  const { container } = render(<ScreenAlertExplanation stationId="base-a" unitId="pond-a" alertId="risk-a" onBack={vi.fn()} />)
  await screen.findByRole('heading', { name: '溶解氧严重预警' })
  expect(container.textContent).not.toContain('王师傅'); expect(container.textContent).not.toContain('2 台')
})
