import { useEffect, useState } from 'react'

type Scenario = { id: string; sector: 'aquaculture' | 'plant'; label: string; summary: string }
type State = { scenario: Scenario; step: number; max_step: number; seed: number; source_type: string; data_truth: string; events: { status: string }[]; rules: { label: string; status: string; detail: string }[]; signals: { title: string; level: string; reason: string }[] }
const base = '/disease-preview/api'
async function request<T>(path: string, body?: object): Promise<T> {
  const response = await fetch(`${base}${path}`, { method: body ? 'POST' : 'GET', headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined })
  if (!response.ok) throw new Error(`演示服务返回 ${response.status}`)
  return response.json() as Promise<T>
}
function verified(value: State): State {
  if (value.source_type !== 'TEST_GENERATOR' || value.data_truth !== 'TEST_ONLY' || !value.scenario || !Array.isArray(value.events) || !Array.isArray(value.rules) || !Array.isArray(value.signals)) throw new Error('演示数据来源或格式无效')
  return value
}
export default function DiseaseDemoControls() {
  const [scenarios, setScenarios] = useState<Scenario[]>([])
  const [state, setState] = useState<State | null>(null)
  const [selected, setSelected] = useState('water_baseline')
  const [seed, setSeed] = useState('42')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { let active = true; Promise.all([request<{ scenarios: Scenario[] }>('/scenarios'), request<State>('/state')]).then(([list, current]) => { if (!active) return; const next = verified(current); setScenarios(list.scenarios); setState(next); setSelected(next.scenario.id); setSeed(String(next.seed)) }).catch(reason => { if (active) setError(reason instanceof Error ? reason.message : '演示服务不可用') }); return () => { active = false } }, [])
  const change = async (path: string, body: object) => { if (busy) return; setBusy(true); setError(''); try { setState(verified(await request<State>(path, body))) } catch (reason) { setError(reason instanceof Error ? reason.message : '操作未完成') } finally { setBusy(false) } }
  const start = () => { const value = Number(seed); if (!Number.isSafeInteger(value) || value < 0 || value > 1_000_000) { setError('随机种子须为0到1000000之间的整数'); return } void change('/reset', { scenario_id: selected, seed: value }) }
  const active = state?.events.filter(item => item.status === 'OPEN').length ?? 0
  return <section className="disease-demo-controls" aria-label="水产与种植病害预判本地演示">
    <header><div><h2>水产与种植病害预判</h2><p>隔离的本地模拟场景；大屏读取同一轮演示状态，不计入真实基地提醒。</p></div><span>演示数据</span></header>
    {error && <p role="alert">{error}</p>}
    <div className="disease-demo-controls-row"><label>演示场景<select value={selected} onChange={event => setSelected(event.target.value)}>{scenarios.map(item => <option key={item.id} value={item.id}>{item.sector === 'aquaculture' ? '水产' : '种植'} · {item.label}</option>)}</select></label><label>随机种子<input type="number" value={seed} onChange={event => setSeed(event.target.value)} min="0" max="1000000" /></label><button type="button" disabled={busy || !scenarios.length} onClick={start}>载入场景</button><button type="button" disabled={busy || !state || state.step >= state.max_step} onClick={() => void change('/advance', { steps: 1 })}>前进1小时</button><button type="button" disabled={busy || !state || state.step >= state.max_step} onClick={() => void change('/advance', { steps: Math.min(8, state!.max_step - state!.step) })}>前进8小时</button></div>
    {state ? <><p role="status">{state.scenario.label} · 第{state.step}小时 · {active}项待处理</p><div className="disease-demo-control-results"><div><strong>标准条款</strong>{state.rules.map(item => <p key={item.label}>{item.label}：{item.status === 'breach' ? '越界' : item.status === 'pass' ? '本条款符合' : '数据不足'} · {item.detail}</p>)}</div><div><strong>病害线索</strong>{state.signals.map(item => <p key={item.title}>{item.title}：{item.level === 'high' ? '建议调查' : item.level === 'watch' ? '关注' : item.level === 'insufficient' ? '数据不足' : '线索较低'}</p>)}</div></div><a href="http://127.0.0.1:4174/command-preview.html?scope=base" target="_blank" rel="noopener noreferrer">查看新版基地大屏预览</a></> : <p>正在读取本地演示服务…</p>}
  </section>
}
