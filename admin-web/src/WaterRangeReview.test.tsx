import { webcrypto } from 'node:crypto'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { TemplateEditor, rangeOptions } from './SensorTemplateWorkspace'
import type { Draft } from './SensorTemplateWorkspace'
import type { Gateway, ProtocolMetric } from './types'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const issue = '氨氮实物量程待确认；请选择铭牌或厂家确认的量程，不能按说明书示例猜测。'
const ranges = [{ channel_key: 'ammonia', label: '氨氮实物量程', page: 10, issue,
  options: [{ value: '10', label: '0–10 mg/L', scale: .01 }, { value: '100', label: '0–100 mg/L', scale: .01 }, { value: '1000', label: '0–1000 mg/L', scale: .1 }] }]
const source = { evidence_id: 'original', kind: 'PDF', source_ref: 'manual', sha256: 'a'.repeat(64), locator: '第10页', excerpt: '原文永久保留' }
const draft: Draft = {
  draft_id: 'range-draft', revision: 1, status: 'DRAFT', template_id: 'water', organization_id: 'org',
  manufacturer: '厂家待核对', model_name: '氨氮探头', source_ref: 'manual', description: '', evidence: [source],
  unresolved_issues: [issue, '现场标定待核对'], sample_frames: [{ sample_id: 'old-frame', block_id: 'read-1', raw_hex: '0103060cf502bc00db0000' }],
  candidate: { template_id: 'water', version: 1, source_ref: 'manual', blocks: [{ block_id: 'read-1', function: 3, start: 0, count: 3 }],
    outputs: [
      { channel_key: 'ammonia', metric_code: 41207, unit: 'mg/L', block_id: 'read-1', register_offset: 0, data_type: 'u16', byte_order: 'AB', scale: 0, offset: 0, reject_negative: false },
      { channel_key: 'temperature', metric_code: 41201, unit: '℃', block_id: 'read-1', register_offset: 2, data_type: 's16', byte_order: 'AB', scale: .1, offset: 0, reject_negative: false },
    ], ...{ range_options: ranges } },
}
const metrics: ProtocolMetric[] = [{ code: '41207', name: '氨氮', unit: 'mg/L', status: '生效', version: 'v2.1', source: 'DEVICE' }, { code: '41201', name: '水温', unit: '℃', status: '生效', version: 'v2.1', source: 'DEVICE' }]
const gateway = { id: 'gateway', name: '测试盒子', code: 'GW' } as Gateway
const props = { organizationId: 'org', metrics, gateways: [gateway], draft, inline: true, onClose: vi.fn(), onDone: vi.fn(), onPublished: vi.fn() }
beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto)
  read.mockReset(); mutate.mockReset()
  mutate.mockImplementation(async (_path: string, _method: string, body: Record<string, unknown>) => ({ ...body, draft_id: 'range-draft', revision: 2, status: 'DRAFT' }))
})
afterEach(() => vi.unstubAllGlobals())

it('makes physical range explicit and blocks read/auto publication before selection', () => {
  render(<TemplateEditor {...props} />)
  expect(screen.getByRole('region', { name: '实物量程核对' })).toHaveTextContent('不会修改探头硬件量程、地址或标定')
  expect(screen.getByLabelText('氨氮实物量程')).toHaveValue('')
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: 'gateway' } })
  expect(screen.getByRole('button', { name: '检查连接' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '确认读数并继续接入' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
})

it('sets scale from the explicit choice while retaining other issues and original evidence', async () => {
  render(<TemplateEditor {...props} />)
  fireEvent.change(screen.getByLabelText('氨氮实物量程'), { target: { value: '100' } })
  expect(screen.getAllByLabelText('倍率')[0]).toHaveValue(.01)
  expect(screen.getByLabelText('尚未解决的问题（一行一项）')).toHaveValue('现场标定待核对')
  fireEvent.change(screen.getByLabelText('氨氮实物量程'), { target: { value: '1000' } })
  expect(screen.getAllByLabelText('倍率')[0]).toHaveValue(.1)
  expect(screen.getByLabelText('完整原始回复（含地址与CRC）')).toHaveValue('')
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  const payload = mutate.mock.calls[0][2]
  expect(payload.candidate.outputs[0].scale).toBe(.1)
  expect(payload.candidate).not.toHaveProperty('range_options')
  expect(payload.sample_frames).toEqual([])
  expect(payload.evidence[0]).toEqual(source)
  expect(payload.evidence.at(-1).excerpt).toContain('0–1000 mg/L')
  expect(payload.unresolved_issues).toEqual(['现场标定待核对'])
})

it('retains the choices and required issue when saving an unknown range, even after manual issue clearing', async () => {
  render(<TemplateEditor {...props} />)
  fireEvent.change(screen.getByLabelText('尚未解决的问题（一行一项）'), { target: { value: '' } })
  fireEvent.change(screen.getByLabelText('原文摘录与核对依据'), { target: { value: '量程未知，等待厂家确认' } })
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  expect(mutate.mock.calls[0][2].candidate.range_options).toEqual(ranges)
  expect(mutate.mock.calls[0][2].candidate.outputs[0].scale).toBe(0)
  expect(mutate.mock.calls[0][2].unresolved_issues).toContain(issue)
  expect(screen.getByRole('button', { name: '确认读数并继续接入' })).toBeDisabled()
})

it('requires a new choice after a manual scale change or withdrawal', () => {
  render(<TemplateEditor {...props} />)
  fireEvent.change(screen.getByLabelText('氨氮实物量程'), { target: { value: '100' } })
  fireEvent.change(screen.getAllByLabelText('倍率')[0], { target: { value: '.2' } })
  expect(screen.getByLabelText('氨氮实物量程')).toHaveValue('')
  fireEvent.change(screen.getByLabelText('氨氮实物量程'), { target: { value: '100' } })
  fireEvent.change(screen.getByLabelText('氨氮实物量程'), { target: { value: '' } })
  expect(screen.getAllByLabelText('倍率')[0]).toHaveValue(0)
  expect(screen.getByLabelText('尚未解决的问题（一行一项）')).toHaveValue(`现场标定待核对\n${issue}`)
})

it('rejects malformed/unbounded range metadata', () => {
  expect(rangeOptions({ range_options: ranges })).toEqual(ranges)
  for (const scale of [0, -1, Infinity, '0.1']) {
    expect(rangeOptions({ range_options: [{ ...ranges[0], options: [{ value: 'x', label: 'x', scale }, ...ranges[0].options] }] })).toEqual([])
  }
  expect(rangeOptions({ range_options: [{ ...ranges[0], page: 1000 }] })).toEqual([])
})

it('known reminders become explicit audited checks, not arbitrary issue deletion', async () => {
  const notes = [
    '本地已预填候选读取规则，未调用模型；发布前须核对原文并用现场回复验证。',
    '只生成03/04读取候选；补偿设定值不作为实测指标，不执行改址、调零或标定。',
    '型号名称按上传文件名预填，须核对传感器实物铭牌。',
  ]
  render(<TemplateEditor {...props} draft={{ ...draft, unresolved_issues: [issue, ...notes, 'CRC冲突待解决'] }} />)
  fireEvent.change(screen.getByLabelText('氨氮实物量程'), { target: { value: '100' } })
  for (const note of notes) fireEvent.click(screen.getByLabelText(note))
  expect(screen.getByLabelText('尚未解决的问题（一行一项）')).toHaveValue('CRC冲突待解决')
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  expect(mutate.mock.calls[0][2].unresolved_issues).toEqual(['CRC冲突待解决'])
  for (const note of notes) expect(mutate.mock.calls[0][2].evidence.at(-1).excerpt).toContain(`已人工核对：${note}`)
  expect(screen.getByRole('button', { name: '确认读数并继续接入' })).toBeDisabled()
})

it('no sample or an invalid sample cannot enable publication even after all issues were cleared', async () => {
  render(<TemplateEditor {...props} draft={{ ...draft, unresolved_issues: [], sample_frames: [], candidate: { ...draft.candidate!, ...{ range_options: [] } } }} />)
  expect(screen.getByText(/尚无通过校验的完整样例/)).toBeInTheDocument()
  expect(screen.queryByLabelText(/我已核对原文、地址/)).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '确认读数并继续接入' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
})

it('requires successful saved decoding for every block, not just one sample', () => {
  const candidate = { ...draft.candidate!, blocks: [...draft.candidate!.blocks, { block_id: 'second', function: 3, start: 10, count: 1 }], ...{ range_options: [] } }
  render(<TemplateEditor {...props} draft={{ ...draft, candidate, unresolved_issues: [], sample_preview: [{ sample_id: 'old-frame', status: 'DECODED', values: { ammonia: 1 } }] }} />)
  expect(screen.queryByLabelText(/我已核对原文、地址/)).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '确认读数并继续接入' })).toBeDisabled()
})
