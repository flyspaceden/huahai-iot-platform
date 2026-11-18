import './permission-workspace.css'
import { useEffect, useRef, useState } from 'react'
import { AssetDialog } from './AssetWorkspace'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import type { FarmResource } from './farmTypes'

type Row = FarmResource
type Kind = 'station_id' | 'group_id' | 'unit_id' | 'warehouse_id'
type Directory = { stations: Row[]; groups: Row[]; units: Row[]; warehouses: Row[] }
const kinds: Kind[] = ['station_id', 'group_id', 'unit_id', 'warehouse_id']
const keyOf = (scope: Row) => { const kind = kinds.find(key => scope[key]); return kind ? `${kind}:${scope[kind]}` : '' }

export default function FarmScopeEditor({ client, company, member, onClose, onSaved, onPendingChange }: { client: FarmClient; company: string; member: Row; onClose: () => void; onSaved: (result: Row) => void; onPendingChange?: (pending: boolean) => void }) {
  const [directory, setDirectory] = useState<Directory | null>(null), [error, setError] = useState(''), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [search, setSearch] = useState('')
  const initialScopes = member.scopes as Row[] ?? []
  const [selected, setSelected] = useState(() => new Map(initialScopes.map(scope => [keyOf(scope), scope])))
  const dirty = JSON.stringify([...selected.keys()].sort()) !== JSON.stringify([...new Set(initialScopes.map(keyOf))].sort())
  useEffect(() => { onPendingChange?.(busy || uncertain || dirty); return () => onPendingChange?.(false) }, [busy, uncertain, dirty, onPendingChange])
  const command = useRef(crypto.randomUUID()), submitted = useRef<Row | null>(null), lock = useRef(false), alive = useRef(true)
  useEffect(() => {
    alive.current = true
    const controller = new AbortController()
    client.request<Directory>(client.organizationPath(company, '/permission-resources'), 'GET', undefined, controller.signal).then(value => { if (!controller.signal.aborted) { if (!value || ['stations', 'groups', 'units', 'warehouses'].some(key => !Array.isArray(value[key as keyof Directory]))) throw new Error('授权资源目录未完整读取，请重新打开。'); setDirectory(value) } }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) })
    return () => { alive.current = false; controller.abort() }
  }, [client, company])
  const names = new Map<string, string>()
  if (directory) for (const [list, kind] of [['stations', 'station_id'], ['groups', 'group_id'], ['units', 'unit_id'], ['warehouses', 'warehouse_id']] as const) for (const row of directory[list]) names.set(`${kind}:${row[kind]}`, String(row.name))
  const matchesSearch = (row: Row) => !search.trim() || `${row.name} ${names.get(`station_id:${row.station_id}`) ?? ''} ${names.get(`group_id:${row.group_id}`) ?? ''}`.includes(search.trim())
  const searchEmpty = directory && search.trim() && ![...directory.stations, ...directory.groups, ...directory.units, ...directory.warehouses].some(matchesSearch)
  function toggle(kind: Kind, row: Row) {
    submitted.current = null; command.current = crypto.randomUUID()
    const key = `${kind}:${row[kind]}`
    setSelected(previous => { const next = new Map(previous); if (next.has(key)) next.delete(key); else next.set(key, { [kind]: row[kind] }); return next })
  }
  function resource(kind: Kind, row: Row) {
    const key = `${kind}:${row[kind]}`, periods = selected.has(key) ? initialScopes.filter(scope => keyOf(scope) === key) : []
    const inherited = kind !== 'station_id' && selected.has(`station_id:${row.station_id}`) ? '基地' : kind === 'unit_id' && selected.has(`group_id:${row.group_id}`) ? '管理组' : ''
    if (!matchesSearch(row)) return null
    return <label className="farm-scope-choice" key={key}><input type="checkbox" checked={selected.has(key)} onChange={() => toggle(kind, row)} /><span>{String(row.name)}{row.unit_type ? `（${({ POND: '塘', COOP: '鸡舍', FIELD: '地块', OTHER: '其他' } as Record<string, string>)[String(row.unit_type)] ?? row.unit_type}）` : ''}{inherited && <small>由已选{inherited}继承</small>}{periods.map((scope, index) => <small key={index}>现有授权时段：{scope.valid_from ? new Date(String(scope.valid_from)).toLocaleString() : '已生效'} 至 {scope.valid_until ? new Date(String(scope.valid_until)).toLocaleString() : '长期有效'}</small>)}{row.status === 'INACTIVE' && <small>档案已停用</small>}</span></label>
  }
  async function save(event: React.FormEvent) {
    event.preventDefault(); if (lock.current || !directory || conflict) return
    let sent = false
    lock.current = true; setBusy(true); setError('')
    try {
      const scopes = [...selected].flatMap(([key, scope]) => { const existing = initialScopes.filter(item => keyOf(item) === key); return existing.length ? existing : [scope] }).map(scope => Object.fromEntries(Object.entries(scope).filter(([key, value]) => (kinds.includes(key as Kind) || key === 'valid_from' || key === 'valid_until') && value !== null && value !== undefined)))
      if (scopes.length > 200) throw new Error('一次最多选择200项范围。可选择上级基地或管理组，继承其下资源。')
      const body = submitted.current ?? { client_command_id: command.current, expected_version: Number(member.version), scopes }
      submitted.current = body
      sent = true
      const result = await client.request<Row>(client.organizationPath(company, `/members/${member.membership_id}/scopes`), 'PUT', body)
      if (!result || result.membership_id !== member.membership_id || !Number.isSafeInteger(result.version) || Number(result.version) !== Number(member.version) + 1 || !Array.isArray(result.scopes)) throw new FarmRequestError('RESPONSE_INVALID', '资源范围保存回执未确认，请用原操作重试。')
      const applied = Object.hasOwn(result, 'applied_scopes'), confirmed = applied ? result.applied_scopes : result.scopes
      if (!Array.isArray(confirmed) || confirmed.length !== scopes.length || confirmed.some(row => !row || typeof row !== 'object' || kinds.filter(key => row[key] != null).length !== 1 || typeof row[kinds.find(key => row[key] != null)!] !== 'string')) throw new FarmRequestError('RESPONSE_INVALID', '资源范围保存回执未确认，请用原操作重试。')
      const unmatched = [...confirmed] as Row[]
      for (const scope of scopes) {
        const index = unmatched.findIndex(row => keyOf(row) === keyOf(scope) && ['valid_from', 'valid_until'].every(key => {
          if (scope[key] == null) return row[key] == null || !applied && key === 'valid_from' && typeof row[key] === 'string' && Number.isFinite(Date.parse(row[key] as string))
          return typeof row[key] === 'string' && Number.isFinite(Date.parse(row[key] as string)) && Date.parse(row[key] as string) === Date.parse(String(scope[key]))
        }))
        if (index < 0) throw new FarmRequestError('RESPONSE_INVALID', '资源范围保存回执未确认，请用原操作重试。')
        unmatched.splice(index, 1)
      }
      if (alive.current) onSaved(result)
    } catch (reason) {
      if (alive.current) {
        setError(farmError(reason))
        const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
        const status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0
        const unknown = uncertain || sent && (!code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_[25]|RETRYABLE|RESPONSE_INVALID/.test(code))
        setUncertain(unknown); setConflict(!unknown && code === 'VERSION_CONFLICT')
      }
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  return <AssetDialog title={`资源范围：${member.display_name ?? '公司成员'}`} closeDisabled={busy || uncertain || dirty} onClose={() => { if (!busy && !uncertain && !dirty) onClose() }}><div className="permission-scope-editor"><details className="farm-audit permission-scope-help"><summary>授权范围如何生效</summary><p className="boundary-note">勾选基地可继承其下管理组、生产单元和仓库；勾选管理组可继承组内生产单元。子级无需重复勾选，已有子级勾选会保留。继承仅在父级授权有效时段内生效。功能权限仍单独生效。</p></details>{member.scope_mode === 'ALL_COMPANY' && <p role="status">该成员当前为“公司全部范围”。此清单仅在成员授权模式改为“按授权范围”后限制资源访问。</p>}<div className="permission-selection-summary" aria-label="资源范围摘要"><strong>已选 {selected.size} 项</strong>{kinds.map((kind,index) => <span key={kind}>{['基地','管理组','塘与单元','仓库'][index]} {[...selected.keys()].filter(key => key.startsWith(kind+':')).length}</span>)}</div><p className="permission-owner-note">保存将替换本成员的资源范围；清空后保存将移除全部范围。</p>{!directory && !error && <p role="status">正在读取公司可授权资源…</p>}<form onSubmit={event => { void save(event) }}><fieldset className="farm-scope-tree permission-scope-tree" disabled={busy || uncertain || conflict || !directory}><label className="farm-search">按资源名称搜索<input type="search" value={search} placeholder="基地、管理组、塘或仓库" onChange={event => setSearch(event.target.value)} /></label>{directory && <>{searchEmpty && <p className="permission-empty" role="status">没有匹配的目录资源</p>}{directory.stations.map(station => <section className="permission-resource-group" key={String(station.station_id)}>{resource('station_id', station)}{directory.groups.filter(group => group.station_id === station.station_id).map(group => <div className="farm-scope-branch" key={String(group.group_id)}>{resource('group_id', group)}<div className="farm-scope-branch">{directory.units.filter(unit => unit.group_id === group.group_id).map(unit => resource('unit_id', unit))}</div></div>)}{directory.warehouses.filter(warehouse => warehouse.station_id === station.station_id).map(warehouse => <div className="farm-scope-branch" key={String(warehouse.warehouse_id)}>{resource('warehouse_id', warehouse)}</div>)}</section>)}{directory.warehouses.some(warehouse => !warehouse.station_id) && <section>{directory.warehouses.filter(warehouse => !warehouse.station_id).map(warehouse => resource('warehouse_id', warehouse))}</section>}{[...selected].filter(([key]) => !names.has(key)).map(([key, scope]) => <label className="farm-scope-choice" key={key}><input type="checkbox" checked onChange={() => toggle(kinds.find(kind => scope[kind])!, scope)} /><span>目录中未找到的现有范围（保留）<small>取消将移除此项现有授权</small></span></label>)}{!directory.stations.length && <p>当前公司还没有可授权的基地资源。</p>}</>}</fieldset>{uncertain && <p role="status">结果尚未确认，范围已锁定；请用同一操作重试获取回执。</p>}{conflict && <p role="status">成员版本已有变化；请关闭并重新打开成员，核对最新范围后保存。</p>}{error && <p role="alert" className="form-error">{error}</p>}<div className="drawer-actions permission-editor-footer"><button type="button" className="secondary" disabled={busy || uncertain} onClick={onClose}>{dirty ? '放弃修改并返回' : '返回成员设置'}</button><button type="submit" className="primary" disabled={busy || !directory || conflict}>{busy ? '正在保存…' : uncertain ? '用原操作重试' : '保存成员资源范围'}</button></div></form></div></AssetDialog>
}
