import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { Button, Dialog, ErrorState, ListFrame, Loading, PageHeader, Pill, Table, Tabs, TextField, Truncate, optionsByName, useListView, type TableColumn } from '../design'
import PermissionAdjustDrawer, { type AdjustTarget } from '../roles/PermissionAdjustDrawer'
import { ROLE_LABELS, ROLE_ORDER, SELECTABLE_ROLES, useRoleCatalog, type RoleCode } from '../roles/roles.api'
import '../roles/roles.css'
import '../board.css'
import '../pondBoard/pondBoard.css'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import '../organizations/organizations.css'
import './peopleBoard.css'
import { possibleDuplicates, type Member } from './api'
import AddPersonDrawer, { type AddMode } from './AddPersonDrawer'
import ScreenAccounts from './ScreenAccounts'
import PersonDrawer, { isSuperAdmin, memberName, roleText, scopeText, wechatText } from './PersonDrawer'
import type { ScopeStation, ScopeUnit } from './ScopePicker'
import { NO_AUTHORITY, PEOPLE_CHANGED_EVENT, peopleApi, peopleError, memberPhone, showPhone, type MemberAuthority, type MemberItem, type PendingRequest } from './people.api'

const text = (value: unknown) => (typeof value === 'string' ? value : value == null ? '' : String(value))
const active = (row: Record<string, unknown>) => row.status !== 'INACTIVE' && row.status !== 'ARCHIVED'
const NOTICE_MS = 4000 // 操作提示停留时间
const NO_REQUESTS: PendingRequest[] = []
const JOIN_LIMIT = 200 // 接口一次最多给最近这么多个待批准

/** 这个人管得到的基地、塘（场长只本基地；全公司场长 = 全部基地）。 */
function scopeOptions(bootstrap: ReturnType<typeof useFarmCompany>['bootstrap'], authority: MemberAuthority) {
  const all: ScopeStation[] = (bootstrap?.stations ?? []).filter(active).map(s => ({ id: text(s.station_id), name: text(s.name) || '未命名基地' })).filter(s => s.id)
  const limited = authority.kind === 'STATION_MANAGER' && !authority.all_company
  const stations = limited ? all.filter(s => authority.station_ids.includes(s.id)) : all
  const allowed = new Set(stations.map(s => s.id))
  const units: ScopeUnit[] = (bootstrap?.units ?? []).filter(active).map(u => ({ id: text(u.unit_id), name: text(u.name) || '未命名的塘或地块', station_id: text(u.station_id) }))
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
function stationsOf(m: MemberItem, units: Map<string, ScopeUnit>): Set<string> | 'ALL' {
  if (isSuperAdmin(m) || m.scope?.mode === 'ALL_COMPANY' || (!m.scope && m.scope_mode === 'ALL_COMPANY')) return 'ALL'
  const result = new Set(m.scope?.station_ids ?? [])
  for (const id of m.scope?.unit_ids ?? []) { const station = units.get(id)?.station_id; if (station) result.add(station) }
  return result
}

/** 界面上的职责：旧的照片管理员算养殖员，公司负责人算超级管理员。 */
const roleOf = (m: MemberItem) => (isSuperAdmin(m) ? 'COMPANY_ADMIN' : m.role_code === 'PHOTO_MANAGER' ? 'FARMER' : m.role_code)

/** 要处理的在前：可能是同一个人的挨着排最前，然后是在用的，停用的最后；各段里先加入的在前。 */
function todoFirst(members: MemberItem[], duplicates: Map<string, Member[]>) {
  const index = new Map(members.map((m, at) => [m.membership_id, at]))
  const place = (m: MemberItem) => {
    const at = index.get(m.membership_id)!
    if (m.status !== 'ACTIVE') return [2, at]
    const same = (duplicates.get(m.membership_id) ?? []).filter(other => other.status === 'ACTIVE')
    return same.length ? [0, Math.min(at, ...same.map(other => index.get(other.membership_id)!))] : [1, at]
  }
  return members.filter(m => m.status !== 'LEFT').map(m => ({ m, at: place(m) })).sort((a, b) => a.at[0] - b.at[0] || a.at[1] - b.at[1]).map(({ m }) => m)
}

/** platformAdmin：平台超级管理员（进入公司后同公司超级管理员一样可做“个人调整”）。 */
export default function PeopleWorkspace({ local = false, platformAdmin = false }: { local?: boolean; platformAdmin?: boolean }) {
  const { client, org, bootstrap, error, reload } = useFarmCompany(local)
  // 平台超管才读平台职责定义；公司超管 / 场长直接读农事侧（平台接口只会 403、拖慢名单）
  const roleCatalog = useRoleCatalog(client, { platform: platformAdmin })
  // 读到的东西记着是哪家公司的：换公司那一刻就不再显示上一家的人
  const [held, setHeld] = useState<{ org: string; authority: MemberAuthority; members: MemberItem[] | null; requests: PendingRequest[] } | null>(null)
  const now = held?.org === org ? held : null
  const members = now?.members ?? null
  const requests = now?.requests ?? NO_REQUESTS
  const [loadError, setLoadError] = useState('')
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
  const [landing, setLanding] = useState('') // 刚加进来的人：名单读到后翻到所在页
  const justAdded = useRef('')
  const latest = useRef(0)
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

  /** 读到了返回 true；换了公司或又读了一次，迟到的结果作废。 */
  const load = useCallback(async () => {
    if (!org) return false
    const mine = ++latest.current, stale = () => mine !== latest.current
    setLoadError('')
    try {
      const authority = await peopleApi.authority(client, org).catch(() => fallback())
      if (stale()) return false
      setHeld(last => (last?.org === org ? { ...last, authority } : { org, authority, members: null, requests: [] }))
      const members = await peopleApi.members(client, org)
      if (stale()) return false
      setHeld(last => (last?.org === org ? { ...last, members } : last))
      const requests = authority.kind === 'NONE' ? [] : await peopleApi.joinRequests(client, org).catch(() => [])
      if (stale()) return false
      setHeld(last => (last?.org === org ? { ...last, requests } : last))
      return true
    } catch (failure) {
      if (!stale()) setLoadError(peopleError(failure, '人员名单没有读取成功。'))
      return false
    }
  }, [client, org, fallback])
  useEffect(() => { setHeld(null); void load(); return () => { latest.current += 1 } }, [load])
  useEffect(() => () => { window.clearTimeout(highlightTimer.current); window.clearTimeout(noticeTimer.current) }, [])
  useEffect(() => { showNotice('') }, [org, showNotice])

  const auth = now?.authority ?? NO_AUTHORITY
  const canManage = auth.kind !== 'NONE'
  const view = canManage ? tab : 'people' // 切到不能管人的公司时回到人员名单
  const roles = useMemo(() => assignable(auth), [auth])
  const { stations, units } = useMemo(() => scopeOptions(bootstrap, auth), [bootstrap, auth])
  const allStations = useMemo(() => optionsByName((bootstrap?.stations ?? []).filter(active).map(s => [text(s.station_id), text(s.name) || '未命名基地'])), [bootstrap])
  const allUnits = useMemo(() => scopeOptions(bootstrap, { ...auth, kind: 'SUPER_ADMIN' }).units, [bootstrap, auth])
  const duplicates = useMemo(() => possibleDuplicates(members ?? []), [members])

  const people = useMemo(() => members && todoFirst(members, duplicates), [members, duplicates])
  // 每个人能看哪些基地、哪些塘：几百口塘时只算一次
  const seen = useMemo(() => {
    const byId = new Map(allUnits.map(u => [u.id, u]))
    const everywhere = allUnits.map(u => u.name).join('\n')
    return new Map((people ?? []).map(m => {
      const at = stationsOf(m, byId)
      const whole = new Set(at === 'ALL' ? [] : m.scope?.station_ids), own = new Set(m.scope?.unit_ids)
      return [m.membership_id, {
        stations: at === 'ALL' ? allStations.map(s => s.value) : [...at],
        ponds: at === 'ALL' ? everywhere : allUnits.filter(u => whole.has(u.station_id) || own.has(u.id)).map(u => u.name).join('\n'),
      }]
    }))
  }, [people, allUnits, allStations])
  const rolesHere = ROLE_ORDER.filter(code => people?.some(m => roleOf(m) === code))
  const list = useListView(people, {
    id: 'people', scope: org, natural: '要处理的在前',
    // 手机号只搜名单上看得到的那几位
    text: m => [memberName(m), memberPhone(m), seen.get(m.membership_id)?.ponds],
    filters: {
      status: { all: '全部状态', kind: 'chips', of: m => m.status, options: [{ value: 'ACTIVE', label: '在用' }, { value: 'SUSPENDED', label: '已停用' }] },
      role: { all: '全部职责', of: roleOf, options: rolesHere.map(value => ({ value, label: ROLE_LABELS[value] })) },
      ...(allStations.length > 1 ? { station: { all: '全部基地', of: (m: MemberItem) => seen.get(m.membership_id)?.stations, options: allStations } } : {}),
    },
    sorts: {
      name: { label: '姓名', of: memberName },
      role: { label: '职责', of: m => ROLE_ORDER.findIndex(code => code === roleOf(m)) },
    },
  })
  const requestPhone = (r: PendingRequest) => (platformAdmin && showPhone(r.contact_phone)) || showPhone(r.phone_masked) || r.contact_phone || ''
  const pending = useListView(requests, {
    id: 'people.pending', scope: org, size: 10, text: r => [memberName(r), requestPhone(r), r.station_name, r.note],
    filters: new Set(requests.map(r => r.station_name)).size > 1 ? { station: { all: '全部基地', of: r => r.station_name } } : {},
  })
  // 待批准的总数以服务端为准；名单比它短时照实说
  const pendingTotal = requests.length >= JOIN_LIMIT ? Math.max(requests.length, auth.pending_count) : requests.length

  const flash = useCallback((id: string) => {
    setHighlight(id)
    window.clearTimeout(highlightTimer.current)
    highlightTimer.current = window.setTimeout(() => setHighlight(''), 4000)
  }, [])
  useEffect(() => {
    if (!landing) return
    if (!people?.some(m => m.membership_id === landing)) { setLanding(''); return }
    // 正在筛选、新加的人不在结果里：先清掉筛选
    if (!list.matched.some(m => m.membership_id === landing)) { list.clear(); return }
    list.reveal(m => m.membership_id === landing); flash(landing); setLanding('')
  })

  function changed(message: string, member?: MemberItem, added = false) {
    if (message) showNotice(message)
    window.dispatchEvent(new Event(PEOPLE_CHANGED_EVENT))
    const id = message ? member?.membership_id : undefined
    if (id && !added) flash(id)
    void load().then(done => { if (done && id && added) setLanding(id) })
  }
  // 添加人员的抽屉盖着名单，关上时再翻过去、亮一次，并滚到看得见的地方
  function closeAdding() {
    setAdding(null)
    if (justAdded.current) setLanding(justAdded.current)
  }
  useEffect(() => {
    if (adding || !highlight || highlight !== justAdded.current) return
    justAdded.current = ''
    document.querySelector('.people-table tr[data-tone="ok"]')?.scrollIntoView?.({ block: 'nearest' })
  }, [adding, highlight, list.page])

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
      {error && <ErrorState title="没有读取成功" message={error} onRetry={reload} compact />}
      {!org && !error && <Loading label="正在读取公司…" />}
      {notice && <p className="board-notice" role="status">{notice}</p>}
      {org && canManage && <Tabs className="people-tabs" label="人员页分类" value={view} onChange={next => setTab(next as 'people' | 'screens')} items={[{ key: 'people', label: '人员' }, { key: 'screens', label: '大屏幕' }]} />}
      {org && canManage && view === 'screens' && <ScreenAccounts key={org} client={client} org={org} limited={auth.kind === 'STATION_MANAGER'} stations={stations} onNotice={showNotice} />}

      {org && view === 'people' && requests.length > 0 && (
        <section className="board-panel people-pending" aria-label="待批准">
          <h2 className="board-section-title">待批准（<span className="people-count">{pendingTotal}</span>）</h2>
          {pendingTotal > requests.length && <p className="people-muted">先列出最近的 {requests.length} 个，处理后再列出其余的。</p>}
          <ListFrame list={pending} label="待批准" unit="人" search="姓名、手机号后四位、基地"><ul className="board-list">
            {pending.rows.map(r => (
              <li key={r.request_id} className="board-row" data-tone="warn">
                <div className="board-row__main">
                  <span className="board-row__title"><Truncate text={memberName(r)} /></span>
                  <p className="board-row__meta">
                    <span className="people-mono">{requestPhone(r) || '未留手机号'}</span>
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
          </ul></ListFrame>
        </section>
      )}

      {org && view === 'people' && (
        <section className="board-panel" aria-label="公司成员">
          <ListFrame list={{ ...list, failed: loadError || undefined, retry: () => void load() }} label="人员" unit="人" search="姓名、手机号后四位、塘名、地块名" empty={canManage ? '还没有人员。点“添加人员”把第一个人加进来。' : '还没有人员。'}>
            <Table className="people-table" label="人员名单" columns={columns} rows={list.rows} rowKey="membership_id" list={list}
              onRowClick={m => setPerson({ id: m.membership_id, edit: false })}
              rowTone={m => (m.membership_id === highlight ? 'ok' : undefined)} />
          </ListFrame>
        </section>
      )}

      {adding && org && (
        <AddPersonDrawer key={adding.kind === 'approve' ? adding.request.request_id : 'add'} mode={adding} onClose={closeAdding} client={client} org={org} authority={auth} allowedRoles={roles}
          catalog={roleCatalog.catalog} roles={roleCatalog.roles} stations={stations} units={units} onDone={(message, member) => { if (adding.kind === 'add') justAdded.current = member?.membership_id ?? ''; changed(message, member, true) }}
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
