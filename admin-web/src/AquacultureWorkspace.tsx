import Identifier from './Identifier'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import DiseaseDemoControls from './DiseaseDemoControls'
import { WaterMonitorAdmin } from './WaterMonitor'
import type { Station } from './types'
import './aquaculture.css'

type Rule = { metric_key: string; metric_name: string; unit: string; basis_note: string } & Record<string, string | number | null>
type Unit = { id: string; station_id: string; species_id: string; species_name: string; unit_name: string; growth_stage: string; version: number; rule_version: number; run_id: string; scenario_id: string; rule: Rule; metrics: { key: string; name: string; unit: string; value: number | null; min?: number; max?: number }[]; evaluation: { status: string; risk_status: string; event_id: string | null; last_value: number | null; recovered_at_seconds: number | null; elapsed_seconds: number; transitions: { type: string; at_seconds: number }[] }; ack: null | { at: string; note: string } }
type Snapshot = { station_id: string; source_type: string; data_truth: string; updated_at: string; units: Unit[]; scenarios: { id: string; label: string }[] }
const statuses: Record<string, string> = { normal: '正常', attention: '关注', candidate: '超限待确认', active: '持续预警', critical: '严重预警', recovering: '恢复观察', recovered: '已恢复', stale: '采样中断', quality: '数据质量异常' }
const transitionLabels: Record<string, string> = { candidate: '首次越界', triggered: '生成预警', escalated: '升级严重预警', recovering: '开始恢复观察', recovered: '稳定恢复', stale: '采样中断', recovery_interrupted: '恢复观察中断', recovery_cancelled: '恢复观察结束', direction_changed: '异常方向改变', quality: '数据质量异常' }
const fields = [['min', '允许下限'], ['max', '允许上限'], ['critical_min', '严重下限'], ['critical_max', '严重上限'], ['ideal_min', '最佳下限'], ['ideal_max', '最佳上限'], ['duration_seconds', '触发持续秒数'], ['recovery_seconds', '恢复持续秒数'], ['margin', '恢复余量']] as const
const codeOf = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
function errorMessage(error: unknown, writing = false) {
  const code = codeOf(error)
  if (/AUTH_/.test(code)) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return '登录已失效，请重新登录。操作不会自动重放。' }
  if (/VERSION|CONFLICT|IF_MATCH|409/.test(code)) return '数据版本已变化，请刷新后核对并重新操作。'
  if (/FORBIDDEN|SCOPE/.test(code)) return '当前账户无权操作此基地的数据。'
  if (/VALIDATION|INVALID/.test(code)) return '输入未通过校验，请检查数值、单位与规则范围。'
  return writing ? '请求未完成；写入结果可能尚未确认，请按原内容重试或刷新核验。' : '水产数据暂时无法读取，请刷新重试。'
}
export function AquacultureWorkspace(props: { station?: Station; roles: string[] }) {
  return <ScopedWorkspace key={props.station?.id ?? 'unavailable'} {...props} />
}
function ScopedWorkspace({ station, roles }: { station?: Station; roles: string[] }) {
  const permission = usePermissionCheck()
  const canReadAquaculture = permission('/aquaculture')
  const canReadWater = permission('/water-monitor')
  const canReadDisease = permission('/disease-demo')
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [error, setError] = useState('')
  const [load, setLoad] = useState(0)
  useEffect(() => {
    let active = true
    setSnapshot(null); setError('')
    if (!station?.id || adminApi.mode !== 'api' || !canReadAquaculture) return
    adminApi.read<Snapshot>(`/aquaculture?station_id=${encodeURIComponent(station.id)}`).then(data => {
      if (!active) return
      if (data.station_id !== station.id || data.source_type !== 'TEST_GENERATOR' || data.data_truth !== 'TEST_ONLY' || !Array.isArray(data.units) || !Array.isArray(data.scenarios) || data.units.some(unit => unit.station_id !== station.id || !unit.id || !Number.isInteger(unit.version) || unit.version < 1 || !unit.rule || !unit.evaluation || !Array.isArray(unit.metrics) || !Array.isArray(unit.evaluation.transitions))) throw new Error('invalid snapshot')
      setSnapshot(data)
    }).catch(reason => { if (active) setError(errorMessage(reason)) })
    return () => { active = false }
  }, [station?.id, load, canReadAquaculture])
  return <section className="page-section asset-workspace aquaculture-workspace"><header className="page-title"><div><h1>水体观测与历史</h1><p>当前预警请查看预警规则中心；下方旧记录与模拟回放独立显示。</p></div></header>
    {canReadWater && adminApi.mode === 'api' && station?.id && station.source === 'DEVICE' && <WaterMonitorAdmin stationId={station.id} roles={roles}/>}
    <p>{station?.name ?? '未选择基地'} · <a href={station?.id ? `/screens/base/${encodeURIComponent(station.id)}` : '/screens'} target="_blank" rel="noopener noreferrer">查看新版基地大屏</a></p>
    {!station?.id || adminApi.mode !== 'api' ? <p>当前基地标识或接口不可用，不能读取共享预警。</p> : !canReadAquaculture ? <p>当前账户未获共享水产演示读取权限。</p> : <>
      <button className="secondary" onClick={() => setLoad(value => value + 1)}>刷新共享数据</button>
      {error && <p role="alert">{error}</p>}{!snapshot && !error && <p role="status">正在加载模拟回放…</p>}
      {snapshot && <><p>最近同步：{snapshot.updated_at} · 演示规则不发布为生产标准。</p>{!snapshot.units.length && <p>当前基地尚未配置水产演示水体。</p>}{snapshot.units.map(unit => <UnitEditor key={`${unit.id}:${unit.version}:${load}`} unit={unit} scenarios={snapshot.scenarios} roles={roles} refresh={() => setLoad(value => value + 1)} />)}</>}
    </>}
    {adminApi.mode === 'api' && import.meta.env.VITE_DISEASE_DEMO_ENABLED === '1' && station?.id ? canReadDisease && <DiseaseDemoControls stationId={station.id} roles={roles} />
      : import.meta.env.VITE_DISEASE_DEMO_PREVIEW === '1' && ['localhost', '127.0.0.1'].includes(window.location.hostname)
        ? <DiseaseDemoControls /> : null}
  </section>
}
function UnitEditor({ unit, scenarios, roles, refresh }: { unit: Unit; scenarios: Snapshot['scenarios']; roles: string[]; refresh: () => void }) {
  const permission = usePermissionCheck()
  const manager = permission(`/aquaculture/${unit.id}/rule`, 'PATCH', roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN'].includes(role)))
  const operator = permission(`/aquaculture/${unit.id}/ack`, 'POST', manager || roles.some(role => ['STATION_OPERATOR', 'CONTROL_OPERATOR'].includes(role)))
  const [editing, setEditing] = useState(false)
  const [values, setValues] = useState<Record<string, string>>(() => Object.fromEntries(fields.map(([key]) => [key, unit.rule[key] == null ? '' : String(unit.rule[key])])))
  const [basis, setBasis] = useState(unit.rule.basis_note)
  const [scenario, setScenario] = useState(unit.scenario_id)
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [blocked, setBlocked] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const alive = useRef(true), lock = useRef(false)
  const retry = useRef<{ path: string; method: 'POST' | 'PATCH'; body: Record<string, unknown>; key: string } | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  const save = async (action: string, method: 'POST' | 'PATCH', body: Record<string, unknown>) => {
    if (lock.current || blocked || (action === 'ack' ? !operator : !manager)) return
    if (!uncertain) retry.current = { path: `/aquaculture/${encodeURIComponent(unit.id)}/${action}`, method, body, key: crypto.randomUUID() }
    const request = retry.current
    if (!request) return
    lock.current = true; setBusy(true); setError('')
    try {
      await adminApi.mutate(request.path, request.method, request.body, { version: unit.version, idempotencyKey: request.key })
      if (alive.current) refresh()
    } catch (reason) {
      if (alive.current) {
        const code = codeOf(reason), permanent = /VERSION|CONFLICT|IF_MATCH|409|FORBIDDEN|SCOPE|NOT_FOUND|AUTH_/.test(code)
        setError(errorMessage(reason, true)); setBlocked(permanent); setUncertain(!permanent && !/VALIDATION|INVALID/.test(code))
      }
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  const saveRule = () => {
    const body: Record<string, unknown> = { basis_note: basis.trim() }
    for (const [key] of fields) {
      const value = values[key].trim()
      if (value && !Number.isFinite(Number(value))) { setError('规则必须使用有限数值。'); return }
      body[key] = value === '' ? null : Number(value)
    }
    for (const [low, high] of [['min', 'max'], ['critical_min', 'critical_max'], ['ideal_min', 'ideal_max']]) {
      if (typeof body[low] === 'number' && typeof body[high] === 'number' && body[low] > body[high]) { setError('下限不能大于上限。'); return }
    }
    if (fields.slice(6).some(([key]) => typeof body[key] !== 'number' || Number(body[key]) < 0)) { setError('持续时间和恢复余量必须为非负数。'); return }
    void save('rule', 'PATCH', body)
  }
  const disabled = busy || blocked || uncertain
  const evaluation = unit.evaluation
  return <section className="page-section aqua-unit"><h2>{unit.unit_name} · {unit.species_name}</h2><p>{unit.growth_stage} · 版本 {unit.version} · 规则版本 {unit.rule_version} · 回放 <Identifier value={String(unit.run_id??'—')}/></p>
    <p>风险状态：{statuses[evaluation.status] ?? evaluation.status} · {unit.ack ? '已确认，确认不改变水质状态' : evaluation.recovered_at_seconds != null ? '事件已恢复，未登记确认' : evaluation.event_id ? '尚未确认' : '当前无已触发事件'}</p>
    <div className="table-frame"><table><thead><tr><th>指标</th><th>演示读数</th><th>单位</th></tr></thead><tbody>{unit.metrics.map(metric => <tr key={metric.key}><td>{metric.name}</td><td>{metric.value ?? '暂无有效数据'}</td><td>{metric.unit}</td></tr>)}</tbody></table></div>
    <p>当前规则：{unit.rule.metric_name}（{unit.rule.unit || '无量纲'}） · {unit.rule.basis_note}</p>
    <p>允许范围：{unit.rule.min ?? '未设下限'} 至 {unit.rule.max ?? '未设上限'} {unit.rule.unit}</p>
    <details><summary>预警时间轴</summary><ol>{evaluation.transitions.map((transition, index) => <li key={index}>演示第 {transition.at_seconds} 秒 · {transitionLabels[transition.type] ?? transition.type}</li>)}</ol></details>
    {unit.ack && <p>确认记录：{unit.ack.at} · {unit.ack.note}</p>}
    {error && <p role="alert">{error}</p>}
    {uncertain && <button disabled={busy} onClick={() => { if (retry.current) void save(retry.current.path.split('/').at(-1)!, retry.current.method, retry.current.body) }}>按原内容重试</button>}
    {blocked && <p>当前操作已暂停，请使用页面刷新按钮读取最新数据。</p>}
    {operator && evaluation.event_id && evaluation.recovered_at_seconds == null && !unit.ack && <fieldset disabled={disabled}><label>巡检说明<input value={note} maxLength={2048} onChange={event => setNote(event.target.value)} /></label><button className="primary" disabled={!note.trim()} onClick={() => void save('ack', 'POST', { event_id: evaluation.event_id, note: note.trim() })}>确认并记录巡检</button></fieldset>}
    {manager && <><fieldset disabled={disabled}><label>共享演示场景<select value={scenario} onChange={event => setScenario(event.target.value)}>{scenarios.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label><button className="secondary" disabled={!scenarios.some(item => item.id === scenario)} onClick={() => void save('scenario', 'POST', { scenario_id: scenario })}>应用场景到大屏</button><button className="secondary" onClick={() => setEditing(!editing)}>{editing ? '收起规则' : '编辑演示规则'}</button></fieldset>
      {editing && <fieldset disabled={disabled} className="mutation-grid">{fields.map(([key, label]) => <label key={key}>{label}<input type="number" step="any" value={values[key]} onChange={event => setValues(previous => ({ ...previous, [key]: event.target.value }))} /></label>)}<label>规则依据<textarea value={basis} maxLength={2048} onChange={event => setBasis(event.target.value)} /></label><p>保存会应用到共享演示并影响大屏，不发布生产标准。</p><button className="primary" onClick={saveRule}>保存并应用演示规则</button></fieldset>}</>}
    {busy && <p role="status">正在保存…</p>}
  </section>
}
