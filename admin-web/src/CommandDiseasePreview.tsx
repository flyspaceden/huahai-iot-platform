import { uiError } from './uiError'
import { channelIdentity, waterChannels } from './channelIdentity'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import DiseaseDemoWorkbench, {
  type DemoEnvelope, type DemoScenario, type DemoState,
  verifyDemoEnvelope, verifyDemoState,
} from './DiseaseDemoWorkbench'
import './command-disease-preview.css'
import WaterMonitorWorkbench, { useWaterMonitor } from './WaterMonitor'

const localEnabled = import.meta.env.VITE_DISEASE_DEMO_PREVIEW === '1'
const sectorName = (value: string) => value === 'plant' ? '种植' : '水产'

function localEnvelope(state: DemoState, scenarios: DemoScenario[]): DemoEnvelope {
  verifyDemoState(state)
  if (!Array.isArray(scenarios)) throw new Error('演示场景格式无效')
  return {
    source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', scenarios,
    states: { [state.sector]: { version: 0, snapshot: state } },
  }
}

function mergeEnvelope(previous: DemoEnvelope | null, next: DemoEnvelope): DemoEnvelope {
  if (!previous || previous.station_id !== next.station_id) return next
  const states = { ...next.states }
  for (const sector of ['aquaculture', 'plant'] as const) {
    const before = previous.states[sector], incoming = next.states[sector]
    if (before && incoming && (before.version > incoming.version
      || (before.version === incoming.version && before.snapshot.run_id === incoming.snapshot.run_id
        && before.snapshot.step > incoming.snapshot.step))) states[sector] = before
  }
  return { ...next, states }
}

export default function CommandDiseasePreview({ stationId, enabled = true, previewEnabled, remoteEnabled, deviceSource = true, waterMonitor }: {
  stationId?: string
  enabled?: boolean
  previewEnabled?: boolean
  remoteEnabled?: boolean
  waterMonitor?: ReturnType<typeof useWaterMonitor>
  deviceSource?: boolean
}) {
  const isLocal = ['127.0.0.1', 'localhost'].includes(location.hostname)
  const localPreview = enabled && (previewEnabled ?? localEnabled) && isLocal
  const remotePreview = enabled && !isLocal && (remoteEnabled ?? true)
    && adminApi.mode === 'api' && Boolean(stationId)
  const [current, setCurrent] = useState<DemoEnvelope | null>(null)
  const [error, setError] = useState('')
  const [opened, setOpened] = useState(false)
  const [mode, setMode] = useState<'real' | 'demo'>(isLocal || !deviceSource ? 'demo' : 'real')
  const fallbackWater = useWaterMonitor(stationId, !waterMonitor && remotePreview && deviceSource, 'screen')
  const real = waterMonitor ?? fallbackWater
  const dialog = useRef<HTMLDialogElement>(null)
  const opener = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    setCurrent(null)
    setError('')
    if (!localPreview && !remotePreview) return
    let active = true
    const read = async () => {
      if (document.hidden) return
      try {
        let next: DemoEnvelope
        if (remotePreview && stationId) {
          next = verifyDemoEnvelope(await adminApi.read<DemoEnvelope>(
            '/screen-overview/disease-demo?station_id=' + encodeURIComponent(stationId)), stationId)
        } else {
          const [stateResponse, scenarioResponse] = await Promise.all([
            fetch('/disease-preview/api/state', { cache: 'no-store' }),
            fetch('/disease-preview/api/scenarios', { cache: 'no-store' }),
          ])
          if (!stateResponse.ok || !scenarioResponse.ok) throw new Error('本地演示服务暂不可用')
          const state = await stateResponse.json() as DemoState
          const listing = await scenarioResponse.json() as { scenarios: DemoScenario[] }
          next = localEnvelope(state, listing.scenarios)
        }
        if (active) { setCurrent(previous => mergeEnvelope(previous, next)); setError('') }
      } catch (reason) {
        if (active) {
          setCurrent(null)
          setError(uiError(reason, '演示数据暂不可用'))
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
  const risk = mode === 'real' ? 'unknown' : critical ? 'critical' : breaches.length ? 'warning' : 'none'
  const openDialog = () => { setOpened(true); dialog.current?.showModal() }

  return <section className="command-disease-preview" data-risk={risk} aria-label={mode === 'real' ? '水体观测与历史' : '基地病害预警'}>
    <header><strong>{mode === 'real' ? '水体观测与历史' : '水产与种植病害预警'}</strong><span>{mode === 'real' ? '只读' : '独立演示'}</span></header>
    {remotePreview && deviceSource && <div className="water-mode-switch"><button type="button" aria-pressed={mode === 'real'} onClick={() => setMode('real')}>观测与历史</button><button type="button" aria-pressed={mode === 'demo'} onClick={() => setMode('demo')}>模拟回放</button></div>}
    {mode === 'real' ? <><p>{real.error || (real.snapshot?.readings.length ? real.snapshot.readings.map(row => `${channelIdentity(row, waterChannels(real.snapshot))} · ${row.label} ${row.value ?? '—'}${row.unit === '—' ? '' : row.unit}`).join(' · ') : real.snapshot ? '暂无原关联探头的可用观测' : '正在读取探头观测…')}</p><small>旧联调评价已停用；当前预警请在预警设置中查看。</small></> : <>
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
    </>}
    <button ref={opener} type="button" disabled={mode === 'demo' && !states.length} onClick={openDialog}>{mode === 'real' ? '查看观测与历史' : '查看预警详情'}</button>
    <dialog ref={dialog} className="command-disease-dialog" onClose={() => { setOpened(false); opener.current?.focus() }} aria-label={mode === 'real' ? '水体观测与历史' : '基地病害预警'}>
      <header><strong>{mode === 'real' ? '水体观测与历史' : '病害预警演示'}</strong><small className="command-disease-scroll-hint">{mode === 'real' ? '向下滚动查看保存记录 ↓' : '向下滚动查看完整规则 ↓'}</small><span>{mode === 'real' ? '只读' : '测试数据'}</span><button type="button" onClick={() => dialog.current?.close()}>返回大屏</button></header>
      {opened && mode === 'real' && stationId && <WaterMonitorWorkbench stationId={stationId} snapshot={real.snapshot} error={real.error} refresh={real.refresh}/>}
      {opened && mode === 'demo' && <DiseaseDemoWorkbench current={current} stationId={stationId} localPreview={localPreview}
        onChange={next => setCurrent(previous => mergeEnvelope(previous, verifyDemoEnvelope(next, remotePreview ? stationId : undefined)))}
        readError={error} />}
    </dialog>
  </section>
}
