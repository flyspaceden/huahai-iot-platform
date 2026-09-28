import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import './command-disease-preview.css'

type Rule = { id: string; label: string; status: string; detail: string; source?: { id?: string; title?: string; clause?: string } }
type Signal = { id: string; title: string; level: string; reason: string; task?: string; probability?: number | null }
type Event = { id: string; status: string; severity?: string; detail?: string; ack?: unknown }
type Metric = { key: string; label: string; unit: string; value: number | null; quality: string }
type DemoState = {
  scenario: { id: string; label: string }
  sector: 'aquaculture' | 'plant'
  host: string
  step: number
  seed: number
  source_type: string
  data_truth: string
  metrics: Metric[]
  rules: Rule[]
  signals: Signal[]
  events: Event[]
  tasks?: { id: string; text: string; status: string }[]
}
type DemoEnvelope = {
  station_id?: string
  source_type: string
  data_truth: string
  states: Partial<Record<'aquaculture' | 'plant', { version: number; snapshot: DemoState }>>
}

const localEnabled = import.meta.env.VITE_DISEASE_DEMO_PREVIEW === '1'
const remoteFeatureEnabled = import.meta.env.VITE_DISEASE_DEMO_ENABLED === '1'
const sectorName = (value: string) => value === 'plant' ? '种植' : '水产'
function verifyState(value: DemoState) {
  if (value.source_type !== 'TEST_GENERATOR' || value.data_truth !== 'TEST_ONLY'
    || !value.scenario || !Array.isArray(value.rules) || !Array.isArray(value.signals)
    || !Array.isArray(value.events) || !Array.isArray(value.metrics)) throw new Error('演示数据来源或格式无效')
  return value
}
function verifyEnvelope(value: DemoEnvelope) {
  if (value.source_type !== 'TEST_GENERATOR' || value.data_truth !== 'TEST_ONLY' || !value.states) {
    throw new Error('演示数据来源或格式无效')
  }
  for (const sector of ['aquaculture', 'plant'] as const) {
    const state = value.states[sector]?.snapshot
    if (state) verifyState(state)
  }
  return value
}
function localEnvelope(state: DemoState): DemoEnvelope {
  verifyState(state)
  return { source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', states: { [state.sector]: { version: 0, snapshot: state } } }
}

export default function CommandDiseasePreview({ stationId, enabled = true, previewEnabled, remoteEnabled }: {
  stationId?: string
  enabled?: boolean
  previewEnabled?: boolean
  remoteEnabled?: boolean
}) {
  const isLocal = ['127.0.0.1', 'localhost'].includes(location.hostname)
  const localPreview = enabled && (previewEnabled ?? localEnabled) && isLocal
  const allowRemote = remoteEnabled ?? remoteFeatureEnabled
  const remotePreview = enabled && !isLocal && allowRemote && adminApi.mode === 'api' && Boolean(stationId)
  const [current, setCurrent] = useState<DemoEnvelope | null>(null)
  const [error, setError] = useState('')
  const dialog = useRef<HTMLDialogElement>(null)
  const opener = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (!localPreview && !remotePreview) return
    let active = true
    const read = async () => {
      if (document.hidden) return
      try {
        let next: DemoEnvelope
        if (remotePreview && stationId) {
          next = verifyEnvelope(await adminApi.read<DemoEnvelope>(`/disease-demo?station_id=${encodeURIComponent(stationId)}`))
        } else {
          const response = await fetch('/disease-preview/api/state', { cache: 'no-store' })
          if (!response.ok) throw new Error('本地演示服务暂不可用')
          next = localEnvelope(await response.json() as DemoState)
        }
        if (active) { setCurrent(next); setError('') }
      } catch (reason) {
        if (active) {
          setCurrent(null)
          setError(reason instanceof Error ? reason.message : '演示数据暂不可用')
        }
      }
    }
    void read()
    const timer = setInterval(() => { void read() }, remotePreview ? 15000 : 5000)
    return () => { active = false; clearInterval(timer) }
  }, [localPreview, remotePreview, stationId])

  if (!localPreview && !remotePreview) return null
  const states = (['aquaculture', 'plant'] as const)
    .map(sector => current?.states[sector]?.snapshot)
    .filter((state): state is DemoState => Boolean(state))
  const activeCount = states.reduce((count, state) => count + state.events.filter(event => event.status === 'OPEN').length, 0)
  const breaches = states.flatMap(state => state.rules.filter(rule => rule.status === 'breach'))
  const critical = states.some(state => state.events.some(event => event.status === 'OPEN' && event.severity === '严重预警' && !event.ack))
  const risk = critical ? 'critical' : breaches.length ? 'warning' : 'none'

  return <section className="command-disease-preview" data-risk={risk} aria-label="水产与种植病害预警演示">
    <header><strong>水产与种植病害预警</strong><span>独立演示</span></header>
    {states.length ? <>
      {states.map(state => {
        const alerts = state.rules.filter(rule => rule.status === 'breach')
        const signals = state.signals.filter(signal => ['high', 'watch', 'insufficient'].includes(signal.level))
        return <article className="command-disease-sector" key={state.sector}>
          <div className="command-disease-sector-title"><b>{sectorName(state.sector)}</b><span>{state.scenario.label} · 第{state.step}小时</span></div>
          {alerts.slice(0, 1).map(rule => <p className="command-disease-rule" key={rule.id}>{rule.detail}</p>)}
          {signals.slice(0, 1).map(signal => <p className="command-disease-signal" key={signal.id}>{signal.title}：{signal.level === 'high' ? '建议调查' : signal.level === 'watch' ? '环境线索' : '证据不足'}</p>)}
          {!alerts.length && !signals.length && <p>当前演示场景暂无越界或病害线索。</p>}
        </article>
      })}
      <p className="command-disease-open-count">{activeCount} 项演示事件待处理</p>
    </> : <p>{error || '正在读取演示状态…'}</p>}
    <small>TEST_ONLY 模拟数据，不代表当前基地现场；不计入本站待处置数。</small>
    <button ref={opener} type="button" disabled={!states.length} onClick={() => dialog.current?.showModal()}>查看预警详情</button>
    <dialog ref={dialog} className="command-disease-dialog" onClose={() => opener.current?.focus()} aria-label="水产与种植病害预警演示">
      <header><strong>病害预警演示详情</strong><span>测试数据</span><button type="button" onClick={() => dialog.current?.close()}>返回大屏</button></header>
      <div className="command-disease-details">
        {states.map(state => <section key={state.sector}>
          <h3>{sectorName(state.sector)} · {state.scenario.label} · 第{state.step}小时</h3>
          <p className="command-disease-provenance">演示宿主：{state.host} · 来源 TEST_GENERATOR · 标记 TEST_ONLY · 风险概率未校准，不显示为感染概率</p>
          <h4>模拟环境指标</h4>
          <ul>{state.metrics.map(metric => <li key={metric.key}>{metric.label}：{metric.value ?? '数据不足'} {metric.unit} · {metric.quality === 'GOOD' ? '演示有效读数' : `质量 ${metric.quality}`}</li>)}</ul>
          <h4>国家标准条款检查</h4>
          <ul>{state.rules.map(rule => <li key={rule.id}>{rule.label}：{rule.status === 'breach' ? '越界' : rule.status === 'pass' ? '本条款符合' : '数据不足'} · {rule.detail}{rule.source?.id ? `（${rule.source.id} ${rule.source.clause ?? ''}）` : ''}</li>)}</ul>
          <h4>病害环境线索</h4>
          <ul>{state.signals.map(signal => <li key={signal.id}>{signal.title}：{signal.level === 'high' ? '建议调查' : signal.level === 'watch' ? '环境线索' : signal.level === 'insufficient' ? '证据不足' : '线索较低'} · {signal.reason} · 概率：未校准</li>)}</ul>
          <h4>演示事件与巡检</h4>
          <ul>{state.events.map(event => <li key={event.id}>{event.severity ?? '演示事件'} · {event.status === 'OPEN' ? '待处理' : '已恢复'} · {event.detail ?? event.id}</li>)}</ul>
          {state.tasks?.length ? <ul>{state.tasks.map(task => <li key={task.id}>巡检任务：{task.text} · {task.status === 'DONE' ? '已完成' : '待完成'}</li>)}</ul> : null}
        </section>)}
      </div>
    </dialog>
  </section>
}
