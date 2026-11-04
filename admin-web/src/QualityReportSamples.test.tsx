import { render, screen, within } from '@testing-library/react'
import QualityReportDetail from './QualityReportDetail'
import { reportDetail } from './qualityReportTestFixtures'
import type { FarmClient } from './api/farm'

function multi() {
  const detail = reportDetail(), doc = 'institution-original'
  detail.version!.summary.lab.documents_count = 1
  detail.version!.summary.lab.documents = ['S01', 'S02'].map((number, index) => ({
    document_id: doc, document_version: 2, sample_id: 'sample-' + index, sample_version: 1,
    title: '同一原件', institution: '检测机构', report_number: '报告编号', sample_number: number,
    sample_matrix: '鱼体', species_name: '草鱼', sampled_at: null, sample_date: '2026-10-29',
    sampling_day_local: '2026-10-29', sampling_timezone: 'Asia/Shanghai', date_precision: 'DATE_ONLY',
    unit_id: 'pond', batch_id: null, subject_scope: 'POND_SAMPLE', scope_note: '仅所列样本',
  }))
  const original = detail.version!.summary.lab.results[0]
  detail.version!.summary.lab.results = ['0', '0.1'].map((value, index) => ({
    ...original, name: '同一检测项目', raw_result: value, value, qualifier: 'VALUE',
    document_id: doc, document_version: 2, sample_id: 'sample-' + index, sample_version: 1,
  }))
  return detail
}

it('同一原件的两个样本保留独立说明，结果行明确显示对应样本', async () => {
  const detail = multi(), before = structuredClone(detail), request = vi.fn().mockResolvedValue(detail)
  render(<QualityReportDetail client={{ request, organizationPath: (_: string, path: string) => path } as unknown as FarmClient} company="company" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  await screen.findByText('样本 S01')
  const table = screen.getByRole('table', { name: '产品检测结果', hidden: true })
  const rows = within(table).getAllByRole('row', { hidden: true })
  expect(rows[1]).toHaveTextContent('样本 S01')
  expect(rows[1]).toHaveTextContent('0')
  expect(rows[2]).toHaveTextContent('样本 S02')
  expect(rows[2]).toHaveTextContent('0.1')
  expect(screen.getAllByText('同一原件 · 第 2 版')).toHaveLength(2)
  expect(detail).toEqual(before)
})

it('样本结果指向不存在的样本时拒绝正文，不套用同一原件的另一个样本', async () => {
  const detail = multi()
  detail.version!.summary.lab.results[0].sample_id = 'not-present'
  render(<QualityReportDetail client={{ request: vi.fn().mockResolvedValue(detail), organizationPath: (_: string, path: string) => path } as unknown as FarmClient} company="company" reportId="report" onBack={vi.fn()} onEvidence={vi.fn()} />)
  expect(await screen.findByRole('alert')).toHaveTextContent(/读取|完整/)
  expect(screen.queryByText('样本 S02')).not.toBeInTheDocument()
})
