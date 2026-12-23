// 公司超级管理员（抽屉）：名单（姓名、脱敏手机号、微信状态）+ 添加超级管理员（姓名、手机号两项）。
import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { Button, Drawer, EmptyState, ErrorState, ListFrame, Pill, TextField, useListView } from '../design'
import { uiError } from '../uiError'
import { SESSION_ENDED_EVENT, sessionEnded } from '../governanceShared'
import DoneCard, { DoneFact } from './DoneCard'
import { addSuperAdmin, compactPhone, displayPhone, listSuperAdmins, type SuperAdmin, type SuperAdminResult } from './companyOpening.api'
import { useCheckedSubmit } from './useCheckedSubmit'

export interface SuperAdminsDrawerProps {
  open: boolean
  organization: { id: string; name: string } | null
  /** 能否添加（平台超级管理员或本公司超级管理员）；服务端仍会校验。 */
  canAdd: boolean
  onClose: () => void
  /** 名单有变化（添加成功）：页面据此刷新公司列表。 */
  onChanged?: () => void
  checkDelaysMs?: number[]
  /** 结果未定的那次添加（页面保管，按公司）：再打开时沿用同一编号与内容接着核对。 */
  pending?: PendingSuperAdmin | null
  onPendingChange?: (pending: PendingSuperAdmin | null) => void
  /** 打开时直接显示添加表单（公司设置页的 [添加]）。 */
  initialView?: 'list' | 'add'
}

/** 已提交但结果未定的一次添加：哪家公司 + 操作编号 + 当时填写的内容。 */
export interface PendingSuperAdmin { orgId: string; key: string; name: string; phone: string }

export default function SuperAdminsDrawer(props: SuperAdminsDrawerProps) {
  if (!props.open || !props.organization) return null
  const pending = props.pending?.orgId === props.organization.id ? props.pending : null
  return <SuperAdminsBody key={props.organization.id} {...props} organization={props.organization} pending={pending} />
}

type ListState = { status: 'loading' } | { status: 'error'; message: string } | { status: 'ready'; items: SuperAdmin[] }
const PHONE_ERROR = '请输入 11 位手机号'
const UNSURE = '还不能确定是否已添加。请检查网络后点“再次核对”，不会重复添加。'

function SuperAdminsBody({ organization, canAdd, onClose, onChanged, checkDelaysMs, pending, onPendingChange, initialView = 'list' }: SuperAdminsDrawerProps & { organization: { id: string; name: string } }) {
  // 有结果未定的添加时直接回到那张表单接着核对
  const [view, setView] = useState<'list' | 'add' | 'done'>(pending ? 'add' : initialView)
  const [list, setList] = useState<ListState>({ status: 'loading' })
  const [result, setResult] = useState<SuperAdminResult | null>(null)
  const admins = useListView(list.status === 'ready' ? list.items : null, {
    id: 'organizations.superAdmins', scope: organization.id, size: 10, text: item => [item.displayName, item.phoneMasked && displayPhone(item.phoneMasked)],
  })
  const formId = useId()
  const nameRef = useRef<HTMLInputElement>(null)
  const [name, setName] = useState(pending?.name ?? '')
  const [phone, setPhone] = useState(pending?.phone ?? '')
  const [errors, setErrors] = useState<{ name?: string; phone?: string }>({})
  const submit = useCheckedSubmit(UNSURE, checkDelaysMs, pending?.key)
  /** 这张表单是否有结果未定的提交：有就不能换新编号，只能接着核对。 */
  const [unsettled, setUnsettled] = useState(Boolean(pending))
  const load = useCallback(() => {
    let active = true
    setList({ status: 'loading' })
    listSuperAdmins(organization.id)
      .then(items => { if (active) setList({ status: 'ready', items }) })
      .catch(reason => { if (!active) return; if (sessionEnded(reason)) { window.dispatchEvent(new Event(SESSION_ENDED_EVENT)); return } setList({ status: 'error', message: uiError(reason, '名单暂时读不到，请重试。') }) })
    return () => { active = false }
  }, [organization.id])
  useEffect(() => load(), [load])

  /** 打开添加表单：有结果未定的提交时回到那张表单（同一编号），否则开一张新的（新编号）。 */
  const startAdd = () => {
    if (unsettled) { setView('add'); return }
    submit.reset(); setResult(null); setName(''); setPhone(''); setErrors({}); setView('add')
    window.setTimeout(() => nameRef.current?.focus(), 0)
  }
  const backToList = () => { setResult(null); setView('list'); load() }
  const send = async (event?: FormEvent) => {
    event?.preventDefault()
    if (submit.busy) return
    const next = { name: name.trim() ? undefined : '请填写姓名', phone: compactPhone(phone) ? undefined : PHONE_ERROR }
    setErrors(next)
    if (next.name || next.phone) return
    await attempt({ orgId: organization.id, key: submit.key(), name, phone })
  }
  const attempt = async (filled: PendingSuperAdmin, checking = false) => {
    setUnsettled(true); onPendingChange?.(filled)
    const outcome = await submit.run(key => addSuperAdmin(filled.orgId, { name: filled.name.trim(), phone: compactPhone(filled.phone)! }, key), checking)
    if (outcome.status === 'unsure') return
    setUnsettled(false); onPendingChange?.(null)
    if (outcome.status !== 'ok') return
    setResult(outcome.value); setView('done'); onChanged?.()
  }
  // 再次打开一次结果未定的添加：立即用同一编号核对
  const resumed = useRef(false)
  useEffect(() => {
    if (!pending || resumed.current) return
    resumed.current = true
    void attempt(pending, true)
  }, [])

  const footer = view === 'list' ? canAdd ? <Button variant="primary" onClick={startAdd}>添加超级管理员</Button> : undefined
    : view === 'add' ? <>
      <Button onClick={() => setView('list')} disabled={submit.busy}>返回</Button>
      <Button variant="primary" type="submit" form={formId} loading={submit.busy}>{submit.phase === 'unsure' ? '再次核对' : '添加'}</Button>
    </> : undefined
  return <Drawer open onClose={onClose} title={`超级管理员 · ${organization.name}`} size="sm" footer={footer} closeDisabled={submit.busy} panelClassName="super-admins">
    {view === 'done' && result ? <DoneCard title={`${result.displayName} 已添加为超级管理员`} actions={<>
      <Button variant="primary" onClick={backToList}>完成</Button>
      <Button onClick={startAdd}>继续添加</Button>
    </>}>
      <DoneFact label="手机号"><span className="done-card__phone">{displayPhone(result.phoneMasked)}</span></DoneFact>
    </DoneCard>
    : view === 'add' ? <form id={formId} className="open-company__form" onSubmit={event => { void send(event) }} noValidate>
      <TextField ref={nameRef} label="姓名" value={name} maxLength={64} autoComplete="off" readOnly={submit.locked}
        onChange={event => { setName(event.target.value); setErrors(current => ({ ...current, name: undefined })) }} error={errors.name} />
      <TextField label="手机号" value={phone} type="tel" inputMode="numeric" maxLength={20} autoComplete="off" readOnly={submit.locked}
        onChange={event => { setPhone(event.target.value); if (errors.phone && compactPhone(event.target.value)) setErrors(current => ({ ...current, phone: undefined })) }}
        onBlur={() => setErrors(current => ({ ...current, phone: phone.trim() && !compactPhone(phone) ? PHONE_ERROR : undefined }))} error={errors.phone} />
      {submit.phase === 'checking' && <p className="open-company__checking" role="status"><span className="ds-spinner" aria-hidden="true" />正在核对结果…</p>}
      {submit.error && <p className="open-company__error" role="alert">{submit.error}</p>}
    </form>
    : <>
      {list.status === 'loading' && <div className="sa-skeleton" role="status" aria-label="正在读取名单">{[0, 1, 2].map(index => <span key={index} className="sa-skeleton__row" />)}</div>}
      {list.status === 'error' && <ErrorState title="名单没有读到" message={list.message} onRetry={load} />}
      {list.status === 'ready' && (list.items.length === 0
        ? <EmptyState title="还没有超级管理员" description={canAdd ? '点“添加超级管理员”加第一位。' : undefined} />
        : <ListFrame list={admins} label="超级管理员" unit="位" search="姓名、手机号后四位"><ul className="sa-list" aria-label="超级管理员名单">{admins.rows.map(item => <li key={item.userId} className="sa-list__item">
          <span className="sa-list__avatar" aria-hidden="true">{item.displayName.slice(0, 1)}</span>
          <span className="sa-list__who"><strong className="sa-list__name" title={item.displayName}>{item.displayName}</strong><span className="sa-list__phone">{item.phoneMasked ? displayPhone(item.phoneMasked) : '—'}</span></span>
          {item.status === 'DISABLED' ? <Pill tone="neutral">已停用</Pill>
            : item.wechatBound ? <Pill tone="ok">微信已绑定</Pill> : <Pill tone="neutral" dot={false} className="pill-outline">未登录过</Pill>}
        </li>)}</ul></ListFrame>)}
    </>}
  </Drawer>
}
