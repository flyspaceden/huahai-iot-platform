import { useRef, useState } from 'react'
import { Button, Dialog, EmptyState, ErrorState, Loading, Pill, Select, Table, TextField, useToast, type TableColumn } from '../design'
import { createCommandKeys } from '../insurers/model'
import {
  METER_TEXT, METER_UNIT, billingErrorText, billingErrorUncertain, newKey, saveModel,
  type BillingModel, type MeterKind, type ModelPayload, type ModelsData, type PriceTier,
} from './billing.api'
import type { Loaded } from './BillingPage'

type CommandKeys = ReturnType<typeof createCommandKeys>
const METER_OPTIONS = (['TOKEN', 'CALL', 'IMAGE', 'SECOND'] as const).map(value => ({ value, label: METER_TEXT[value] }))
const PRICE_RE = /^\d{1,6}(\.\d{1,6})?$/
const PRICE_RULE = '价格要填 0 到 100000 之间的数字，最多 6 位小数'
const PROVIDER_RE = /^[a-z0-9][a-z0-9_.-]{0,31}$/
const NAME_RE = /^[^\p{Cc}]{1,64}$/u
const okPrice = (value: string) => PRICE_RE.test(value) && Number(value) <= 100000

/** 现行单价的一行文字，例如“输入 0.8 / 输出 2.7（元/百万）”。 */
export function priceText(model: BillingModel): string {
  const price = model.price
  if (!price) return ''
  if (model.meter_kind !== 'TOKEN') return price.unit_price == null ? '' : `${price.unit_price} ${METER_UNIT[model.meter_kind]}`
  const tiers = price.tiers ?? []
  if (tiers.length === 1) return `输入 ${tiers[0].input} / 输出 ${tiers[0].output}（元/百万）`
  let floor = 0
  const parts = tiers.map(tier => {
    const range = tier.up_to_input_tokens == null ? `超过 ${floor.toLocaleString('en-US')}` : `≤${tier.up_to_input_tokens.toLocaleString('en-US')}`
    if (tier.up_to_input_tokens != null) floor = tier.up_to_input_tokens
    return `${range}：输入 ${tier.input} / 输出 ${tier.output}`
  })
  return `${parts.join('；')}（元/百万）`
}
const shortDay = (at: string | null) => at && Number.isFinite(Date.parse(at))
  ? new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit' }).format(new Date(at)).replace(/\//g, '-')
  : '时间未知'

interface TierDraft { upTo: string; input: string; output: string }

/** 改价格 / 登记模型：按 token 填一档或多档，按次 / 按张 / 按秒填一个单价。保存即新增一条从现在起生效的价格。 */
function ModelDialog({ code, model, keys, onClose, onSaved, onUncertain }: { code: string; model?: BillingModel; keys: CommandKeys; onClose: () => void; onSaved: () => void; onUncertain: () => void }) {
  const toast = useToast()
  const [displayName, setDisplayName] = useState(model?.display_name ?? code)
  const [provider, setProvider] = useState(model?.provider ?? '')
  const [kind, setKind] = useState<MeterKind>(model?.meter_kind ?? 'TOKEN')
  const [tiers, setTiers] = useState<TierDraft[]>(() => model?.price?.tiers?.length
    ? model.price.tiers.map(tier => ({ upTo: tier.up_to_input_tokens == null ? '' : String(tier.up_to_input_tokens), input: tier.input, output: tier.output }))
    : [{ upTo: '', input: '', output: '' }])
  const [unitPrice, setUnitPrice] = useState(model?.price?.unit_price ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const kindLocked = Boolean(model?.price)

  const editTier = (index: number, patch: Partial<TierDraft>) => { setTiers(list => list.map((tier, at) => at === index ? { ...tier, ...patch } : tier)); setError('') }

  function problem(): string {
    if (!NAME_RE.test(displayName.trim())) return '显示名称要填 1–64 个字。'
    if (!PROVIDER_RE.test(provider.trim())) return '服务商只能用小写字母、数字、点、下划线、短横线，最多 32 个字，例如 bailian。'
    if (kind !== 'TOKEN') return okPrice(unitPrice.trim()) ? '' : `${PRICE_RULE}。`
    let prev = 0
    for (const [index, tier] of tiers.entries()) {
      if (!okPrice(tier.input.trim()) || !okPrice(tier.output.trim())) return `第 ${index + 1} 档：${PRICE_RULE}。`
      if (index === tiers.length - 1) break
      const up = tier.upTo.trim()
      if (!/^[1-9]\d{0,10}$/.test(up) || Number(up) > 10_000_000_000) return `第 ${index + 1} 档的输入 token 上限要填正整数。`
      if (Number(up) <= prev) return `第 ${index + 1} 档的上限要比上一档大。`
      prev = Number(up)
    }
    return ''
  }

  async function save() {
    if (busy) return
    const wrong = problem()
    if (wrong) { setError(wrong); return }
    const payload: ModelPayload = { provider: provider.trim(), meter_kind: kind, display_name: displayName.trim() }
    if (kind === 'TOKEN') payload.tiers = tiers.map((tier, index): PriceTier => ({ up_to_input_tokens: index === tiers.length - 1 ? null : Number(tier.upTo.trim()), input: tier.input.trim(), output: tier.output.trim() }))
    else payload.unit_price = unitPrice.trim()
    const slot = `model:${code}`
    const key = keys.keyFor(slot, payload)
    setBusy(true); setError('')
    try {
      await saveModel(code, payload, key)
      keys.settle(slot)
      toast.show({ message: '新单价从现在起生效，之前的用量不变', tone: 'ok' })
      onSaved()
    } catch (reason) {
      if (billingErrorUncertain(reason)) onUncertain()
      else keys.settle(slot)
      setError(billingErrorText(reason))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} title={model ? `改价格 · ${code}` : `登记模型 · ${code}`}
      description="保存后新单价从现在起生效，之前的用量和成本不变。"
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" loading={busy} onClick={() => void save()}>保存</Button></>}>
      <form className="billing-form" onSubmit={event => { event.preventDefault(); void save() }}>
        <TextField label="显示名称" required value={displayName} maxLength={64} onChange={event => { setDisplayName(event.target.value); setError('') }} />
        <TextField label="服务商" required value={provider} maxLength={32} placeholder="例如 bailian" onChange={event => { setProvider(event.target.value); setError('') }} />
        <Select label="计量方式" options={METER_OPTIONS} value={kind} disabled={kindLocked} hint={kindLocked ? '已有价格的模型不能换计量方式。' : undefined}
          onChange={event => { setKind(event.target.value as MeterKind); setError('') }} />
        {kind === 'TOKEN' ? (
          <fieldset className="billing-tiers">
            <legend>单价（元 / 百万 token），按一次调用的输入 token 数分档</legend>
            {tiers.map((tier, index) => {
              const last = index === tiers.length - 1
              return (
                <div className="billing-tier" key={index}>
                  {last ? <p className="billing-tier__range">{tiers.length > 1 ? `第 ${index + 1} 档：以上` : '不分档'}</p>
                    : <TextField label={`第 ${index + 1} 档 token 上限`} placeholder="例如 32000" inputMode="numeric" value={tier.upTo} onChange={event => editTier(index, { upTo: event.target.value })} />}
                  <TextField label={`第 ${index + 1} 档输入价`} inputMode="decimal" value={tier.input} onChange={event => editTier(index, { input: event.target.value })} />
                  <TextField label={`第 ${index + 1} 档输出价`} inputMode="decimal" value={tier.output} onChange={event => editTier(index, { output: event.target.value })} />
                  {tiers.length > 1 && <Button size="sm" variant="text" aria-label={`删去第 ${index + 1} 档`} onClick={() => { setTiers(list => list.filter((_, at) => at !== index)); setError('') }}>删去</Button>}
                </div>
              )
            })}
            {tiers.length < 10 && <div><Button size="sm" onClick={() => { setTiers(list => [...list, { upTo: '', input: '', output: '' }]); setError('') }}>加一档</Button></div>}
            <p className="billing-muted">输入 token 正好等于上限时算在这一档；最后一档的上限留空，表示“以上”。</p>
          </fieldset>
        ) : (
          <TextField label={`单价（${METER_UNIT[kind]}）`} inputMode="decimal" value={unitPrice} onChange={event => { setUnitPrice(event.target.value); setError('') }} />
        )}
      </form>
      {error && <p className="billing-error" role="alert">{error}</p>}
    </Dialog>
  )
}

/** “模型成本”：各模型的计量方式和现行单价；出现过但没登记的模型可以直接登记。 */
export default function ModelsTab({ state, onReload }: { state: Loaded<ModelsData>; onReload: () => void }) {
  const [editing, setEditing] = useState<{ code: string; model?: BillingModel } | null>(null)
  const keys = useRef(createCommandKeys(newKey))
  const { data, error } = state
  if (!data) return error ? <ErrorState title="模型读取失败" message={error} onRetry={onReload} retryLabel="重新读取" /> : <Loading label="正在读取模型…" />
  // 收费服务的 unregistered 列出所有“用过但没有价格”的模型，其中也包括已在模型表里、只是还没填价格的；
  // 这些已经在上面的表里显示“未登记成本”，这里只列模型表里还没有的。
  const known = new Map(data.items.map(item => [item.model_code, item]))
  const unregistered = data.unregistered.filter(item => !known.has(item.model_code))
  const columns: TableColumn<BillingModel>[] = [
    { key: 'model_code', title: '模型', minWidth: 180, render: row => row.display_name && row.display_name !== row.model_code
      ? <span className="billing-model"><span>{row.display_name}</span><span className="billing-muted">{row.model_code}</span></span> : row.model_code },
    { key: 'provider', title: '服务商', width: 120, truncate: true },
    { key: 'meter_kind', title: '计量方式', width: 110, render: row => METER_TEXT[row.meter_kind] ?? row.meter_kind },
    { key: 'price', title: '现行单价', minWidth: 260, render: row => priceText(row) || <Pill tone="warn">未登记成本</Pill> },
    { key: 'actions', title: '操作', width: 90, render: row => <Button size="sm" aria-label={`改${row.model_code}的价格`} onClick={() => setEditing({ code: row.model_code, model: row })}>改</Button> },
  ]
  return (
    <div className="billing-stack">
      {error && <p className="billing-error" role="alert">{error}</p>}
      <Table columns={columns} rows={data.items} rowKey="model_code" caption="模型成本" emptyText="还没有登记模型。" />
      <section className="billing-unregistered" aria-label="出现过但没登记的模型">
        <h2 className="billing-subtitle">出现过但没登记的模型</h2>
        {unregistered.length === 0 ? <EmptyState compact title="没有" description="所有调用过的模型都已登记。" />
          : <ul className="billing-list">{unregistered.map(item => (
            <li key={item.model_code}>
              <span>{`${item.model_code}（${item.calls.toLocaleString('en-US')} 次，最近 ${shortDay(item.last_seen)}）`}</span>
              <Button size="sm" aria-label={`登记${item.model_code}`} onClick={() => setEditing({ code: item.model_code, model: known.get(item.model_code) })}>登记</Button>
            </li>))}</ul>}
      </section>
      {editing && <ModelDialog code={editing.code} model={editing.model} keys={keys.current} onClose={() => setEditing(null)} onUncertain={onReload}
        onSaved={() => { setEditing(null); onReload() }} />}
    </div>
  )
}
