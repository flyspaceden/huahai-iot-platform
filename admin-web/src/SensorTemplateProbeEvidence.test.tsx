import { webcrypto } from 'node:crypto'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import SensorTemplateWorkspace from './SensorTemplateWorkspace'
import type { Gateway, Station } from './types'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
vi.mock('./SensorReadProbe', () => ({
  default: ({ onFrame }: { onFrame: (value: object) => void }) =>
    <button type="button" onClick={() => onFrame({
      raw: '05030803e80102008e00317112',
      requestId: 'eab5cbdc-c99b-4f95-af2c-11c974bff851',
      observedAtMs: 1800000000000,
      gatewayId: 'gateway-1', busId: 'rs485-1', address: 5,
    })}>注入已核对试读</button>,
}))

const station: Station = { id: 'station-1', organizationId: 'org-1', code: 'YJ', name: '阳江', organization: '华海', status: 'ACTIVE', source: 'DEVICE', freshness: '', gatewayCount: 1, sensorCount: 1 }
const gateway: Gateway = { id: 'gateway-1', code: 'ED1', name: '阳江盒子', stationCode: 'YJ', serialNo: '', status: '正常', firmware: '', lastSeen: '', source: 'DEVICE' }
const template = {
  template_id: 'soil5', version: 2, source_ref: 'sensor-document:64712c90-0c1c-469d-9384-ea85c46363b5',
  blocks: [{ block_id: 'read-1', function: 3, start: 0, count: 4 }],
  outputs: [{ channel_key: 'temperature', metric_code: 41301, unit: '℃', block_id: 'read-1', register_offset: 1,
    data_type: 's16', byte_order: 'AB', scale: 0.1, offset: 0, reject_negative: false }],
}

beforeEach(() => {
  Object.defineProperty(globalThis, 'crypto', { configurable: true, value: webcrypto })
  read.mockReset().mockImplementation((path: string) => Promise.resolve(path.includes('sensor-document')
    ? [] : { published: [{ organization_id: 'org-1', manufacturer: '厂家', model_name: '五插针', template }], drafts: [] }))
  mutate.mockReset().mockImplementation((_path: string, _method: string, body: object) =>
    Promise.resolve({ ...body, draft_id: 'new-draft', revision: 1, status: 'DRAFT' }))
})

it('保存现场试读时将任务来源作为 RAW_FRAME 证据关联到样例', async () => {
  render(<SensorTemplateWorkspace station={station} metrics={[]} roles={['PLATFORM_SUPER_ADMIN']} gateways={[gateway]} />)
  fireEvent.click(await screen.findByRole('button', { name: '建立新版本' }))
  fireEvent.click(screen.getByRole('button', { name: '注入已核对试读' }))
  await waitFor(() => expect(screen.getByLabelText('完整原始回复（含地址与CRC）')).toHaveValue('05030803e80102008e00317112'))
  fireEvent.change(screen.getByLabelText('原文摘录与核对依据'), { target: { value: '已核对说明书及现场探头身份' } })
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(mutate).toHaveBeenCalled())
  const payload = mutate.mock.calls[0][2]
  const rawEvidence = payload.evidence.find((item: { kind: string }) => item.kind === 'RAW_FRAME')
  expect(rawEvidence.source_ref).toBe('diagnostic-read:eab5cbdc-c99b-4f95-af2c-11c974bff851')
  expect(rawEvidence.excerpt).toBe('05030803e80102008e00317112')
  expect(payload.sample_frames[0].source_evidence_id).toBe(rawEvidence.evidence_id)
  expect(payload.evidence.some((item: { kind: string }) => item.kind === 'MANUAL')).toBe(true)
  expect(mutate.mock.calls.some(([path]) => String(path).includes('/publish'))).toBe(false)
})
