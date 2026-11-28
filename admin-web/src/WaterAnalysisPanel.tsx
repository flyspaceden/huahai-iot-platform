import './water-analysis.css'

// AI 水质分析（结果结构 v1）：显示一律用后端给的 *_text，前端不取整
export type WaterAnalysisItem = {
  key: 'tan' | 'no2' | 'nh3' | 'tan_limit'; label: string; unit: string; grade: 'ROUGH' | 'FIRM'
  value?: number; value_text?: string; low?: number; low_text?: string; high?: number; high_text?: string; extra_text?: string
}
export type WaterAnalysis = {
  status: 'OK' | 'NO_DATA'
  reason: null | 'INPUT_STALE' | 'NOT_ENOUGH_HISTORY' | 'INPUT_INVALID' | 'STALE_RESULT'
  analyzed_at: string
  method_version: 1
  level: 'LOW' | 'MEDIUM' | 'HIGH' | null
  fraction_text: string | null
  items: WaterAnalysisItem[]
  conclusion: string | null
  advice: string | null
  inputs: { label: string; value_text: string; observed_at: string | null }[]
  fraction_hours: [number, number][]
  limitation: string
}

type Row = Record<string, unknown>
const row = (value: unknown): value is Row => !!value && typeof value === 'object' && !Array.isArray(value)
const instant = (value: unknown) => typeof value === 'string' && Number.isFinite(Date.parse(value))
const textOrNull = (value: unknown) => value === null || typeof value === 'string'
const optional = (value: unknown, kind: 'number' | 'string') => value === undefined || typeof value === kind && (kind === 'string' || Number.isFinite(value))
const KEYS = ['tan', 'no2', 'nh3', 'tan_limit']

function validItem(item: unknown): boolean {
  return row(item) && KEYS.includes(String(item.key)) && typeof item.label === 'string' && typeof item.unit === 'string' && ['ROUGH', 'FIRM'].includes(String(item.grade))
    && ['value', 'low', 'high'].every(key => optional(item[key], 'number'))
    && ['value_text', 'low_text', 'high_text', 'extra_text'].every(key => optional(item[key], 'string'))
}

/** 结构不对一律当作没有分析 */
export function validWaterAnalysis(raw: unknown): raw is WaterAnalysis {
  if (!row(raw)) return false
  const ok = raw.status === 'OK'
  if (!ok && raw.status !== 'NO_DATA') return false
  if (![null, 'INPUT_STALE', 'NOT_ENOUGH_HISTORY', 'INPUT_INVALID', 'STALE_RESULT'].includes(raw.reason as string | null)) return false
  if (!instant(raw.analyzed_at) || raw.method_version !== 1 || typeof raw.limitation !== 'string') return false
  if (ok ? !['LOW', 'MEDIUM', 'HIGH'].includes(String(raw.level)) : raw.level !== null) return false
  if (![raw.fraction_text, raw.conclusion, raw.advice].every(textOrNull)) return false
  if (!Array.isArray(raw.items) || !raw.items.length || raw.items.length > KEYS.length || !raw.items.every(validItem)) return false
  if (!Array.isArray(raw.inputs) || !raw.inputs.every(input => row(input) && typeof input.label === 'string' && typeof input.value_text === 'string' && (input.observed_at === null || instant(input.observed_at)))) return false
  if (!Array.isArray(raw.fraction_hours) || raw.fraction_hours.length > 24 || !raw.fraction_hours.every(pair => Array.isArray(pair) && pair.length === 2 && pair.every(Number.isFinite))) return false
  return true
}

const LEVEL_TEXT = { LOW: '低', MEDIUM: '中', HIGH: '高' } as const
const GRADE_TEXT = { ROUGH: '粗估', FIRM: '较准' } as const
const METHOD = [
  '夜里溶氧掉得快慢，反映塘里每天新产生多少氨氮；白天溶氧涨多少，反映藻类吃掉多少。',
  '有毒氨占比和警戒线由 pH、水温直接算出，按《渔业水质标准》非离子氨 0.02 mg/L 换算。',
  '盐度能减轻亚硝酸盐毒性。',
]
const NO_DATA_TEXT = '暂无分析：数据恢复后自动更新。'

// 大屏统一按北京时间显示
const beijing = (ms: number) => {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(ms)).map(part => [part.type, part.value]))
  return { day: parts.month + '-' + parts.day, time: parts.hour + ':' + parts.minute, hour: parts.hour }
}
function analyzedLabel(at: string, now = Date.now()) {
  const value = beijing(Date.parse(at))
  return (value.day === beijing(now).day && Math.abs(now - Date.parse(at)) < 86_400_000 ? value.time : value.day + ' ' + value.time) + ' 分析'
}
// 窄屏用短名：去掉末尾括注，如“有毒氨（非离子氨）”→“有毒氨”
const shortLabel = (label: string) => label.replace(/（[^）]*）$/, '')
const range = (item: WaterAnalysisItem) => item.low_text !== undefined && item.high_text !== undefined ? item.low_text + '–' + item.high_text : null

export function WaterAnalysisPanel({ value, onDetails }: { value: unknown; onDetails: () => void }) {
  if (!validWaterAnalysis(value)) return null
  const ok = value.status === 'OK'
  return <section className="command-panel water-analysis" aria-label="AI 水质分析" data-level={value.level ?? 'none'}>
    <header>
      <h2>AI 水质分析</h2>
      <span className="water-analysis-tag">AI 分析</span>
      {ok && value.level && <span className="water-analysis-level">风险：{LEVEL_TEXT[value.level]}</span>}
      <time dateTime={value.analyzed_at}>{analyzedLabel(value.analyzed_at)}</time>
      <button type="button" onClick={onDetails}>查看依据</button>
    </header>
    <div className="water-analysis-values">
      {value.items.map(item => {
        const span = range(item)
        return <div key={item.key}>
          <span title={item.label}><span className={shortLabel(item.label) !== item.label ? 'water-analysis-label has-short' : 'water-analysis-label'}>{item.label}</span>{shortLabel(item.label) !== item.label && <span className="water-analysis-label-short" aria-hidden="true">{shortLabel(item.label)}</span>}</span>
          <strong>{ok && item.value_text !== undefined ? <>{item.value_text}<small>{item.unit}</small></> : '—'}</strong>
          <small>{!ok ? '暂无分析' : item.extra_text ?? (span ? '范围 ' + span : ' ')}</small>
        </div>
      })}
    </div>
    <p className="water-analysis-conclusion">{ok ? <>{value.conclusion}{value.advice && <b>{value.advice}</b>}</> : NO_DATA_TEXT}</p>
  </section>
}

export function WaterAnalysisDetail({ value }: { value: WaterAnalysis }) {
  const ok = value.status === 'OK'
  const hours = value.fraction_hours
  const peak = Math.max(0, ...hours.map(([, pct]) => pct))
  return <div className="water-analysis-detail">
    <p className="water-analysis-detail-meta"><span className="water-analysis-tag">AI 分析</span>{ok && value.level && <span className="water-analysis-level" data-level={value.level}>风险：{LEVEL_TEXT[value.level]}</span>}<time dateTime={value.analyzed_at}>{analyzedLabel(value.analyzed_at)}</time></p>
    {ok ? value.conclusion && <p>{value.conclusion}{value.advice && <b>{value.advice}</b>}</p> : <p>{NO_DATA_TEXT}</p>}
    <section aria-label="分析结果">
      <h3>分析结果</h3>
      <table className="water-analysis-table">
        <thead><tr><th scope="col">项目</th><th scope="col">数值</th><th scope="col">范围</th><th scope="col">可靠程度</th></tr></thead>
        <tbody>
          {value.items.map(item => <tr key={item.key}><th scope="row">{item.label}</th><td>{ok && item.value_text !== undefined ? item.value_text + ' ' + item.unit : '—'}</td><td>{ok ? range(item) ?? '—' : '—'}</td><td>{GRADE_TEXT[item.grade]}</td></tr>)}
          <tr><th scope="row">有毒氨占比</th><td>{ok && value.fraction_text ? value.fraction_text : '—'}</td><td>—</td><td>较准</td></tr>
        </tbody>
      </table>
    </section>
    <section aria-label="今天有毒氨占比">
      <h3>今天有毒氨占比</h3>
      {hours.length ? <>
        <div className="water-analysis-bars" role="img" aria-label={`今天各小时有毒氨占比柱状图，共 ${hours.length} 个小时，最高 ${peak}%`}>
          {hours.map(([at, pct]) => <div key={at} title={beijing(at).time + ' ' + pct + '%'}><i style={{ height: (peak > 0 ? pct / peak * 100 : 0) + '%' }}/><small>{beijing(at).hour}</small></div>)}
        </div>
        <p className="water-analysis-note">北京时间今天各小时，按当时 pH、水温算出；pH 越高、水温越高，有毒氨占比越大。最高 {peak}%。</p>
      </> : <p className="water-analysis-note">今天暂无可用的 pH、水温小时数据。</p>}
    </section>
    <section aria-label="用到的读数">
      <h3>用到的读数</h3>
      {value.inputs.length ? <ul className="water-analysis-inputs">{value.inputs.map(input => <li key={input.label}><span>{input.label}</span><strong>{input.value_text}</strong>{input.observed_at && <time dateTime={input.observed_at}>{beijing(Date.parse(input.observed_at)).time}</time>}</li>)}</ul> : <p className="water-analysis-note">暂无</p>}
    </section>
    <section aria-label="怎么算的">
      <h3>怎么算的</h3>
      <ol className="water-analysis-method">{METHOD.map(line => <li key={line}>{line}</li>)}</ol>
    </section>
    <p className="water-analysis-limitation">{value.limitation}</p>
  </div>
}
