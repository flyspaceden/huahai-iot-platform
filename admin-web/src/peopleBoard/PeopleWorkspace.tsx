import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { plainError } from '../pondBoard/api'
import '../pondBoard/pondBoard.css'
import { shortTime } from '../pondBoard/time'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import '../deviceBoard/deviceBoard.css'
import { identityLabels, peopleApi, possibleDuplicates, roleLabels, type JoinRequest, type Member, type Role } from './api'

type Editing = { kind: 'approve'; request: JoinRequest } | { kind: 'reject'; request: JoinRequest } | { kind: 'configure'; member: Member } | null

const nameOf = (m: { applicant_name?: string | null; display_name?: string | null }) => m.applicant_name || m.display_name || '未填姓名'

export default function PeopleWorkspace({ local = false }: { local?: boolean }) {
  const { client, companies, org, bootstrap, error, setError, choose, permissions } = useFarmCompany(local)
  const [members, setMembers] = useState<Member[] | null>(null)
  const [requests, setRequests] = useState<JoinRequest[]>([])
  const [query, setQuery] = useState('')
  const [editing, setEditing] = useState<Editing>(null)
  const [role, setRole] = useState<Role>('FARMER')
  const [units, setUnits] = useState<string[] | 'ALL'>([])
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState('')
  const [notice, setNotice] = useState('')

  const canReview = permissions.has('members.join_review')
  const canManage = permissions.has('members.update')
  const ponds = (bootstrap?.units ?? []).filter(u => u.status !== 'INACTIVE')

  const load = useCallback(async () => {
    if (!org) return
    try {
      setMembers(await peopleApi.members(client, org))
      if (canReview) setRequests((await peopleApi.joinRequests(client, org)).items)
    } catch (reason) {
      setError(plainError(reason, '人员名单没有读取成功。'))
    }
  }, [client, org, canReview, setError])
  useEffect(() => { void load() }, [load])

  const duplicates = useMemo(() => possibleDuplicates(members ?? []), [members])
  const shown = (members ?? []).filter(m => m.status !== 'LEFT' && (!query.trim()
    || nameOf(m).includes(query.trim()) || (m.contact_phone ?? '').includes(query.trim())))

  async function openConfigure(member: Member) {
    setFormError('')
    setRole(member.role_code)
    setUnits(member.scope_mode === 'ALL_COMPANY' ? 'ALL' : [])
    setEditing({ kind: 'configure', member })
    if (member.scope_mode === 'SCOPED') {
      try {
        const result = await peopleApi.scopes(client, org, member)
        const rows = Array.isArray(result) ? result : result.items ?? []
        setUnits(rows.map(r => r.unit_id).filter((id): id is string => Boolean(id)))
      } catch (reason) {
        setFormError(plainError(reason, '这个人现在管理哪些塘没有读取成功，请关闭后重试。'))
      }
    }
  }

  function openApprove(request: JoinRequest) {
    setFormError('')
    setRole('FARMER')
    setUnits([])
    setEditing({ kind: 'approve', request })
  }

  async function act(work: () => Promise<unknown>, message: string) {
    setBusy(true)
    setFormError('')
    try {
      await work()
      setEditing(null)
      setNotice(message)
      await load()
    } catch (reason) {
      setFormError(plainError(reason))
    } finally {
      setBusy(false)
    }
  }

  function save(event: FormEvent) {
    event.preventDefault()
    if (!editing || busy) return
    if (editing.kind === 'reject') {
      if (!reason.trim()) { setFormError('请写一句不通过的原因，申请人能看到'); return }
      void act(() => peopleApi.reject(client, org, editing.request, reason.trim()), `已处理：${nameOf(editing.request)} 暂不通过`)
      return
    }
    if (units !== 'ALL' && !units.length) { setFormError('请至少选一口塘，或选择“全公司”'); return }
    if (editing.kind === 'approve') {
      void act(() => peopleApi.approve(client, org, editing.request, role, units), `已通过：${nameOf(editing.request)}`)
    } else {
      void act(() => peopleApi.configure(client, org, editing.member, role, units), `已保存：${nameOf(editing.member)}`)
    }
  }

  function toggleUnit(id: string) {
    const current = units === 'ALL' ? [] : units
    setUnits(current.includes(id) ? current.filter(u => u !== id) : [...current, id])
  }

  return (
    <section className="farm-workspace pond-board">
      <header className="pond-head">
        <h1>人员</h1>
        <div className="pond-filters">
          {companies && companies.length > 1 && (
            <label>公司
              <select value={org} onChange={e => void choose(e.target.value)}>
                <option value="">请选择公司</option>
                {companies.map(c => <option key={c.organization_id} value={c.organization_id}>{c.name}</option>)}
              </select>
            </label>
          )}
          {org && <label>找人<input value={query} onChange={e => setQuery(e.target.value)} placeholder="姓名或手机号" /></label>}
        </div>
      </header>
      {error && <p className="form-error" role="alert">{error}</p>}
      {companies && companies.length > 1 && !org && !error && <p className="pond-empty">请先在右上角选择公司。</p>}
      {notice && <p className="pond-notice" role="status">{notice}</p>}

      {org && canReview && requests.length > 0 && (
        <section aria-label="加入申请">
          <h2 className="people-h2">加入申请（{requests.length}）</h2>
          <ul className="device-list">
            {requests.map(r => (
              <li key={r.request_id} className="device-row warn">
                <div className="device-main">
                  <strong>{nameOf(r)}</strong>
                  <span className="pond-muted">{r.contact_phone || '未留手机号'} · {shortTime(r.created_at)} 申请{r.note ? ` · ${r.note}` : ''}</span>
                </div>
                <div className="pond-actions">
                  <button type="button" className="primary" onClick={() => openApprove(r)}>通过</button>
                  <button type="button" className="secondary" onClick={() => { setReason(''); setFormError(''); setEditing({ kind: 'reject', request: r }) }}>不通过</button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {org && members && (
        <section aria-label="公司成员">
          <h2 className="people-h2">成员（{shown.length}）</h2>
          {!shown.length && <p className="pond-empty">没有找到人。新员工请在小程序里搜索公司并申请加入。</p>}
          <ul className="device-list">
            {shown.map(m => {
              const same = duplicates.get(m.membership_id)
              const scope = m.scope_mode === 'ALL_COMPANY' ? '全公司' : `${m.farm_access_summary?.active_scope_count ?? 0} 处范围`
              return (
                <li key={m.membership_id} className={'device-row ' + (m.status === 'ACTIVE' ? 'ok' : 'idle')}>
                  <div className="device-main">
                    <strong>{nameOf(m)}{m.is_company_permission_owner && <span className="device-pill info people-owner">公司负责人</span>}</strong>
                    <span className="pond-muted">{m.contact_phone || '未留手机号'} · {identityLabels[m.identity_kind] ?? '其他方式'}登录</span>
                    {same && <span className="device-pill warn people-same">可能和 {same.map(nameOf).join('、')} 是同一个人</span>}
                  </div>
                  <span className="device-pill">{roleLabels[m.role_code] ?? m.role_code}</span>
                  <span className="device-pill">{scope}</span>
                  {m.status !== 'ACTIVE' && <span className="device-pill bad">已停用</span>}
                  {canManage && (
                    <div className="pond-actions">
                      {m.status === 'ACTIVE' && <button type="button" className="secondary" onClick={() => void openConfigure(m)}>改职责和塘</button>}
                      {m.status === 'ACTIVE'
                        ? <button type="button" className="secondary" disabled={busy} onClick={() => void act(() => peopleApi.setStatus(client, org, m, 'SUSPENDED'), `已停用：${nameOf(m)}`)}>停用</button>
                        : <button type="button" className="secondary" disabled={busy} onClick={() => void act(() => peopleApi.setStatus(client, org, m, 'ACTIVE'), `已恢复：${nameOf(m)}`)}>恢复</button>}
                    </div>
                  )}
                </li>
              )
            })}
          </ul>
        </section>
      )}
      {org && !members && !error && <p className="pond-muted">读取中…</p>}

      {editing && (
        <div className="pond-modal-backdrop" onMouseDown={e => { if (e.target === e.currentTarget && !busy) setEditing(null) }}>
          <section className="pond-modal" role="dialog" aria-modal="true" aria-labelledby="people-title">
            <header className="pond-modal-head">
              <h2 id="people-title">
                {editing.kind === 'approve' ? `通过申请 · ${nameOf(editing.request)}` : editing.kind === 'reject' ? `不通过 · ${nameOf(editing.request)}` : `改职责和塘 · ${nameOf(editing.member)}`}
              </h2>
              <button type="button" className="text-button" onClick={() => setEditing(null)} disabled={busy}>关闭</button>
            </header>
            <form onSubmit={save} noValidate>
              {editing.kind === 'reject' ? (
                <label>不通过的原因<input value={reason} maxLength={2000} onChange={e => setReason(e.target.value)} placeholder="例如：不是本公司员工" /></label>
              ) : (
                <>
                  <label>职责
                    <select value={role} onChange={e => setRole(e.target.value as Role)}>
                      {(Object.keys(roleLabels) as Role[]).map(r => <option key={r} value={r}>{roleLabels[r]}</option>)}
                    </select>
                  </label>
                  <fieldset className="device-choices">
                    <legend>管理哪些塘</legend>
                    <label className="pond-check"><input type="checkbox" checked={units === 'ALL'} onChange={e => setUnits(e.target.checked ? 'ALL' : [])} />全公司所有塘</label>
                    {units !== 'ALL' && (
                      <div className="people-ponds">
                        {ponds.map(p => (
                          <label key={String(p.unit_id)} className="pond-check">
                            <input type="checkbox" checked={units.includes(String(p.unit_id))} onChange={() => toggleUnit(String(p.unit_id))} />{String(p.name)}
                          </label>
                        ))}
                      </div>
                    )}
                  </fieldset>
                </>
              )}
              {formError && <p className="form-error" role="alert">{formError}</p>}
              <div className="pond-actions">
                <button type="submit" className="primary" disabled={busy}>{busy ? '保存中…' : '保存'}</button>
                <button type="button" className="secondary" onClick={() => setEditing(null)} disabled={busy}>取消</button>
              </div>
            </form>
          </section>
        </div>
      )}
    </section>
  )
}
