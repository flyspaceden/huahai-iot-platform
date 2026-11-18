import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import Identifier from './Identifier'
import { lookupUserCommand, assertUserCommandReceipt, type UserCommandResult } from './api/userCommandResults'
import UserOnboarding from './UserOnboarding'
import type { AdminSnapshot, IdentityUser } from './types'
import './user-management.css'
import { Button, Drawer, PageHeader, Pill, Select, Table, TextField, Textarea, Toolbar, type TableColumn, type Tone } from './design'

const statusTone = (status?: string): Tone => status === 'ACTIVE' ? 'ok' : status === 'LOCKED' || status === 'DISABLED' ? 'crit' : status === 'PENDING' ? 'warn' : 'neutral'

type UserDetail = { user_id: string; login_name: string; display_name: string; status: string; version: number; roles: string[]; organization_scopes: string[]; station_scopes: string[] }
type Role = { role_code: string; name: string; status: string; is_system: boolean }
type Action = 'profile' | 'role' | 'scope' | 'revoke' | 'sessions'
const statusNames: Record<string, string> = { PENDING: '待启用', ACTIVE: '已启用', LOCKED: '已锁定', DISABLED: '已停用' }
const transitions: Record<string, string[]> = { PENDING: ['ACTIVE', 'DISABLED'], ACTIVE: ['LOCKED', 'DISABLED'], LOCKED: ['ACTIVE', 'DISABLED'], DISABLED: ['ACTIVE'] }
const commandStatusNames: Record<string, string> = { DRAFT: '草稿', PENDING_REVIEW: '待审批', APPROVED: '已批准', REJECTED: '已拒绝', APPLIED: '已应用', EXPIRED: '已过期', CANCELLED: '已取消', FAILED: '未完成' }
const commandFieldNames: Record<string, string> = { operation: '操作', role_code: '原角色或资格校验参考', organization_ids: '原公司范围', station_ids: '原基地范围', valid_until: '原新增授权期限', reason: '原处理原因' }
const roleNames: Record<string, string> = { PLATFORM_SUPER_ADMIN: '平台超级管理员', ORG_ADMIN: '公司管理员', STATION_OPERATOR: '基地操作员', INSPECTOR: '检测人员', AI_ANALYST: 'AI 分析人员', REVIEWER: '审核人员', CONTROL_OPERATOR: '设备控制员', AUDITOR: '审计人员', VIEWER: '只读用户' }
const validId = (id: unknown): id is string => typeof id === 'string' && Boolean(id.trim()) && !['-', '—'].includes(id)
const codeOf = (e: unknown) => e && typeof e === 'object' && 'reasonCode' in e ? String(e.reasonCode) : ''
const uncertainError = (e: unknown) => { const status = e && typeof e === 'object' && 'status' in e ? Number(e.status) : 0; return !codeOf(e) || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_(?:2|5|408|429)|RETRYABLE|RESPONSE_INVALID/.test(codeOf(e)) }
const message = (e: unknown) => {
  const code = codeOf(e)
  if (/AUTH_SESSION|AUTH_REQUIRED/.test(code)) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return '登录已失效，请重新登录；不自动重放写入。' }
  if (/CHECKER_REQUIRED/.test(code)) return '缺少另一位具备资格的审核人员，请先配置独立复核人员。'
  if (/MFA_REQUIRED/.test(code)) return '服务端要求该高权限操作满足额外身份验证，请联系管理员完成安全配置。'
  if (/LAST_PLATFORM_ADMIN/.test(code)) return '必须保留另一位有效的平台超级管理员，不能执行此变更。'
  if (/VERSION|CONFLICT|STATE_TRANSITION|IF_MATCH/.test(code)) return '账户已变化，请重新读取最新详情后核对。'
  if (code === 'COMPANY_OWNER_REQUIRES_HANDOFF') return '该账号保留公司最高任命，请先在最高负责人入口核对或完成安全交接，再变更关联公司范围。'
  if (code === 'PHONE_IDENTITY_UNVERIFIED') return '该账号的既有手机号身份尚未验证，请先由本人完成原认证流程。'
  if (code === 'FUTURE_AUTHORIZATION_REQUIRES_REVIEW') return '账号存在未来生效或刚创建的授权，请先核对原授权计划；不会擅自重排有效期。'
  if (/ROLE_BINDING_EXISTS/.test(code)) return '该用户已经拥有此角色，请核对最新详情。'
  if (code === 'EXPLICIT_STATION_SCOPE_REQUIRED') return '该账号已有不限基地的旧授权，请先明确原有基地范围。'
  if (/FORBIDDEN|SCOPE/.test(code)) return '当前操作或授权范围不被允许，请核对账号与基地范围。'
  return uncertainError(e) ? '操作结果尚未确认，请先核验，不要新建重复请求。' : '操作失败，请检查内容；未确认任何权限变更成功。'
}
const sortedToggle = (ids: string[], id: string) => ids.includes(id) ? ids.filter(value => value !== id) : [...ids, id].sort()

type UserWorkspaceProps = { data: AdminSnapshot; roles: string[]; onRefresh: () => void; onPendingChange?: (pending: boolean) => void; accountId?: string }
export function UserWorkspace(props: UserWorkspaceProps) {
  // 切换真实账号必须重建本页状态，不能把上一操作者的筛选或草稿带入。
  return <UserWorkspaceState key={props.accountId ?? ''} {...props} />
}
function UserWorkspaceState({ data, roles, onRefresh, onPendingChange, accountId = '' }: UserWorkspaceProps) {
  const restoredView = useRef<Record<string, unknown>>((() => { const value = window.history.state?.huahaiUserDirectoryView; return adminApi.mode === 'api' && accountId && value?.accountId === accountId ? value : {} })())
  const restoredString = (key: string, max = 200) => typeof restoredView.current[key] === 'string' && String(restoredView.current[key]).length <= max ? String(restoredView.current[key]) : ''
  const [query, setQuery] = useState(() => restoredString('query'))
  const [search, setSearch] = useState(() => restoredString('query').trim()), [composing, setComposing] = useState(false)
  const [page, setPage] = useState(0), [cursor, setCursor] = useState(() => restoredString('cursor', 8192)), [previousCursors, setPreviousCursors] = useState<string[]>(() => Array.isArray(restoredView.current.previousCursors) && restoredView.current.previousCursors.every(value => typeof value === 'string' && value.length <= 8192) ? restoredView.current.previousCursors : []), [nextCursor, setNextCursor] = useState(''), [hasMore, setHasMore] = useState(false)
  const [serverUsers, setServerUsers] = useState<IdentityUser[]>([]), [listLoading, setListLoading] = useState(adminApi.mode === 'api'), [listError, setListError] = useState(''), [listRefresh, setListRefresh] = useState(0)
  const [selected, setSelected] = useState<string | null>(null)
  const [notice, setNotice] = useState('')
  const [creating, setCreating] = useState(false)
  const [onboarding, setOnboarding] = useState({ dirty: false, locked: false }), [editorPending, setEditorPending] = useState(false)
  const [statusFilter, setStatusFilter] = useState(() => statusNames[restoredString('statusFilter')] ? restoredString('statusFilter') : ''), [roleFilter, setRoleFilter] = useState(() => roleNames[restoredString('roleFilter')] ? restoredString('roleFilter') : ''), [companyFilter, setCompanyFilter] = useState(() => restoredString('companyFilter', 128)), [sort, setSort] = useState(() => ['name', '-name', 'created_at', '-created_at'].includes(restoredString('sort')) ? restoredString('sort') : 'name')
  const editorPendingRef = useRef(editorPending); editorPendingRef.current = editorPending
  const pending = useRef(onPendingChange); pending.current = onPendingChange
  useEffect(() => { pending.current?.(onboarding.dirty || onboarding.locked || editorPending) }, [onboarding.dirty, onboarding.locked, editorPending])
  useEffect(() => () => { pending.current?.(false) }, [])
  const manage = adminApi.mode === 'api' && roles.includes('PLATFORM_SUPER_ADMIN')
  const resetPage = () => { setPage(0); setCursor(''); setPreviousCursors([]); if (!composing) setSearch(query.trim()) }
  useEffect(() => {
    if (adminApi.mode !== 'api' || composing || query.trim() === search) return
    const timer = window.setTimeout(() => { setSearch(query.trim()); setPage(0); setCursor(''); setPreviousCursors([]) }, 300)
    return () => window.clearTimeout(timer)
  }, [query, search, composing])
  const listLocked = onboarding.locked || editorPending
  const viewUpdating = adminApi.mode === 'api' && (listLoading || composing || query.trim() !== search)
  const permissionFrame = [...roles].sort().join('|'), previousFrame = useRef(permissionFrame)
  useEffect(() => {
    if (adminApi.mode !== 'api' || !accountId) return
    try { window.history.replaceState({ ...window.history.state, huahaiUserDirectoryView: { accountId, query, statusFilter, roleFilter, companyFilter, sort, cursor: query.trim() === search ? cursor : '', previousCursors: query.trim() === search ? previousCursors : [] } }, '', window.location.href) } catch { /* 历史状态不可写时仍保持当前列表，不缓存人员资料。 */ }
  }, [accountId, query, statusFilter, roleFilter, companyFilter, sort, cursor, previousCursors, listLocked, search])
  useEffect(() => {
    if (adminApi.mode !== 'api') return
    let active = true; const controller = new AbortController()
    if (previousFrame.current !== permissionFrame) { setServerUsers([]); previousFrame.current = permissionFrame }
    setListLoading(true); setListError('')
    const params = new URLSearchParams({ limit: '15', sort })
    for (const [key, value] of Object.entries({ q: search, organization_id: companyFilter, role_code: roleFilter, status: statusFilter, cursor })) if (value) params.set(key, value)
    adminApi.read<{ items: UserDetail[]; has_more: boolean; next_cursor: string | null }>('/users?' + params, controller.signal).then(result => {
      if (!active) return
      if (!result || !Array.isArray(result.items) || result.items.length > 15 || typeof result.has_more !== 'boolean' || result.has_more && (!result.next_cursor || typeof result.next_cursor !== 'string' || result.next_cursor === cursor) || result.items.some(item => !validId(item.user_id) || typeof item.display_name !== 'string' || typeof item.login_name !== 'string' || !Array.isArray(item.roles) || !Array.isArray(item.organization_scopes) || !Array.isArray(item.station_scopes)) || new Set(result.items.map(item => item.user_id)).size !== result.items.length) throw new Error('账号分页资料不完整，请重新读取。')
      setServerUsers(result.items.map(item => ({ id: item.user_id, name: item.display_name, login: item.login_name, role: item.roles.map(role => roleNames[role] ?? role).join('、'), session: '', source: 'UNAVAILABLE', roles: item.roles, status: item.status, organizationIds: item.organization_scopes, stationIds: item.station_scopes, version: item.version })))
      setNextCursor(result.has_more ? result.next_cursor! : ''); setHasMore(result.has_more)
    }).catch(failure => { if (active) { if (/AUTH_SESSION|AUTH_REQUIRED|FORBIDDEN|SCOPE/.test(codeOf(failure)) || failure && typeof failure === 'object' && 'status' in failure && [401, 403].includes(Number(failure.status))) setServerUsers([]); if (codeOf(failure) === 'CURSOR_INVALID' && cursor) { resetPage(); setNotice('列表位置已失效，已从首页重新读取。'); return }; setListError(/AUTH_SESSION|AUTH_REQUIRED/.test(codeOf(failure)) ? message(failure) : /FORBIDDEN/.test(codeOf(failure)) ? '已无权读取后台账号目录。' : '账号目录未完整读取，请重新查询。'); if (/FORBIDDEN/.test(codeOf(failure))) { if (!editorPendingRef.current) setSelected(null) } } }).finally(() => { if (active) setListLoading(false) })
    return () => { active = false; controller.abort() }
  }, [search, companyFilter, roleFilter, statusFilter, sort, cursor, listRefresh, permissionFrame])
  const demoUsers = data.identityUsers.filter(user => `${user.name} ${user.login} ${(user.roles ?? []).map(role => roleNames[role] ?? role).join(' ')} ${statusNames[user.status ?? ''] ?? ''}`.toLowerCase().includes(query.toLowerCase()) && (!statusFilter || user.status === statusFilter) && (!roleFilter || user.roles?.includes(roleFilter)) && (!companyFilter || user.organizationIds?.includes(companyFilter))).sort((a, b) => { const order = sort === 'login' ? a.login.localeCompare(b.login, 'zh-CN') : a.name.localeCompare(b.name, 'zh-CN'); return (sort === '-name' ? -order : order) || String(a.id).localeCompare(String(b.id)) })
  const demoLast = Math.max(0, Math.ceil(demoUsers.length / 15) - 1), demoPage = Math.min(page, demoLast)
  const users = adminApi.mode === 'api' ? serverUsers : demoUsers.slice(demoPage * 15, demoPage * 15 + 15)
  const columns: TableColumn<IdentityUser>[] = [
    { key: 'user', title: '用户', minWidth: 200, render: user => <div className="um-identity"><span className="um-avatar" aria-hidden="true">{user.name.slice(0,1)}</span><div><strong>{user.name}</strong><span>{user.login}</span></div></div> },
    { key: 'roles', title: '角色', minWidth: 180, render: user => <div className="um-tags">{(user.roles ?? []).length ? user.roles!.map(role => <Pill key={role} tone="info" dot={false}>{roleNames[role] ?? '未识别角色'}</Pill>) : <span className="um-muted">尚未授予角色</span>}</div> },
    { key: 'scope', title: '授权范围', minWidth: 200, render: user => <div className="um-range"><span>{user.roles?.includes('PLATFORM_SUPER_ADMIN') ? '全部公司' : user.organizationIds?.length ? [...new Set(user.organizationIds)].map(id => data.organizations.find(item => item.id === id)?.name ?? '机构资料待核对').join('、') : '公司范围待读取'}</span><small>{user.roles?.includes('PLATFORM_SUPER_ADMIN') ? '全部基地' : user.stationIds?.length ? `${new Set(user.stationIds).size} 个基地` : user.stationCode || '基地范围待读取'}</small></div> },
    { key: 'status', title: '状态', width: 120, render: user => <Pill tone={statusTone(user.status)}>{statusNames[user.status ?? ''] ?? '状态待核验'}</Pill> },
    { key: 'action', title: '操作', width: 140, render: user => <Button size="sm" disabled={adminApi.mode !== 'api' || !validId(user.id) || viewUpdating || Boolean(listError)} onClick={() => setSelected(user.id)}>{manage ? '查看与维护' : '查看详情'}</Button> },
  ]
  return <section className="um-page user-workspace">
    <PageHeader title="后台登录账号" actions={<>{adminApi.mode === 'demo' && <Pill tone="warn">测试生成数据</Pill>}{manage && <Button variant="primary" disabled={onboarding.locked} onClick={() => { if (!creating || !onboarding.dirty || window.confirm('放弃未保存的开户资料？')) setCreating(value => !value) }}>{creating ? '收起新增用户' : '新增用户'}</Button>}</>} />
    {creating && manage && <UserOnboarding data={data} onRefresh={() => { setListRefresh(value => value + 1); onRefresh() }} onStateChange={setOnboarding} />}
    <Toolbar label="账号筛选" end={!viewUpdating && !listError ? <span className="um-muted um-count">{`本页 ${users.length} 位账号`}</span> : undefined}><TextField label="搜索账号" value={query} disabled={listLocked} onChange={e => { setQuery(e.target.value); if (adminApi.mode !== 'api') setPage(0) }} onCompositionStart={() => setComposing(true)} onCompositionEnd={event => { setQuery(event.currentTarget.value); setComposing(false) }} placeholder="姓名、登录名或账号编号" /><Select label="公司筛选" value={companyFilter} disabled={listLocked} onChange={e => { setCompanyFilter(e.target.value); resetPage() }} options={[{ value: '', label: '全部公司' }, ...data.organizations.filter(item => validId(item.id)).map(item => ({ value: item.id, label: item.name }))]} /><Select label="角色筛选" value={roleFilter} disabled={listLocked} onChange={e => { setRoleFilter(e.target.value); resetPage() }} options={[{ value: '', label: '全部角色' }, ...Object.entries(roleNames).map(([value, label]) => ({ value, label }))]} /><Select label="状态筛选" value={statusFilter} disabled={listLocked} onChange={e => { setStatusFilter(e.target.value); resetPage() }} options={[{ value: '', label: '全部状态' }, ...Object.entries(statusNames).map(([value, label]) => ({ value, label }))]} /><Select label="排序" value={sort} disabled={listLocked} onChange={e => { setSort(e.target.value); resetPage() }} options={[{ value: 'name', label: '姓名' }, { value: '-name', label: '姓名倒序' }, ...(adminApi.mode === 'api' ? [{ value: '-created_at', label: '最近创建' }, { value: 'created_at', label: '最早创建' }] : [{ value: 'login', label: '登录名' }])]} /></Toolbar>
    {notice && <p className="um-notice" role="status">{notice}</p>}{viewUpdating && <p className="um-muted" role="status">{serverUsers.length ? '正在更新账号…' : '正在读取账号…'}</p>}{listError && <p className="um-error" role="alert">{listError}<Button size="sm" onClick={() => setListRefresh(value => value + 1)}>重新读取账号</Button></p>}
    {users.length > 0 && <Table columns={columns} rows={users} rowKey="id" />}
    {!viewUpdating && !listError && !users.length && <p className="um-muted">当前范围没有匹配用户。</p>}
    {!listError && <div className="um-pagination"><Button disabled={listLocked || viewUpdating || (adminApi.mode === 'api' ? !previousCursors.length : !demoPage)} onClick={() => { if (adminApi.mode === 'api') { setCursor(previousCursors.at(-1)!); setPreviousCursors(previousCursors.slice(0, -1)) } else setPage(demoPage - 1) }}>上一页</Button><span className="um-muted">{`第 ${adminApi.mode === 'api' ? previousCursors.length + 1 : demoPage + 1} 页`}</span><Button disabled={listLocked || viewUpdating || (adminApi.mode === 'api' ? !hasMore : demoPage === demoLast)} onClick={() => { if (adminApi.mode === 'api') { setPreviousCursors([...previousCursors, cursor]); setCursor(nextCursor) } else setPage(demoPage + 1) }}>下一页</Button></div>}

    {selected && adminApi.mode === 'api' && (editorPending || users.some(user => user.id === selected)) && <UserEditor key={selected} id={selected} data={data} canWrite={manage} currentAccountId={accountId} onPendingChange={setEditorPending} onClose={() => setSelected(null)} onSaved={text => { setSelected(null); setNotice(text); setListRefresh(value => value + 1); onRefresh() }} />}
  </section>
}

function UserEditor({ id, data, onClose, onSaved, onPendingChange, canWrite, currentAccountId }: { id: string; data: AdminSnapshot; canWrite: boolean; currentAccountId: string; onClose: () => void; onSaved: (message: string) => void; onPendingChange: (pending: boolean) => void }) {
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
  const [orgQuery, setOrgQuery] = useState(''), [siteQuery, setSiteQuery] = useState('')
  const [reason, setReason] = useState('')
  const [until, setUntil] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [globalScope, setGlobalScope] = useState(false)
  const [busy, setBusy] = useState(false)
  const [blocked, setBlocked] = useState(false)
  const [uncertain, setUncertain] = useState(false), [accessDenied, setAccessDenied] = useState(false)
  const [error, setError] = useState(''), [lookupResult, setLookupResult] = useState<UserCommandResult | null>(null), [lookupMissing, setLookupMissing] = useState(false), [keyConflict, setKeyConflict] = useState(false), [lookingUp, setLookingUp] = useState(false)
  const alive = useRef(false), lock = useRef(false), actor = useRef('')
  const retry = useRef<{ body: string; key: string } | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => {
    let active = true
    const preserveCommand = Boolean(retry.current && (uncertain || busy))
    setDetail(null); setCatalog([]); setError(''); setAccessDenied(false); setBlocked(false); setLookupResult(null); setName(''); setRole(''); setReason(''); setStatus(''); setOrgs([]); setSites([]); setUntil(''); setGlobalScope(false)
    if (!preserveCommand) { setUncertain(false); setConfirmed(false); retry.current = null; setKeyConflict(false); setLookupMissing(false) }
    Promise.all([adminApi.read<UserDetail>(`/users/${encodeURIComponent(id)}`), canWrite ? adminApi.read<Role[]>('/roles') : Promise.resolve([]), canWrite ? adminApi.read<{ user_id: string }>('/me') : Promise.resolve({ user_id: currentAccountId })]).then(([user, available, me]) => {
      if (!active) return
      if (user.user_id !== id || !Number.isInteger(user.version) || user.version < 1 || !transitions[user.status] || typeof user.display_name !== 'string' || !Array.isArray(user.roles) || !Array.isArray(user.organization_scopes) || !Array.isArray(user.station_scopes) || canWrite && !validId(me.user_id) || !Array.isArray(available)) throw new Error('Invalid user detail')
      if (preserveCommand && canWrite && actor.current && actor.current !== me.user_id) throw new Error('请由原操作者恢复权限后核对原申请。')
      if (canWrite || !actor.current) actor.current = me.user_id
      setDetail(user); setName(user.display_name); setStatus(''); setSelf(me.user_id === id); setOrgs([...user.organization_scopes]); setSites([...user.station_scopes])
      setCatalog(available.filter(item => item.status === 'ACTIVE' && item.is_system === true && Boolean(roleNames[item.role_code])))
    }).catch(e => { if (active) { setBlocked(true); setError(message(e)) } })
    return () => { active = false }
  }, [id, load, canWrite, currentAccountId])
  const organizations = data.organizations.filter(item => validId(item.id))
  const stations = data.stations.filter(item => validId(item.id) && validId(item.organizationId) && orgs.includes(item.organizationId))
  const globalRole = action === 'role' && ['PLATFORM_SUPER_ADMIN', 'AUDITOR'].includes(role)
  const accessAction = ['role', 'scope', 'revoke'].includes(action)
  const foundOriginal = lookupResult?.result_state === 'SUCCEEDED'
  const dirty = Boolean(canWrite && !foundOriginal && detail && (name !== detail.display_name || status || role || reason || until || globalScope || JSON.stringify([...orgs].sort()) !== JSON.stringify([...detail.organization_scopes].sort()) || JSON.stringify([...sites].sort()) !== JSON.stringify([...detail.station_scopes].sort())))
  useEffect(() => { onPendingChange(busy || uncertain || dirty); return () => onPendingChange(false) }, [busy, uncertain, dirty, onPendingChange])
  useEffect(() => {
    if (!dirty && !busy && !uncertain) return
    const guard = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', guard); return () => window.removeEventListener('beforeunload', guard)
  }, [dirty, busy, uncertain])
  async function verifyAccess() {
    if (lock.current) return
    lock.current = true; setBusy(true); setError('')
    try {
      const me = await adminApi.read<{ user_id: string }>('/me')
      if (!actor.current || me.user_id !== actor.current) throw new Error('请由原操作者重新登录核对，不能换账号重放。')
      const [user, available] = await Promise.all([adminApi.read<UserDetail>(`/users/${encodeURIComponent(id)}`), adminApi.read<Role[]>('/roles')])
      if (!alive.current) return
      if (!user || user.user_id !== id || !Number.isSafeInteger(user.version) || user.version < 1 || !transitions[user.status] || typeof user.display_name !== 'string' || !Array.isArray(user.roles) || !Array.isArray(user.organization_scopes) || !Array.isArray(user.station_scopes) || !Array.isArray(available)) throw new Error('账号详情未完整读取，请重新核对。')
      setDetail(user); setName(user.display_name); setStatus(''); setOrgs([...user.organization_scopes]); setSites([...user.station_scopes]); setSelf(me.user_id === id)
      setCatalog(available.filter(item => item.status === 'ACTIVE' && item.is_system === true && Boolean(roleNames[item.role_code])))
      setAccessDenied(false); setBlocked(false)
      if (!accessAction) setUncertain(false)
    } catch (failure) { if (alive.current) setError(failure instanceof Error ? failure.message : message(failure)) }
    finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  async function checkOriginal(): Promise<'found' | 'missing' | 'pending' | 'failed'> {
    if (!retry.current) return 'failed'
    setLookingUp(true); setLookupMissing(false); setError('')
    try {
      const me = await adminApi.read<{ user_id: string }>('/me')
      if (!actor.current || me.user_id !== actor.current) throw new Error('请由原操作者重新登录核对，不能换账号重放。')
      const result = await lookupUserCommand(id, action === 'role' ? 'role-grant' : 'access-maintenance', retry.current.key)
      if (!alive.current) return 'failed'
      if (result.result_state === 'SUCCEEDED' && result.original_request.created_by !== actor.current) throw new Error('原申请操作者不匹配，仍需核对原记录。')
      setLookupResult(result)
      if (result.result_state === 'SUCCEEDED') { setUncertain(false); setBlocked(false); return 'found' }
      setUncertain(true); setError('原操作仍在核对中，不能据此判断未提交。请继续查原结果，不另建申请。'); return 'pending'
    } catch (failure) {
      if (!alive.current) return 'failed'
      const code = codeOf(failure), statusCode = failure && typeof failure === 'object' && 'status' in failure ? Number(failure.status) : 0
      if (statusCode === 404 || code === 'RESOURCE_NOT_FOUND') { setLookupMissing(true); setError('暂未查到原结果，不代表原请求未提交。可继续核对；恢复提交仍只用原编号与原内容。'); setUncertain(true); return 'missing' }
      else if (statusCode === 403 || /FORBIDDEN/.test(code)) { setDetail(null); setCatalog([]); setName(''); setRole(''); setReason(''); setOrgs([]); setSites([]); setUntil(''); setGlobalScope(false); setAccessDenied(true); setLookupResult(null); setError('当前没有核对原申请的安全资格；原编号仍保留，请由原操作者恢复权限后核对。') }
      else setError(failure instanceof Error ? failure.message : '原申请尚未查明，请继续核对原结果。')
      setUncertain(true); return 'failed'
    } finally { if (alive.current) setLookingUp(false) }
  }
  async function lookupOnly() {
    if (lock.current || !retry.current) return
    lock.current = true; setBusy(true)
    try { await checkOriginal() } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  const dismiss = () => { if (!lock.current && !uncertain && (!dirty || window.confirm('放弃未保存的用户修改？'))) onClose() }
  const submit = async (event: React.FormEvent, restoreOriginal = false) => {
    event.preventDefault()
    if (uncertain && accessAction && !restoreOriginal) { await lookupOnly(); return }
    if (!canWrite || lock.current || !detail || blocked || foundOriginal) return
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
      path += action === 'role' ? '/roles' : '/access-changes'
      if (self) { setError('不能为自己申请新增角色。'); return }
      if (uncertain && retry.current) payload = JSON.parse(retry.current.body) as Record<string, unknown>
      else {
        if (action === 'role' && (!catalog.some(item => item.role_code === role) || detail.roles.includes(role))) { setError('请选择当前目录中尚未拥有的角色。'); return }
        if (!reason.trim() || Array.from(reason.trim()).length > 1024) { setError('请填写 1–1024 个字符的授权原因。'); return }
        if (action === 'revoke' && !detail.roles.includes(role)) { setError('请选择该账号当前已有的角色。'); return }
        if (globalRole && !globalScope) { setError('该角色具有全局读取权限，必须明确确认全局授权。'); return }
        if (action === 'role' && !globalRole && (!orgs.length || (!sites.length && role !== 'ORG_ADMIN') || orgs.length > 200 || sites.length > 200)) { setError('请选择机构和授权基地；机构管理员可先不分配基地，每类最多200个。'); return }
        if (action !== 'revoke' && !globalRole && (orgs.some(org => !organizations.some(item => item.id === org)) || sites.some(site => !stations.some(item => item.id === site)))) { setError('授权范围已变化，请重新选择机构和基地。'); return }
        if (orgs.length > 200 || sites.length > 200) { setError('公司和基地范围每类最多200个。'); return }
        payload = action === 'revoke' ? { operation: 'REVOKE_ROLE', role_code: role, reason: reason.trim(), base_version: detail.version } : action === 'scope' ? { operation: 'REPLACE_SCOPES', organization_ids: [...orgs].sort(), station_ids: [...sites].sort(), reason: reason.trim(), base_version: detail.version } : { role_code: role, organization_ids: globalRole ? [] : [...orgs].sort(), station_ids: globalRole ? [] : [...sites].sort(), reason: reason.trim(), base_version: detail.version }
        if (action !== 'revoke' && until) { const time = new Date(until); if (Number.isNaN(time.getTime()) || time.getTime() <= Date.now()) { setError('授权截止时间必须晚于当前时间。'); return }; payload.valid_until = time.toISOString() }
        const body = JSON.stringify(payload)
        if (!retry.current || retry.current.body !== body) retry.current = { body, key: crypto.randomUUID() }
      }
    }
    lock.current = true; setBusy(true)
    try {
      if (restoreOriginal && await checkOriginal() !== 'missing') return;
      const result = await adminApi.mutate<Record<string, unknown>>(path, method, payload, { version: action === 'profile' ? detail.version : undefined, idempotencyKey: accessAction ? retry.current!.key : undefined })
      if (!alive.current) return
      if (accessAction) assertUserCommandReceipt(result, id, action === 'role' ? 'role-grant' : 'access-maintenance', actor.current, payload)
      if (self && action !== 'role') { window.dispatchEvent(new Event('huahai-admin-session-ended')); return }
      onSaved(action === 'scope' || action === 'revoke' ? result.status === 'APPLIED' ? action === 'scope' ? '账号共用范围已更新，原登录会话已结束。' : '选中角色已撤销，共用范围和其他角色保留。' : '维护申请已创建，需继续原审批流程，尚未生效。' : action === 'role' ? result.status === 'APPLIED' ? '角色授权已生效。' : '角色申请已创建，请在原审批流程提交并完成复核后生效。' : action === 'sessions' ? '登录会话已结束，账号状态未改动。' : '账户资料已更新，原登录会话已结束。')
    } catch (e) {
      if (!alive.current) return
      if (accessAction && (uncertainError(e) || codeOf(e) === 'IDEMPOTENCY_KEY_REUSED')) { setUncertain(true); if (codeOf(e) === 'IDEMPOTENCY_KEY_REUSED') setKeyConflict(true); await checkOriginal(); return }
      if (/FORBIDDEN/.test(codeOf(e)) || e && typeof e === 'object' && 'status' in e && Number(e.status) === 403) {
        const keep = uncertain && accessAction && retry.current !== null
        setDetail(null); setCatalog([]); setName(''); setStatus(''); setRole(''); setOrgs([]); setSites([]); setReason(''); setUntil(''); setGlobalScope(false); setAccessDenied(true); setBlocked(false); setUncertain(keep)
        if (!keep) { retry.current = null; setConfirmed(false) }
        setError(keep ? '账号访问已失效，受限资料已清除；原维护结果待核对，请恢复真实权限后继续原操作。' : '当前已无权执行此账号操作，受限资料和未保存草稿已清除。'); return
      }
      setError(message(e))
      if (uncertainError(e)) { setUncertain(true); if (!accessAction) setBlocked(true) }
      else if (/VERSION|CONFLICT|STATE_TRANSITION|FORBIDDEN|SCOPE/.test(codeOf(e))) setBlocked(true)
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  return <Drawer open size="lg" title={canWrite ? "用户详情与维护" : "账号详情"} closeLabel="关闭编辑" closeOnScrim={false} closeDisabled={busy || uncertain} onClose={dismiss}><div className="um-editor">
    {error && !detail && <p role="alert" className="um-error">{error}</p>}
    {lookupResult?.result_state === 'SUCCEEDED' && <section className="um-block" aria-label="持久化原申请"><h3>已找到原申请记录</h3><p className="um-muted">以下是原创建回执与当前申请记录；当前表单草稿未另行保存或应用。</p><dl className="um-facts"><dt>原申请编号</dt><dd><Identifier value={lookupResult.request_id} label="原申请编号" /></dd><dt>原创建状态</dt><dd>{commandStatusNames[lookupResult.original_request.status] ?? '状态待核对'}</dd><dt>当前申请状态</dt><dd>{lookupResult.current_request ? commandStatusNames[lookupResult.current_request.status] ?? '状态待核对' : '当前记录暂不可读'}</dd></dl>{lookupResult.original_request.expires_at && Number.isFinite(Date.parse(lookupResult.original_request.expires_at)) && Date.parse(lookupResult.original_request.expires_at) <= Date.now() && <p>原申请审批窗口已到期，历史创建回执仍保留；这不改写已应用的记录。</p>}<details className="um-details"><summary>原申请内容</summary><dl className="um-facts">{Object.entries(lookupResult.original_request.payload).filter(([key]) => !/hash|secret|token|password/i.test(key)).map(([key, value]) => <div key={key}><dt>{commandFieldNames[key] ?? '原记录附加信息'}</dt><dd>{Array.isArray(value) ? value.map((item, index) => <span key={index}><Identifier value={String(item)} label="原范围编号" /> </span>) : value == null ? '未设置' : key === 'operation' ? value === 'REVOKE_ROLE' ? '撤销既有角色' : '替换账号共用范围（不新增角色）' : key === 'role_code' ? roleNames[String(value)] ?? '原角色待核对' : String(value)}</dd></div>)}</dl></details><div className="um-actions"><a className="ds-btn ds-btn--secondary" href={'/?workspace=approvals&request_id=' + encodeURIComponent(lookupResult.request_id)} target="_blank" rel="noreferrer"><span className="ds-btn__label">查看原审批</span></a><Button onClick={() => onSaved('已核对原申请记录，当前表单未另行保存或应用。')}>关闭当前草稿</Button></div></section>}
    {accessDenied && <Button disabled={busy} onClick={() => { void verifyAccess() }}>重新核验账号访问</Button>}
    {!detail && !error && !accessDenied && <p className="um-muted">{canWrite ? '正在读取最新用户详情与角色目录…' : '正在读取账号详情…'}</p>}
    {blocked && <Button disabled={busy} onClick={() => { setLoad(value => value + 1) }}>重新读取详情</Button>}
    {detail && <><div className="um-identity um-identity--lg"><span className="um-avatar" aria-hidden="true">{detail.display_name.slice(0,1)}</span><div><strong>{detail.display_name}</strong><span>{detail.login_name}{self ? '（当前账户）' : ''}</span></div><Pill tone={statusTone(detail.status)}>{statusNames[detail.status]}</Pill></div>
      <details className="um-scope"><summary>现有授权<span>{detail.roles.length} 个角色 · {detail.station_scopes.length} 个明确基地</span></summary><dl><dt>角色</dt><dd>{detail.roles.map(item => roleNames[item] ?? '未识别角色').join(' / ') || '尚未授予角色'}</dd><dt>机构</dt><dd>{detail.organization_scopes.map(id => data.organizations.find(item => item.id === id)?.name ?? '范围详情不可用').join('、') || '未限定机构；是否全局读取由角色决定'}</dd><dt>基地</dt><dd>{detail.station_scopes.map(id => data.stations.find(item => item.id === id)?.name ?? '范围详情不可用').join('、') || '未分配具体基地范围'}</dd></dl><p className="um-muted">撤销角色保留共用范围；调整账号共用范围会影响此账号全部范围受限角色。</p></details>
      {canWrite && !foundOriginal ? <form onSubmit={submit}>
        <fieldset disabled={busy || blocked || uncertain || foundOriginal} className="um-fieldset">
          <div role="group" aria-label="办理事项" className="um-actions um-action-tabs">{(['profile', 'role', 'scope', 'revoke', 'sessions'] as const).filter(choice => !self || choice === 'profile' || choice === 'sessions').map(choice => <Button key={choice} size="sm" variant={action === choice ? 'primary' : 'secondary'} aria-label={choice === 'profile' ? '修改姓名与账户状态' : choice === 'role' ? '新增角色授权' : choice === 'scope' ? '调整账号共用范围' : choice === 'revoke' ? '撤销既有角色' : '撤销登录会话'} aria-pressed={action === choice} disabled={['role', 'scope', 'revoke'].includes(choice) && self} onClick={() => { if (choice === action || dirty && !window.confirm('放弃当前未保存的修改并切换办理事项？')) return; setAction(choice); setName(detail.display_name); setStatus(''); setRole(''); setReason(''); setUntil(''); setGlobalScope(false); setOrgs([...detail.organization_scopes]); setSites([...detail.station_scopes]); setConfirmed(false) }}>{choice === 'profile' ? '账户资料' : choice === 'role' ? '新增角色授权' : choice === 'scope' ? '共用范围' : choice === 'revoke' ? '撤销角色' : '登录会话'}</Button>)}</div>
          {action === 'profile' && <><div className="um-grid"><TextField label="显示名称" value={name} maxLength={128} onChange={e => { setName(e.target.value); setConfirmed(false) }} /><Select label="账户状态" value={status} disabled={self} onChange={e => { setStatus(e.target.value); setConfirmed(false) }} options={[{ value: '', label: '保持现状' }, ...transitions[detail.status].map(item => ({ value: item, label: statusNames[item] }))]} /></div><p className="um-muted">{self ? '不能修改自身状态。修改自己的显示名称也会结束当前登录。' : '修改资料或状态会结束该用户已有会话；启用不等于已授予角色。'}</p></>}
          {action === 'sessions' && <p className="um-callout">{self ? '撤销自己的会话后，本页面会立即退出登录。' : '将结束该用户已有登录会话，但不会停用账号，也不会撤销业务角色。'}</p>}
          {(action === 'role' || action === 'scope') && <>{action === 'role' ? <Select label="角色" value={role} onChange={e => { setRole(e.target.value); setGlobalScope(false); setConfirmed(false) }} options={[{ value: '', label: '请选择' }, ...catalog.filter(item => !detail.roles.includes(item.role_code)).map(item => ({ value: item.role_code, label: roleNames[item.role_code] }))]} /> : <div className="um-callout" aria-label="共用范围影响"><strong>影响此账号全部范围受限角色</strong><p>{detail.roles.map(item => roleNames[item] ?? item).join('、') || '当前没有角色'}</p>{detail.roles.some(item => ['PLATFORM_SUPER_ADMIN', 'AUDITOR'].includes(item)) && <p>平台管理员或审计角色的全局读取由角色决定，不因共用范围缩小而取消。</p>}</div>}
            {globalRole ? <label className="um-choice"><input type="checkbox" checked={globalScope} onChange={e => { setGlobalScope(e.target.checked); setConfirmed(false) }} />明确申请全局权限；该角色不能按普通基地人员理解</label> : <><div className="um-scope-grid"><fieldset className="um-picker"><legend>机构范围</legend>{organizations.length > 6 && <TextField label="查找机构" type="search" value={orgQuery} onChange={e => setOrgQuery(e.target.value)} placeholder="机构名称" />}{organizations.filter(item => organizations.length <= 6 || item.name.includes(orgQuery.trim())).map(item => <label key={item.id} className="um-choice"><input type="checkbox" checked={orgs.includes(item.id)} onChange={() => { const next = sortedToggle(orgs, item.id); setOrgs(next); setSiteQuery(''); setSites(current => current.filter(site => data.stations.some(s => s.id === site && s.organizationId && next.includes(s.organizationId)))); setConfirmed(false) }} />{item.name}</label>)}{organizations.length > 6 && !organizations.some(item => item.name.includes(orgQuery.trim())) && <p className="um-muted">没有匹配的机构</p>}</fieldset><fieldset className="um-picker"><legend>{role === 'ORG_ADMIN' ? '授权基地（可稍后分配）' : '授权基地'}</legend>{stations.length > 6 && <TextField label="查找授权基地" type="search" value={siteQuery} onChange={e => setSiteQuery(e.target.value)} placeholder="基地名称" />}{stations.filter(item => stations.length <= 6 || item.name.includes(siteQuery.trim())).map(item => <label key={item.id} className="um-choice"><input type="checkbox" checked={sites.includes(item.id!)} onChange={() => { setSites(current => sortedToggle(current, item.id!)); setConfirmed(false) }} />{item.name}</label>)}{stations.length > 6 && !stations.some(item => item.name.includes(siteQuery.trim())) && <p className="um-muted">没有匹配的基地</p>}{!stations.length && <p className="um-muted">{orgs.length ? '所选机构暂无可选基地' : '先选择机构'}</p>}</fieldset></div><p className="um-muted">{action === 'scope' ? '未勾选的公司与基地将从共用范围移除；保留项沿用原时效，新勾选项按本次期限授权。清空后明确不授予基地范围。' : role === 'ORG_ADMIN' ? '未选择基地时，本次不新增基地访问权限。' : '请选择可以访问的基地。'}</p></>}
            <div className="um-summary" aria-label="本次授权范围">{globalRole ? <strong>全局授权</strong> : <>本次选择<strong>{orgs.length} 个机构</strong><strong>{sites.length} 个基地</strong></>}<span>{action === 'scope' ? '替换共用范围' : '原授权保留'}</span></div><div className="um-grid"><TextField label={action === 'scope' ? '新增范围截止时间（选填）' : '授权截止时间（选填）'} type="datetime-local" value={until} onChange={e => { setUntil(e.target.value); setConfirmed(false) }} hint={action === 'scope' ? '仅影响新增范围，保留项沿用原时效' : '留空为长期授权'} /><Textarea label="授权原因" maxLength={1024} aria-required="true" placeholder="例如：负责日常管理" value={reason} onChange={e => { setReason(e.target.value); setConfirmed(false) }} /></div>
          </>}
          {action === 'revoke' && <><p className="um-muted">仅撤销选中的现有角色，其他角色与账号共用范围保留；执行后结束该账号原登录会话。</p><Select label="撤销角色" value={role} onChange={event => { setRole(event.target.value); setConfirmed(false) }} options={[{ value: '', label: '请选择已有角色' }, ...detail.roles.map(item => ({ value: item, label: roleNames[item] ?? item }))]} /><Textarea label="撤销原因" value={reason} maxLength={1024} onChange={event => { setReason(event.target.value); setConfirmed(false) }} /></>}
        </fieldset>
        {uncertain && <p className="um-callout">上次结果尚未确认。{accessAction ? '只能按原内容、原请求标识重试，不能更改后重复创建申请。' : '请重新读取详情并核验账户或会话现状；不会自动重放操作。'}</p>}
        <div className="um-footer">{error && <p role="alert" className="um-error">{error}</p>}<label className="um-choice um-confirm"><input type="checkbox" disabled={busy || blocked || uncertain} checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />我已核对目标用户、操作影响与授权范围</label>{uncertain && accessAction && lookupMissing && !keyConflict && <Button disabled={busy} onClick={event => { void submit(event, true) }}>用原编号恢复提交</Button>}<Button variant="primary" disabled={busy || blocked && !(uncertain && accessAction)} type="submit">{busy ? lookingUp ? '正在核对原结果…' : '正在提交…' : uncertain ? accessAction ? action === 'role' ? '确认原角色申请结果' : '确认原维护申请结果' : '请先核验上次操作' : action === 'role' ? '保存角色授权' : action === 'scope' ? '保存共用范围调整' : action === 'revoke' ? '保存角色撤销申请' : action === 'sessions' ? '确认撤销会话' : '保存账户修改'}</Button></div>
      </form> : <p className="um-muted">当前为只读查看，资料与范围由服务器按当前资格读取。</p>}</>}
    {!canWrite && uncertain && retry.current && <Button disabled={busy} onClick={() => { void lookupOnly() }}>核对原申请</Button>}
  </div></Drawer>
}
