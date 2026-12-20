// 保险公司详情头部的“摄像头照片：已开通 / 未开通”和“开通 / 关闭”（整页只给平台超级管理员）。
// 开着时这家保险公司在所有有效授权的地块上都能看摄像头照片，不用每条授权单独勾；塘不适用。
// 改之前要填原因（1–200 字）；状态刚被别人改过时提示一句并重新读取（同公司的 AI 分析报告开关）。
import { useRef, useState } from 'react'
import { Button, Dialog, Textarea } from '../design'
import { accessErrorText, accessStale, accessUncertain } from '../organizations/aiReportAccess.api'
import { CAMERA_REASON_MAX, insurersApi, newKey, type Insurer } from './insurers.api'
import { createCommandKeys } from './model'

function cameraErrorText(reason: unknown): string {
  const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : ''
  if (code === 'VERSION_CONFLICT') return '摄像头照片的开通状态刚被别人改过。已刷新，请看最新状态后再改。'
  return accessErrorText(reason)
}

export default function InsurerCameraSwitch({ insurer, onSaved }: { insurer: Insurer; onSaved: (next: Insurer) => void }) {
  const [open, setOpen] = useState(false)
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const keys = useRef(createCommandKeys(newKey))

  const enabled = insurer.camera_enabled === true
  const target = !enabled
  const action = target ? '开通' : '关闭'
  const slot = `camera:${insurer.insurer_id}`

  /** 状态已经变了：重新读取这家保险公司，把最新的开关状态交回页面。 */
  async function reload() {
    try {
      const fresh = (await insurersApi.list()).find(item => item.insurer_id === insurer.insurer_id)
      if (fresh) onSaved(fresh)
    } catch { /* 读不到时保留提示，用户可以刷新页面 */ }
  }

  async function save() {
    if (busy) return
    const text = reason.trim()
    if (!text) { setError('请填写原因。'); return }
    const body = { enabled: target, expected_version: insurer.camera_version ?? 0, reason: text }
    const key = keys.current.keyFor(slot, { insurer_id: insurer.insurer_id, ...body })
    setBusy(true); setError('')
    try {
      const saved = await insurersApi.setCameraAccess(insurer.insurer_id, body, key)
      keys.current.settle(slot)
      setOpen(false); setReason('')
      onSaved({ ...insurer, camera_enabled: saved.enabled === true, camera_version: Number(saved.version) || 0 })
    } catch (failure) {
      if (!accessUncertain(failure)) keys.current.settle(slot)
      if (accessStale(failure)) {
        setOpen(false); setReason('')
        setMessage(cameraErrorText(failure))
        await reload()
      } else setError(cameraErrorText(failure))
    } finally {
      setBusy(false)
    }
  }

  const close = () => { if (!busy) { setOpen(false); setError('') } }
  return <>
    <span className="ins-camera">
      <span>{`摄像头照片：${enabled ? '已开通' : '未开通'}`}</span>
      <Button size="sm" variant={enabled ? 'secondary' : 'primary'} onClick={() => { setError(''); setMessage(''); setOpen(true) }}>{action}</Button>
      {message && <span className="ins-muted" role="status">{message}</span>}
    </span>
    <Dialog open={open} onClose={close} role="alertdialog" closeDisabled={busy} title={`${action}摄像头照片 · ${insurer.name}`}
      footer={<><Button disabled={busy} onClick={close}>取消</Button><Button variant={target ? 'primary' : 'danger'} loading={busy} onClick={() => { void save() }}>{`确认${action}`}</Button></>}>
      <div className="ins-form">
        <p className={target ? 'ins-muted' : 'ins-warn'}>{target
          ? '开通后这家保险公司在所有有效授权的地块上都能看摄像头照片，不用每条授权单独勾。塘不适用。'
          : '关闭后，只有单独勾了“摄像头照片”的授权还能看。'}</p>
        <Textarea label="原因" required value={reason} maxLength={CAMERA_REASON_MAX} hint={`1–${CAMERA_REASON_MAX} 字`}
          onChange={event => { setReason(event.target.value); setError('') }} />
        {error && <p className="ins-error" role="alert">{error}</p>}
      </div>
    </Dialog>
  </>
}
