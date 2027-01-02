import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { Button, Drawer, ErrorState, ListFrame, Loading, Pill, Table, compareValues, timeValue, useListView, type TableColumn } from '../design'
import { createCommandKeys } from '../insurers/model'
import { newKey } from './billing.api'
import {
  ORDER_STATUS_TEXT, SOURCE_TEXT, STATUS_TEXT, fenText, fetchObjects, fetchTenant, fetchTenants, membershipErrorText, unitNames,
  type Entitlement, type GrantKind, type GrantRecord, type ObjectsData, type Order, type TenantDetail, type TenantRow,
} from './membership.api'
import {
  CancelDialog, ConfirmDialog, GRANT_TEXT, GrantDialog, OpenDialog, RefundDialog, STATUS_TONE, dayOf, daysLeft, isLive, orderText, periodText, soon, tenantName,
  type GrantTarget, type Names, type Picked,
} from './TenantDialogs'

/* ———————— 详情抽屉 ———————— */

/** 接口每张表最多给最近这么多条，到顶时要说一声。 */
const CAP = 200
const CapNote = ({ rows }: { rows: readonly unknown[] }) => rows.length >= CAP ? <p className="billing-muted">{`只列最近 ${CAP} 条。`}</p> : null

type EntitlementState = 'ACTIVE' | 'LATER' | 'ENDED' | 'REVOKED'
const ENTITLEMENT_TEXT: Record<EntitlementState, string> = { ACTIVE: '有效', LATER: '未开始', ENDED: '已结束', REVOKED: '已撤销' }
const entitlementState = (item: Entitlement): EntitlementState => item.revoked_at ? 'REVOKED' : item.active ? 'ACTIVE' : Date.parse(item.starts_at) > Date.now() ? 'LATER' : 'ENDED'

function Entitlements({ tenantId, rows, names }: { tenantId: string; rows: Entitlement[]; names: Names }) {
  const nameOf = (item: Entitlement) => names.get(item.object_id) ?? item.object_id
  // 同一天到期的（一张订单里开的几口塘）按名称排
  const sorted = [...rows].sort((a, b) => Date.parse(b.ends_at) - Date.parse(a.ends_at) || compareValues(nameOf(a), nameOf(b), 'asc'))
  const list = useListView(sorted, {
    id: 'billing.entitlements', scope: tenantId, size: 10, natural: '到期晚的在前', text: item => [nameOf(item)],
    filters: { state: { all: '全部状态', of: entitlementState, options: (Object.keys(ENTITLEMENT_TEXT) as EntitlementState[]).map(value => ({ value, label: ENTITLEMENT_TEXT[value] })) } },
    sorts: { object: { label: '对象', of: nameOf }, period: { label: '到期', of: item => timeValue(item.ends_at), first: 'desc' } },
  })
  const columns: TableColumn<Entitlement>[] = [
    { key: 'object', title: '对象', minWidth: 110, truncate: true, render: nameOf },
    { key: 'source', title: '来源', width: 70, render: item => SOURCE_TEXT[item.source] ?? item.source },
    { key: 'period', title: '有效期', minWidth: 180, render: item => periodText(item.starts_at, item.ends_at) },
    { key: 'state', title: '状态', width: 90, render: item => { const state = entitlementState(item); return <Pill tone={state === 'ACTIVE' ? 'ok' : 'neutral'}>{ENTITLEMENT_TEXT[state]}</Pill> } },
  ]
  return <><ListFrame list={list} label="会员期" search="塘名、地块名" empty="还没有会员期。"><Table columns={columns} rows={list.rows} rowKey="entitlement_id" label="会员期" list={list} /></ListFrame><CapNote rows={rows} /></>
}

function Orders({ tenantId, rows, onAct }: { tenantId: string; rows: Order[]; onAct: (kind: 'confirm' | 'cancel' | 'refund', order: Order) => void }) {
  // 等着确认到账的在前，其余新的在前（接口的顺序）
  const list = useListView([...rows].sort((a, b) => Number(b.status === 'PENDING') - Number(a.status === 'PENDING')), {
    id: 'billing.orders', scope: tenantId, size: 10, natural: '待确认的在前', text: order => [order.order_no, orderText(order), ...order.items.map(item => item.display_name)],
    filters: { status: { all: '全部状态', of: order => order.status, text: value => ORDER_STATUS_TEXT[value as Order['status']] ?? value } },
    sorts: { paid: { label: '实收', of: order => order.paid_fen, first: 'desc' } },
  })
  const columns: TableColumn<Order>[] = [
    { key: 'no', title: '单号', minWidth: 130, truncate: true, render: order => order.order_no },
    { key: 'what', title: '内容', minWidth: 190, truncate: true, render: orderText },
    { key: 'paid', title: '实收', width: 110, align: 'right', render: order => order.paid_fen == null ? '—' : fenText(order.paid_fen) },
    { key: 'status', title: '状态', width: 120, render: order => <Pill tone={order.status === 'PENDING' ? 'warn' : order.status === 'ACTIVE' ? 'ok' : 'neutral'}>{ORDER_STATUS_TEXT[order.status] ?? order.status}</Pill> },
    { key: 'actions', title: '操作', width: 160, render: order => order.status === 'PENDING'
      ? <span className="billing-actions"><Button size="sm" variant="primary" onClick={() => onAct('confirm', order)}>确认到账</Button><Button size="sm" variant="text" onClick={() => onAct('cancel', order)}>取消</Button></span>
      : order.status === 'ACTIVE' || order.status === 'PARTIALLY_REFUNDED'
        ? <Button size="sm" aria-label={`记退款${order.order_no}`} onClick={() => onAct('refund', order)}>记退款</Button> : null },
  ]
  return <><ListFrame list={list} label="订单" unit="张" search="单号、塘名、地块名" empty="还没有订单。"><Table columns={columns} rows={list.rows} rowKey="order_id" label="订单" list={list} /></ListFrame><CapNote rows={rows} /></>
}

function Grants({ tenantId, rows }: { tenantId: string; rows: GrantRecord[] }) {
  const kindOf = (item: GrantRecord) => GRANT_TEXT[item.kind] ?? item.kind
  const list = useListView(rows, {
    id: 'billing.grants', scope: tenantId, size: 10, text: item => [item.campaign, item.reason],
    filters: { kind: { all: '全部内容', of: kindOf } },
    sorts: { at: { label: '时间', of: item => timeValue(item.created_at), first: 'desc' } }, sort: { key: 'at', dir: 'desc' },
  })
  const columns: TableColumn<GrantRecord>[] = [
    { key: 'campaign', title: '活动', minWidth: 110, truncate: true },
    { key: 'kind', title: '内容', width: 110, render: kindOf },
    { key: 'reason', title: '原因', minWidth: 140, truncate: true },
    { key: 'at', title: '时间', width: 110, render: item => dayOf(item.created_at) },
  ]
  return <><ListFrame list={list} label="赠送记录" search="活动、原因" empty="还没有赠送记录。"><Table columns={columns} rows={list.rows} rowKey="grant_id" label="赠送记录" list={list} /></ListFrame><CapNote rows={rows} /></>
}

type Acting =
  | { kind: 'confirm' | 'cancel' | 'refund'; order: Order }
  | { kind: 'grant'; target: GrantTarget }
  | { kind: 'open' }

function TenantDrawer({ row, name, onClose, onChanged }: { row: TenantRow; name: string; onClose: () => void; onChanged: () => void }) {
  const [state, setState] = useState<{ tenant: TenantDetail; objects: ObjectsData | null } | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [acting, setActing] = useState<Acting | null>(null)
  const keys = useRef(createCommandKeys(newKey))
  const reload = useCallback(() => setAttempt(value => value + 1), [])
  useEffect(() => {
    let alive = true
    setError('')
    Promise.all([fetchTenant(row.tenant_id), fetchObjects(row.tenant_id).catch(() => null)])
      .then(([tenant, objects]) => { if (alive) setState({ tenant, objects }) })
      .catch(reason => { if (alive) setError(membershipErrorText(reason)) })
    return () => { alive = false }
  }, [row.tenant_id, attempt])

  const done = () => { setActing(null); reload(); onChanged() }
  const common = { keys: keys.current, onClose: () => setActing(null), onDone: done, onUncertain: () => { reload(); onChanged() } }

  let body: ReactNode
  if (!state) body = error ? <ErrorState title="读取失败" message={error} onRetry={reload} retryLabel="重新读取" /> : <Loading label="正在读取…" />
  else {
    const { tenant, objects } = state
    const names = unitNames(objects?.items ?? [])
    for (const item of objects?.unmatched ?? []) names.set(item.object_id, item.display_name)
    for (const order of tenant.orders) for (const item of order.items) if (!names.has(item.object_id)) names.set(item.object_id, item.display_name)
    const verified: Picked[] = (objects?.items ?? []).filter(unit => unit.billing?.status === 'VERIFIED').map(unit => ({ id: unit.unit_id, name: unit.name, station: unit.station_name }))
    // 有还没结束的付费期（含已买、还没开始的下一期）→ 续费；否则开通
    const paidLive = tenant.entitlements.some(item => item.source === 'PAID' && !item.revoked_at && Date.parse(item.ends_at) > Date.now())
    const left = daysLeft(tenant)
    body = (
      <div className="billing-stack">
        <div className="billing-kvs">
          <div className="billing-kv"><span className="billing-kv__label">状态</span><b className="billing-kv__value">{STATUS_TEXT[tenant.status] ?? tenant.status}</b></div>
          <div className="billing-kv"><span className="billing-kv__label">到期</span><b className="billing-kv__value">{dayOf(tenant.expires_at, true) || '—'}{left != null && left <= 7 && isLive(tenant) ? `（还有 ${left} 天）` : ''}</b></div>
          <div className="billing-kv"><span className="billing-kv__label">本周已用</span><b className="billing-kv__value">{tenant.percent == null ? '—' : `${tenant.percent}%`}</b></div>
          <div className="billing-kv"><span className="billing-kv__label">已开通 / 已核定</span><b className="billing-kv__value">{`${tenant.entitled_objects} / ${tenant.verified_objects}`}</b></div>
        </div>
        {!objects && <p className="billing-warn">塘和地块读取失败，代办开通和送天数暂时不能用。</p>}
        <div className="billing-actions">
          <Button disabled={!objects || verified.length === 0} onClick={() => setActing({ kind: 'open' })}>{paidLive ? '代办续费' : '代办开通'}</Button>
          <Button onClick={() => setActing({ kind: 'grant', target: { title: `赠送 · ${name}`, scope: 'TENANT', tenantId: tenant.tenant_id, kinds: objects ? ['OBJECT_DAYS', 'WEEK_RATIO'] : ['WEEK_RATIO'], objects: verified } })}>赠送</Button>
          <Button onClick={() => setActing({ kind: 'grant', target: { title: `重置本周用量 · ${name}`, scope: 'TENANT', tenantId: tenant.tenant_id, kinds: ['RESET'] } })}>重置本周用量</Button>
        </div>
        <section className="billing-section" aria-label="会员期">
          <h3 className="billing-subtitle">会员期</h3>
          <Entitlements tenantId={tenant.tenant_id} rows={tenant.entitlements} names={names} />
        </section>
        <section className="billing-section" aria-label="订单">
          <h3 className="billing-subtitle">订单</h3>
          <Orders tenantId={tenant.tenant_id} rows={tenant.orders} onAct={(kind, order) => setActing({ kind, order })} />
          <p className="billing-muted">退款在线下办，这里记录退了多少，并可提前结束会员期或撤掉对象。</p>
        </section>
        <section className="billing-section" aria-label="赠送记录">
          <h3 className="billing-subtitle">赠送记录</h3>
          <Grants tenantId={tenant.tenant_id} rows={tenant.grants} />
        </section>
        {acting?.kind === 'confirm' && <ConfirmDialog order={acting.order} name={name} names={names} {...common} />}
        {acting?.kind === 'cancel' && <CancelDialog order={acting.order} names={names} {...common} />}
        {acting?.kind === 'refund' && <RefundDialog order={acting.order} names={names} {...common} />}
        {acting?.kind === 'grant' && <GrantDialog target={acting.target} {...common} />}
        {acting?.kind === 'open' && <OpenDialog tenant={tenant} name={name} names={names} objects={verified} renew={paidLive} {...common} />}
      </div>
    )
  }
  return <Drawer open onClose={onClose} title={`公司会员 · ${name}`} size="lg">{body}</Drawer>
}

/* ———————— 页面 ———————— */

/** 一家公司有哪些事要处理：筛选用，口径和顶上那条提示一样。 */
const TODO = [{ value: 'order', label: '待确认到账' }, { value: 'soon', label: '7 天内到期' }, { value: 'area', label: '有没核定的' }]
const todoOf = (row: TenantRow) => [row.pending_orders?.length ? 'order' : '', soon(row) ? 'soon' : '', (row.unverified_count ?? 0) > 0 ? 'area' : '']

type ListActing = { kind: 'confirm'; order: Order; name: string } | { kind: 'grant'; target: GrantTarget }

/** “公司会员”：提示条、公司表、确认到账、详情抽屉、对所有会员公司的批量操作。 */
export default function TenantsTab({ companyNames }: { companyNames: Names }) {
  const [state, setState] = useState<{ rows: TenantRow[] | null; error: string }>({ rows: null, error: '' })
  const [attempt, setAttempt] = useState(0)
  const [acting, setActing] = useState<ListActing | null>(null)
  const [detail, setDetail] = useState<TenantRow | null>(null)
  const keys = useRef(createCommandKeys(newKey))
  const reload = useCallback(() => setAttempt(value => value + 1), [])
  useEffect(() => {
    let alive = true
    setState(prior => ({ ...prior, error: '' }))
    fetchTenants()
      .then(rows => { if (alive) setState({ rows, error: '' }) })
      .catch(reason => { if (alive) setState(prior => ({ ...prior, error: membershipErrorText(reason) })) })
    return () => { alive = false }
  }, [attempt])

  const { rows, error } = state
  const name = (row: TenantRow) => tenantName(row, companyNames)
  // 要处理的在前：待确认到账 → 快到期（先到期的先看）→ 已到期 → 有没核定的 → 其余按名称
  const sorted = rows && [...rows].sort((a, b) => (b.pending_orders?.length ?? 0) - (a.pending_orders?.length ?? 0)
    || Number(soon(b)) - Number(soon(a)) || (soon(a) ? daysLeft(a)! - daysLeft(b)! : 0)
    || Number(b.status === 'EXPIRED') - Number(a.status === 'EXPIRED')
    || Number((b.unverified_count ?? 0) > 0) - Number((a.unverified_count ?? 0) > 0) || compareValues(name(a), name(b), 'asc'))
  const list = useListView(sorted, {
    id: 'billing.tenants', natural: '要处理的在前', text: row => [name(row), row.organization_name],
    filters: {
      status: { all: '全部状态', of: row => row.status, options: (Object.keys(STATUS_TEXT) as TenantRow['status'][]).map(value => ({ value, label: STATUS_TEXT[value] })) },
      todo: { all: '全部待办', of: todoOf, options: TODO },
    },
    sorts: { name: { label: '公司', of: name }, expires: { label: '到期', of: row => timeValue(row.expires_at) }, percent: { label: '本周已用', of: row => row.percent, first: 'desc' } },
  })
  if (!rows) return error ? <ErrorState title="公司会员读取失败" message={error} onRetry={reload} retryLabel="重新读取" /> : <Loading label="正在读取公司会员…" />

  const pending = rows.reduce((sum, row) => sum + (row.pending_orders?.length ?? 0), 0)
  const expiring = rows.filter(soon).length
  const unverified = rows.filter(row => (row.unverified_count ?? 0) > 0).length
  // 批量操作由收费服务对全部有效会员公司执行，和这里的搜索、筛选、翻页无关
  const live = rows.filter(isLive).map(name).sort((a, b) => compareValues(a, b, 'asc'))
  const tips = [pending && `${pending} 张申请待确认到账`, expiring && `${expiring} 家公司 7 天内到期`, unverified && `${unverified} 家有还没核定的塘或地块`].filter(Boolean)
  const batch = (title: string, kind: GrantKind) => setActing({ kind: 'grant', target: { title, scope: 'ALL_ACTIVE', kinds: [kind], affected: live } })
  const common = { keys: keys.current, onClose: () => setActing(null), onDone: () => { setActing(null); reload() }, onUncertain: reload }

  const columns: TableColumn<TenantRow>[] = [
    { key: 'name', title: '公司', minWidth: 140, truncate: true, render: name },
    { key: 'status', title: '状态', width: 100, render: row => <Pill tone={STATUS_TONE[row.status] ?? 'neutral'}>{STATUS_TEXT[row.status] ?? row.status}</Pill> },
    { key: 'expires', title: '到期', width: 210, render: row => {
      const day = dayOf(row.expires_at, true), left = daysLeft(row)
      if (!day) return <span className="billing-faint">—</span>
      return <span className="billing-actions"><span className={isLive(row) ? undefined : 'billing-faint'}>{day}</span>{soon(row) && <Pill tone="warn">{`还有 ${left} 天到期`}</Pill>}</span>
    } },
    { key: 'objects', title: '已开通 / 已核定', width: 130, align: 'right', render: row => `${row.entitled_objects ?? 0} / ${row.verified_objects ?? 0}` },
    { key: 'percent', title: '本周已用', width: 100, align: 'right', render: row => row.percent == null ? '—' : `${row.percent}%` },
    { key: 'todo', title: '待办', minWidth: 220, render: row => {
      const items = [...(row.pending_orders ?? []).map(order => `待确认到账：${orderText(order)}`), ...((row.unverified_count ?? 0) > 0 ? [`${row.unverified_count} 个塘或地块还没核定`] : [])]
      return items.length ? <span className="billing-model">{items.map(text => <span key={text}>{text}</span>)}</span> : <span className="billing-faint">—</span>
    } },
    { key: 'actions', title: '操作', width: 170, render: row => {
      const order = row.pending_orders?.[0]
      return (
        <span className="billing-actions">
          {order && <Button size="sm" variant="primary" onClick={() => setActing({ kind: 'confirm', order, name: name(row) })}>确认到账</Button>}
          <Button size="sm" variant="text" onClick={() => setDetail(row)}>详情</Button>
        </span>
      )
    } },
  ]

  return (
    <div className="billing-stack">
      {error && <p className="billing-error" role="alert">{error}</p>}
      {tips.length > 0 && <p className="billing-warn" role="status">{tips.join(' · ')}</p>}
      <ListFrame list={list} label="公司" unit="家" search="公司名" empty="还没有公司。">
        <Table columns={columns} rows={list.rows} rowKey="tenant_id" caption="公司会员" list={list} />
      </ListFrame>
      <div className="billing-actions">
        <span className="billing-muted">{list.active ? `批量操作针对全部 ${live.length} 家有效会员公司，不只是筛出来的，清空筛选后才能点：` : `对全部 ${live.length} 家有效会员公司（含其他页）：`}</span>
        <Button disabled={list.active} onClick={() => batch('批量重置本周用量', 'RESET')}>批量重置本周用量</Button>
        <Button disabled={list.active} onClick={() => batch('批量加本周额度', 'WEEK_RATIO')}>批量加本周额度</Button>
        <Button disabled={list.active} onClick={() => batch('批量顺延天数', 'EXTEND_DAYS')}>批量顺延天数</Button>
      </div>
      <p className="billing-muted">确认到账时可以改实收金额，改了必须填原因。重置、赠送、退款都要填原因；赠送和批量操作还要填活动名称。</p>
      {acting?.kind === 'confirm' && <ConfirmDialog order={acting.order} name={acting.name} {...common} />}
      {acting?.kind === 'grant' && <GrantDialog target={acting.target} {...common} />}
      {detail && <TenantDrawer row={detail} name={name(detail)} onClose={() => setDetail(null)} onChanged={reload} />}
    </div>
  )
}
