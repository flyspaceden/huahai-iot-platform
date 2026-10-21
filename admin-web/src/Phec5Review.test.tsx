import { webcrypto } from 'node:crypto'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { TemplateEditor, type Draft } from './SensorTemplateWorkspace'
import { phec5Draft, phec5Metrics, temperatureReview } from './test/phec5-fixture'
const { mutate } = vi.hoisted(() => ({ mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read: vi.fn(), mutate } }))
beforeEach(() => { vi.stubGlobal('crypto', webcrypto); mutate.mockReset().mockImplementation(async (_path: string, _method: string, body: object) => ({ ...body, draft_id: 'phec5', revision: 2, status: 'DRAFT' })) })
afterEach(() => vi.unstubAllGlobals())

it('shows five values but requires physical EC range and temperature-source review before publication', async () => {
  render(<TemplateEditor inline organizationId="test-org" draft={phec5Draft()} gateways={[]} metrics={phec5Metrics} onClose={() => {}} onDone={() => {}} onPublished={() => {}} />)
  expect(screen.getByRole('region', { name: '当前识别结果' })).toHaveTextContent('5 个测量指标')
  expect(screen.getByRole('region', { name: '当前识别结果' })).toHaveTextContent('总溶解固体（TDS）（ppm）')
  expect(screen.getByLabelText('水体电导率实物量程')).toHaveValue('')
  expect(screen.getByRole('button', { name: '只读试采一次' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('水体电导率实物量程'), { target: { value: '1-2000' } })
  expect(screen.getAllByLabelText('倍率')[1]).toHaveValue(.1)
  fireEvent.change(screen.getByLabelText('水体电导率实物量程'), { target: { value: '10-20000' } })
  expect(screen.getAllByLabelText('倍率')[1]).toHaveValue(1)
  fireEvent.click(screen.getByLabelText(temperatureReview))
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  const payload = mutate.mock.calls[0][2] as Draft
  expect(payload.unresolved_issues).toEqual([])
  expect(payload.evidence.at(-1)?.excerpt).toContain(`已人工核对：${temperatureReview}`)
  expect(payload.candidate?.outputs.map(o => o.metric_code)).toEqual([41202, 41204, 41201, 41210, 41211])
  expect(screen.getByLabelText(/我已核对原文、地址/)).toBeDisabled()
  expect(screen.getByRole('button', { name: '确认并发布模板' })).toBeDisabled()
})
