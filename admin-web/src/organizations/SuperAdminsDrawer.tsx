// 公司超级管理员（抽屉）：名单（姓名、脱敏手机号、微信状态）+ 添加超级管理员（姓名、手机号两项）。
import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { Button, Drawer, EmptyState, ErrorState, Pill, TextField } from '../design'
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
}

export default function SuperAdminsDrawer(props: SuperAdminsDrawerProps) {
  return props.open && props.organization ? <SuperAdminsBody key={props.organization.id} {...props} organization={props.organization} /> : null
}

type ListState = { status: 'loading' } | { status: 'error'; message: string } | { status: 'ready'; items: SuperAdmin[] }
const PHONE_ERROR = '请输入 11 位手机号'
const UNSURE = '还不能确定是否已添加。请检查网络后点“再次核对”，不会重复添加。'

function SuperAdminsBody({ organization, canAdd, onClose, onChanged, checkDelaysMs }: SuperAdminsDrawerProps & { organization: { id: string; name: string } }) {
  const [view, setView] = useState<'list' | 'add' | 'done'>('list')
  const [list, setList] = useState<ListState>({ status: 'loading' })
  const [result, setResult] = useState<SuperAdminResult | null>(null)
  const formId = useId()
  const nameRef = useRef<HTMLInputElement>(null)
  const [name, setName] = useState('')
  const [phone, setPhone] = useState('')
  const [errors, setErrors] = useState<{ name?: string; phone?: string }>({})
  const submit = useCheckedSubmit(UNSURE, checkDelaysMs)
  const load = useCallback(() => {
    let active = true
    setList({ status: 'loading' })
    listSuperAdmins(organization.id)
      .then(items => { if (active) setList({ status: 'ready', items }) })
      .catch(reason => { if (!active) return; if (sessionEnded(reason)) { window.dispatchEvent(new Event(SESSION_ENDED_EVENT)); return } setList({ status: 'error', message: uiError(reason, '名单暂时读不到，请重试。') }) })
    return () => { active = false }
  }, [organization.id])
  useEffect(() => load(), [load])

  /** 打开一张新的添加表单（新的操作编号）。 */
  const startAdd = () => {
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
    const added = await submit.run(key => addSuperAdmin(organization.id, { name: name.trim(), phone: compactPhone(phone)! }, key))
    if (!added) return
    setResult(added); setView('done'); onChanged?.()
  }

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
        : <ul className="sa-list" aria-label="超级管理员名单">{list.items.map(item => <li key={item.userId} className="sa-list__item">
          <span className="sa-list__avatar" aria-hidden="true">{item.displayName.slice(0, 1)}</span>
          <span className="sa-list__who"><strong className="sa-list__name" title={item.displayName}>{item.displayName}</strong><span className="sa-list__phone">{item.phoneMasked ? displayPhone(item.phoneMasked) : '—'}</span></span>
          {item.status === 'DISABLED' ? <Pill tone="neutral">已停用</Pill>
            : item.wechatBound ? <Pill tone="ok">微信已绑定</Pill> : <Pill tone="neutral" dot={false} className="pill-outline">未登录过</Pill>}
        </li>)}</ul>)}
    </>}
  </Drawer>
}
