import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { Button, Dialog, EmptyState, ErrorState, Loading, PageHeader, Pill, Select, Table, Tabs, TextField, Toolbar, Truncate, type TableColumn } from '../design'
import PermissionAdjustDrawer, { type AdjustTarget } from '../roles/PermissionAdjustDrawer'
import { ROLE_LABELS, ROLE_ORDER, SELECTABLE_ROLES, useRoleCatalog, type RoleCode } from '../roles/roles.api'
import '../roles/roles.css'
import '../board.css'
import '../pondBoard/pondBoard.css'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import '../organizations/organizations.css'
import './peopleBoard.css'
import { possibleDuplicates } from './api'
import AddPersonDrawer, { type AddMode } from './AddPersonDrawer'
import ScreenAccounts from './ScreenAccounts'
import PersonDrawer, { isSuperAdmin, memberName, roleText, scopeText, wechatText } from './PersonDrawer'
import type { ScopeStation, ScopeUnit } from './ScopePicker'
import { NO_AUTHORITY, PEOPLE_CHANGED_EVENT, peopleApi, peopleError, memberPhone, showPhone, type MemberAuthority, type MemberItem, type PendingRequest } from './people.api'

const text = (value: unknown) => (typeof value === 'string' ? value : value == null ? '' : String(value))
const active = (row: Record<string, unknown>) => row.status !== 'INACTIVE' && row.status !== 'ARCHIVED'
const NOTICE_MS = 4000 // 操作提示停留时间

/** 这个人管得到的基地、塘（场长只本基地；全公司场长 = 全部基地）。 */
function scopeOptions(bootstrap: ReturnType<typeof useFarmCompany>['bootstrap'], authority: MemberAuthority) {
  const all: ScopeStation[] = (bootstrap?.stations ?? []).filter(active).map(s => ({ id: text(s.station_id), name: text(s.name) || '未命名基地' })).filter(s => s.id)
  const limited = authority.kind === 'STATION_MANAGER' && !authority.all_company
  const stations = limited ? all.filter(s => authority.station_ids.includes(s.id)) : all
  const allowed = new Set(stations.map(s => s.id))
  const units: ScopeUnit[] = (bootstrap?.units ?? []).filter(active).map(u => ({ id: text(u.unit_id), name: text(u.name) || '未命名的塘', station_id: text(u.station_id) }))
    .filter(u => u.id && (authority.kind !== 'STATION_MANAGER' || allowed.has(u.station_id)))
  return { stations, units }
}

/** 能给别人选的职责：不含公司超级管理员（只在“公司设置”里添加）；场长没有“场长”。 */
function assignable(authority: MemberAuthority): RoleCode[] {
  const fromServer = authority.assignable_roles.filter(code => code !== 'COMPANY_ADMIN')
  if (fromServer.length) return fromServer
  if (authority.kind === 'SUPER_ADMIN') return [...SELECTABLE_ROLES]
  if (authority.kind === 'STATION_MANAGER') return SELECTABLE_ROLES.filter(code => code !== 'MANAGER')
  return []
}

/** 一个人落在哪些基地（筛选“基地”用）；'ALL' = 全公司。 */
function stationsOf(m: MemberItem, units: ScopeUnit[]): Set<string> | 'ALL' {
  if (isSuperAdmin(m) || m.scope?.mode === 'ALL_COMPANY' || (!m.scope && m.scope_mode === 'ALL_COMPANY')) return 'ALL'
  const result = new Set(m.scope?.station_ids ?? [])
  for (const id of m.scope?.unit_ids ?? []) { const station = units.find(u => u.id === id)?.station_id; if (station) result.add(station) }
  return result
}

/** platformAdmin：平台超级管理员（进入公司后同公司超级管理员一样可做“个人调整”）。 */
export default function PeopleWorkspace({ local = false, platformAdmin = false }: { local?: boolean; platformAdmin?: boolean }) {
  const { client, companies, org, bootstrap, error, choose } = useFarmCompany(local)
  // 平台超管才读平台职责定义；公司超管 / 场长直接读农事侧（平台接口只会 403、拖慢名单）
  const roleCatalog = useRoleCatalog(client, { platform: platformAdmin })
  const [authority, setAuthority] = useState<MemberAuthority | null>(null)
  const [members, setMembers] = useState<MemberItem[] | null>(null)
  const [requests, setRequests] = useState<PendingRequest[]>([])
  const [loadError, setLoadError] = useState('')
  const [query, setQuery] = useState('')
  const [roleFilter, setRoleFilter] = useState('')
  const [stationFilter, setStationFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [adding, setAdding] = useState<AddMode | null>(null)
  const [tab, setTab] = useState<'people' | 'screens'>('people')
  const [person, setPerson] = useState<{ id: string; edit: boolean } | null>(null)
  const [adjusting, setAdjusting] = useState<AdjustTarget | null>(null)
  const [rejecting, setRejecting] = useState<PendingRequest | null>(null)
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [rejectError, setRejectError] = useState('')
  const [notice, setNotice] = useState('')
  const [highlight, setHighlight] = useState('')
  const highlightTimer = useRef(0)
  const noticeTimer = useRef(0)
  // 操作提示只说“刚才做了什么”：显示几秒后自动消失；换公司时立刻清掉，免得挂在别家公司的名单上。
  const showNotice = useCallback((message: string) => {
    window.clearTimeout(noticeTimer.current)
    setNotice(message)
    if (message) noticeTimer.current = window.setTimeout(() => setNotice(''), NOTICE_MS)
  }, [])

  // 接口还没有“我能管谁”时（旧服务）：平台超管 / 公司超级管理员按超管处理，其他人只看名单
  const fallback = useCallback((): MemberAuthority => (platformAdmin || bootstrap?.member.is_company_permission_owner || bootstrap?.member.role_code === 'COMPANY_ADMIN'
    ? { ...NO_AUTHORITY, kind: 'SUPER_ADMIN', all_company: true, can_adjust: true, assignable_roles: [...ROLE_ORDER] } : NO_AUTHORITY), [platformAdmin, bootstrap])

  const load = useCallback(async () => {
    if (!org) return
    setLoadError('')
    try {
      const auth = await peopleApi.authority(client, org).catch(() => fallback())
      setAuthority(auth)
      setMembers(await peopleApi.members(client, org))
      setRequests(auth.kind === 'NONE' ? [] : (await peopleApi.joinRequests(client, org).catch(() => ({ items: [] as PendingRequest[] }))).items)
    } catch (failure) {
      setLoadError(peopleError(failure, '人员名单没有读取成功。'))
    }
  }, [client, org, fallback])
  useEffect(() => { setMembers(null); setAuthority(null); void load() }, [load])
  useEffect(() => () => { window.clearTimeout(highlightTimer.current); window.clearTimeout(noticeTimer.current) }, [])
  useEffect(() => { showNotice('') }, [org, showNotice])

  const auth = authority ?? NO_AUTHORITY
  const canManage = auth.kind !== 'NONE'
  const view = canManage ? tab : 'people' // 切到不能管人的公司时回到人员名单
  const roles = useMemo(() => assignable(auth), [auth])
  const { stations, units } = useMemo(() => scopeOptions(bootstrap, auth), [bootstrap, auth])
  const allStations = useMemo(() => (bootstrap?.stations ?? []).filter(active).map(s => ({ value: text(s.station_id), label: text(s.name) || '未命名基地' })), [bootstrap])
  const allUnits = useMemo(() => scopeOptions(bootstrap, { ...auth, kind: 'SUPER_ADMIN' }).units, [bootstrap, auth])
  const duplicates = useMemo(() => possibleDuplicates(members ?? []), [members])

  const q = query.trim()
  const digits = q.replace(/\D/g, '')
  const shown = (members ?? []).filter(m => {
    if (m.status === 'LEFT') return false
    if (statusFilter && m.status !== statusFilter) return false
    if (roleFilter && (roleFilter === 'COMPANY_ADMIN' ? !isSuperAdmin(m) : isSuperAdmin(m) || (m.role_code === 'PHOTO_MANAGER' ? 'FARMER' : m.role_code) !== roleFilter)) return false
    if (stationFilter) { const at = stationsOf(m, allUnits); if (at !== 'ALL' && !at.has(stationFilter)) return false }
    if (!q) return true
    const phone = (m.phone ?? '') + ' ' + (m.phone_masked ?? '') + ' ' + (m.contact_phone ?? '')
    return memberName(m).includes(q) || (digits.length >= 3 && phone.replace(/\D/g, '').includes(digits))
  })

  function changed(message: string, member?: MemberItem) {
    if (message) showNotice(message)
    if (member?.membership_id && message) {
      setHighlight(member.membership_id)
      window.clearTimeout(highlightTimer.current)
      highlightTimer.current = window.setTimeout(() => setHighlight(''), 4000)
    }
    window.dispatchEvent(new Event(PEOPLE_CHANGED_EVENT))
    void load()
  }

  async function reject(event: FormEvent) {
    event.preventDefault()
    if (!rejecting || busy) return
    if (!reason.trim()) { setRejectError('请写一句不通过的原因（会记入申请处理记录）'); return }
    setBusy(true); setRejectError('')
    try {
      await peopleApi.reject(client, org, rejecting, reason.trim())
      changed(`已处理：${memberName(rejecting)} 暂不通过`)
      setRejecting(null)
    } catch (failure) {
      setRejectError(peopleError(failure))
    } finally {
      setBusy(false)
    }
  }

  const columns: TableColumn<MemberItem>[] = [
    { key: 'name', title: '姓名', minWidth: 150, render: m => <span className="people-name">
      <Truncate text={memberName(m) + (m.is_self ? '（我）' : '')} />
      {duplicates.has(m.membership_id) && <span className="people-same">可能和 {duplicates.get(m.membership_id)!.map(memberName).join('、')} 是同一个人</span>}
    </span> },
    { key: 'phone', title: '手机号', width: 136, render: m => <span className="people-mono">{memberPhone(m) || '—'}</span> },
    { key: 'role', title: '职责', minWidth: 150, truncate: true, render: m => roleText(m) },
    { key: 'scope', title: '范围', minWidth: 150, truncate: true, render: m => scopeText(m) },
    { key: 'wechat', title: '微信', width: 104, render: m => m.wechat_bound ? <Pill tone="ok">已绑定</Pill> : <Pill tone="neutral" dot={false} className="pill-outline">{wechatText(m)}</Pill> },
    { key: 'status', title: '状态', width: 96, render: m => m.status === 'ACTIVE' ? <Pill tone="ok">在用</Pill> : <Pill tone="neutral">已停用</Pill> },
    // 点整行也能打开；这里给一个看得见的入口
    { key: 'open', title: '操作', width: 88, render: m => <Button size="sm" aria-label={`查看 ${memberName(m)}`} onClick={event => { event.stopPropagation(); setPerson({ id: m.membership_id, edit: false }) }}>{m.can_manage && !m.is_self ? '修改' : '查看'}</Button> },
  ]
  const open = person && members?.find(m => m.membership_id === person.id)

  return (
    <section className="board people-board">
      <PageHeader title="人员" actions={org && canManage && view === 'people' ? <Button variant="primary" onClick={() => setAdding({ kind: 'add' })}>添加人员</Button> : undefined} />
      {companies && companies.length > 1 && (
        <Toolbar label="公司">
          <Select label="公司" value={org} placeholder="请选择公司" onChange={e => void choose(e.target.value)} options={companies.map(c => ({ value: c.organization_id, label: c.name }))} />
        </Toolbar>
      )}
      {error && <ErrorState title="没有读取成功" message={error} compact />}
      {companies && companies.length > 1 && !org && !error && <EmptyState title="请先选择公司" compact />}
      {notice && <p className="board-notice" role="status">{notice}</p>}
      {org && canManage && <Tabs className="people-tabs" label="人员页分类" value={view} onChange={next => setTab(next as 'people' | 'screens')} items={[{ key: 'people', label: '人员' }, { key: 'screens', label: '大屏幕' }]} />}
      {org && canManage && view === 'screens' && <ScreenAccounts key={org} client={client} org={org} limited={auth.kind === 'STATION_MANAGER'} stations={stations} onNotice={showNotice} />}

      {org && view === 'people' && requests.length > 0 && (
        <section className="board-panel people-pending" aria-label="待批准">
          <h2 className="board-section-title">待批准（<span className="people-count">{requests.length}</span>）</h2>
          <ul className="board-list">
            {requests.map(r => (
              <li key={r.request_id} className="board-row" data-tone="warn">
                <div className="board-row__main">
                  <span className="board-row__title"><Truncate text={memberName(r)} /></span>
                  <p className="board-row__meta">
                    <span className="people-mono">{(platformAdmin && showPhone(r.contact_phone)) || showPhone(r.phone_masked) || r.contact_phone || '未留手机号'}</span>
                    {' · '}{r.station_name ? `申请加入${r.station_name}` : '申请加入本公司'}{r.note ? ` · “${r.note}”` : ''}
                  </p>
                </div>
                <span />
                <div className="board-row__actions">
                  <Button size="sm" variant="primary" onClick={() => setAdding({ kind: 'approve', request: r })}>通过</Button>
                  <Button size="sm" onClick={() => { setReason(''); setRejectError(''); setRejecting(r) }}>不通过</Button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {org && view === 'people' && (
        <section className="board-panel" aria-label="公司成员">
          <Toolbar label="筛选">
            <TextField label="搜索" type="search" value={query} onChange={e => setQuery(e.target.value)} placeholder="姓名或手机号" />
            <Select label="职责" value={roleFilter} placeholder="全部职责" onChange={e => setRoleFilter(e.target.value)} options={ROLE_ORDER.map(code => ({ value: code, label: ROLE_LABELS[code] }))} />
            {allStations.length > 1 && <Select label="基地" value={stationFilter} placeholder="全部基地" onChange={e => setStationFilter(e.target.value)} options={allStations} />}
            <Select label="状态" value={statusFilter} placeholder="全部状态" onChange={e => setStatusFilter(e.target.value)} options={[{ value: 'ACTIVE', label: '在用' }, { value: 'SUSPENDED', label: '已停用' }]} />
          </Toolbar>
          {loadError ? <ErrorState title="人员名单没有读到" message={loadError} onRetry={() => void load()} />
            : !members ? <Loading label="正在读取人员…" />
              : <Table className="people-table" label="人员名单" columns={columns} rows={shown} rowKey="membership_id"
                onRowClick={m => setPerson({ id: m.membership_id, edit: false })}
                rowTone={m => (m.membership_id === highlight ? 'ok' : undefined)}
                emptyText={members.filter(m => m.status !== 'LEFT').length === 0 ? (canManage ? '还没有人员。点“添加人员”把第一个人加进来。' : '还没有人员。') : q ? `没有找到“${q}”` : '没有符合条件的人'} />}
        </section>
      )}

      {adding && org && (
        <AddPersonDrawer key={adding.kind === 'approve' ? adding.request.request_id : 'add'} mode={adding} onClose={() => setAdding(null)} client={client} org={org} authority={auth} allowedRoles={roles}
          catalog={roleCatalog.catalog} roles={roleCatalog.roles} stations={stations} units={units} onDone={changed}
          onEditExisting={member => { setAdding(null); setPerson({ id: member.membership_id, edit: true }) }} />
      )}
      {open && (
        <PersonDrawer key={open.membership_id + String(person?.edit)} member={open} startEditing={person?.edit} onClose={() => setPerson(null)} client={client} org={org} authority={auth}
          allowedRoles={roles} catalog={roleCatalog.catalog} roles={roleCatalog.roles} stations={stations} units={units} onChanged={changed}
          onAdjust={m => setAdjusting({ membership_id: m.membership_id, name: memberName(m), role_code: m.role_code, scope: scopeText(m) })} />
      )}
      <PermissionAdjustDrawer open={Boolean(adjusting)} member={adjusting} client={client} org={org} onClose={() => setAdjusting(null)} onSaved={message => changed(message)} />

      <Dialog open={Boolean(rejecting)} onClose={() => { if (!busy) setRejecting(null) }} title={rejecting ? `不通过 · ${memberName(rejecting)}` : '不通过'} closeOnScrim={!busy}
        footer={<>
          <Button onClick={() => setRejecting(null)} disabled={busy}>取消</Button>
          <Button variant="primary" type="submit" form="people-reject-form" loading={busy}>不通过</Button>
        </>}>
        <form id="people-reject-form" className="board-form" onSubmit={reject} noValidate>
          <TextField label="不通过的原因" value={reason} maxLength={2000} onChange={e => setReason(e.target.value)} placeholder="例如：不是本公司员工" />
          {rejectError && <p className="board-error" role="alert">{rejectError}</p>}
        </form>
      </Dialog>
    </section>
  )
}
