import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { busCountFrom, busName } from './busName'
import { useReadingClock, buildReadings, type PlatformChannel, type PlatformMetric } from './PlatformTelemetry'
import type { CommandSnapshot } from './CommandScreen'
import type { WaterSnapshot } from './WaterMonitor'
import type { PondAlertHealth } from './pondAlertTypes'

export function ScreenDetailDialog({ title, children, onClose, knowledge = false, open = true, contextLabel = '当前基地' }: { contextLabel?: string; title: string; children: ReactNode; onClose: () => void; knowledge?: boolean; open?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    if (!open) return
    const dialog = ref.current!, opener = document.activeElement
    if (dialog.showModal) dialog.showModal()
    else dialog.setAttribute('open', '')
    return () => { if (dialog.close) dialog.close(); else dialog.removeAttribute('open'); if (opener instanceof HTMLElement && opener.isConnected) opener.focus({ preventScroll: true }) }
  }, [open])
  return <dialog ref={ref} className={'command-detail-dialog' + (knowledge ? ' kb-dialog' : '')} aria-label={title}
    onCancel={event => { event.preventDefault(); onClose() }} onClick={event => { if (event.target === event.currentTarget) onClose() }}>
    <header><div><small>{contextLabel}</small><h2>{title}</h2></div><button type="button" onClick={onClose} aria-label="关闭详情，返回大屏">返回大屏 ×</button></header>
    <div className="command-detail-content" tabIndex={0} role="region" aria-label={title + '内容'}>{children}</div>
  </dialog>
}

type ReadingEntry = ReturnType<typeof buildReadings>[number]
const qualityLabels: Record<string, string> = { GOOD: '样本质量良好', SUSPECT: '测量待核验', BAD: '质量异常', MISSING: '观测缺失' }
/**
 * 主屏紧凑读数卡的状态：只给一个状态点 + 多久前。采样精确时间、样本质量、位置与探头放到“全部指标与趋势”详情。
 * 时间未知或超前、作废、质量异常都不显示为绿色，避免把过期或可疑读数显示成实时正常。
 */
export function sensorReadingStatus(entry: Pick<ReadingEntry, 'row' | 'timing'>, now: number): { tone: 'good' | 'warn' | 'bad' | 'info'; label: string; age: string } {
  const { row, timing } = entry
  if (row.invalidated === true) return { tone: 'bad', label: '观测已作废', age: '' }
  const quality = String(row.quality ?? row.quality_status)
  const label = row.source_type === 'TEST_GENERATOR' ? '演示数据' : qualityLabels[quality] ?? '质量待核验'
  const tone = timing.uncertainTime ? 'warn' : row.source_type === 'TEST_GENERATOR' ? 'info' : quality === 'GOOD' ? 'good' : quality === 'BAD' || quality === 'MISSING' ? 'bad' : 'warn'
  if (timing.sample === '采样时间待核验') return { tone, label, age: '时间待核验' }
  if (timing.uncertainTime) return { tone, label, age: '时间超前' }
  const seconds = Math.max(0, Math.floor((now - Date.parse(timing.raw)) / 1000))
  const age = seconds < 60 ? '刚刚' : seconds < 3600 ? `${Math.floor(seconds / 60)}分钟前` : seconds < 86400 ? `${Math.floor(seconds / 3600)}小时前` : `${Math.floor(seconds / 86400)}天前`
  return { tone, label, age }
}
const readingValue = (row: Record<string, unknown>) => row.invalidated === true ? '—' : typeof row.value === 'number' ? new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 6, useGrouping: false }).format(row.value) : String(row.value ?? row.value_text ?? '—')

/** 网格内容区放得下几列几行（与 CSS 的 auto-fill + 固定行高同一算法）；尺寸未知时返回 null。 */
export function sensorGridFit({ width, height, cardWidth, cardHeight, columnGap, rowGap }: { width: number; height: number; cardWidth: number; cardHeight: number; columnGap: number; rowGap: number }) {
  if (width <= 0 || height <= 0 || cardWidth <= 0 || cardHeight <= 0) return null
  return {
    columns: Math.max(1, Math.floor((width + columnGap) / (Math.min(cardWidth, width) + columnGap))),
    // 多留 1px 容差，避免亚像素取整把刚好放得下的一行算丢
    rows: Math.max(1, Math.floor((height + rowGap + 1) / (cardHeight + rowGap))),
  }
}

/** 每页卡片数按网格实际尺寸算（列 × 行）；测量不到时（如测试环境）退回 6 张。 */
function useSensorPageSize(grid: HTMLDivElement | null) {
  const [fit, setFit] = useState<{ columns: number; rows: number } | null>(null)
  useEffect(() => {
    if (!grid || typeof ResizeObserver === 'undefined') return
    const measure = () => {
      const style = getComputedStyle(grid), px = (value: string) => parseFloat(value) || 0
      const next = sensorGridFit({
        width: grid.clientWidth - px(style.paddingLeft) - px(style.paddingRight), height: grid.clientHeight - px(style.paddingTop) - px(style.paddingBottom),
        cardWidth: px(style.getPropertyValue('--sensor-card-min')), cardHeight: px(style.getPropertyValue('--sensor-card-h')), columnGap: px(style.columnGap), rowGap: px(style.rowGap),
      })
      // 右栏读数固定列数（CSS --sensor-columns），按固定列数算每页张数
      const fixed = parseInt(style.getPropertyValue('--sensor-columns'), 10)
      if (next && fixed > 0) next.columns = fixed
      if (next) setFit(previous => previous?.columns === next.columns && previous.rows === next.rows ? previous : next)
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(grid)
    return () => observer.disconnect()
  }, [grid])
  return fit
}

export function ScreenSensorOverview({ title = '传感器最近读数', observations, metrics, channels, message, onDetails }: { title?: string; observations: Record<string, unknown>[]; metrics: PlatformMetric[]; channels: PlatformChannel[]; message: string; onDetails: (key?: string) => void }) {
  const [page, setPage] = useState(0)
  const [probe, setProbe] = useState('')
  const [grid, setGrid] = useState<HTMLDivElement | null>(null)
  const fit = useSensorPageSize(grid)
  const uid = useId()
  const now = useReadingClock()
  // 以本次计算时刻为准（不用 15 秒一跳的时钟值），刚到的读数不会被误判为“时间超前”
  const [allEntries, builtAt] = useMemo(()=>{ const at = Date.now(); return [buildReadings(observations, metrics, channels, at), at] as const },[observations,metrics,channels,now])
  const probeKey = (entry: typeof allEntries[number]) => {
    const channel = channels.find(item => item.gateway_id === entry.row.gateway_id && item.channel_id === entry.row.channel_id)
    const source: Record<string, unknown> = {...entry.row, ...channel}
    return JSON.stringify([source.gateway_id, source.asset_id || source.physical_asset_id || (source.bus_id && source.modbus_address != null ? `${source.bus_id}:${source.modbus_address}` : source.sensor_id || entry.key)])
  }
  const probeLabel = (entry: typeof allEntries[number]) => {
    const channel = channels.find(item => item.gateway_id === entry.row.gateway_id && item.channel_id === entry.row.channel_id)
    const source: Record<string, unknown> = {...entry.row, ...channel}
    const bus = typeof source.bus_id === 'string' ? source.bus_id : ''
    return Number.isInteger(source.modbus_address) ? `地址 ${source.modbus_address} · ${bus ? busName(bus, busCountFrom(bus, channels.filter(item => item.gateway_id === source.gateway_id).map(item => item.bus_id))) : '总线'}` : entry.sensor || entry.point
  }
  const rawProbes = [...new Map(allEntries.map(entry => [probeKey(entry), {label: probeLabel(entry), identity: entry.key}])).entries()]
  const probes = rawProbes.map(([key, value]) => [key, rawProbes.filter(([, other]) => other.label === value.label).length > 1 ? `${value.label} · 通道 ${value.identity}` : value.label])
  const activeProbe = probes.some(([key]) => key === probe) ? probe : ''
  const entries = allEntries.filter(entry => !activeProbe || probeKey(entry) === activeProbe)
  const pageSize = fit ? fit.columns * fit.rows : 6
  const pages = Math.max(1, Math.ceil(entries.length / pageSize)), current = Math.min(page, pages - 1)
  // 读数少于一页时只留需要的行数，多出的高度还给地图
  const neededRows = fit ? Math.max(1, Math.ceil(entries.length / fit.columns)) : undefined
  return <section className="command-panel command-sensor-overview" aria-label="传感器最近读数">
    <header><h2 title="样本质量只描述该次采样，不代表当前安全；请结合采样时间和现行预警规则判断。">{title}</h2><div className="command-sensor-actions"><select aria-label="按探头筛选" value={activeProbe} onChange={event => { setProbe(event.target.value); setPage(0) }}><option value="">全部探头</option>{probes.map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select><span>{entries.length} 项读数</span>{pages > 1 && <nav aria-label="传感器分页"><button aria-label="上一组传感器" disabled={!current} onClick={() => setPage(current - 1)}>‹</button><span>{current + 1} / {pages}</span><button aria-label="下一组传感器" disabled={current + 1 === pages} onClick={() => setPage(current + 1)}>›</button></nav>}<button onClick={() => onDetails()}>全部指标与趋势</button></div></header>
    {entries.length > 0 && <div ref={setGrid} className="command-sensor-grid" style={neededRows ? { '--sensor-needed-rows': neededRows } as CSSProperties : undefined}>{entries.slice(current * pageSize, current * pageSize + pageSize).map((entry, index) => {
      const status = sensorReadingStatus(entry, builtAt), id = `${uid}-${index}`
      // 名称里的“（地址N）”单独保留，名称太长时只截前半段，地址始终看得到
      const address = entry.name.startsWith(entry.metricName) ? entry.name.slice(entry.metricName.length) : ''
      const detail = [[entry.point, entry.sensor].filter(Boolean).join(' · '), entry.timing.sample, status.label].filter(Boolean).join('\n')
      return <button type="button" key={entry.key} aria-label={`查看 ${entry.point} ${entry.name} 趋势`} title={detail} aria-describedby={`${id}-value ${id}-status`} onClick={() => onDetails(entry.key)} className="command-sensor-value" data-attention={entry.attention} data-tone={status.tone}>
        <span title={entry.name}><span className="command-sensor-metric">{address ? entry.metricName : entry.name}</span>{address && <span className="command-sensor-address">{address}</span>}</span>
        <strong id={`${id}-value`}>{readingValue(entry.row)}{entry.unit && <> <small>{entry.unit}</small></>}</strong>
        <span id={`${id}-status`} className="command-sensor-status"><i aria-hidden="true"/>{status.age ? <><span className="ds-visually-hidden">{status.label}，</span>{status.age}</> : status.label}</span>
      </button>
    })}</div>}
    {!entries.length && <p className="command-empty">{message}</p>}
  </section>
}

const text = (value: unknown, fallback: string) => typeof value === 'string' && value ? value : fallback
// 只按完整分段识别位置；不把“1塘”当成“11塘”，也不改写事件原题。
function alertLocationTitle(title: string, location: string) {
  const parts = (value: string) => value.split(/[·•|｜/／:：\s]+/).filter(Boolean)
  const locationParts = parts(location), titleParts = parts(title)
  const included = locationParts.length > 0 && titleParts.some((_, index) => locationParts.every((part, offset) => titleParts[index + offset] === part))
  return !locationParts.length || included ? title : location + ' · ' + title
}
/**
 * 大屏摘要卡的处理状态标签：按后端行里的 display_state（与管理端预警列表同一取值）判断，
 * 缺失时看 handling，都没有时退回“待处置”。
 */
export function screenAlertStateLabel(row: { display_state?: unknown; handling?: unknown }): string {
  const state = String(row.display_state ?? '').toUpperCase(), handling = String(row.handling ?? '').toUpperCase()
  if (state === 'CLAIMED' || !state && handling === 'CLAIMED') return '处理中'
  if (state === 'HANDLED' || !state && handling === 'HANDLED') return '已处理·观察中'
  if (state === 'RECOVERED' || state === 'AUTO_RECOVERED') return '已恢复'
  if (state === 'CLOSED') return '已关闭'
  return '待处置'
}
/** 塘名：优先 pond_name，其次 location_label，只有编号时直接显示编号，不再拼“号塘”（“测试1”不会变成“测试1号塘”）。 */
export function screenAlertPlace(row: { location_label?: unknown; pond_name?: unknown; pond_code?: unknown }): string {
  for (const value of [row.pond_name, row.location_label, row.pond_code]) if (typeof value === 'string' ? value.trim() : typeof value === 'number') return String(value).trim()
  return ''
}
const severe = (value: unknown) => /^(CRITICAL|HIGH|FATAL|严重|严重预警|紧急)$/i.test(String(value))
const alertTime = (row: Record<string, unknown>) => { for (const key of ['triggered_at', 'opened_at', 'created_at', 'observed_at']) { const at = typeof row[key] === 'string' ? Date.parse(row[key] as string) : NaN; if (Number.isFinite(at)) return at } return -Infinity }
type AlertRow = { id: string; title: string; detail: string; label: string; critical: boolean; at: number }
/** 摘要排序：严重在前，同级按触发时间新的在前；没有时间的排在同级末尾，保持原顺序。 */
export const compareScreenAlerts = (a: Pick<AlertRow, 'critical' | 'at'>, b: Pick<AlertRow, 'critical' | 'at'>) => Number(b.critical) - Number(a.critical) || Number(b.at > a.at) - Number(b.at < a.at)

const FIT_CANDIDATES = 30
/**
 * 量出容器里能完整放下几条（不截半条）；放不下全部时给“还有 N 条”留出一行。
 * 容器不裁剪（窄屏堆叠、高度随内容）或量不到高度（测试环境）时按 cap 条。
 */
export function measureAlertFit(container: HTMLElement, total: number, cap: number, hasMore: boolean) {
  const style = getComputedStyle(container)
  if (style.overflowY !== 'hidden' || container.clientHeight <= 0) return Math.min(cap, total)
  const px = (value: string) => parseFloat(value) || 0
  const bottom = container.getBoundingClientRect().top + px(style.borderTopWidth) + container.clientHeight - px(style.paddingBottom) + 0.5
  const items = [...container.querySelectorAll<HTMLElement>(':scope > .command-alert-item')]
  const more = container.querySelector<HTMLElement>(':scope > .command-alert-more')
  const reserve = more ? more.getBoundingClientRect().height + px(style.rowGap) : 0
  const fits = (limit: number) => { let count = 0; for (const item of items) { if (item.getBoundingClientRect().bottom > limit) break; count += 1 } return count }
  const all = fits(bottom)
  return all === items.length && items.length === total && !hasMore ? all : fits(bottom - reserve)
}

/** 预警摘要列表：在栏目剩余高度里放尽量多的整条预警，其余收进“还有 N 条”，整组不会因为放不下而消失。 */
function FittedAlertList({ rows, cap, hasMore = false, label, className, lead, empty, moreLabel, render, onMore }: { rows: AlertRow[]; cap: number; hasMore?: boolean; label?: string; className: string; lead?: ReactNode; empty?: ReactNode; moreLabel: string; render: (row: AlertRow) => ReactNode; onMore: () => void }) {
  const ref = useRef<HTMLElement>(null)
  const [height, setHeight] = useState(0)
  const candidates = rows.slice(0, FIT_CANDIDATES)
  // 条目文字变了（处理状态、描述）高度也会变，一并作为重量依据
  const key = candidates.map(row => [row.id, row.label, row.title, row.detail].join('\u0001')).join('\u0002') + ':' + rows.length + ':' + hasMore + ':' + cap + ':' + height
  const [fit, setFit] = useState<{ key: string; count: number } | null>(null)
  const measuring = fit?.key !== key
  // 先把候选条目全部排一遍（绘制前完成），量完只留放得下的；只有容器尺寸或条目变化时才重量
  useLayoutEffect(() => { if (measuring && ref.current) setFit({ key, count: measureAlertFit(ref.current, rows.length, cap, hasMore) }) })
  useEffect(() => {
    const element = ref.current
    if (!element || typeof ResizeObserver === 'undefined') return
    // 只在容器高度由版面决定（裁剪）时跟随尺寸重量；高度随内容变化的窄屏不跟，避免来回测量
    const observer = new ResizeObserver(() => { if (getComputedStyle(element).overflowY === 'hidden') setHeight(element.clientHeight) })
    observer.observe(element)
    return () => observer.disconnect()
  }, [])
  const count = measuring ? candidates.length : Math.min(fit.count, candidates.length)
  const hidden = rows.length - count
  const more = measuring ? '还有 ≥99 条' : hidden > 0 ? `还有 ${hasMore ? '≥' : ''}${hidden} 条` : hasMore ? '还有更多' : ''
  return <section ref={ref} className={className} aria-label={label}>
    {lead}
    {candidates.slice(0, count).map(render)}
    {!rows.length && empty}
    {more && <button type="button" className="command-alert-more" aria-label={`${more}${moreLabel}，查看全部预警与处置`} onClick={onMore}>{more}<span aria-hidden="true">→</span></button>}
  </section>
}
/** 预警块里“本塘 / 其他塘”的称呼；选地块时换成地块的说法（默认是塘口原文）。 */
export type ScreenAlertWords = { current: string; other: string; otherScope: string; disabled?: string; forbidden?: string }
const POND_ALERT_WORDS: ScreenAlertWords = { current: '本塘', other: '基地其他', otherScope: '本基地其他位置' }
type OtherAlertSummary = { items: NonNullable<CommandSnapshot['alerts']>; available: boolean; message: string; hasMore: boolean }

const countKnown = (value: unknown) => typeof value === 'number' && Number.isInteger(value) && value >= 0
function pondHealthIssue(health: PondAlertHealth | null | undefined) {
  if (health === undefined) return '' // Legacy base screens have no pond health contract.
  if (!health) return '监测状态待核验'
  if (health.evaluation_state === 'STALE') return '监测中断'
  if ((health.unconfigured_units ?? 0) > 0 || health.rule_count === 0) return '预警未设置'
  if ((health.standard_conflict_units ?? 0) > 0) return '标准冲突'
  if ((health.standard_incomplete_units ?? 0) > 0) return '标准未齐'
  if (health.evaluation_state === 'NOT_STARTED' || health.monitored_units === 0) return '监测未启动'
  if ((health.pending_rule_count ?? 0) > 0) return '部分监测未启动'
  if (health.stale_units > 0) return '数据中断'
  if (health.units_without_sensors > 0) return '探头未接入'
  if ((health.unknown_sensor_units ?? 0) > 0) return '探头状态待核验'
  if ((health.unknown_rule_count ?? 0) > 0) return '预警依据不足'
  if (health.evaluation_state !== 'RUNNING' || !health.last_evaluated_at || !Number.isFinite(Date.parse(health.last_evaluated_at))) return '监测状态待核验'
  if (![health.monitored_units,health.units_without_sensors,health.stale_units,health.rule_count,
    health.unconfigured_units,health.unknown_sensor_units,health.standard_incomplete_units,health.standard_conflict_units,
    health.started_rule_count,health.pending_rule_count,health.unknown_rule_count].every(countKnown)) return '监测覆盖待核验'
  return ''
}

export function ScreenAlertOverview({ snapshot, water, readError, unavailable, otherAlerts, mainHasMore, pondHealth, onDetails, words = POND_ALERT_WORDS, mainFirst = false }: { snapshot?: CommandSnapshot; water: WaterSnapshot | null; readError: string; unavailable: string; otherAlerts?: OtherAlertSummary; mainHasMore?: boolean; pondHealth?: PondAlertHealth | null; onDetails: () => void; words?: ScreenAlertWords; mainFirst?: boolean }) {
  const alertStatus = snapshot?.module_status?.alerts
  const alerts = alertStatus === 'FORBIDDEN' ? [] : snapshot?.alerts ?? []
  const environment = water?.metrics.filter(metric => ['breach', 'pending', 'quality', 'stale', 'recovering'].includes(metric.status)) ?? []
  const describe = (row: NonNullable<CommandSnapshot['alerts']>[number], index: number, other = false): AlertRow => ({ id: 'alert-' + String(row.alert_id ?? index), title: alertLocationTitle(text(row.title, text(row.type_label, text(row.metric_label, text(row.message, '基地告警')))), screenAlertPlace(row)), detail: text(row.message, text(row.content, '请查看记录并核对处置进度')), label: (other ? words.other + ' · ' : '') + screenAlertStateLabel(row), critical: severe(row.severity), at: alertTime(row) })
  const rows: AlertRow[] = [
    ...alerts.map((row, index) => describe(row, index)),
    ...environment.map(metric => ({ id: 'environment-' + metric.key, title: metric.label + ' · ' + ({ breach: '持续越界', pending: '越界待确认', quality: '数据待核对', stale: '数据过期', recovering: '恢复观察' } as Record<string, string>)[metric.status], detail: metric.detail, label: '环境复核', critical: metric.status === 'breach', at: -Infinity })),
  ].sort(compareScreenAlerts)
  const otherRows = otherAlerts?.available ? otherAlerts.items.map((row, index) => describe(row, index, true)) : []
  const alertsUnavailable = Boolean(unavailable || !snapshot || ['UNAVAILABLE', 'PARTIAL_UNAVAILABLE', 'DISABLED', 'FORBIDDEN'].includes(snapshot.module_status?.alerts ?? '') || pondHealth !== undefined && !['OK','NO_DATA'].includes(alertStatus ?? ''))
  const healthIssue = pondHealthIssue(pondHealth)
  const sourceUnknown = unavailable || readError || (!snapshot ? '正在读取告警' : alertStatus === 'FORBIDDEN' ? words.forbidden ?? '当前无权查看此栏目' : alertStatus === 'DISABLED' && words.disabled ? words.disabled : alertsUnavailable ? '告警数据尚不完整或未启用' : '')
  const unknown = sourceUnknown || healthIssue
  const level = otherRows.length || rows.some(row => row.critical) ? 'critical' : rows.length ? 'warning' : unknown || otherAlerts && !otherAlerts.available ? 'unknown' : 'quiet'
  const renderRow = (row: typeof rows[number]) => <button type="button" onClick={onDetails} className="command-alert-item" key={row.id} data-critical={row.critical}><span>{row.label}{row.critical ? ' · 优先' : ''}</span><h3 title={row.title}>{row.title}</h3><p>{row.detail}</p></button>
  const empty = <p className="command-alert-empty">{unknown ? '等待有效数据' : '当前无待处置记录'}{!otherAlerts && <small>环境线索与正式告警分别保留，不作感染诊断。</small>}</p>
  const mainCount = alertsUnavailable ? '—' : `${mainHasMore ? '≥' : ''}${alerts.length}`
  const mainList = otherAlerts && <FittedAlertList label={words.current + '预警摘要'} className="command-alert-group command-alert-main" rows={rows} cap={2} hasMore={Boolean(mainHasMore)} moreLabel={words.current + '预警'} lead={unknown && !rows.length && <p className="command-alert-source-note" role="status">{unknown}</p>} empty={!unknown && empty} render={renderRow} onMore={onDetails}/>
  return <section className="command-panel command-alert-overview" data-level={level} aria-label="AI预警与处置">
    <header><h2><span aria-hidden="true">△</span> AI预警与处置</h2><span className="command-alert-level">{level === 'critical' ? '优先关注' : level === 'warning' ? '需要复核' : level === 'unknown' ? sourceUnknown ? '状态待核验' : healthIssue || '状态待核验' : '持续监测'}</span></header>
    <div className="command-alert-totals"><div><strong aria-label={otherAlerts ? words.current + '预警数量' : undefined}>{mainCount}</strong><span>{otherAlerts ? words.current + '预警' : '未恢复预警'}</span>{otherAlerts && unknown && rows.length > 0 && <small className="command-alert-total-note" role="status" title={unknown}>{unknown}</small>}</div>{otherAlerts ? <div><strong aria-label={words.otherScope + '紧急预警数量'}>{otherAlerts.available ? `${otherAlerts.hasMore ? '≥' : ''}${otherRows.length}` : '—'}</strong><span>{words.other}紧急</span></div> : <div><strong>{readError || !water ? '—' : environment.length}</strong><span>环境复核</span></div>}</div>
    {otherAlerts ? <div className="command-alert-items">
      {/* mainFirst（地块画面）：本单元的预警摘要排在“其他紧急”前面；塘口画面保持其他塘在前 */}
      {mainFirst && mainList}
      <section aria-label={words.otherScope + '紧急摘要'} className="command-alert-group">{otherRows.length ? otherRows.slice(0, 1).map(renderRow) : <p className="command-alert-source-note" role="status" data-quiet={otherAlerts.available || undefined}>{otherAlerts.available ? words.otherScope + '暂无紧急预警' : otherAlerts.message}</p>}</section>
      {!mainFirst && mainList}
    </div> : <>
      {unknown && <p className="command-alert-unavailable" role="status">{unknown}；保留记录，不据此判断正常。</p>}
      <FittedAlertList className="command-alert-items" rows={rows} cap={3} moreLabel="预警" render={renderRow} onMore={onDetails}/>
      {!rows.length && empty}
    </>}
    <button type="button" className="command-alert-open" onClick={onDetails}>查看全部预警与处置{!otherAlerts && rows.length ? `（${rows.length}）` : ''}</button>
  </section>
}
