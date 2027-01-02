import { useEffect, useState } from 'react'
import { pondAlertTime } from './pondAlertTypes'
import { request } from './api/http'
import { farmError } from './api/farm'
import type { FarmResource } from './farmTypes'
import './screen-alert-explanation.css'

const obj = (value: unknown): FarmResource => value && typeof value === 'object' && !Array.isArray(value) ? value as FarmResource : {}
const text = (value: unknown) => typeof value === 'string' || typeof value === 'number' ? String(value) : ''
const conditionLabels: Record<string, string> = { ACTIVE: '预警中', RECOVERED: '已恢复', CLOSED: '已关闭' }
const severityLabels: Record<string, string> = { WARNING: '预警', CRITICAL: '紧急' }
const handlingLabels: Record<string, string> = { NONE: '暂无人处理', CLAIMED: '有人正在处理', HANDLED: '已处理，观察中' }
const kindLabels: Record<string, string> = { OPENED: '开始预警', ESCALATED: '升级为紧急', CLAIMED: '有人开始处理', HANDLED: '已处理', RECOVERED: '数值恢复正常', CLOSED: '已关闭', RULE_CHANGED: '因修改提醒设置关闭' }

// 大屏只读预警说明：状态、触发条件、数值和处理时间线（只有动作类型、时间与措施名称，不含处理人和备注）
export function ScreenAlertDetail({ data }: { data: FarmResource }) {
  const alert = obj(data.alert)
  const logs = Array.isArray(data.logs) ? data.logs.map(obj) : []
  const value = text(alert.value)
  return <div className="alert-explanation-view">
    <header className="risk-detail-heading"><h3>{text(alert.title) || '预警原因'}</h3></header>
    <dl className="alert-result-facts">
      <div><dt>当前状态</dt><dd>{conditionLabels[text(alert.status)] ?? '状态待核对'}</dd></div>
      <div><dt>等级</dt><dd>{severityLabels[text(alert.severity)] ?? '等级未提供'}</dd></div>
      {text(alert.threshold_text) && <div><dt>触发条件</dt><dd>{text(alert.threshold_text)}</dd></div>}
      {value && <div><dt>最近数值</dt><dd>{value}{text(alert.unit) ? ' ' + text(alert.unit) : ''}</dd></div>}
      <div><dt>处理情况</dt><dd>{handlingLabels[text(alert.handling)] ?? '未提供'}</dd></div>
      <div><dt>开始时间</dt><dd>{pondAlertTime(text(alert.triggered_at))}</dd></div>
      {text(alert.recovered_at) && <div><dt>恢复时间</dt><dd>{pondAlertTime(text(alert.recovered_at))}</dd></div>}
    </dl>
    <section aria-label="预警时间线"><h4>处理时间线</h4>
      {logs.length ? <ol>{logs.map((log, index) => {
        const labels = Array.isArray(log.measure_labels) ? log.measure_labels.map(text).filter(Boolean) : []
        return <li key={index}>{pondAlertTime(text(log.at))} · {kindLabels[text(log.kind)] ?? '状态变化'}{labels.length ? '：' + labels.join('、') : ''}</li>
      })}</ol> : <p>暂无记录</p>}
    </section>
  </div>
}

export default function ScreenAlertExplanation({ stationId, unitId, alertId, onBack }: {
  stationId: string; unitId: string; alertId: string; onBack: () => void
}) {
  const [revision, setRevision] = useState(0)
  const path = '/screens/' + encodeURIComponent(stationId) + '/ponds/' + encodeURIComponent(unitId)
    + '/alerts/' + encodeURIComponent(alertId) + '/explanation'
  const [state, setState] = useState<{ path: string; revision: number; data?: FarmResource; error?: string }>({ path: '', revision: -1 })
  useEffect(() => {
    const controller = new AbortController()
    setState({ path, revision })
    void request<FarmResource>(path, { signal: controller.signal }).then(data => {
      if (controller.signal.aborted) return
      if (data?.alert_id !== alertId || data.unit_id !== unitId || data.station_id !== stationId || data.read_only !== true)
        throw new Error('预警依据与当前塘口或地块不匹配，请重新读取。')
      setState({ path, revision, data })
    }).catch(error => {
      if (!controller.signal.aborted) setState({ path, revision, error: farmError(error) })
    })
    return () => controller.abort()
  }, [path, revision, alertId, unitId, stationId])
  const current = state.path === path && state.revision === revision ? state : undefined
  return <section className="alert-rule-editor screen-alert-explanation" aria-label="大屏预警原因">
    <div className="alert-row-actions"><button type="button" title="返回预警列表" onClick={onBack}>返回预警列表</button>
      <button type="button" title="重新读取原因" onClick={() => setRevision(value => value + 1)}>重新读取原因</button></div>
    {!current?.data && !current?.error && <p role="status">正在读取预警依据…</p>}
    {current?.error && <p role="alert">{current.error}</p>}
    {current?.data && <ScreenAlertDetail data={current.data} />}
  </section>
}
