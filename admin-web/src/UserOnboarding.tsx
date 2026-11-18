import { useEffect, useRef, useState, type FormEvent } from 'react'
import { adminApi } from './api'
import PasswordInput from './PasswordInput'
import { timeZoneLabel } from './timeZoneLabel'
import type { AdminSnapshot } from './types'
import './user-management.css'

type Mode = 'phone' | 'password'
type Result = { authorization_mode?: string; user?: { status: string }; role_assignment?: { status: string } }
const validId = (id?: string): id is string => Boolean(id && !['-', '—'].includes(id))

export default function UserOnboarding({ data, onRefresh, onStateChange }: { data: AdminSnapshot; onRefresh: () => void; onStateChange?: (state: { dirty: boolean; locked: boolean }) => void }) {
  const [mode, setMode] = useState<Mode>('phone'), [name, setName] = useState('')
  const [phone, setPhone] = useState(''), [login, setLogin] = useState(''), [password, setPassword] = useState('')
  const organizations = data.organizations.filter(item => validId(item.id))
  const [org, setOrg] = useState(() => organizations.length === 1 ? organizations[0].id : '')
  const [sites, setSites] = useState<string[]>([]), [role, setRole] = useState('VIEWER')
  const [siteQuery, setSiteQuery] = useState(''), [orgQuery, setOrgQuery] = useState('')
  const [reason, setReason] = useState(''), [until, setUntil] = useState('')
  const [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false)
  const [error, setError] = useState(''), [notice, setNotice] = useState('')
  const lock = useRef(false), alive = useRef(true)
  const retry = useRef<{ path: string; body: string; key: string } | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  const dirty = Boolean(name || phone || login || password || sites.length || reason || until || role !== 'VIEWER' || org !== (organizations.length === 1 ? organizations[0].id : ''))
  const notify = useRef(onStateChange); notify.current = onStateChange
  useEffect(() => { notify.current?.({ dirty, locked: busy || uncertain }) }, [dirty, busy, uncertain])
  useEffect(() => () => { notify.current?.({ dirty: false, locked: false }) }, [])
  useEffect(() => {
    if (!dirty && !busy && !uncertain) return
    const guard = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', guard); return () => window.removeEventListener('beforeunload', guard)
  }, [dirty, busy, uncertain])
  const stations = data.stations.filter(item => validId(item.id) && item.organizationId === org)
  const highPasswordRole = mode === 'password' && role === 'ORG_ADMIN'

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (lock.current) return
    setError(''); setNotice('')
    if (!uncertain) {
      if (!name.trim() || !org || !sites.length) { setError('请填写姓名并选择公司和至少一个基地。'); return }
      if (!organizations.some(item => item.id === org) || sites.some(id => !stations.some(item => item.id === id))) { setError('公司或基地范围已变化，请重新选择。'); return }
      if (highPasswordRole) { setError('公司管理员需绑定身份验证器，请选择手机号邀请完成开通。'); return }
      if (mode === 'password' && (!/^[A-Za-z0-9][A-Za-z0-9_.@-]{2,127}$/.test(login.trim()) || Array.from(password).length < 6 || Array.from(password).length > 1024 || /\s/.test(password))) { setError('登录名至少3位；密码需6–1024位，不能含空格。'); return }
      const expires = until ? new Date(until) : null
      if (expires && (!Number.isFinite(expires.getTime()) || expires.getTime() <= Date.now())) { setError('授权截止时间必须晚于当前时间。'); return }
      const payload = mode === 'phone'
        ? { phone: phone.startsWith('+') ? phone : `+86${phone}`, display_name: name.trim(), organization_id: org, station_ids: [...sites].sort(), role_code: role, reason: reason.trim() || '开通所选基地访问', ...(expires ? { valid_until: expires.toISOString() } : {}) }
        : { login_name: login.trim(), display_name: name.trim(), password, organization_ids: [org], station_ids: [...sites].sort(), role_code: role, reason: reason.trim() || '开通所选基地访问', ...(expires ? { valid_until: expires.toISOString() } : {}) }
      const path = mode === 'phone' ? '/users/phone-invitations' : '/users/onboard'
      const body = JSON.stringify(payload)
      if (retry.current?.body !== body || retry.current.path !== path) retry.current = { path, body, key: crypto.randomUUID() }
    }
    if (!retry.current) return
    lock.current = true; setBusy(true)
    let saved = false
    try {
      const command = retry.current
      const result = await adminApi.mutate<Result>(command.path, 'POST', JSON.parse(command.body), { idempotencyKey: command.key })
      if (!alive.current) return
      setNotice(mode === 'phone'
        ? result.authorization_mode === 'AFTER_PHONE_VERIFICATION' ? '邀请已创建。请让对方用此手机号获取验证码并确认本人邀请，完成后即可使用，无需审批。' : '邀请已创建。本人确认后，仍需按当前账号的审批规则完成授权。'
        : result.user?.status === 'ACTIVE' && result.role_assignment?.status === 'APPLIED' ? '用户已开通，可立即使用刚设置的账号密码登录，无需审批或再次启用。' : '账号与角色申请已保存，等待有权限的人员完成审批。')
      setName(''); setPhone(''); setLogin(''); setPassword(''); setSites([]); setOrg(organizations.length === 1 ? organizations[0].id : ''); setRole('VIEWER'); setReason(''); setUntil(''); setUncertain(false); retry.current = null
      saved = true
    } catch (failure) {
      if (!alive.current) return
      const code = failure && typeof failure === 'object' && 'reasonCode' in failure ? String(failure.reasonCode) : ''
      if (/^AUTH_SESSION_/.test(code)) { setPassword(''); retry.current = null; window.dispatchEvent(new Event('huahai-admin-session-ended')); setError('登录已失效，请重新登录。'); return }
      const status = failure && typeof failure === 'object' && 'status' in failure ? Number(failure.status) : 0
      const unknown = uncertain || !code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_(?:2|5|408|429)|RETRYABLE|RESPONSE_INVALID/.test(code)
      setUncertain(unknown)
      setError(unknown ? '结果尚未确认，已保留原请求。请确认原请求结果，不要重新创建。'
        : /LOGIN.*CONFLICT|USER.*EXIST|PHONE_IDENTITY_CONFLICT/.test(code) ? '账号或手机号已存在，请在用户列表中维护已有账号。'
        : code.includes('MFA_REQUIRED') ? '该角色需要额外身份验证，请改用手机号邀请。'
        : /SCOPE|FORBIDDEN/.test(code) ? '当前账号或所选基地不允许此操作，请重新核对。'
        : '未确认开通成功，请检查填写信息后重试。')
    } finally { lock.current = false; if (alive.current) setBusy(false) }
    if (saved) onRefresh()
  }

  return <section className="workspace-block user-onboarding" aria-label="新增用户"><header className="section-heading"><div><h2>新增用户</h2></div></header>
    <form onSubmit={submit}><fieldset disabled={busy || uncertain} className="asset-fields user-login-method"><legend className="user-sr-only">登录方式</legend><div className="user-method-options"><label><input type="radio" name="new-user-mode" checked={mode === 'phone'} onChange={() => { setMode('phone'); setError(''); setPassword(''); retry.current = null }} />手机号邀请</label><label><input type="radio" name="new-user-mode" checked={mode === 'password'} onChange={() => { setMode('password'); setError(''); retry.current = null }} />账号密码</label></div></fieldset>
    <fieldset disabled={busy || uncertain} className="asset-fields user-onboarding-fields"><legend className="user-sr-only">用户与访问范围</legend><div className="mutation-grid user-form-grid">
      <label>姓名<input required maxLength={128} autoComplete="off" value={name} onChange={event => setName(event.target.value)} /></label>
      {mode === 'phone' ? <label>手机号<input type="tel" required autoComplete="off" value={phone} onChange={event => setPhone(event.target.value)} placeholder="中国大陆手机号" /></label> : <><label>登录名<input required minLength={3} maxLength={128} autoComplete="off" value={login} onChange={event => setLogin(event.target.value)} /></label><label>初始密码<PasswordInput aria-label="初始密码" required minLength={6} maxLength={1024} autoComplete="new-password" value={password} onChange={event => setPassword(event.target.value)} /><small>至少6位</small></label></>}
      <label>角色<select value={role} onChange={event => setRole(event.target.value)}><option value="VIEWER">基地只读用户（仅查看大屏）</option><option value="STATION_OPERATOR">基地操作员</option><option value="ORG_ADMIN">公司管理员（需身份验证器）</option></select></label>
      {organizations.length > 6 && <label>查找公司<input type="search" value={orgQuery} onChange={event => setOrgQuery(event.target.value)} placeholder="公司名称" /></label>}<label>公司<select required value={org} onChange={event => { setOrg(event.target.value); setSites([]); setSiteQuery('') }}><option value="">请选择公司</option>{organizations.filter(item => organizations.length <= 6 || item.id === org || item.name.includes(orgQuery.trim())).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
    </div><fieldset className="user-scope-picker"><legend>授权基地</legend>{stations.length > 6 && <label>查找基地<input type="search" value={siteQuery} onChange={event => setSiteQuery(event.target.value)} placeholder="输入基地名称" /></label>}{stations.filter(item => stations.length <= 6 || item.name.includes(siteQuery.trim())).map(item => <label key={item.id} className="user-choice"><input type="checkbox" checked={sites.includes(item.id!)} onChange={() => setSites(current => current.includes(item.id!) ? current.filter(id => id !== item.id) : [...current, item.id!])} />{item.name}</label>)}{stations.length > 6 && !stations.some(item => item.name.includes(siteQuery.trim())) && <p className="user-scope-empty">没有匹配的基地</p>}<p className="user-inline-note">已选择 {sites.length} 个基地{sites.length ? '：' + stations.filter(item => sites.includes(item.id!)).map(item => item.name).join('、') : ''}</p>{!stations.length && <p>{org ? <>该公司暂无可选基地，请先创建基地，再办理首次开户。<a href={'/?workspace=stations&company_id=' + encodeURIComponent(org)} target="_blank" rel="noreferrer">创建该公司基地</a>；原表单资料保留。</> : '请先选择公司。'}</p>}</fieldset>
    <details className="user-extra-fields"><summary>期限与备注（选填）</summary><div className="user-form-grid"><label>授权截止时间<input type="datetime-local" value={until} onChange={event => setUntil(event.target.value)} /><small>留空为长期，按{timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone)}填写。</small></label><label>授权原因<input maxLength={500} value={reason} onChange={event => setReason(event.target.value)} placeholder="开通所选基地访问" /></label></div></details>
    <p className="user-inline-note">此处办理后台账号与所选基地授权，不会自动任命公司最高负责人。</p>{highPasswordRole && <p>公司管理员需额外身份验证，请切换为手机号邀请。</p>}
    </fieldset>{error && <p role="alert" className="form-error">{error}</p>}{notice && <p role="status">{notice}</p>}<div className="user-form-footer"><button type="submit" className="primary" disabled={busy || highPasswordRole}>{busy ? '正在办理…' : uncertain ? '确认原请求结果' : mode === 'phone' ? '创建邀请' : '创建并开通'}</button></div></form>
  </section>
}
