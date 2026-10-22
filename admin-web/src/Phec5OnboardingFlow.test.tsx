// Real UI components with an in-memory API: never submits test frames or facts to production.
import { webcrypto } from 'node:crypto'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { adminApi } from './api'
import SensorOnboardingWorkspace from './SensorOnboardingWorkspace'
import type { CollectionConfig, Reading, Snapshot } from './SensorConfigurationWorkspace'
import type { Draft, Published } from './SensorTemplateWorkspace'
import type { Gateway, Station } from './types'
import { phec5Draft, phec5Metrics, temperatureReview } from './test/phec5-fixture'
import { reminders } from './test/sensor-flow-fixture'

const original = { ...adminApi }
beforeEach(() => { vi.stubGlobal('crypto', webcrypto); sessionStorage.clear() })
afterEach(() => { Object.assign(adminApi, original); vi.unstubAllGlobals() })

it('an operator onboards all five PHEC5 values using only the backend UI, with K=1 and address09 carried through ACK/storage gates', async () => {
  const station: Station = { id: 'qa-base', organizationId: 'test-org', code: 'QA', name: 'TEST_ONLY 基地', organization: '测试', status: 'ACTIVE', source: 'TEST_GENERATOR', freshness: '', gatewayCount: 1, sensorCount: 0 }
  const gateway: Gateway = { id: 'qa-box', stationCode: 'QA', code: 'QA-BOX', name: 'TEST_ONLY V2', serialNo: '', status: '正常', firmware: '1.1.1', lastSeen: '', source: 'TEST_GENERATOR' }
  const config: CollectionConfig = { node_id: 'qa-node', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [] }
  let snapshot: Snapshot = { desired_revision: 11, reported_revision: 11, sync_status: 'APPLIED', payload: JSON.stringify(config), node_id: 'qa-node', binding_current: true }
  let draft = phec5Draft()
  draft = { ...draft, unresolved_issues: [...draft.unresolved_issues, ...reminders] }
  let published: Published[] = []
  let readings: Reading[] = []
  const calls: Array<{ path: string; method: string; body?: Record<string, unknown> }> = []
  const decoded = Object.fromEntries(draft.candidate!.outputs.map((o, i) => [o.channel_key, [6.75, 445.6, 25.5, 223, 245][i]]))
  const bytes = [9, 3, 10, 2, 163, 17, 104, 0, 255, 0, 223, 0, 245]
  let crc = 0xffff
  for (const byte of bytes) { crc ^= byte; for (let bit = 0; bit < 8; bit++) crc = crc & 1 ? (crc >>> 1) ^ 0xa001 : crc >>> 1 }
  const raw = [...bytes, crc & 255, crc >>> 8].map(b => b.toString(16).padStart(2, '0')).join('')
  Object.assign(adminApi, { mode: 'api', async read(path: string) {
    calls.push({ path, method: 'GET' })
    if (path.endsWith('/drafts/phec5')) return draft
    if (path.includes('sensor-model-templates')) return { drafts: [draft], published }
    if (path.endsWith('/configuration')) return snapshot
    if (path.includes('measurement-points')) return [{ point_id: 'qa-point', name: '一号塘东侧' }]
    if (path.includes('channel-telemetry')) return readings
    if (path.includes('runtime-status')) return { channels: [] }
    if (path.endsWith('/diagnostic-reads/qa-read')) return { request_id: 'qa-read', status: 'OK', raw_frame_hex: raw, observed_at_ms: Date.now() }
    if (path.includes('sensor-document')) return []
    throw new Error('LOCAL_QA_UNKNOWN_READ')
  }, async mutate(path: string, method: string, body: Record<string, unknown>) {
    calls.push({ path, method, body })
    if (path === '/sensor-documents') return { document_id: 'qa-document', original_filename: 'PHEC5-test.pdf', media_type: 'application/pdf', revision: 1, state: 'READY' }
    if (path.endsWith('/sensor-documents/qa-document/parse')) return { draft_id: 'phec5', revision: 1, processing_mode: 'LOCAL_TEXT', parse_summary: { source_kind: 'PDF', page_count: 15, table_count: 19, unreadable_pages: [], truncated: false, mapped_output_count: 5 } }
    if (path.endsWith('/diagnostic-reads')) {
      expect(body).toMatchObject({ address: 9, bus_id: 'rs485-1', function: 3, start: 0, count: 5 })
      return { request_id: 'qa-read', status: 'PENDING' }
    }
    if (path.endsWith('/diagnostic-reads/qa-read/preview')) return { values: decoded }
    if (path.endsWith('/drafts/phec5') && method === 'PATCH') {
      expect(body.expected_revision).toBe(draft.revision)
      draft = { ...draft, ...body, revision: draft.revision + 1 } as Draft
      expect(draft.candidate?.outputs[1].scale).toBe(.1)
      expect(draft.sample_frames[0].raw_hex).toBe(raw)
      draft.sample_preview = [{ sample_id: draft.sample_frames[0].sample_id, status: 'DECODED', values: decoded }]
      return draft
    }
    if (path.endsWith('/publish')) {
      expect(draft.unresolved_issues).toEqual([])
      expect(draft.sample_preview?.[0].status).toBe('DECODED')
      published = [{ organization_id: 'test-org', manufacturer: draft.manufacturer, model_name: draft.model_name, template: draft.candidate! }]
      return { template_id: draft.template_id, version: 1 }
    }
    if (path.endsWith('/configuration/preview')) return { added: ['new'], changed: [], removed: [] }
    if (path.endsWith('/configuration')) {
      const target = body.desired as CollectionConfig
      expect(target.buses).toEqual(config.buses)
      expect(target.devices).toHaveLength(1)
      expect(target.devices[0]).toMatchObject({ modbus_address: 9, bus_id: 'rs485-1', point_id: 'qa-point', interval_seconds: 30 })
      expect(target.devices[0].channels.filter(c => c.enabled)).toHaveLength(5)
      expect(target.devices[0].template.outputs.map(o => o.metric_code)).toEqual([41202, 41204, 41201, 41210, 41211])
      snapshot = { ...snapshot, desired_revision: 12, sync_status: 'WAITING_DEVICE', payload: JSON.stringify(target) }
      return snapshot
    }
    throw new Error('LOCAL_QA_UNKNOWN_WRITE')
  } })
  const props = { station, gateways: [gateway], roles: ['STATION_OPERATOR'], metrics: phec5Metrics, accountId: 'qa-operator' }
  const view = render(<SensorOnboardingWorkspace {...props} />)
  fireEvent.change(await screen.findByLabelText('安装测点'), { target: { value: 'qa-point' } })
  fireEvent.change(screen.getByLabelText('传感器实际地址'), { target: { value: '9' } })
  fireEvent.click(screen.getByRole('button', { name: '下一步：选择型号或说明书' }))
  fireEvent.change(await screen.findByLabelText('选择说明书文件'), { target: { files: [new File(['LOCAL_QA_ONLY'], 'PHEC5-test.pdf', { type: 'application/pdf' })] } })
  fireEvent.click(screen.getByRole('button', { name: '上传并解析说明书' }))
  fireEvent.change(await screen.findByLabelText('水体电导率实物量程'), { target: { value: '1-2000' } })
  for (const note of [...reminders, temperatureReview]) fireEvent.click(screen.getByLabelText(note))
  expect(screen.getByRole('region', { name: '当前识别结果' })).toHaveTextContent('5 个测量指标')
  expect(screen.getByRole('button', { name: '确认并发布模板' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '只读试采一次' }))
  fireEvent.click(await screen.findByRole('button', { name: '核对后填入样例' }, { timeout: 5000 }))
  await screen.findByRole('button', { name: '已采用此样例，请保存草稿' })
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(screen.getByLabelText(/我已核对原文、地址/)).toBeEnabled())
  fireEvent.click(screen.getByLabelText(/我已核对原文、地址/))
  fireEvent.click(screen.getByRole('button', { name: '确认并发布模板' }))
  fireEvent.click(await screen.findByRole('button', { name: '检查变更' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '保存并同步' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '保存并同步' }))
  await screen.findByText(/等待设备确认：目标 12/)
  const writes = calls.filter(c => c.method !== 'GET').length
  view.unmount(); render(<SensorOnboardingWorkspace {...props} />)
  await screen.findByText(/等待设备确认：目标 12/)
  expect(calls.filter(c => c.method !== 'GET')).toHaveLength(writes)
  const device = (JSON.parse(snapshot.payload!) as CollectionConfig).devices[0]
  const all = device.channels.map((c, i) => ({ channel_id: c.channel_id, asset_id: device.asset_id, point_id: device.point_id, binding_revision: c.binding_revision, config_revision: 12, observed_at_ms: Date.now(), value: [6.75, 445.6, 25.5, 223, 245][i], unit: device.template.outputs[i].unit, quality: 'SUSPECT', calibration_state: 'UNVERIFIED' }))
  async function refresh() {
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新状态' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: '刷新状态' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新状态' })).toBeEnabled())
  }
  snapshot = { ...snapshot, reported_revision: 12, sync_status: 'APPLIED' }
  readings = all.slice(0, 4)
  await refresh()
  expect(screen.getByText('445.6 μS/cm')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: '查看基地大屏' })).not.toBeInTheDocument()
  readings = all.map((r, i) => i === 4 ? { ...r, config_revision: 11 } : r)
  await refresh()
  expect(screen.queryByRole('link', { name: '查看基地大屏' })).not.toBeInTheDocument()
  readings = all
  await refresh()
  expect(await screen.findByRole('link', { name: '查看基地大屏' })).toHaveAttribute('href', '/screens/base/qa-base')
  expect(screen.getByText('245 ppm')).toBeInTheDocument()
  expect(screen.getAllByText(/质量：存疑/)).toHaveLength(5)
  expect(calls.filter(c => c.method !== 'GET').every(c => /sensor-documents|diagnostic-reads|sensor-model-templates|configuration/.test(c.path))).toBe(true)
}, 15000)
