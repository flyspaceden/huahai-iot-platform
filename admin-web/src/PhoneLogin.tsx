// 短信验证码登录：手机号 → 验证码 → 进入。不再有身份验证器绑定 / 输入与恢复码分支。
// 仍保留“确认本人邀请”的开通步骤（服务端要求时才出现）。
import { useState } from 'react'
import { phoneErrorMessage } from './phoneErrors'
import { request } from './api/http'
import { sessionCoordinator } from './api/sessionCoordinator'
import type { AuthenticatedUser } from './types'
import { Button, TextField } from './design'

type Result = { status: string; user?: { user_id?: string; display_name: string; roles: string[] }; challenge_id?: string; invitations?: Array<{ invitation_id: string; status: string; accepted: boolean }> }

/** 服务端仍要求身份验证器（开关打开的环境）：短信页不再提供该步骤，请改用账号密码登录。 */
const NEEDS_PASSWORD = '暂时不能用短信登录这个账号，请改用账号密码登录。'

export default function PhoneLogin({ onDone, onPassword }: { onDone: (u: AuthenticatedUser) => void; onPassword: () => void }) {
  const [phone, setPhone] = useState('')
  const [code, setCode] = useState('')
  const [challenge, setChallenge] = useState('')
  const [phase, setPhase] = useState<'sms' | 'onboarding'>('sms')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState<Result | null>(null)
  const run = async (task: () => Promise<void>) => { setBusy(true); setError(''); try { await task() } catch (e) { setError(phoneErrorMessage(e)) } finally { setBusy(false) } }
  const complete = async (r: Result): Promise<void> => {
    if (r.status === 'READY') {
      r = await request<Result>('/auth/phone-onboarding/complete', { method: 'POST', body: '{}' })
      if (!['AUTHENTICATED', 'MFA_REQUIRED'].includes(r.status)) throw new Error('AUTH_RESPONSE_INVALID')
    }
    if (r.status === 'AUTHENTICATED' && r.user) { onDone({ ...(r.user.user_id ? { userId: r.user.user_id } : {}), displayName: r.user.display_name, roles: r.user.roles }); return }
    if (r.status === 'MFA_REQUIRED') { setPhase('sms'); setCode(''); setError(NEEDS_PASSWORD); return }
    setPhase('onboarding'); setStatus(r); setCode('')
  }
  const requestCode = () => void run(async () => {
    sessionCoordinator.bumpEpoch()
    const r = await request<Result>('/auth/sms/challenges', { method: 'POST', body: JSON.stringify({ phone: phone.startsWith('+') ? phone : `+86${phone}`, purpose: 'LOGIN' }) })
    setChallenge(r.challenge_id || '')
    setNotice('验证码已发送。如未收到，请联系管理员确认手机号已添加。')
  })
  return <main className="login-page admin-app"><section className="login-panel phone-login">
    <h1>{phase === 'onboarding' ? '完成账号开通' : '进入你的基地工作区'}</h1>
    {phase === 'onboarding' ? <>
      <p role="status">手机号已验证，请确认本人邀请。</p>
      <p>当前状态：{status?.status === 'READY' ? '可以进入' : '开通中'}</p>
      {status?.invitations?.map(i => <Button key={i.invitation_id} disabled={busy || i.accepted} onClick={() => void run(async () => { await complete(await request<Result>(`/auth/phone-invitations/${i.invitation_id}/accept`, { method: 'POST', body: '{}' })) })}>{i.accepted ? `已确认 · ${i.status === 'APPLIED' ? '授权已生效' : '等待权限生效'}` : '确认本人邀请'}</Button>)}
      <div className="phone-login__actions">
        <Button disabled={busy} onClick={() => void run(async () => { setStatus(await request<Result>('/auth/phone-onboarding/status')) })}>刷新开通状态</Button>
        <Button variant="primary" disabled={busy} onClick={() => void run(async () => { await complete(await request<Result>('/auth/phone-onboarding/complete', { method: 'POST', body: '{}' })) })}>开通完成，进入</Button>
      </div>
    </> : <form onSubmit={e => { e.preventDefault(); void run(async () => { await complete(await request<Result>('/auth/sms/verify', { method: 'POST', body: JSON.stringify({ challenge_id: challenge, code }) })) }) }}>
      <div className="phone-login__phone">
        <TextField label="手机号（中国大陆 +86）" type="tel" inputMode="numeric" autoComplete="tel" value={phone} onChange={e => { setPhone(e.target.value); setChallenge('') }} />
        <Button disabled={busy || !phone.trim()} onClick={requestCode}>获取短信验证码</Button>
      </div>
      <TextField label="短信验证码" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={e => setCode(e.target.value)} />
      <Button variant="primary" type="submit" block disabled={busy || !code || !challenge}>验证并进入</Button>
    </form>}
    {notice && phase === 'sms' && <p role="status">{notice}</p>}
    {error && <p className="form-error" role="alert">{error}</p>}
    <Button variant="text" className="login-switch" disabled={busy} onClick={onPassword}>账号密码登录</Button>
  </section></main>
}
