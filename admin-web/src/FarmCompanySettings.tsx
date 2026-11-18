import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { FarmRequestError, farmError, type FarmClient } from './api/farm'
import type { FarmBootstrap, FarmPage } from './farmTypes'

type Member = { user_id: string; display_name: string; status: string }
type Directory = { organization_id: string; public_join_enabled: boolean; public_summary: string | null; version: number }
type Props = { client: FarmClient; company: string; userId: string; canManageReviewers: boolean; canManageDirectory: boolean; directoryVersion?: number; onSaved?: () => void; onPendingChange?: (pending: boolean) => void }
const codeOf = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
const statusOf = (error: unknown) => error && typeof error === 'object' && 'status' in error ? Number(error.status) : 0
const uncertainError = (error: unknown) => !codeOf(error) || statusOf(error) >= 500 || [408, 429].includes(statusOf(error)) || /NETWORK|HTTP_(?:2|5|408|429)|RETRYABLE|RESPONSE_INVALID/.test(codeOf(error))
const deniedError = (error: unknown) => [401, 403].includes(statusOf(error)) || /FORBIDDEN|^AUTH_|HTTP_(?:401|403)/.test(codeOf(error))

function useSettingsAccess(client: FarmClient, company: string, userId: string, allowed: boolean, permission: string) {
  const [access, setAccess] = useState(allowed), [checking, setChecking] = useState(false), [accessError, setAccessError] = useState('')
  const alive = useRef(true), authority = useRef(0), lastAllowed = useRef(allowed)
  if (lastAllowed.current !== allowed) { lastAllowed.current = allowed; authority.current++ }
  useEffect(() => { setAccess(allowed) }, [allowed])
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  function deny() { authority.current++; setAccess(false) }
  async function restore() {
    if (checking) return
    const ticket = authority.current; setChecking(true); setAccessError('')
    try {
      const value = await client.request<FarmBootstrap>(client.organizationPath(company, '/bootstrap'))
      if (!alive.current || ticket !== authority.current) return
      if (value.organization?.organization_id !== company || value.member?.user_id !== userId) throw new Error('登录身份已变化，请恢复原账号后核对本次设置。')
      if (!Array.isArray(value.member.permissions) || typeof value.member.is_company_permission_owner !== 'boolean') throw new Error('设置权限未完整读取，请重试。')
      const granted = value.member.is_company_permission_owner && value.member.permissions.includes('members.permission_manage') && value.member.permissions.includes(permission)
      authority.current++; setAccess(granted)
      if (!granted) setAccessError('当前账号没有此项设置权限，原内容已保留。')
    } catch (failure) { if (alive.current && ticket === authority.current) setAccessError(farmError(failure)) }
    finally { if (alive.current) setChecking(false) }
  }
  return { access, checking, accessError, alive, authority, deny, restore }
}

async function companyMembers(client: FarmClient, company: string, signal: AbortSignal) {
  const rows: Member[] = [], cursors = new Set<string>(); let cursor = ''
  for (let page = 0; page < 100; page++) {
    const query = new URLSearchParams({ limit: '200' }); if (cursor) query.set('cursor', cursor)
    const result = await client.request<FarmPage<Member>>(client.organizationPath(company, '/members?' + query), 'GET', undefined, signal)
    if (!result || !Array.isArray(result.items) || typeof result.has_more !== 'boolean' || result.items.some(row => !row || typeof row.user_id !== 'string' || !row.user_id || typeof row.display_name !== 'string' || typeof row.status !== 'string')) throw new Error('成员名单未完整读取，请重试。')
    rows.push(...result.items)
    if (rows.length > 10000 || new Set(rows.map(row => row.user_id)).size !== rows.length) throw new Error('成员名单未完整读取，请重试。')
    if (!result.has_more) return rows
    if (!result.next_cursor || cursors.has(result.next_cursor)) throw new Error('成员名单分页未完成，请重试。')
    cursors.add(result.next_cursor); cursor = result.next_cursor
  }
  throw new Error('成员名单过多，未完整读取前不能修改负责人。')
}

export default function FarmCompanySettings(props: Props) { return <CompanySettings key={props.company + ':' + props.userId} {...props} /> }
function CompanySettings({ client, company, userId, canManageReviewers, canManageDirectory, directoryVersion, onSaved, onPendingChange }: Props) {
  const callback = useRef(onPendingChange), pending = useRef({ reviewers: false, directory: false }); callback.current = onPendingChange
  const report = useCallback((kind: 'reviewers' | 'directory', value: boolean) => { pending.current[kind] = value; callback.current?.(pending.current.reviewers || pending.current.directory) }, [])
  const reviewersPending = useCallback((value: boolean) => report('reviewers', value), [report]), directoryPending = useCallback((value: boolean) => report('directory', value), [report])
  useEffect(() => () => { callback.current?.(false) }, [])
  return <div className="farm-actions" style={{ alignItems: 'stretch' }}>
    <ReviewerSettings client={client} company={company} userId={userId} allowed={canManageReviewers} directoryVersion={directoryVersion} onSaved={onSaved} onPendingChange={reviewersPending} />
    <DirectorySettings client={client} company={company} userId={userId} allowed={canManageDirectory} onSaved={onSaved} onPendingChange={directoryPending} />
  </div>
}

type SettingProps = Pick<Props, 'client' | 'company' | 'userId' | 'directoryVersion' | 'onSaved' | 'onPendingChange'> & { allowed: boolean }
function ReviewerSettings({ client, company, userId, allowed, directoryVersion = 0, onSaved, onPendingChange }: SettingProps) {
  const [members, setMembers] = useState<Member[] | null>(null), [selected, setSelected] = useState<string[]>([]), [original, setOriginal] = useState<string[]>([])
  const [reload, setReload] = useState(0), [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false)
  const [error, setError] = useState(''), [notice, setNotice] = useState(''), [search, setSearch] = useState('')
  const guard = useSettingsAccess(client, company, userId, allowed, 'members.reviewer_manage')
  const { alive, access, checking } = guard
  const dirty = JSON.stringify([...selected].sort()) !== JSON.stringify([...original].sort())
  const lock = useRef(false), pending = useRef<{ client_command_id: string; user_ids: string[] } | null>(null)
  useEffect(() => { onPendingChange?.(dirty || busy || uncertain || checking) }, [dirty, busy, uncertain, checking, onPendingChange])
  useEffect(() => () => { onPendingChange?.(false) }, [onPendingChange])
  useEffect(() => {
    const abort = new AbortController()
    if (!access || members && (dirty || pending.current || uncertain)) { setLoading(false); return () => abort.abort() }
    setLoading(true); setError(''); setNotice(''); setMembers(null)
    void Promise.all([companyMembers(client, company, abort.signal), client.request<FarmPage<{ user_id: string }>>(client.organizationPath(company, '/reviewers'), 'GET', undefined, abort.signal)]).then(([people, current]) => {
      if (abort.signal.aborted) return
      if (!current || !Array.isArray(current.items) || current.has_more !== false || current.items.some(row => !row || typeof row.user_id !== 'string' || !row.user_id)) throw new Error('负责人名单未完整读取，请重试。')
      const ids = [...new Set(current.items.map(row => row.user_id))]
      setMembers(people); setSelected(ids); setOriginal(ids)
    }).catch(failure => { if (!abort.signal.aborted) { setError(farmError(failure)); if (deniedError(failure)) guard.deny() } }).finally(() => { if (!abort.signal.aborted) setLoading(false) })
    return () => abort.abort()
  }, [client, company, access, reload, directoryVersion])
  const unavailable = selected.filter(id => !members?.some(member => member.user_id === id && member.status === 'ACTIVE'))
  async function save(event: FormEvent) {
    event.preventDefault(); if (lock.current || loading || !members || !access || checking) return
    if (!pending.current && unavailable.length) { setError('原负责人中有已停用或未找到的成员，请核对并明确取消后保存。'); return }
    if (!pending.current && selected.length > 100) { setError('最多选择100位复核负责人。'); return }
    const body = pending.current ?? { client_command_id: crypto.randomUUID(), user_ids: selected }
    const permission = guard.authority.current
    pending.current = body; lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      const result = await client.request<{ user_ids: string[] }>(client.organizationPath(company, '/reviewers'), 'PUT', body)
      if (!alive.current) return
      if (permission !== guard.authority.current) { setUncertain(true); setError('权限已变化，设置结果待核对；原操作已保留。'); return }
      if (!result || !Array.isArray(result.user_ids) || JSON.stringify([...result.user_ids].sort()) !== JSON.stringify([...body.user_ids].sort())) throw new FarmRequestError('RESPONSE_INVALID', '保存结果尚未确认，请用原操作重试。')
      pending.current = null; setUncertain(false); setOriginal(body.user_ids); setSelected(body.user_ids); setNotice('复核负责人已保存。'); onSaved?.()
    } catch (failure) { if (alive.current) {
      if (permission !== guard.authority.current) { setUncertain(true); setError('权限已变化，设置结果待核对；原操作已保留。'); return }
      const unknown = uncertain || uncertainError(failure)
      setError(farmError(failure)); setUncertain(unknown)
      if (deniedError(failure)) guard.deny()
      if (!unknown) pending.current = null
    } }
    finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  function discard() { if (busy || uncertain || checking) return; setSelected([...original]); pending.current = null; setError(''); setNotice('') }
  if (!access && !dirty && !uncertain && !busy) return null
  const listed = members?.filter(member => (member.status === 'ACTIVE' || original.includes(member.user_id)) && (!search || member.display_name.includes(search))) ?? []
  return <section className="farm-section" aria-label="公司复核负责人" style={{ flex: '1 1 360px', margin: 0 }}>
    {!access && <div className="farm-actions"><p role="status">当前没有负责人设置权限，原内容已保留。</p><button type="button" disabled={busy || checking} onClick={() => { void guard.restore() }}>{checking ? '正在读取权限…' : '重新读取负责人权限'}</button></div>}{guard.accessError && <p role="alert" className="form-error">{guard.accessError}</p>}
    {loading && <p role="status">正在读取复核负责人…</p>}{error && <p role="alert" className="form-error">{error}</p>}{notice && <p role="status">{notice}</p>}
    <form onSubmit={event => { void save(event) }}><fieldset className="farm-scope-tree" disabled={loading || busy || uncertain || !access || checking || !members}><legend>复核负责人 · 已选 {selected.length} 人</legend>
      <label className="farm-search">查找成员<input type="search" aria-label="查找复核负责人" value={search} onChange={event => setSearch(event.target.value)} /></label>
      {listed.map(member => <label className="farm-scope-choice" key={member.user_id}><input type="checkbox" checked={selected.includes(member.user_id)} disabled={member.status !== 'ACTIVE' && !selected.includes(member.user_id)} onChange={event => { pending.current = null; setNotice(''); setSelected(previous => event.target.checked ? [...previous, member.user_id] : previous.filter(id => id !== member.user_id)) }} /><span>{member.display_name}{member.status !== 'ACTIVE' && '（已停用，原负责人）'}</span></label>)}
      {original.filter(id => !members?.some(member => member.user_id === id)).map((id, index) => <label className="farm-scope-choice" key={id}><input type="checkbox" checked={selected.includes(id)} disabled={!selected.includes(id)} onChange={() => { pending.current = null; setSelected(previous => previous.filter(value => value !== id)) }} /><span>原负责人{index + 1}（成员目录未找到）</span></label>)}
      {members && !listed.length && <p>{search ? '没有匹配的成员。' : '暂无在职成员。'}</p>}
    </fieldset>{original.length > 0 && selected.length === 0 && <p role="status">保存后将不再指定复核负责人。</p>}{uncertain && <p role="status">保存结果尚未确认，名单已锁定。</p>}
      <div className="farm-actions"><button className="primary" type="submit" disabled={loading || busy || !access || checking || !members}>{busy ? '正在保存…' : uncertain ? '用原操作重试负责人设置' : '保存复核负责人'}</button>{dirty && <button className="secondary" type="button" disabled={busy || uncertain || checking} onClick={discard}>放弃负责人修改</button>}<button className="secondary" type="button" disabled={loading || busy || uncertain || !access || checking} onClick={() => { discard(); setMembers(null); setReload(value => value + 1) }}>{dirty && !uncertain ? '放弃修改并重新读取负责人' : '重新读取负责人'}</button></div>
    </form>
  </section>
}

function DirectorySettings({ client, company, userId, allowed, onSaved, onPendingChange }: SettingProps) {
  const [current, setCurrent] = useState<Directory | null>(null), [enabled, setEnabled] = useState(false), [summary, setSummary] = useState('')
  const [reload, setReload] = useState(0), [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false)
  const [error, setError] = useState(''), [notice, setNotice] = useState('')
  const guard = useSettingsAccess(client, company, userId, allowed, 'company.directory.update')
  const { alive, access, checking } = guard
  const dirty = Boolean(current && (enabled !== current.public_join_enabled || summary !== (current.public_summary ?? '')))
  const lock = useRef(false), keepDraft = useRef(false), draft = useRef({ current, enabled, summary }), pending = useRef<{ client_command_id: string; expected_version: number; public_join_enabled: boolean; public_summary: string } | null>(null)
  draft.current = { current, enabled, summary }
  useEffect(() => { onPendingChange?.(dirty || busy || uncertain || checking) }, [dirty, busy, uncertain, checking, onPendingChange])
  useEffect(() => () => { onPendingChange?.(false) }, [onPendingChange])
  useEffect(() => {
    const abort = new AbortController(), before = draft.current, preserve = keepDraft.current
    if (!access || current && (pending.current || uncertain) || current && dirty && !preserve) { setLoading(false); return () => abort.abort() }
    keepDraft.current = false; setLoading(true); setError('')
    void client.request<Directory>(client.organizationPath(company, '/directory-settings'), 'GET', undefined, abort.signal).then(value => {
      if (abort.signal.aborted) return
      if (!value || value.organization_id !== company || !Number.isSafeInteger(value.version) || value.version < 1 || typeof value.public_join_enabled !== 'boolean' || value.public_summary !== null && typeof value.public_summary !== 'string') throw new Error('公开申请设置未完整读取，请重试。')
      setCurrent(value); setEnabled(preserve && before.current && before.enabled !== before.current.public_join_enabled ? before.enabled : value.public_join_enabled); setSummary(preserve && before.current && before.summary !== (before.current.public_summary ?? '') ? before.summary : value.public_summary ?? ''); setConflict(false)
      if (preserve) setNotice('已读取最新设置，保留您修改的内容，请核对后保存。')
    }).catch(failure => { if (!abort.signal.aborted) { setError(farmError(failure)); if (deniedError(failure)) guard.deny() } }).finally(() => { if (!abort.signal.aborted) setLoading(false) })
    return () => abort.abort()
  }, [client, company, access, reload])
  async function save(event: FormEvent) {
    event.preventDefault(); if (lock.current || loading || !current || !access || conflict || checking) return
    const body = pending.current ?? { client_command_id: crypto.randomUUID(), expected_version: current.version, public_join_enabled: enabled, public_summary: summary }
    const permission = guard.authority.current
    pending.current = body; lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      const result = await client.request<Directory>(client.organizationPath(company, '/directory-settings'), 'PATCH', body)
      if (!alive.current) return
      if (permission !== guard.authority.current) { setUncertain(true); setError('权限已变化，设置结果待核对；原操作已保留。'); return }
      if (!result || result.organization_id !== company || !Number.isSafeInteger(result.version) || result.version <= body.expected_version || result.public_join_enabled !== body.public_join_enabled || (result.public_summary ?? '') !== body.public_summary) throw new FarmRequestError('RESPONSE_INVALID', '保存结果尚未确认，请用原操作重试。')
      pending.current = null; setUncertain(false); setCurrent(result); setEnabled(result.public_join_enabled); setSummary(result.public_summary ?? ''); setNotice('公开申请设置已保存。'); onSaved?.()
    } catch (failure) { if (alive.current) {
      if (permission !== guard.authority.current) { setUncertain(true); setError('权限已变化，设置结果待核对；原操作已保留。'); return }
      const unknown = uncertain || uncertainError(failure)
      setError(farmError(failure)); setUncertain(unknown); setConflict(!unknown && codeOf(failure) === 'VERSION_CONFLICT')
      if (deniedError(failure)) guard.deny()
      if (!unknown) pending.current = null
    } }
    finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  function discard() { if (busy || uncertain || checking) return; setEnabled(current?.public_join_enabled ?? false); setSummary(current?.public_summary ?? ''); pending.current = null; setError(''); setNotice('') }
  if (!access && !dirty && !uncertain && !busy) return null
  return <section className="farm-section" aria-label="公司公开申请设置" style={{ flex: '1 1 360px', margin: 0 }}>
    {!access && <div className="farm-actions"><p role="status">当前没有公开申请设置权限，原内容已保留。</p><button type="button" disabled={busy || checking} onClick={() => { void guard.restore() }}>{checking ? '正在读取权限…' : '重新读取公开设置权限'}</button></div>}{guard.accessError && <p role="alert" className="form-error">{guard.accessError}</p>}
    {loading && <p role="status">正在读取公开申请设置…</p>}{error && <p role="alert" className="form-error">{error}</p>}{notice && <p role="status">{notice}</p>}
    <form onSubmit={event => { void save(event) }}><fieldset className="farm-form-grid" disabled={loading || busy || uncertain || conflict || !access || checking || !current}><legend>公开申请</legend>
      <label className="farm-scope-choice"><input type="checkbox" checked={enabled} onChange={event => { setEnabled(event.target.checked); setNotice('') }} /><span>公开公司并接受加入申请</span></label>
      <label>公司简介<textarea aria-label="公司公开简介" rows={3} maxLength={2000} value={summary} onChange={event => { setSummary(event.target.value); setNotice('') }} /></label>
    </fieldset>{uncertain && <p role="status">保存结果尚未确认，设置已锁定。</p>}{conflict && <p role="status">设置已有更新，请重新读取并核对后保存。</p>}
      <div className="farm-actions"><button className="primary" type="submit" disabled={loading || busy || !access || checking || !current || conflict}>{busy ? '正在保存…' : uncertain ? '用原操作重试公开设置' : '保存公开申请设置'}</button>{dirty && <button className="secondary" type="button" disabled={busy || uncertain || checking} onClick={discard}>放弃公开设置修改</button>}<button className="secondary" type="button" disabled={loading || busy || uncertain || !access || checking} onClick={() => { keepDraft.current = true; setReload(value => value + 1) }}>重新读取公开设置</button></div>
    </form>
  </section>
}
