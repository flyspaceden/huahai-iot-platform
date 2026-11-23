// 设置登录密码：短信登录开通的账号不需要旧密码，两次输入一致即可。成功后可以用“手机号 + 密码”登录；
// 本次登录保留，其他电脑上的登录退出。
import { useId, useState, type FormEvent } from 'react'
import PasswordInput from '../PasswordInput'
import { Button, Dialog, FormRow, useToast } from '../design'
import { SESSION_ENDED_EVENT, sessionEnded } from '../governanceShared'
import { openingErrorText, setOwnPassword } from '../organizations/companyOpening.api'

export default function SetPasswordDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  return open ? <SetPasswordBody onClose={onClose} /> : null
}

function passwordProblem(password: string, confirmation: string): string {
  if (password.length < 8) return '登录密码至少 8 位'
  if (password.length > 1024) return '登录密码不能超过 1024 位'
  if (/\s/.test(password)) return '登录密码不能有空格'
  if (password !== confirmation) return '两次输入不一致'
  return ''
}

function SetPasswordBody({ onClose }: { onClose: () => void }) {
  const ids = useId().replace(/:/g, '')
  const toast = useToast()
  const [password, setPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy) return
    const problem = passwordProblem(password, confirmation)
    setError(problem)
    if (problem) return
    setBusy(true)
    try {
      await setOwnPassword(password)
      toast.show({ message: '登录密码已设置，可以用手机号 + 密码登录；其他电脑上的登录已退出', tone: 'ok' })
      onClose()
    } catch (reason) {
      // /auth/ 路径的 401 不会自动结束会话，这里交给外壳回到登录页
      if (sessionEnded(reason)) { window.dispatchEvent(new Event(SESSION_ENDED_EVENT)); return }
      setError(openingErrorText(reason))
      setBusy(false)
    }
  }
  return <Dialog open onClose={onClose} title="设置登录密码" closeDisabled={busy}
    footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" type="submit" form={`${ids}-form`} loading={busy}>设置密码</Button></>}>
    <form id={`${ids}-form`} className="password-form" onSubmit={event => { void submit(event) }} noValidate>
      <FormRow label="新密码" htmlFor={`${ids}-new`} hint="至少 8 位，不能有空格" hintId={`${ids}-hint`}>
        <PasswordInput id={`${ids}-new`} className="ds-control ds-input" autoFocus value={password} onChange={event => setPassword(event.target.value)} autoComplete="new-password" aria-describedby={`${ids}-hint`} />
      </FormRow>
      <FormRow label="再次输入" htmlFor={`${ids}-confirm`}>
        <PasswordInput id={`${ids}-confirm`} className="ds-control ds-input" value={confirmation} onChange={event => setConfirmation(event.target.value)} autoComplete="new-password" />
      </FormRow>
      {error && <p className="form-error" role="alert">{error}</p>}
    </form>
  </Dialog>
}
