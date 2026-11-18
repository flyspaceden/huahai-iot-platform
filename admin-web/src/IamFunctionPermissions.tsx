import './permission-workspace.css'
import Identifier from './Identifier'
import { useEffect, useRef, useState } from 'react'
import { getCollection, request } from './api/http'
import { adminApi } from './api'
import ActionPermissions, { samePermissionGrants, type ActionPermission, type PermissionState } from './ActionPermissions'
import { FarmRequestError, farmError } from './api/farm'
import type { FunctionAccess } from './functionPermissions'
import { companyUsersPage, type FunctionUserQuery, type FunctionUser as User } from './api/functionUsers'
import { Button, Drawer, Pill, Select, Table, Tabs, TextField, Textarea, Toolbar, tabPanelProps, type TableColumn } from './design'
import './org-access.css'

const ROLE_OPTIONS = Object.entries({ PLATFORM_SUPER_ADMIN: '平台超级管理员', ORG_ADMIN: '公司管理员', STATION_OPERATOR: '基地操作员', INSPECTOR: '检测人员', AI_ANALYST: 'AI分析人员', REVIEWER: '审核人员', CONTROL_OPERATOR: '设备控制员', AUDITOR: '审计人员', VIEWER: '只读用户' }).map(([value, label]) => ({ value, label }))

type Company = { organization_id: string; name: string }
type Owner = { user_id: string; display_name: string; state: 'ACTIVE' | 'REVOKED'; version: number }
type IamPermissions = PermissionState & { user_id: string; organization_id: string; surface_mode: 'BACKEND_AND_SCREEN' | 'SCREEN_ONLY' }
const codeOf = (value: unknown) => value && typeof value === 'object' && 'reasonCode' in value ? String(value.reasonCode) : ''
const statusOf = (value: unknown) => value && typeof value === 'object' && 'status' in value ? Number(value.status) : 0
const unknownWrite = (value: unknown) => !codeOf(value) || statusOf(value) >= 500 || [408, 429].includes(statusOf(value)) || /NETWORK|HTTP_(?:2|5|408|429)|RETRYABLE|RESPONSE_INVALID/.test(codeOf(value))
const items = <T,>(value: T[] | { items: T[] }) => Array.isArray(value) ? value : value.items
const ownerItems = (value: Owner[] | { items: Owner[] }) => { const rows = value && typeof value === 'object' ? items(value) : undefined; if (!Array.isArray(rows) || rows.some(row => !row || typeof row.user_id !== 'string' || !row.user_id || !['ACTIVE', 'REVOKED'].includes(row.state) || !Number.isSafeInteger(row.version) || row.version < 1)) throw new FarmRequestError('RESPONSE_INVALID', '负责人名单不完整，请重新读取。'); return rows }
export default function IamFunctionPermissions({ onPendingChange }: { onPendingChange?: (pending: boolean) => void } = {}) {
  const requestedUser = new URL(window.location.href).searchParams.get('people_user_id') ?? ''
  const targetUserId = /^[A-Za-z0-9_.:-]{1,128}$/.test(requestedUser) ? requestedUser : ''
  const [ownerCompanies, setOwnerCompanies] = useState<string[]>([]), [platformAdmin, setPlatformAdmin] = useState(false), [actorId, setActorId] = useState(''), [catalog, setCatalog] = useState<ActionPermission[]>([]), [companies, setCompanies] = useState<Company[]>([]), [users, setUsers] = useState<User[]>([])
  const [userQuery, setUserQuery] = useState(targetUserId), [cursor, setCursor] = useState(''), [previousCursors, setPreviousCursors] = useState<string[]>([]), [nextCursor, setNextCursor] = useState(''), [hasMore, setHasMore] = useState(false), [userStatus, setUserStatus] = useState(''), [userRole, setUserRole] = useState(''), [userSort, setUserSort] = useState<FunctionUserQuery['sort']>('name'), [section, setSection] = useState<'actions' | 'owners'>(() => new URL(window.location.href).searchParams.get('people_owner_view') === '1' ? 'owners' : 'actions'), [owners, setOwners] = useState<Owner[]>([]), [ownerReason, setOwnerReason] = useState(''), [ownerBusy, setOwnerBusy] = useState(false), [ownerAuthorized, setOwnerAuthorized] = useState(false)
  const ownerLock = useRef(false)
  const ownerCommand = useRef<{ company: string; user: User; payload: { expected_version: number; state: string; reason: string }; id: string } | null>(null)
  const [ownerUncertain, setOwnerUncertain] = useState(false), [ownerRefreshFailed, setOwnerRefreshFailed] = useState(false)
  const [detailError, setDetailError] = useState(''), [permissionDenied, setPermissionDenied] = useState(false), [ownerDenied, setOwnerDenied] = useState(false)
  const [company, setCompany] = useState(''), [selected, setSelected] = useState<User | null>(null), [detail, setDetail] = useState<IamPermissions | null>(null), [surface, setSurface] = useState<'BACKEND_AND_SCREEN' | 'SCREEN_ONLY'>('BACKEND_AND_SCREEN'), [reason, setReason] = useState(''), [surfaceEdited, setSurfaceEdited] = useState(false)
  const [error, setError] = useState(''), [notice, setNotice] = useState(''), [loading, setLoading] = useState(true), [companyLoading, setCompanyLoading] = useState(false)
  const sequence = useRef(0), abort = useRef<AbortController | null>(null)
  const [permissionPending, setPermissionPending] = useState(false), [permissionMutationPending, setPermissionMutationPending] = useState(false)
  const pendingCallback = useRef(onPendingChange); pendingCallback.current = onPendingChange
  useEffect(() => { pendingCallback.current?.(permissionPending || ownerBusy || ownerUncertain) }, [permissionPending, ownerBusy, ownerUncertain])
  const operationLocked = permissionPending || ownerBusy || ownerUncertain
  useEffect(() => {
    if (!operationLocked) return
    const guard = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', guard); return () => window.removeEventListener('beforeunload', guard)
  }, [operationLocked])
  useEffect(() => () => { pendingCallback.current?.(false) }, [])
  useEffect(() => {
    const controller = new AbortController(); setLoading(true)
    Promise.all([request<ActionPermission[] | { items: ActionPermission[] }>('/function-permissions', { signal: controller.signal }), getCollection<Company>('/organizations'), request<{ user_id?: string; roles: string[]; function_access?: FunctionAccess }>('/me', { signal: controller.signal })]).then(([permissions, organizations, me]) => { if (!controller.signal.aborted) { setActorId(me.user_id ?? ''); setPlatformAdmin(me.roles?.includes('PLATFORM_SUPER_ADMIN') ?? false); setOwnerCompanies(me.function_access?.organization_permissions?.filter(item => item.is_company_permission_owner).map(item => item.organization_id) ?? (me.function_access?.is_company_permission_owner && me.function_access.organization_id ? [me.function_access.organization_id] : [])); setCatalog(items(permissions)); setCompanies(organizations) } }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => { controller.abort(); abort.current?.abort(); sequence.current += 1 }
  }, [])
  useEffect(() => {
    setUsers([]); setOwners([]); setOwnerAuthorized(false); setError(''); if (!company || !(platformAdmin || ownerCompanies.includes(company))) { setCompanyLoading(false); return }
    setCompanyLoading(true)
    const controller = new AbortController(); const ticket = ++sequence.current
    Promise.all([companyUsersPage(company, { q: userQuery, status: userStatus, roleCode: userRole, sort: userSort, cursor }, controller.signal), request<Owner[] | { items: Owner[] }>(`/organizations/${encodeURIComponent(company)}/permission-owners`, { signal: controller.signal })]).then(([people, currentOwners]) => { if (!controller.signal.aborted && ticket === sequence.current) { setUsers(people.items); setNextCursor(people.next_cursor ?? ''); setHasMore(people.has_more); setOwners(ownerItems(currentOwners)); setOwnerAuthorized(true) } }).catch(reason => { if (!controller.signal.aborted && ticket === sequence.current) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted && ticket === sequence.current) setCompanyLoading(false) })
    return () => controller.abort()
  }, [company, platformAdmin, ownerCompanies.join('|'), userQuery, userStatus, userRole, userSort, cursor])
  function changeCompany(next: string, updateUrl = true) {
    if (operationLocked || next === company || next && !companies.some(item => item.organization_id === next && (platformAdmin || ownerCompanies.includes(next)))) return
    sequence.current += 1; abort.current?.abort(); setCompanyLoading(Boolean(next)); setCompany(next); setUserQuery(updateUrl ? '' : targetUserId); setUserStatus(''); setUserRole(''); setUserSort('name'); setCursor(''); setPreviousCursors([]); setNextCursor(''); setHasMore(false); setSelected(null); setDetail(null); setDetailError(''); setOwnerReason(''); setOwnerRefreshFailed(false); setNotice(''); setError(''); setSurfaceEdited(false); setPermissionDenied(false); setOwnerDenied(false)
    if (updateUrl) {
      const url = new URL(window.location.href)
      if (next) url.searchParams.set('company_id', next); else url.searchParams.delete('company_id')
      url.searchParams.delete('people_user_id'); if (section === 'owners') url.searchParams.set('people_owner_view', '1'); else url.searchParams.delete('people_owner_view')
      window.history.replaceState(null, '', url)
    }
  }
  function changeSection(next: 'actions' | 'owners') {
    if (operationLocked) return
    setSection(next); const url = new URL(window.location.href)
    if (next === 'owners') url.searchParams.set('people_owner_view', '1'); else url.searchParams.delete('people_owner_view')
    window.history.replaceState(window.history.state, '', url)
  }
  useEffect(() => {
    if (loading) return
    const sync = () => { const next = new URL(window.location.href).searchParams.get('company_id') ?? ''; changeCompany(next, false) }
    sync(); window.addEventListener('popstate', sync)
    return () => window.removeEventListener('popstate', sync)
  }, [loading, company, companies, platformAdmin, ownerCompanies, operationLocked])
  function clearProtectedPeople() { setUsers([]); setOwners([]); setOwnerAuthorized(false); setReason(''); setOwnerReason('') }
  async function reauthorize() {
    const me = await request<{ user_id: string }>('/me')
    if (!actorId || me.user_id !== actorId) throw new FarmRequestError('ORIGINAL_ACTOR_REQUIRED', '请由原操作者重新登录后核对，不能换账号重放。', 403)
    const controller = new AbortController()
    const [people, currentOwners] = await Promise.all([companyUsersPage(company, { q: userQuery, status: userStatus, roleCode: userRole, sort: userSort, cursor }, controller.signal), request<Owner[] | { items: Owner[] }>(`/organizations/${encodeURIComponent(company)}/permission-owners`)])
    setUsers(people.items); setNextCursor(people.next_cursor ?? ''); setHasMore(people.has_more); setOwners(ownerItems(currentOwners)); setOwnerAuthorized(true)
  }
  async function refreshOwners(targetCompany = company) {
    const ticket = sequence.current
    try {
      const current = await request<Owner[] | { items: Owner[] }>(`/organizations/${encodeURIComponent(targetCompany)}/permission-owners`)
      if (ticket !== sequence.current) return
      setOwners(ownerItems(current)); setOwnerRefreshFailed(false); setOwnerAuthorized(true)
    } catch (failure) {
      if (ticket !== sequence.current) return
      setOwnerRefreshFailed(true); setOwnerAuthorized(false)
      if (statusOf(failure) === 403 || /FORBIDDEN/.test(codeOf(failure))) { setUsers([]); setOwners([]) }
      setError('任免已保存，名单暂未重新读取。' + (statusOf(failure) === 403 ? '当前账号已无读取权限。' : farmError(failure)))
    }
  }
  async function setOwner(user: User, owner: Owner | undefined) {
    if (ownerLock.current || ownerBusy || (!ownerAuthorized && !ownerUncertain)) return
    if (!ownerCommand.current) {
      if (!ownerReason.trim()) { setError('请填写任命或撤销原因。'); return }
      ownerCommand.current = { company, user, payload: { expected_version: owner?.version ?? 0, state: owner?.state === 'ACTIVE' ? 'REVOKED' : 'ACTIVE', reason: ownerReason.trim() }, id: crypto.randomUUID() }
    }
    const command = ownerCommand.current
    ownerLock.current = true; setOwnerBusy(true); setError(''); setNotice('')
    try {
      const result = await request<{ state: string; user_id: string; organization_id: string; version: number }>(`/organizations/${encodeURIComponent(command.company)}/permission-owners/${encodeURIComponent(command.user.user_id)}`, { method: 'PUT', body: JSON.stringify({ ...command.payload, client_command_id: command.id }) })
      if (!result || result.state !== command.payload.state || result.user_id !== command.user.user_id || result.organization_id !== command.company || result.version !== command.payload.expected_version + 1) throw new FarmRequestError('RESPONSE_INVALID', '任免回执未确认。')
    } catch (failure) {
      const unknown = ownerUncertain || unknownWrite(failure)
      if ([401, 403].includes(statusOf(failure)) || /FORBIDDEN/.test(codeOf(failure))) { clearProtectedPeople(); setSelected(null); setDetail(null); setOwnerDenied(true); if (ownerCommand.current) ownerCommand.current.user = { user_id: ownerCommand.current.user.user_id, display_name: '' } }
      setOwnerUncertain(unknown)
      if (!unknown) ownerCommand.current = null
      setError(unknown ? '任免结果尚未确认，已锁定原公司、人员、原因与操作编号，请核对原操作。' : /LAST.*OWNER|OWNER.*LAST/.test(codeOf(failure)) ? '请先任命接任者，再撤销公司最后一位最高负责人。' : farmError(failure))
      ownerLock.current = false; setOwnerBusy(false); return
    }
    ownerCommand.current = null; setOwnerUncertain(false)
    const revokedOwnAccess = command.user.user_id === actorId && command.payload.state === 'REVOKED' && !platformAdmin
    if (revokedOwnAccess) { setOwnerCompanies(current => current.filter(id => id !== command.company)); clearProtectedPeople() }
    setNotice('公司最高负责人关系已更新；人员功能权限与资源范围分别保留。')
    if (!revokedOwnAccess) await refreshOwners(command.company)
    ownerLock.current = false; setOwnerBusy(false)
  }
  async function select(user: User) {
    if (operationLocked) return
    abort.current?.abort(); const controller = new AbortController(); abort.current = controller
    const ticket = ++sequence.current; setSelected(user); setDetail(null); setError(''); setDetailError(''); setReason(''); setSurfaceEdited(false); setPermissionDenied(false)
    try { const result = await request<IamPermissions>(`/organizations/${encodeURIComponent(company)}/users/${encodeURIComponent(user.user_id)}/function-permissions`, { signal: controller.signal }); if (!result || result.user_id !== user.user_id || result.organization_id !== company || !Number.isSafeInteger(result.version) || result.version < 0 || !['BACKEND_AND_SCREEN', 'SCREEN_ONLY'].includes(result.surface_mode) || !samePermissionGrants(result.grants, result.grants) || !Array.isArray(result.effective_permissions) || result.effective_permissions.some(code => typeof code !== 'string')) throw new FarmRequestError('RESPONSE_INVALID', '权限详情不完整，请重新读取。'); if (ticket === sequence.current) { setDetail(result); setSurface(result.surface_mode) } }
    catch (failure) { if (ticket === sequence.current && !controller.signal.aborted) { setDetail(null); if (statusOf(failure) === 403 || /FORBIDDEN/.test(codeOf(failure))) { setSelected(null); setError('已无权读取该人员权限。'); setUsers([]); setOwners([]); setOwnerAuthorized(false) } else setDetailError(farmError(failure)) } }
  }
  const savedBackendEntry=detail?.effective_permissions.includes('surface.backend.access')??false
  const savedScreenEntry=detail?.effective_permissions.includes('surface.screen.access')??false
  const savedEntryMismatch=Boolean(detail&&(detail.surface_mode==='BACKEND_AND_SCREEN'? !savedBackendEntry||!savedScreenEntry : savedBackendEntry||!savedScreenEntry))
  const savedEntryDenied=Boolean(detail?.grants.some(item=>['surface.backend.access','surface.screen.access'].includes(item.permission_code)&&!item.allowed))
  const surfaceDisplayValue=!surfaceEdited&&(savedEntryMismatch||savedEntryDenied)?'':surface
  const unlistedOwners = owners.filter(owner => !users.some(user => user.user_id === owner.user_id))
  const resetUserPage = () => { setCursor(''); setPreviousCursors([]) }
  if (adminApi.mode !== 'api') return <p className="acc-muted">物联网功能权限需要在线管理模式。</p>
  const isOwner = (user: User) => owners.some(owner => owner.user_id === user.user_id && owner.state === 'ACTIVE')
  const personColumns: TableColumn<User>[] = [
    { key: 'name', title: '姓名', minWidth: 140, render: user => user.display_name },
    { key: 'login', title: '登录名', minWidth: 140, render: user => user.login_name },
    { key: 'identity', title: '本公司最高身份', width: 150, render: user => <Pill tone={isOwner(user) ? 'info' : 'neutral'} dot={false}>{isOwner(user) ? '公司最高负责人' : '普通业务成员'}</Pill> },
    { key: 'action', title: '操作', width: section === 'actions' ? 150 : 210, render: user => section === 'actions' ? <Button size="sm" disabled={operationLocked} onClick={() => { void select(user) }}>查看功能权限</Button> : <div className="acc-cell-actions"><span className="acc-muted">{isOwner(user) ? '现任最高负责人' : '普通成员'}</span><Button size="sm" disabled={!ownerAuthorized || ownerBusy || ownerUncertain || ownerRefreshFailed || !ownerReason.trim()} onClick={() => { void setOwner(user, owners.find(owner => owner.user_id === user.user_id)) }}>{isOwner(user) ? '撤销最高负责人' : '任命最高负责人'}</Button></div> },
  ]
  const ownerColumns: TableColumn<Owner>[] = [
    { key: 'name', title: '姓名或账号', minWidth: 200, render: owner => <>{typeof owner.display_name === 'string' && owner.display_name.trim() && <span>{owner.display_name} </span>}<Identifier value={owner.user_id} label="原任命账号编号" /></> },
    { key: 'state', title: '原任命状态', width: 140, render: owner => <Pill tone={owner.state === 'ACTIVE' ? 'info' : 'neutral'} dot={false}>{owner.state === 'ACTIVE' ? '保留最高任命' : '已撤销'}</Pill> },
    { key: 'version', title: '版本', width: 80, align: 'right', render: owner => owner.version },
    { key: 'action', title: '操作', width: 170, render: owner => owner.state === 'ACTIVE' ? <Button size="sm" disabled={operationLocked || !ownerReason.trim()} onClick={() => { void setOwner({ user_id: owner.user_id, display_name: owner.display_name ?? '' }, owner) }}>撤销原最高任命</Button> : <span className="acc-muted">仅查看历史</span> },
  ]
  return <section className="acc-stack">{loading && <p className="acc-muted" role="status">正在读取人员与权限目录…</p>}{error && <p role="alert" className="acc-error">{error}</p>}{notice && <p className="acc-notice" role="status">{notice}</p>}
    <Toolbar><Select label="权限所属公司" value={company} disabled={operationLocked} onChange={event => changeCompany(event.target.value)} options={[{ value: '', label: '请选择公司' }, ...companies.filter(item => platformAdmin || ownerCompanies.includes(item.organization_id)).map(item => ({ value: item.organization_id, label: item.name }))]} /></Toolbar>
    {company && <><p className="acc-muted">{platformAdmin ? '当前以平台最高管理员身份管理' : ownerCompanies.includes(company) ? '当前为本公司最高负责人' : '当前公司未取得最高管理身份'}</p>
      <Tabs label="本公司权限管理分区" idPrefix="iam-section" value={section} onChange={key => changeSection(key as 'actions' | 'owners')} items={[{ key: 'actions', label: '功能权限', disabled: operationLocked }, { key: 'owners', label: '公司最高负责人', disabled: operationLocked }]} />
      <div className="acc-stack acc-panel" {...tabPanelProps('iam-section', section)}>
      {section === 'owners' && <section className="acc-card"><p className="acc-muted">可指定多位负责人；撤销最后一位前，请先完成交接。</p><Textarea label="任命／撤销原因" aria-label="任命或撤销原因" value={ownerReason} disabled={ownerBusy || ownerUncertain} onChange={event => setOwnerReason(event.target.value)} />{ownerUncertain && !ownerDenied && <p className="acc-notice" role="status">{companies.find(item => item.organization_id === ownerCommand.current?.company)?.name} · {ownerCommand.current?.user.display_name}：保留原任免操作待核对。</p>}{ownerDenied && <p className="acc-error" role="alert">任免权限已失效，受限人员资料已清除。{ownerUncertain ? '原操作仍保留，请由原操作者恢复真实权限后核对。' : ''}</p>}{ownerUncertain && <div className="acc-actions"><Button variant="primary" disabled={ownerBusy} onClick={() => { if (ownerDenied) { setOwnerBusy(true); void reauthorize().then(() => { setOwnerDenied(false); setError('') }).catch(failure => setError(farmError(failure))).finally(() => setOwnerBusy(false)); return }; const command = ownerCommand.current; if (command) void setOwner(command.user, undefined) }}>{ownerBusy ? '正在核对…' : ownerDenied ? '重新核验任免权限' : '核对原任免操作'}</Button></div>}</section>}
      {section === 'owners' && ownerAuthorized && unlistedOwners.length > 0 && <section aria-label="当前页未列出的既有最高任命" className="acc-card"><h3 className="acc-card__title">当前页未列出的既有最高任命</h3><p className="acc-muted">仅展示本公司已返回的原绑定，不作为普通功能授权候选。</p><Table columns={ownerColumns} rows={unlistedOwners} rowKey="user_id" /></section>}
      <Toolbar label="人员筛选"><TextField label="搜索本公司人员" type="search" placeholder="姓名或登录名" value={userQuery} disabled={operationLocked} onChange={event => { setUserQuery(event.target.value); resetUserPage(); if (targetUserId && event.target.value !== targetUserId) { const url = new URL(window.location.href); url.searchParams.delete('people_user_id'); window.history.replaceState(window.history.state, '', url) } }} /><Select label="账号状态" aria-label="账号状态筛选" disabled={operationLocked} value={userStatus} onChange={event => { setUserStatus(event.target.value); resetUserPage() }} options={[{ value: '', label: '全部状态' }, { value: 'ACTIVE', label: '已启用' }, { value: 'PENDING', label: '待启用' }, { value: 'LOCKED', label: '已锁定' }, { value: 'DISABLED', label: '已停用' }]} /><Select label="后台角色" aria-label="后台角色筛选" disabled={operationLocked} value={userRole} onChange={event => { setUserRole(event.target.value); resetUserPage() }} options={[{ value: '', label: '全部角色' }, ...ROLE_OPTIONS]} /><Select label="排序" aria-label="公司人员排序" disabled={operationLocked} value={userSort} onChange={event => { setUserSort(event.target.value as FunctionUserQuery['sort']); resetUserPage() }} options={[{ value: 'name', label: '姓名顺序' }, { value: '-name', label: '姓名倒序' }, { value: '-created_at', label: '最近创建' }, { value: 'created_at', label: '最早创建' }]} /></Toolbar>
      {targetUserId && company && !companyLoading && ownerAuthorized && !users.some(user => user.user_id === targetUserId) && <p className="acc-notice" role="status">当前页未定位该后台账号，请核对公司或继续查询。</p>}{ownerRefreshFailed && <div className="acc-actions"><Button disabled={ownerBusy} onClick={() => { setError(''); void refreshOwners() }}>重新读取负责人名单</Button></div>}
      {companyLoading ? <p className="acc-muted" role="status">正在读取本公司人员…</p> : ownerAuthorized && <><Table columns={personColumns} rows={users} rowKey="user_id" rowTone={user => user.user_id === targetUserId ? 'info' : undefined} emptyText={userQuery ? '没有匹配的人员' : '本公司暂无可管理人员'} /><div className="acc-pagination"><Button disabled={!previousCursors.length || operationLocked} onClick={() => { setCursor(previousCursors.at(-1)!); setPreviousCursors(previousCursors.slice(0, -1)) }}>上一页</Button><span className="acc-muted">{`第 ${previousCursors.length + 1} 页，本页 ${users.length} 人`}</span><Button disabled={!hasMore || operationLocked} onClick={() => { setPreviousCursors([...previousCursors, cursor]); setCursor(nextCursor) }}>下一页</Button></div></>}
      </div></>}
    {selected && <Drawer open size="lg" title={`${selected.display_name} · 物联网功能权限`} closeLabel="关闭编辑" closeOnScrim={false} closeDisabled={operationLocked} onClose={() => { if (operationLocked) return; sequence.current += 1; abort.current?.abort(); setSelected(null); setDetail(null) }}>{detail ? detail.is_company_permission_owner || selected.roles?.includes('PLATFORM_SUPER_ADMIN') ? <p className="acc-owner-line"><strong>{selected.roles?.includes('PLATFORM_SUPER_ADMIN') ? '平台超级管理员' : '公司最高负责人'}</strong> · <span>{selected.roles?.includes('PLATFORM_SUPER_ADMIN') ? '全部公司权限，由原安全角色流程维护；普通功能覆盖不限制平台最高身份。' : '本公司全部权限'}</span></p> : <>{!permissionDenied && <><Select label="可进入的界面" fieldClassName="acc-dialog-field" value={surfaceDisplayValue} disabled={permissionMutationPending} onChange={event => { setSurface(event.target.value as typeof surface); setSurfaceEdited(true) }} options={[{ value: '', label: !savedBackendEntry&&!savedScreenEntry?'尚未开通，请选择':'现有入口有单项限制', disabled: true }, { value: 'BACKEND_AND_SCREEN', label: '管理后台与基地大屏' }, { value: 'SCREEN_ONLY', label: '只看基地大屏' }]} /><p className="acc-muted">已保存可用入口：{detail.effective_permissions.includes('surface.backend.access') ? '管理后台' : '无管理后台入口'}、{detail.effective_permissions.includes('surface.screen.access') ? '基地大屏' : '无基地大屏入口'}。{surface === 'SCREEN_ONLY' ? '本次设置限制为只读大屏。' : '后台与大屏仍受角色和单项授权限制。'}</p>{detail.grants.some(item => ['surface.backend.access', 'surface.screen.access'].includes(item.permission_code) && !item.allowed) && <p className="acc-muted">存在单项入口限制。选择新的界面范围后保存，将按所选范围更新入口；其他功能授权保留。</p>}<Textarea label="权限变更原因" aria-label="权限变更原因" fieldClassName="acc-dialog-field" required value={reason} disabled={permissionMutationPending} onChange={event => setReason(event.target.value)} /></>}<ActionPermissions key={company + ':' + selected.user_id + ':' + detail.version} onAccessDenied={unknown => { clearProtectedPeople(); if (!unknown) { setSelected(null); setDetail(null) } else { setPermissionDenied(true); setSelected({ user_id: selected.user_id, display_name: '原权限操作' }); setDetail({ ...detail, grants: [], effective_permissions: [] }) } }} onReauthorize={async () => { await request(`/organizations/${encodeURIComponent(company)}/users/${encodeURIComponent(selected.user_id)}/function-permissions`); await reauthorize(); setPermissionDenied(false) }} onPendingChange={setPermissionPending} onMutationPendingChange={setPermissionMutationPending} onDiscard={() => { setSurface(detail.surface_mode); setSurfaceEdited(false); setReason('') }} catalog={catalog} hiddenCodes={['surface.backend.access', 'surface.screen.access']} current={detail} canGrantPlatform={platformAdmin} mutationContext={JSON.stringify([company, selected.user_id, surface, reason, surfaceEdited])} disabledCodes={catalog.filter(item => item.code === 'iam:permissions:manage').map(item => item.code)} onSave={async (grants, commandId) => { if (!reason.trim()) throw new FarmRequestError('VALIDATION_FAILED', '请填写权限变更原因。'); const ticket = sequence.current; const savedGrants = !surfaceEdited ? grants : [...grants.filter(item => !['surface.backend.access', 'surface.screen.access'].includes(item.permission_code)), { permission_code: 'surface.backend.access', allowed: surface === 'BACKEND_AND_SCREEN' }, { permission_code: 'surface.screen.access', allowed: true }]; const result = await request<IamPermissions>(`/organizations/${encodeURIComponent(company)}/users/${encodeURIComponent(selected.user_id)}/function-permissions`, { method: 'PUT', body: JSON.stringify({ client_command_id: commandId, expected_version: detail.version, grants: savedGrants, surface_mode: surface, reason: reason.trim() }) }); if (!result || result.organization_id !== company || result.user_id !== selected.user_id || result.surface_mode !== surface || !Number.isSafeInteger(result.version) || result.version !== detail.version + 1 || !samePermissionGrants(result.grants, savedGrants) || !Array.isArray(result.effective_permissions) || result.effective_permissions.some(code => typeof code !== 'string')) throw new FarmRequestError('RESPONSE_INVALID', '权限保存回执未确认，请用原操作重试。'); if (ticket === sequence.current) { setDetail(result); setNotice('功能权限已保存。'); setSelected(null) } }} /></> : detailError ? <><p className="acc-error" role="alert">{detailError}</p><Button onClick={() => { void select(selected) }}>重新读取当前权限</Button></> : <p className="acc-muted" role="status">正在读取当前权限…</p>}</Drawer>}</section>
}
