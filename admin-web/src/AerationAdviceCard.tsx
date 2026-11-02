import './aeration-advice.css'

type Segment = { start_at: string; end_at: string; count: number }
export type AerationAdvice = {
  station_id: string; mode: 'PREDICTION_REFERENCE'; control_enabled: false; profile_version: string
  state: 'BASELINE' | 'REDUCE' | 'INCREASE'; generated_at: string; valid_until: string
  horizon_end_at: string; recommended_count: number; switch_at: string; review_at: string
  profile: { name: string; unit_count: number; assumed_input_kw: number; area_mu: number; depth_m: number }
  reason: string; schedule: Segment[]; baseline_schedule: Segment[]
  baseline_kwh: number; predicted_kwh: number; saved_kwh: number; saved_percent: number
  evidence: { do_mg_l: number | null; observed_at: string | null; quality: string; calibration_state: string; trend_mg_l_h: number | null; temperature_c: number | null }
  assumptions: string[]
}

const at = (s: string) => Date.parse(s)
const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)
const clock = (s: string) => new Date(s).toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hour12: false })
const amount = (v: number) => Number(v.toFixed(1))

export function validAerationAdvice(raw: unknown, stationId: string): raw is AerationAdvice {
  if (!raw || typeof raw !== 'object') return false
  const v = raw as AerationAdvice
  if (v.station_id !== stationId || v.mode !== 'PREDICTION_REFERENCE' || v.control_enabled !== false
    || !v.profile || v.profile.unit_count !== 7 || !finite(v.profile.assumed_input_kw)
    || v.profile.assumed_input_kw <= 0 || typeof v.profile.name !== 'string'
    || !['BASELINE', 'REDUCE', 'INCREASE'].includes(v.state) || typeof v.reason !== 'string'
    || ![v.generated_at, v.valid_until, v.horizon_end_at, v.switch_at, v.review_at].every(s => typeof s === 'string' && Number.isFinite(at(s)))
    || at(v.valid_until) <= at(v.generated_at) || at(v.horizon_end_at) - at(v.generated_at) !== 86400000
    || ![v.baseline_kwh, v.predicted_kwh, v.saved_kwh, v.saved_percent].every(finite)
    || v.baseline_kwh <= 0 || v.predicted_kwh < 0 || !v.evidence
    || ![v.evidence.do_mg_l, v.evidence.temperature_c, v.evidence.trend_mg_l_h].every(x => x === null || finite(x))
    || typeof v.evidence.quality !== 'string' || typeof v.evidence.calibration_state !== 'string'
    || !Array.isArray(v.assumptions) || v.assumptions.some(s => typeof s !== 'string')) return false
  const energy = (rows: Segment[]) => rows.reduce((sum, row) => sum + row.count * v.profile.assumed_input_kw * (at(row.end_at) - at(row.start_at)) / 3600000, 0)
  for (const rows of [v.schedule, v.baseline_schedule]) {
    if (!Array.isArray(rows) || !rows.length || rows.length > 16
      || rows.some((row, i) => !row || !Number.isInteger(row.count) || row.count < 0 || row.count > 7
        || !Number.isFinite(at(row.start_at)) || !Number.isFinite(at(row.end_at)) || at(row.end_at) <= at(row.start_at)
        || (i > 0 && at(row.start_at) !== at(rows[i - 1].end_at)))
      || at(rows[0].start_at) !== at(v.generated_at) || at(rows.at(-1)!.end_at) !== at(v.horizon_end_at)) return false
  }
  return v.recommended_count === v.schedule[0].count && at(v.switch_at) === at(v.schedule[0].end_at)
    && Math.abs(energy(v.schedule) - v.predicted_kwh) < 0.01
    && Math.abs(energy(v.baseline_schedule) - v.baseline_kwh) < 0.01
    && Math.abs(v.baseline_kwh - v.predicted_kwh - v.saved_kwh) < 0.01
    && Math.abs(v.saved_percent - v.saved_kwh / v.baseline_kwh * 100) < 0.02
}

export default function AerationAdviceCard({ value, stationId, now, readError = false }: {
  value: unknown; stationId: string; now: Date; readError?: boolean
}) {
  if (!validAerationAdvice(value, stationId)) return null
  const stale = readError || now.getTime() >= at(value.valid_until) || now.getTime() < at(value.generated_at) - 30000
  const plan = stale ? value.baseline_schedule : value.schedule
  // 响应可能比上一秒的界面时钟更新；容许范围内使用预测起点，避免每次刷新短暂卸载。
  const currentTime = now.getTime() < at(value.generated_at) && now.getTime() >= at(value.generated_at) - 30000 ? at(value.generated_at) : now.getTime()
  const current = plan.find(row => at(row.start_at) <= currentTime && currentTime < at(row.end_at))
  if (!current) return null
  const index = plan.indexOf(current), next = plan[index + 1]
  const saved = stale ? 0 : value.saved_kwh
  const predicted = stale ? value.baseline_kwh : value.predicted_kwh
  const reason = stale ? '读数未更新，按原安排预测' : value.reason
  return <section className="command-panel aeration-advice" aria-label="增氧建议">
    <header><h2>增氧建议</h2><small>方案预测</small></header>
    <div className="command-panel-body">
      <div className="aeration-action" aria-live="polite">
        <h3>现在建议开{current.count}台</h3>
        <p>{!stale && value.state === 'INCREASE' ? `${clock(value.review_at)}复查，再决定开关`
          : next ? `${clock(current.end_at)}预计调至${next.count}台` : `${clock(value.review_at)}再复查`}</p>
      </div>
      <div className={'aeration-energy' + (saved < 0 ? ' aeration-energy--increase' : '')} aria-live="polite">
        <strong>未来24小时预计{saved < 0 ? '多用' : '省'}{amount(Math.abs(saved))}度</strong>
        <p>原来{amount(value.baseline_kwh)}度 → 建议方案{amount(predicted)}度</p>
        <p>{saved < 0 ? '预计增耗' : '预计节电'}{amount(stale ? 0 : Math.abs(value.saved_percent))}%</p>
      </div>
      <p className="aeration-reason">{reason}</p>
      <details><summary>查看依据与全天安排</summary>
        <p>{value.profile.name} · {value.profile.unit_count}台 · 每台按{value.profile.assumed_input_kw}千瓦计算</p>
        <p>{stale ? '上次读数' : '当前读数'}{value.evidence.do_mg_l ?? '—'}mg/L，水温{value.evidence.temperature_c ?? '—'}℃；质量{value.evidence.quality}，标定{value.evidence.calibration_state === 'VERIFIED' ? '已核验' : '待核验'}。</p>
        <p>预测生成：{clock(value.generated_at)}；每15秒刷新。预测台数不表示设备已开机。</p>
        <ol>{plan.map(row => <li key={row.start_at}>{clock(row.start_at)}–{clock(row.end_at)}：{row.count}台</li>)}</ol>
        {value.assumptions.map(line => <p key={line}>{line}</p>)}
      </details>
    </div>
  </section>
}
