import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { Button, Checkbox, Dialog, EmptyState, ErrorState, Loading, PageHeader, Pill, Select, TextField, Toolbar, Truncate } from '../design'
import { plainError } from '../pondBoard/api'
import '../board.css'
import '../pondBoard/pondBoard.css'
import { shortTime } from '../pondBoard/time'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import './peopleBoard.css'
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
    setNotice('')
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
      if (!reason.trim()) { setFormError('请写一句不通过的原因（会记入申请处理记录）'); return }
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

  const title = !editing ? '' : editing.kind === 'approve' ? `通过申请 · ${nameOf(editing.request)}` : editing.kind === 'reject' ? `不通过 · ${nameOf(editing.request)}` : `改职责和塘 · ${nameOf(editing.member)}`
  const closeEditing = () => { if (!busy) setEditing(null) }
  const formId = 'people-edit-form'

  return (
    <section className="board people-board">
      <PageHeader title="人员" description="审核加入申请，给成员分配职责和负责的塘。新员工在小程序里搜索公司并申请加入。" />
      {companies && (companies.length > 1 || org) && (
        <Toolbar label="筛选">
          {companies.length > 1 && (
            <Select label="公司" value={org} placeholder="请选择公司" onChange={e => void choose(e.target.value)}
              options={companies.map(c => ({ value: c.organization_id, label: c.name }))} />
          )}
          {org && <TextField label="找人" type="search" value={query} onChange={e => setQuery(e.target.value)} placeholder="姓名或手机号" />}
        </Toolbar>
      )}
      {error && <ErrorState title="没有读取成功" message={error} compact />}
      {companies && companies.length > 1 && !org && !error && <EmptyState title="请先选择公司" description="在上方“公司”里选一家公司后显示它的成员。" compact />}
      {notice && <p className="board-notice" role="status">{notice}</p>}
      {/* 行内操作（停用 / 启用）不在抽屉里：被服务端拒绝时（如最后一位超级管理员）在页面上说明原因 */}
      {!editing && formError && <p className="board-error" role="alert">{formError}</p>}

      {org && canReview && requests.length > 0 && (
        <section className="board-panel" aria-label="加入申请">
          <h2 className="board-section-title">加入申请（{requests.length}）</h2>
          <ul className="board-list">
            {requests.map(r => (
              <li key={r.request_id} className="board-row" data-tone="warn">
                <div className="board-row__main">
                  <span className="board-row__title"><Truncate text={nameOf(r)} /></span>
                  <p className="board-row__meta">{r.contact_phone || '未留手机号'} · {shortTime(r.created_at)} 申请{r.note ? ` · ${r.note}` : ''}</p>
                </div>
                <span />
                <div className="board-row__actions">
                  <Button size="sm" variant="primary" onClick={() => openApprove(r)}>通过</Button>
                  <Button size="sm" onClick={() => { setReason(''); setFormError(''); setEditing({ kind: 'reject', request: r }) }}>不通过</Button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {org && members && (
        <section className="board-panel" aria-label="公司成员">
          <h2 className="board-section-title">成员（{shown.length}）</h2>
          {!shown.length && <EmptyState title="没有找到人" description="新员工请在小程序里搜索公司并申请加入。" compact />}
          <ul className="board-list">
            {shown.map(m => {
              const same = duplicates.get(m.membership_id)
              const scope = m.scope_mode === 'ALL_COMPANY' ? '全公司' : `${m.farm_access_summary?.active_scope_count ?? 0} 处范围`
              return (
                <li key={m.membership_id} className="board-row" data-tone={m.status === 'ACTIVE' ? undefined : 'neutral'}>
                  <div className="board-row__main">
                    <span className="board-row__title"><Truncate text={nameOf(m)} />{m.is_company_permission_owner && <Pill tone="info" dot={false}>公司负责人</Pill>}</span>
                    <p className="board-row__meta">{m.contact_phone || '未留手机号'} · {identityLabels[m.identity_kind] ?? '其他方式'}登录</p>
                    {same && <p className="people-same">可能和 {same.map(nameOf).join('、')} 是同一个人</p>}
                  </div>
                  <div className="board-row__tags">
                    {m.status !== 'ACTIVE' && <Pill tone="crit">已停用</Pill>}
                    <Pill dot={false}>{scope}</Pill>
                    <Pill dot={false}>{roleLabels[m.role_code] ?? m.role_code}</Pill>
                  </div>
                  {canManage ? (
                    <div className="board-row__actions">
                      {m.status === 'ACTIVE' && <Button size="sm" onClick={() => void openConfigure(m)}>改职责和塘</Button>}
                      {m.status === 'ACTIVE'
                        ? <Button size="sm" disabled={busy} onClick={() => void act(() => peopleApi.setStatus(client, org, m, 'SUSPENDED'), `已停用：${nameOf(m)}`)}>停用</Button>
                        : <Button size="sm" disabled={busy} onClick={() => void act(() => peopleApi.setStatus(client, org, m, 'ACTIVE'), `已恢复：${nameOf(m)}`)}>恢复</Button>}
                    </div>
                  ) : <span />}
                </li>
              )
            })}
          </ul>
        </section>
      )}
      {org && !members && !error && <Loading label="正在读取人员…" />}

      <Dialog open={Boolean(editing)} onClose={closeEditing} title={title} size={editing && editing.kind !== 'reject' ? 'md' : 'sm'} closeOnScrim={!busy}
        footer={<>
          <Button onClick={closeEditing} disabled={busy}>取消</Button>
          <Button variant="primary" type="submit" form={formId} loading={busy}>{busy ? '保存中…' : '保存'}</Button>
        </>}>
        {editing && (
          <form id={formId} className="board-form" onSubmit={save} noValidate>
            {editing.kind === 'reject' ? (
              <TextField label="不通过的原因" value={reason} maxLength={2000} onChange={e => setReason(e.target.value)} placeholder="例如：不是本公司员工" />
            ) : (
              <>
                <Select label="职责" value={role} onChange={e => setRole(e.target.value as Role)}
                  options={(Object.keys(roleLabels) as Role[]).map(r => ({ value: r, label: roleLabels[r] }))} />
                <fieldset className="board-choices">
                  <legend>管理哪些塘</legend>
                  <Checkbox label="全公司所有塘" checked={units === 'ALL'} onChange={e => setUnits(e.target.checked ? 'ALL' : [])} />
                  {units !== 'ALL' && (
                    <div className="people-ponds">
                      {ponds.map(p => (
                        <Checkbox key={String(p.unit_id)} label={String(p.name)} checked={units.includes(String(p.unit_id))} onChange={() => toggleUnit(String(p.unit_id))} />
                      ))}
                    </div>
                  )}
                </fieldset>
              </>
            )}
            {formError && <p className="board-error" role="alert">{formError}</p>}
          </form>
        )}
      </Dialog>
    </section>
  )
}
