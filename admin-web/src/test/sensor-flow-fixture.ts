// In-memory test fixture. Never imported by the production entrypoint.
import type { Draft, Published } from '../SensorTemplateWorkspace'
import type { CollectionConfig, Reading } from '../SensorConfigurationWorkspace'
import type { Gateway, ProtocolMetric, Station } from '../types'

export const reminders = [
  '本地已预填候选读取规则，未调用模型；发布前须核对原文并用现场回复验证。',
  '只生成03/04读取候选；补偿设定值不作为实测指标，不执行改址、调零或标定。',
  '型号名称按上传文件名预填，须核对传感器实物铭牌。',
]
export function sensorFlowFixture(known = false) {
  const issue = '氨氮实物量程待确认；请选择铭牌或厂家确认的量程，不能按说明书示例猜测。'
  const template = { template_id: 'qa-ammonia', version: 1, source_ref: 'manual', blocks: [{ block_id: 'read-1', function: 3, start: 0, count: 3 }], outputs: [
    { channel_key: 'ammonia', metric_code: 41207, unit: 'mg/L', block_id: 'read-1', register_offset: 0, data_type: 'u16', byte_order: 'AB', scale: 0, offset: 0, reject_negative: false },
    { channel_key: 'temperature', metric_code: 41201, unit: '℃', block_id: 'read-1', register_offset: 2, data_type: 's16', byte_order: 'AB', scale: .1, offset: 0, reject_negative: false },
  ] }
  let draft: Draft = { draft_id: 'qa-draft', revision: 1, status: 'DRAFT', template_id: template.template_id, organization_id: 'qa-org', manufacturer: '测试厂家待核对', model_name: '氨氮探头（本地隔离测试）', source_ref: 'manual', description: '',
    candidate: { ...template, ...{ range_options: [{ channel_key: 'ammonia', label: '氨氮实物量程', issue, page: 10, options: [{ value: '100', label: '0–100 mg/L', scale: .01 }, { value: '1000', label: '0–1000 mg/L', scale: .1 }] }] } },
    evidence: [{ evidence_id: 'original', kind: 'PDF', source_ref: 'manual', sha256: 'a'.repeat(64), locator: '第10页', excerpt: 'TEST_ONLY 原文摘录' }], unresolved_issues: [...reminders, issue], sample_frames: [] }
  let published: Published[] = []
  const config: CollectionConfig = { node_id: 'qa-node', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [] }
  if (known) {
    const validated = { ...template, outputs: template.outputs.map(output => ({ ...output, scale: output.scale || .01 })) }
    published = [{ organization_id: 'qa-org', model_name: '氨氮和水温探头', manufacturer: '本地测试', template: validated }]
    config.devices.push({ asset_id: 'qa-existing', point_id: 'qa-point', bus_id: 'rs485-1', modbus_address: 2, interval_seconds: 30,
      enabled: true, template: validated, channels: validated.outputs.map(output => ({ channel_id: 'qa-existing-' + output.channel_key, channel_key: output.channel_key, binding_revision: 1, enabled: true })) })
  }
  let state = { desired_revision: 11, reported_revision: 11, sync_status: 'APPLIED', payload: JSON.stringify(config), node_id: 'qa-node', binding_current: true }
  let readings: Reading[] = []
  let trialAddress = 0
  const station: Station = { id: 'qa-station', organizationId: 'qa-org', code: 'QA', name: '本地隔离实测基地', organization: '测试', status: 'ACTIVE', source: 'TEST_GENERATOR', freshness: '', gatewayCount: 1, sensorCount: 0 }
  const gateway: Gateway = { id: 'qa-gateway', stationCode: 'QA', code: 'QA-GW', name: '本地测试盒子', serialNo: '', status: '正常', firmware: '1.1.1', lastSeen: '', source: 'TEST_GENERATOR' }
  const metrics: ProtocolMetric[] = [{ code: '41207', name: '氨氮', unit: 'mg/L', status: '生效', version: '2.1', source: 'TEST_GENERATOR' }, { code: '41201', name: '水温', unit: '℃', status: '生效', version: '2.1', source: 'TEST_GENERATOR' }]
  const log: Array<{ path: string; method: string; body?: Record<string, unknown> }> = []
  const api = { mode: 'api', async read(path: string): Promise<unknown> {
    log.push({ path, method: 'GET' })
    if (path.endsWith('/drafts/qa-draft')) return draft
    if (path.includes('sensor-model-templates')) return { drafts: [draft], published }
    if (path.includes('sensor-document')) return []
    if (path.endsWith('/configuration')) return state
    if (path.includes('measurement-points')) return [{ point_id: 'qa-point', name: '一号塘东侧' }]
    if (path.includes('channel-telemetry')) return readings
    if (path.includes('runtime-status')) return { channels: [] }
    if (path.includes('diagnostic-reads/qa-read')) return trialAddress === (known ? 11 : 7)
      ? { request_id: 'qa-read', status: 'OK', raw_frame_hex: known ? '0b0306007b02bc00fafbc0' : '070306007b02bc00faaec0', observed_at_ms: Date.now() }
      : { request_id: 'qa-read', status: 'FAILED', raw_frame_hex: null, error_code: 'SENSOR_RESPONSE_TIMEOUT', observed_at_ms: Date.now() }
    throw new Error('LOCAL_QA_UNKNOWN_READ')
  }, async mutate(path: string, method: string, body: Record<string, unknown>): Promise<unknown> {
    log.push({ path, method, body })
    if (path.endsWith('/diagnostic-reads')) { trialAddress = Number(body.address); return { request_id: 'qa-read', status: 'SENT' } }
    if (path.includes('/diagnostic-reads/') && path.endsWith('/preview')) return { values: { ammonia: 1.23, temperature: 25 } }
    if (path.endsWith('/drafts/qa-draft') && method === 'PATCH') {
      draft = { ...draft, ...body, revision: draft.revision + 1 } as Draft
      draft.sample_preview = draft.sample_frames.map(s => ({ sample_id: s.sample_id, status: 'DECODED', values: { ammonia: 1.23, temperature: 25 } }))
      return draft
    }
    if (path.endsWith('/publish')) {
      if (draft.unresolved_issues.length || !draft.sample_frames.length) throw new Error('LOCAL_QA_PUBLICATION_BLOCKED')
      draft = { ...draft, status: 'PUBLISHED' }; published = [{ organization_id: 'qa-org', model_name: draft.model_name, manufacturer: draft.manufacturer, template: draft.candidate! }]
      return { template_id: template.template_id, version: 1 }
    }
    if (path.endsWith('/configuration/preview')) return { added: [(body.desired as CollectionConfig).devices.at(-1)!.asset_id], changed: [], removed: [] }
    if (path.endsWith('/configuration')) { state = { ...state, desired_revision: 12, sync_status: 'WAITING_DEVICE', payload: JSON.stringify(body.desired) }; return state }
    throw new Error('LOCAL_QA_UNKNOWN_WRITE')
  } }
  return { api, log, props: { station, gateways: [gateway], metrics, roles: ['PLATFORM_SUPER_ADMIN'], accountId: 'local-qa-only' },
    acknowledge() { state = { ...state, reported_revision: 12, sync_status: 'APPLIED' } },
    store() { const target = JSON.parse(state.payload) as CollectionConfig; const device = target.devices[target.devices.length - 1]; readings = device.channels.map((c, i) => ({ channel_id: c.channel_id, asset_id: device.asset_id, point_id: device.point_id, binding_revision: c.binding_revision, config_revision: 12, observed_at_ms: Date.now(), value: i ? 25 : 1.23, unit: i ? '℃' : 'mg/L', quality: 'SUSPECT', calibration_state: 'UNVERIFIED' })) },
  }
}
