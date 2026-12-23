import { useState, type ReactNode } from 'react'
import { Button, Dialog, NumberField, Segmented, TextField, Textarea, useToast, type Tone } from '../design'
import { ObjectPicker } from '../aiMembership/ObjectPicker'
import type { createCommandKeys } from '../insurers/model'
import { billingErrorUncertain, shanghaiDay, shiftDay } from './billing.api'
import {
  CYCLE_TEXT, ORDER_KIND_TEXT, cancelOrder, confirmOrder, createOrder, fenText, fenToYuanInput,
  grant, membershipErrorText, quote, refundOrder, yuanToFen,
  type Cycle, type GrantKind, type GrantPayload, type MemberStatus, type Order, type Quote, type QuotePayload, type TenantDetail, type TenantRow,
} from './membership.api'

// “公司会员”栏的对话框：确认到账、取消申请、记退款、赠送 / 重置 / 批量、代办开通 / 续费；另带列表和抽屉共用的小工具。

export type CommandKeys = ReturnType<typeof createCommandKeys>
export type Names = ReadonlyMap<string, string>
export interface Picked { id: string; name: string; station?: string | null }

const REASON_RE = /^[^\p{Cc}]{1,200}$/u
const CAMPAIGN_RE = /^[^\p{Cc}]{1,64}$/u
const DAYS_RE = /^\d{1,4}$/
const PERCENT_RE = /^\d{1,4}(\.\d{1,2})?$/
/** 此刻有有效权益的状态（“对所有会员公司”的批量操作就作用在这些公司上）。 */
const LIVE: MemberStatus[] = ['TRIAL', 'GIFT', 'ACTIVE', 'EXPIRING']
export const STATUS_TONE: Record<MemberStatus, Tone> = { NONE: 'neutral', TRIAL: 'info', GIFT: 'info', ACTIVE: 'ok', EXPIRING: 'warn', EXPIRED: 'crit' }
export const GRANT_TEXT: Record<GrantKind, string> = { OBJECT_DAYS: '送天数', WEEK_POINTS: '加本周额度', WEEK_RATIO: '加本周额度', EXTEND_DAYS: '顺延天数', RESET: '重置本周用量' }

/* ———————— 小工具 ———————— */

export const tenantName = (row: TenantRow, names: Names) => names.get(row.tenant_id) || row.organization_name || row.tenant_id
const valid = (at: string | null | undefined) => !!at && Number.isFinite(Date.parse(at))
/** 时刻 → 北京日期；end=true 时按“到这一刻之前的最后一天”算（到期时刻是到期日的第二天 0 点）。 */
export const dayOf = (at: string | null | undefined, end = false) => valid(at) ? shanghaiDay(new Date(Date.parse(at!) - (end ? 1 : 0))) : ''
export function daysLeft(row: TenantRow): number | null {
  if (typeof row.days_left === 'number') return row.days_left
  return valid(row.expires_at) ? Math.ceil((Date.parse(row.expires_at!) - Date.now()) / 86_400_000) : null
}
export const isLive = (row: TenantRow) => LIVE.includes(row.status)
export const soon = (row: TenantRow) => { const left = daysLeft(row); return isLive(row) && left != null && left <= 7 }
/** 订单一句话：开通 · 年付 · 3 个对象 · 2,745.00 元（首单优惠） */
export const orderText = (order: Order) => [ORDER_KIND_TEXT[order.kind] ?? order.kind, order.cycle ? CYCLE_TEXT[order.cycle] : '', order.items.length ? `${order.items.length} 个对象` : '',
  `${fenText(order.payable_fen)}${order.promotion_name ? `（${order.promotion_name}）` : ''}`].filter(Boolean).join(' · ')
export const periodText = (from: string | null, until: string | null) => from || until ? `${dayOf(from) || '—'} 至 ${dayOf(until, true) || '—'}` : '—'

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
        : <ObjectPicker id="billing.pick" label="塘和地块" size={10} items={objects} picked={picked} onChange={onChange} />}
    </fieldset>
  )
}

export interface Common { keys: CommandKeys; onClose: () => void; onDone: () => void; onUncertain: () => void }

/* ———————— 订单：确认到账 / 取消 / 记退款 ———————— */

/** names：塘编号 → 名字（重名的带基地）；没有就用订单上记的名字。 */
function OrderLines({ order, names }: { order: Order; names?: Names }) {
  return (
    <div className="billing-scope">
      <span className="billing-subtitle">{`${order.order_no} · ${orderText(order)}`}</span>
      {order.items.length > 0 && <p className="billing-muted billing-names">{order.items.map(item => `${names?.get(item.object_id) ?? item.display_name}（${item.units} 单元）`).join('、')}</p>}
      <p className="billing-muted">{`原价 ${fenText(order.list_fen)}${order.discount_fen ? ` · 优惠 ${fenText(order.discount_fen)}` : ''} · 应付 ${fenText(order.payable_fen)}`}</p>
      <p className="billing-muted">{`${order.created_by_kind === 'COMPANY' ? '公司自己申请' : '平台代办'}${order.hold_until ? ` · 保留到 ${dayOf(order.hold_until, true)}` : ''}`}</p>
    </div>
  )
}

export function ConfirmDialog({ order, name, names, keys, onClose, onDone, onUncertain }: Common & { order: Order; name: string; names?: Names }) {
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
    toast.show({ message: `${name}已确认到账，实收 ${fenText(result.value.paid_fen ?? fen)}`, tone: 'ok' })
    onDone()
  }

  return (
    <ActionDialog title={`确认到账 · ${name}`} busy={busy} error={error} onClose={onClose} onSave={() => void save()} saveLabel="确认到账" size="md">
      <OrderLines order={order} names={names} />
      <NumberField label="实收" required unit="元" value={paid} hint="默认等于应付；改了要填原因。" onChange={event => { setPaid(event.target.value); setError('') }} />
      <Textarea label={changed ? '原因' : '原因（选填）'} required={changed} value={reason} maxLength={200} onChange={event => { setReason(event.target.value); setError('') }} />
    </ActionDialog>
  )
}

export function CancelDialog({ order, names, keys, onClose, onDone, onUncertain }: Common & { order: Order; names?: Names }) {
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
      <OrderLines order={order} names={names} />
      <Textarea label="原因（选填）" value={reason} maxLength={200} onChange={event => { setReason(event.target.value); setError('') }} />
    </ActionDialog>
  )
}

export function RefundDialog({ order, names, keys, onClose, onDone, onUncertain }: Common & { order: Order; names?: Names }) {
  const toast = useToast()
  const [amount, setAmount] = useState('')
  const [endDay, setEndDay] = useState('')
  const [drop, setDrop] = useState<string[]>([])
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const paid = order.paid_fen ?? 0
  const refunded = Number(order.refunded_fen) || 0
  const left = Math.max(0, paid - refunded)
  const edit = <T,>(set: (value: T) => void) => (value: T) => { set(value); setError('') }

  async function save() {
    if (busy) return
    const fen = amount.trim() ? yuanToFen(amount) : 0
    const text = reason.trim()
    if (fen == null) { setError('退款金额要填元，最多 2 位小数。'); return }
    if (fen > left) { setError(`退款不能超过最多可退的 ${fenText(left)}。`); return }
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
      <OrderLines order={order} names={names} />
      <p className="billing-muted">{`已付 ${fenText(paid)} · 已退 ${fenText(refunded)} · 最多可退 ${fenText(left)}`}</p>
      {order.kind === 'ADDON' && <p className="billing-muted">加量包退款不收回本周已加的额度。</p>}
      <p className="billing-muted">这里只记录线下已经退了多少钱，并按需要提前结束或撤掉对象。</p>
      <NumberField label="退款金额" unit="元" value={amount} onChange={event => edit(setAmount)(event.target.value)} />
      <TextField label="提前结束日期（选填）" type="date" value={endDay} hint="这一天整天仍有效，之后结束。" onChange={event => edit(setEndDay)(event.target.value)} />
      {order.items.length > 0 && <ObjectChecks label="撤掉的对象（选填）" objects={order.items.map(item => ({ id: item.object_id, name: names?.get(item.object_id) ?? item.display_name }))} picked={drop} onChange={edit(setDrop)} />}
      <Textarea label="原因" required value={reason} maxLength={200} onChange={event => edit(setReason)(event.target.value)} />
    </ActionDialog>
  )
}

/* ———————— 赠送 / 重置 / 批量 ———————— */

export interface GrantTarget {
  title: string
  scope: GrantPayload['scope']
  tenantId?: string
  /** 可选的种类；多于一个时让平台挑。 */
  kinds: GrantKind[]
  /** OBJECT_DAYS 可选的对象 */
  objects?: Picked[]
  /** ALL_ACTIVE：确认前显示影响几家、是哪几家 */
  affected?: string[]
}
const KIND_LABEL: Partial<Record<GrantKind, string>> = { OBJECT_DAYS: '对象送天数', WEEK_RATIO: '加本周额度' }

export function GrantDialog({ target, keys, onClose, onDone, onUncertain }: Common & { target: GrantTarget }) {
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
  const none = target.scope === 'ALL_ACTIVE' && target.affected?.length === 0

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
        <p className={none ? 'billing-warn' : 'billing-muted'}>{none ? '此刻没有有效会员的公司，不会影响任何公司。' : `会影响 ${target.affected?.length ?? 0} 家公司（此刻有有效会员的公司各做一遍，各留一条记录）。`}</p>
      )}
      {!none && target.affected && <p className="billing-scope billing-muted billing-names" role="group" aria-label="会影响的公司" tabIndex={0}>{target.affected.join('、')}</p>}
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

export function OpenDialog({ tenant, name, names, objects, renew, keys, onClose, onDone, onUncertain }: Common & { tenant: TenantDetail; name: string; names?: Names; objects: Picked[]; renew: boolean }) {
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
            <ul className="billing-list billing-quote-items">{q.items.map(item => (
              <li key={item.object_id}><span className="billing-grow">{`${names?.get(item.object_id) ?? item.display_name} · ${item.units} 单元`}</span><span className="billing-num">{fenText(item.subtotal_fen)}</span></li>))}</ul>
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

