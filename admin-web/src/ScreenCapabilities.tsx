import { channelIdentity } from './channelIdentity'
import { probeReferenceName } from './probeReference'
import { useRef, useState } from 'react'
import { remoteDate, remoteNumber, RemoteRefreshStatus, RemoteJobStatus, type RemoteJob, type RemoteSummary } from './RemoteSensing'

type Observation = Record<string, unknown>
type Metric = { code: number; name: string; unit: string }

const categories = [
  { key: 'soil', glyph: '土', name: '土壤', examples: '温度 · 湿度 · EC · pH · 氮 · 磷 · 钾', matches: (code: number) => code >= 41300 && code < 41400 },
  { key: 'water', glyph: '水', name: '水体', examples: '水温 · pH · EC · 盐度 · TDS · 溶氧等', matches: (code: number) => code >= 41200 && code < 41300 },
  { key: 'feed', glyph: '料', name: '饲料', examples: '料位 · 重量 · 水分', matches: (code: number) => code === 42410 || code === 42411 },
  { key: 'air', glyph: '气', name: '空气', examples: '温湿度 · CO₂ · 氨气', matches: (code: number) => [41101, 41102, 41107, 41108].includes(code) },
  { key: 'climate', glyph: '候', name: '气象', examples: '风速 · 风向 · 雨量 · 气压', matches: (code: number) => [41103, 41104, 41105, 41111, 41112, 41115, 41116, 41117, 41118, 41119, 41120].includes(code) },
  { key: 'sonar', glyph: '声', name: '声纳', examples: '密度 · 数量 · 游速', matches: (_code: number) => false },
  { key: 'image', glyph: '像', name: '图像', examples: '长势 · 行为 · 病斑', matches: (_code: number) => false },
  { key: 'remote', glyph: '遥', name: '遥感', examples: '覆盖 · 长势 · 热异常', matches: (_code: number) => false },
  { key: 'ammonia', glyph: '氨', name: '氨氮', examples: '总氨氮 · mg/L', matches: (code: number) => code === 41207 },
  { key: 'nitrite', glyph: '亚', name: '亚硝酸盐', examples: '亚硝态氮 · mg/L', matches: (code: number) => code === 41208 },
] as const
/** 明细默认列最近 4 条；土壤探头有七项、气象站这一类有五项以上，全列出来。 */
const detailLimit = (key: string) => key === 'soil' || key === 'climate' ? 7 : 4
/** 有数据但不能给看：写清楚原因，不说成没有数据。 */
const BLOCKED: Record<string, [string, string]> = { FORBIDDEN: ['当前无权查看', '当前无权查看这类数据。'], NOT_PUBLISHED: ['未加入大屏', '这类数据尚未加入大屏配置。'], UNAVAILABLE: ['读取暂不可用', '观测暂不可用，请稍后重试。'] }

const usable = (item: Observation) => item.invalidated !== true && (item.value ?? item.value_text) != null && (item.value ?? item.value_text) !== '' && !['BAD', 'MISSING'].includes(String(item.quality ?? item.quality_status))
const ageMinutes = (item: Observation) => {
  const time = Date.parse(String(item.observed_at ?? ''))
  return Number.isFinite(time) && Date.now() >= time ? Math.floor((Date.now() - time) / 60000) : null
}
const timeText = (item: Observation) => {
  const time = Date.parse(String(item.observed_at ?? ''))
  return Number.isFinite(time) ? new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(time)) : '时间待核验'
}
const qualityText = (item: Observation) => {
  const quality = String(item.quality ?? item.quality_status)
  if (quality === 'SUSPECT') return ''
  if (item.incomplete === true) return '数据有中断，实际可能更多'
  return ({ GOOD: '质量标记良好', BAD: '质量异常', MISSING: '观测缺失' } as Record<string, string>)[quality] ?? '质量待核验'
}
const sourceText = (item: Observation) => ({ DEVICE: '现场设备', TEST_GENERATOR: '测试生成', MANUAL: '人工录入', LAB: '实验室', AI_DERIVED: 'AI 分析' } as Record<string, string>)[String(item.source_type)] ?? '来源待核验'
function coverageText(readings: Observation[], emptyStatus: string) {
  if (!readings.length) return emptyStatus
  if (readings.every(item => item.source_type === 'TEST_GENERATOR')) return '仅测试观测'
  const recent = readings.filter(item => (ageMinutes(item) ?? Infinity) < 60).length
  const earlier = readings.filter(item => (ageMinutes(item) ?? -1) >= 60).length
  const unknown = readings.length - recent - earlier
  return `${recent} 近 1 小时 · ${earlier} 较早${unknown ? ` · ${unknown} 时间待核验` : ''}`
}

export default function ScreenCapabilities({ observations, metrics = [], status, weatherStatus, unavailableReason, compact = false, remote, onOpenRemote, loading = false, refreshError = false, remoteStatus = 'ready', remoteJob, remoteField = false }: { compact?: boolean; observations: Observation[]; metrics?: Metric[]; status?: string; weatherStatus?: string; unavailableReason?: string; remote?: RemoteSummary; onOpenRemote?: () => void; loading?: boolean; refreshError?: boolean; remoteStatus?: 'loading' | 'ready' | 'error'; remoteJob?:RemoteJob; /** 看的是种植地块：遥感只写影像，不写水面 */ remoteField?: boolean }) {
  observations = loading ? [] : observations
  remote = loading ? undefined : remote
  remoteJob = loading ? undefined : remoteJob
  const categoryReadings = categories.map(category => ({ ...category, readings: observations.filter(item => category.matches(Number(item.metric_code)) && usable(item)).sort((a, b) => Date.parse(String(b.observed_at ?? '')) - Date.parse(String(a.observed_at ?? ''))) }))
  const availableCount = categoryReadings.filter(category => category.readings.length > 0).length + (remote ? 1 : 0)
  const [manualKey, setManualKey] = useState('soil')
  const [userSelected, setUserSelected] = useState(false)
  const detail = useRef<HTMLDetailsElement>(null)
  const selectedKey = userSelected ? manualKey : categoryReadings.find(category => category.readings.length)?.key ?? 'soil'
  const selected = categoryReadings.find(category => category.key === selectedKey) ?? categoryReadings[0]
  const dataUnavailable = status === 'UNAVAILABLE' || status === 'PARTIAL_UNAVAILABLE' || status === 'DISABLED' || Boolean(unavailableReason)
  const unselected = unavailableReason?.match(/^请选择(.+)查看数据$/)?.[1]
  const emptyStatus = loading ? '读取中' : unselected ? `请先选择${unselected}` : unavailableReason?.includes('尚未发布') ? '大屏未发布' : unavailableReason?.includes('正在读取') ? '读取中' : status === 'DISABLED' ? '观测未启用' : dataUnavailable ? '读取暂不可用' : '暂无观测'
  // 地块的空气、气象来自基地气象站，可能单独不可看；声纳、图像、遥感不来自探头读数，不套用读数的状态
  const blocked = (key: string) => loading || unavailableReason || ['sonar', 'image', 'remote'].includes(key) ? undefined : BLOCKED[(weatherStatus && (key === 'air' || key === 'climate') ? weatherStatus : status) ?? '']
  const counted = !unavailableReason && !(status && status in BLOCKED)
  return <div className="screen-capabilities">
    <p className="screen-capabilities-intro">{loading ? '正在核验本站感知状态，读取完成后按实际数据点亮。' : <>十类感知方向{counted || availableCount > 0 ? <> · 当前 <strong>{availableCount}</strong> 类有可展示数据</> : ''}。类别只说明当前数据覆盖，不代表对应设备已安装或通过标定。</>}</p>
    {refreshError && <p role="status" className="screen-capabilities-intro">状态复核暂不可用，保留本基地上次确认的感知状态。</p>}
    <div className="screen-capability-grid" role="group" aria-label="十类感知能力" aria-busy={loading}>
      {categoryReadings.map(category => <button key={category.key} type="button" className="screen-capability-card" data-active={category.readings.length > 0 || category.key === 'remote' && Boolean(remote)} aria-pressed={selected.key === category.key} onClick={() => { setManualKey(category.key); setUserSelected(true); if (category.key === 'remote') onOpenRemote?.(); else if (detail.current) detail.current.open = true }}>
        <span className="screen-capability-glyph" aria-hidden="true">{category.glyph}</span><span><strong>{category.name}</strong><small>{category.key === 'remote' ? remoteField ? '卫星影像' : '塘面分布 · 水面 · 状态' : category.examples}</small><em>{category.key === 'remote' && remote ? `真实影像 ${remoteDate(remote.observed_at)}` : category.key === 'remote' && remoteJob ? remoteJob.status==='WAITING_OWNERSHIP'?'归属待确认':remoteJob.status==='QUEUED'?'已排队获取':'等待合格影像' : category.key === 'remote' && !loading && remoteStatus !== 'ready' ? remoteStatus === 'loading' ? '读取中' : '读取暂不可用' : coverageText(category.readings, blocked(category.key)?.[0] ?? emptyStatus)}</em></span>
      </button>)}
    </div>
    <details ref={detail} className="screen-capability-detail" open={compact ? undefined : true}><summary hidden={!compact}>查看{selected.name}观测明细</summary><h3>{selected.name}感知</h3>{selected.key === 'remote' && remote ? remoteField ? <p>影像 {remoteDate(remote.observed_at)}</p> : <p>影像 {remoteDate(remote.observed_at)} · {remote.candidate_count} 处候选水面 · {remoteNumber(remote.water_area_mu)} 亩。候选待核验，详细结论见遥感弹窗。</p> : selected.readings.length ? <ul>{selected.readings.slice(0, detailLimit(selected.key)).map((item, index) => {
      const metric = metrics.find(metric => metric.code === Number(item.metric_code))
      const age = ageMinutes(item)
      const key = String(item.channel_id ?? item.sensor_id ?? item.metric_code ?? index) + ':' + index
      const ageLabel=age==null?'':age<60?age+' 分钟前':Math.floor(age/60)+' 小时前'
      const detail=[channelIdentity(item,observations),timeText(item)+'（北京）',ageLabel,qualityText(item),sourceText(item)].filter(Boolean).join(' · ')
      return <li key={key}><div><strong>{probeReferenceName(item.metric_code, item.source_type) ?? metric?.name ?? String(item.metric_name ?? item.metric_code ?? '未命名指标')}</strong><span>{String(item.value ?? item.value_text)} {String(item.unit ?? metric?.unit ?? '')}</span></div><small>{detail}</small></li>
    })}</ul> : <p>{unavailableReason ?? (status === 'DISABLED' ? '本基地未启用实时指标栏目。' : blocked(selected.key)?.[1] ?? (dataUnavailable ? '观测暂不可用，请稍后重试。' : '当前没有可展示的观测，不使用演示值补齐。'))}</p>}{selected.readings.length>detailLimit(selected.key)&&<small className="screen-capability-more">仅列出最近 {detailLimit(selected.key)} 条。</small>}</details>
    {!remote && remoteJob && <div className="rs-capability-summary rs-capability-pending"><RemoteJobStatus job={remoteJob} field={remoteField}/><button type="button" onClick={onOpenRemote}>查看遥感任务</button></div>}
    {remote && <div className="rs-capability-summary"><span className="rs-live-dot" aria-hidden="true" /><strong>真实遥感已接入</strong>{!remoteField && <p>{remote.candidate_count} 处候选 · {remoteNumber(remote.water_area_mu)} 亩可见水面</p>}<small>影像 {remoteDate(remote.observed_at)}{remoteField ? '' : ' · 候选待核验'}</small><RemoteRefreshStatus summary={remote}/><button type="button" onClick={onOpenRemote}>{remoteField ? '查看影像' : '查看影像与结论'}</button></div>}
  </div>
}
