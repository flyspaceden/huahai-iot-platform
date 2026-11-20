// 公司详情抽屉里的“编辑名称”（只有平台超级管理员看得到）：行内小表单，1–256 字，去掉首尾空格。
// PATCH /organizations/{id}，带版本（If-Match 与 body.version）；该接口不按幂等键去重，结果不明时重读公司核对，
// 名称已是新名称就算成功，不会再提交一次。
import { useRef, useState, type FormEvent } from 'react'
import { adminApi } from '../api'
import { rememberCompanyNames } from '../companyContext'
import { Button, TextField } from '../design'
import { uiError } from '../uiError'

type Saved = { organization_id: string; name: string; version: number }
const codeOf = (reason: unknown) => (reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : '')
const statusOf = (reason: unknown) => (reason && typeof reason === 'object' && 'status' in reason ? Number((reason as { status: unknown }).status) || 0 : 0)
const uncertain = (reason: unknown) => { const code = codeOf(reason), status = statusOf(reason); return !code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_5|RESPONSE_INVALID|TIMEOUT|RETRYABLE/.test(code) }

export default function CompanyRename({ id, name, version, onRenamed }: {
  id: string; name: string
  /** 列表里读到的版本；没有时不能改（先刷新） */
  version?: number
  onRenamed: (name: string) => void
}) {
  const [editing, setEditing] = useState(false)
  const [value, setValue] = useState(name)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const lock = useRef(false)

  async function save(event: FormEvent) {
    event.preventDefault()
    if (lock.current) return
    const next = value.trim()
    if (!next) { setError('请填写公司名称。'); return }
    if (next.length > 256) { setError('公司名称最多 256 个字。'); return }
    if (next === name) { setError('名称没有变化。'); return }
    if (version == null) { setError('这家公司的版本还没读取到，请刷新列表后再改。'); return }
    lock.current = true; setBusy(true); setError('')
    try {
      const saved = await adminApi.mutate<Saved>('/organizations/' + encodeURIComponent(id), 'PATCH', { name: next, version }, { version })
      // 以服务端返回的名称为准（服务端可能规范化名称，例如全角 / 半角）；响应里没有名称才算结果不明
      const confirmed = typeof saved?.name === 'string' ? saved.name.trim() : ''
      if (!confirmed) throw Object.assign(new Error('改名结果尚未确认。'), { reasonCode: 'RESPONSE_INVALID' })
      done(confirmed)
    } catch (reason) {
      const code = codeOf(reason), status = statusOf(reason)
      if (/^AUTH_SESSION_/.test(code) || status === 401) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return }
      if (uncertain(reason)) {
        // 结果不明：重读这家公司，名称已经是新名称就算成功
        try {
          const current = await adminApi.read<Saved>('/organizations/' + encodeURIComponent(id))
          if (typeof current?.name === 'string' && current.name.trim() && current.name.trim() !== name.trim() && (current.name.trim() === next || current.name.normalize('NFKC').trim() === next.normalize('NFKC'))) { done(current.name.trim()); return }
        } catch { /* 读不到就照实提示 */ }
        setError('改名结果还不确定：请刷新列表看名称是否已经改好，没有改好再改一次。')
      } else if (code === 'VERSION_CONFLICT' || code === 'PRECONDITION_FAILED' || [409, 412].includes(status)) {
        setError('这家公司的资料刚被别人改过：请关闭详情、刷新列表后再改名。')
      } else setError(uiError(reason, '改名没有成功，请检查名称后重试。'))
    } finally { lock.current = false; setBusy(false) }
  }

  function done(next: string) {
    // 顶栏与各页的公司名缓存同步换成新名称
    rememberCompanyNames([{ organization_id: id, name: next }])
    setEditing(false)
    onRenamed(next)
  }

  if (!editing) return <Button onClick={() => { setValue(name); setError(''); setEditing(true) }}>编辑名称</Button>
  return (
    <form className="org-rename" onSubmit={e => void save(e)} noValidate aria-label="编辑公司名称">
      <TextField label="公司名称" value={value} maxLength={256} disabled={busy} autoFocus hint="1–256 个字，首尾空格会去掉" onChange={e => { setValue(e.target.value); setError('') }} />
      {error && <p className="acc-error" role="alert">{error}</p>}
      <div className="acc-actions">
        <Button variant="primary" type="submit" loading={busy}>保存名称</Button>
        <Button disabled={busy} onClick={() => { setEditing(false); setError('') }}>取消</Button>
      </div>
    </form>
  )
}
