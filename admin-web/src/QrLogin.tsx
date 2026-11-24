// 微信扫码登录：默认登录方式。二维码 2 分钟有效，每 1.5 秒查一次结果，页面隐藏时暂停。
import { useCallback, useEffect, useRef, useState } from 'react'
import QRCode from 'qrcode'
import { Button } from './design'
import { uiError } from './uiError'
import { sessionCoordinator } from './api/sessionCoordinator'
import type { AuthenticatedUser } from './types'
import type { QrChallenge, QrLoginClient } from './api/qrLogin'

type Phase = 'loading' | 'pending' | 'scanned' | 'expired' | 'cancelled' | 'error'
const TOTAL_MS = 120_000
const BOX = 224

function textQrSrc(text: string): string {
  let svg = ''
  QRCode.toString(text, { type: 'svg', margin: 1, errorCorrectionLevel: 'M' }, (_e, out) => { svg = out ?? '' })
  return svg ? `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}` : ''
}

const clock = (ms: number) => { const s = Math.max(0, Math.ceil(ms / 1000)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` }

export default function QrLogin({ client, onDone, onSms, onPassword }: { client: QrLoginClient; onDone: (u: AuthenticatedUser) => void; onSms?: () => void; onPassword: () => void }) {
  const [phase, setPhase] = useState<Phase>('loading')
  const [challenge, setChallenge] = useState<QrChallenge | null>(null)
  const [name, setName] = useState('')
  const [error, setError] = useState('')
  const [now, setNow] = useState(() => Date.now())
  const generation = useRef(0)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const doneRef = useRef(onDone)
  doneRef.current = onDone

  const stop = () => { if (timer.current !== undefined) { clearTimeout(timer.current); timer.current = undefined } }

  const start = useCallback(() => {
    const gen = ++generation.current
    stop()
    setPhase('loading'); setChallenge(null); setName(''); setError('')
    const failed = (reason: unknown) => { if (gen !== generation.current) return; stop(); setError(uiError(reason, '无法连接服务，请检查网络后重试。')); setPhase('error') }
    const finish = (next: Phase) => { stop(); setPhase(next) }
    let strikes = 0
    const poll = async (c: QrChallenge) => {
      if (gen !== generation.current) return
      if (document.hidden) { timer.current = undefined; return }          // 隐藏时暂停；回到页面时立即补查
      if (Date.parse(c.expires_at) <= Date.now()) { finish('expired'); return }
      try {
        const r = await client.poll(c.challenge_id)
        if (gen !== generation.current) return
        strikes = 0
        if (r.status === 'AUTHENTICATED') { stop(); generation.current++; sessionCoordinator.bumpEpoch(); doneRef.current(r.user); return }
        if (r.status === 'EXPIRED') { finish('expired'); return }
        if (r.status === 'CANCELLED') { finish('cancelled'); return }
        if (r.status === 'SCANNED') { setName(r.display_name ?? ''); setPhase('scanned') } else setPhase('pending')
      } catch (reason) {
        if (gen !== generation.current) return
        if (reason && typeof reason === 'object' && (reason as { status?: number }).status === 404) { finish('expired'); return }
        if (++strikes < 2) { timer.current = setTimeout(() => void poll(c), 1500); return }   // 偶发失败先重试一次
        failed(reason); return
      }
      timer.current = setTimeout(() => void poll(c), c.poll_after_ms)
    }
    client.create().then(c => {
      if (gen !== generation.current) return
      setChallenge(c); setNow(Date.now()); setPhase('pending')
      resume.current = () => { if (timer.current === undefined) void poll(c) }
      timer.current = setTimeout(() => void poll(c), c.poll_after_ms)
    }, failed)
  }, [client])
  const resume = useRef<() => void>(() => undefined)

  useEffect(() => {
    start()
    const onVisible = () => { if (!document.hidden) { stop(); resume.current() } }
    document.addEventListener('visibilitychange', onVisible)
    return () => { generation.current++; stop(); document.removeEventListener('visibilitychange', onVisible) }
  }, [start])

  // 倒计时刷新（只在等待扫码 / 确认时跑）
  useEffect(() => {
    if (phase !== 'pending' && phase !== 'scanned') return
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [phase])

  const remaining = challenge ? Math.max(0, Date.parse(challenge.expires_at) - now) : 0
  const live = phase === 'pending' || phase === 'scanned'
  const src = challenge ? challenge.qr.kind === 'wxacode' ? `data:image/png;base64,${challenge.qr.image_base64}` : textQrSrc(challenge.qr.text) : ''
  const fraction = live ? Math.min(1, remaining / TOTAL_MS) : 0

  return <main className="login-page admin-app"><section className="login-panel qr-login" aria-labelledby="qr-login-title">
    <h1 id="qr-login-title">微信扫码登录</h1>
    <div className="qr-login__stage" style={{ width: BOX, height: BOX }}>
      <svg className="qr-login__ring" width={BOX} height={BOX} viewBox={`0 0 ${BOX} ${BOX}`} aria-hidden="true">
        <rect className="qr-login__track" x="2" y="2" width={BOX - 4} height={BOX - 4} rx="14" fill="none" />
        <rect className="qr-login__bar" x="2" y="2" width={BOX - 4} height={BOX - 4} rx="14" fill="none" pathLength={100} strokeDasharray={`${(fraction * 100).toFixed(1)} 100`} />
      </svg>
      {src && <img className={live ? 'qr-login__img' : 'qr-login__img qr-login__img--dim'} src={src} alt="登录二维码" width={BOX - 32} height={BOX - 32} />}
      {phase === 'loading' && <p className="qr-login__hint" role="status">正在生成二维码…</p>}
    </div>
    {phase === 'pending' && <p className="qr-login__text" role="status">打开微信小程序扫一扫登录。二维码还剩 <span className="qr-login__time">{clock(remaining)}</span></p>}
    {phase === 'scanned' && <p className="qr-login__text" role="status">已扫码{name ? `（${name}）` : ''}，请在手机上确认</p>}
    {phase === 'expired' && <><p className="qr-login__text" role="status">二维码已过期</p><Button variant="primary" onClick={start}>刷新</Button></>}
    {phase === 'cancelled' && <><p className="qr-login__text" role="status">已取消</p><Button variant="primary" onClick={start}>重新扫码</Button></>}
    {phase === 'error' && <><p className="form-error" role="alert">{error}</p><Button variant="primary" onClick={start}>重试</Button></>}
    <div className="qr-login__switch">
      {onSms && <Button variant="text" onClick={onSms}>短信验证码登录</Button>}
      <Button variant="text" onClick={onPassword}>账号密码登录</Button>
    </div>
  </section></main>
}
