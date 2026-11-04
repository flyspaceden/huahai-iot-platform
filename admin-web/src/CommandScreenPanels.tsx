import { useEffect, useRef, useState, type ReactNode } from 'react'
import { buildReadings, type PlatformChannel, type PlatformMetric } from './PlatformTelemetry'
import type { CommandSnapshot } from './CommandScreen'
import type { WaterSnapshot } from './WaterMonitor'

export function ScreenDetailDialog({ title, children, onClose, knowledge = false, open = true }: { title: string; children: ReactNode; onClose: () => void; knowledge?: boolean; open?: boolean }) {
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
    <header><div><small>当前基地</small><h2>{title}</h2></div><button type="button" onClick={onClose} aria-label="关闭详情，返回大屏">返回大屏 ×</button></header>
    <div className="command-detail-content" tabIndex={0} role="region" aria-label={title + '内容'}>{children}</div>
  </dialog>
}

export function ScreenSensorOverview({ title = '实时传感器', observations, metrics, channels, message, onDetails }: { title?: string; observations: Record<string, unknown>[]; metrics: PlatformMetric[]; channels: PlatformChannel[]; message: string; onDetails: () => void }) {
  const [page, setPage] = useState(0)
  const entries = buildReadings(observations, metrics, channels)
  const pages = Math.max(1, Math.ceil(entries.length / 6)), current = Math.min(page, pages - 1)
  return <section className="command-panel command-sensor-overview" aria-label="实时传感器数据">
    <header><h2>{title}</h2><div className="command-sensor-actions"><span>{entries.length} 项读数</span>{pages > 1 && <nav aria-label="传感器分页"><button aria-label="上一组传感器" disabled={!current} onClick={() => setPage(current - 1)}>‹</button><span>{current + 1} / {pages}</span><button aria-label="下一组传感器" disabled={current + 1 === pages} onClick={() => setPage(current + 1)}>›</button></nav>}<button onClick={onDetails}>全部指标与趋势</button></div></header>
    <div className="command-sensor-grid">{entries.slice(current * 6, current * 6 + 6).map(entry => <button type="button" key={entry.key} aria-label={`查看 ${entry.point} ${entry.name} 趋势`} onClick={onDetails} className="command-sensor-value" data-attention={entry.attention}>
      <span>{entry.name}</span><strong>{entry.row.invalidated === true ? '—' : typeof entry.row.value === 'number' ? new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 6, useGrouping: false }).format(entry.row.value) : String(entry.row.value ?? entry.row.value_text ?? '—')} <small>{entry.unit}</small></strong>
      <small title={[entry.point, entry.sensor].filter(Boolean).join(' · ')}>{[entry.point, entry.sensor].filter(Boolean).join(' · ')}</small>
      <small>{entry.row.invalidated === true ? '观测已作废' : entry.old ? '较早读数 · 待核验' : entry.row.source_type === 'TEST_GENERATOR' ? '演示数据' : ({ GOOD: '质量标记良好', SUSPECT: '测量待核验', BAD: '质量异常', MISSING: '观测缺失' } as Record<string, string>)[String(entry.row.quality ?? entry.row.quality_status)] ?? '质量待核验'}</small>
    </button>)}</div>
    {!entries.length && <p className="command-empty">{message}</p>}
  </section>
}

const text = (value: unknown, fallback: string) => typeof value === 'string' && value ? value : fallback
const severe = (value: unknown) => /^(CRITICAL|HIGH|FATAL|严重|严重预警|紧急)$/i.test(String(value))

export function ScreenAlertOverview({ snapshot, water, readError, unavailable, onDetails }: { snapshot?: CommandSnapshot; water: WaterSnapshot | null; readError: string; unavailable: string; onDetails: () => void }) {
  const alertStatus = snapshot?.module_status?.alerts
  const alerts = alertStatus === 'FORBIDDEN' ? [] : snapshot?.alerts ?? []
  const environment = water?.metrics.filter(metric => ['breach', 'pending', 'quality', 'stale', 'recovering'].includes(metric.status)) ?? []
  const rows = [
    ...alerts.map((row, index) => ({ id: 'alert-' + String(row.alert_id ?? index), title: [row.location_label || row.pond_name || (row.pond_code ? String(row.pond_code) + '号塘' : ''), text(row.title, text(row.type_label, text(row.metric_label, text(row.message, '基地告警'))))].filter(Boolean).join(' · '), detail: text(row.message, text(row.content, '请查看记录并核对处置进度')), label: '待处置告警', critical: severe(row.severity) })),
    ...environment.map(metric => ({ id: 'environment-' + metric.key, title: metric.label + ' · ' + ({ breach: '持续越界', pending: '越界待确认', quality: '数据待核对', stale: '数据过期', recovering: '恢复观察' } as Record<string, string>)[metric.status], detail: metric.detail, label: '环境复核', critical: metric.status === 'breach' })),
  ].sort((a, b) => Number(b.critical) - Number(a.critical))
  const alertsUnavailable = Boolean(unavailable || !snapshot || ['UNAVAILABLE', 'PARTIAL_UNAVAILABLE', 'DISABLED', 'FORBIDDEN'].includes(snapshot.module_status?.alerts ?? ''))
  const unknown = unavailable || readError || (!snapshot ? '正在读取告警' : alertStatus === 'FORBIDDEN' ? '当前无权查看此栏目' : alertsUnavailable ? '告警数据尚不完整或未启用' : '')
  const level = rows.some(row => row.critical) ? 'critical' : rows.length ? 'warning' : unknown ? 'unknown' : 'quiet'
  return <section className="command-panel command-alert-overview" data-level={level} aria-label="预警与处置">
    <header><h2><span aria-hidden="true">△</span> 预警与处置</h2><span className="command-alert-level">{level === 'critical' ? '优先关注' : level === 'warning' ? '需要复核' : level === 'unknown' ? '状态待核验' : '持续监测'}</span></header>
    <div className="command-alert-totals"><div><strong>{alertsUnavailable ? '—' : alerts.length}</strong><span>待处置告警</span></div><div><strong>{readError || !water ? '—' : environment.length}</strong><span>环境复核</span></div></div>
    {unknown && <p className="command-alert-unavailable" role="status">{unknown}；保留记录，不据此判断正常。</p>}
    <div className="command-alert-items">{rows.slice(0, 3).map(row => <button type="button" onClick={onDetails} className="command-alert-item" key={row.id} data-critical={row.critical}><span>{row.label}{row.critical ? ' · 优先' : ''}</span><h3>{row.title}</h3><p>{row.detail}</p></button>)}</div>
    {!rows.length && <p className="command-alert-empty">{unknown ? '等待有效数据' : '当前无待处置记录'}<small>环境线索与正式告警分别保留，不作感染诊断。</small></p>}
    <button type="button" className="command-alert-open" onClick={onDetails}>查看全部预警与处置{rows.length ? `（${rows.length}）` : ''}</button>
  </section>
}
