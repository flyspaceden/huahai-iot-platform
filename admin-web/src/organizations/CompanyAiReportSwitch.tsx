// 公司行里的“AI 分析报告：已开通 / 未开通”和“开通 / 关闭”（只有平台超级管理员看得到）。
// 改之前要填原因（1–200 字）；状态刚被别人改过时提示一句并重新读取。
import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, Dialog, Textarea } from '../design'
import { createCommandKeys } from '../insurers/model'
import { AI_ACCESS_REASON_MAX, accessErrorText, accessOf, accessStale, accessUncertain, organizationsApi, type AiReportAccess } from './aiReportAccess.api'

const isPlatform = (roles: readonly string[]) => roles.includes('PLATFORM_SUPER_ADMIN')
const newKey = () => (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `ai-access-${Date.now()}-${Math.random().toString(36).slice(2)}`)

/** 公司页一次读出所有公司的开通情况（只有平台超级管理员才读）。 */
export function useAiReportAccess(roles: readonly string[]) {
  const enabled = isPlatform(roles)
  const [list, setList] = useState<Map<string, AiReportAccess> | null>(null)
  const [failed, setFailed] = useState(false)
  const [tick, setTick] = useState(0)
  useEffect(() => {
    if (!enabled) return
    let alive = true
    setFailed(false)
    organizationsApi.aiReportAccessList()
      .then(next => { if (alive) setList(next) })
      .catch(() => { if (alive) setFailed(true) })
    return () => { alive = false }
  }, [enabled, tick])
  const reload = useCallback(() => setTick(value => value + 1), [])
  /** 保存成功后先把这一行改掉，再重新读取。 */
  const put = useCallback((row: AiReportAccess) => setList(prior => new Map(prior ?? []).set(row.organization_id, row)), [])
  return { list, failed, reload, put }
}

export type AiReportAccessState = ReturnType<typeof useAiReportAccess>

export default function CompanyAiReportSwitch({ roles, organizationId, name, access }: {
  roles: readonly string[]
  organizationId: string
  name: string
  access: AiReportAccessState
}) {
  const [open, setOpen] = useState(false)
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const keys = useRef(createCommandKeys(newKey))
  if (!isPlatform(roles)) return null
  if (!access.list) return access.failed
    ? <span className="org-ai-access acc-muted">AI 分析报告：没读到<Button size="sm" variant="text" onClick={access.reload}>重新读取</Button></span>
    : <span className="org-ai-access acc-muted">AI 分析报告：正在读取…</span>

  const current = accessOf(access.list, organizationId)
  const target = !current.enabled
  const action = target ? '开通' : '关闭'
  const slot = `access:${organizationId}`

  async function save() {
    if (busy) return
    const text = reason.trim()
    if (!text) { setError('请填写原因。'); return }
    const body = { enabled: target, expected_version: current.version, reason: text }
    const key = keys.current.keyFor(slot, body)
    setBusy(true); setError('')
    try {
      const saved = await organizationsApi.setAiReportAccess(organizationId, body, key)
      keys.current.settle(slot)
      // 成功：状态文字本身就会变成“已开通 / 未开通”，不再另加提示（免得操作列变宽）
      setOpen(false); setReason('')
      access.put(saved)
      access.reload()
    } catch (failure) {
      if (!accessUncertain(failure)) keys.current.settle(slot)
      if (accessStale(failure)) {
        // 状态已经变了：关掉弹窗，提示一句，重新读取
        setOpen(false); setReason('')
        setMessage(accessErrorText(failure))
        access.reload()
      } else setError(accessErrorText(failure))
    } finally {
      setBusy(false)
    }
  }

  const close = () => { if (!busy) { setOpen(false); setError('') } }
  return <>
    <span className="org-ai-access">
      <span>{`AI 分析报告：${current.enabled ? '已开通' : '未开通'}`}</span>
      <Button size="sm" variant={current.enabled ? 'secondary' : 'primary'} onClick={() => { setError(''); setMessage(''); setOpen(true) }}>{action}</Button>
      {message && <span className="acc-muted" role="status">{message}</span>}
    </span>
    <Dialog open={open} onClose={close} role="alertdialog" closeDisabled={busy} title={`${action} AI 分析报告 · ${name}`}
      footer={<><Button disabled={busy} onClick={close}>取消</Button><Button variant={target ? 'primary' : 'danger'} loading={busy} onClick={() => { void save() }}>{`确认${action}`}</Button></>}>
      <div className="org-type-change">
        {!target && <p className="org-ai-access__warn">关闭后这家公司的人看不到任何一期报告。</p>}
        <Textarea label="原因" required value={reason} maxLength={AI_ACCESS_REASON_MAX} hint={`1–${AI_ACCESS_REASON_MAX} 字`}
          onChange={event => { setReason(event.target.value); setError('') }} />
        {error && <p className="acc-error" role="alert">{error}</p>}
      </div>
    </Dialog>
  </>
}
