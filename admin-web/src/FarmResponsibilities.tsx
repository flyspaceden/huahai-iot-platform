import { useEffect, useRef, useState } from 'react'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import type { FarmResponsibilities as Responsibilities, FarmResponsibilityResources } from './farmTypes'

export default function FarmResponsibilities({ client, company, allowed }: { client: FarmClient; company: string; allowed: boolean }) {
  const [directory, setDirectory] = useState<{ company: string; value: FarmResponsibilityResources } | null>(null), [memberId, setMemberId] = useState(''), [current, setCurrent] = useState<Responsibilities | null>(null), [selected, setSelected] = useState<string[]>([])
  const [loadingDirectory, setLoadingDirectory] = useState(false), [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState(''), [search, setSearch] = useState(''), [refresh, setRefresh] = useState(0), [directoryRefresh, setDirectoryRefresh] = useState(0)
  const sequence = useRef(0), lock = useRef(false), submitted = useRef<Record<string, unknown> | null>(null), command = useRef(crypto.randomUUID())
  const resources = directory?.company === company && allowed ? directory.value : null
  useEffect(() => {
    const controller = new AbortController(); setDirectory(null); setMemberId(''); setError(''); setLoadingDirectory(false)
    if (!allowed) return () => controller.abort()
    setLoadingDirectory(true)
    client.request<FarmResponsibilityResources>(client.organizationPath(company, '/responsibility-resources'), 'GET', undefined, controller.signal).then(value => {
      if (controller.signal.aborted) return
      if (!value || !Array.isArray(value.units) || !Array.isArray(value.members)) throw new Error('负责单元目录未完整读取，请重试。')
      setDirectory({ company, value })
    }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted) setLoadingDirectory(false) })
    return () => controller.abort()
  }, [client, company, allowed, directoryRefresh])
  useEffect(() => {
    const ticket = ++sequence.current, controller = new AbortController(); setCurrent(null); setSelected([]); setLoading(false); setBusy(false); setUncertain(false); setConflict(false); setNotice(''); submitted.current = null; command.current = crypto.randomUUID(); lock.current = false
    if (!resources || !memberId || !resources.members.some(member => member.membership_id === memberId)) return () => controller.abort()
    setError(''); setLoading(true)
    client.request<Responsibilities>(client.organizationPath(company, `/members/${encodeURIComponent(memberId)}/responsibilities`), 'GET', undefined, controller.signal).then(value => {
      if (controller.signal.aborted || ticket !== sequence.current) return
      if (!value || value.membership_id !== memberId || !Number.isInteger(value.version) || value.version < 0 || !Array.isArray(value.unit_ids) || value.unit_ids.some(id => typeof id !== 'string') || new Set(value.unit_ids).size !== value.unit_ids.length) throw new Error('成员负责分配回执不完整，请重新读取。')
      setCurrent(value); setSelected(value.unit_ids)
    }).catch(reason => { if (!controller.signal.aborted && ticket === sequence.current) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted && ticket === sequence.current) setLoading(false) })
    return () => { controller.abort(); sequence.current += 1 }
  }, [client, company, resources, memberId, refresh])
  function toggle(id: string) {
    submitted.current = null; command.current = crypto.randomUUID(); setNotice('')
    setSelected(previous => previous.includes(id) ? previous.filter(value => value !== id) : [...previous, id])
  }
  async function save(event: React.FormEvent) {
    event.preventDefault(); if (lock.current || !allowed || !current || loading || conflict) return
    const ticket = sequence.current; lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      if (selected.length > 2000) throw new Error('一次最多分配2000个负责单元。')
      const body = submitted.current ?? { client_command_id: command.current, expected_version: current.version, unit_ids: selected }
      submitted.current = body
      const result = await client.request<Responsibilities>(client.organizationPath(company, `/members/${encodeURIComponent(memberId)}/responsibilities`), 'PUT', body)
      if (ticket !== sequence.current) return
      if (!result || result.membership_id !== memberId || !Number.isInteger(result.version) || result.version <= current.version || !Array.isArray(result.unit_ids) || JSON.stringify([...result.unit_ids].sort()) !== JSON.stringify([...selected].sort())) throw new FarmRequestError('RESPONSE_INVALID', '保存回执未确认，请用原操作重试。')
      setCurrent(result); setSelected(result.unit_ids); submitted.current = null; command.current = crypto.randomUUID(); setUncertain(false); setNotice('负责单元已保存。')
    } catch (reason) {
      if (ticket === sequence.current) { setError(farmError(reason)); const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''; setUncertain(/NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)); setConflict(code === 'VERSION_CONFLICT') }
    } finally { if (ticket === sequence.current) { lock.current = false; setBusy(false) } }
  }
  if (!allowed) return null
  const listed = resources?.units.filter(unit => !search || unit.name.includes(search)) ?? []
  return <section className="farm-section"><div className="farm-section-head"><h2>分配负责单元</h2><button type="button" className="secondary" disabled={busy || uncertain || loadingDirectory} onClick={() => setDirectoryRefresh(value => value + 1)}>刷新成员与单元</button></div><p>负责分配不改变数据权限。</p>{loadingDirectory && <p role="status">正在读取成员与生产单元…</p>}{resources && <form onSubmit={event => { void save(event) }}><label className="farm-search">公司成员<select aria-label="负责单元的公司成员" value={memberId} disabled={busy || uncertain} onChange={event => { setMemberId(event.target.value); setSearch('') }}><option value="">请选择成员</option>{resources.members.map(member => <option key={member.membership_id} value={member.membership_id}>{member.display_name}</option>)}</select></label>{!resources.members.length && <p>暂无可分配的公司成员。</p>}{loading && <p role="status">正在读取负责单元…</p>}{current && <><fieldset className="farm-scope-tree" disabled={busy || uncertain || conflict}><legend>已选 {selected.length} 个单元</legend><label className="farm-search">查找单元<input type="search" value={search} onChange={event => setSearch(event.target.value)} /></label>{listed.map(unit => <label className="farm-scope-choice" key={unit.unit_id}><input type="checkbox" checked={selected.includes(unit.unit_id)} onChange={() => toggle(unit.unit_id)} /><span>{unit.name}{unit.status !== 'ACTIVE' && <small>档案已停用</small>}</span></label>)}{selected.filter(id => !resources.units.some(unit => unit.unit_id === id)).map(id => <label className="farm-scope-choice" key={id}><input type="checkbox" checked onChange={() => toggle(id)} />已分配单元（目录暂不可用）</label>)}{!listed.length && <p>{resources.units.length ? '没有匹配的单元。' : '暂无可分配的生产单元。'}</p>}</fieldset><div className="farm-actions"><button type="submit" className="primary" disabled={busy || conflict}>{busy ? '正在保存…' : uncertain ? '用原操作重试分配' : '保存负责单元'}</button><button type="button" className="secondary" disabled={busy || uncertain || loading} onClick={() => setRefresh(value => value + 1)}>重新读取分配</button></div></>}{memberId && !current && !loading && <button type="button" className="secondary" onClick={() => setRefresh(value => value + 1)}>重试读取分配</button>}</form>}{uncertain && <p role="status">保存结果尚未确认，请用原操作重试。</p>}{conflict && <p role="status">分配已被他人修改，请重新读取后核对。</p>}{notice && <p role="status" className="farm-notice">{notice}</p>}{error && <p role="alert" className="form-error">{error}</p>}</section>
}
