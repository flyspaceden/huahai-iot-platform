// 右栏：选中塘的档案、读数和趋势、设备状态、相关预警、AI 分析、报告和检测资料；
// 选中地块时是档案（作物、面积）、土壤读数和趋势、设备状态、相关预警（土壤预警 + 所在基地的天气预警）、种植记录、
// 报告和检测资料（最上面是氮磷钾化验值卡片）、气象站实测（哪类单元出哪几块见 model.UNIT_SECTIONS）。
// 地块开了摄像头照片且有在用视角时，标题区有“摄像头”按钮，点开是大屏共用的照片面板（原生对话框，历史照片在同一窗口里看）。
// 每一块只在这个单元开放了对应种类时出现，没开放的种类不发请求。只读，没有任何填写、处理入口。
import { useEffect, useMemo, useState } from 'react'
import { isGone, type Alert, type AlertDetail, type HomeUnit, type InsurerScreenApi, type SeriesPoint, type SeriesRange } from './insurerScreen.api'
import { alertStateText, deviceTone, insurerAlertName, panelSections, unitText } from './model'
import { statusText } from './InsurerScope'
import { CATEGORY_LABELS, LAB_CATEGORIES, labCategoryOf } from '../labDocumentCategory'
import WeatherObserved from './WeatherObserved'
import SoilNutrients from './SoilNutrients'
import { insurerCameraSource } from './insurerCameraSource'
import { ScreenDetailDialog } from '../CommandScreenPanels'
import { ScreenCameraPanel } from '../screenCameras/ScreenCameraPanel'

/** 北京时间 MM-DD HH:mm。 */
export function when(value: string | null | undefined): string {
  if (!value || !Number.isFinite(Date.parse(value))) return '—'
  const parts = Object.fromEntries(new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
    .formatToParts(new Date(value)).map(part => [part.type, part.value]))
  return `${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`
}
const TYPE_TEXT: Record<string, string> = { POND: '塘口', FIELD: '地块', COOP: '鸡舍', OTHER: '其他' }
export const typeText = (type: string) => TYPE_TEXT[type] ?? '其他'
const LEVEL_TEXT: Record<string, string> = { LOW: '低', MEDIUM: '中', HIGH: '高' }
const GRADE_TEXT: Record<string, string> = { ROUGH: '粗估', FIRM: '较准' }
const RETRY = '暂时读取不到，稍后自动重试。'

/** 读一次；tick 变了重读。网络错误、5xx 时保留上一次的内容；404（拿不到）时清空这一块。enabled 为 false 时不发请求。 */
function useRead<T>(enabled: boolean, load: () => Promise<T>, deps: unknown[]) {
  const [state, setState] = useState<{ data: T | null; error: boolean }>({ data: null, error: false })
  useEffect(() => {
    if (!enabled) return
    let alive = true
    load().then(data => { if (alive) setState({ data, error: false }) }).catch(reason => { if (alive) setState(prior => ({ data: isGone(reason) ? null : prior.data, error: true })) })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, ...deps])
  return state
}

/** 简单折线。 */
export function Trend({ points, label }: { points: SeriesPoint[]; label: string }) {
  const valid = points.filter(point => Number.isFinite(point.v) && Number.isFinite(Date.parse(point.t)))
  if (valid.length < 2) return <p className="isc-muted">这段时间没有数据。</p>
  const W = 320, H = 90, values = valid.map(point => point.v), times = valid.map(point => Date.parse(point.t))
  const min = Math.min(...values), max = Math.max(...values), t0 = Math.min(...times), t1 = Math.max(...times)
  const x = (t: number) => 4 + (t - t0) / (t1 - t0 || 1) * (W - 8), y = (v: number) => H - 6 - (v - min) / (max - min || 1) * (H - 12)
  return <figure className="isc-trend">
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label}><polyline points={valid.map(point => `${x(Date.parse(point.t)).toFixed(1)},${y(point.v).toFixed(1)}`).join(' ')} /></svg>
    <figcaption className="isc-muted">{label} · 最低 {min} · 最高 {max}</figcaption>
  </figure>
}

function Readings({ api, unitId, tick, title = '读数', empty = '这口塘暂时没有读数。' }: { api: InsurerScreenApi; unitId: string; tick: number; title?: string; empty?: string }) {
  const readings = useRead(true, () => api.readings(unitId), [tick])
  const items = readings.data?.items ?? []
  const [channel, setChannel] = useState('')
  const [range, setRange] = useState<SeriesRange>('24h')
  const chosen = items.find(item => item.channel_key === channel) ?? items[0]
  const series = useRead(Boolean(chosen), () => api.series(unitId, chosen!.channel_key, range), [chosen?.channel_key, range, tick])
  return <section className="isc-panel" aria-label={title}>
    <h3>{title}</h3>
    {readings.error && <p className="isc-muted" role="status">{RETRY}</p>}
    {!readings.data ? !readings.error && <p className="isc-muted" role="status">正在读取…</p>
      : !items.length ? <p className="isc-muted">{empty}</p>
      : <>
        <div className="isc-reads">{items.map(item => <div key={item.channel_key}>
          <small>{item.metric_name}</small><b>{item.value_text}</b>{unitText(item.unit) && <small>{unitText(item.unit)}</small>}
          <small>{when(item.observed_at)}</small>
        </div>)}</div>
        <h4>趋势</h4>
        <div className="isc-choices" role="group" aria-label="选一路读数">{items.map(item => <button key={item.channel_key} type="button" aria-pressed={item.channel_key === chosen?.channel_key} onClick={() => setChannel(item.channel_key)}>{item.metric_name}</button>)}</div>
        <div className="isc-choices" role="group" aria-label="时间范围">
          <button type="button" aria-pressed={range === '24h'} onClick={() => setRange('24h')}>近 24 小时</button>
          <button type="button" aria-pressed={range === '7d'} onClick={() => setRange('7d')}>近 7 天</button>
        </div>
        {series.error && !series.data && <p className="isc-muted" role="status">{RETRY}</p>}
        {series.data && chosen && <Trend points={series.data.points} label={`${chosen.metric_name}${unitText(chosen.unit) ? `（${unitText(chosen.unit)}）` : ''} · ${range === '24h' ? '近 24 小时' : '近 7 天'}`} />}
      </>}
  </section>
}

function Devices({ api, unitId, tick, empty = '这口塘还没有收到过设备数据。' }: { api: InsurerScreenApi; unitId: string; tick: number; empty?: string }) {
  const devices = useRead(true, () => api.devices(unitId), [tick])
  const items = devices.data?.items ?? []
  return <section className="isc-panel" aria-label="设备状态">
    <h3>设备状态</h3>
    {devices.error && <p className="isc-muted" role="status">{RETRY}</p>}
    {devices.data && !items.length && <p className="isc-muted">{empty}</p>}
    <ul className="isc-list">{items.map((device, index) => <li key={index}>
      <div className="isc-row"><span>{device.name}</span><span className={deviceTone(device.status)}>{device.status_label}</span></div>
      <small className="isc-muted">最近数据 {when(device.last_data_at)}</small>
      {device.probes.map((probe, i) => <div key={i} className="isc-row isc-row--sub"><span>{probe.name} · {probe.metric_name}</span><span className={deviceTone(probe.status)}>{probe.status_label}</span></div>)}
    </li>)}</ul>
  </section>
}

/** 地块的“气象站实测”：读天气接口，只用其中的 observed（实时天气和预报这里不显示）。 */
function Weather({ api, unitId, tick }: { api: InsurerScreenApi; unitId: string; tick: number }) {
  const weather = useRead(true, () => api.weather(unitId), [tick])
  return <section className="isc-panel" aria-label="气象站实测">
    <h3>气象站实测</h3>
    {weather.error && <p className="isc-muted" role="status">{RETRY}</p>}
    {weather.data ? <WeatherObserved observed={weather.data.observed} /> : !weather.error && <p className="isc-muted" role="status">正在读取…</p>}
  </section>
}

/** “相关预警”：塘口和地块同一个中性标题（列表里同时有所在基地的天气预警，不只是这口塘 / 这块地的）；天气预警没有曲线。 */
function UnitAlerts({ api, alerts }: { api: InsurerScreenApi; alerts: Alert[] | null }) {
  const [open, setOpen] = useState('')
  const chosen = alerts?.find(alert => alert.alert_id === open)
  // 详情按预警自己的 unit_id 读（天气预警是后端挑的跳转单元）
  const detail = useRead<AlertDetail>(Boolean(chosen), () => api.alert(chosen!.unit_id, open), [open])
  const shown = detail.data?.alert_id === open ? detail.data : null
  const title = '相关预警'
  return <section className="isc-panel" aria-label={title}>
    <h3>{title}</h3>
    {alerts === null ? <p className="isc-muted" role="status">正在读取…</p> : !alerts.length ? <p className="isc-muted">当前没有预警。</p>
      : <ul className="isc-list">{alerts.map(alert => <li key={alert.alert_id}>
        <button type="button" className="isc-alert" aria-expanded={open === alert.alert_id} onClick={() => setOpen(prior => prior === alert.alert_id ? '' : alert.alert_id)}>
          <b>{insurerAlertName(alert, false)} · {alertStateText(alert)}</b>
          <small>开始 {when(alert.opened_at)}{alert.last_value !== null ? ` · 最新 ${alert.last_value}${unitText(alert.unit) ? ` ${unitText(alert.unit)}` : ''}` : ''}</small>
        </button>
        {open === alert.alert_id && (shown
          ? <div className="isc-alert-detail">
            <small className="isc-muted">{shown.peak_value !== null ? `最严重 ${shown.peak_value}${unitText(shown.unit) ? ` ${unitText(shown.unit)}` : ''}` : ''}{shown.duration_minutes !== null ? ` · 已持续 ${shown.duration_minutes} 分钟` : ''}</small>
            {shown.series && <Trend points={shown.series} label={`${shown.metric_name} · 预警前后`} />}
          </div>
          : <p className="isc-muted" role="status">{detail.error ? RETRY : '正在读取…'}</p>)}
      </li>)}</ul>}
  </section>
}

/** 地块的种植记录（只读）：类型、时间、记录人、说明、施肥打药用了什么和用量、几张照片（照片在“现场照片”那一类里看）。 */
function PlantingRecords({ api, unitId, tick }: { api: InsurerScreenApi; unitId: string; tick: number }) {
  const records = useRead(true, () => api.records(unitId), [tick])
  const planting = records.data?.planting ?? null
  const items = planting?.items ?? []
  return <section className="isc-panel" aria-label="种植记录">
    <h3>种植记录</h3>
    {records.error && <p className="isc-muted" role="status">{RETRY}</p>}
    {!records.data ? !records.error && <p className="isc-muted" role="status">正在读取…</p>
      : !items.length ? <p className="isc-muted">这块地还没有种植记录。</p>
      : <ul className="isc-list">{items.map(item => {
        const material = [item.material_name, item.material_amount].filter(Boolean).join(' ')
        return <li key={item.record_id}>
          <div className="isc-row"><b>{item.type_label}</b><small className="isc-muted">{when(item.occurred_at)}{item.recorder_name ? ` · ${item.recorder_name}` : ''}</small></div>
          {material && <small className="isc-muted">用料 {material}</small>}
          {item.note && <p>{item.note}</p>}
          {item.photo_count > 0 && <small className="isc-muted">附 {item.photo_count} 张照片</small>}
        </li>
      })}</ul>}
    {planting?.next_cursor && <small className="isc-muted">只显示最近的 20 条。</small>}
  </section>
}

function AiAnalysis({ api, unitId, tick }: { api: InsurerScreenApi; unitId: string; tick: number }) {
  const ai = useRead(true, () => api.ai(unitId), [tick])
  const analysis = ai.data?.analysis ?? null, advice = ai.data?.advice ?? []
  return <section className="isc-panel" aria-label="AI 分析">
    <h3>AI 分析</h3>
    {ai.error && <p className="isc-muted" role="status">{RETRY}</p>}
    {ai.data && !analysis && !advice.length && <p className="isc-muted">暂无分析：数据恢复后自动更新。</p>}
    {analysis && <div className="isc-ai">
      <div className="isc-row"><span>{analysis.level ? `风险：${LEVEL_TEXT[analysis.level] ?? analysis.level}` : '暂无结论'}</span><small className="isc-muted">{when(analysis.analyzed_at)} 分析</small></div>
      {analysis.conclusion && <p><b>结论</b> {analysis.conclusion}</p>}
      {analysis.advice && <p><b>建议</b> {analysis.advice}</p>}
      {analysis.items.length > 0 && <ul className="isc-list">{analysis.items.map((item, index) => {
        const value = item.value_text ?? (item.low_text !== undefined && item.high_text !== undefined ? `${item.low_text}–${item.high_text}` : '—')
        return <li key={item.key ?? index} className="isc-row"><span>{item.label ?? '—'}</span><span>{value}{item.unit ? ` ${item.unit}` : ''}{item.grade ? ` · ${GRADE_TEXT[item.grade] ?? item.grade}` : ''}</span></li>
      })}</ul>}
      {analysis.limitation && <small className="isc-muted">{analysis.limitation}</small>}
    </div>}
    {advice.length > 0 && <ul className="isc-list">{advice.map((item, index) => <li key={index}><b>{item.title}</b><p>{item.content}</p><small className="isc-muted">{when(item.generated_at)}</small></li>)}</ul>}
    <small className="isc-muted isc-ai__note">AI 输出仅作参考</small>
  </section>
}

/** field 为真（地块）时，这一节先放氮磷钾化验值卡片，下面是资料列表；塘口不读化验值、样子不变。 */
function Documents({ api, unitId, tick, field = false }: { api: InsurerScreenApi; unitId: string; tick: number; field?: boolean }) {
  const documents = useRead(true, () => api.documents(unitId), [tick])
  const nutrients = useRead(field, () => api.soilNutrients(unitId), [tick])
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const rows = [
    ...(documents.data?.reports ?? []).map(item => ({ key: 'r:' + item.report_id, title: item.title, sub: `${item.date_from} 至 ${item.date_to}`, updated: item.updated_at, asset: item.asset_id })),
    // 资料每条标分类名（与养殖公司资料分类同一套文字），按 资质证照 → 检测报告 → 其他资料 排，同类保持后端顺序；没有分类的旧资料算检测报告。
    ...(documents.data?.lab_documents ?? []).map((item, index) => ({ item, index, category: labCategoryOf(item) }))
      .sort((a, b) => LAB_CATEGORIES.indexOf(a.category) - LAB_CATEGORIES.indexOf(b.category) || a.index - b.index)
      .map(({ item, category }) => ({ key: 'd:' + item.document_id, title: item.title, sub: CATEGORY_LABELS[category], updated: item.updated_at, asset: item.asset_id })),
  ]
  async function view(key: string, asset: string) {
    if (busy) return
    setBusy(key); setError('')
    try { await api.openDocument(unitId, asset) }
    catch { setError('文件暂时打不开，请稍后再试。') }
    finally { setBusy('') }
  }
  return <section className="isc-panel" aria-label="报告和检测资料">
    <h3>报告和检测资料</h3>
    {documents.error && <p className="isc-muted" role="status">{RETRY}</p>}
    {error && <p className="isc-muted" role="alert">{error}</p>}
    {field && <SoilNutrients data={nutrients.data} error={nutrients.error} busy={busy === 'nutrients'} onOpen={asset => void view('nutrients', asset)} />}
    {documents.data && !rows.length && <p className="isc-muted">暂时没有报告和检测资料。</p>}
    <ul className="isc-list">{rows.map(row => <li key={row.key} className="isc-row">
      <span><b>{row.title}</b><small className="isc-muted"> {row.sub} · {when(row.updated)}</small></span>
      <button type="button" className="isc-link" disabled={Boolean(busy)} onClick={() => void view(row.key, row.asset)}>{busy === row.key ? '正在打开…' : '查看'}</button>
    </li>)}</ul>
  </section>
}

export default function InsurerPondPanel({ api, unit, tick, alerts }: { api: InsurerScreenApi; unit: HomeUnit; tick: number; alerts: Alert[] | null }) {
  const sections = panelSections(unit)
  const profile = useRead(true, () => api.profile(unit.unit_id), [tick])
  const p = profile.data
  const field = unit.unit_type === 'FIELD'
  const area = p && p.area_value !== null ? `${p.area_value} ${p.area_unit ?? ''}`.trim() : ''
  // 地块：作物、面积（作物取 crop，没有时退回 species）；塘口照旧：品种、面积
  const crop = p ? p.crop?.name ?? p.species[0] ?? '' : ''
  // 摄像头：地块、开了 CAMERA、且有在用视角才出按钮；没有按钮时不算一块（“只开放了档案”照旧）
  const camera = field && sections.includes('CAMERA') && unit.has_cameras === true
  const shown = sections.filter(code => code !== 'CAMERA' || camera)
  const [cameraOpen, setCameraOpen] = useState(false)
  const cameraSource = useMemo(() => insurerCameraSource(api), [api])
  // 刷新后不能再看（收回授权、视角都停用）时关窗；之后恢复也不自己弹出来
  useEffect(() => { if (!camera) setCameraOpen(false) }, [camera])
  return <div className="isc-col">
    <section className="isc-panel" aria-label={unit.name}>
      <div className="isc-row"><h2>{unit.name}</h2>{camera && <button type="button" className="isc-btn" onClick={() => setCameraOpen(true)}>摄像头</button>}</div>
      <div className="isc-row"><span className="isc-muted">{typeText(unit.unit_type)}{unit.code ? ` · ${unit.code}` : ''}</span><span className={unit.status === 'ALERTING' ? 'st-bad' : unit.status === 'OFFLINE' ? 'st-off' : 'st-ok'}>{statusText(unit)}</span></div>
      {p && !field && <small className="isc-muted">{[p.species.length ? p.species.join('、') : '', area].filter(Boolean).join(' · ')}</small>}
      {p && field && <small className="isc-muted">{[crop ? `作物 ${crop}` : '作物未填写', area].filter(Boolean).join(' · ')}</small>}
      <small className="isc-muted">授权到 {unit.valid_until}</small>
      {unit.unit_type !== 'POND' && !field && <small className="isc-muted">{typeText(unit.unit_type)}暂时只有档案。</small>}
      {unit.unit_type === 'POND' && shown.length === 1 && <small className="isc-muted">这口塘只开放了档案。</small>}
      {field && shown.length === 1 && <small className="isc-muted">这个地块只开放了档案。</small>}
    </section>
    {camera && cameraOpen && <ScreenDetailDialog key={unit.unit_id} title="摄像头" contextLabel={'当前地块：' + unit.name} onClose={() => setCameraOpen(false)}>
      <ScreenCameraPanel source={cameraSource} units={[{ unit_id: unit.unit_id, name: unit.name }]} initialUnitId={unit.unit_id} />
    </ScreenDetailDialog>}
    {sections.includes('READINGS') && (field
      ? <Readings api={api} unitId={unit.unit_id} tick={tick} title="土壤读数" empty="这个地块还没有读数。" />
      : <Readings api={api} unitId={unit.unit_id} tick={tick} />)}
    {sections.includes('DEVICES') && (field
      ? <Devices api={api} unitId={unit.unit_id} tick={tick} empty="这个地块还没有收到过设备数据。" />
      : <Devices api={api} unitId={unit.unit_id} tick={tick} />)}
    {sections.includes('ALERTS') && <UnitAlerts api={api} alerts={alerts} />}
    {sections.includes('RECORDS') && field && <PlantingRecords api={api} unitId={unit.unit_id} tick={tick} />}
    {sections.includes('AI') && <AiAnalysis api={api} unitId={unit.unit_id} tick={tick} />}
    {sections.includes('DOCUMENTS') && <Documents api={api} unitId={unit.unit_id} tick={tick} field={field} />}
    {sections.includes('WEATHER') && <Weather api={api} unitId={unit.unit_id} tick={tick} />}
  </div>
}
