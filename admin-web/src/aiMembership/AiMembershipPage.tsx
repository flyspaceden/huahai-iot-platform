// 公司侧“AI 会员”（AI 计费第二期 Task 13，样稿“小程序（公司）”的电脑版）：
//   总览（任何公司成员）：状态、到期日、本周已用百分比 + “周一 0 点重置”、快用完 / 快到期 / 自动加量提示；不显示点数。
//   办理（只有 can_manage = 公司最高权限）：开通 / 续费 / 加塘（勾塘和地块 → 看价格 → 提交）、加量（两档）、我的申请（可撤回）。
//   提交后等平台确认到账才生效；普通成员只看到一句“由公司管理员办理”。服务端仍逐条校验权限。
import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, Card, Checkbox, EmptyState, ErrorState, Loading, PageHeader, Pill, Segmented, Select, Toolbar, type Tone } from '../design'
import { plainError } from '../pondBoard/api'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import {
  ADDON_TIERS, addonText, aiMembershipApi, areaText, cycleText, dateText, endDateText, fenText, kindText, orderStatusText, statusText, unitTypeText,
  type MembershipObject, type MembershipOrder, type MembershipOverview, type MembershipQuote, type MembershipStatus, type OrderCycle, type OrderKind, type QuoteRequest,
} from './aiMembership.api'
import { refreshAiQuota } from './aiQuota'
import '../board.css'
import './aiMembership.css'

type Load<T> = { status: 'loading' } | { status: 'error'; message: string } | { status: 'ready'; value: T }
const statusTone: Record<MembershipStatus, Tone> = { NONE: 'neutral', TRIAL: 'info', GIFT: 'info', ACTIVE: 'ok', EXPIRING: 'warn', EXPIRED: 'crit' }
const orderTone: Record<MembershipOrder['status'], Tone> = { PENDING: 'warn', ACTIVE: 'ok', CANCELLED: 'neutral', REFUNDED: 'neutral', PARTIALLY_REFUNDED: 'info' }
const panelTitle: Record<OrderKind, string> = { OPEN: '开通 AI 会员', RENEW: '续费 AI 会员', ADD_OBJECT: '加塘', ADDON: '加量' }
const paidStatuses: readonly (MembershipStatus | null)[] = ['ACTIVE', 'EXPIRING']

export default function AiMembershipPage({ local = false }: { local?: boolean }) {
  const { client, companies, org, bootstrap, error, choose } = useFarmCompany(local)
  const [overview, setOverview] = useState<Load<MembershipOverview>>({ status: 'loading' })
  const [orders, setOrders] = useState<Load<MembershipOrder[]>>({ status: 'loading' })
  const [panel, setPanel] = useState<OrderKind | null>(null)
  const [notice, setNotice] = useState('')
  const [cancelling, setCancelling] = useState('')
  const [ordersError, setOrdersError] = useState('')
  const companyName = bootstrap?.organization?.name ?? companies?.find(c => c.organization_id === org)?.name ?? ''
  const canManage = overview.status === 'ready' && overview.value.can_manage

  // 换公司后上一家迟到的应答不再写进页面
  const currentOrg = useRef(org)
  currentOrg.current = org
  const loadOverview = useCallback(async () => {
    if (!org) return
    setOverview({ status: 'loading' })
    try { const value = await aiMembershipApi.overview(client, org); if (currentOrg.current === org) setOverview({ status: 'ready', value }) }
    catch (reason) { if (currentOrg.current === org) setOverview({ status: 'error', message: plainError(reason, 'AI 会员情况没有读到，请稍后再试。') }) }
  }, [client, org])
  const loadOrders = useCallback(async () => {
    if (!org) return
    setOrders({ status: 'loading' })
    try { const value = await aiMembershipApi.orders(client, org); if (currentOrg.current === org) setOrders({ status: 'ready', value }) }
    catch (reason) { if (currentOrg.current === org) setOrders({ status: 'error', message: plainError(reason, '申请记录没有读到，请稍后再试。') }) }
  }, [client, org])

  // 离开本页（可能办了加量或开通）：顶栏 AI 额度细线重新取
  useEffect(() => () => refreshAiQuota(), [])
  // 换公司：清掉上一家的办理面板和提示
  useEffect(() => { setPanel(null); setNotice(''); setOrdersError(''); void loadOverview() }, [loadOverview])
  useEffect(() => { if (canManage) void loadOrders() }, [canManage, loadOrders])

  const submitted = () => {
    setPanel(null)
    setNotice('已提交，平台确认到账后生效。')
    void loadOrders()
  }
  async function cancel(order: MembershipOrder) {
    if (cancelling) return
    setCancelling(order.order_id); setOrdersError(''); setNotice('')
    try {
      await aiMembershipApi.cancel(client, org, order.order_id)
      if (currentOrg.current !== org) return
      setNotice('已撤回申请。')
      void loadOrders()
    } catch (reason) { setOrdersError(plainError(reason, '没有撤回成功，请稍后再试。')) }
    finally { setCancelling('') }
  }

  const open = (kind: OrderKind) => { setNotice(''); setPanel(kind) }
  return (
    <section className="board ai-membership">
      <PageHeader title="AI 会员" description="开通后可以使用拍照识别、报告 AI 解读等功能。监测数据和普通预警不受影响，始终可以看。" />
      {companies && companies.length > 1 && (
        <Toolbar label="公司">
          <Select label="公司" value={org} placeholder="请选择公司" onChange={e => void choose(e.target.value)} options={companies.map(c => ({ value: c.organization_id, label: c.name }))} />
        </Toolbar>
      )}
      {error && <ErrorState title="没有读取成功" message={error} compact />}
      {companies && companies.length > 1 && !org && !error && <EmptyState title="请先选择公司" compact />}
      {org && overview.status === 'loading' && <Loading label="正在读取…" />}
      {org && overview.status === 'error' && <ErrorState compact message={overview.message} onRetry={() => void loadOverview()} />}
      {org && overview.status === 'ready' && <>
        {notice && <p className="ai-membership__notice" role="status">{notice}</p>}
        <OverviewCard name={companyName} value={overview.value} onAction={canManage ? open : undefined} />
        {!canManage && <p className="ai-membership__hint">开通、续费、加量由公司管理员办理。</p>}
        {canManage && panel && panel !== 'ADDON' && <PickPanel key={panel} kind={panel} client={client} org={org} onClose={() => setPanel(null)} onSubmitted={submitted} />}
        {canManage && panel === 'ADDON' && <AddonPanel client={client} org={org} onClose={() => setPanel(null)} onSubmitted={submitted} />}
        {canManage && <Card title="我的申请" className="ai-membership__orders">
          {orders.status === 'loading' && <Loading compact label="正在读取…" />}
          {orders.status === 'error' && <ErrorState compact message={orders.message} onRetry={() => void loadOrders()} />}
          {orders.status === 'ready' && (orders.value.length === 0
            ? <EmptyState compact title="还没有申请" />
            : <ul className="ai-order-list" aria-label="我的申请">{orders.value.map(order => <OrderRow key={order.order_id} order={order} busy={cancelling === order.order_id} onCancel={() => void cancel(order)} />)}</ul>)}
          {ordersError && <p className="ai-membership__error" role="alert">{ordersError}</p>}
        </Card>}
      </>}
    </section>
  )
}

function OverviewCard({ name, value, onAction }: { name: string; value: MembershipOverview; onAction?: (kind: OrderKind) => void }) {
  const status = value.status
  const percent = typeof value.percent === 'number' ? Math.max(0, Math.min(100, value.percent)) : null
  const ending = status !== null && status !== 'NONE' && status !== 'EXPIRED' && typeof value.days_left === 'number' && value.days_left <= 7
  const endingText = ending ? value.days_left! <= 0 ? '今天到期' : `还有 ${value.days_left} 天到期` : ''
  const paid = paidStatuses.includes(status)
  return (
    <Card title={name || 'AI 会员'} actions={status ? <Pill tone={ending ? 'warn' : statusTone[status]}>{ending ? endingText : statusText[status]}</Pill> : undefined} className="ai-membership__overview">
      {value.unavailable && <p className="ai-membership__muted" role="status">AI 会员情况暂时看不到，请稍后再试。</p>}
      {!value.unavailable && <>
        {status === 'NONE' && <p className="ai-membership__muted">开通后可以使用拍照识别、报告 AI 解读等功能。</p>}
        {value.expires_at && <p className="ai-membership__line">有效期至 <strong>{endDateText(value.expires_at)}</strong></p>}
        {percent !== null && <div className="ai-usage">
          <div className="ai-usage__head"><span>本周已用</span><strong>{percent}%</strong></div>
          <div className="ai-usage__bar" role="progressbar" aria-label="本周已用" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent} data-warn={value.warn || undefined}>
            <span style={{ width: `${percent}%` }} />
          </div>
          <p className="ai-membership__muted">周一 0 点重置</p>
        </div>}
        {value.warn && <p className="ai-membership__warn">本周额度即将用完</p>}
        {value.bonus_notice && <p className="ai-membership__ok">已免费为你加量一次</p>}
        {typeof value.entitled_count === 'number' && value.entitled_count > 0 && <p className="ai-membership__line">已开通 {value.entitled_count} 个塘和地块</p>}
      </>}
      {onAction && !value.unavailable && <div className="ai-membership__actions">
        {paid
          ? <><Button variant="primary" onClick={() => onAction('RENEW')}>续费</Button><Button onClick={() => onAction('ADD_OBJECT')}>加塘</Button><Button onClick={() => onAction('ADDON')}>加量</Button></>
          : status === 'EXPIRED' ? <Button variant="primary" onClick={() => onAction('RENEW')}>续费</Button>
            : <Button variant="primary" onClick={() => onAction('OPEN')}>开通</Button>}
      </div>}
    </Card>
  )
}

function QuoteView({ quote }: { quote: MembershipQuote }) {
  return (
    <dl className="ai-quote" aria-label="价格">
      <div><dt>原价</dt><dd>{fenText(quote.list_fen)}</dd></div>
      {quote.discount_fen > 0 && <div><dt>{quote.promotion?.name || '优惠'}</dt><dd>−{fenText(quote.discount_fen)}</dd></div>}
      <div className="ai-quote__payable"><dt>应付</dt><dd>{fenText(quote.payable_fen)}</dd></div>
      {(quote.covers_from || quote.covers_until) && <div><dt>生效期</dt><dd>{quote.covers_from ? `${dateText(quote.covers_from)} 起` : '确认到账起'}{quote.covers_until ? `，到 ${endDateText(quote.covers_until)}` : ''}</dd></div>}
    </dl>
  )
}

type ApiClient = ReturnType<typeof useFarmCompany>['client']
/**
 * 报价 + 提交的共用状态。报价连同算价时的请求一起记下：只有和当前选择一致的报价才显示、才能提交，
 * 所以“看价格”之后再改周期 / 档位 / 勾选，迟到的旧价格不会出现，也不会按新选择提交。
 */
function useQuote(client: ApiClient, org: string, request: QuoteRequest | null, onSubmitted: () => void) {
  const [priced, setPriced] = useState<{ key: string; value: MembershipQuote } | null>(null)
  const [busy, setBusy] = useState<'quote' | 'submit' | ''>('')
  const [failed, setFailed] = useState<{ key: string; message: string } | null>(null)
  const key = JSON.stringify(request)
  const quote = priced && priced.key === key ? priced.value : null
  const failure = failed && failed.key === key ? failed.message : ''
  async function price() {
    if (!request || busy) return
    const asked = key
    setBusy('quote'); setFailed(null)
    try { setPriced({ key: asked, value: await aiMembershipApi.quote(client, org, request) }) }
    catch (reason) { setFailed({ key: asked, message: plainError(reason, '价格没有算出来，请稍后再试。') }) }
    finally { setBusy('') }
  }
  async function send() {
    if (!request || !quote || busy) return
    const asked = key
    setBusy('submit'); setFailed(null)
    try { await aiMembershipApi.create(client, org, request); onSubmitted() }
    catch (reason) { setFailed({ key: asked, message: plainError(reason, '没有提交成功，请稍后再试。') }); setBusy('') }
  }
  return { quote, busy, failure, price, send }
}

function PickPanel({ kind, client, org, onClose, onSubmitted }: { kind: Exclude<OrderKind, 'ADDON'>; client: ApiClient; org: string; onClose: () => void; onSubmitted: () => void }) {
  const [objects, setObjects] = useState<Load<MembershipObject[]>>({ status: 'loading' })
  const [picked, setPicked] = useState<string[]>([])
  const [cycle, setCycle] = useState<OrderCycle>('MONTH')
  const load = useCallback(async () => {
    setObjects({ status: 'loading' })
    try {
      const items = await aiMembershipApi.objects(client, org)
      setObjects({ status: 'ready', value: items })
      // 续费默认勾上已开通的；开通、加塘从空开始
      setPicked(kind === 'RENEW' ? items.filter(item => item.verified && item.entitled).map(item => item.unit_id) : [])
    } catch (reason) { setObjects({ status: 'error', message: plainError(reason, '塘和地块没有读到，请稍后再试。') }) }
  }, [client, org, kind])
  useEffect(() => { void load() }, [load])
  const selectable = (item: MembershipObject) => item.verified && !(kind === 'ADD_OBJECT' && item.entitled)
  const ordered = objects.status === 'ready' ? objects.value.filter(item => picked.includes(item.unit_id)).map(item => item.unit_id) : []
  const request: QuoteRequest | null = ordered.length ? { kind, ...(kind === 'ADD_OBJECT' ? {} : { cycle }), object_ids: ordered } : null
  const { quote, busy, failure, price, send } = useQuote(client, org, request, onSubmitted)
  const toggle = (id: string, on: boolean) => setPicked(prior => on ? [...prior.filter(value => value !== id), id] : prior.filter(value => value !== id))
  const selected = objects.status === 'ready' ? objects.value.filter(item => ordered.includes(item.unit_id)) : []
  const units = selected.reduce((sum, item) => sum + (item.units ?? 0), 0)
  return (
    <Card title={panelTitle[kind]} actions={<Button size="sm" variant="text" onClick={onClose}>收起</Button>} className="ai-membership__panel">
      {kind === 'ADD_OBJECT' && <p className="ai-membership__muted">加进来的塘和地块按当前这一期剩余天数补差价，到期日和已开通的一致。</p>}
      {objects.status === 'loading' && <Loading compact label="正在读取塘和地块…" />}
      {objects.status === 'error' && <ErrorState compact message={objects.message} onRetry={() => void load()} />}
      {objects.status === 'ready' && (objects.value.length === 0
        ? <EmptyState compact title="还没有可以开通的塘和地块" />
        : <ul className="ai-object-list" aria-label="塘和地块">{objects.value.map(item => {
          const can = selectable(item)
          const hint = !item.verified ? '待平台核定，暂时不能开通'
            : kind === 'ADD_OBJECT' && item.entitled ? '已开通'
              : `${item.category_name ?? '已核定'} · 核定 ${areaText(item.area_value, item.area_unit)} · ${item.units ?? '—'} 单元 · ${fenText(item.monthly_fen)}/月`
          return <li key={item.unit_id} className="ai-object" data-disabled={!can || undefined}>
            <Checkbox label={`${item.name}（${unitTypeText[item.unit_type] ?? item.unit_type}）`} hint={hint} checked={can && picked.includes(item.unit_id)} disabled={!can || Boolean(busy)}
              onChange={event => toggle(item.unit_id, event.target.checked)} />
          </li>
        })}</ul>)}
      {kind !== 'ADD_OBJECT' && <Segmented label="付款周期" value={cycle} onChange={value => setCycle(value as OrderCycle)}
        options={[{ value: 'MONTH', label: cycleText.MONTH }, { value: 'YEAR', label: cycleText.YEAR }]} />}
      <p className="ai-membership__line">已选 {selected.length} 个 · {units} 单元</p>
      <div className="ai-membership__actions">
        <Button onClick={() => void price()} disabled={!request || Boolean(busy)} loading={busy === 'quote'}>看价格</Button>
        {quote && <Button variant="primary" onClick={() => void send()} disabled={Boolean(busy)} loading={busy === 'submit'}>提交申请</Button>}
      </div>
      {quote && <QuoteView quote={quote} />}
      {failure && <p className="ai-membership__error" role="alert">{failure}</p>}
    </Card>
  )
}

function AddonPanel({ client, org, onClose, onSubmitted }: { client: ApiClient; org: string; onClose: () => void; onSubmitted: () => void }) {
  const [ratio, setRatio] = useState<number>(ADDON_TIERS[0])
  const { quote, busy, failure, price, send } = useQuote(client, org, { kind: 'ADDON', addon_ratio: ratio }, onSubmitted)
  return (
    <Card title={panelTitle.ADDON} actions={<Button size="sm" variant="text" onClick={onClose}>收起</Button>} className="ai-membership__panel">
      <p className="ai-membership__muted">加量只在本周有效，周一 0 点随额度一起重置。</p>
      <Segmented label="加量档位" value={String(ratio)} onChange={value => setRatio(Number(value))}
        options={ADDON_TIERS.map(tier => ({ value: String(tier), label: addonText(tier) }))} />
      <div className="ai-membership__actions">
        <Button onClick={() => void price()} disabled={Boolean(busy)} loading={busy === 'quote'}>看价格</Button>
        {quote && <Button variant="primary" onClick={() => void send()} disabled={Boolean(busy)} loading={busy === 'submit'}>提交申请</Button>}
      </div>
      {quote && <QuoteView quote={quote} />}
      {failure && <p className="ai-membership__error" role="alert">{failure}</p>}
    </Card>
  )
}

function OrderRow({ order, busy, onCancel }: { order: MembershipOrder; busy: boolean; onCancel: () => void }) {
  const title = order.kind === 'ADDON' ? [kindText.ADDON, addonText(order.addon_ratio)].filter(Boolean).join(' · ')
    : [kindText[order.kind] ?? order.kind, order.cycle ? cycleText[order.cycle] : ''].filter(Boolean).join(' · ')
  const names = order.items.map(item => item.display_name).filter(Boolean).join('、')
  return (
    <li className="ai-order">
      <div className="ai-order__head"><strong>{title}</strong><Pill tone={orderTone[order.status] ?? 'neutral'}>{orderStatusText[order.status] ?? order.status}</Pill></div>
      <p className="ai-order__line">{[names, fenText(order.payable_fen)].filter(Boolean).join(' · ')}</p>
      {Boolean(order.discount_fen) && <p className="ai-order__meta">原价 {fenText(order.list_fen)} · {order.promotion_name || '优惠'} −{fenText(order.discount_fen)}</p>}
      <p className="ai-order__meta">{dateText(order.created_at)} 提交{order.status === 'PENDING' && order.hold_until ? ` · 保留到 ${endDateText(order.hold_until)}` : ''}{order.covers_until && order.status !== 'PENDING' ? ` · 管到 ${endDateText(order.covers_until)}` : ''}</p>
      {order.status === 'PENDING' && <p className="ai-order__meta">平台确认到账后生效。</p>}
      {order.status === 'PENDING' && <div className="ai-order__actions"><Button size="sm" onClick={onCancel} disabled={busy} loading={busy}>撤回申请</Button></div>}
    </li>
  )
}
