import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import QualityLabV2Editor from './QualityLabV2Editor'
import { FarmRequestError, type FarmClient } from './api/farm'
import type { QualityOptions } from './qualityReportTypes'
import { reportOptions } from './qualityReportTestFixtures'
import { emptyLabSample, type LabV2Detail } from './qualityLabV2'

const id = (n: number) => '00000000-0000-4000-8000-' + String(n).padStart(12, '0')
let uploadName = '营业执照.pdf'
vi.mock('./FarmFiles', () => ({ default: ({ onUploaded, disabled }: { onUploaded: (file: unknown) => void; disabled: boolean }) => <button disabled={disabled} onClick={() => onUploaded({ asset_id: id(9), name: uploadName, content_type: 'application/pdf' })}>选择原件</button> }))
const options: QualityOptions = { ...reportOptions, unit_options: [{ ...reportOptions.unit_options[0], unit_id: id(1), station_id: id(5), can_edit_lab: true }] }
function harness() {
  const request = vi.fn().mockImplementation(async (_path: string, method = 'GET') => method === 'POST' ? { schema_version: 2, document_id: id(10), version: 1, current_version: 1, review_status: 'NONE' } : undefined)
  const client = { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path, contextVersion: () => 'epoch1' } as unknown as FarmClient
  return { request, props: { client, company: 'A', userId: 'owner', options, original: null, onClose: vi.fn(), onSaved: vi.fn(), onPendingChange: vi.fn(), onCommandChange: vi.fn() } }
}

it('上传营业执照自动归为资质证照：不显示样本，按公司级保存且样本为空', async () => {
  uploadName = '营业执照.pdf'
  const h = harness()
  render(<QualityLabV2Editor {...h.props} canEditCompany />)
  expect(screen.getByText(/样本 1/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('radio', { name: '资质证照' }))
  expect(screen.queryByText(/样本 1/)).not.toBeInTheDocument()
  expect(screen.getByRole('radio', { name: '公司' })).toBeChecked()
  expect(screen.queryByRole('radio', { name: '基地' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '选择原件' }))
  expect(screen.getByLabelText('多样本资料名称')).toHaveValue('营业执照')
  fireEvent.change(screen.getByLabelText('有效期至'), { target: { value: '2030-01-01' } })
  fireEvent.click(screen.getByRole('button', { name: '保存并引用' }))
  await waitFor(() => expect(h.props.onSaved).toHaveBeenCalledOnce())
  const body = h.request.mock.calls.find(([, method]) => method === 'POST')![2]
  expect(body).toMatchObject({ schema_version: 2, category: 'QUALIFICATION', scope_level: 'COMPANY', station_ids: [], unit_ids: [], valid_until: '2030-01-01', samples: [] })
})

it('没有公司级权限时不出现“公司”选项、默认可写基地，猜分类不覆盖手选分类', () => {
  uploadName = '营业执照.pdf'
  const h = harness()
  render(<QualityLabV2Editor {...h.props} options={{ ...options, station_options: [{ station_id: id(5), base_name: '海湾基地', can_edit_lab: true }, { station_id: id(6), base_name: '只读基地', can_edit_lab: false }] }} canEditCompany={false} />)
  fireEvent.click(screen.getByRole('radio', { name: '其他资料' }))
  expect(screen.queryByRole('radio', { name: '公司' })).not.toBeInTheDocument()
  expect(screen.getByRole('radio', { name: '基地' })).toBeChecked()
  expect(screen.getByRole('checkbox', { name: '海湾基地' })).toBeInTheDocument(); expect(screen.queryByRole('checkbox', { name: '只读基地' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '选择原件' }))
  expect(screen.getByRole('radio', { name: '其他资料' })).toBeChecked()
})

it('检测报告已选样本归属时，按文件名只提示不切换分类', () => {
  uploadName = '营业执照.pdf'
  const h = harness()
  render(<QualityLabV2Editor {...h.props} />)
  fireEvent.change(screen.getByLabelText('样本归属'), { target: { value: 'UNIT:' + id(1) } })
  fireEvent.click(screen.getByRole('button', { name: '选择原件' }))
  expect(screen.getByRole('radio', { name: '检测报告' })).toBeChecked()
  expect(screen.getByText('按文件名看像资质证照，如需请手动切换')).toBeVisible()
})

it('历史版本没有分类时按检测报告显示样本，不借用资料行的当前分类', () => {
  const h = harness()
  const original: LabV2Detail = { document: { document_id: id(10), current_version: 2, category: 'QUALIFICATION', scope_level: 'COMPANY' }, version: { schema_version: 2, document_id: id(10), version: 1, title: '旧检测', filename: null, asset_id: id(8), status: 'ACTIVE', source: { generation: id(11) }, asset: { asset_id: id(8), filename: null, content_type: 'application/pdf', byte_size: 10, sha256: 'a'.repeat(64) }, samples: [{ sample_id: id(20), unit_id: id(1), batch_id: null, sample: emptyLabSample(), results: [], dirty_paths: [], can_edit: true }] }, is_historical: false, can_open_original: false, extraction_job: null, permissions: { can_read_lab: true, can_edit_lab: true, can_edit_document: true, can_edit_any_sample: true } }
  render(<QualityLabV2Editor {...h.props} original={original} readOnly />)
  expect(screen.getByRole('radio', { name: '检测报告' })).toBeChecked()
  expect(screen.getByText(/样本 1/)).toBeInTheDocument()
})

it('样本的下拉列出塘口和地块，并带类型', () => {
  const h = harness()
  const pond = { ...options.unit_options[0], unit_type: 'POND' }
  render(<QualityLabV2Editor {...h.props} options={{ ...options, unit_options: [pond, { ...pond, unit_id: id(2), name: '荔枝一区', unit_type: 'FIELD', can_generate: false }] }} />)
  const select = screen.getByLabelText('样本归属')
  expect(within(select).getByRole('option', { name: /地块 · .*荔枝一区/ })).toBeInTheDocument()
  expect(within(select).getByRole('option', { name: '塘口 · 海湾基地 / 34号塘' })).toBeInTheDocument()
  expect(within(select).getByRole('option', { name: '请选择塘口、地块或明确批次' })).toBeInTheDocument()
})

it('归属单选的塘口一项：未选写“塘口或地块”，全选地块写“地块”，混选写“塘口和地块”', () => {
  uploadName = '其他说明.pdf'
  const h = harness()
  const pond = { ...options.unit_options[0], unit_type: 'POND' }
  render(<QualityLabV2Editor {...h.props} options={{ ...options, unit_options: [pond, { ...pond, unit_id: id(2), name: '荔枝一区', unit_type: 'FIELD', can_generate: false }] }} />)
  fireEvent.click(screen.getByRole('radio', { name: '其他资料' }))
  fireEvent.click(screen.getByRole('radio', { name: '塘口或地块' }))
  const choices = screen.getByRole('group', { name: '所属塘口或地块' })
  fireEvent.click(within(choices).getByRole('checkbox', { name: '地块 · 海湾基地 / 荔枝一区' }))
  expect(screen.getByRole('radio', { name: '地块' })).toBeChecked()
  fireEvent.click(within(choices).getByRole('checkbox', { name: '塘口 · 海湾基地 / 34号塘' }))
  expect(screen.getByRole('radio', { name: '塘口和地块' })).toBeChecked()
})

it('地块化验缺日期被拒时，显示后端给的提示', async () => {
  uploadName = '土壤化验单.pdf'
  const h = harness()
  h.request.mockImplementation(async (_path: string, method = 'GET') => { if (method === 'POST') throw new FarmRequestError('VALIDATION_FAILED', '地块的土壤化验要填采样日期或报告日期', 422) })
  render(<QualityLabV2Editor {...h.props} />)
  fireEvent.change(screen.getByLabelText('样本归属'), { target: { value: 'UNIT:' + id(1) } })
  fireEvent.click(screen.getByRole('button', { name: '选择原件' }))
  fireEvent.click(screen.getByRole('button', { name: '保存并引用' }))
  expect(await screen.findByText('地块的土壤化验要填采样日期或报告日期')).toBeInTheDocument()
  expect(h.props.onSaved).not.toHaveBeenCalled()
})

it('塘口很多时能搜、能全选符合条件的；搜索不丢已选，只看已选写出总数，保存全部已选', async () => {
  uploadName = '其他说明.pdf'
  const h = harness(), units = Array.from({ length: 30 }, (_, i) => ({ ...options.unit_options[0], unit_type: 'POND', unit_id: id(100 + i), name: i + 1 + '号塘', base_name: i < 20 ? '海湾基地' : '山地基地' }))
  render(<QualityLabV2Editor {...h.props} options={{ ...options, unit_options: units }} />)
  fireEvent.click(screen.getByRole('radio', { name: '其他资料' })); fireEvent.click(screen.getByRole('button', { name: '选择原件' }))
  const box = within(screen.getByRole('group', { name: '所属塘口或地块' }))
  fireEvent.click(box.getByRole('checkbox', { name: '塘口 · 海湾基地 / 1号塘' }))
  fireEvent.change(box.getByRole('searchbox'), { target: { value: '山地' } })
  expect(box.getAllByRole('checkbox')).toHaveLength(10)
  fireEvent.click(box.getByRole('button', { name: '全选符合条件的（10）' }))
  fireEvent.change(box.getByRole('searchbox'), { target: { value: '' } })
  fireEvent.click(box.getByRole('button', { name: '只看已选（11）' })); expect(box.getAllByRole('checkbox')).toHaveLength(11)
  fireEvent.click(screen.getByRole('button', { name: '保存并引用' })); await waitFor(() => expect(h.props.onSaved).toHaveBeenCalledOnce())
  expect(h.request.mock.calls.find(([, method]) => method === 'POST')![2].unit_ids).toHaveLength(11)
})
