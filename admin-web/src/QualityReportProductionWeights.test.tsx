import { act, fireEvent, render, screen } from '@testing-library/react'
import QualityReportDetail from './QualityReportDetail'
import QualityReportComparison from './QualityReportComparison'
import type { FarmClient } from './api/farm'
import type { QualityPeriodComparison, QualityProduction } from './qualityReportTypes'
import { reportDetail } from './qualityReportTestFixtures'

function show(production: Partial<QualityProduction> = {}) {
  const detail = reportDetail(); detail.report.pending_update = false
  Object.assign(detail.version!.summary.production, production)
  const request = vi.fn().mockResolvedValue(detail)
  const client = { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  render(<QualityReportDetail client={client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  return { detail, request }
}

it('重量15公斤和未知尾数分开展示，补苗不并入放养且不写报告', async () => {
  const h = show({ records: 12, feeding_kg: '55', stock_count: '1000', supplement_count: '20', mortality_count: '4', harvest_count: null,
    harvest_weight_kg: '15', harvest_known_weight_kg: '15', harvest_missing_weight_lines: 0 })
  const before = JSON.stringify(h.detail)
  await screen.findByText('已记捕捞重量（公斤）')
  expect(screen.getByText('已记捕捞重量（公斤）').closest('tr')).toHaveTextContent('15')
  expect(screen.getByText('捕捞登记数量').closest('tr')).toHaveTextContent('未知')
  expect(screen.getByText('已记放养数量').closest('tr')).toHaveTextContent('1000')
  expect(screen.getByText('已记补苗数量').closest('tr')).toHaveTextContent('20')
  expect(h.request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
  expect(JSON.stringify(h.detail)).toBe(before)
})

it.each([
  [null, '3', 1, '总量未知；已记小计 3（1 条未记录重量）'],
  [null, '0', 1, '总量未知；已记小计 0（1 条未记录重量）'],
  [null, null, 2, '总量未知（2 条未记录重量）'],
  [null, null, 0, '本期无此类作业记录'],
  ['0', '0', 0, '0'],
  ['123456789012345678.123456789012345679', '123456789012345678.123456789012345679', 0, '123456789012345678.123456789012345679'],
] as const)('完整、缺项和零值保持独立：%s/%s/%s', async (total, known, missing, label) => {
  show({ harvest_weight_kg: total, harvest_known_weight_kg: known, harvest_missing_weight_lines: missing })
  await screen.findByText('已记捕捞重量（公斤）')
  expect(screen.getByText('已记捕捞重量（公斤）').closest('tr')).toHaveTextContent(label)
})

it('旧版字段不存在明确本版未统计，不补0或实时15', async () => {
  show(); await screen.findByText('已记捕捞重量（公斤）')
  expect(screen.getByText('已记捕捞重量（公斤）').closest('tr')).toHaveTextContent('本版未统计')
  expect(screen.getByText('已记补苗数量').closest('tr')).toHaveTextContent('本版未统计')
})

it('字段三元组损坏不显示小计为总量', async () => {
  show({ harvest_weight_kg: '15', harvest_known_weight_kg: '15', harvest_missing_weight_lines: 1 })
  expect(await screen.findByRole('alert')).toHaveTextContent('未完整读取')
  expect(screen.queryByText('已记捕捞重量（公斤）')).not.toBeInTheDocument()
})

it('新公斤比较字段沿用通用表，缺项原因保小计而不显示差值', () => {
  const window = { unit_id: 'pond', time_zone: 'Asia/Shanghai', time_from: '2026-10-01T00:00:00Z', time_to: '2026-10-02T00:00:00Z' }
  const side = { involved: 0, forecast: 0, newly_triggered: 0, continuing: 0 }
  const value: QualityPeriodComparison = { state: 'PARTIAL', policy_version: 'same-pond-period-comparison-v2', data_cutoff_at: '2026-10-02T00:00:00Z', windows: { current: window, reference: window }, water: [], environment: [], production: [{ field: 'harvest_weight_kg', label: '已记捕捞重量', state: 'UNKNOWN', current: null, reference: '5', current_unit: '公斤', reference_unit: '公斤', difference: null, percentage: null, percentage_state: 'UNKNOWN', notes: [{ code: 'PRODUCTION_WEIGHT_INCOMPLETE', message: '总量未知；已记小计 3（1 条未记录重量）' }] }], alerts: { current: side, reference: side, shared_event_count: 0, involved_difference: 0, newly_triggered_difference: 0, notes: [] }, limitations: [] }
  render(<QualityReportComparison value={value} />)
  const node = screen.getByLabelText('同塘时段对比') as HTMLDetailsElement
  act(() => { node.open = true; fireEvent(node, new Event('toggle')) })
  fireEvent.click(screen.getByRole('button', { name: '已记作业' }))
  expect(screen.getByText('已记捕捞重量').closest('tr')).toHaveTextContent('资料待核')
  expect(screen.getByText('总量未知；已记小计 3（1 条未记录重量）')).toBeInTheDocument()
})
