import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { adminApi } from './api'
import type { AdminSnapshot } from './types'

const validId = (id: string | undefined): id is string => Boolean(id?.trim() && !['-', '—'].includes(id.trim()))
const toggle = (ids: string[], id: string) => ids.includes(id) ? ids.filter(item => item !== id) : [...ids, id]

/** Render only for PLATFORM_SUPER_ADMIN; the API independently enforces IAM authorization. */
export function UserCreator({ data, onRefresh }: { data: AdminSnapshot; onRefresh: () => void }) {
  const [login, setLogin] = useState('')
  const [name, setName] = useState('')
  const [password, setPassword] = useState('')
  const [organizations, setOrganizations] = useState<string[]>([])
  const [stations, setStations] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const locked = useRef(false)
  const alive = useRef(true)
  const retry = useRef<{ body: string; key: string } | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  const organizationOptions = data.organizations.filter(item => validId(item.id))
  const stationOptions = data.stations.filter(item => validId(item.id) && validId(item.organizationId) && organizations.includes(item.organizationId))
  const changeOrganization = (id: string) => {
    const next = toggle(organizations, id)
    setOrganizations(next)
    setStations(current => current.filter(stationId => data.stations.some(item => item.id === stationId && item.organizationId && next.includes(item.organizationId))))
  }
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (locked.current || adminApi.mode !== 'api') return
    setError(''); setSuccess('')
    let body: string
    if (uncertain && retry.current) body = retry.current.body
    else {
      if (!/^[A-Za-z0-9][A-Za-z0-9_.@-]{2,127}$/.test(login.trim())) { setError('登录名需为 3–128 位，以字母或数字开头，可含字母、数字、下划线、点、@ 和连字符。'); return }
      if (!name.trim() || name.trim().length > 128) { setError('请填写 1–128 个字符的显示名称。'); return }
      if (Array.from(password).length < 12 || Array.from(password).length > 1024) { setError('初始密码需为 12–1024 个字符。'); return }
      if (organizations.length > 200 || stations.length > 200) { setError('每次最多选择 200 个经营主体和 200 个基地。'); return }
      if (organizations.some(id => !organizationOptions.some(item => item.id === id)) || stations.some(id => !stationOptions.some(item => item.id === id))) { setError('所选范围已变化，请重新核对经营主体和基地。'); return }
      if (organizations.length && !stations.length) { setError('请明确选择至少一个基地；不选基地会在现有权限规则中表示所选机构内不限制基地，因此这里不允许隐式扩大范围。'); return }
      body = JSON.stringify({ login_name: login.trim(), display_name: name.trim(), password, organization_ids: [...organizations].sort(), station_ids: [...stations].sort() })
      if (!retry.current || retry.current.body !== body) retry.current = { body, key: crypto.randomUUID() }
    }
    locked.current = true; setBusy(true)
    try {
      await adminApi.mutate('/users', 'POST', JSON.parse(body) as Record<string, unknown>, { idempotencyKey: retry.current!.key })
      if (!alive.current) return
      setSuccess('账号已创建。尚未授予业务角色，请在用户管理中按审批规则完成角色授权；创建账号不等于已获得管理权限。')
      setLogin(''); setName(''); setPassword(''); setOrganizations([]); setStations([]); setUncertain(false); retry.current = null
      onRefresh()
    } catch (reason) {
      if (!alive.current) return
      const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
      if (code.startsWith('AUTH_SESSION_')) {
        setPassword(''); retry.current = null
        window.dispatchEvent(new Event('huahai-admin-session-ended'))
        setError('登录已失效，请重新登录。不会自动重放创建请求。')
      } else if (!code || /NETWORK|RESPONSE_INVALID|HTTP_5/.test(code)) {
        setUncertain(true)
        setError('创建结果尚未确认。已锁定原始内容，请点击“确认原请求结果”以同一请求重试，避免重复创建。不要刷新页面后重新创建。')
      } else {
        setUncertain(false)
        setError(code.includes('FORBIDDEN') ? '当前账号没有创建用户的权限。' : /LOGIN.*(EXIST|CONFLICT)|USER.*EXIST/.test(code) ? '登录名已存在，请核对用户列表。' : '创建失败，请核对账号及授权范围；服务端未确认创建成功。')
      }
    } finally { locked.current = false; if (alive.current) setBusy(false) }
  }
  if (adminApi.mode !== 'api') return null
  return <section className="workspace-block" aria-label="创建管理账号">
    <div className="section-heading"><h2>创建管理账号</h2></div>
    <p>先创建账号和业务范围，再独立申请角色授权。只选择该人员实际负责的机构与基地。</p>
    <form onSubmit={submit}>
      <fieldset disabled={busy || uncertain} className="asset-fields">
        <legend>账号资料</legend>
        <div className="mutation-grid">
          <label>登录名 *<input aria-label="新账号登录名" autoComplete="off" required minLength={3} maxLength={128} value={login} onChange={e => setLogin(e.target.value)} /></label>
          <label>显示名称 *<input aria-label="新账号显示名称" required maxLength={128} value={name} onChange={e => setName(e.target.value)} /></label>
          <label>初始密码 *<input aria-label="新账号初始密码" type="password" autoComplete="new-password" required minLength={12} maxLength={1024} value={password} onChange={e => setPassword(e.target.value)} /><small>至少 12 个字符；密码不会显示在创建结果中。</small></label>
        </div>
      </fieldset>
      <fieldset disabled={busy || uncertain} className="asset-fields">
        <legend>经营主体范围</legend>
        {!organizationOptions.length && <p>没有可选经营主体，可以先创建无业务范围账号。</p>}
        {organizationOptions.map(item => <label key={item.id} style={{ display: 'flex', alignItems: 'center', gap: 8 }}><input style={{ width: 'auto' }} type="checkbox" checked={organizations.includes(item.id)} onChange={() => changeOrganization(item.id)} />{item.name}</label>)}
      </fieldset>
      <fieldset disabled={busy || uncertain} className="asset-fields">
        <legend>基地范围</legend>
        <p>选择机构不会自动勾选基地。选了机构后必须明确选择基地，避免把空基地范围解释为机构内全部基地。</p>
        {stationOptions.map(item => <label key={item.id} style={{ display: 'flex', alignItems: 'center', gap: 8 }}><input style={{ width: 'auto' }} type="checkbox" checked={stations.includes(item.id!)} onChange={() => setStations(current => toggle(current, item.id!))} />{item.name}（{item.organization}）</label>)}
        {!stationOptions.length && <p>{organizations.length ? '所选机构暂无可选基地；请先建档，或取消机构选择后创建无业务范围账号。' : '尚未选择机构；不选机构和基地将创建无业务范围账号。'}</p>}
      </fieldset>
      {error && <p role="alert" className="form-error">{error}</p>}
      {success && <p role="status" className="success-copy">{success}</p>}
      <button className="primary" type="submit" disabled={busy}>{busy ? '正在创建…' : uncertain ? '确认原请求结果' : '创建账号'}</button>
    </form>
  </section>
}
