// 人员资料：姓名、手机号、微信、职责、范围、能做 / 不能做；主按钮 [改职责和范围]，其余：停用 / 恢复、解除微信绑定、
// 改姓名和手机号（手机号只限没登录过的人）、移出公司。
// 个人调整只给公司超级管理员和进入公司的平台超级管理员（can_adjust）。危险操作二次确认并写明后果。
import { useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Dialog, Drawer, Pill, TextField } from '../design'
import RolePicker from '../roles/RolePicker'
import { roleSummary } from '../roles/model'
import { isRoleCode, roleLabel, type PermissionCatalog, type RoleCode, type RoleDefinition } from '../roles/roles.api'
import ScopePicker, { draftFromView, scopeProblem, toScopeInput, type ScopeDraft, type ScopeStation, type ScopeUnit } from './ScopePicker'
import { codeOf, memberPhone, neverLoggedIn, normalizePhone, peopleApi, peopleError, type MemberAuthority, type MemberItem } from './people.api'
import '../organizations/organizations.css'
import './peopleBoard.css'

export interface PersonDrawerProps {
  member: MemberItem
  startEditing?: boolean
  onClose: () => void
  client: FarmClient
  org: string
  authority: MemberAuthority
  allowedRoles: RoleCode[]
  catalog: PermissionCatalog
  roles: RoleDefinition[]
  stations: ScopeStation[]
  units: ScopeUnit[]
  /** 有改动（message 为空 = 只需静默刷新，例如被别人改过）。 */
  onChanged: (message: string, member?: MemberItem) => void
  onAdjust: (member: MemberItem) => void
}

export const memberName = (m: { applicant_name?: string | null; display_name?: string | null }) => m.applicant_name || m.display_name || '未填姓名'
export const isSuperAdmin = (m: MemberItem) => m.is_company_permission_owner || m.role_code === 'COMPANY_ADMIN'
export function scopeText(m: MemberItem) {
  if (isSuperAdmin(m)) return '全公司'
  if (m.scope?.label) return m.scope.label
  return m.scope_mode === 'ALL_COMPANY' ? '全公司' : `${m.farm_access_summary?.active_scope_count ?? 0} 处范围`
}
export function roleText(m: MemberItem) {
  if (isSuperAdmin(m)) return roleLabel('COMPANY_ADMIN')
  return `${roleLabel(m.role_code)}${m.adjusted_count ? ` · 另加 ${m.adjusted_count} 项` : ''}`
}
export const wechatText = (m: MemberItem) => (m.wechat_bound ? '已绑定' : m.phone_verified ? '未绑定' : '未登录过')

type Confirm = 'stop' | 'unbind' | 'restore' | 'leave' | null

export default function PersonDrawer({ member, startEditing = false, onClose, client, org, authority, allowedRoles, catalog, roles, stations, units, onChanged, onAdjust }: PersonDrawerProps) {
  const name = memberName(member)
  const superAdmin = isSuperAdmin(member)
  const canManage = member.can_manage === true && !member.is_self
  const canEdit = canManage && member.status === 'ACTIVE' && !superAdmin
  const [editing, setEditing] = useState(startEditing && canEdit)
  const [role, setRole] = useState<RoleCode | ''>(member.role_code === 'PHOTO_MANAGER' ? 'FARMER' : isRoleCode(member.role_code) && allowedRoles.includes(member.role_code) ? member.role_code : '')
  const [scope, setScope] = useState<ScopeDraft>(() => draftFromView(member.scope, member.scope_mode))
  const [scopeError, setScopeError] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [confirm, setConfirm] = useState<Confirm>(null)
  const [newPhone, setNewPhone] = useState('')
  const [phoneError, setPhoneError] = useState('')
  const [profile, setProfile] = useState(false) // 改姓名和手机号的框
  const [draftName, setDraftName] = useState('')
  const [draftPhone, setDraftPhone] = useState('')
  const [profileError, setProfileError] = useState('')
  const phoneEditable = neverLoggedIn(member)

  async function run(work: () => Promise<unknown>, message: string) {
    setBusy(true); setError('')
    try {
      await work()
      setConfirm(null); setEditing(false); setProfile(false)
      onChanged(message, member)
    } catch (reason) {
      const code = codeOf(reason)
      // 恢复时要新手机号 / 新号不能用：留在（或打开）填新手机号的框里说明
      if (profile) { setProfileError(peopleError(reason)) }
      else if (code === 'PHONE_REQUIRED_FOR_RESTORE' || (confirm === 'restore' && code === 'PHONE_BELONGS_TO_OTHER')) { setConfirm('restore'); setPhoneError(code === 'PHONE_REQUIRED_FOR_RESTORE' && confirm !== 'restore' ? '' : peopleError(reason)) }
      else { setConfirm(null); setError(peopleError(reason)) }
      // 别人刚改过：页面重读最新内容（版本号随之更新），本次填写保留供重新提交
      if (code === 'VERSION_CONFLICT') onChanged('', member)
    } finally {
      setBusy(false)
    }
  }

  function save() {
    if (!role) { setError('请选一个职责'); return }
    const problem = scopeProblem(scope)
    setScopeError(problem)
    if (problem) return
    void run(() => peopleApi.assign(client, org, member, role, toScopeInput(scope)), `已保存：${name}`)
  }
  function restore() {
    // 原手机号已给了别人（选过“是另一个人”）：服务端回 PHONE_REQUIRED_FOR_RESTORE，run 里打开填新手机号的框；
    // 从没填过手机号的旧成员服务端照旧恢复，前端不能按“没有手机号”先拦（填的号会被忽略）
    setNewPhone('')
    void run(() => peopleApi.setStatus(client, org, member, 'ACTIVE'), `已恢复：${name}`)
  }
  function openProfile() {
    setDraftName(member.display_name || member.applicant_name || '')
    setDraftPhone(member.phone ? memberPhone(member) : '') // 只有平台超管拿到完整号，其他人留空、填了才改
    setProfileError(''); setProfile(true)
  }
  function saveProfile() {
    const nextName = draftName.trim()
    if (!nextName || Array.from(nextName).length > 40) { setProfileError('请填写姓名（1–40 字）'); return }
    const change: { display_name?: string; phone?: string } = {}
    if (nextName !== (member.display_name || '')) change.display_name = nextName
    if (phoneEditable && draftPhone.trim()) {
      const phone = normalizePhone(draftPhone)
      if (!phone) { setProfileError('请输入 11 位手机号'); return }
      if (!member.phone || phone !== member.phone) change.phone = phone
    }
    if (!change.display_name && !change.phone) { setProfile(false); return }
    void run(() => peopleApi.editProfile(client, org, member, change), `已保存：${nextName}`)
  }
  function restoreWithPhone() {
    const phone = normalizePhone(newPhone)
    if (!phone) { setPhoneError('请输入 11 位手机号'); return }
    void run(() => peopleApi.setStatus(client, org, member, 'ACTIVE', phone), `已恢复：${name}`)
  }

  const summary = roleSummary(catalog, superAdmin ? 'COMPANY_ADMIN' : (member.role_code === 'PHOTO_MANAGER' ? 'FARMER' : member.role_code), roles.find(r => r.role_code === (member.role_code === 'PHOTO_MANAGER' ? 'FARMER' : member.role_code))?.item_keys ?? [])
  const footer = editing ? <>
    <Button onClick={() => { setEditing(false); setError('') }} disabled={busy}>返回</Button>
    <Button variant="primary" onClick={save} loading={busy}>{busy ? '正在保存…' : '保存'}</Button>
  </> : <>
    {canManage && member.wechat_bound && <Button disabled={busy} onClick={() => setConfirm('unbind')}>解除微信绑定</Button>}
    {canManage && (member.status === 'ACTIVE'
      ? <Button disabled={busy} onClick={() => setConfirm('stop')}>停用</Button>
      : <Button disabled={busy} loading={busy && !confirm} onClick={restore}>恢复</Button>)}
    {canEdit && <Button variant="primary" disabled={busy} onClick={() => { setEditing(true); setError('') }}>改职责和范围</Button>}
  </>

  return (
    <Drawer open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} closeOnScrim={!busy} title={editing ? `改职责和范围 · ${name}` : name} size="md" footer={footer} panelClassName="people-drawer">
      {editing ? (
        <div className="people-form">
          <RolePicker value={role} onChange={next => { setRole(next); setError('') }} catalog={catalog} roles={roles} allowed={allowedRoles} disabled={busy} />
          <ScopePicker value={scope} onChange={next => { setScope(next); setScopeError('') }} role={role} stations={stations} units={units} limited={authority.kind === 'STATION_MANAGER'} error={scopeError} disabled={busy} />
        </div>
      ) : (
        <div className="people-profile">
          <dl className="people-facts">
            <div><dt>手机号</dt><dd className="people-mono">{memberPhone(member) || '—'}</dd></div>
            <div><dt>微信</dt><dd>{member.wechat_bound ? <Pill tone="ok">已绑定</Pill> : <Pill tone="neutral" dot={false} className="pill-outline">{wechatText(member)}</Pill>}</dd></div>
            <div><dt>职责</dt><dd>{roleText(member)}</dd></div>
            <div><dt>范围</dt><dd>{scopeText(member)}</dd></div>
            <div><dt>状态</dt><dd>{member.status === 'ACTIVE' ? <Pill tone="ok">在用</Pill> : <Pill tone="neutral">已停用</Pill>}</dd></div>
          </dl>
          {canManage && member.status === 'ACTIVE' && <Button size="sm" className="people-profile__edit" disabled={busy} onClick={openProfile}>改姓名和手机号</Button>}
          <div className="role-picker__summary">
            <p><span className="role-picker__mark role-picker__mark--can" aria-hidden="true">✓</span><span className="role-picker__key">能做</span>{summary.can}</p>
            <p><span className="role-picker__mark role-picker__mark--cannot" aria-hidden="true">✕</span><span className="role-picker__key">不能</span>{summary.cannot}</p>
          </div>
          {authority.can_adjust && !superAdmin && member.role_code !== 'SCREEN_VIEWER' && member.status === 'ACTIVE' && (
            <section className="people-adjust" aria-label="个人调整">
              <h3 className="people-adjust__title">个人调整</h3>
              <p className="people-muted">{member.adjusted_count ? `已调整 ${member.adjusted_count} 项` : `和${roleLabel(member.role_code)}的默认一样`}</p>
              <Button size="sm" onClick={() => onAdjust(member)}>调整</Button>
            </section>
          )}
          {canManage && !superAdmin && (
            <section className="people-leave" aria-label="移出公司">
              <p className="people-muted">不再在这家公司工作：移出后从名单里消失，不能再进入这家公司，历史记录全部保留。</p>
              <Button size="sm" variant="danger" disabled={busy} onClick={() => setConfirm('leave')}>移出公司</Button>
            </section>
          )}
        </div>
      )}
      {error && <p className="board-error people-drawer__error" role="alert">{error}</p>}

      <Dialog open={confirm === 'stop' || confirm === 'unbind'} onClose={() => { if (!busy) setConfirm(null) }} role="alertdialog" closeDisabled={busy}
        title={confirm === 'stop' ? `停用 ${name}？` : `解除 ${name} 的微信绑定？`}
        footer={<>
          <Button onClick={() => setConfirm(null)} disabled={busy}>取消</Button>
          {confirm === 'stop'
            ? <Button variant="danger" loading={busy} onClick={() => void run(() => peopleApi.setStatus(client, org, member, 'SUSPENDED'), `已停用：${name}`)}>停用</Button>
            : <Button variant="danger" loading={busy} onClick={() => void run(() => peopleApi.unbindWechat(client, org, member), `已解除微信绑定：${name}`)}>解除绑定</Button>}
        </>}>
        <p className="people-confirm">{confirm === 'stop'
          ? `停用后${name}不能再登录和记录，历史记录全部保留，以后可以恢复。`
          : '对方手机上的小程序会立即退出，之后要重新验证手机号才能登录。'}</p>
      </Dialog>
      <Dialog open={confirm === 'leave'} onClose={() => { if (!busy) setConfirm(null) }} role="alertdialog" closeDisabled={busy}
        title={`把 ${name} 移出公司？`}
        footer={<>
          <Button onClick={() => setConfirm(null)} disabled={busy}>取消</Button>
          <Button variant="danger" loading={busy} onClick={() => void run(() => peopleApi.setStatus(client, org, member, 'LEFT'), `已移出公司：${name}`)}>移出公司</Button>
        </>}>
        <p className="people-confirm">{`${name}会从人员名单里消失，不能再进入这家公司；以前的记录全部保留。以后要用，可以用同一个手机号重新添加。`}</p>
      </Dialog>
      <Dialog open={profile} onClose={() => { if (!busy) setProfile(false) }} title={`改姓名和手机号 · ${name}`} closeDisabled={busy}
        footer={<>
          <Button onClick={() => setProfile(false)} disabled={busy}>取消</Button>
          <Button variant="primary" loading={busy} onClick={saveProfile}>保存</Button>
        </>}>
        <div className="people-form">
          <TextField label="姓名" value={draftName} maxLength={40} autoComplete="off" onChange={event => { setDraftName(event.target.value); setProfileError('') }} />
          {phoneEditable
            ? <TextField label="手机号" type="tel" inputMode="numeric" value={draftPhone} maxLength={20} autoComplete="off" placeholder={member.phone ? undefined : `现在是 ${memberPhone(member) || '空'}，不改就留空`}
                hint="他还没登录过，填错了可以改成正确的号；改好后他用新号登录小程序。"
                onChange={event => { setDraftPhone(event.target.value); setProfileError('') }} />
            : <p className="people-muted">手机号：{memberPhone(member) || '—'}。他已经登录过，手机号只能由本人在小程序「我的」里更换。</p>}
          {profileError && <p className="board-error" role="alert">{profileError}</p>}
        </div>
      </Dialog>
      <Dialog open={confirm === 'restore'} onClose={() => { if (!busy) setConfirm(null) }} title={`恢复 ${name}`} closeDisabled={busy}
        footer={<>
          <Button onClick={() => setConfirm(null)} disabled={busy}>取消</Button>
          <Button variant="primary" loading={busy} onClick={restoreWithPhone}>恢复</Button>
        </>}>
        <p className="people-confirm">原手机号已给了别人，请填一个新手机号。</p>
        <TextField label="新手机号" type="tel" inputMode="numeric" value={newPhone} maxLength={20} autoComplete="off" error={phoneError}
          onChange={event => { setNewPhone(event.target.value); setPhoneError('') }} />
      </Dialog>
    </Drawer>
  )
}
