import { timeZoneLabel } from './timeZoneLabel'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { farmError, type FarmClient } from './api/farm'
import type { FarmPage } from './farmTypes'
import './farm-unit-registry.css'
import { Button, ListFrame, useListView } from './design'
import { readAllUnits, unitFilters, unitOrder, unitSorts, useShowRow } from './farmUnitList'
import { readDenied } from './qualityReportRead'

type Unit = { unit_id: string; station_id: string; group_id: string; unit_type: string; name: string; code: string | null; code_aliases?: string[]; area_value: string | null; area_unit: string | null; status: string; version: number; created_at?: string }
type Parents = { stations: { station_id: string; name: string }[]; groups: { group_id: string; station_id: string; name: string }[] }
const validParents=(value:Parents)=>Array.isArray(value?.stations)&&Array.isArray(value?.groups)&&value.stations.every(row=>row&&typeof row.station_id==='string'&&!!row.station_id&&typeof row.name==='string')&&value.groups.every(row=>row&&typeof row.group_id==='string'&&!!row.group_id&&typeof row.station_id==='string'&&!!row.station_id&&typeof row.name==='string')
type History = { revision_id: string; created_at: string; reason: string | null; previous_unit_version: number; unit_version: number; before_value: Record<string, unknown>; after_value: Record<string, unknown> }
type Draft = { code: string; name: string; area_value: string; area_unit: string; group_id: string; reason: string }
const blank = (): Draft => ({ code: '', name: '', area_value: '', area_unit: '', group_id: '', reason: '' })
const fields: Record<string, string> = { name: '名称', code: '塘号', area_value: '面积', area_unit: '单位', status: '状态' }
const label = (value: unknown) => value === 'ACTIVE' ? '在用' : value === 'INACTIVE' ? '停用' : value == null || value === '' ? '未填写' : String(value)
const reasonCode = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''

// 新塘保存后外层会重读资料、把这里整块重挂一次：记住刚加的是哪口，重挂后翻到它那一页
let added: { company: string; unit: string; at: number } | null = null

export default function FarmUnitRegistry({ client, company, permissions, timezones = {}, onPendingChange, onSaved, initialStationId, onCreateGroup, createdGroup, onGroupReadDenied }: { client: FarmClient; company: string; permissions: string[]; timezones?: Record<string, string>; initialStationId?:string; onCreateGroup?:(station:string)=>void; createdGroup?:{group_id:string;station_id:string}|null; onGroupReadDenied?:()=>void; onPendingChange?: (pending: boolean) => void; onSaved?: () => void }) {
  const [rows, setRows] = useState<Unit[] | null>(null), [parents, setParents] = useState<Parents>({ stations: [], groups: [] })
  const [readFailed, setReadFailed] = useState(''), [reload, setReload] = useState(0), [fresh, setFresh] = useState('')
  const [selected, setSelected] = useState<Unit | null>(null), [creating, setCreating] = useState(false), [draft, setDraft] = useState<Draft>(blank)
  const [history, setHistory] = useState<History[]>([]), [historyCursor, setHistoryCursor] = useState<string | null>(null)
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [denied, setDenied] = useState(false), [conflict, setConflict] = useState(false), [uncertain, setUncertain] = useState(false)
  const [error, setError] = useState(''), [notice, setNotice] = useState('')
  const epoch = useRef(0), readEpoch = useRef(0), activeCompany = useRef(company), lock = useRef(false), readLock = useRef(false)
  const pending = useRef<{ path: string; method: string; body: Record<string, unknown> } | null>(null)
  const pendingCallback = useRef(onPendingChange); pendingCallback.current = onPendingChange
  useEffect(() => { pendingCallback.current?.(dirty() || busy || uncertain) }, [creating, selected, draft, busy, uncertain])
  useEffect(() => () => pendingCallback.current?.(false), [])
  const canRead = !denied && permissions.includes('structure.unit.read'), canCreate = !denied && permissions.includes('structure.unit.create'), canEdit = !denied && permissions.includes('structure.unit.update')
  activeCompany.current = company
  const path = (value: string) => client.organizationPath(company, value)
  const active = (ticket: number) => epoch.current === ticket && activeCompany.current === company
  const parentLabel = (unit: Unit) => [parents.stations.find(station => station.station_id === unit.station_id)?.name, parents.groups.find(group => group.group_id === unit.group_id)?.name].filter(Boolean).join(' / ')
  const list = useListView(rows && unitOrder(rows), {
    id: 'farm.ponds', scope: company,
    text: row => [row.name, row.code, ...row.code_aliases ?? [], parentLabel(row)],
    filters: unitFilters<Unit>(parents), sorts: unitSorts<Unit>(), natural: '在用的在前',
  })
  const show = useShowRow(list, rows ?? [], row => row.unit_id)
  function failed(failure: unknown) {
    const code = reasonCode(failure); setError(farmError(failure))
    if (['AUTH_REQUIRED', 'SCOPE_FORBIDDEN'].includes(code)) { setDenied(true); setRows([]); setSelected(null); setParents({ stations: [], groups: [] }); setDraft(blank()); setHistory([]); setCreating(false); pending.current = null; setUncertain(false) }
  }
  useEffect(() => {
    const ticket = ++epoch.current; readEpoch.current++; lock.current = false; readLock.current = false; pending.current = null
    setRows(null); setReadFailed(''); setFresh(''); setSelected(null); setDraft(blank()); setCreating(false); setHistory([]); setDenied(false); setError(''); setNotice(''); setBusy(false); setConflict(false); setUncertain(false)
    if (!permissions.some(code => ['structure.unit.read', 'structure.unit.create', 'structure.unit.update'].includes(code))) return
    readLock.current = true; setLoading(true)
    void Promise.all([
      client.request<Parents>(path('/pond-maps/options')),
      permissions.includes('structure.unit.read') ? readAllUnits<Unit>(query => client.request<FarmPage<Unit>>(path(query)), 'POND', () => active(ticket)) : Promise.resolve([]),
    ]).then(([nextParents, ponds]) => {
      if (!active(ticket)) return
      if (!validParents(nextParents)) throw new Error('塘档案目录未完整读取，请刷新工作台。')
      setParents(nextParents); setRows(ponds)
      if (added?.company === company && Date.now() - added.at < 60_000) { setFresh(added.unit); show(added.unit) }
      added = null
    }).catch(failure => {
      if (!active(ticket)) return
      // 看不了了：整块收起来；只是没读到：在列表的位置给“重试”
      if (!permissions.includes('structure.unit.read') || readDenied(failure)) failed(failure)
      setReadFailed(farmError(failure))
    }).finally(() => { if (active(ticket)) { readLock.current = false; setLoading(false) } })
    return () => { epoch.current++; readEpoch.current++ }
    // 公司或认证客户端切换时丢弃原范围，写权限仍由接口再次验证。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, company, permissions, reload])
  const [groupReadRetry,setGroupReadRetry]=useState(0),[groupReadError,setGroupReadError]=useState('')
  const creationStation=parents.stations.find(row=>row.station_id===initialStationId)??(parents.stations.length===1?parents.stations[0]:undefined)
  const creationGroups=creationStation?parents.groups.filter(row=>row.station_id===creationStation.station_id):parents.groups
  useEffect(()=>{
    if(!createdGroup||!permissions.some(code=>['structure.unit.read','structure.unit.create','structure.unit.update'].includes(code)))return
    let live=true;const ticket=epoch.current;setGroupReadError('')
    client.request<Parents>(path('/pond-maps/options')).then(next=>{if(!live||!active(ticket))return;if(!validParents(next))throw new Error('选项未完整读取');setParents(next);const targetStation=next.stations.find(row=>row.station_id===initialStationId)??(next.stations.length===1?next.stations[0]:undefined);const match=next.groups.find(row=>row.group_id===createdGroup.group_id&&row.station_id===createdGroup.station_id&&(!targetStation||row.station_id===targetStation.station_id));if(!match)throw new Error('新管理组选项尚未出现');setDraft(previous=>previous.group_id?previous:{...previous,group_id:match.group_id})}).catch(failure=>{if(live&&active(ticket)){setGroupReadError('管理组已创建，选项暂未读取，请重新读取选项。');if(['AUTH_REQUIRED','SCOPE_FORBIDDEN'].includes(reasonCode(failure))||failure&&typeof failure==='object'&&'status'in failure&&[401,403].includes(Number(failure.status))){failed(failure);onGroupReadDenied?.()}}})
    return()=>{live=false}
  },[createdGroup,groupReadRetry,client,company])
  async function open(unit: Unit, keepDraft = false) {
    if (lock.current || readLock.current || uncertain || !canRead) return
    // 点的就是正在改的这口塘：不重读，免得把没保存的内容盖掉
    if (!keepDraft && dirty()) { if (creating || selected?.unit_id !== unit.unit_id) setError('请先保存或放弃未保存的修改。'); return }
    const ticket = epoch.current, read = ++readEpoch.current, baseline = selected; readLock.current = true; setLoading(true); setError('')
    try {
      const next = await client.request<Unit>(path(`/units/${encodeURIComponent(unit.unit_id)}`))
      if (!active(ticket) || read !== readEpoch.current) return
      if (next.unit_id !== unit.unit_id || next.unit_type !== 'POND' || !Number.isSafeInteger(next.version)) throw new Error('塘档案回执不完整，请重试。')
      setSelected(next); setCreating(false); setConflict(false); setHistory([]); setHistoryCursor(null)
      setRows(previous => previous && previous.map(row => row.unit_id === next.unit_id ? next : row))
      setDraft(previous => {
        const nextDraft = { code: next.code || '', name: next.name, area_value: next.area_value || '', area_unit: next.area_unit || '', group_id: next.group_id, reason: '' }
        if (!keepDraft || !baseline) return nextDraft
        const merged = { ...nextDraft, reason: previous.reason }
        if (previous.code !== (baseline.code || '')) merged.code = previous.code
        if (previous.name !== baseline.name) merged.name = previous.name
        if (previous.area_value !== (baseline.area_value || '') || previous.area_unit !== (baseline.area_unit || '')) { merged.area_value = previous.area_value; merged.area_unit = previous.area_unit }
        return merged
      })
      if (keepDraft) setNotice('已更新当前档案，保留您编辑的字段，请核对后保存。')
    } catch (failure) { if (active(ticket) && read === readEpoch.current) failed(failure) } finally { if (active(ticket) && read === readEpoch.current) { readLock.current = false; setLoading(false) } }
  }
  async function readHistory() {
    if (!selected || !canRead || busy || readLock.current) return
    const ticket = epoch.current, read = readEpoch.current, unit = selected.unit_id; readLock.current = true; setLoading(true)
    try {
      const page = await client.request<FarmPage<History>>(path(`/units/${encodeURIComponent(unit)}/profile-history` + (historyCursor ? '?cursor=' + encodeURIComponent(historyCursor) : '')))
      if (!active(ticket) || read !== readEpoch.current) return
      if (!Array.isArray(page.items) || (page.has_more && (!page.next_cursor || page.next_cursor === historyCursor))) throw new Error('修改历史未完整读取，请重试。')
      setHistory(previous => [...previous, ...page.items.filter(row => !previous.some(old => old.revision_id === row.revision_id))]); setHistoryCursor(page.has_more ? page.next_cursor : null)
      if (!page.items.length && !history.length) setNotice('暂无修改历史。')
    } catch (failure) { if (active(ticket) && read === readEpoch.current) failed(failure) } finally { if (active(ticket) && read === readEpoch.current) { readLock.current = false; setLoading(false) } }
  }
  async function send(command: { path: string; method: string; body: Record<string, unknown> }) {
    if (lock.current || readLock.current || denied) return
    const ticket = epoch.current; readEpoch.current++; lock.current = true; pending.current ??= command; const frozen = pending.current
    let saved = false
    setBusy(true); setError(''); setNotice('')
    try {
      const next = await client.request<Unit>(frozen.path, frozen.method, frozen.body)
      if (!active(ticket)) return
      if (!next.unit_id || next.unit_type !== 'POND' || !Number.isSafeInteger(next.version) || (frozen.method === 'PATCH' && next.unit_id !== frozen.path.split('/').pop())) throw new Error('保存回执尚未确认，请继续确认原请求。')
      pending.current = null; setUncertain(false); setConflict(false); setCreating(false); setSelected(next); setHistory([]); setHistoryCursor(null)
      setRows(previous => previous?.some(row => row.unit_id === next.unit_id) ? previous.map(row => row.unit_id === next.unit_id ? next : row) : [next, ...previous ?? []])
      if (frozen.method === 'POST') { added = { company, unit: next.unit_id, at: Date.now() }; setFresh(next.unit_id); show(next.unit_id) }
      setDraft({ code: next.code || '', name: next.name, area_value: next.area_value || '', area_unit: next.area_unit || '', group_id: next.group_id, reason: '' })
      setNotice(next.status === 'INACTIVE' ? '塘已停用，历史与关联保留。' : '塘档案已保存。')
      saved = true
    } catch (failure) {
      if (!active(ticket)) return
      const code = reasonCode(failure); failed(failure)
      const known = Boolean(code) && !/NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)
      setUncertain(!known); setConflict(code === 'VERSION_CONFLICT'); if (known) pending.current = null
    } finally { if (active(ticket)) { lock.current = false; setBusy(false) } }
    if (saved && active(ticket)) onSaved?.()
  }
  function save(event: FormEvent) {
    event.preventDefault(); if (busy || readLock.current || uncertain || conflict || (creating ? !canCreate : !canEdit)) return
    const code = draft.code.trim(), name = draft.name.trim() || (code ? `${code.replace(/[#＃]$/, '').trim()}号塘` : '')
    if (creating && (!code || !name || !draft.group_id || !draft.area_value || !draft.area_unit)) { setError('请填写塘号、面积、单位并选择管理组。'); return }
    const areaChanged = creating || draft.area_value !== (selected?.area_value || '') || draft.area_unit !== (selected?.area_unit || '')
    if (areaChanged && (!/^(?:0|[1-9]\d{0,11})(?:\.\d{1,3})?$/.test(draft.area_value) || !/[1-9]/.test(draft.area_value))) {
      setError('面积须大于0，最多12位整数、3位小数。'); event.currentTarget.querySelector<HTMLInputElement>('input[aria-label="塘面积"]')?.focus(); return
    }
    if (creating) {
      void send({ path: path('/units'), method: 'POST', body: { client_command_id: crypto.randomUUID(), group_id: draft.group_id, unit_type: 'POND', name, code, area_value: draft.area_value, area_unit: draft.area_unit } }); return
    }
    if (!selected || !draft.reason.trim()) { setError('请填写修改原因。'); return }
    const body: Record<string, unknown> = { client_command_id: crypto.randomUUID(), expected_version: selected.version, reason: draft.reason.trim() }
    if (name !== selected.name) body.name = name
    if (code !== (selected.code || '')) body.code = code
    if (draft.area_value !== (selected.area_value || '') || draft.area_unit !== (selected.area_unit || '')) { body.area_value = draft.area_value; body.area_unit = draft.area_unit }
    if (Object.keys(body).length === 3) { discard(); setNotice('档案内容没有变化。'); return }
    void send({ path: path(`/units/${selected.unit_id}`), method: 'PATCH', body })
  }
  function toggleStatus() {
    if (!selected || !canEdit || busy || readLock.current || uncertain || conflict) return
    if (dirty(false)) { setError('请先保存或放弃塘号、名称和面积的修改，再停用或恢复。'); return }
    if (!draft.reason.trim()) { setError('请填写停用或恢复原因。'); return }
    void send({ path: path(`/units/${selected.unit_id}`), method: 'PATCH', body: { client_command_id: crypto.randomUUID(), expected_version: selected.version, status: selected.status === 'ACTIVE' ? 'INACTIVE' : 'ACTIVE', reason: draft.reason.trim() } })
  }
  function dirty(includeReason = true) {
    if (creating) return Object.entries(draft).some(([, value]) => Boolean(value))
    return Boolean(selected && (draft.code !== (selected.code || '') || draft.name !== selected.name || draft.area_value !== (selected.area_value || '') || draft.area_unit !== (selected.area_unit || '') || (includeReason && draft.reason)))
  }
  function discard() {
    if (busy || uncertain || readLock.current) return
    setDraft(selected ? { code: selected.code || '', name: selected.name, area_value: selected.area_value || '', area_unit: selected.area_unit || '', group_id: selected.group_id, reason: '' } : blank())
    if (creating) setCreating(false)
    setError(''); setNotice('未保存的修改已放弃。')
  }
  const historyTime = (value: string) => { const date = new Date(value), zone = selected && timezones[selected.station_id]; if (!Number.isFinite(date.getTime())) return '时间未提供'; try { return zone ? new Intl.DateTimeFormat('zh-CN', { timeZone: zone, dateStyle: 'short', timeStyle: 'short' }).format(date) + (' ' + timeZoneLabel(zone)) : date.toISOString().replace('T', ' ').slice(0, 19) + ' 协调世界时' } catch { return date.toISOString() } }
  if (!permissions.some(code => ['structure.unit.read', 'structure.unit.create', 'structure.unit.update'].includes(code))) return null
  const away = selected && dirty() && !list.rows.some(row => row.unit_id === selected.unit_id)
  return <section className="farm-section unit-registry" aria-label="塘档案管理"><header><h2>塘档案</h2>{canCreate && <Button variant="primary" disabled={busy || uncertain || loading} onClick={() => { if (dirty()) { setError('请先保存或放弃未保存的修改。'); return } readEpoch.current++; setCreating(true); setSelected(null); setDraft(blank()); setHistory([]); setConflict(false); setError(''); setNotice('') }}>新增塘</Button>}</header>
    {error && <p className="form-error" role="alert">{error}</p>}{notice && <p className="farm-notice" role="status">{notice}</p>}{loading && (rows || !canRead) && <p role="status">正在读取塘档案…</p>}
    {uncertain && <Button disabled={busy} onClick={() => { if (pending.current) void send(pending.current) }}>继续确认原请求</Button>}
    <div className={'unit-registry-layout' + (creating || selected ? '' : ' is-solo')}><div>
      {away && <p className="unit-registry-away" role="status"><span>{selected.code || selected.name} 有 1 处没保存</span><Button size="sm" onClick={() => show(selected.unit_id)}>回到这口塘</Button></p>}
      {(canRead || !!rows?.length) && <ListFrame list={{ ...list, failed: readFailed || undefined, retry: () => { if (dirty()) setError('请先保存或放弃未保存的修改。'); else setReload(value => value + 1) } }} label="塘档案" unit="口" search="塘号、旧号、名称" sortable empty="还没有塘">
        {list.rows.map(unit => <button type="button" className={'unit-registry-row ' + ((selected?.unit_id ?? fresh) === unit.unit_id ? 'selected' : '')} key={unit.unit_id} disabled={!canRead || busy || uncertain || loading} onClick={() => { void open(unit) }}><span><strong>{unit.code || unit.name}</strong>{!!unit.code_aliases?.length && <small>（旧号：{unit.code_aliases.join('、')}）</small>}<span style={{ display: 'block' }}>{parentLabel(unit)}</span></span><span>{unit.area_value ? `${unit.area_value} ${unit.area_unit || ''}` : '面积未填写'}</span><em>{unit.status === 'ACTIVE' ? '在用' : '停用'}</em></button>)}
      </ListFrame>}</div>
      {(creating || selected) && <form onSubmit={save} className="unit-registry-editor"><h3>{creating ? '新增塘' : `${selected?.code || selected?.name} · ${selected?.status === 'ACTIVE' ? '在用' : '停用'}`}</h3><fieldset disabled={busy || uncertain || loading || conflict || (!creating && !canEdit)}>
        <label>塘号<input aria-label="塘号" value={draft.code} maxLength={64} onChange={event => setDraft({ ...draft, code: event.target.value })} /></label><label>名称<input aria-label="塘名称" placeholder="默认按塘号命名" value={draft.name} maxLength={200} onChange={event => setDraft({ ...draft, name: event.target.value })} /></label>
        <label>面积<input aria-label="塘面积" inputMode="decimal" value={draft.area_value} onChange={event => setDraft({ ...draft, area_value: event.target.value })} /></label><label>单位<select aria-label="塘面积单位" value={draft.area_unit} onChange={event => setDraft({ ...draft, area_unit: event.target.value })}><option value="">请选择</option>{['亩', '平方米', '公顷'].map(unit => <option key={unit}>{unit}</option>)}</select></label>
        {creating ? <label>管理组<select aria-label="塘所属管理组" value={draft.group_id} onChange={event => setDraft({ ...draft, group_id: event.target.value })}><option value="">请选择</option>{creationGroups.map(group => <option key={group.group_id} value={group.group_id}>{[parents.stations.find(station => station.station_id === group.station_id)?.name, group.name].filter(Boolean).join(' / ')}</option>)}</select></label> : selected && <p>{parentLabel(selected)}</p>}{creating&&!creationGroups.length&&!createdGroup&&<p>暂无可选管理组。{permissions.includes('structure.group.create')&&canCreate&&creationStation&&onCreateGroup?<Button disabled={busy||uncertain||loading} onClick={()=>onCreateGroup(creationStation.station_id)}>新增管理组</Button>:'请联系公司负责人配置。'}</p>}{groupReadError&&<p role="status">{groupReadError}<button type="button" disabled={busy||uncertain} onClick={()=>setGroupReadRetry(value=>value+1)}>重新读取选项</button></p>}
        {!creating && canEdit && <label className="unit-registry-reason">修改原因<textarea aria-label="塘档案修改原因" value={draft.reason} maxLength={2000} onChange={event => setDraft({ ...draft, reason: event.target.value })} /></label>}
      </fieldset><div className="farm-actions">{(creating ? canCreate : canEdit) && <Button variant="primary" type="submit" disabled={busy || uncertain || loading || conflict}>{creating ? '确认新增塘' : '保存塘档案'}</Button>}{selected && canEdit && <Button disabled={busy || uncertain || loading || conflict} onClick={toggleStatus}>{selected.status === 'ACTIVE' ? '停用塘' : '恢复塘'}</Button>}{selected && canRead && <Button disabled={busy || uncertain || loading} onClick={() => { void open(selected, true) }}>重新读取档案</Button>}{selected && canRead && <Button disabled={busy || uncertain || loading} onClick={() => { void readHistory() }}>{historyCursor ? '更多修改历史' : '查看修改历史'}</Button>}</div>
        {(creating || dirty()) && <Button variant="text" size="sm" disabled={busy || uncertain || loading} onClick={discard}>{creating ? '取消新增塘' : '放弃未保存修改'}</Button>}
        {history.map(row => <article className="unit-registry-history" key={row.revision_id}><strong>版本 {row.previous_unit_version} → {row.unit_version}</strong><time>{historyTime(row.created_at)}</time>{Object.entries(fields).filter(([key]) => row.before_value[key] !== row.after_value[key]).map(([key, title]) => <p key={key}>{title}：{label(row.before_value[key])} → {label(row.after_value[key])}</p>)}{row.reason && <p>原因：{row.reason}</p>}</article>)}
      </form>}
    </div></section>
}
