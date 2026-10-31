import { useEffect, useRef, useState } from 'react'
import { getCollection, request } from './api/http'
import { adminApi } from './api'
import ActionPermissions, { samePermissionGrants, type ActionPermission, type PermissionState } from './ActionPermissions'
import { FarmRequestError, farmError } from './api/farm'
import type { FunctionAccess } from './functionPermissions'
import { AssetDialog } from './AssetWorkspace'
import { companyUsers, type FunctionUser as User } from './api/functionUsers'

type Company = { organization_id: string; name: string }
type Owner = { user_id: string; display_name: string; state: 'ACTIVE' | 'REVOKED'; version: number }
type IamPermissions = PermissionState & { user_id: string; organization_id: string; surface_mode: 'BACKEND_AND_SCREEN' | 'SCREEN_ONLY' }
const items = <T,>(value: T[] | { items: T[] }) => Array.isArray(value) ? value : value.items
export default function IamFunctionPermissions({ onPendingChange }: { onPendingChange?: (pending: boolean) => void } = {}) {
  const [ownerCompanies, setOwnerCompanies] = useState<string[]>([]), [platformAdmin, setPlatformAdmin] = useState(false), [catalog, setCatalog] = useState<ActionPermission[]>([]), [companies, setCompanies] = useState<Company[]>([]), [users, setUsers] = useState<User[]>([])
  const [userQuery, setUserQuery] = useState(''), [userPage, setUserPage] = useState(0), [section, setSection] = useState<'actions' | 'owners'>('actions'), [owners, setOwners] = useState<Owner[]>([]), [ownerReason, setOwnerReason] = useState(''), [ownerBusy, setOwnerBusy] = useState(false), [ownerAuthorized, setOwnerAuthorized] = useState(false)
  const ownerLock = useRef(false), ownerCommand = useRef({ body: '', id: crypto.randomUUID() })
  const [company, setCompany] = useState(''), [selected, setSelected] = useState<User | null>(null), [detail, setDetail] = useState<IamPermissions | null>(null), [surface, setSurface] = useState<'BACKEND_AND_SCREEN' | 'SCREEN_ONLY'>('BACKEND_AND_SCREEN'), [reason, setReason] = useState('')
  const [error, setError] = useState(''), [notice, setNotice] = useState(''), [loading, setLoading] = useState(true)
  const sequence = useRef(0), abort = useRef<AbortController | null>(null)
  const [permissionPending, setPermissionPending] = useState(false), [permissionMutationPending, setPermissionMutationPending] = useState(false)
  const pendingCallback = useRef(onPendingChange); pendingCallback.current = onPendingChange
  useEffect(() => { pendingCallback.current?.(permissionPending || ownerBusy) }, [permissionPending, ownerBusy])
  useEffect(() => () => { pendingCallback.current?.(false) }, [])
  useEffect(() => {
    const controller = new AbortController(); setLoading(true)
    Promise.all([request<ActionPermission[] | { items: ActionPermission[] }>('/function-permissions', { signal: controller.signal }), getCollection<Company>('/organizations'), request<{ roles: string[]; function_access?: FunctionAccess }>('/me', { signal: controller.signal })]).then(([permissions, organizations, me]) => { if (!controller.signal.aborted) { setPlatformAdmin(me.roles?.includes('PLATFORM_SUPER_ADMIN') ?? false); setOwnerCompanies(me.function_access?.organization_permissions?.filter(item => item.is_company_permission_owner).map(item => item.organization_id) ?? (me.function_access?.is_company_permission_owner && me.function_access.organization_id ? [me.function_access.organization_id] : [])); setCatalog(items(permissions)); setCompanies(organizations) } }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => { controller.abort(); abort.current?.abort(); sequence.current += 1 }
  }, [])
  useEffect(() => {
    setUsers([]); setOwners([]); setOwnerAuthorized(false); if (!company || !(platformAdmin || ownerCompanies.includes(company))) return
    const controller = new AbortController(); const ticket = ++sequence.current
    Promise.all([companyUsers(company, controller.signal), request<Owner[] | { items: Owner[] }>(`/organizations/${encodeURIComponent(company)}/permission-owners`, { signal: controller.signal })]).then(([people, currentOwners]) => { if (!controller.signal.aborted && ticket === sequence.current) { setUsers(people); setOwners(items(currentOwners)); setOwnerAuthorized(true) } }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) })
    return () => controller.abort()
  }, [company, platformAdmin, ownerCompanies.join('|')])
  async function setOwner(user: User, owner: Owner | undefined) {
    if (!ownerReason.trim()) { setError('请填写任命或撤销原因。'); return }
    if (ownerLock.current || ownerBusy || !ownerAuthorized) return
    ownerLock.current = true
    const state = owner?.state === 'ACTIVE' ? 'REVOKED' : 'ACTIVE'
    const payload = { expected_version: owner?.version ?? 0, state, reason: ownerReason.trim() }
    const body = JSON.stringify([company, user.user_id, payload])
    if (ownerCommand.current.body !== body) ownerCommand.current = { body, id: crypto.randomUUID() }
    setOwnerBusy(true); setError(''); const ticket = sequence.current
    try {
      await request(`/organizations/${encodeURIComponent(company)}/permission-owners/${encodeURIComponent(user.user_id)}`, { method: 'PUT', body: JSON.stringify({ ...payload, client_command_id: ownerCommand.current.id }) })
      const current = await request<Owner[] | { items: Owner[] }>(`/organizations/${encodeURIComponent(company)}/permission-owners`)
      if (ticket === sequence.current) { setOwners(items(current)); setNotice('公司最高负责人关系已更新；人员功能权限与资源范围分别保留。') }
    } catch (reason) { if (ticket === sequence.current) setError(reason && typeof reason === 'object' && 'reasonCode' in reason && /LAST.*OWNER|OWNER.*LAST/.test(String(reason.reasonCode)) ? '请先任命接任者，再撤销公司最后一位最高负责人。' : farmError(reason)) }
    finally { ownerLock.current = false; setOwnerBusy(false) }
  }
  async function select(user: User) {
    if (permissionPending) return
    abort.current?.abort(); const controller = new AbortController(); abort.current = controller
    const ticket = ++sequence.current; setSelected(user); setDetail(null); setError(''); setReason('')
    try { const result = await request<IamPermissions>(`/organizations/${encodeURIComponent(company)}/users/${encodeURIComponent(user.user_id)}/function-permissions`, { signal: controller.signal }); if (ticket === sequence.current) { setDetail(result); setSurface(result.surface_mode) } }
    catch (reason) { if (ticket === sequence.current && !controller.signal.aborted) setError(farmError(reason)) }
  }
  const filteredUsers = users.filter(user => `${user.display_name} ${user.login_name ?? ''}`.toLowerCase().includes(userQuery.toLowerCase()))
  const lastPage = Math.max(0, Math.ceil(filteredUsers.length / 20) - 1), currentPage = Math.min(userPage, lastPage)
  if (adminApi.mode !== 'api') return <p>物联网功能权限需要在线管理模式。</p>
  return <section className="farm-workspace"><p>公司最高权限负责人维护本公司人员；平台超级管理员可跨公司维护。原有设备高风险审批与公司、基地范围继续单独生效。</p>{loading && <p role="status">正在读取人员与权限目录…</p>}{error && <p role="alert" className="form-error">{error}</p>}{notice && <p role="status">{notice}</p>}<label>权限所属公司<select aria-label="权限所属公司" value={company} disabled={permissionPending} onChange={event => { if (permissionPending) return; sequence.current += 1; abort.current?.abort(); setCompany(event.target.value); setUserQuery(''); setUserPage(0); setSelected(null); setDetail(null); setError('') }}><option value="">请选择公司</option>{companies.filter(item => platformAdmin || ownerCompanies.includes(item.organization_id)).map(item => <option value={item.organization_id} key={item.organization_id}>{item.name}</option>)}</select></label>{company && <><p>{platformAdmin ? '当前以平台最高管理员身份管理' : ownerCompanies.includes(company) ? '当前为本公司最高负责人' : '当前公司未取得最高管理身份'}</p><nav className="farm-tabs" aria-label="本公司权限管理分区"><button className={section === 'actions' ? 'active' : ''} disabled={permissionPending} onClick={() => { if (!permissionPending) setSection('actions') }}>功能权限</button><button className={section === 'owners' ? 'active' : ''} disabled={permissionPending} onClick={() => { if (!permissionPending) setSection('owners') }}>公司最高负责人</button></nav>{section === 'owners' && <section><p>平台最高管理员与本公司现任最高负责人可以任命或更换负责人。同一公司可以有多位；请先任命接任者，再撤销最后一位。</p><label>任命／撤销原因<textarea aria-label="任命或撤销原因" value={ownerReason} onChange={event => setOwnerReason(event.target.value)} /></label></section>}<label>搜索本公司人员<input aria-label="搜索本公司人员" value={userQuery} onChange={event => { setUserQuery(event.target.value); setUserPage(0) }} /></label><div className="table-frame"><table><thead><tr><th>姓名</th><th>登录名</th><th>本公司最高身份</th><th>操作</th></tr></thead><tbody>{filteredUsers.slice(currentPage * 20, currentPage * 20 + 20).map(user => <tr key={user.user_id}><td>{user.display_name}</td><td>{user.login_name}</td><td>{owners.some(owner => owner.user_id === user.user_id && owner.state === 'ACTIVE') ? '公司最高负责人' : '普通业务成员'}</td><td>{section === 'actions' ? <button className="secondary" disabled={permissionPending} onClick={() => { void select(user) }}>查看功能权限</button> : <><span>{owners.some(owner => owner.user_id === user.user_id && owner.state === 'ACTIVE') ? '现任最高负责人' : '普通成员'}</span><button className="secondary" disabled={!ownerAuthorized || ownerBusy || !ownerReason.trim()} onClick={() => { void setOwner(user, owners.find(owner => owner.user_id === user.user_id)) }}>{owners.some(owner => owner.user_id === user.user_id && owner.state === 'ACTIVE') ? '撤销最高负责人' : '任命最高负责人'}</button></>}</td></tr>)}</tbody></table></div><div className="asset-pagination"><button className="secondary" disabled={currentPage === 0} onClick={() => setUserPage(currentPage - 1)}>上一页</button><span>第 {currentPage + 1}/{lastPage + 1} 页，本公司匹配 {filteredUsers.length} 人</span><button className="secondary" disabled={currentPage === lastPage} onClick={() => setUserPage(currentPage + 1)}>下一页</button></div></>}{selected && <AssetDialog title={`${selected.display_name} · 物联网功能权限`} closeDisabled={permissionPending} onClose={() => { if (permissionPending) return; sequence.current += 1; abort.current?.abort(); setSelected(null); setDetail(null) }}>{detail ? detail.is_company_permission_owner ? <div className="farm-inline"><strong>公司最高负责人</strong><span>本公司全部权限</span></div> : <><label>可进入的界面<select aria-label="可进入的界面" value={surface} disabled={permissionMutationPending} onChange={event => setSurface(event.target.value as typeof surface)}><option value="BACKEND_AND_SCREEN">管理后台与基地大屏</option><option value="SCREEN_ONLY">只看基地大屏</option></select></label><p>“只看基地大屏”会阻止进入管理后台，即使原角色包含后台功能。</p><label>权限变更原因<textarea aria-label="权限变更原因" required value={reason} disabled={permissionMutationPending} onChange={event => setReason(event.target.value)} /></label><ActionPermissions key={company + ':' + selected.user_id + ':' + detail.version} onPendingChange={setPermissionPending} onMutationPendingChange={setPermissionMutationPending} onDiscard={() => { setSurface(detail.surface_mode); setReason('') }} catalog={catalog} current={detail} canGrantPlatform={platformAdmin} mutationContext={JSON.stringify([company, selected.user_id, surface, reason])} disabledCodes={catalog.filter(item => item.code === 'iam:permissions:manage').map(item => item.code)} onSave={async (grants, commandId) => { if (!reason.trim()) throw new FarmRequestError('VALIDATION_FAILED', '请填写权限变更原因。'); const ticket = sequence.current; const result = await request<IamPermissions>(`/organizations/${encodeURIComponent(company)}/users/${encodeURIComponent(selected.user_id)}/function-permissions`, { method: 'PUT', body: JSON.stringify({ client_command_id: commandId, expected_version: detail.version, grants, surface_mode: surface, reason: reason.trim() }) }); if (!result || result.organization_id !== company || result.user_id !== selected.user_id || result.surface_mode !== surface || !Number.isSafeInteger(result.version) || result.version !== detail.version + 1 || !samePermissionGrants(result.grants, grants) || !Array.isArray(result.effective_permissions) || result.effective_permissions.some(code => typeof code !== 'string')) throw new FarmRequestError('RESPONSE_INVALID', '权限保存回执未确认，请用原操作重试。'); if (ticket === sequence.current) { setDetail(result); setNotice('功能权限已保存；实际可用资源仍以公司和基地范围为准。'); setSelected(null) } }} /></> : <p role="status">正在读取当前权限…</p>}</AssetDialog>}</section>
}
