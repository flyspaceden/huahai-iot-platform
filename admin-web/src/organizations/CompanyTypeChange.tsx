// 公司行的“改类型”（只有平台超级管理员看得到）：水产养殖 ⇄ 锦鲤，弹窗确认后提交。
// PATCH /organizations/{id}，带版本（If-Match 与 body.version）；该接口不按幂等键去重，结果不明时重读公司核对，
// 类型已是目标类型就算成功，不会再提交一次。
import { useRef, useState } from 'react'
import { adminApi } from '../api'
import { Button, Dialog } from '../design'
import { uiError } from '../uiError'
import { asBusinessType, businessTypeLabel, type BusinessType } from './companyOpening.api'

type Saved = { organization_id: string; business_type?: string; version: number }
const codeOf = (reason: unknown) => (reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : '')
const statusOf = (reason: unknown) => (reason && typeof reason === 'object' && 'status' in reason ? Number((reason as { status: unknown }).status) || 0 : 0)
const uncertain = (reason: unknown) => { const code = codeOf(reason), status = statusOf(reason); return !code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_5|RESPONSE_INVALID|TIMEOUT|RETRYABLE/.test(code) }

/** 确认文案：改为锦鲤一句按需求原文；改回水产养殖用同样的句式。 */
export const typeChangeNotice = (target: BusinessType) => target === 'KOI'
  ? '改为锦鲤后，这家公司的人下次进入小程序会看到锦鲤专用界面；原有的塘和预警设置不变。'
  : '改为水产养殖后，这家公司的人下次进入小程序会看到水产养殖界面；原有的塘和预警设置不变。'

export default function CompanyTypeChange({ id, name, businessType, version, onChanged }: {
  id: string; name: string
  /** 列表里读到的当前类型；读不到时不显示按钮 */
  businessType?: string
  /** 列表里读到的版本；没有时不能改（先刷新） */
  version?: number
  onChanged: (type: BusinessType) => void
}) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const lock = useRef(false)
  const current = asBusinessType(businessType)
  if (!current) return null
  const target: BusinessType = current === 'KOI' ? 'AQUACULTURE' : 'KOI'
  const targetLabel = businessTypeLabel(target)

  async function save() {
    if (lock.current) return
    if (version == null) { setError('这家公司的版本还没读取到，请刷新列表后再改。'); return }
    lock.current = true; setBusy(true); setError('')
    try {
      const saved = await adminApi.mutate<Saved>('/organizations/' + encodeURIComponent(id), 'PATCH', { business_type: target, version }, { version })
      if (asBusinessType(saved?.business_type) !== target) throw Object.assign(new Error('改类型结果尚未确认。'), { reasonCode: 'RESPONSE_INVALID' })
      done()
    } catch (reason) {
      const code = codeOf(reason), status = statusOf(reason)
      if (/^AUTH_SESSION_/.test(code) || status === 401) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return }
      if (uncertain(reason)) {
        // 结果不明：重读这家公司，类型已经是目标类型就算成功
        try {
          const latest = await adminApi.read<Saved>('/organizations/' + encodeURIComponent(id))
          if (asBusinessType(latest?.business_type) === target) { done(); return }
        } catch { /* 读不到就照实提示 */ }
        setError('改类型结果还不确定：请刷新列表看类型是否已经改好，没有改好再改一次。')
      } else if (code === 'VERSION_CONFLICT' || code === 'PRECONDITION_FAILED' || [409, 412].includes(status)) {
        setError('这家公司的资料刚被别人改过：请关闭、刷新列表后再改类型。')
      } else setError(uiError(reason, '改类型没有成功，请稍后重试。'))
    } finally { lock.current = false; setBusy(false) }
  }

  function done() {
    setOpen(false)
    onChanged(target)
  }

  const close = () => { if (!busy) { setOpen(false); setError('') } }
  return <>
    <Button size="sm" onClick={() => { setError(''); setOpen(true) }}>改类型</Button>
    <Dialog open={open} onClose={close} role="alertdialog" title={`把“${name}”改为${targetLabel}`} closeDisabled={busy}
      footer={<><Button disabled={busy} onClick={close}>取消</Button><Button variant="primary" loading={busy} onClick={() => { void save() }}>{`改为${targetLabel}`}</Button></>}>
      <div className="org-type-change">
        <p>{`当前类型：${businessTypeLabel(current)}`}</p>
        <p>{typeChangeNotice(target)}</p>
        {error && <p className="acc-error" role="alert">{error}</p>}
      </div>
    </Dialog>
  </>
}
