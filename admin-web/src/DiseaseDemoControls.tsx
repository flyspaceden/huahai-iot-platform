import { usePermissionCheck } from './PermissionContext'
import { useEffect, useMemo, useState } from 'react'
import { adminApi } from './api'
import './disease-demo-controls.css'

type Sector = 'aquaculture' | 'plant'
type Scenario = { id: string; sector: Sector; label: string; summary: string }
type State = {
  scenario: Scenario
  sector: Sector
  step: number
  max_step: number
  seed: number
  source_type: string
  data_truth: string
  events: { status: string }[]
  rules: { id: string; label: string; status: string; detail: string }[]
  signals: { id: string; title: string; level: string; reason: string }[]
}
type Stored = { version: number; snapshot: State }
type Snapshot = { station_id: string; source_type: string; data_truth: string; scenarios: Scenario[]; states: Partial<Record<Sector, Stored>> }

const base = '/disease-preview/api'
async function localRequest<T>(path: string, body?: object): Promise<T> {
  const response = await fetch(`${base}${path}`, {
    method: body ? 'POST' : 'GET',
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!response.ok) throw new Error(`演示服务返回 ${response.status}`)
  return response.json() as Promise<T>
}
function verifiedState(value: State): State {
  if (value.source_type !== 'TEST_GENERATOR' || value.data_truth !== 'TEST_ONLY' || !value.scenario
    || !Array.isArray(value.events) || !Array.isArray(value.rules) || !Array.isArray(value.signals)) {
    throw new Error('演示数据来源或格式无效')
  }
  return value
}
function verifiedSnapshot(value: Snapshot, stationId: string): Snapshot {
  if (value.station_id !== stationId || value.source_type !== 'TEST_GENERATOR' || value.data_truth !== 'TEST_ONLY'
    || !Array.isArray(value.scenarios) || !value.states || typeof value.states !== 'object') {
    throw new Error('演示数据来源、基地范围或格式无效')
  }
  for (const item of Object.values(value.states)) if (item) verifiedState(item.snapshot)
  return value
}

export default function DiseaseDemoControls({ stationId, roles = [] }: { stationId?: string; roles?: string[] }) {
  const localMode = !stationId && ['localhost', '127.0.0.1'].includes(window.location.hostname)
  const apiMode = Boolean(stationId) && adminApi.mode === 'api'
  const permission = usePermissionCheck()
  const [scenarios, setScenarios] = useState<Scenario[]>([])
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [localState, setLocalState] = useState<State | null>(null)
  const [selected, setSelected] = useState('water_baseline')
  const [seed, setSeed] = useState('42')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const selectedScenario = scenarios.find(item => item.id === selected)
  const sector: Sector = localMode ? (localState?.scenario.sector ?? selectedScenario?.sector ?? 'aquaculture')
    : (selectedScenario?.sector ?? 'aquaculture')
  const canControl = localMode || permission(`/disease-demo/${stationId}/${sector}/reset`, 'POST', roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN'].includes(role)))
  const stored = snapshot?.states[sector]
  const state = localMode ? localState : stored?.snapshot ?? null
  const version = localMode ? 0 : stored?.version ?? 0
  const active = state?.events.filter(item => item.status === 'OPEN').length ?? 0

  useEffect(() => {
    let activeRequest = true
    const load = async () => {
      setError('')
      try {
        if (apiMode && stationId) {
          const value = verifiedSnapshot(await adminApi.read<Snapshot>(`/disease-demo?station_id=${encodeURIComponent(stationId)}`), stationId)
          if (!activeRequest) return
          setSnapshot(value)
          setScenarios(value.scenarios)
          const current = value.states.aquaculture?.snapshot ?? value.states.plant?.snapshot
          if (current) { setSelected(current.scenario.id); setSeed(String(current.seed)) }
        } else if (localMode) {
          const [list, current] = await Promise.all([
            localRequest<{ scenarios: Scenario[] }>('/scenarios'),
            localRequest<State>('/state'),
          ])
          const next = verifiedState(current)
          if (!activeRequest) return
          setScenarios(list.scenarios)
          setLocalState(next)
          setSelected(next.scenario.id)
          setSeed(String(next.seed))
        }
      } catch (reason) {
        if (activeRequest) setError(reason instanceof Error ? reason.message : '演示服务不可用')
      }
    }
    void load()
    return () => { activeRequest = false }
  }, [apiMode, localMode, stationId])

  const change = async (action: 'reset' | 'advance', body: object) => {
    if (busy || !selectedScenario) return
    setBusy(true); setError('')
    try {
      if (localMode) {
        const path = action === 'reset' ? '/reset' : '/advance'
        setLocalState(verifiedState(await localRequest<State>(path, body)))
      } else if (apiMode && stationId) {
        const next = await adminApi.mutate<{ station_id: string; sector: Sector; version: number; snapshot: State }>(
          `/disease-demo/${encodeURIComponent(stationId)}/${sector}/${action}`,
          'POST', body as Record<string, unknown>, { version, idempotencyKey: crypto.randomUUID() },
        )
        if (next.station_id !== stationId || next.sector !== sector || next.snapshot.source_type !== 'TEST_GENERATOR'
          || next.snapshot.data_truth !== 'TEST_ONLY') throw new Error('服务器返回的演示范围或来源无效')
        setSnapshot(current => current ? {
          ...current,
          states: { ...current.states, [sector]: { version: next.version, snapshot: verifiedState(next.snapshot) } },
        } : current)
        setSelected(next.snapshot.scenario.id)
        setSeed(String(next.snapshot.seed))
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '操作未完成')
    } finally { setBusy(false) }
  }

  const start = () => {
    const value = Number(seed)
    if (!Number.isSafeInteger(value) || value < 0 || value > 1_000_000) { setError('随机种子须为0到1000000之间的整数'); return }
    void change('reset', { scenario_id: selected, seed: value })
  }
  const advance = (steps: number) => {
    if (!state || steps < 1) return
    void change('advance', { steps })
  }
  const viewUrl = useMemo(() => stationId
    ? `/screens/base/${encodeURIComponent(stationId)}`
    : 'http://127.0.0.1:4174/command-preview.html?scope=base', [stationId])

  return <section className="disease-demo-controls" aria-label="水产与种植病害预警演示控制">
    <header><div><h2>病害预警演示控制</h2><p>水产与种植分开回放；状态只写入 TEST_ONLY 演示记录，不进入真实告警或遥测。</p></div><span>TEST_ONLY</span></header>
    {error && <p role="alert">{error}</p>}
    <div className="disease-demo-controls-row">
      <label>演示场景<select value={selected} onChange={event => { setSelected(event.target.value); setError('') }}>
        {scenarios.map(item => <option key={item.id} value={item.id}>{item.sector === 'aquaculture' ? '水产' : '种植'} · {item.label}</option>)}
      </select></label>
      <label>随机种子<input type="number" value={seed} onChange={event => setSeed(event.target.value)} min="0" max="1000000" /></label>
      <button type="button" disabled={busy || !canControl || !selectedScenario} onClick={start}>载入场景</button>
      <button type="button" disabled={busy || !canControl || !state || state.step >= state.max_step} onClick={() => advance(1)}>前进1小时</button>
      <button type="button" disabled={busy || !canControl || !state || state.step >= state.max_step} onClick={() => advance(Math.min(8, state!.max_step - state!.step))}>前进8小时</button>
    </div>
    {!canControl && <p>当前账户只读；只有平台管理员或机构管理员可以控制演示回放。</p>}
    {state ? <>
      <p role="status">{state.scenario.label} · {state.sector === 'plant' ? '种植' : '水产'}第{state.step}小时 · {active}项演示待处理 · 版本 {version}</p>
      <div className="disease-demo-control-results">
        <div><strong>国家标准条款检查</strong>{state.rules.map(item => <p key={item.id}>{item.label}：{item.status === 'breach' ? '越界' : item.status === 'pass' ? '本条款符合' : '数据不足'} · {item.detail}</p>)}</div>
        <div><strong>病害环境线索</strong>{state.signals.map(item => <p key={item.id}>{item.title}：{item.level === 'high' ? '建议调查' : item.level === 'watch' ? '环境线索' : item.level === 'insufficient' ? '证据不足' : '线索较低'} · 概率未校准</p>)}</div>
      </div>
      <a href={viewUrl} target="_blank" rel="noopener noreferrer">查看新版大屏</a>
    </> : <p role="status">正在读取 TEST_ONLY 演示状态…</p>}
  </section>
}
