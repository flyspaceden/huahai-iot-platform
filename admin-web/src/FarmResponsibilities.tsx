import './permission-workspace.css'
import { useEffect, useRef, useState } from 'react'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import type { FarmBootstrap, FarmResponsibilities as Responsibilities, FarmResponsibilityResources } from './farmTypes'

type Props = { client: FarmClient; company: string; userId: string; allowed: boolean; selectedMemberId?: string; onPendingChange?: (pending: boolean) => void }
const reasonCode = (reason: unknown) => reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
const unknownFailure = (reason: unknown) => { const code = reasonCode(reason), status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0; return !code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_(?:2|5|408|429)|RETRYABLE|RESPONSE_INVALID/.test(code) }
export default function FarmResponsibilities(props: Props) { return <ResponsibilitiesEditor key={props.company + ':' + props.userId} {...props} /> }
function ResponsibilitiesEditor({ client, company, userId, allowed, selectedMemberId, onPendingChange }: Props) {
  const [directory, setDirectory] = useState<{ company: string; value: FarmResponsibilityResources } | null>(null), [memberId, setMemberId] = useState(''), [current, setCurrent] = useState<Responsibilities | null>(null), [selected, setSelected] = useState<string[]>([])
  const [loadingDirectory, setLoadingDirectory] = useState(false), [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState(''), [search, setSearch] = useState(''), [refresh, setRefresh] = useState(0), [directoryRefresh, setDirectoryRefresh] = useState(0)
  const sequence = useRef(0), lock = useRef(false), submitted = useRef<Record<string, unknown> | null>(null), command = useRef(crypto.randomUUID())
  const resources = directory?.company === company ? directory.value : null, targetMemberId = selectedMemberId === undefined ? memberId : selectedMemberId
  const [access, setAccess] = useState(allowed), [checking, setChecking] = useState(false)
  const authority = useRef(0), lastAllowed = useRef(allowed)
  if (lastAllowed.current !== allowed) { lastAllowed.current = allowed; authority.current += 1 }
  useEffect(() => { setAccess(allowed) }, [allowed])
  const loadedContext = useRef(''), loadedRefresh = useRef(0)
  const callback = useRef(onPendingChange); callback.current = onPendingChange
  const dirty = !!current && JSON.stringify([...selected].sort()) !== JSON.stringify([...current.unit_ids].sort())
  useEffect(() => { callback.current?.(dirty || busy || uncertain || checking) }, [dirty, busy, uncertain, checking])
  useEffect(() => () => { sequence.current += 1; callback.current?.(false) }, [])
  useEffect(() => {
    const controller = new AbortController(); setLoadingDirectory(false)
    if (!access) return () => controller.abort()
    if (directory?.company !== company) { setDirectory(null); setMemberId('') }
    setError('')
    setLoadingDirectory(true)
    client.request<FarmResponsibilityResources>(client.organizationPath(company, '/responsibility-resources'), 'GET', undefined, controller.signal).then(value => {
      if (controller.signal.aborted) return
      if (!value || !Array.isArray(value.units) || !Array.isArray(value.members)) throw new Error('负责单元目录未完整读取，请重试。')
      setDirectory({ company, value })
    }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted) setLoadingDirectory(false) })
    return () => controller.abort()
  }, [client, company, access, directoryRefresh])
  useEffect(() => {
    const context = company + ':' + targetMemberId
    if (loadedContext.current === context && loadedRefresh.current === refresh && (submitted.current || dirty || busy || uncertain)) return
    loadedContext.current = context; loadedRefresh.current = refresh
    const ticket = ++sequence.current, controller = new AbortController(); setCurrent(null); setSelected([]); setLoading(false); setBusy(false); setUncertain(false); setConflict(false); setNotice(''); submitted.current = null; command.current = crypto.randomUUID(); lock.current = false
    if (!resources || !targetMemberId || !resources.members.some(member => member.membership_id === targetMemberId)) return () => controller.abort()
    setError(''); setLoading(true)
    client.request<Responsibilities>(client.organizationPath(company, `/members/${encodeURIComponent(targetMemberId)}/responsibilities`), 'GET', undefined, controller.signal).then(value => {
      if (controller.signal.aborted || ticket !== sequence.current) return
      if (!value || value.membership_id !== targetMemberId || !Number.isInteger(value.version) || value.version < 0 || !Array.isArray(value.unit_ids) || value.unit_ids.some(id => typeof id !== 'string') || new Set(value.unit_ids).size !== value.unit_ids.length) throw new Error('成员负责分配回执不完整，请重新读取。')
      setCurrent(value); setSelected(value.unit_ids)
    }).catch(reason => { if (!controller.signal.aborted && ticket === sequence.current) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted && ticket === sequence.current) setLoading(false) })
    return () => controller.abort()
  }, [client, company, resources, targetMemberId, refresh])
  function toggle(id: string) {
    if (!access || busy || uncertain || conflict || loading || checking) return
    submitted.current = null; command.current = crypto.randomUUID(); setNotice('')
    setSelected(previous => previous.includes(id) ? previous.filter(value => value !== id) : [...previous, id])
  }
  async function save(event: React.FormEvent) {
    event.preventDefault(); if (lock.current || !access || !current || loading || conflict || checking || !resources?.members.some(member => member.membership_id === targetMemberId)) return
    const ticket = sequence.current, permission = authority.current; let dispatched = false; lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      if (selected.length > 2000) throw new Error('一次最多分配2000个负责单元。')
      const body = submitted.current ?? { client_command_id: command.current, expected_version: current.version, unit_ids: selected }
      submitted.current = body
      dispatched = true
      const result = await client.request<Responsibilities>(client.organizationPath(company, `/members/${encodeURIComponent(targetMemberId)}/responsibilities`), 'PUT', body)
      if (ticket !== sequence.current) return
      if (permission !== authority.current) { setUncertain(true); setError('权限已变化，分配结果待核对；原操作已保留。'); return }
      if (!result || result.membership_id !== targetMemberId || !Number.isInteger(result.version) || result.version <= current.version || !Array.isArray(result.unit_ids) || JSON.stringify([...result.unit_ids].sort()) !== JSON.stringify([...selected].sort())) throw new FarmRequestError('RESPONSE_INVALID', '保存回执未确认，请用原操作重试。')
      setCurrent(result); setSelected(result.unit_ids); submitted.current = null; command.current = crypto.randomUUID(); setUncertain(false); setNotice('负责单元已保存。')
    } catch (reason) {
      if (ticket === sequence.current) {
        if (permission !== authority.current) { setUncertain(true); setError('权限已变化，分配结果待核对；原操作已保留。'); return }
        const code = reasonCode(reason), status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0, denied = [401, 403].includes(status) || /FORBIDDEN|^AUTH_/.test(code), unknown = dispatched && (uncertain || unknownFailure(reason))
        setError(farmError(reason)); setUncertain(unknown); setConflict(!unknown && code === 'VERSION_CONFLICT')
        if (denied) { authority.current += 1; setAccess(false) }
      }
    } finally { if (ticket === sequence.current) { lock.current = false; setBusy(false) } }
  }
  function discard() { if (busy || uncertain || checking) return; setSelected([...(current?.unit_ids ?? [])]); submitted.current = null; command.current = crypto.randomUUID(); setNotice('') }
  async function refreshAccess() {
    if (busy || checking) return
    const ticket = sequence.current, permission = authority.current; setChecking(true); setError('')
    try {
      const bootstrap = await client.request<FarmBootstrap>(client.organizationPath(company, '/bootstrap'))
      if (ticket !== sequence.current || permission !== authority.current) return
      if (bootstrap.organization?.organization_id !== company || bootstrap.member?.user_id !== userId) throw new Error('登录身份已变化，请恢复原账号后核对本次分配。')
      if (!Array.isArray(bootstrap.member.permissions)) throw new Error('分配权限尚未完整读取，请重试。')
      const available = bootstrap.member.permissions.includes('members.responsibility_manage')
      authority.current += 1; setAccess(available)
      if (!available) setError('当前账号没有负责分配权限，原操作已保留。')
      else if (!current) setRefresh(value => value + 1)
    } catch (reason) { if (ticket === sequence.current && permission === authority.current) setError(farmError(reason)) }
    finally { if (ticket === sequence.current) setChecking(false) }
  }
  if (!access) return <section className="farm-section"><p role="status">权限已变化，原分配和操作已保留。恢复权限后可继续核对。</p><div className="farm-actions"><button type="button" disabled={busy || checking} onClick={() => { void refreshAccess() }}>{checking ? '正在读取权限…' : '重新读取分配权限'}</button>{dirty && <button type="button" disabled={busy || uncertain || checking} onClick={discard}>放弃未保存修改</button>}</div>{error && <p role="alert" className="form-error">{error}</p>}</section>
  const listed = resources?.units.filter(unit => !search || unit.name.includes(search)) ?? []
  return <section className="farm-section permission-responsibilities"><div className="farm-section-head">{selectedMemberId !== undefined && resources?.members.some(member => member.membership_id === targetMemberId) && <strong>{resources.members.find(member => member.membership_id === targetMemberId)?.display_name}</strong>}<button type="button" className="secondary" disabled={dirty || busy || uncertain || loadingDirectory || checking} onClick={() => setDirectoryRefresh(value => value + 1)}>刷新成员与单元</button></div>{loadingDirectory && <p role="status">正在读取成员与生产单元…</p>}{resources && <form onSubmit={event => { void save(event) }}>{selectedMemberId === undefined && <label className="farm-search">公司成员<select aria-label="负责单元的公司成员" value={memberId} disabled={dirty || busy || uncertain || checking} onChange={event => { setMemberId(event.target.value); setSearch('') }}><option value="">请选择成员</option>{resources.members.map(member => <option key={member.membership_id} value={member.membership_id}>{member.display_name}</option>)}</select></label>}{selectedMemberId !== undefined && !resources.members.some(member => member.membership_id === targetMemberId) && <p role="alert">当前成员不在可分配目录中，请刷新后核对。</p>}{!resources.members.length && <p>暂无可分配的公司成员。</p>}{loading && <p role="status">正在读取负责单元…</p>}{current && <><fieldset className="farm-scope-tree permission-scope-tree" disabled={busy || uncertain || conflict || checking}><legend className="permission-selection-legend">已选 {selected.length} 个单元</legend><label className="farm-search">查找单元<input type="search" value={search} onChange={event => setSearch(event.target.value)} /></label>{listed.map(unit => <label className="farm-scope-choice" key={unit.unit_id}><input type="checkbox" checked={selected.includes(unit.unit_id)} onChange={() => toggle(unit.unit_id)} /><span>{unit.name}{unit.status !== 'ACTIVE' && <small>档案已停用</small>}</span></label>)}{selected.filter(id => !resources.units.some(unit => unit.unit_id === id)).map(id => <label className="farm-scope-choice" key={id}><input type="checkbox" checked onChange={() => toggle(id)} />已分配单元（目录暂不可用）</label>)}{!listed.length && <p>{resources.units.length ? '没有匹配的单元。' : '暂无可分配的生产单元。'}</p>}</fieldset><div className="farm-actions permission-editor-footer">{dirty && <button type="button" className="secondary" disabled={busy || uncertain} onClick={discard}>放弃未保存修改</button>}<button type="submit" className="primary" disabled={busy || conflict || checking}>{busy ? '正在保存…' : uncertain ? '用原操作重试分配' : '保存负责单元'}</button><button type="button" className="secondary" disabled={busy || uncertain || loading || checking} onClick={() => setRefresh(value => value + 1)}>{dirty ? '放弃修改并重新读取分配' : '重新读取分配'}</button></div></>}{targetMemberId && resources.members.some(member => member.membership_id === targetMemberId) && !current && !loading && <button type="button" className="secondary" onClick={() => setRefresh(value => value + 1)}>重试读取分配</button>}</form>}{uncertain && <p role="status">保存结果尚未确认，请用原操作重试。</p>}{conflict && <p role="status">分配已被他人修改，请重新读取后核对。</p>}{notice && <p role="status" className="farm-notice">{notice}</p>}{error && <p role="alert" className="form-error">{error}</p>}</section>
}
