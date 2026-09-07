import { useState } from 'react'
import type { DemoCapability, Station, TelemetryRecord } from './types'
import './demo-capabilities.css'

const labels = { soil: '土壤', water: '水体', feed: '饲料', air: '空气', climate: '气候', sonar: '声纳', image: '图像', remote: '遥感' }
const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value)

/** Treat optional server extensions as untrusted data, never markup or remote media. */
export function parseDemoCapabilities(value: unknown): DemoCapability[] {
  if (!Array.isArray(value)) return []
  const seen = new Set<string>()
  return value.slice(0, 8).flatMap(item => {
    if (!object(item) || typeof item.category !== 'string' || !Object.hasOwn(labels, item.category) || seen.has(item.category) || item.source_type !== 'TEST_GENERATOR' || item.data_truth !== 'TEST_ONLY' || item.scenario_only !== true || !Array.isArray(item.fields)) return []
    seen.add(item.category)
    const fields: DemoCapability['fields'] = item.fields.slice(0, 32).flatMap(field => {
      if (!object(field) || typeof field.key !== 'string' || typeof field.label !== 'string' || typeof field.unit !== 'string') return []
      const protocol = typeof field.protocol_code === 'number' && Number.isSafeInteger(field.protocol_code) && field.protocol_code > 0 ? field.protocol_code : undefined
      if (protocol === undefined && !field.key.startsWith(`demo.${item.category}.`)) return []
      return [{ key: field.key, label: field.label, unit: field.unit, value: typeof field.value === 'number' && Number.isFinite(field.value) ? field.value : null, protocol_code: protocol }]
    })
    let preview: DemoCapability['preview']
    if (object(item.preview) && ['image_grid', 'remote_grid', 'sonar_points'].includes(String(item.preview.kind)) && Array.isArray(item.preview.values) && item.preview.values.length <= 256 && item.preview.values.every(n => typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= 1)) preview = { kind: item.preview.kind as NonNullable<DemoCapability['preview']>['kind'], values: item.preview.values as number[] }
    const category = item.category as DemoCapability['category']
    return [{ category, label: labels[category], observed_at: typeof item.observed_at === 'string' ? item.observed_at : '', interval_seconds: typeof item.interval_seconds === 'number' && Number.isFinite(item.interval_seconds) && item.interval_seconds > 0 ? item.interval_seconds : 0, source_type: 'TEST_GENERATOR' as const, data_truth: 'TEST_ONLY' as const, scenario_only: true as const, fields, summary: typeof item.summary === 'string' ? item.summary : '', preview }]
  })
}

export function capabilityReading(field: DemoCapability['fields'][number], capability: DemoCapability, stationCode: string, telemetry: TelemetryRecord[]) {
  if (field.protocol_code !== undefined) {
    const observation = telemetry.filter(row => row.stationCode === stationCode && row.kind === '实时' && row.metricCode === field.protocol_code).sort((a, b) => b.observedAt.localeCompare(a.observedAt))[0]
    return { value: observation?.rawValue ?? '未读取', time: observation?.observedAt ?? '', referenced: true }
  }
  return { value: field.value === null ? '未读取' : String(field.value), time: field.value === null ? '' : capability.observed_at, referenced: false }
}

function displayTime(value: string) {
  const time = new Date(value)
  return !value || Number.isNaN(time.getTime()) ? '暂无采样时间' : time.toLocaleString('zh-CN', { hour12: false })
}

function Preview({ preview }: { preview: NonNullable<DemoCapability['preview']> }) {
  const side = Math.ceil(Math.sqrt(preview.values.length)) || 1
  return <figure className="demo-capability-preview"><svg viewBox="0 0 240 180" role="img" aria-label="联调示意图，非现场影像">
    <rect width="240" height="180" fill="#123b35" />
    {preview.values.map((value, index) => preview.kind === 'sonar_points'
      ? <circle key={index} cx={12 + (index % side) / side * 216} cy={12 + Math.floor(index / side) / side * 156} r={2 + value * 5} fill="#94d6bb" opacity={0.35 + value * 0.65} />
      : <rect key={index} x={index % side * 240 / side} y={Math.floor(index / side) * 180 / side} width={240 / side - 1} height={180 / side - 1} fill={preview.kind === 'remote_grid' ? '#b8cd82' : '#6ac4ac'} opacity={0.15 + value * 0.85} />)}
  </svg><figcaption>结构化联调示意 · 非现场影像或检测结论</figcaption></figure>
}

export default function DemoCapabilities({ station, telemetry }: { station?: Station; telemetry: TelemetryRecord[] }) {
  const [category, setCategory] = useState('soil')
  const capabilities = station?.demoCapabilities ?? []
  const selected = capabilities.find(item => item.category === category) ?? capabilities[0]
  if (!station || !selected) return null
  return <section className="demo-capabilities workspace-block" aria-labelledby="demo-capabilities-title">
    <div className="section-heading"><div><h2 id="demo-capabilities-title">八类联调场景</h2><p>{station.name} · 已提供 {capabilities.length} 类场景</p></div><label>查看类别<select aria-label="联调场景类别" value={selected.category} onChange={event => setCategory(event.target.value)}>{capabilities.map(item => <option key={item.category} value={item.category}>{item.label}</option>)}</select></label></div>
    <p className="demo-capability-note">测试生成数据，仅用于联调展示；不代表真实设备、现场影像或检测结论，不参与自动控制，也不计入传感器数量。</p>
    <div className="demo-capability-content"><div><p>{selected.summary}</p><p className="demo-capability-time">扩展快照：{displayTime(selected.observed_at)}{selected.interval_seconds > 0 ? `；联调更新周期：${selected.interval_seconds / 60} 分钟` : ''}。协议指标按各自实际采样时间展示。</p><div className="demo-capability-table"><table><thead><tr><th>指标</th><th>读数</th><th>采样时间</th><th>类型</th></tr></thead><tbody>{selected.fields.map(field => { const reading = capabilityReading(field, selected, station.code, telemetry); return <tr key={field.key}><td>{field.label}</td><td>{reading.value}{reading.value === '未读取' ? '' : ` ${field.unit}`}</td><td>{displayTime(reading.time)}</td><td>{reading.referenced ? '已有协议指标' : '独立联调扩展'}</td></tr> })}</tbody></table></div></div>{selected.preview && <Preview preview={selected.preview} />}</div>
  </section>
}
