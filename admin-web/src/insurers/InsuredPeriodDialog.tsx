import { useRef, useState } from 'react'
import { Button, Dialog, TextField } from '../design'
import { insurerErrorText, insurerErrorUncertain, insurersApi, newKey, type Grant, type InsuredPeriod } from './insurers.api'
import { createCommandKeys, insuredOutlastsGrant } from './model'

/** 409 一类：状态已经变了，需要重新读取。 */
const isConflict = (reason: unknown) => {
  const value = reason && typeof reason === 'object' ? reason as { reasonCode?: unknown; status?: unknown } : null
  return value?.status === 409 || ['CONFLICT', 'VERSION_CONFLICT', 'SETTING_UNCHANGED'].includes(String(value?.reasonCode ?? ''))
}

/**
 * 填写 / 修改一条授权的保险期（两头都含）。没填过时默认用授权的开始日和最后一天。
 * 幂等键在这个弹窗里保持：结果不确定时再点保存沿用原键，服务端不会重复写。
 * 409（授权已收回、内容已被改过等）：弹窗留着显示中文说明，同时让授权列表和保险期重新读取。
 */
export default function InsuredPeriodDialog({ insurerId, grant, insured, onClose, onSaved, onConflict }: {
  insurerId: string
  grant: Pick<Grant, 'grant_id' | 'organization' | 'valid_from' | 'valid_until'>
  insured: { insured_from: string | null; insured_until: string | null } | null
  onClose: () => void
  onSaved: (saved: InsuredPeriod) => void
  /** 收到 409 时调用：重新读取授权和保险期。 */
  onConflict?: () => void
}) {
  const [from, setFrom] = useState(insured?.insured_from ?? grant.valid_from)
  const [until, setUntil] = useState(insured?.insured_until ?? grant.valid_until)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const keys = useRef(createCommandKeys(newKey))
  const problem = !from || !until ? '请填写保险开始日和结束日。' : until < from ? '保险结束日不能早于开始日。' : ''

  async function save() {
    if (busy) return
    if (problem) { setError(problem); return }
    const body = { insured_from: from, insured_until: until }
    const slot = `insured:${grant.grant_id}`
    const key = keys.current.keyFor(slot, body)
    setBusy(true); setError('')
    try {
      const saved = await insurersApi.setInsuredPeriod(insurerId, grant.grant_id, body, key)
      keys.current.settle(slot)
      onSaved(saved)
    } catch (reason) {
      if (!insurerErrorUncertain(reason)) keys.current.settle(slot)
      setError(insurerErrorText(reason))
      if (isConflict(reason)) onConflict?.()
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} title={`保险期 · ${grant.organization.name}`}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" loading={busy} onClick={() => void save()}>保存</Button></>}>
      <div className="ins-form">
        <TextField label="保险开始日" type="date" required value={from} onChange={event => { setFrom(event.target.value); setError('') }} />
        <TextField label="保险结束日" type="date" required value={until} onChange={event => { setUntil(event.target.value); setError('') }} />
        <p className="ins-muted">每期报告在这一期结束后的第二天早上 6 点自动生成。</p>
        {insuredOutlastsGrant(until, grant.valid_until) && (
          <p className="ins-warn">授权到期后保险公司就看不到报告了。最后一期报告在保险期结束后才生成，要让保险公司看到，授权的到期日要比保险期晚几天。</p>
        )}
        {error && <p className="ins-error" role="alert">{error}</p>}
      </div>
    </Dialog>
  )
}
