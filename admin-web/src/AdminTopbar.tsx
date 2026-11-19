// 后台顶栏（完整外壳、精简外壳、独立接入页共用）：左侧当前上下文（公司名或“平台管理”），
// 右侧在所有页面一致：用户名、绑定/更换手机号、修改密码、退出（手机号与密码只在在线管理模式）。
import { useEffect, useId, useState } from 'react'
import type React from 'react'
import { adminApi } from './api'
import PhoneChange from './PhoneChange'
import PasswordInput from './PasswordInput'
import { Button, Dialog, FormRow } from './design'
import { uiError } from './uiError'
import type { AuthenticatedUser } from './types'

export function PasswordChangeDialog({ open, onClose, onChanged }: { open: boolean; onClose: () => void; onChanged: () => void }) {
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const ids = useId().replace(/:/g, '')
  useEffect(() => {
    if (!open) { setCurrentPassword(''); setNewPassword(''); setConfirmation(''); setError(''); setBusy(false) }
  }, [open])
  if (!open) return null
  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    setError('')
    if (newPassword.length < 6 || newPassword.length > 1024 || /\s/.test(newPassword)) {
      setError('新密码至少6位，最多1024位，不能含空格')
      return
    }
    if (newPassword === currentPassword) { setError('新密码不能与当前密码相同'); return }
    if (newPassword !== confirmation) { setError('两次输入的新密码不一致'); return }
    setBusy(true)
    try {
      await adminApi.changePassword({ currentPassword, newPassword })
      onChanged()
    } catch (reason) {
      setError(reason instanceof Error && reason.message.includes('AUTH_INVALID_CREDENTIALS') ? '当前密码不正确' : '密码修改失败，请检查密码规则后重试')
    } finally { setBusy(false) }
  }
  return <Dialog open onClose={onClose} title="修改密码" description="修改成功后，所有设备上的管理会话都会退出。" closeLabel="关闭修改密码"
    footer={<><Button onClick={onClose}>取消</Button><Button variant="primary" type="submit" form={`${ids}-form`} loading={busy}>{busy ? '正在修改…' : '修改密码'}</Button></>}>
    <form id={`${ids}-form`} className="password-form" onSubmit={submit} noValidate>
      <FormRow label="当前密码" htmlFor={`${ids}-current`}><PasswordInput id={`${ids}-current`} className="ds-control ds-input" autoFocus value={currentPassword} onChange={(event) => setCurrentPassword(event.target.value)} autoComplete="current-password" /></FormRow>
      <FormRow label="新密码" htmlFor={`${ids}-new`} hint="至少6位，最多1024位，不能含空格。" hintId={`${ids}-new-hint`}><PasswordInput id={`${ids}-new`} className="ds-control ds-input" value={newPassword} onChange={(event) => setNewPassword(event.target.value)} autoComplete="new-password" aria-describedby={`${ids}-new-hint`} /></FormRow>
      <FormRow label="再次输入新密码" htmlFor={`${ids}-confirm`}><PasswordInput id={`${ids}-confirm`} className="ds-control ds-input" value={confirmation} onChange={(event) => setConfirmation(event.target.value)} autoComplete="new-password" /></FormRow>
      {error && <p className="form-error" role="alert">{error}</p>}
    </form>
  </Dialog>
}

export default function AdminTopbar({ user, context, onLogout, onPasswordChanged, onNotice }: {
  user: Pick<AuthenticatedUser, 'displayName'>
  /** 左侧上下文：公司名或“平台管理”。 */
  context: string
  onLogout: () => Promise<void>
  /** 修改密码成功（所有会话已退出）后清理本页登录状态。 */
  onPasswordChanged: () => void
  /** 退出失败等提示。 */
  onNotice?: (message: string) => void
}) {
  const [passwordOpen, setPasswordOpen] = useState(false)
  const online = adminApi.mode === 'api'
  return <>
    <header className="topbar">
      <div className="context"><strong className="context-name" title={context}>{context}</strong></div>
      <div className="user-menu">
        <span className="user-name" title={user.displayName}>{user.displayName}</span>
        {online && <PhoneChange />}
        {online && <button type="button" className="text-button" onClick={() => setPasswordOpen(true)}>修改密码</button>}
        <button type="button" className="text-button" onClick={() => { void onLogout().catch(reason => onNotice?.(`退出失败：${uiError(reason, '退出未完成，请重试。')}`)) }}>退出</button>
      </div>
    </header>
    <PasswordChangeDialog open={passwordOpen} onClose={() => setPasswordOpen(false)} onChanged={onPasswordChanged} />
  </>
}
