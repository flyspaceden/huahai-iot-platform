import { useEffect, useRef, useState } from 'react'
import { AssetDialog } from './AssetWorkspace'
import { FarmClient, farmError } from './api/farm'
import type { FarmResource } from './farmTypes'

type Row = FarmResource
type Kind = 'station_id' | 'group_id' | 'unit_id' | 'warehouse_id'
type Directory = { stations: Row[]; groups: Row[]; units: Row[]; warehouses: Row[] }
const kinds: Kind[] = ['station_id', 'group_id', 'unit_id', 'warehouse_id']
const keyOf = (scope: Row) => { const kind = kinds.find(key => scope[key]); return kind ? `${kind}:${scope[kind]}` : '' }

export default function FarmScopeEditor({ client, company, member, onClose, onSaved }: { client: FarmClient; company: string; member: Row; onClose: () => void; onSaved: (result: Row) => void }) {
  const [directory, setDirectory] = useState<Directory | null>(null), [error, setError] = useState(''), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [search, setSearch] = useState('')
  const initialScopes = member.scopes as Row[] ?? []
  const [selected, setSelected] = useState(() => new Map(initialScopes.map(scope => [keyOf(scope), scope])))
  const command = useRef(crypto.randomUUID()), submitted = useRef<Row | null>(null), lock = useRef(false), alive = useRef(true)
  useEffect(() => {
    alive.current = true
    const controller = new AbortController()
    client.request<Directory>(client.organizationPath(company, '/permission-resources'), 'GET', undefined, controller.signal).then(value => { if (!controller.signal.aborted) setDirectory(value) }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) })
    return () => { alive.current = false; controller.abort() }
  }, [client, company])
  const names = new Map<string, string>()
  if (directory) for (const [list, kind] of [['stations', 'station_id'], ['groups', 'group_id'], ['units', 'unit_id'], ['warehouses', 'warehouse_id']] as const) for (const row of directory[list]) names.set(`${kind}:${row[kind]}`, String(row.name))
  function toggle(kind: Kind, row: Row) {
    submitted.current = null; command.current = crypto.randomUUID()
    const key = `${kind}:${row[kind]}`
    setSelected(previous => { const next = new Map(previous); if (next.has(key)) next.delete(key); else next.set(key, { [kind]: row[kind] }); return next })
  }
  function resource(kind: Kind, row: Row) {
    const key = `${kind}:${row[kind]}`, periods = selected.has(key) ? initialScopes.filter(scope => keyOf(scope) === key) : []
    const inherited = kind !== 'station_id' && selected.has(`station_id:${row.station_id}`) ? '基地' : kind === 'unit_id' && selected.has(`group_id:${row.group_id}`) ? '管理组' : ''
    if (search && !`${row.name} ${names.get(`station_id:${row.station_id}`) ?? ''} ${names.get(`group_id:${row.group_id}`) ?? ''}`.includes(search)) return null
    return <label className="farm-scope-choice" key={key}><input type="checkbox" checked={selected.has(key)} onChange={() => toggle(kind, row)} /><span>{String(row.name)}{row.unit_type ? `（${({ POND: '塘', COOP: '鸡舍', FIELD: '地块', OTHER: '其他' } as Record<string, string>)[String(row.unit_type)] ?? row.unit_type}）` : ''}{inherited && <small>由已选{inherited}继承</small>}{periods.map((scope, index) => <small key={index}>现有授权时段：{scope.valid_from ? new Date(String(scope.valid_from)).toLocaleString() : '已生效'} 至 {scope.valid_until ? new Date(String(scope.valid_until)).toLocaleString() : '长期有效'}</small>)}{row.status === 'INACTIVE' && <small>档案已停用</small>}</span></label>
  }
  async function save(event: React.FormEvent) {
    event.preventDefault(); if (lock.current || !directory || conflict) return
    lock.current = true; setBusy(true); setError('')
    try {
      const scopes = [...selected].flatMap(([key, scope]) => { const existing = initialScopes.filter(item => keyOf(item) === key); return existing.length ? existing : [scope] }).map(scope => Object.fromEntries(Object.entries(scope).filter(([key, value]) => (kinds.includes(key as Kind) || key === 'valid_from' || key === 'valid_until') && value !== null && value !== undefined)))
      if (scopes.length > 200) throw new Error('一次最多选择200项范围。可选择上级基地或管理组，继承其下资源。')
      const body = submitted.current ?? { client_command_id: command.current, expected_version: Number(member.version), scopes }
      submitted.current = body
      const result = await client.request<Row>(client.organizationPath(company, `/members/${member.membership_id}/scopes`), 'PUT', body)
      if (alive.current) onSaved(result)
    } catch (reason) {
      if (alive.current) {
        setError(farmError(reason))
        const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
        setUncertain(/NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)); setConflict(code === 'VERSION_CONFLICT')
      }
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  return <AssetDialog title={`资源范围：${member.display_name ?? '公司成员'}`} onClose={() => { if (!busy) onClose() }}><p className="boundary-note">勾选基地可继承其下管理组、生产单元和仓库；勾选管理组可继承组内生产单元。子级无需重复勾选，已有子级勾选会保留。继承仅在父级授权有效时段内生效。功能权限仍单独生效。</p>{member.scope_mode === 'ALL_COMPANY' && <p role="status">该成员当前为“公司全部范围”。此清单仅在成员授权模式改为“按授权范围”后限制资源访问。</p>}<p>保存将整体替换范围，当前已选 {selected.size} 项；清空后保存会移除全部资源范围。</p>{!directory && !error && <p role="status">正在读取公司可授权资源…</p>}<form onSubmit={event => { void save(event) }}><fieldset className="farm-scope-tree" disabled={busy || uncertain || conflict || !directory}><label className="farm-search">按资源名称搜索<input type="search" value={search} onChange={event => setSearch(event.target.value)} /></label>{directory && <>{directory.stations.map(station => <section key={String(station.station_id)}><h3>{resource('station_id', station)}</h3>{directory.groups.filter(group => group.station_id === station.station_id).map(group => <div className="farm-scope-branch" key={String(group.group_id)}>{resource('group_id', group)}<div className="farm-scope-branch">{directory.units.filter(unit => unit.group_id === group.group_id).map(unit => resource('unit_id', unit))}</div></div>)}{directory.warehouses.filter(warehouse => warehouse.station_id === station.station_id).map(warehouse => <div className="farm-scope-branch" key={String(warehouse.warehouse_id)}>{resource('warehouse_id', warehouse)}</div>)}</section>)}{directory.warehouses.some(warehouse => !warehouse.station_id) && <section><h3>公司总仓</h3>{directory.warehouses.filter(warehouse => !warehouse.station_id).map(warehouse => resource('warehouse_id', warehouse))}</section>}{[...selected].filter(([key]) => !names.has(key)).map(([key, scope]) => <label className="farm-scope-choice" key={key}><input type="checkbox" checked onChange={() => toggle(kinds.find(kind => scope[kind])!, scope)} /><span>目录中未找到的现有范围（保留）<small>取消将移除此项现有授权</small></span></label>)}{!directory.stations.length && <p>当前公司还没有可授权的基地资源。</p>}</>}</fieldset>{uncertain && <p role="status">结果尚未确认，范围已锁定；请用同一操作重试获取回执。</p>}{conflict && <p role="status">成员版本已有变化；请关闭并重新打开成员，核对最新范围后保存。</p>}{error && <p role="alert" className="form-error">{error}</p>}<div className="drawer-actions"><button type="button" className="secondary" disabled={busy} onClick={onClose}>关闭</button><button type="submit" className="primary" disabled={busy || !directory || conflict}>{busy ? '正在保存…' : uncertain ? '用原操作重试' : '保存成员资源范围'}</button></div></form></AssetDialog>
}
