import Identifier from './Identifier'
import { uiError } from './uiError'
import { useContext, useEffect, useState } from 'react'
import { adminApi } from './api'
import { PermissionContext } from './PermissionContext'
import { operationAllowed } from './functionPermissions'
import type { AuthenticatedUser } from './types'
import './disease-workbench.css'

export type DemoSector = 'aquaculture' | 'plant'
export type DemoScenario = { id: string; sector: DemoSector; label: string; summary: string }
type Source = { id?: string; label?: string; clause?: string; note?: string; url?: string }
export type DemoMetric = { key: string; label: string; unit: string; value: number | null; quality: string }
export type DemoRule = { id: string; label: string; status: string; detail: string; source?: Source }
export type DemoSignal = { id: string; title: string; level: string; reason: string; source?: Source; probability?: number | null }
export type DemoEvent = {
  id: string; label?: string; status: string; severity?: string; detail?: string
  first_seen_at?: string; ack?: { note?: string; at?: string } | null
}
export type DemoTask = { id: string; text: string; status: string; event_id?: string; note?: string }
type TraceRow = { at: string; values: Record<string, number | null>; quality?: Record<string, string> }
type AuditRow = { at?: string; type?: string; label?: string; note?: string; event_id?: string; task_id?: string }
export type DemoState = {
  run_id?: string
  scenario: DemoScenario
  sector: DemoSector
  host: string
  unit?: string
  step: number
  max_step?: number
  seed: number
  observed_at?: string
  source_type: string
  data_truth: string
  pathogen_evidence?: string
  parasite_evidence?: string
  metrics: DemoMetric[]
  rules: DemoRule[]
  signals: DemoSignal[]
  events: DemoEvent[]
  tasks?: DemoTask[]
  trace?: TraceRow[]
  audit?: AuditRow[]
  scope_note?: string
  simulation_note?: string
}
export type DemoEnvelope = {
  station_id?: string
  source_type: string
  data_truth: string
  scenarios?: DemoScenario[]
  states: Partial<Record<DemoSector, { version: number; snapshot: DemoState }>>
}
type WriteResult = { station_id: string; sector: DemoSector; version: number; snapshot: DemoState }
type Operation = 'reset' | 'advance' | 'ack' | 'complete-task'

const statusNames: Record<string, string> = {
  pass: '符合此条款', breach: '条款不符合', insufficient: '数据不足',
  high: '建议调查', watch: '关注', low: '线索较低',
}
const sectors: DemoSector[] = ['aquaculture', 'plant']
const sectorName = (sector: DemoSector) => sector === 'aquaculture' ? '水产养殖' : '作物种植'
const timeLabel = (value?: string) => value && value.length >= 16 ? value.slice(5, 16).replace('T', ' ') : '—'
const safeUrl = (value?: string) => {
  if (!value) return ''
  try {
    const url = new URL(value)
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : ''
  } catch { return '' }
}

export function verifyDemoState(value: DemoState): DemoState {
  if (value.source_type !== 'TEST_GENERATOR' || value.data_truth !== 'TEST_ONLY'
    || !value.scenario || !sectors.includes(value.sector)
    || !Array.isArray(value.metrics) || !Array.isArray(value.rules)
    || !Array.isArray(value.signals) || !Array.isArray(value.events)
    || !Number.isInteger(value.step) || !Number.isInteger(value.seed)) {
    throw new Error('演示数据来源或格式无效')
  }
  return value
}

export function verifyDemoEnvelope(value: DemoEnvelope, stationId?: string): DemoEnvelope {
  if (value.source_type !== 'TEST_GENERATOR' || value.data_truth !== 'TEST_ONLY'
    || !value.states || typeof value.states !== 'object'
    || (stationId && value.station_id !== stationId)
    || (value.scenarios !== undefined && !Array.isArray(value.scenarios))) {
    throw new Error('演示数据来源、基地范围或格式无效')
  }
  for (const sector of sectors) {
    const stored = value.states[sector]
    if (stored) {
      if (!Number.isInteger(stored.version) || stored.version < 0
        || verifyDemoState(stored.snapshot).sector !== sector) throw new Error('演示板块或版本无效')
    }
  }
  return value
}

function TraceChart({ state }: { state: DemoState }) {
  const rows = state.trace ?? []
  const water = state.sector === 'aquaculture'
  const key = water ? 'do' : 'leaf_wet_hours'
  const label = water ? '溶解氧' : '叶面湿润时长'
  const unit = water ? 'mg/L' : '小时'
  const threshold = water ? 5 : 6
  const upper = water ? 8 : 10
  const width = 680, height = 173, left = 38, right = 12, top = 16, bottom = 29
  const innerWidth = width - left - right, innerHeight = height - top - bottom
  const x = (index: number) => left + (rows.length <= 1 ? 0 : index * innerWidth / (rows.length - 1))
  const y = (value: number) => top + (upper - Math.max(0, Math.min(upper, value))) * innerHeight / upper
  const segments: string[] = []
  let points: string[] = []
  rows.forEach((row, index) => {
    const value = row.quality?.[key] && row.quality[key] !== 'GOOD' ? null : row.values[key]
    if (typeof value !== 'number' || !Number.isFinite(value)) {
      if (points.length) segments.push(points.join(' '))
      points = []
    } else points.push(x(index) + ',' + y(value))
  })
  if (points.length) segments.push(points.join(' '))
  const tickIndices = [...new Set([0, Math.floor((rows.length - 1) / 2), rows.length - 1])].filter(index => index >= 0)
  return <>
    <div className="section-heading"><div><h2>时间曲线</h2><p className="section-caption">{label}（{unit}） · {water ? '国标 5 mg/L 参考线；24小时要求另见下方' : '6小时为本 DEMO 暖湿观察假设'}</p></div><span className="time-basis">最新 30 个小时样本</span></div>
    <div className="chart-wrap">{rows.length ? <svg role="img" aria-label={label + '过去' + rows.length + '小时曲线'} viewBox={'0 0 ' + width + ' ' + height} preserveAspectRatio="none">
      <line x1={left} x2={width - right} y1={y(0)} y2={y(0)} stroke="var(--line)" />
      <text x="0" y={top + 4}>{upper}</text><text x="9" y={y(0)}>0</text>
      <line x1={left} x2={width - right} y1={y(threshold)} y2={y(threshold)} stroke="var(--amber)" strokeWidth="1.1" strokeDasharray="5 5" />
      <text x={width - right} y={y(threshold) - 6} textAnchor="end">{threshold}</text>
      {segments.map((segment, index) => <polyline key={index} fill="none" stroke="var(--teal)" strokeWidth="2.8" strokeLinecap="round" strokeLinejoin="round" points={segment} />)}
      {tickIndices.map(index => <text key={index} x={x(index)} y={height - 5} textAnchor={index === 0 ? 'start' : index === rows.length - 1 ? 'end' : 'middle'}>{timeLabel(rows[index].at)}</text>)}
    </svg> : <p className="empty-copy">暂无曲线样本。</p>}</div>
  </>
}

export default function DiseaseDemoWorkbench({ current, stationId, localPreview, onChange, readError = '' }: {
  current: DemoEnvelope | null
  stationId?: string
  localPreview: boolean
  onChange: (value: DemoEnvelope) => void
  readError?: string
}) {
  const [sector, setSector] = useState<DemoSector>(current?.states.aquaculture ? 'aquaculture' : current?.states.plant ? 'plant' : 'aquaculture')
  const [scenarioId, setScenarioId] = useState('')
  const [seed, setSeed] = useState('42')
  const [busy, setBusy] = useState(false)
  const [playing, setPlaying] = useState(false)
  const access = useContext(PermissionContext)
  const [session, setSession] = useState<AuthenticatedUser | null>()
  const [error, setError] = useState('')
  const [notes, setNotes] = useState<Record<string, string>>({})
  const scenarios = current?.scenarios ?? []
  const state = current?.states[sector]?.snapshot
  const available = scenarios.filter(item => item.sector === sector)
  const selectedScenario = available.find(item => item.id === scenarioId)
  const canPerform = (operation: Operation, targetSector = sector) => localPreview || operationAllowed(access ?? session?.functionAccess, '/disease-demo/' + encodeURIComponent(stationId ?? '') + '/' + targetSector + '/' + operation, 'POST', session?.roles.some(role => role === 'PLATFORM_SUPER_ADMIN' || role === 'ORG_ADMIN') ?? false)
  const canControl = canPerform('reset'), canAdvance = canPerform('advance')
  const permission = !localPreview && session === undefined && !access?.route_permissions ? 'checking' : ['reset', 'advance', 'ack', 'complete-task'].some(operation => canPerform(operation as Operation)) ? 'write' : 'read'
  const maxStep = state?.max_step ?? 36

  useEffect(() => {
    if (localPreview) return
    let active = true
    setSession(undefined)
    void adminApi.restoreSession().then(user => {
      if (active) setSession(user)
    }).catch(() => { if (active) setSession(null) })
    return () => { active = false }
  }, [localPreview, stationId])

  useEffect(() => {
    const next = current?.states[sector]?.snapshot
    if (next) { setScenarioId(next.scenario.id); setSeed(String(next.seed)) }
    else setScenarioId(available[0]?.id ?? '')
  }, [sector, state?.run_id, available.length])

  const perform = async (operation: Operation, body: Record<string, unknown>, targetSector = sector) => {
    if (busy || !canPerform(operation, targetSector)) return
    setBusy(true); setError('')
    try {
      if (localPreview) {
        const path = operation === 'ack' ? '/events/' + encodeURIComponent(String(body.event_id)) + '/ack'
          : operation === 'complete-task' ? '/tasks/' + encodeURIComponent(String(body.task_id)) + '/complete'
            : '/' + operation
        const response = await fetch('/disease-preview/api' + path, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
        })
        if (!response.ok) throw new Error('本地演示服务返回 ' + response.status)
        const next = verifyDemoState(await response.json() as DemoState)
        onChange({
          source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY',
          scenarios, states: { ...current?.states, [next.sector]: { version: 0, snapshot: next } },
        })
      } else {
        if (!stationId || !current) throw new Error('基地演示范围尚未加载')
        const stored = current.states[targetSector]
        if (!stored) throw new Error('该板块演示状态尚未加载')
        const value = await adminApi.mutate<WriteResult>(
          '/disease-demo/' + encodeURIComponent(stationId) + '/' + targetSector + '/' + operation,
          'POST', body, { version: stored.version },
        )
        if (value.station_id !== stationId || value.sector !== targetSector
          || !Number.isInteger(value.version) || value.version <= stored.version) throw new Error('演示响应范围或版本无效')
        const next = verifyDemoState(value.snapshot)
        onChange({ ...current, states: { ...current.states, [targetSector]: { version: value.version, snapshot: next } } })
      }
    } catch (reason) {
      setPlaying(false)
      setError(uiError(reason, '演示操作未完成'))
    } finally { setBusy(false) }
  }

  useEffect(() => {
    if (!playing || busy || !canAdvance || !state || state.step >= maxStep) return
    const timer = setTimeout(() => { void perform('advance', { steps: 1 }) }, 1300)
    return () => clearTimeout(timer)
  }, [playing, busy, canAdvance, sector, state?.step, current?.states[sector]?.version])

  const selectSector = (next: DemoSector) => {
    if (next === sector) return
    setPlaying(false); setSector(next); setError('')
    if (localPreview && !current?.states[next] && canControl) {
      const first = scenarios.find(item => item.sector === next)
      if (first) void perform('reset', { scenario_id: first.id, seed: 42 }, next)
    }
  }
  const reset = () => {
    const value = Number(seed)
    if (!selectedScenario || !Number.isSafeInteger(value) || value < 0 || value > 1_000_000) {
      setError('请选择场景，并将随机种子设为 0 到 1000000 之间的整数。')
      return
    }
    setPlaying(false)
    void perform('reset', { scenario_id: selectedScenario.id, seed: value })
  }
  const advance = (steps: number) => {
    if (state && state.step < maxStep) void perform('advance', { steps: Math.min(steps, maxStep - state.step) })
  }
  const noteAction = (operation: 'ack' | 'complete-task', id: string) => {
    const note = (notes[id] ?? '').trim()
    if (note.length < 2) { setError('请至少填写两个字的巡检说明。'); return }
    void perform(operation, operation === 'ack' ? { event_id: id, note } : { task_id: id, note })
  }
  const exportRun = () => {
    if (!state) return
    const raw = JSON.stringify({ station_id: stationId ?? 'local', source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', snapshot: state }, null, 2)
    const url = URL.createObjectURL(new Blob([raw], { type: 'application/json;charset=utf-8' }))
    const link = document.createElement('a')
    link.href = url
    link.download = 'huahai-disease-demo-' + sector + '-' + (state.run_id ?? state.step) + '.json'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const openEvents = state?.events.filter(item => item.status === 'OPEN') ?? []
  const breached = state?.rules.some(item => item.status === 'breach') ?? false
  const insufficient = state?.rules.some(item => item.status === 'insufficient')
    || state?.signals.some(item => item.level === 'insufficient')
  const high = state?.signals.some(item => item.level === 'high')
  const watch = state?.signals.some(item => item.level === 'watch')
  const stateLabel = breached ? '标准条款不符合' : high ? '病害线索需调查'
    : insufficient ? '数据不足' : watch ? '关注环境线索' : '本轮规则正常'
  const unverified = state?.metrics.filter(item => item.quality !== 'GOOD').length ?? 0
  const evidenceDetected = state?.pathogen_evidence === 'detected' || state?.parasite_evidence === 'detected'

  return <div className="disease-workbench">
    <div className="app-shell">
      <header className="masthead">
        <div className="identity"><span className="brand-mark" aria-hidden="true">华</span><span><strong>华海农科</strong><small>基地病害预警演示台</small></span></div>
        <div className="simulation-label"><span className="dot" aria-hidden="true" />模拟数据 · {localPreview ? '本地演示' : '仅测试'}</div>
        <button className="export-link" type="button" disabled={!state} onClick={exportRun}>导出本次回放</button>
      </header>
      <div className="body-layout">
        <aside className="control-shelf" aria-label="演示控制">
          <p className="shelf-title">业务板块</p>
          <div className="sector-switch" role="group" aria-label="选择业务板块">
            {sectors.map(item => <button key={item} className={'sector-button' + (sector === item ? ' active' : '')} type="button" aria-pressed={sector === item} onClick={() => selectSector(item)}>{sectorName(item)}</button>)}
          </div>
          <div className="shelf-divider" />
          <label className="field-label" htmlFor="disease-scenario-select">演示场景</label>
          <select id="disease-scenario-select" value={scenarioId} onChange={event => setScenarioId(event.target.value)}>
            {available.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
          </select>
          <p className="scenario-summary">{selectedScenario?.summary ?? ''}</p>
          <label className="field-label" htmlFor="disease-seed-input">随机种子</label>
          <input id="disease-seed-input" type="number" value={seed} min="0" max="1000000" step="1" onChange={event => setSeed(event.target.value)} />
          <button className="solid-button" type="button" disabled={!canControl || busy || !selectedScenario} onClick={reset}>载入并重置场景</button>
          <div className="shelf-divider" />
          <p className="field-label">回放时钟</p>
          <div className="time-reading"><strong>第 {state?.step ?? 0} 小时</strong><span>演示时间 {timeLabel(state?.observed_at)}</span></div>
          <div className="play-controls"><button type="button" disabled={!canAdvance || busy || !state || state.step >= maxStep} onClick={() => advance(1)}>前进 1 小时</button><button type="button" disabled={!canAdvance || busy || !state || state.step >= maxStep} onClick={() => advance(8)}>前进 8 小时</button></div>
          <button className="outline-button" type="button" disabled={!canAdvance || busy || !state || state.step >= maxStep} onClick={() => setPlaying(value => !value)}>{playing ? '暂停播放' : '自动播放'}</button>
          {permission === 'read' && <p className="helper-copy">当前账户只读；操作测试演练回放需获对应基地操作权限。</p>}
          {permission === 'checking' && <p className="helper-copy">正在核验演示控制权限…</p>}
          <p className="helper-copy">同一场景和随机种子可重复回放。每个模拟读数代表随后一小时的假设状态。</p>
        </aside>

        <div className="workbench-main">
          {state ? <>
            <section className="overview-strip" aria-label="当前单元概况">
              <div><p className="overline">{sectorName(sector)}</p><h1>{state.unit ?? (sector === 'aquaculture' ? '演示池塘 1' : '演示温室 1')}</h1><p className="subcopy">{state.host} · {state.scenario.label}</p></div>
              <div className={'overview-state' + (breached || high ? ' breach' : insufficient ? ' insufficient' : '')}><span className="status-label">当前处理</span><strong>{stateLabel}</strong><span>{openEvents.length} 条进行中事件 · 病原证据 {evidenceDetected ? '模拟检出' : '未检测'}</span></div>
            </section>
            {(error || readError) && <div className="error-banner" role="alert">{error || readError}</div>}
            <section className="signal-section" aria-label="本小时观测">
              <div className="section-heading"><h2>本小时观测</h2><span>{unverified ? unverified + ' 项读数待复核' : state.metrics.length + ' 项测试读数已接收'}</span></div>
              <div className={'metric-grid ' + sector}>{state.metrics.map(item => <div className={'metric' + (item.quality !== 'GOOD' ? ' bad' : '')} key={item.key}><small>{item.label}</small><strong>{item.value ?? '—'}</strong><span className="unit">{item.unit}</span>{item.quality !== 'GOOD' && <span className="quality">数据质量 {item.quality}</span>}</div>)}</div>
            </section>
            <section className="trace-section"><TraceChart state={state} /></section>
            <section className="rule-section" aria-label="标准规则">
              <div className="section-heading"><div><h2>标准规则</h2><p className="section-caption">仅展示本演练已核对的部分条款</p></div></div>
              <div className="rule-list">{state.rules.map(rule => <article className={'rule-row ' + rule.status} key={rule.id}><div><span className="state-chip">{Object.hasOwn(statusNames, rule.status) ? statusNames[rule.status] : '状态待核对'}</span><h3>{rule.label}</h3><small><Identifier value={String(rule.source?.id??'—')}/> · {rule.source?.clause}</small></div><div><p>{rule.detail}</p>{safeUrl(rule.source?.url) && <a href={safeUrl(rule.source?.url)} target="_blank" rel="noopener noreferrer">核对标准原文</a>}</div></article>)}</div>
              <p className="section-footnote">{state.scope_note} {state.simulation_note}</p>
            </section>
            <section className="model-section" aria-label="病害环境线索">
              <div className="section-heading"><div><h2>病害环境线索</h2><p className="section-caption">模型输出风险等级与依据，暂无真实基地发病概率</p></div></div>
              <div className="signal-list">{state.signals.map(signal => <article className={'signal-row ' + signal.level} key={signal.id}><div><span className="state-chip">{statusNames[signal.level] ?? signal.level}</span><h3>{signal.title}</h3><small>{signal.source?.label}</small></div><div><p>{signal.reason}</p><p className="section-caption">概率：未校准。{signal.source?.note}</p>{safeUrl(signal.source?.url) && <a href={safeUrl(signal.source?.url)} target="_blank" rel="noopener noreferrer">查看研究依据</a>}</div></article>)}</div>
            </section>
          </> : <div className="error-banner" role="status">{error || readError || '正在读取 TEST_ONLY 演示状态…'}</div>}
        </div>

        <aside className="incident-rail" aria-label="事件与巡检">
          <div className="rail-heading"><p className="overline">值班工作</p><h2>事件与巡检</h2><span>{openEvents.length} 条待处理 · 共 {state?.events.length ?? 0} 条记录</span></div>
          <div className="event-list">{state?.events.length ? [...state.events].reverse().map(item => <article className={'event' + (item.status === 'RESOLVED' ? ' resolved' : '')} key={item.id}><header><strong>{item.label ?? item.id}</strong><small>{item.status === 'OPEN' ? '进行中' : '已恢复'}</small></header><p>{item.detail}</p><time>开始 {timeLabel(item.first_seen_at)} · {item.severity}</time>{item.ack ? <p>已确认：{item.ack.note}</p> : item.status === 'OPEN' ? <><label htmlFor={'ack-' + item.id}>巡检说明</label><input id={'ack-' + item.id} maxLength={500} placeholder="例如：已复核仪表读数" value={notes[item.id] ?? ''} onChange={event => setNotes(value => ({ ...value, [item.id]: event.target.value }))} /><button type="button" disabled={!canPerform('ack') || busy} onClick={() => noteAction('ack', item.id)}>确认事件</button></> : null}</article>) : <p className="empty-copy">当前没有事件。选择异常场景并推进时钟可查看预警流程。</p>}</div>
          <div className="rail-divider" />
          <h3>巡检任务</h3>
          <div className="task-list">{state?.tasks?.length ? [...state.tasks].reverse().map(item => <article className="task" key={item.id}><strong>{item.text}</strong><p>{item.status === 'DONE' ? '已完成：' + (item.note ?? '') : '待完成 · 关联事件 ' + (item.event_id ?? '—')}</p>{item.status === 'OPEN' && <><label htmlFor={'task-note-' + item.id}>处理结果</label><input id={'task-note-' + item.id} maxLength={500} placeholder="记录复测或采样情况" value={notes[item.id] ?? ''} onChange={event => setNotes(value => ({ ...value, [item.id]: event.target.value }))} /><button type="button" disabled={!canPerform('complete-task') || busy} onClick={() => noteAction('complete-task', item.id)}>完成任务</button></>}</article>) : <p className="empty-copy">预警出现时，复核或采样任务会列在这里。</p>}</div>
          <div className="rail-divider" />
          <details className="audit-details"><summary>操作与状态记录</summary><ol>{state?.audit?.length ? [...state.audit].reverse().map((row, index) => <li key={index}>{timeLabel(row.at)} · {row.type} · {row.label ?? row.note ?? row.event_id ?? row.task_id}</li>) : <li>场景尚无事件。</li>}</ol></details>
        </aside>
      </div>
      <footer className="site-footer"><span>测试生成数据 · 不连接真实设备和正式通知</span><span>标准符合性与病害线索分别评价</span></footer>
    </div>
  </div>
}
