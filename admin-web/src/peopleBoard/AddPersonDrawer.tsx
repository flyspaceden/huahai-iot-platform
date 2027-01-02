// 添加人员（姓名、手机号、职责、范围 4 项）与“通过申请”（同一张表，姓名手机号带出不可改，按钮“通过并加入”）。
// 添加前先查手机号：已在本公司 → 给 [改职责和范围]；是已停用的人 → [恢复] 或 [是另一个人]（二次确认）。
import { useRef, useState, type FormEvent } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Dialog, Drawer, TextField } from '../design'
import DoneCard, { DoneFact } from '../organizations/DoneCard'
import '../organizations/organizations.css'
import RolePicker from '../roles/RolePicker'
import { roleLabel, type PermissionCatalog, type RoleCode, type RoleDefinition } from '../roles/roles.api'
import ScopePicker, { EMPTY_SCOPE, scopeProblem, toScopeInput, type ScopeDraft, type ScopeStation, type ScopeUnit } from './ScopePicker'
import { memberPhone, normalizePhone, peopleApi, peopleError, showPhone, type AddResult, type MemberAuthority, type MemberItem, type PendingRequest, type PhoneCheck } from './people.api'
import './peopleBoard.css'

export type AddMode = { kind: 'add' } | { kind: 'approve'; request: PendingRequest }

export interface AddPersonDrawerProps {
  mode: AddMode
  onClose: () => void
  client: FarmClient
  org: string
  authority: MemberAuthority
  /** 这个人能给别人选的职责（不含公司超级管理员：超级管理员只在“公司设置”里添加）。 */
  allowedRoles: RoleCode[]
  catalog: PermissionCatalog
  roles: RoleDefinition[]
  stations: ScopeStation[]
  units: ScopeUnit[]
  /** 加进来了（或申请已通过）：页面刷新名单并高亮这一行。 */
  onDone: (message: string, member?: MemberItem) => void
  /** 手机号已在本公司：去改他的职责和塘。 */
  onEditExisting: (member: MemberItem) => void
}

const nameOf = (r: { applicant_name?: string | null; display_name?: string | null }) => r.applicant_name || r.display_name || '未填姓名'

export default function AddPersonDrawer({ mode, onClose, client, org, authority, allowedRoles, catalog, roles, stations, units, onDone, onEditExisting }: AddPersonDrawerProps) {
  const request = mode.kind === 'approve' ? mode.request : null
  const defaultRole: RoleCode | '' = allowedRoles.includes('FARMER') ? 'FARMER' : allowedRoles[0] ?? ''
  const defaultScope: ScopeDraft = request?.station_id && stations.some(s => s.id === request.station_id)
    ? { mode: 'STATIONS', station_ids: [request.station_id], unit_ids: [] } : EMPTY_SCOPE
  const [name, setName] = useState('')
  const [phone, setPhone] = useState('')
  const [role, setRole] = useState<RoleCode | ''>(defaultRole)
  const [scope, setScope] = useState<ScopeDraft>(defaultScope)
  const [errors, setErrors] = useState<{ name?: string; phone?: string; role?: string; scope?: string }>({})
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState('')
  const [check, setCheck] = useState<PhoneCheck | null>(null)
  const [confirmNew, setConfirmNew] = useState(false)
  const [done, setDone] = useState<AddResult | null>(null)
  const nameRef = useRef<HTMLInputElement>(null)
  const formId = 'people-add-form'
  const limited = authority.kind === 'STATION_MANAGER'

  function validate() {
    const next = {
      name: request ? undefined : !name.trim() ? '请填写姓名' : name.trim().length > 40 ? '姓名最多 40 个字' : undefined,
      phone: request ? undefined : normalizePhone(phone) ? undefined : '请输入 11 位手机号',
      role: role ? undefined : '请选一个职责',
      scope: scopeProblem(scope) || undefined,
    }
    setErrors(next)
    return !next.name && !next.phone && !next.role && !next.scope
  }

  async function submit(choice?: 'RESTORE' | 'NEW_PERSON') {
    if (busy || !validate() || !role) return
    setBusy(true); setFormError(''); setConfirmNew(false)
    try {
      if (request) {
        const result = await peopleApi.approve(client, org, request, role, toScopeInput(scope))
        onDone(`已通过：${nameOf(request)}`, result?.member)
        onClose()
        return
      }
      const normalized = normalizePhone(phone)!
      if (!choice) {
        const found = await peopleApi.phoneCheck(client, org, normalized)
        if (found.outcome === 'ACTIVE_HERE' || found.outcome === 'STOPPED') { setCheck(found); return }
        if (found.outcome === 'NOT_ADDABLE') { setFormError('这个手机号不能添加，请联系平台'); return }
      }
      const result = await peopleApi.add(client, org, { display_name: name.trim(), phone: normalized, role_code: role, scope: toScopeInput(scope), ...(choice ? { if_stopped: choice } : {}) })
      setDone(result); setCheck(null)
      onDone(result.outcome === 'RESTORED' ? `已恢复：${result.member.display_name || name.trim()}` : `已添加：${result.member.display_name || name.trim()}`, result.member)
    } catch (reason) {
      setFormError(peopleError(reason, request ? '没有通过成功，请稍后再试。' : '没有添加成功，填写的内容还在，请稍后再点添加。'))
    } finally {
      setBusy(false)
    }
  }

  function again() {
    setDone(null); setCheck(null); setName(''); setPhone(''); setRole(defaultRole); setScope(EMPTY_SCOPE); setErrors({}); setFormError('')
    window.setTimeout(() => nameRef.current?.focus(), 0)
  }

  const send = (event: FormEvent) => { event.preventDefault(); void submit() }
  // 别家公司的人服务端不报姓名（只在本公司有过成员关系时才给）
  const known = check?.display_name || check?.member?.display_name || ''
  const who = known || '这个人'
  const doneName = done ? done.member.display_name || name.trim() : ''
  const footer = done ? undefined : <>
    <Button onClick={onClose} disabled={busy}>取消</Button>
    <Button variant="primary" type="submit" form={formId} loading={busy}>{request ? '通过并加入' : '添加'}</Button>
  </>

  return (
    <Drawer open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} closeOnScrim={!busy} title={request ? `通过申请 · ${nameOf(request)}` : '添加人员'} size="md" footer={footer} panelClassName="people-drawer">
      {done ? (
        <DoneCard title={done.outcome === 'RESTORED' ? `已恢复 ${doneName}` : `已添加 ${doneName}`} actions={<>
          <Button variant="primary" onClick={again}>继续添加</Button>
          <Button onClick={onClose}>完成</Button>
        </>}>
          <DoneFact label="手机号"><span className="done-card__phone">{memberPhone(done.member) || showPhone(normalizePhone(phone))}</span></DoneFact>
          <DoneFact label="职责">{roleLabel(done.member.role_code)}</DoneFact>
          {done.member.scope?.label && <DoneFact label="范围">{done.member.scope.label}</DoneFact>}
        </DoneCard>
      ) : (
        <form id={formId} className="people-form" onSubmit={send} noValidate>
          {request ? (
            <dl className="people-facts">
              <div><dt>姓名</dt><dd>{nameOf(request)}</dd></div>
              <div><dt>手机号</dt><dd className="people-mono">{showPhone(request.phone_masked) || request.contact_phone || '—'}</dd></div>
              <div><dt>申请</dt><dd>{request.station_name ? `加入${request.station_name}` : '加入本公司'}{request.note ? ` · “${request.note}”` : ''}</dd></div>
            </dl>
          ) : (
            <div className="people-form__row">
              <TextField ref={nameRef} label="姓名" value={name} maxLength={40} autoComplete="off" disabled={busy} error={errors.name}
                onChange={event => { setName(event.target.value); setErrors(e => ({ ...e, name: undefined })) }} />
              <TextField label="手机号" type="tel" inputMode="numeric" value={phone} maxLength={20} autoComplete="off" disabled={busy} error={errors.phone}
                onChange={event => { setPhone(event.target.value); setCheck(null); setErrors(e => ({ ...e, phone: undefined })) }} />
            </div>
          )}
          {check?.outcome === 'ACTIVE_HERE' && (
            <div className="people-callout" role="alert">
              <p>这个手机号已在本公司：{who}{check.member ? `，${roleLabel(check.member.role_code)}` : ''}</p>
              {check.member?.can_manage && <Button size="sm" onClick={() => onEditExisting(check.member!)}>改职责和范围</Button>}
            </div>
          )}
          {check?.outcome === 'STOPPED' && (
            <div className="people-callout" role="alert">
              <p>{known ? `这个手机号是已停用的 ${known}` : '这个手机号以前在别的公司用过'}</p>
              <div className="people-callout__actions">
                <Button size="sm" variant="primary" loading={busy} onClick={() => void submit('RESTORE')}>{known ? `恢复${known}` : '恢复原来的人'}</Button>
                {(check.new_person_allowed ?? check.can_be_new_person !== false) && <Button size="sm" disabled={busy} onClick={() => setConfirmNew(true)}>是另一个人</Button>}
              </div>
              {check.can_be_new_person && check.new_person_allowed === false && <p>如果是另一个人，请联系公司超级管理员添加</p>}
            </div>
          )}
          <RolePicker value={role} onChange={next => { setRole(next); setErrors(e => ({ ...e, role: undefined })) }} catalog={catalog} roles={roles} allowed={allowedRoles} disabled={busy} />
          {errors.role && <p className="board-error" role="alert">{errors.role}</p>}
          <ScopePicker value={scope} onChange={next => { setScope(next); setErrors(e => ({ ...e, scope: undefined })) }} role={role} stations={stations} units={units} limited={limited} error={errors.scope} disabled={busy} />
          {formError && <p className="board-error" role="alert">{formError}</p>}
        </form>
      )}
      <Dialog open={confirmNew} onClose={() => setConfirmNew(false)} role="alertdialog" title="是另一个人？"
        footer={<>
          <Button onClick={() => setConfirmNew(false)}>取消</Button>
          <Button variant="danger" onClick={() => void submit('NEW_PERSON')}>确认是另一个人</Button>
        </>}>
        <p className="people-confirm">{known ? `原来的 ${known} ` : '原来的人'}保留全部记录，但不能再用这个手机号登录。这个手机号给新添加的人用。</p>
      </Dialog>
    </Drawer>
  )
}
