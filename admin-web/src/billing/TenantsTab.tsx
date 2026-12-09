import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { Button, Checkbox, Dialog, Drawer, ErrorState, Loading, NumberField, Pill, Segmented, Table, TextField, Textarea, useToast, type TableColumn, type Tone } from '../design'
import { createCommandKeys } from '../insurers/model'
import { billingErrorUncertain, newKey, shanghaiDay, shiftDay } from './billing.api'
import {
  CYCLE_TEXT, ORDER_KIND_TEXT, ORDER_STATUS_TEXT, SOURCE_TEXT, STATUS_TEXT, cancelOrder, confirmOrder, createOrder, fenText, fenToYuanInput,
  fetchObjects, fetchTenant, fetchTenants, grant, membershipErrorText, quote, refundOrder, yuanToFen,
  type Cycle, type Entitlement, type GrantKind, type GrantPayload, type GrantRecord, type MemberStatus, type ObjectsData, type Order,
  type Quote, type QuotePayload, type TenantDetail, type TenantRow,
} from './membership.api'

type CommandKeys = ReturnType<typeof createCommandKeys>
type Names = ReadonlyMap<string, string>
interface Picked { id: string; name: string }

const REASON_RE = /^[^\p{Cc}]{1,200}$/u
const CAMPAIGN_RE = /^[^\p{Cc}]{1,64}$/u
const DAYS_RE = /^\d{1,4}$/
const PERCENT_RE = /^\d{1,4}(\.\d{1,2})?$/
/** 此刻有有效权益的状态（“对所有会员公司”的批量操作就作用在这些公司上）。 */
const LIVE: MemberStatus[] = ['TRIAL', 'GIFT', 'ACTIVE', 'EXPIRING']
const STATUS_TONE: Record<MemberStatus, Tone> = { NONE: 'neutral', TRIAL: 'info', GIFT: 'info', ACTIVE: 'ok', EXPIRING: 'warn', EXPIRED: 'crit' }
const GRANT_TEXT: Record<GrantKind, string> = { OBJECT_DAYS: '送天数', WEEK_POINTS: '加本周额度', WEEK_RATIO: '加本周额度', EXTEND_DAYS: '顺延天数', RESET: '重置本周用量' }

/* ———————— 小工具 ———————— */

const tenantName = (row: TenantRow, names: Names) => names.get(row.tenant_id) || row.organization_name || row.tenant_id
const valid = (at: string | null | undefined) => !!at && Number.isFinite(Date.parse(at))
/** 时刻 → 北京日期；end=true 时按“到这一刻之前的最后一天”算（到期时刻是到期日的第二天 0 点）。 */
const dayOf = (at: string | null | undefined, end = false) => valid(at) ? shanghaiDay(new Date(Date.parse(at!) - (end ? 1 : 0))) : ''
function daysLeft(row: TenantRow): number | null {
  if (typeof row.days_left === 'number') return row.days_left
  return valid(row.expires_at) ? Math.ceil((Date.parse(row.expires_at!) - Date.now()) / 86_400_000) : null
}
const isLive = (row: TenantRow) => LIVE.includes(row.status)
const soon = (row: TenantRow) => { const left = daysLeft(row); return isLive(row) && left != null && left <= 7 }
/** 订单一句话：开通 · 年付 · 3 个对象 · 2,745.00 元（首单优惠） */
const orderText = (order: Order) => [ORDER_KIND_TEXT[order.kind] ?? order.kind, order.cycle ? CYCLE_TEXT[order.cycle] : '', order.items.length ? `${order.items.length} 个对象` : '',
  `${fenText(order.payable_fen)}${order.promotion_name ? `（${order.promotion_name}）` : ''}`].filter(Boolean).join(' · ')
const periodText = (from: string | null, until: string | null) => from || until ? `${dayOf(from) || '—'} 至 ${dayOf(until, true) || '—'}` : '—'

/** 写入的共用流程：同一内容沿用同一个 Idempotency-Key；结果不确定时保留它，下次重试还用它。 */
async function submit<T>(keys: CommandKeys, slot: string, body: unknown, send: (key: string) => Promise<T>, onUncertain: () => void): Promise<{ value: T } | { error: string }> {
  const key = keys.keyFor(slot, body)
  try {
    const value = await send(key)
    keys.settle(slot)
    return { value }
  } catch (reason) {
    if (billingErrorUncertain(reason)) onUncertain()
    else keys.settle(slot)
    return { error: membershipErrorText(reason) }
  }
}

function ActionDialog({ title, busy, error, onClose, onSave, saveLabel, disabled, size, children }: { title: string; busy: boolean; error: string; onClose: () => void; onSave: () => void; saveLabel: string; disabled?: boolean; size?: 'sm' | 'md'; children: ReactNode }) {
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} title={title} size={size}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" loading={busy} disabled={disabled} onClick={onSave}>{saveLabel}</Button></>}>
      <form className="billing-form" onSubmit={event => { event.preventDefault(); if (!disabled) onSave() }}>{children}</form>
      {error && <p className="billing-error" role="alert">{error}</p>}
    </Dialog>
  )
}

function ObjectChecks({ label, objects, picked, onChange }: { label: string; objects: Picked[]; picked: string[]; onChange: (ids: string[]) => void }) {
  return (
    <fieldset className="billing-tiers">
      <legend>{label}</legend>
      {objects.length === 0 ? <p className="billing-muted">没有已核定的塘或地块，先到“面积核定”核定。</p>
        : <div className="billing-checks">{objects.map(item => (
          <Checkbox key={item.id} label={item.name} checked={picked.includes(item.id)}
            onChange={event => onChange(event.target.checked ? [...picked, item.id] : picked.filter(id => id !== item.id))} />))}</div>}
    </fieldset>
  )
}

interface Common { keys: CommandKeys; onClose: () => void; onDone: () => void; onUncertain: () => void }

/* ———————— 订单：确认到账 / 取消 / 记退款 ———————— */

function OrderLines({ order }: { order: Order }) {
  return (
    <div className="billing-scope">
      <span className="billing-subtitle">{`${order.order_no} · ${orderText(order)}`}</span>
      {order.items.length > 0 && <p className="billing-muted">{order.items.map(item => `${item.display_name}（${item.units} 单元）`).join('、')}</p>}
      <p className="billing-muted">{`原价 ${fenText(order.list_fen)}${order.discount_fen ? ` · 优惠 ${fenText(order.discount_fen)}` : ''} · 应付 ${fenText(order.payable_fen)}`}</p>
      <p className="billing-muted">{`${order.created_by_kind === 'COMPANY' ? '公司自己申请' : '平台代办'}${order.hold_until ? ` · 保留到 ${dayOf(order.hold_until, true)}` : ''}`}</p>
    </div>
  )
}

function ConfirmDialog({ order, name, keys, onClose, onDone, onUncertain }: Common & { order: Order; name: string }) {
  const toast = useToast()
  const [paid, setPaid] = useState(fenToYuanInput(order.payable_fen))
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const fen = yuanToFen(paid)
  const changed = fen != null && fen !== order.payable_fen

  async function save() {
    if (busy) return
    const text = reason.trim()
    if (fen == null) { setError('实收要填金额，最多 2 位小数。'); return }
    if (changed && !text) { setError('实收和应付不同，请填写原因'); return }
    if (text && !REASON_RE.test(text)) { setError('原因最多 200 个字。'); return }
    const payload = { paid_fen: fen, ...(text ? { reason: text } : {}) }
    setBusy(true); setError('')
    const result = await submit(keys, `confirm:${order.order_id}`, payload, key => confirmOrder(order.order_id, payload, key), onUncertain)
    setBusy(false)
    if ('error' in result) { setError(result.error); return }
    toast.show({ message: `${name}已确认到账，实收 ${fenText(fen)}`, tone: 'ok' })
    onDone()
  }

  return (
    <ActionDialog title={`确认到账 · ${name}`} busy={busy} error={error} onClose={onClose} onSave={() => void save()} saveLabel="确认到账" size="md">
      <OrderLines order={order} />
      <NumberField label="实收" required unit="元" value={paid} hint="默认等于应付；改了要填原因。" onChange={event => { setPaid(event.target.value); setError('') }} />
      <Textarea label={changed ? '原因' : '原因（选填）'} required={changed} value={reason} maxLength={200} onChange={event => { setReason(event.target.value); setError('') }} />
    </ActionDialog>
  )
}

function CancelDialog({ order, keys, onClose, onDone, onUncertain }: Common & { order: Order }) {
  const toast = useToast()
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function save() {
    if (busy) return
    const text = reason.trim()
    if (text && !REASON_RE.test(text)) { setError('原因最多 200 个字。'); return }
    const payload = text ? { reason: text } : {}
    setBusy(true); setError('')
    const result = await submit(keys, `cancel:${order.order_id}`, payload, key => cancelOrder(order.order_id, payload, key), onUncertain)
    setBusy(false)
    if ('error' in result) { setError(result.error); return }
    toast.show({ message: '申请已取消', tone: 'ok' })
    onDone()
  }
  return (
    <ActionDialog title={`取消申请 · ${order.order_no}`} busy={busy} error={error} onClose={onClose} onSave={() => void save()} saveLabel="取消这张申请">
      <OrderLines order={order} />
      <Textarea label="原因（选填）" value={reason} maxLength={200} onChange={event => { setReason(event.target.value); setError('') }} />
    </ActionDialog>
  )
}

function RefundDialog({ order, keys, onClose, onDone, onUncertain }: Common & { order: Order }) {
  const toast = useToast()
  const [amount, setAmount] = useState('')
  const [endDay, setEndDay] = useState('')
  const [drop, setDrop] = useState<string[]>([])
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const paid = order.paid_fen ?? 0
  const edit = <T,>(set: (value: T) => void) => (value: T) => { set(value); setError('') }

  async function save() {
    if (busy) return
    const fen = amount.trim() ? yuanToFen(amount) : 0
    const text = reason.trim()
    if (fen == null) { setError('退款金额要填元，最多 2 位小数。'); return }
    if (fen > paid) { setError(`退款不能超过实收 ${fenText(paid)}。`); return }
    if (fen === 0 && !endDay && drop.length === 0) { setError('退款金额、提前结束、撤掉的对象至少填一项。'); return }
    if (!REASON_RE.test(text)) { setError('请填写原因'); return }
    const payload = {
      amount_fen: fen, reason: text,
      ...(endDay ? { ends_at: `${shiftDay(endDay, 1)}T00:00:00+08:00` } : {}),
      ...(drop.length ? { drop_object_ids: drop } : {}),
    }
    setBusy(true); setError('')
    const result = await submit(keys, `refund:${order.order_id}`, payload, key => refundOrder(order.order_id, payload, key), onUncertain)
    setBusy(false)
    if ('error' in result) { setError(result.error); return }
    toast.show({ message: `已记退款 ${fenText(fen)}`, tone: 'ok' })
    onDone()
  }

  return (
    <ActionDialog title={`记退款 · ${order.order_no}`} busy={busy} error={error} onClose={onClose} onSave={() => void save()} saveLabel="记退款" size="md">
      <OrderLines order={order} />
      <p className="billing-muted">{`实收 ${fenText(paid)}。这里只记录线下已经退了多少钱，并按需要提前结束或撤掉对象。`}</p>
      <NumberField label="退款金额" unit="元" value={amount} onChange={event => edit(setAmount)(event.target.value)} />
      <TextField label="提前结束日期（选填）" type="date" value={endDay} hint="这一天整天仍有效，之后结束。" onChange={event => edit(setEndDay)(event.target.value)} />
      {order.items.length > 0 && <ObjectChecks label="撤掉的对象（选填）" objects={order.items.map(item => ({ id: item.object_id, name: item.display_name }))} picked={drop} onChange={edit(setDrop)} />}
      <Textarea label="原因" required value={reason} maxLength={200} onChange={event => edit(setReason)(event.target.value)} />
    </ActionDialog>
  )
}

/* ———————— 赠送 / 重置 / 批量 ———————— */

interface GrantTarget {
  title: string
  scope: GrantPayload['scope']
  tenantId?: string
  /** 可选的种类；多于一个时让平台挑。 */
  kinds: GrantKind[]
  /** OBJECT_DAYS 可选的对象 */
  objects?: Picked[]
  /** ALL_ACTIVE：确认前显示影响几家 */
  affected?: number
}
const KIND_LABEL: Partial<Record<GrantKind, string>> = { OBJECT_DAYS: '对象送天数', WEEK_RATIO: '加本周额度' }

function GrantDialog({ target, keys, onClose, onDone, onUncertain }: Common & { target: GrantTarget }) {
  const toast = useToast()
  const [kind, setKind] = useState<GrantKind>(target.kinds[0])
  const [picked, setPicked] = useState<string[]>([])
  const [days, setDays] = useState('')
  const [pct, setPct] = useState('')
  const [campaign, setCampaign] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const edit = <T,>(set: (value: T) => void) => (value: T) => { set(value); setError('') }
  const none = target.scope === 'ALL_ACTIVE' && target.affected === 0

  async function save() {
    if (busy || none) return
    const name = campaign.trim(), text = reason.trim(), d = days.trim(), p = pct.trim()
    if (!CAMPAIGN_RE.test(name)) { setError('请填写活动名称（最多 64 个字）'); return }
    if (!REASON_RE.test(text)) { setError('请填写原因'); return }
    const payload: GrantPayload = { scope: target.scope, ...(target.tenantId ? { tenant_id: target.tenantId } : {}), kind, campaign: name, reason: text }
    if (kind === 'OBJECT_DAYS' && picked.length === 0) { setError('至少选一个塘或地块。'); return }
    if (kind === 'OBJECT_DAYS' || kind === 'EXTEND_DAYS') {
      if (!DAYS_RE.test(d) || Number(d) < 1 || Number(d) > 3650) { setError('天数要填 1 到 3650 之间的整数。'); return }
      payload.days = Number(d)
    }
    if (kind === 'OBJECT_DAYS') payload.object_ids = picked
    if (kind === 'WEEK_RATIO') {
      if (!PERCENT_RE.test(p) || Number(p) < 1 || Number(p) > 1000) { setError('加多少要填 1 到 1000 之间的百分数。'); return }
      payload.ratio = String(Number((Number(p) / 100).toFixed(4)))
    }
    setBusy(true); setError('')
    const result = await submit(keys, `grant:${target.scope}:${target.tenantId ?? ''}`, payload, key => grant(payload, key), onUncertain)
    setBusy(false)
    if ('error' in result) { setError(result.error); return }
    toast.show({ message: target.scope === 'ALL_ACTIVE' ? `已完成，影响 ${result.value.affected} 家公司` : `${target.title}已完成`, tone: 'ok' })
    onDone()
  }

  return (
    <ActionDialog title={target.title} busy={busy} error={error} onClose={onClose} onSave={() => void save()} saveLabel="确认" disabled={none}>
      {target.scope === 'ALL_ACTIVE' && (
        <p className={none ? 'billing-warn' : 'billing-muted'}>{none ? '此刻没有有效会员的公司，不会影响任何公司。' : `会影响 ${target.affected ?? 0} 家公司（此刻有有效会员的公司各做一遍，各留一条记录）。`}</p>
      )}
      {target.kinds.length > 1 && (
        <Segmented label="赠送方式" value={kind} onChange={value => edit(setKind)(value as GrantKind)}
          options={target.kinds.map(value => ({ value, label: KIND_LABEL[value] ?? GRANT_TEXT[value] }))} />
      )}
      {kind === 'OBJECT_DAYS' && <ObjectChecks label="送给哪些塘或地块" objects={target.objects ?? []} picked={picked} onChange={edit(setPicked)} />}
      {(kind === 'OBJECT_DAYS' || kind === 'EXTEND_DAYS') && (
        <NumberField label={kind === 'EXTEND_DAYS' ? '顺延天数' : '送多少天'} required unit="天" inputMode="numeric" value={days}
          hint={kind === 'EXTEND_DAYS' ? '所有还没结束的会员期都往后顺延。' : '从今天起算。'} onChange={event => edit(setDays)(event.target.value)} />
      )}
      {kind === 'WEEK_RATIO' && <NumberField label="加多少" required unit="%" value={pct} hint="本周基础额度的百分之几，只在本周有效。" onChange={event => edit(setPct)(event.target.value)} />}
      {kind === 'RESET' && <p className="billing-muted">本周已用清零，本周额度不变。</p>}
      <TextField label="活动名称" required value={campaign} maxLength={64} onChange={event => edit(setCampaign)(event.target.value)} />
      <Textarea label="原因" required value={reason} maxLength={200} onChange={event => edit(setReason)(event.target.value)} />
    </ActionDialog>
  )
}

/* ———————— 代办开通 / 续费 ———————— */

function OpenDialog({ tenant, name, objects, renew, keys, onClose, onDone, onUncertain }: Common & { tenant: TenantDetail; name: string; objects: Picked[]; renew: boolean }) {
  const toast = useToast()
  const [picked, setPicked] = useState<string[]>(() => objects.map(item => item.id))
  const [cycle, setCycle] = useState<Cycle>('MONTH')
  const [priced, setPriced] = useState<{ request: QuotePayload; quote: Quote } | null>(null)
  const [busy, setBusy] = useState<'' | 'quote' | 'create'>('')
  const [error, setError] = useState('')
  const action = renew ? '代办续费' : '代办开通'
  const request: QuotePayload = { kind: renew ? 'RENEW' : 'OPEN', cycle, object_ids: picked }
  const fresh = priced && JSON.stringify(priced.request) === JSON.stringify(request)
  const change = <T,>(set: (value: T) => void) => (value: T) => { set(value); setError(''); setPriced(null) }

  async function price() {
    if (busy) return
    if (picked.length === 0) { setError('至少选一个塘或地块。'); return }
    setBusy('quote'); setError('')
    try {
      const value = await quote(tenant.tenant_id, request)
      setPriced({ request, quote: value })
    } catch (reason) {
      setError(membershipErrorText(reason))
    } finally {
      setBusy('')
    }
  }
  async function create() {
    if (busy || !fresh) return
    const payload = { ...request, confirm: true }
    setBusy('create'); setError('')
    const result = await submit(keys, `open:${tenant.tenant_id}`, payload, key => createOrder(tenant.tenant_id, payload, key), onUncertain)
    setBusy('')
    if ('error' in result) { setError(result.error); return }
    toast.show({ message: `${name}已${renew ? '续费' : '开通'}，实收 ${fenText(result.value.paid_fen ?? result.value.payable_fen)}`, tone: 'ok' })
    onDone()
  }

  const q = fresh ? priced!.quote : null
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} closeDisabled={!!busy} title={`${action} · ${name}`} size="md"
      footer={<>
        <Button onClick={onClose} disabled={!!busy}>取消</Button>
        <Button loading={busy === 'quote'} disabled={busy === 'create'} onClick={() => void price()}>报价</Button>
        <Button variant="primary" loading={busy === 'create'} disabled={!q || busy === 'quote'} onClick={() => void create()}>建单并确认到账</Button>
      </>}>
      <div className="billing-form">
        <ObjectChecks label="开通哪些塘或地块" objects={objects} picked={picked} onChange={change(setPicked)} />
        <Segmented label="付费方式" value={cycle} onChange={value => change(setCycle)(value as Cycle)}
          options={(['MONTH', 'YEAR'] as const).map(value => ({ value, label: CYCLE_TEXT[value] }))} />
        {q && (
          <div className="billing-scope" aria-label="报价">
            <ul className="billing-list">{q.items.map(item => (
              <li key={item.object_id}><span className="billing-grow">{`${item.display_name} · ${item.units} 单元`}</span><span className="billing-num">{fenText(item.subtotal_fen)}</span></li>))}</ul>
            <p className="billing-muted">{`原价 ${fenText(q.list_fen)}${q.discount_fen ? ` · ${q.promotion?.name ?? '优惠'} 减 ${fenText(q.discount_fen)}` : ''}`}</p>
            <p className="billing-row"><span className="billing-subtitle">应付</span><b className="billing-num">{fenText(q.payable_fen)}</b></p>
            <p className="billing-muted">{`会员期 ${periodText(q.covers_from, q.covers_until)}`}</p>
          </div>
        )}
        <p className="billing-muted">平台代办：建单后立刻按应付全额确认到账（钱已线下收到时再用）。</p>
      </div>
      {error && <p className="billing-error" role="alert">{error}</p>}
    </Dialog>
  )
}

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
    const paidLive = tenant.entitlements.some(item => item.active && item.source === 'PAID')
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
