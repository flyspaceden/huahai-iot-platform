import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { Button, Checkbox, Dialog, EmptyState, ErrorState, Loading, PageHeader, Pill, Select, TextField, Toolbar, Truncate } from '../design'
import PermissionAdjustDrawer, { type AdjustTarget } from '../roles/PermissionAdjustDrawer'
import RolePicker from '../roles/RolePicker'
import { isRoleCode, useRoleCatalog, type RoleCode } from '../roles/roles.api'
import { plainError } from '../pondBoard/api'
import '../board.css'
import '../pondBoard/pondBoard.css'
import { shortTime } from '../pondBoard/time'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import './peopleBoard.css'
import { identityLabels, peopleApi, possibleDuplicates, roleLabel, type JoinRequest, type Member } from './api'

type Editing = { kind: 'approve'; request: JoinRequest } | { kind: 'reject'; request: JoinRequest } | { kind: 'configure'; member: Member } | null

const nameOf = (m: { applicant_name?: string | null; display_name?: string | null }) => m.applicant_name || m.display_name || '未填姓名'

/** platformAdmin：平台超级管理员（进入公司后同公司超级管理员一样可做“个人调整”）。 */
export default function PeopleWorkspace({ local = false, platformAdmin = false }: { local?: boolean; platformAdmin?: boolean }) {
  const { client, companies, org, bootstrap, error, setError, choose, permissions } = useFarmCompany(local)
  const roleCatalog = useRoleCatalog(client)
  const [adjusting, setAdjusting] = useState<AdjustTarget | null>(null)
  const [members, setMembers] = useState<Member[] | null>(null)
  const [requests, setRequests] = useState<JoinRequest[]>([])
  const [query, setQuery] = useState('')
  const [editing, setEditing] = useState<Editing>(null)
  // '' = 还没选（原职责是公司超级管理员时，改成别的职责前保持不选）
  const [role, setRole] = useState<RoleCode | ''>('FARMER')
  const [units, setUnits] = useState<string[] | 'ALL'>([])
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState('')
  const [notice, setNotice] = useState('')

  const canReview = permissions.has('members.join_review')
  const canManage = permissions.has('members.update')
  // 个人调整：只有公司超级管理员和进入公司的平台超级管理员
  const canAdjust = platformAdmin || Boolean(bootstrap?.member.is_company_permission_owner) || bootstrap?.member.role_code === 'COMPANY_ADMIN'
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
    setRole(member.role_code === 'PHOTO_MANAGER' ? 'FARMER' : isRoleCode(member.role_code) ? member.role_code : '')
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
    if (!role) { setFormError('请选一个职责'); return }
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
              const superAdmin = m.is_company_permission_owner || m.role_code === 'COMPANY_ADMIN'
              const scope = m.scope_mode === 'ALL_COMPANY' ? '全公司' : `${m.farm_access_summary?.active_scope_count ?? 0} 处范围`
              return (
                <li key={m.membership_id} className="board-row" data-tone={m.status === 'ACTIVE' ? undefined : 'neutral'}>
                  <div className="board-row__main">
                    <span className="board-row__title"><Truncate text={nameOf(m)} /></span>
                    <p className="board-row__meta">{m.contact_phone || '未留手机号'} · {identityLabels[m.identity_kind] ?? '其他方式'}登录</p>
                    {same && <p className="people-same">可能和 {same.map(nameOf).join('、')} 是同一个人</p>}
                  </div>
                  <div className="board-row__tags">
                    {m.status !== 'ACTIVE' && <Pill tone="crit">已停用</Pill>}
                    <Pill dot={false}>{scope}</Pill>
                    <Pill tone={m.is_company_permission_owner ? 'info' : 'neutral'} dot={false}>{m.is_company_permission_owner ? roleLabel('COMPANY_ADMIN') : roleLabel(m.role_code)}{!superAdmin && m.adjusted_count ? ` · 已调整 ${m.adjusted_count} 项` : ''}</Pill>
                  </div>
                  {canManage || canAdjust ? (
                    <div className="board-row__actions">
                      {/* 公司超级管理员在“公司”页管理：这里不改职责和塘、不做个人调整 */}
                      {canManage && m.status === 'ACTIVE' && !superAdmin && <Button size="sm" onClick={() => void openConfigure(m)}>改职责和塘</Button>}
                      {canAdjust && m.status === 'ACTIVE' && !superAdmin && (
                        <Button size="sm" onClick={() => setAdjusting({ membership_id: m.membership_id, name: nameOf(m), role_code: m.role_code, scope })}>个人调整</Button>
                      )}
                      {canManage && (m.status === 'ACTIVE'
                        ? <Button size="sm" disabled={busy} onClick={() => void act(() => peopleApi.setStatus(client, org, m, 'SUSPENDED'), `已停用：${nameOf(m)}`)}>停用</Button>
                        : <Button size="sm" disabled={busy} onClick={() => void act(() => peopleApi.setStatus(client, org, m, 'ACTIVE'), `已恢复：${nameOf(m)}`)}>恢复</Button>)}
                    </div>
                  ) : <span />}
                </li>
              )
            })}
          </ul>
        </section>
      )}
      {org && !members && !error && <Loading label="正在读取人员…" />}

      <PermissionAdjustDrawer open={Boolean(adjusting)} member={adjusting} client={client} org={org} onClose={() => setAdjusting(null)}
        onSaved={message => { setNotice(message); void load() }} />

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
                <RolePicker value={role} onChange={setRole} catalog={roleCatalog.catalog} roles={roleCatalog.roles} disabled={busy} />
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
