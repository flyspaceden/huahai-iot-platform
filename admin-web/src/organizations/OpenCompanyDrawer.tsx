// 开通公司（抽屉）：公司名称、公司类型（水产养殖 / 锦鲤）、超级管理员姓名、超级管理员手机号；成功后抽屉内容换成完成卡片。
import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { Button, Drawer, TextField } from '../design'
import DoneCard, { DoneFact } from './DoneCard'
import { BUSINESS_TYPES, businessTypeLabel, compactPhone, displayPhone, openCompany, type BusinessType, type OpenCompanyResult } from './companyOpening.api'
import { useCheckedSubmit } from './useCheckedSubmit'

export interface OpenCompanyDrawerProps {
  open: boolean
  onClose: () => void
  /** 开通成功（抽屉仍打开，显示完成卡片）：页面据此刷新名单、高亮新行。 */
  onOpened: (result: OpenCompanyResult) => void
  /** 完成卡片里的“进入这家公司”。 */
  onEnter: (result: OpenCompanyResult) => void
  /** 已有的公司名称：重名时提示，但不阻止。 */
  existingNames?: string[]
  /** 结果不确定时自动核对的等待时间（毫秒），测试可缩短。 */
  checkDelaysMs?: number[]
  /** 结果未定的那次填写（页面保管）：再打开时沿用同一编号与内容接着核对。 */
  pending?: PendingOpening | null
  onPendingChange?: (pending: PendingOpening | null) => void
}

/** 已提交但结果未定的一次开通：操作编号 + 当时填写的内容。 */
export interface PendingOpening { key: string; name: string; admin: string; phone: string; businessType?: BusinessType }

export default function OpenCompanyDrawer(props: OpenCompanyDrawerProps) {
  // 每次打开都是全新的一次填写（新的操作编号）
  return props.open ? <OpenCompanyBody {...props} /> : null
}

const UNSURE = '还不能确定是否已开通。请检查网络后点“再次核对”，不会重复开通。'
const PHONE_ERROR = '请输入 11 位手机号'

function OpenCompanyBody({ onClose, onOpened, onEnter, existingNames = [], checkDelaysMs, pending, onPendingChange }: OpenCompanyDrawerProps) {
  const formId = useId()
  const nameRef = useRef<HTMLInputElement>(null)
  const [name, setName] = useState(pending?.name ?? '')
  const [admin, setAdmin] = useState(pending?.admin ?? '')
  const [phone, setPhone] = useState(pending?.phone ?? '')
  const [businessType, setBusinessType] = useState<BusinessType>(pending?.businessType ?? 'AQUACULTURE')
  const [errors, setErrors] = useState<{ name?: string; admin?: string; phone?: string }>({})
  const [result, setResult] = useState<OpenCompanyResult | null>(null)
  const submit = useCheckedSubmit(UNSURE, checkDelaysMs, pending?.key)
  const duplicate = name.trim() !== '' && existingNames.some(item => item.trim() === name.trim())

  const checkPhone = () => setErrors(current => ({ ...current, phone: phone.trim() && !compactPhone(phone) ? PHONE_ERROR : undefined }))
  const send = async (event?: FormEvent) => {
    event?.preventDefault()
    if (submit.busy) return
    const next = {
      name: name.trim() ? undefined : '请填写公司名称',
      admin: admin.trim() ? undefined : '请填写超级管理员姓名',
      phone: compactPhone(phone) ? undefined : PHONE_ERROR,
    }
    setErrors(next)
    if (next.name || next.admin || next.phone) return
    await attempt({ key: submit.key(), name, admin, phone, businessType })
  }
  /** 提交或核对：结果出来之前这次填写由页面保管，关掉抽屉也不丢编号。 */
  const attempt = async (filled: PendingOpening, checking = false) => {
    onPendingChange?.(filled)
    const outcome = await submit.run(key => openCompany({ name: filled.name.trim(), superAdminName: filled.admin.trim(), superAdminPhone: compactPhone(filled.phone)!, businessType: filled.businessType ?? 'AQUACULTURE' }, key), checking)
    if (outcome.status === 'unsure') return
    onPendingChange?.(null)
    if (outcome.status !== 'ok') return
    setResult(outcome.value)
    onOpened(outcome.value)
  }
  // 再次打开一次结果未定的开通：立即用同一编号核对
  const resumed = useRef(false)
  useEffect(() => {
    if (!pending || resumed.current) return
    resumed.current = true
    void attempt(pending, true)
  }, [])
  const nextCompany = () => {
    submit.reset(); setResult(null); setName(''); setAdmin(''); setPhone(''); setBusinessType('AQUACULTURE'); setErrors({})
    window.setTimeout(() => nameRef.current?.focus(), 0)
  }

  const footer = result ? undefined : <Button variant="primary" type="submit" form={formId} loading={submit.busy}>{submit.phase === 'unsure' ? '再次核对' : '开通'}</Button>
  return <Drawer open onClose={onClose} title="开通公司" size="sm" footer={footer} closeDisabled={submit.busy} initialFocus={nameRef} panelClassName="open-company">
    {result ? <DoneCard title={`${result.name} 已开通`} actions={<>
      <Button variant="primary" onClick={() => onEnter(result)}>进入这家公司</Button>
      <Button onClick={nextCompany}>继续开通下一家</Button>
    </>}>
      <DoneFact label="公司类型">{businessTypeLabel(result.businessType)}</DoneFact>
      <DoneFact label="超级管理员"><span>{result.superAdmin.displayName}</span><span className="done-card__phone">{displayPhone(result.superAdmin.phoneMasked)}</span></DoneFact>
    </DoneCard>
      : <form id={formId} className="open-company__form" onSubmit={event => { void send(event) }} noValidate>
        <TextField ref={nameRef} label="公司名称" value={name} maxLength={128} autoComplete="off" readOnly={submit.locked}
          onChange={event => { setName(event.target.value); setErrors(current => ({ ...current, name: undefined })) }}
          error={errors.name} hint={!errors.name && duplicate ? '已有同名公司，仍可继续开通' : undefined} />
        <fieldset className="open-company__type" disabled={submit.locked}>
          <legend>公司类型</legend>
          <div className="open-company__type-options">
            {BUSINESS_TYPES.map(type => <label key={type} className="ds-check"><input type="radio" className="ds-check__input" name={`${formId}-business-type`} value={type} checked={businessType === type} onChange={() => setBusinessType(type)} /><span className="ds-check__label">{businessTypeLabel(type)}</span></label>)}
          </div>
        </fieldset>
        <TextField label="超级管理员姓名" value={admin} maxLength={64} autoComplete="off" readOnly={submit.locked}
          onChange={event => { setAdmin(event.target.value); setErrors(current => ({ ...current, admin: undefined })) }} error={errors.admin} />
        <TextField label="超级管理员手机号" value={phone} type="tel" inputMode="numeric" maxLength={20} autoComplete="off" readOnly={submit.locked}
          onChange={event => { setPhone(event.target.value); if (errors.phone && compactPhone(event.target.value)) setErrors(current => ({ ...current, phone: undefined })) }}
          onBlur={checkPhone} error={errors.phone} />
        {submit.phase === 'checking' && <p className="open-company__checking" role="status"><span className="ds-spinner" aria-hidden="true" />正在核对结果…</p>}
        {submit.error && <p className="open-company__error" role="alert">{submit.error}</p>}
      </form>}
  </Drawer>
}
