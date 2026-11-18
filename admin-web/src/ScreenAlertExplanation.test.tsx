import { act, fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import ScreenAlertExplanation from './ScreenAlertExplanation'
const api = vi.hoisted(() => ({ request: vi.fn() }))
vi.mock('./api/http', () => ({ request: api.request }))
const detail = (unit = 'pond-a') => ({ alert_id: 'risk-a', unit_id: unit, station_id: 'base-a', read_only: true, alert_type: 'RULE', type_label: '氨氮相关风险', status: 'RECOVERED', summary: { current_value: null, metric_label: '氨氮相关风险' }, risk_assessment: { nature: 'INDIRECT_RISK', summary: '当时pH与水温达到条件', recommendation: '复测总氨氮', limitation: '不代表浓度或合格', basis: '冻结参数依据' }, condition_result: null, evidence: {} })
it('屏幕专用只读接口展示与后台相同的冻结解释和恢复边界', async () => {
 api.request.mockResolvedValue(detail());const back = vi.fn()
 render(<ScreenAlertExplanation stationId="base-a" unitId="pond-a" alertId="risk-a" onBack={back} />)
 expect(await screen.findByText('当时pH与水温达到条件')).toBeVisible()
 expect(screen.getByText('风险触发条件已解除，不代表检测合格。')).toBeVisible()
 expect(api.request.mock.calls.at(-1)?.[0]).toBe('/screens/base-a/ponds/pond-a/alerts/risk-a/explanation')
 fireEvent.click(screen.getByRole('button', { name: '返回预警列表' }));expect(back).toHaveBeenCalledOnce()
})
it('切塘丢弃迟到请求，返回范围错误或撤权时不显示旧解释', async () => {
 let resolve!: (value: unknown) => void
 api.request.mockImplementationOnce(() => new Promise(r => { resolve = r })).mockResolvedValueOnce(detail('wrong-pond'))
 const view = render(<ScreenAlertExplanation stationId="base-a" unitId="pond-a" alertId="risk-a" onBack={vi.fn()} />)
 view.rerender(<ScreenAlertExplanation stationId="base-a" unitId="pond-b" alertId="risk-a" onBack={vi.fn()} />)
 await screen.findByRole('alert');await act(async () => resolve(detail()))
 expect(screen.queryByText('当时pH与水温达到条件')).toBeNull()
 api.request.mockResolvedValueOnce(detail('pond-b'));fireEvent.click(screen.getByRole('button', { name: '重新读取原因' }));await screen.findByText('当时pH与水温达到条件')
 api.request.mockRejectedValueOnce({ status: 403, reasonCode: 'SCOPE_FORBIDDEN' });fireEvent.click(screen.getByRole('button', { name: '重新读取原因' }))
 await screen.findByRole('alert');expect(screen.queryByText('当时pH与水温达到条件')).toBeNull()
})
