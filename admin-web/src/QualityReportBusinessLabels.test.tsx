import { render, screen } from '@testing-library/react'
import QualityReportDetail from './QualityReportDetail'
import { reportDetail } from './qualityReportTestFixtures'
import type { FarmClient } from './api/farm'

const labels = { unit: '鸡舍', units: '各鸡舍', species: '品种', stock: '进栏', supplement: '补栏',
  harvest: '出栏', monitoring: '环境监测', monitoring_subject: '环境状况', whole_unit: '整舍', count_unit: '只' }
function show(value: unknown = labels) {
  const detail = reportDetail(); detail.report.pending_update = false
  if (value !== null) detail.version!.summary.business_labels = value as typeof labels
  Object.assign(detail.version!.summary.production, { records: 7, stock_count: '100', mortality_count: '5',
    harvest_count: '95', feeding_kg: '25', unreviewed_records: 7 })
  detail.version!.summary.monitoring.valid_samples = 0
  const before = JSON.stringify(detail)
  const request = vi.fn().mockResolvedValue(detail)
  const client = { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  render(<QualityReportDetail client={client} company="A" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  return { detail, before, request }
}

it('鸡舍报告消费冻结词与只，不改变100/5/95/25、待复核或后台数据', async () => {
  const h = show()
  expect((await screen.findByText('已记进栏数量（只）')).closest('tr')).toHaveTextContent('100')
  expect(screen.getByText('已记死亡数量（只）').closest('tr')).toHaveTextContent('5')
  expect(screen.getByText('出栏登记数量（只）').closest('tr')).toHaveTextContent('95')
  expect(screen.getByText('已记投喂').closest('tr')).toHaveTextContent('25 公斤')
  expect(screen.getByText('尚未复核').closest('tr')).toHaveTextContent('7 笔')
  expect(screen.getByText(/暂不能判断环境状况/)).toBeInTheDocument()
  expect(screen.getByText('已记出栏重量（公斤）')).toBeInTheDocument()
  expect(screen.queryByText('捕捞登记数量')).not.toBeInTheDocument()
  expect(h.request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
  expect(JSON.stringify(h.detail)).toBe(h.before)
})

it('旧无字典版本继续原有鱼塘用词，不猜名称或加数量单位', async () => {
  show(null)
  await screen.findByText('已记放养数量')
  expect(screen.getByText('捕捞登记数量')).toBeInTheDocument()
  expect(screen.queryByText('已记进栏数量（只）')).not.toBeInTheDocument()
})

it.each([{ ...labels, count_unit: 3 }, { ...labels, harvest: '' }])('损坏可选词字典按原错误反馈，不显示错单位', async value => {
  show(value)
  expect(await screen.findByRole('alert')).toHaveTextContent('未完整读取')
  expect(screen.queryByText('出栏登记数量（只）')).not.toBeInTheDocument()
})
