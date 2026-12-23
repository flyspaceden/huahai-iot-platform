import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import { mapSecurityAlert } from './api/http'
import { baseLabel } from './baseLabels'
import type { SecurityAlert, Station } from './types'
import { Button, Drawer, ListFrame, PageHeader, Pill, Select, Table, TextField, Textarea, useServerList, type TableColumn } from './design'
import { statusTone } from './statusTone'
import { TimeText } from './timeText'
import { uiError } from './uiError'
import { sourceLabel } from './uiText'
import { sourceSummary } from './governanceShared'
import './system/system-pages.css'

type Detail = { alert_id: string; message: string; status: string; version: number; disposition_conclusion?: string; disposition_evidence_ref?: string }
type Action = 'ack' | 'resolve' | 'suppress'
const labels = { ack: '确认已查看', resolve: '登记处置完成', suppress: '抑制告警' }
const states: Record<string, string> = { OPEN: '待确认', ACKNOWLEDGED: '已确认待处置', RESOLVED: '已处置', SUPPRESSED: '已抑制' }
/** 接口的级别分得细，页面只分高、中、低 */
const levels: Record<string, string> = { 'CRITICAL,HIGH': '高', 'WARNING,MEDIUM': '中', 'LOW,INFO': '低' }
const reasonCode = (e: unknown) => e && typeof e === 'object' && 'reasonCode' in e ? String(e.reasonCode) : ''
function errorText(e: unknown) {
  const code = reasonCode(e)
  if (/AUTH_SESSION|AUTH_REQUIRED/.test(code)) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return '登录已失效，请重新登录；不会自动重放本次操作。' }
  if (/VERSION|CONFLICT|STATE_TRANSITION|IF_MATCH/.test(code)) return '告警已变化，请重新加载详情并核对后再操作。'
  if (/FORBIDDEN|SCOPE/.test(code)) return '你已无权操作此告警，请核对授权范围。'
  if (/NOT_FOUND/.test(code)) return '告警已不可用，请关闭并刷新列表。'
  if (/VALIDATION|EVIDENCE_REQUIRED|INVALID/.test(code)) return '填写内容未通过校验，请检查实际处置结论和证据引用。'
  return '请求未完成，请核对网络后重试。写入结果不确定时请保持原内容。'
}
function allowedActions(status: string, roles: string[], permission: ReturnType<typeof usePermissionCheck>, id: string): Action[] {
  if (adminApi.mode !== 'api' || !['OPEN', 'ACKNOWLEDGED'].includes(status)) return []
  const actions: Action[] = []
  if (status === 'OPEN' && permission(`/alerts/${id}/ack`, 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR', 'CONTROL_OPERATOR'].includes(r)))) actions.push('ack')
  for (const action of ['resolve', 'suppress'] as const) if (permission(`/alerts/${id}/${action}`, 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER'].includes(r)))) actions.push(action)
  return actions
}
export function AlertWorkspace({ alerts, stations = [], roles }: { /** 演示数据；在线时本页自己一页一页读 */ alerts: SecurityAlert[]; stations?: Station[]; roles: string[] }) {
  const [selected, setSelected] = useState<string | null>(null)
  const [notice, setNotice] = useState('')
  const [saved, setSaved] = useState(0)
  const names = new Map(stations.map(station => [station.id ?? station.code, baseLabel(station, stations)]))
  const list = useServerList({
    id: 'system.alerts', refresh: saved, every: 30_000,
    load: async ({ q, filters, limit, offset, signal }) => {
      if (adminApi.mode !== 'api') {
        const found = alerts.filter(a => (!q || a.title.includes(q)) && (!filters.status || a.rawStatus === filters.status) && (!filters.severity || levels[filters.severity] === a.severity))
        return { items: found.slice(offset, offset + limit), total: found.length }
      }
      const query = new URLSearchParams({ limit: String(limit), offset: String(offset) })
      for (const [key, value] of Object.entries({ ...filters, q })) if (value) query.set(key, value)
      const page = await adminApi.readPage<Record<string, unknown>[]>(`/alerts?${query}`, signal)
      if (!Array.isArray(page.data)) throw new Error('安全事件读取不完整，请重试。')
      return { items: page.data.map(row => mapSecurityAlert(row)), total: page.total, has_more: page.data.length === limit }
    },
    filters: {
      status: { all: '全部', label: '状态', kind: 'chips', options: Object.entries(states).map(([value, label]) => ({ value, label })) },
      ...(names.size > 1 ? { station_id: { all: '全部基地', options: [...names].map(([value, label]) => ({ value, label })) } } : {}),
      severity: { all: '全部程度', options: Object.entries(levels).map(([value, label]) => ({ value, label })) },
    },
    message: reason => uiError(reason, '安全事件暂时无法读取，请重试。'),
  })
  const baseOf = (alert: SecurityAlert) => {
    const station = stations.find(item => alert.stationId ? item.id === alert.stationId : item.code === alert.stationCode)
    return station ? baseLabel(station, stations) : alert.stationCode ?? '未关联'
  }
  const stateOf = (alert: SecurityAlert) => states[alert.rawStatus ?? ''] ?? alert.status
  const columns: TableColumn<SecurityAlert>[] = [
    { key: 'title', title: '告警', minWidth: 240, render: a => <span className="sys-wrap">{a.title}</span> },
    { key: 'station', title: '基地', minWidth: 140, render: a => <span className="sys-wrap">{baseOf(a)}</span> },
    { key: 'severity', title: '严重程度', width: 110, render: a => <Pill tone={statusTone(a.severity)}>{a.severity}</Pill> },
    { key: 'status', title: '状态', width: 140, render: a => <Pill tone={statusTone(stateOf(a))}>{stateOf(a)}</Pill> },
    // 接口现在不给发现时间；给了才有这一列，不拿处理时间冒充
    ...(list.rows.some(a => a.detectedAt) ? [{ key: 'detectedAt', title: '发现时间', width: 170, render: (a: SecurityAlert) => <TimeText className="sys-time" value={a.detectedAt || '—'} /> }] : []),
    ...(list.rows.some(a => a.handledAt) ? [{ key: 'handledAt', title: '处理时间', width: 170, render: (a: SecurityAlert) => <TimeText className="sys-time" value={a.handledAt ?? '—'} /> }] : []),
    { key: 'action', title: '操作', width: 120, render: a => <Button size="sm" disabled={adminApi.mode !== 'api'} onClick={() => setSelected(a.id)}>查看告警</Button> },
  ]
  return <section className="sys-page">
    <PageHeader title="系统安全事件" description="查看告警后记录实际处理结果。抑制告警不代表设备恢复正常。" actions={<><Pill tone="neutral" dot={false}>{sourceLabel(sourceSummary(list.rows))}</Pill>{adminApi.mode === 'api' && <Button disabled={list.busy || list.state === 'loading'} onClick={list.reload}>刷新</Button>}</>} />
    {notice && <p className="sys-notice" role="status">{notice}</p>}
    <ListFrame list={list} label="系统安全事件" search="事件内容" empty="当前没有安全事件。">
      <Table label="系统安全事件" columns={columns} rows={list.rows} rowKey="id" list={list} />
    </ListFrame>
    {selected && <AlertDetail key={selected} id={selected} roles={roles} onClose={() => setSelected(null)} onSaved={message => { setSelected(null); setNotice(message); setSaved(value => value + 1) }} />}
  </section>
}
function AlertDetail({ id, roles, onClose, onSaved }: { id: string; roles: string[]; onClose: () => void; onSaved: (message: string) => void }) {
  const [detail, setDetail] = useState<Detail | null>(null)
  const [load, setLoad] = useState(0)
  const [error, setError] = useState('')
  const [action, setAction] = useState<Action>('ack')
  const [conclusion, setConclusion] = useState('')
  const [evidence, setEvidence] = useState('')
  const [busy, setBusy] = useState(false)
  const [blocked, setBlocked] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const alive = useRef(false)
  const lock = useRef(false)
  const retry = useRef<{ identity: string; key: string } | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => {
    let active = true
    setDetail(null); setError(''); setBlocked(false)
    adminApi.read<Detail>(`/alerts/${encodeURIComponent(id)}`).then(result => {
      if (!active) return
      if (result.alert_id !== id || !Number.isInteger(result.version) || result.version < 1 || !states[result.status]) throw new Error('invalid detail')
      setDetail(result)
    }).catch(e => { if (active) { setBlocked(true); setError(errorText(e)) } })
    return () => { active = false }
  }, [id, load])
  const permission = usePermissionCheck()
  const actions = detail ? allowedActions(detail.status, roles, permission, id) : []
  const selectedAction = actions.includes(action) ? action : actions[0]
  const dismiss = () => { if (lock.current) return; if ((!conclusion && !evidence && !uncertain) || window.confirm('确定关闭？未保存内容将丢弃；结果不确定的写入请先核验。')) onClose() }
  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (lock.current || blocked || !detail || !selectedAction) return
    const requiresEvidence = selectedAction !== 'ack'
    if (requiresEvidence && (!conclusion.trim() || !evidence.trim())) { setError('请填写实际处置结论及可核验的证据引用。'); return }
    const payload = { version: detail.version, ...(requiresEvidence ? { conclusion: conclusion.trim(), evidence_ref: evidence.trim() } : {}) }
    const identity = JSON.stringify([id, selectedAction, payload])
    if (uncertain && retry.current?.identity !== identity) { setError('上一笔写入结果尚未确认，请保持原操作和内容重试，或关闭后重新核验。'); return }
    if (retry.current?.identity !== identity) retry.current = { identity, key: crypto.randomUUID() }
    lock.current = true; setBusy(true); setError('')
    try {
      await adminApi.mutate(`/alerts/${encodeURIComponent(id)}/${selectedAction}`, 'POST', payload, { version: detail.version, idempotencyKey: retry.current.key })
      if (alive.current) onSaved(`${labels[selectedAction]}已保存。${selectedAction === 'suppress' ? '这不代表设备恢复正常。' : ''}`)
    } catch (e) {
      if (alive.current) {
        setError(errorText(e))
        const permanent = /VERSION|CONFLICT|STATE_TRANSITION|IF_MATCH|FORBIDDEN|SCOPE|NOT_FOUND|AUTH_/.test(reasonCode(e))
        setBlocked(permanent); setUncertain(!permanent && !/VALIDATION|EVIDENCE_REQUIRED|INVALID/.test(reasonCode(e)))
      }
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  return <Drawer open size="md" title="告警详情与处置" closeLabel="关闭编辑" closeOnScrim={false} closeDisabled={busy} onClose={dismiss}>
    <div className="sys-stack">
      {error && <p className="sys-error" role="alert">{error}</p>}
      {!detail && !error && <p className="sys-muted" role="status">正在加载最新告警…</p>}
      {blocked && !busy && <div className="sys-actions"><Button onClick={() => { retry.current = null; setUncertain(false); setLoad(n => n + 1) }}>重新加载详情</Button></div>}
      {detail && <><h3 className="sys-detail-title">{detail.message}</h3><div className="sys-lines"><p>最新状态：{states[detail.status]}</p>{detail.disposition_conclusion && <p>处置结论：{detail.disposition_conclusion}</p>}{detail.disposition_evidence_ref && <p>证据引用：{detail.disposition_evidence_ref}</p>}</div>
        {!actions.length && <p className="sys-note">当前状态或权限不允许进一步处置。</p>}
        {!!actions.length && <form className="sys-stack" onSubmit={submit}><fieldset disabled={busy || blocked || uncertain} className="sys-fieldset">
          <Select label="处理方式" value={selectedAction} onChange={e => setAction(e.target.value as Action)} options={actions.map(a => ({ value: a, label: labels[a] }))} />
          {selectedAction !== 'ack' && <><Textarea label="实际处置结论" required maxLength={2048} value={conclusion} onChange={e => setConclusion(e.target.value)} /><TextField label="证据引用" required maxLength={512} value={evidence} onChange={e => setEvidence(e.target.value)} /><p className="sys-note">填写真实检测报告、工单或已有记录的可核验引用。此处不上传文件，也不会自动生成证据；不要填写虚构编号。</p></>}
        </fieldset><div className="sys-actions"><Button variant="primary" type="submit" disabled={busy || blocked}>{busy ? '正在保存…' : uncertain ? '按原内容重试' : labels[selectedAction]}</Button></div></form>}
      </>}
    </div>
  </Drawer>
}
