import { useEffect, useRef, useState } from 'react'
import type React from 'react'
import { adminApi } from './api'

type EnrollmentPhase = 'idle' | 'password' | 'secret' | 'confirm' | 'recovery'

export default function MfaEnrollment({ onCompleted }: { onCompleted: () => void }) {
  const [phase, setPhase] = useState<EnrollmentPhase>('idle')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [secret, setSecret] = useState<string | null>(null)
  const [otpauthUri, setOtpauthUri] = useState<string | null>(null)
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([])
  const [saved, setSaved] = useState(false)
  const [message, setMessage] = useState('')
  const mounted = useRef(true)

  if (adminApi.mode !== 'api') {
    return <section className="mfa-enrollment" aria-labelledby="mfa-enrollment-title"><div className="section-heading"><div><p>账户安全</p><h2 id="mfa-enrollment-title">设置我的 MFA</h2></div></div><p className="boundary-note"><strong>本地演示不可用</strong><span>真实 MFA 设置仅在管理 API 模式提供。</span></p></section>
  }

  useEffect(() => () => {
    mounted.current = false
    setPassword('')
    setCode('')
    setSecret(null)
    setOtpauthUri(null)
    setRecoveryCodes([])
  }, [])

  const start = async (event: React.FormEvent) => {
    event.preventDefault(); setMessage('')
    if (!password) { setMessage('请输入当前密码'); return }
    try {
      const result = await adminApi.startMfaEnrollment(password)
      if (!mounted.current) return
      setSecret(result.secret); setOtpauthUri(result.otpauthUri); setPassword(''); setPhase('secret')
    } catch { if (mounted.current) setMessage('无法开始 MFA 设置，请检查密码或联系管理员') }
  }

  const confirm = async (event: React.FormEvent) => {
    event.preventDefault(); setMessage('')
    if (!/^[0-9]{6}$/.test(code)) { setMessage('请输入 6 位验证码'); return }
    try {
      const result = await adminApi.confirmMfaEnrollment(code)
      if (!mounted.current) return
      setSecret(null); setOtpauthUri(null); setCode(''); setRecoveryCodes(result.recoveryCodes); setPhase('recovery')
    } catch { if (mounted.current) setMessage('验证码无效或设置已失效，请重新开始') }
  }

  const copy = async (value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value)
      if (mounted.current) setMessage(`${label}已复制；请仅保存到受控密码管理器`)
    } catch { if (mounted.current) setMessage(`${label}复制失败，请使用受控方式手动保存`) }
  }

  const finish = () => {
    if (!saved) { setMessage('请先确认已安全保存 8 个恢复码'); return }
    setSecret(null); setOtpauthUri(null); setRecoveryCodes([]); setPassword(''); setCode(''); setMessage('')
    onCompleted()
  }

  return <section className="mfa-enrollment" aria-labelledby="mfa-enrollment-title">
    <div className="section-heading"><div><p>账户安全</p><h2 id="mfa-enrollment-title">设置我的 MFA</h2></div><span>不会显示或保存旧密钥</span></div>
    {phase === 'idle' && <><p className="empty-copy">为当前账户绑定身份验证器。设置前需要重新输入当前密码。</p><button className="primary" onClick={() => { setMessage(''); setPhase('password') }}>开始设置</button></>}
    {phase === 'password' && <form onSubmit={start} className="mfa-form"><label>当前密码<input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} /></label><button className="primary" type="submit">重新验证并继续</button></form>}
    {phase === 'secret' && <div className="mfa-secret"><p>请在身份验证器中添加账户。密钥只在当前设置流程中显示一次，不能发送给他人。</p><div className="mfa-secret-row"><span>密钥</span><code>{secret}</code><button className="secondary" onClick={() => secret && void copy(secret, '密钥')}>复制密钥</button></div><label>otpauth URI<textarea readOnly value={otpauthUri ?? ''} /></label><button className="secondary" onClick={() => otpauthUri && void copy(otpauthUri, 'URI')}>复制 URI</button><button className="primary" onClick={() => setPhase('confirm')}>我已添加，验证设备</button></div>}
    {phase === 'confirm' && <form onSubmit={confirm} className="mfa-form"><label>身份验证器 6 位验证码<input inputMode="numeric" maxLength={6} autoComplete="one-time-code" value={code} onChange={(event) => setCode(event.target.value.replace(/\D/g, ''))} /></label><button className="primary" type="submit">确认 MFA</button></form>}
    {phase === 'recovery' && <div className="mfa-recovery"><p>请立即把以下 8 个恢复码保存到受控密码管理器。它们只显示一次，服务端只保存哈希。</p><ol>{recoveryCodes.map((recoveryCode) => <li key={recoveryCode}><code>{recoveryCode}</code></li>)}</ol><button className="secondary" onClick={() => void copy(recoveryCodes.join('\n'), '恢复码')}>复制 8 个恢复码</button><label className="confirm-line"><input type="checkbox" checked={saved} onChange={(event) => setSaved(event.target.checked)} />我已安全保存全部恢复码</label><button className="primary" onClick={finish}>已保存并重新登录</button></div>}
    {message && <p className="form-error" role="status">{message}</p>}
  </section>
}
