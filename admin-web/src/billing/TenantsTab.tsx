import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { Button, Drawer, ErrorState, Loading, Pill, Table, type TableColumn } from '../design'
import { createCommandKeys } from '../insurers/model'
import { newKey } from './billing.api'
import {
  ORDER_STATUS_TEXT, SOURCE_TEXT, STATUS_TEXT, fenText, fetchObjects, fetchTenant, fetchTenants, membershipErrorText,
  type Entitlement, type GrantKind, type GrantRecord, type ObjectsData, type Order, type TenantDetail, type TenantRow,
} from './membership.api'
import {
  CancelDialog, ConfirmDialog, GRANT_TEXT, GrantDialog, OpenDialog, RefundDialog, STATUS_TONE, dayOf, daysLeft, isLive, orderText, periodText, soon, tenantName,
  type GrantTarget, type Names, type Picked,
} from './TenantDialogs'

/* ———————— 详情抽屉 ———————— */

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
    const names = new Map<string, string>()
    for (const unit of objects?.items ?? []) names.set(unit.unit_id, unit.name)
    for (const item of objects?.unmatched ?? []) names.set(item.object_id, item.display_name)
    for (const order of tenant.orders) for (const item of order.items) if (!names.has(item.object_id)) names.set(item.object_id, item.display_name)
    const verified: Picked[] = (objects?.items ?? []).filter(unit => unit.billing?.status === 'VERIFIED').map(unit => ({ id: unit.unit_id, name: unit.name }))
    // 有还没结束的付费期（含已买、还没开始的下一期）→ 续费；否则开通
    const paidLive = tenant.entitlements.some(item => item.source === 'PAID' && !item.revoked_at && Date.parse(item.ends_at) > Date.now())
    const left = daysLeft(tenant)
    const entColumns: TableColumn<Entitlement>[] = [
      { key: 'object', title: '对象', minWidth: 110, truncate: true, render: item => names.get(item.object_id) ?? item.object_id },
      { key: 'source', title: '来源', width: 70, render: item => SOURCE_TEXT[item.source] ?? item.source },
      { key: 'period', title: '有效期', minWidth: 180, render: item => periodText(item.starts_at, item.ends_at) },
      { key: 'state', title: '状态', width: 90, render: item => item.revoked_at ? <Pill tone="neutral">已撤销</Pill> : item.active ? <Pill tone="ok">有效</Pill> : <Pill tone="neutral">{Date.parse(item.starts_at) > Date.now() ? '未开始' : '已结束'}</Pill> },
    ]
    const orderColumns: TableColumn<Order>[] = [
      { key: 'no', title: '单号', minWidth: 130, truncate: true, render: order => order.order_no },
      { key: 'what', title: '内容', minWidth: 200, truncate: true, render: orderText },
      { key: 'paid', title: '实收', width: 120, align: 'right', render: order => order.paid_fen == null ? '—' : fenText(order.paid_fen) },
      { key: 'status', title: '状态', width: 100, render: order => <Pill tone={order.status === 'PENDING' ? 'warn' : order.status === 'ACTIVE' ? 'ok' : 'neutral'}>{ORDER_STATUS_TEXT[order.status] ?? order.status}</Pill> },
      { key: 'actions', title: '操作', width: 170, render: order => order.status === 'PENDING'
        ? <span className="billing-actions"><Button size="sm" variant="primary" onClick={() => setActing({ kind: 'confirm', order })}>确认到账</Button><Button size="sm" variant="text" onClick={() => setActing({ kind: 'cancel', order })}>取消</Button></span>
        : order.status === 'ACTIVE' || order.status === 'PARTIALLY_REFUNDED'
          ? <Button size="sm" aria-label={`记退款${order.order_no}`} onClick={() => setActing({ kind: 'refund', order })}>记退款</Button> : null },
    ]
    const grantColumns: TableColumn<GrantRecord>[] = [
      { key: 'campaign', title: '活动', minWidth: 110, truncate: true },
      { key: 'kind', title: '内容', width: 110, render: item => GRANT_TEXT[item.kind] ?? item.kind },
      { key: 'reason', title: '原因', minWidth: 140, truncate: true },
      { key: 'at', title: '时间', width: 110, render: item => dayOf(item.created_at) },
    ]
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
          <Table columns={entColumns} rows={tenant.entitlements} rowKey="entitlement_id" label="会员期" emptyText="还没有会员期。" />
        </section>
        <section className="billing-section" aria-label="订单">
          <h3 className="billing-subtitle">订单</h3>
          <Table columns={orderColumns} rows={tenant.orders} rowKey="order_id" label="订单" emptyText="还没有订单。" />
          <p className="billing-muted">退款在线下办，这里记录退了多少，并可提前结束会员期或撤掉对象。</p>
        </section>
        <section className="billing-section" aria-label="赠送记录">
          <h3 className="billing-subtitle">赠送记录</h3>
          <Table columns={grantColumns} rows={tenant.grants} rowKey="grant_id" label="赠送记录" emptyText="还没有赠送记录。" />
        </section>
        {acting?.kind === 'confirm' && <ConfirmDialog order={acting.order} name={name} {...common} />}
        {acting?.kind === 'cancel' && <CancelDialog order={acting.order} {...common} />}
        {acting?.kind === 'refund' && <RefundDialog order={acting.order} {...common} />}
        {acting?.kind === 'grant' && <GrantDialog target={acting.target} {...common} />}
        {acting?.kind === 'open' && <OpenDialog tenant={tenant} name={name} objects={verified} renew={paidLive} {...common} />}
      </div>
    )
  }
  return <Drawer open onClose={onClose} title={`公司会员 · ${name}`} size="lg">{body}</Drawer>
}

/* ———————— 页面 ———————— */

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
  if (!rows) return error ? <ErrorState title="公司会员读取失败" message={error} onRetry={reload} retryLabel="重新读取" /> : <Loading label="正在读取公司会员…" />

  const name = (row: TenantRow) => tenantName(row, companyNames)
  const pending = rows.reduce((sum, row) => sum + (row.pending_orders?.length ?? 0), 0)
  const expiring = rows.filter(soon).length
  const unverified = rows.filter(row => (row.unverified_count ?? 0) > 0).length
  const live = rows.filter(isLive).length
  const tips = [pending && `${pending} 张申请待确认到账`, expiring && `${expiring} 家公司 7 天内到期`, unverified && `${unverified} 家有还没核定的塘或地块`].filter(Boolean)
  const sorted = [...rows].sort((a, b) => (b.pending_orders?.length ?? 0) - (a.pending_orders?.length ?? 0)
    || Number(soon(b)) - Number(soon(a)) || name(a).localeCompare(name(b), 'zh'))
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
      <Table columns={columns} rows={sorted} rowKey="tenant_id" caption="公司会员" emptyText="还没有公司。" />
      <div className="billing-actions">
        <span className="billing-muted">对所有会员公司：</span>
        <Button onClick={() => batch('批量重置本周用量', 'RESET')}>批量重置本周用量</Button>
        <Button onClick={() => batch('批量加本周额度', 'WEEK_RATIO')}>批量加本周额度</Button>
        <Button onClick={() => batch('批量顺延天数', 'EXTEND_DAYS')}>批量顺延天数</Button>
      </div>
      <p className="billing-muted">确认到账时可以改实收金额，改了必须填原因。重置、赠送、退款都要填原因；赠送和批量操作还要填活动名称。</p>
      {acting?.kind === 'confirm' && <ConfirmDialog order={acting.order} name={acting.name} {...common} />}
      {acting?.kind === 'grant' && <GrantDialog target={acting.target} {...common} />}
      {detail && <TenantDrawer row={detail} name={name(detail)} onClose={() => setDetail(null)} onChanged={reload} />}
    </div>
  )
}
