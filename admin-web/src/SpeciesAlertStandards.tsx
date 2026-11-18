import { timeZoneLabel } from './timeZoneLabel'
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from 'react'
import { AssetDialog } from './AssetWorkspace'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import type { FarmResource } from './farmTypes'
import { pondAlertTime } from './pondAlertTypes'
import { announceSpeciesAlertChange, matchingSpeciesAlertChange, speciesAlertChanged } from './speciesAlertEvents'
import { boundText, compareAlertBounds, validAlertBound, validPondSpecies, validSpeciesCatalog, validSpeciesHistory, type PondSpeciesEntry, type PondSpeciesProtection, type SpeciesAlertCatalog, type SpeciesAlertHistory, type SpeciesAlertMetric, type SpeciesAlertRange, type SpeciesAlertStandard } from './speciesAlertTypes'
import './pond-alerts.css'

type Versioned = { version: number }
function useSpeciesSettings<T extends Versioned>(client: FarmClient, path: string, validate: (value: unknown) => value is T, company: string, unitId?: string, method: 'PUT' | 'POST' = 'PUT') {
  const [data, setData] = useState<T | null>(null), [refresh, setRefresh] = useState(0), [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [blocked, setBlocked] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const [stale, setStale] = useState(false)
  const sequence = useRef(0), lock = useRef(false), command = useRef(crypto.randomUUID()), pending = useRef<Record<string, unknown> | null>(null), dirty = useRef(false), staleRef = useRef(false), blockedRef = useRef(false), source = useRef(crypto.randomUUID())
  function invalidate() { sequence.current += 1; blockedRef.current = true; staleRef.current = false; dirty.current = false; setData(null); setBlocked(true); setBusy(false); setLoading(false); setUncertain(false); setConflict(false); setStale(false); setNotice(''); lock.current = false; pending.current = null; command.current = crypto.randomUUID() }
  useEffect(() => {
    const ticket = ++sequence.current, controller = new AbortController()
    setData(null); setLoading(Boolean(path)); setError(''); setNotice(''); setBusy(false); setUncertain(false); setConflict(false); setBlocked(false); blockedRef.current = false; setStale(false); staleRef.current = false; dirty.current = false; lock.current = false; pending.current = null; command.current = crypto.randomUUID()
    if (path) void client.request<unknown>(path, 'GET', undefined, controller.signal).then(value => {
      if (ticket !== sequence.current || controller.signal.aborted) return
      if (!validate(value) || unitId && (!('unit_id' in value) || value.unit_id !== unitId)) throw new Error('鱼种预警标准未完整读取，请重新读取。')
      setData(value)
    }).catch(reason => { if (ticket === sequence.current && !controller.signal.aborted) { if ([401, 403].includes(Number(reason?.status))) invalidate(); setError(farmError(reason)) } }).finally(() => { if (ticket === sequence.current && !controller.signal.aborted) setLoading(false) })
    return () => { controller.abort(); sequence.current += 1 }
  }, [client, path, validate, unitId, refresh])
  useEffect(() => {
    const changed = (event: Event) => {
      if (blockedRef.current || !matchingSpeciesAlertChange(event, company, source.current, unitId)) return
      if (dirty.current || lock.current || pending.current) { staleRef.current = true; setStale(true); setNotice('') }
      else { setData(null); setRefresh(value => value + 1) }
    }
    window.addEventListener(speciesAlertChanged, changed)
    return () => window.removeEventListener(speciesAlertChanged, changed)
  }, [company, unitId])
  useEffect(() => {
    const clear = () => { invalidate(); setError('访问权限已变化，请刷新工作台。') }
    for (const name of ['huahai-admin-session-ended', 'huahai-permissions-changed']) window.addEventListener(name, clear)
    return () => { for (const name of ['huahai-admin-session-ended', 'huahai-permissions-changed']) window.removeEventListener(name, clear) }
  }, [])
  function edited() { dirty.current = true; pending.current = null; command.current = crypto.randomUUID(); setError(''); setNotice('') }
  async function save(fields: Record<string, unknown>, matches: (result: T, body: Record<string, unknown>) => boolean, success: string) {
    if (!data || blocked || conflict || lock.current || staleRef.current && !pending.current) return false
    const ticket = sequence.current; lock.current = true; setBusy(true); setError(''); setNotice('')
    const body = pending.current ?? { client_command_id: command.current, expected_version: data.version, ...fields }; pending.current = body
    try {
      const result = await client.request<unknown>(path, method, body)
      if (ticket !== sequence.current) return false
      if (!validate(result) || unitId && (!('unit_id' in result) || result.unit_id !== unitId) || result.version !== Number(body.expected_version) + 1 || !matches(result, body)) throw new FarmRequestError('RESPONSE_INVALID', '保存回执未确认，请用原操作重试。')
      dirty.current = false; setUncertain(false); pending.current = null; command.current = crypto.randomUUID()
      if (staleRef.current) { setData(null); setRefresh(value => value + 1) } else setData(result)
      setNotice(success); return true
    } catch (reason) {
      if (ticket !== sequence.current) return false
      const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : '', status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0
      if ([401, 403].includes(status) || /AUTH|FORBIDDEN|SCOPE/.test(code)) invalidate()
      else { setUncertain(/NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)); setConflict(/VERSION_CONFLICT$/.test(code)) }
      setError(farmError(reason))
      return false
    } finally { if (ticket === sequence.current) { lock.current = false; setBusy(false) } }
  }
  function historyFailed(reason: unknown) { invalidate(); setError(farmError(reason)) }
  return { data, loading, busy, uncertain, conflict, blocked, stale, error, notice, setError, edited, save, historyFailed, source: source.current, reload: () => setRefresh(value => value + 1), disabled: busy || uncertain || conflict || blocked || stale }
}
type SettingsState = Pick<ReturnType<typeof useSpeciesSettings>, 'loading' | 'uncertain' | 'conflict' | 'stale' | 'notice' | 'error'>
function Result({ state }: { state: SettingsState }) {
  return <>{state.loading && <p role="status">正在读取鱼种预警标准…</p>}{state.stale && <p role="status" className="species-standard-warning">标准已更新，请重新读取核对。你的未保存输入已保留。</p>}{state.uncertain && <p role="status">保存结果尚未确认，请用原操作重试。</p>}{state.conflict && <p role="status">标准已被他人修改，请重新读取后核对。</p>}{state.notice && <p role="status">{state.notice}</p>}{state.error && <p role="alert" className="pond-alert-error">{state.error}</p>}</>
}
const standardBody = (items: SpeciesAlertStandard[]) => items.map(item => ({ standard_id: item.standard_id, species_id: item.species_id, stage_name: item.stage_name.trim(), limits: item.limits }))
const entryBody = (items: PondSpeciesEntry[]) => items.map(item => ({ entry_id: item.entry_id, species_id: item.species_id, standard_id: item.standard_id, active: item.active, active_intent: item.active_intent ?? null }))
function sameBounds(left: string | null, right: string | null) { return left === null || right === null ? left === right : compareAlertBounds(left, right) === 0 }
function matchingStandards(result: SpeciesAlertCatalog, body: Record<string, unknown>) {
  const expected = body.standards as ReturnType<typeof standardBody>
  return result.standards.length === expected.length && expected.every(item => { const stored = result.standards.find(row => row.standard_id === item.standard_id); return stored && stored.species_id === item.species_id && stored.stage_name === item.stage_name && stored.limits.length === item.limits.length && item.limits.every(limit => { const saved = stored.limits.find(row => row.metric_code === limit.metric_code); return saved && sameBounds(saved.lower, limit.lower) && sameBounds(saved.upper, limit.upper) }) })
}
function matchingEntries(result: PondSpeciesProtection, body: Record<string, unknown>) {
  const expected = body.entries as ReturnType<typeof entryBody>
  return result.current_protection.length === expected.length && expected.every(item => { const stored = result.current_protection.find(row => row.entry_id === item.entry_id); return stored && stored.species_id === item.species_id && stored.standard_id === item.standard_id && stored.active === item.active })
}
function validateStandards(items: SpeciesAlertStandard[], species: SpeciesAlertCatalog['species_options']) {
  const pairs = new Set<string>()
  for (const item of items) {
    if (!species.some(option => option.species_id === item.species_id) || !item.stage_name.trim()) throw new Error('每组标准请选择鱼种并填写生长阶段。')
    const pair = item.species_id + ':' + item.stage_name.trim()
    if (pairs.has(pair)) throw new Error('同一鱼种的生长阶段不能重复。'); pairs.add(pair)
    if (!item.limits.length) throw new Error('每组标准至少添加一个指标。')
    if (new Set(item.limits.map(limit => limit.metric_code)).size !== item.limits.length) throw new Error('同一阶段的监测指标不能重复。')
    for (const limit of item.limits) {
      if (!validAlertBound(limit.lower) || !validAlertBound(limit.upper) || limit.lower === null && limit.upper === null) throw new Error('每项指标至少填写一个有效上下限。')
      if (limit.lower !== null && limit.upper !== null && compareAlertBounds(limit.lower, limit.upper) >= 0) throw new Error('指标下限必须小于上限。')
    }
  }
}
function SpeciesHistory({ client, path, kind, metrics, onAuthorizationLost }: { client: FarmClient; path: string; kind: 'standards' | 'entries'; metrics: SpeciesAlertMetric[]; onAuthorizationLost: (reason: unknown) => void }) {
  const [open, setOpen] = useState(false), [history, setHistory] = useState<SpeciesAlertHistory | null>(null), [error, setError] = useState('')
  const denied = useRef(onAuthorizationLost); denied.current = onAuthorizationLost
  useEffect(() => {
    if (!open) return
    const controller = new AbortController(); setHistory(null); setError('')
    void client.request<unknown>(path, 'GET', undefined, controller.signal).then(result => { if (!controller.signal.aborted) { if (!validSpeciesHistory(result)) throw new Error('标准历史未完整读取。'); setHistory(result) } }).catch(reason => { if (!controller.signal.aborted) { if ([401, 403].includes(Number(reason?.status))) denied.current(reason); else setError(farmError(reason)) } })
    return () => controller.abort()
  }, [client, path, open])
  return <details className="species-standard-history" open={open} onToggle={event => setOpen(event.currentTarget.open)}><summary>查看版本历史</summary>{open && <>{!history && !error && <p role="status">正在读取历史…</p>}{history?.items.map(item => <article key={item.record_id + ':' + item.version}><h4>版本 {item.version}　{pondAlertTime(item.changed_at)}</h4><p>{item.reason}　{reviewLabel(item.review_state)}</p>{kind === 'standards' ? <ul>{item.standards?.map(standard => <li key={standard.standard_id}>{standard.species_name} / {standard.stage_name}：{standard.limits.map(limit => { const metric = metrics.find(row => row.code === limit.metric_code); return (metric?.label ?? '指标待核对') + '：' + boundText(limit.lower, limit.upper) + (metric?.unit ? ' ' + metric.unit : '') }).join('；')}</li>)}</ul> : <ul>{item.current_protection?.map(entry => <li key={entry.entry_id}>{entry.species_name} / {entry.stage_name ?? '阶段未设置'} / {entry.active ? '在塘' : '已移除'} / {entry.source_label}</li>)}</ul>}</article>)}{history?.items.length === 0 && <p>暂无变更历史。</p>}{error && <p role="alert">{error}</p>}</>}</details>
}
const reviewLabel = (state: string) => ({ NONE: '无需复核', PENDING: '待事后复核', EXEMPT: '免复核', VERIFIED: '复核通过', NEEDS_CORRECTION: '待更正' } as Record<string, string>)[state] ?? '复核状态待核对'
export function CompanySpeciesAlertStandards({ client, company, canManage, onPendingChange }: { client: FarmClient; company: string; canManage: boolean; onPendingChange?: (pending: boolean) => void }) {
  const path = client.organizationPath(company, '/species-alert-standards'), state = useSpeciesSettings(client, path, validSpeciesCatalog, company)
  useEffect(() => { onPendingChange?.(state.busy || state.uncertain) }, [onPendingChange, state.busy, state.uncertain])
  const [draft, setDraft] = useState<SpeciesAlertStandard[]>([]), [draftFor, setDraftFor] = useState<SpeciesAlertCatalog | null>(null), [reason, setReason] = useState('')
  useEffect(() => { setDraft(state.data?.standards ?? []); setDraftFor(state.data); setReason('') }, [state.data])
  const allowed = canManage && state.data?.permissions.can_manage_standards === true, disabled = !allowed || state.disabled
  function edit(items: SpeciesAlertStandard[]) { setDraft(items); state.edited() }
  function change(id: string, patch: Partial<SpeciesAlertStandard>) { edit(draft.map(item => item.standard_id === id ? { ...item, ...patch } : item)) }
  async function save(event: FormEvent) {
    event.preventDefault(); if (!allowed || !state.data) return
    try { validateStandards(draft, state.data.species_options); if (!reason.trim()) throw new Error('请填写设置原因。'); const saved = await state.save({ standards: standardBody(draft), reason: reason.trim() }, matchingStandards, '公司鱼种标准已保存，引用塘口已更新。'); if (saved) announceSpeciesAlertChange({ company, kind: 'STANDARDS', source: state.source }) } catch (error) { state.setError(farmError(error)) }
  }
  return <section className="pond-alert-center species-standard-center" aria-label="公司鱼种预警标准"><div className="pond-alert-toolbar alert-page-actions"><button type="button" disabled={state.busy || state.uncertain || state.blocked} onClick={state.reload}>{state.stale ? '放弃草稿并重新读取公司标准' : '重新读取公司标准'}</button></div>
    {state.data && draftFor === state.data && <form onSubmit={event => { void save(event) }}><fieldset className="pond-rule-fieldset" aria-label="鱼种与生长阶段" disabled={disabled}>{!draft.length && <p>尚未设置鱼种标准。</p>}{draft.map((item, index) => <section className="pond-rule" key={item.standard_id} aria-label={'鱼种标准' + (index + 1)}><div className="pond-rule-grid"><label>鱼种<select aria-label={'标准' + (index + 1) + '鱼种'} value={item.species_id} required disabled={disabled || state.data!.standards.some(row => row.standard_id === item.standard_id)} onChange={event => change(item.standard_id, { species_id: event.target.value })}><option value="">选择鱼种</option>{state.data!.species_options.map(option => <option key={option.species_id} value={option.species_id}>{option.name}</option>)}</select></label><label>生长阶段<input aria-label={'标准' + (index + 1) + '生长阶段'} value={item.stage_name} required maxLength={80} placeholder="如鱼苗、成鱼" onChange={event => change(item.standard_id, { stage_name: event.target.value })} /></label></div>
      {item.limits.map((limit, limitIndex) => <div className="species-limit-row" key={limitIndex}><label>指标<select aria-label={'标准' + (index + 1) + '指标' + (limitIndex + 1)} value={limit.metric_code} onChange={event => change(item.standard_id, { limits: item.limits.map((row, position) => position === limitIndex ? { ...row, metric_code: Number(event.target.value) } : row) })}>{state.data!.metric_options.map(metric => <option key={metric.code} value={metric.code}>{metric.label}{metric.unit ? `（${metric.unit}）` : ''}</option>)}</select></label>{(['lower', 'upper'] as const).map(key => <label key={key}>{key === 'lower' ? '最低要求' : '最高限值'}<input type="number" step="any" aria-label={'标准' + (index + 1) + '指标' + (limitIndex + 1) + (key === 'lower' ? '最低要求' : '最高限值')} value={limit[key] ?? ''} placeholder="未设置" onChange={event => change(item.standard_id, { limits: item.limits.map((row, position) => position === limitIndex ? { ...row, [key]: event.target.value === '' ? null : event.target.value } : row) })} /></label>)}<button type="button" aria-label={'移除标准' + (index + 1) + '指标' + (limitIndex + 1)} onClick={() => change(item.standard_id, { limits: item.limits.filter((_, position) => position !== limitIndex) })}>移除指标</button></div>)}
      <div className="species-standard-actions"><button type="button" disabled={!state.data!.metric_options.length} onClick={() => change(item.standard_id, { limits: [...item.limits, { metric_code: state.data!.metric_options[0].code, lower: null, upper: null }] })}>添加指标</button><button type="button" onClick={() => edit(draft.filter(row => row.standard_id !== item.standard_id))}>移除这组标准</button></div></section>)}<button type="button" onClick={() => edit([...draft, { standard_id: crypto.randomUUID(), species_id: '', species_name: '', stage_name: '', version: 0, limits: [] }])}>新增鱼种阶段</button></fieldset>{allowed && <div className="alert-settings-footer"><label>设置原因<input aria-label="公司标准设置原因" disabled={disabled} value={reason} required maxLength={500} onChange={event => { setReason(event.target.value); state.edited() }} /></label><button type="submit" className="primary" disabled={state.busy || state.conflict || state.blocked || state.stale && !state.uncertain}>{state.busy ? '正在保存…' : state.uncertain ? '用原操作重试公司标准' : '保存公司鱼种标准'}</button></div>}</form>}
    <Result state={state} />{state.data && allowed && <SpeciesHistory key={state.data.version} client={client} path={path + '/history'} kind="standards" metrics={state.data.metric_options} onAuthorizationLost={state.historyFailed} />}
  </section>
}
export function ProtectionRangeTable({ ranges }: { ranges: SpeciesAlertRange[] }) {
  return <div className="species-range-scroll"><table className="species-range-table"><caption>鱼种保护要求</caption><thead><tr><th>指标</th><th>鱼种保护范围</th><th>下限依据</th><th>上限依据</th><th>标准状态</th></tr></thead><tbody>{ranges.map(range => <tr key={range.metric_code} className={range.state === 'CONFLICT' ? 'species-range-conflict' : range.state === 'INCOMPLETE' ? 'species-range-incomplete' : ''}><th scope="row">{range.label}{range.unit && `（${range.unit}）`}</th><td>{boundText(range.lower, range.upper)}</td><td>{range.lower_basis.map(basis => `${basis.species_name} / ${basis.stage_name ?? '阶段未设置'}`).join('、') || '未设置'}</td><td>{range.upper_basis.map(basis => `${basis.species_name} / ${basis.stage_name ?? '阶段未设置'}`).join('、') || '未设置'}</td><td>{({ COMPLETE: '已齐', INCOMPLETE: '标准未齐', CONFLICT: '混养标准冲突' })[range.state]}</td></tr>)}</tbody></table>{!ranges.length && <p className="species-standard-warning">尚无可执行的鱼种保护边界，请补齐鱼种、阶段与指标标准。</p>}</div>
}
const validSpeciesUnitCatalog = (value: unknown): value is SpeciesAlertCatalog => validSpeciesCatalog(value) && Array.isArray(value.unit_options)
export function PondSpeciesAlertStandards({ client, company, units: _units, canManage, onPendingChange }: { client: FarmClient; company: string; units: FarmResource[]; canManage: boolean; onPendingChange?: (pending: boolean) => void }) {
  const directory = useSpeciesSettings(client, client.organizationPath(company, '/species-alert-standards'), validSpeciesUnitCatalog, company)
  const availableUnits: FarmResource[] = directory.data?.unit_options ?? []
  const [unitId, setUnitId] = useState(''), [draft, setDraft] = useState<PondSpeciesEntry[]>([]), [draftFor, setDraftFor] = useState<PondSpeciesProtection | null>(null), [reason, setReason] = useState('')
  const [stagesOpen, setStagesOpen] = useState(false)
  const path = unitId ? client.organizationPath(company, '/units/' + encodeURIComponent(unitId) + '/species-alerts') : '', state = useSpeciesSettings(client, path, validPondSpecies, company, unitId)
  useEffect(() => { onPendingChange?.(state.busy || state.uncertain) }, [onPendingChange, state.busy, state.uncertain])
  useEffect(() => { setUnitId('') }, [company])
  useEffect(() => { if (directory.blocked || directory.data && !availableUnits.some(unit => unit.unit_id === unitId)) setUnitId('') }, [directory.blocked, directory.data, availableUnits, unitId])
  useEffect(() => { setDraft(state.data?.current_protection.map(item => ({ ...item, active_intent: null })) ?? []); setDraftFor(state.data); setReason('') }, [state.data])
  const allowed = canManage && state.data?.permissions.can_manage_species === true, disabled = !allowed || state.disabled
  const hasConflict = Boolean(state.data?.conflicts.length || state.data?.effective_ranges.some(range => range.state === 'CONFLICT'))
  const incomplete = Boolean(!state.data?.current_protection.some(entry => entry.active) || !state.data.effective_ranges.length || state.data.missing.length || state.data.effective_ranges.some(range => range.state === 'INCOMPLETE'))
  function edit(items: PondSpeciesEntry[]) { setDraft(items); state.edited() }
  function change(id: string, patch: Partial<PondSpeciesEntry>) { edit(draft.map(item => item.entry_id === id ? { ...item, ...patch } : item)) }
  async function save(event: FormEvent) {
    event.preventDefault(); if (!allowed || !state.data) return
    if (draft.some(item => !state.data!.species_options.some(option => option.species_id === item.species_id))) { state.setError('请为每条来源选择鱼种。'); return }
    if (!reason.trim()) { state.setError('请填写维护原因。'); return }
    const saved = await state.save({ entries: entryBody(draft), reason: reason.trim() }, matchingEntries, '本塘鱼种与阶段已保存。'); if (saved) announceSpeciesAlertChange({ company, unitId, kind: 'PROTECTION', source: state.source })
  }
  return <section className="pond-alert-center species-standard-center" aria-label="塘内鱼种与预警标准"><div className="pond-alert-toolbar alert-page-actions"><button type="button" disabled={!unitId || state.busy || state.uncertain || state.blocked} onClick={state.reload}>{state.stale ? '放弃草稿并重新读取本塘标准' : '重新读取本塘标准'}</button></div><label className="pond-alert-unit">选择塘口<select aria-label="鱼种标准塘口" value={unitId} disabled={state.busy || state.uncertain || state.blocked || directory.loading || directory.blocked} onChange={event => setUnitId(event.target.value)}><option value="">请选择授权塘口</option>{availableUnits.filter(unit => !unit.unit_type || unit.unit_type === 'POND').map(unit => <option key={String(unit.unit_id)} value={String(unit.unit_id)}>{unit.base_name ? String(unit.base_name) + ' · ' : ''}{String(unit.name)}</option>)}</select></label>
    <Result state={directory} />{directory.error && <button type="button" disabled={directory.blocked} onClick={directory.reload}>重新读取塘目录</button>}
    {state.data && draftFor === state.data && <><div className="species-protection-status" role="status">{state.stale ? <strong className="species-standard-warning">标准已更新，请重新读取核对</strong> : <>{hasConflict ? <strong className="species-standard-danger">混养标准冲突</strong> : incomplete ? <strong className="species-standard-warning">标准未齐</strong> : <strong>当前保护标准已齐</strong>}</>}<span>{reviewLabel(state.data.review_state)}</span></div>{[...state.data.conflicts, ...state.data.missing].map((issue, index) => <p className={index < state.data!.conflicts.length ? 'species-standard-danger' : 'species-standard-warning'} key={issue.code + index}>{issue.message}</p>)}{!state.stale && <ProtectionRangeTable ranges={state.data.effective_ranges} />}
      <form onSubmit={event => { void save(event) }}><fieldset className="pond-rule-fieldset" aria-label="塘内来源与阶段" disabled={disabled}>{draft.length === 0 && <p>暂无塘内鱼种来源，放养后会自动带入，也可手动添加。</p>}{draft.map((item, index) => <section className={'pond-rule' + (!item.active ? ' species-entry-inactive' : '')} key={item.entry_id} aria-label={'塘内来源' + (index + 1)}><div className="pond-rule-heading"><strong>{item.source_label || '手动登记'}</strong><span>{item.arrival_at ? pondAlertTime(item.arrival_at) : '来源日期未填写'}</span><label className="pond-rule-enabled"><input type="checkbox" aria-label={'来源' + (index + 1) + '仍在塘内'} checked={item.active} onChange={event => { const active = event.target.checked; if (active !== item.active) change(item.entry_id, { active, active_intent: active ? 'ACTIVATE' : 'DEACTIVATE' }) }} />仍在塘内</label></div><div className="pond-rule-grid"><label>鱼种<select aria-label={'来源' + (index + 1) + '鱼种'} value={item.species_id} disabled={disabled || item.origin === 'PRODUCTION'} required onChange={event => change(item.entry_id, { species_id: event.target.value, standard_id: null })}><option value="">选择鱼种</option>{state.data!.species_options.map(option => <option key={option.species_id} value={option.species_id}>{option.name}</option>)}</select></label><label>生长阶段<select aria-label={'来源' + (index + 1) + '生长阶段'} value={item.standard_id ?? ''} onChange={event => change(item.entry_id, { standard_id: event.target.value || null })}><option value="">未设置阶段</option>{item.standard_id && !state.data!.standard_catalog.some(standard => standard.standard_id === item.standard_id) && <option value={item.standard_id}>原阶段（标准待核对）</option>}{state.data!.standard_catalog.filter(standard => standard.species_id === item.species_id).map(standard => <option key={standard.standard_id} value={standard.standard_id}>{standard.stage_name}</option>)}</select></label></div></section>)}<button type="button" onClick={() => edit([...draft, { entry_id: crypto.randomUUID(), species_id: '', species_name: '', source_record_id: null, source_label: '手动登记', arrival_at: null, standard_id: null, stage_name: null, standard_version: null, active: true, origin: 'MANUAL' }])}>手动添加塘内鱼种</button></fieldset>{allowed && <div className="alert-settings-footer"><label>维护原因<input aria-label="塘内鱼种维护原因" disabled={disabled} value={reason} required maxLength={500} onChange={event => { setReason(event.target.value); state.edited() }} /></label><button type="submit" className="primary" disabled={state.busy || state.conflict || state.blocked || state.stale && !state.uncertain}>{state.busy ? '正在保存…' : state.uncertain ? '用原操作重试塘内鱼种' : '保存塘内鱼种与阶段'}</button></div>}</form>{allowed && <SpeciesHistory key={state.data.version} client={client} path={path + '/history'} kind="entries" metrics={state.data.metric_options} onAuthorizationLost={state.historyFailed} />}</>}
    <Result state={state} />
    {unitId && state.data && !state.disabled && <details onToggle={event => setStagesOpen(event.currentTarget.open)}><summary>查看或补记实际阶段变化</summary>{stagesOpen && <SourceStageChanges key={company + unitId} client={client} company={company} unitId={unitId} standards={state.data.standard_catalog} canManage={canManage} />}</details>}
  </section>
}

interface SourceStageChange { change_id: string; version: number; entry_id: string; standard_id: string | null; active: boolean; active_intent?: 'ACTIVATE' | 'DEACTIVATE' | null; operation: string; precision: 'INSTANT' | 'DATE_ONLY'; effective_at: string | null; actual_date: string | null; reason: string; recorded_at: string }
const stagePresenceText = (change: SourceStageChange) => Object.prototype.hasOwnProperty.call(change, 'active_intent') && change.active_intent === null ? '未调整来源状态' : change.active_intent === 'ACTIVATE' ? '本塘仍有此来源' : change.active_intent === 'DEACTIVATE' ? '本塘已无此来源' : change.active ? '本塘仍有此来源' : '本塘已无此来源'
interface SourceStages { unit_id: string; version: number; business_timezone: string | null; timezone_version: number | null; sources: Array<PondSpeciesEntry & { actual_stage: { resolution: string; late_recorded?: boolean; unreviewed?: boolean }; changes: SourceStageChange[] }>; permissions: { can_manage_species: boolean } }
const validStages = (value: unknown): value is SourceStages => {
  if (!value || typeof value !== 'object') return false
  const data = value as SourceStages
  return typeof data.unit_id === 'string' && Number.isInteger(data.version) && Array.isArray(data.sources) && data.sources.every(source => typeof source.entry_id === 'string' && source.actual_stage && typeof source.actual_stage.resolution === 'string' && Array.isArray(source.changes) && source.changes.every(change => typeof change.change_id === 'string' && Number.isInteger(change.version) && ['INSTANT', 'DATE_ONLY'].includes(change.precision))) && typeof data.permissions?.can_manage_species === 'boolean'
}
const localInput = (at: string) => {
  const date = new Date(at)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, -1)
}
export function SourceStageChanges({ client, company, unitId, standards, canManage }: { client: FarmClient; company: string; unitId: string; standards: SpeciesAlertStandard[]; canManage: boolean }) {
  const path = client.organizationPath(company, '/units/' + encodeURIComponent(unitId) + '/species-stage-changes')
  const state = useSpeciesSettings(client, path, validStages, company, unitId, 'POST')
  const [entryId, setEntryId] = useState(''), [selected, setSelected] = useState<SourceStageChange | null>(null), [operation, setOperation] = useState<'CREATE' | 'CORRECT' | 'VOID'>('CREATE'), [standardId, setStandardId] = useState(''), [active, setActive] = useState(true), [precision, setPrecision] = useState<'INSTANT' | 'DATE_ONLY'>('INSTANT'), [when, setWhen] = useState(''), [reason, setReason] = useState('')
  const [activeIntent, setActiveIntent] = useState<'ACTIVATE' | 'DEACTIVATE' | null>(null)
  const allowed = canManage && state.data?.permissions.can_manage_species === true
  const source = state.data?.sources.find(item => item.entry_id === entryId)
  // 新数据绘制前先清旧表单，避免迟到的清理关闭刚打开的表单。
  useLayoutEffect(() => {
    setEntryId('')
    setSelected(null)
    setActiveIntent(null)
    setWhen('')
    setReason('')
  }, [state.data])
  function begin(id: string, change: SourceStageChange | null = null, voiding = false) {
    state.edited(); setEntryId(id); setSelected(change); setOperation(voiding ? 'VOID' : change ? 'CORRECT' : 'CREATE'); setStandardId(change?.standard_id ?? ''); setActive(change?.active ?? state.data?.sources.find(item => item.entry_id === id)?.active ?? true); setActiveIntent(null); setPrecision(change?.precision ?? 'INSTANT'); setWhen(change ? change.precision === 'DATE_ONLY' ? change.actual_date ?? '' : change.effective_at ? localInput(change.effective_at) : '' : ''); setReason('')
  }
  async function save(event: FormEvent) {
    event.preventDefault(); if (!allowed || !source || !state.data) return
    if (!reason.trim()) { state.setError('请填写变更原因。'); return }
    const change: Record<string, unknown> = { entry_id: entryId, operation }
    if (selected) Object.assign(change, { change_id: selected.change_id, expected_change_version: selected.version })
    if (operation !== 'VOID') {
      if (!when || precision === 'INSTANT' && (!Number.isFinite(Date.parse(when)) || Date.parse(when) > Date.now())) { state.setError('请填写已经发生的实际时间。'); return }
      Object.assign(change, { standard_id: standardId || null, active, active_intent: activeIntent, precision })
      if (precision === 'DATE_ONLY') {
        if (!state.data.timezone_version || !state.data.business_timezone) { state.setError('基地业务时区未配置。'); return }
        Object.assign(change, { actual_date: when, expected_timezone_version: state.data.timezone_version })
      } else change.effective_at = selected?.effective_at && when === localInput(selected.effective_at) ? selected.effective_at : new Date(when).toISOString()
    }
    const saved = await state.save({ changes: [change], reason: reason.trim() }, (result, body) => {
      const sent = (body.changes as Array<Record<string, unknown>>)[0]
      return result.sources.some(item => item.entry_id === sent.entry_id && item.changes.some(actual => actual.operation === sent.operation && (sent.change_id ? actual.change_id === sent.change_id && actual.version === Number(sent.expected_change_version) + 1 : actual.version === 1) && (sent.operation === 'VOID' || actual.standard_id === sent.standard_id && typeof actual.active === 'boolean' && (sent.active_intent === null || actual.active === sent.active) && actual.precision === sent.precision && (sent.precision === 'DATE_ONLY' ? actual.actual_date === sent.actual_date : Date.parse(actual.effective_at ?? '') === Date.parse(String(sent.effective_at))))))
    }, '实际阶段变化已保存。')
    if (saved) announceSpeciesAlertChange({ company, unitId, kind: 'PROTECTION', source: state.source })
  }
  return <section className="alert-content-section" aria-label="实际阶段变化"><div className="pond-alert-toolbar alert-page-actions"><button type="button" disabled={state.busy || state.uncertain || state.blocked} onClick={state.reload}>{entryId ? '放弃输入并重新读取阶段' : '重新读取阶段'}</button></div>{!source && <Result state={state} />}
    {state.data?.sources.map(item => <article className="pond-rule" key={item.entry_id}><div className="pond-rule-heading"><strong>{item.species_name} · {item.source_label}</strong><span>{item.stage_name ?? '阶段未设置'}</span></div>{!['KNOWN', 'INACTIVE'].includes(item.actual_stage.resolution) && <p className="species-standard-warning">{item.actual_stage.resolution === 'ACTUAL_TIME_REQUIRED' ? '实际阶段时间待补记' : item.actual_stage.resolution === 'DATE_UNCERTAIN' ? '阶段变化时间不确定' : '阶段依据待核对'}</p>}{item.actual_stage.unreviewed && <span>待事后复核</span>}{item.actual_stage.late_recorded && <span>已补录实际阶段</span>}{allowed && <button type="button" disabled={state.disabled || Boolean(entryId)} onClick={() => begin(item.entry_id)}>记录阶段变化</button>}<details><summary>阶段记录（{item.changes.length}）</summary>{item.changes.map(change => <div key={change.change_id}><strong>{standards.find(standard => standard.standard_id === change.standard_id)?.stage_name ?? '阶段未设置'}</strong> · {change.precision === 'DATE_ONLY' ? change.actual_date + '（时间不确定）' : pondAlertTime(change.effective_at)} · {change.operation === 'VOID' ? '已撤销' : '第' + change.version + '版'} · {stagePresenceText(change)}<p>{change.reason}</p>{allowed && change.operation !== 'VOID' && <div className="alert-row-actions"><button type="button" disabled={state.disabled || Boolean(entryId)} onClick={() => begin(item.entry_id, change)}>更正阶段变化</button><button type="button" disabled={state.disabled || Boolean(entryId)} onClick={() => begin(item.entry_id, change, true)}>撤销阶段变化</button></div>}</div>)}</details></article>)}
    {source && <AssetDialog title="实际阶段变化" closeDisabled={state.busy || state.uncertain} onClose={() => { if (!state.busy && !state.uncertain) setEntryId('') }}><Result state={state} /><form onSubmit={event => { void save(event) }}><fieldset disabled={state.disabled || !allowed} className="pond-rule-fieldset"><legend>{operation === 'VOID' ? '撤销阶段变化' : operation === 'CORRECT' ? '更正阶段变化' : '记录阶段变化'} · {source.source_label}</legend>{operation !== 'VOID' && <><label>变化后阶段<select value={standardId} onChange={event => { setStandardId(event.target.value); state.edited() }}><option value="">未确定阶段</option>{standards.filter(standard => standard.species_id === source.species_id).map(standard => <option key={standard.standard_id} value={standard.standard_id}>{standard.stage_name}</option>)}</select></label><label><input type="checkbox" checked={active} onChange={event => { const next = event.target.checked; if (next !== active) { setActive(next); setActiveIntent(next ? 'ACTIVATE' : 'DEACTIVATE'); state.edited() } }} />仍在塘</label><div className="pond-rule-grid"><label>时间精度<select value={precision} onChange={event => { setPrecision(event.target.value as typeof precision); setWhen(''); state.edited() }}><option value="INSTANT">知道准确时间</option><option value="DATE_ONLY">只知道日期</option></select></label><label>{precision === 'DATE_ONLY' ? '实际日期' : '实际时间'}<input type={precision === 'DATE_ONLY' ? 'date' : 'datetime-local'} step={precision === 'INSTANT' ? '0.001' : undefined} value={when} required onChange={event => { setWhen(event.target.value); state.edited() }} /></label></div><p>{precision === 'DATE_ONLY' ? '基地时区：' + timeZoneLabel(state.data?.business_timezone) : '电脑时区：' + timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone)}</p></>}<label>变更原因<input value={reason} required maxLength={2000} onChange={event => { setReason(event.target.value); state.edited() }} /></label></fieldset><div className="alert-row-actions"><button type="button" disabled={state.busy || state.uncertain} onClick={() => setEntryId('')}>返回阶段列表</button><button type="submit" className="primary" disabled={state.busy || state.conflict || state.blocked || state.stale && !state.uncertain}>{state.busy ? '正在保存…' : state.uncertain ? '用原操作重试阶段变化' : '保存实际阶段变化'}</button></div></form></AssetDialog>}
  </section>
}
