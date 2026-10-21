import type { Draft } from '../SensorTemplateWorkspace'
import type { ProtocolMetric } from '../types'
export const temperatureReview = '温度来源须现场核对：手动补偿时温度可能是设定值；确认自动补偿与实测来源后才接入为水温。'
export const phec5Metrics: ProtocolMetric[] = [
  ['41202', '水体pH', '—'], ['41204', '水体电导率', 'μS/cm'], ['41201', '水温', '℃'], ['41210', '水体盐度', 'ppm'], ['41211', '总溶解固体（TDS）', 'ppm'],
].map(([code, name, unit]) => ({ code, name, unit, version: 'v2.1+water', status: '生效', source: 'TEST_GENERATOR' }))
export function phec5Draft(): Draft {
  const issue = '水体电导率实物量程待确认；请选择铭牌或厂家确认的量程，不能按说明书示例猜测。'
  return { draft_id: 'phec5', template_id: 'phec5', revision: 1, status: 'DRAFT', organization_id: 'test-org', manufacturer: '山东仁科测控技术有限公司', model_name: 'RS-PHEC5-N01-3（本地候选验证）', description: '', source_ref: 'manual:page9', evidence: [{ evidence_id: 'source', kind: 'PDF', source_ref: 'manual:page9', sha256: 'a'.repeat(64), locator: '说明书第9页', excerpt: '本地界面验证；不是现场实物证据' }], sample_frames: [], unresolved_issues: [issue, temperatureReview],
    candidate: { template_id: 'phec5', version: 1, source_ref: 'manual:page9', blocks: [{ block_id: 'read-1', function: 3, start: 0, count: 5 }],
      outputs: phec5Metrics.map((metric, i) => ({ channel_key: `water_${metric.code}_3_${i}`, metric_code: Number(metric.code), unit: metric.unit, block_id: 'read-1', register_offset: i, data_type: i === 2 ? 's16' : 'u16', byte_order: 'AB', scale: [.01, 0, .1, 1, 1][i], offset: 0, reject_negative: false })),
      ...{ range_options: [{ channel_key: 'water_41204_3_1', label: '水体电导率实物量程', page: 9, issue, options: [{ value: '1-2000', label: '1–2000 μS/cm', scale: .1 }, { value: '10-20000', label: '10–20000 μS/cm', scale: 1 }] }] },
    } }
}
