import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import { AssetDialog } from './AssetWorkspace'
import UserOnboarding from './UserOnboarding'
import type { AdminSnapshot } from './types'

type UserDetail = { user_id: string; login_name: string; display_name: string; status: string; version: number; roles: string[]; organization_scopes: string[]; station_scopes: string[] }
type Role = { role_code: string; name: string; status: string; is_system: boolean }
type Action = 'profile' | 'role' | 'sessions'
const statusNames: Record<string, string> = { PENDING: '待启用', ACTIVE: '已启用', LOCKED: '已锁定', DISABLED: '已停用' }
const transitions: Record<string, string[]> = { PENDING: ['ACTIVE', 'DISABLED'], ACTIVE: ['LOCKED', 'DISABLED'], LOCKED: ['ACTIVE', 'DISABLED'], DISABLED: ['ACTIVE'] }
const roleNames: Record<string, string> = { PLATFORM_SUPER_ADMIN: '平台超级管理员', ORG_ADMIN: '机构管理员', STATION_OPERATOR: '基地操作员', INSPECTOR: '检测人员', AI_ANALYST: 'AI 分析人员', REVIEWER: '审核人员', CONTROL_OPERATOR: '设备控制员', AUDITOR: '审计人员', VIEWER: '只读用户' }
const validId = (id: unknown): id is string => typeof id === 'string' && Boolean(id.trim()) && !['-', '—'].includes(id)
const codeOf = (e: unknown) => e && typeof e === 'object' && 'reasonCode' in e ? String(e.reasonCode) : ''
const uncertainError = (e: unknown) => !codeOf(e) || /NETWORK|HTTP_5|RESPONSE_INVALID/.test(codeOf(e))
const message = (e: unknown) => {
  const code = codeOf(e)
  if (/AUTH_SESSION|AUTH_REQUIRED/.test(code)) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return '登录已失效，请重新登录；不自动重放写入。' }
  if (/CHECKER_REQUIRED/.test(code)) return '缺少另一位具备资格的审核人员，请先配置独立复核人员。'
  if (/MFA_REQUIRED/.test(code)) return '服务端要求该高权限操作满足额外身份验证，请联系管理员完成安全配置。'
  if (/LAST_PLATFORM_ADMIN/.test(code)) return '必须保留另一位有效的平台超级管理员，不能执行此变更。'
  if (/VERSION|CONFLICT|STATE_TRANSITION|IF_MATCH/.test(code)) return '账户已变化，请重新读取最新详情后核对。'
  if (/ROLE_BINDING_EXISTS/.test(code)) return '该用户已经拥有此角色，请核对最新详情。'
  if (code === 'EXPLICIT_STATION_SCOPE_REQUIRED') return '该账号已有不限基地的旧授权，请先明确原有基地范围。'
  if (/FORBIDDEN|SCOPE/.test(code)) return '当前操作或授权范围不被允许，请核对账号与基地范围。'
  return uncertainError(e) ? '操作结果尚未确认，请先核验，不要新建重复请求。' : '操作失败，请检查内容；未确认任何权限变更成功。'
}
const sortedToggle = (ids: string[], id: string) => ids.includes(id) ? ids.filter(value => value !== id) : [...ids, id].sort()

export function UserWorkspace({ data, roles, onRefresh }: { data: AdminSnapshot; roles: string[]; onRefresh: () => void }) {
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState<string | null>(null)
  const [notice, setNotice] = useState('')
  const [creating, setCreating] = useState(false)
  const manage = adminApi.mode === 'api' && roles.includes('PLATFORM_SUPER_ADMIN')
  const users = data.identityUsers.filter(user => `${user.name} ${user.login} ${(user.roles ?? []).map(role => roleNames[role] ?? role).join(' ')} ${statusNames[user.status ?? ''] ?? ''}`.toLowerCase().includes(query.toLowerCase()))
  const last = Math.max(0, Math.ceil(users.length / 15) - 1), current = Math.min(page, last)
  return <section className="page-section">
    <header className="page-title"><div><h1>用户、角色与会话</h1><p>admin 分配角色保存后直接生效；其他账号按审批规则办理。授权范围以服务端核验结果为准。</p></div>{manage && <button className="primary" onClick={() => setCreating(value => !value)}>{creating ? '收起新增用户' : '新增用户'}</button>}</header>
    {creating && manage && <UserOnboarding data={data} onRefresh={onRefresh} />}
    <div className="asset-toolbar"><label>搜索用户<input value={query} onChange={e => { setQuery(e.target.value); setPage(0) }} placeholder="姓名、登录名、角色或状态" /></label><span>已加载范围内 {users.length} 个用户</span></div>
    {notice && <p role="status">{notice}</p>}
    <div className="table-frame"><table><thead><tr><th>显示名称</th><th>登录名</th><th>角色</th><th>状态</th><th>操作</th></tr></thead><tbody>{users.slice(current * 15, current * 15 + 15).map(user => <tr key={user.id}><td data-label="显示名称">{user.name}</td><td data-label="登录名">{user.login}</td><td data-label="角色">{(user.roles ?? []).map(role => roleNames[role] ?? '未识别角色').join(' / ') || '尚未授予角色'}</td><td data-label="状态">{statusNames[user.status ?? ''] ?? '状态待核验'}</td><td data-label="操作"><button className="secondary" disabled={!manage || !validId(user.id)} onClick={() => setSelected(user.id)}>查看与维护</button></td></tr>)}</tbody></table></div>
    {!users.length && <p>当前范围没有匹配用户。</p>}
    <div className="asset-pagination"><button disabled={!current} onClick={() => setPage(current - 1)}>上一页</button><span>第 {current + 1} / {last + 1} 页</span><button disabled={current === last} onClick={() => setPage(current + 1)}>下一页</button></div>
    {selected && manage && data.identityUsers.some(user => user.id === selected) && <UserEditor key={selected} id={selected} data={data} onClose={() => setSelected(null)} onSaved={text => { setSelected(null); setNotice(text); onRefresh() }} />}
  </section>
}

function UserEditor({ id, data, onClose, onSaved }: { id: string; data: AdminSnapshot; onClose: () => void; onSaved: (message: string) => void }) {
  const [detail, setDetail] = useState<UserDetail | null>(null)
  const [catalog, setCatalog] = useState<Role[]>([])
  const [self, setSelf] = useState(false)
  const [load, setLoad] = useState(0)
  const [action, setAction] = useState<Action>('profile')
  const [name, setName] = useState('')
  const [status, setStatus] = useState('')
  const [role, setRole] = useState('')
  const [orgs, setOrgs] = useState<string[]>([])
  const [sites, setSites] = useState<string[]>([])
  const [reason, setReason] = useState('')
  const [until, setUntil] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [globalScope, setGlobalScope] = useState(false)
  const [busy, setBusy] = useState(false)
  const [blocked, setBlocked] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const [error, setError] = useState('')
  const alive = useRef(false), lock = useRef(false)
  const retry = useRef<{ body: string; key: string } | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => {
    let active = true
    setDetail(null); setError(''); setBlocked(false); setUncertain(false); setConfirmed(false); retry.current = null
    Promise.all([adminApi.read<UserDetail>(`/users/${encodeURIComponent(id)}`), adminApi.read<Role[]>('/roles'), adminApi.read<{ user_id: string }>('/me')]).then(([user, available, me]) => {
      if (!active) return
      if (user.user_id !== id || !Number.isInteger(user.version) || user.version < 1 || !transitions[user.status] || typeof user.display_name !== 'string' || !Array.isArray(user.roles) || !Array.isArray(user.organization_scopes) || !Array.isArray(user.station_scopes) || !validId(me.user_id) || !Array.isArray(available)) throw new Error('Invalid user detail')
      setDetail(user); setName(user.display_name); setStatus(''); setSelf(me.user_id === id); setOrgs([...user.organization_scopes]); setSites([...user.station_scopes])
      setCatalog(available.filter(item => item.status === 'ACTIVE' && item.is_system === true && Boolean(roleNames[item.role_code])))
    }).catch(e => { if (active) { setBlocked(true); setError(message(e)) } })
    return () => { active = false }
  }, [id, load])
  const organizations = data.organizations.filter(item => validId(item.id))
  const stations = data.stations.filter(item => validId(item.id) && validId(item.organizationId) && orgs.includes(item.organizationId))
  const globalRole = ['PLATFORM_SUPER_ADMIN', 'AUDITOR'].includes(role)
  const dismiss = () => { if (!lock.current && window.confirm('确定关闭用户维护？未提交内容将丢弃；结果不确定的操作请先核验。')) onClose() }
  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (lock.current || !detail || blocked) return
    setError('')
    let payload: Record<string, unknown> = {}, path = `/users/${encodeURIComponent(id)}`, method: 'POST' | 'PATCH' = 'POST'
    if (!confirmed) { setError('请先确认本次操作影响。'); return }
    if (action === 'profile') {
      if (!name.trim() || Array.from(name.trim()).length > 128) { setError('显示名称需为 1–128 个字符。'); return }
      if (name !== detail.display_name) payload.display_name = name.trim()
      if (status) { if (self || !transitions[detail.status].includes(status)) { setError('不能修改自身状态或执行不允许的状态转换。'); return }; payload.target_status = status }
      if (!Object.keys(payload).length) { setError('没有需要保存的修改。'); return }
      payload.version = detail.version; method = 'PATCH'
    } else if (action === 'sessions') path += '/revoke-sessions'
    else {
      path += '/roles'
      if (self) { setError('不能为自己申请新增角色。'); return }
      if (uncertain && retry.current) payload = JSON.parse(retry.current.body) as Record<string, unknown>
      else {
        if (!catalog.some(item => item.role_code === role) || detail.roles.includes(role)) { setError('请选择当前目录中尚未拥有的角色。'); return }
        if (!reason.trim() || Array.from(reason.trim()).length > 1024) { setError('请填写 1–1024 个字符的授权原因。'); return }
        if (globalRole && !globalScope) { setError('该角色具有全局读取权限，必须明确确认全局授权。'); return }
        if (!globalRole && (!orgs.length || (!sites.length && role !== 'ORG_ADMIN') || orgs.length > 200 || sites.length > 200)) { setError('请选择机构和授权基地；机构管理员可先不分配基地，每类最多200个。'); return }
        if (!globalRole && (orgs.some(org => !organizations.some(item => item.id === org)) || sites.some(site => !stations.some(item => item.id === site)))) { setError('授权范围已变化，请重新选择机构和基地。'); return }
        payload = { role_code: role, organization_ids: globalRole ? [] : [...orgs].sort(), station_ids: globalRole ? [] : [...sites].sort(), reason: reason.trim(), base_version: detail.version }
        if (until) { const time = new Date(until); if (Number.isNaN(time.getTime()) || time.getTime() <= Date.now()) { setError('授权截止时间必须晚于当前时间。'); return }; payload.valid_until = time.toISOString() }
        const body = JSON.stringify(payload)
        if (!retry.current || retry.current.body !== body) retry.current = { body, key: crypto.randomUUID() }
      }
    }
    lock.current = true; setBusy(true)
    try {
      const result = await adminApi.mutate<Record<string, unknown>>(path, method, payload, { version: action === 'profile' ? detail.version : undefined, idempotencyKey: action === 'role' ? retry.current!.key : undefined })
      if (!alive.current) return
      if (self && action !== 'role') { window.dispatchEvent(new Event('huahai-admin-session-ended')); return }
      onSaved(action === 'role' ? result.status === 'APPLIED' ? '角色授权已生效，无需再审批。账号需处于已启用状态才能登录。' : `角色变更申请已创建${typeof result.request_id === 'string' ? `（${result.request_id}）` : ''}，角色尚未生效，请在待审批中继续办理。` : action === 'sessions' ? '已执行会话撤销。该操作不等于停用账户。' : '账户资料已更新，服务端已撤销该用户原有会话。')
    } catch (e) {
      if (!alive.current) return
      setError(message(e))
      if (uncertainError(e)) { setUncertain(true); if (action !== 'role') setBlocked(true) }
      else if (/VERSION|CONFLICT|STATE_TRANSITION|FORBIDDEN|SCOPE/.test(codeOf(e))) setBlocked(true)
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  return <AssetDialog title="用户详情与维护" onClose={dismiss}>
    {error && <p role="alert" className="form-error">{error}</p>}
    {!detail && !error && <p>正在读取最新用户详情与角色目录…</p>}
    {blocked && <button disabled={busy} onClick={() => { if (window.confirm('重新读取用于核验现状，不会自动重复上次操作。确定继续？')) setLoad(value => value + 1) }}>重新读取详情</button>}
    {detail && <><dl><dt>登录名</dt><dd>{detail.login_name}{self ? '（当前账户）' : ''}</dd><dt>账户状态</dt><dd>{statusNames[detail.status]}</dd><dt>现有角色</dt><dd>{detail.roles.map(item => roleNames[item] ?? '未识别角色').join(' / ') || '尚未授予角色'}</dd><dt>机构范围</dt><dd>{detail.organization_scopes.map(id => data.organizations.find(item => item.id === id)?.name ?? '范围详情不可用').join('、') || '未限定机构；是否全局读取由角色决定'}</dd><dt>基地范围</dt><dd>{detail.station_scopes.map(id => data.stations.find(item => item.id === id)?.name ?? '范围详情不可用').join('、') || '未分配具体基地范围'}</dd></dl>
      <form onSubmit={submit}>
        <fieldset disabled={busy || blocked || uncertain} className="asset-fields">
          <div role="group" aria-label="办理事项" className="asset-toolbar">{(['profile', 'role', 'sessions'] as const).map(choice => <button key={choice} type="button" className={action === choice ? 'primary' : 'secondary'} aria-pressed={action === choice} disabled={choice === 'role' && self} onClick={() => { setAction(choice); setConfirmed(false) }}>{choice === 'profile' ? '修改姓名与账户状态' : choice === 'role' ? '分配角色' : '撤销登录会话'}</button>)}</div>
          {action === 'profile' && <><label>显示名称<input value={name} maxLength={128} onChange={e => { setName(e.target.value); setConfirmed(false) }} /></label><label>账户状态<select value={status} disabled={self} onChange={e => { setStatus(e.target.value); setConfirmed(false) }}><option value="">保持现状</option>{transitions[detail.status].map(item => <option key={item} value={item}>{statusNames[item]}</option>)}</select></label><p>{self ? '不能修改自身状态。修改自己的显示名称也会结束当前登录。' : '修改资料或状态会结束该用户已有会话；启用不等于已授予角色。'}</p></>}
          {action === 'sessions' && <p>{self ? '撤销自己的会话后，本页面会立即退出登录。' : '将结束该用户已有登录会话，但不会停用账号，也不会撤销业务角色。'}</p>}
          {action === 'role' && <><label>角色<select value={role} onChange={e => { setRole(e.target.value); setGlobalScope(false); setConfirmed(false) }}><option value="">请选择</option>{catalog.filter(item => !detail.roles.includes(item.role_code)).map(item => <option key={item.role_code} value={item.role_code}>{roleNames[item.role_code]}</option>)}</select></label>
            {globalRole ? <label><input type="checkbox" style={{ width: 'auto' }} checked={globalScope} onChange={e => { setGlobalScope(e.target.checked); setConfirmed(false) }} />明确申请全局权限；该角色不能按普通基地人员理解</label> : <><fieldset><legend>机构范围</legend>{organizations.map(item => <label key={item.id} style={{ display: 'block' }}><input type="checkbox" style={{ width: 'auto' }} checked={orgs.includes(item.id)} onChange={() => { const next = sortedToggle(orgs, item.id); setOrgs(next); setSites(current => current.filter(site => data.stations.some(s => s.id === site && s.organizationId && next.includes(s.organizationId)))); setConfirmed(false) }} />{item.name}</label>)}</fieldset><fieldset><legend>{role === 'ORG_ADMIN' ? '授权基地（可稍后分配）' : '授权基地'}</legend>{stations.map(item => <label key={item.id} style={{ display: 'block' }}><input type="checkbox" style={{ width: 'auto' }} checked={sites.includes(item.id!)} onChange={() => { setSites(current => sortedToggle(current, item.id!)); setConfirmed(false) }} />{item.name}</label>)}</fieldset><p>{role === 'ORG_ADMIN' ? '未选择基地时，本次不新增基地访问权限。' : '请选择可以访问的基地。'}</p></>}
            <label>授权截止时间（选填）<input type="datetime-local" value={until} onChange={e => { setUntil(e.target.value); setConfirmed(false) }} /></label><small>电脑时区：{Intl.DateTimeFormat().resolvedOptions().timeZone}。留空为无固定截止时间，申请仍有独立审批有效期。</small><label>授权原因<textarea maxLength={1024} value={reason} onChange={e => { setReason(e.target.value); setConfirmed(false) }} /></label><p>admin 保存后直接生效；其他账号需完成审批。既有账户范围会保留，请核对该用户原有授权。</p>
          </>}
          <label><input type="checkbox" style={{ width: 'auto' }} checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />我已核对目标用户、操作影响与授权范围</label>
        </fieldset>
        {uncertain && <p>上次结果尚未确认。{action === 'role' ? '只能按原内容、原请求标识重试，不能更改后重复创建申请。' : '请重新读取详情并核验账户或会话现状；不会自动重放操作。'}</p>}
        <button className="primary" disabled={busy || blocked} type="submit">{busy ? '正在提交…' : uncertain ? action === 'role' ? '确认原角色申请结果' : '请先核验上次操作' : action === 'role' ? '保存角色授权' : action === 'sessions' ? '确认撤销会话' : '保存账户修改'}</button>
      </form></>}
  </AssetDialog>
}
