import { useRef, useState } from 'react'
import { Button, Dialog, ErrorState, Loading, Pill, Select, Table, TextField, useToast, type TableColumn } from '../design'
import { createCommandKeys } from '../insurers/model'
import {
  FEATURE_FALLBACK, billingErrorText, billingErrorUncertain, newKey, payerText, saveFeature,
  type BillingFeature, type FeaturePayload, type FeaturesData, type Payer,
} from './billing.api'
import type { Loaded } from './BillingPage'

type CommandKeys = ReturnType<typeof createCommandKeys>
const PAYER_OPTIONS = (['TENANT', 'PLATFORM'] as const).map(value => ({ value, label: payerText(value) }))
const NAME_RE = /^[^\p{Cc}]{1,64}$/u
const MULTIPLIER_RE = /^\d{1,5}(\.\d{1,3})?$/
const shortDay = (at: string | null) => at && Number.isFinite(Date.parse(at))
  ? new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit' }).format(new Date(at)).replace(/\//g, '-')
  : '时间未知'

/** 改功能 / 登记功能：名称、谁出钱、倍率（倍率本期只登记，不参与计算）。 */
function FeatureDialog({ code, feature, keys, onClose, onSaved, onUncertain }: { code: string; feature?: BillingFeature; keys: CommandKeys; onClose: () => void; onSaved: () => void; onUncertain: () => void }) {
  const toast = useToast()
  const [name, setName] = useState(feature?.name ?? FEATURE_FALLBACK[code] ?? '')
  const [payer, setPayer] = useState<Payer>(feature?.payer ?? 'TENANT')
  const [multiplier, setMultiplier] = useState(feature?.multiplier ?? '1')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function save() {
    if (busy) return
    const value = multiplier.trim()
    if (!NAME_RE.test(name.trim())) { setError('名称要填 1–64 个字。'); return }
    if (!MULTIPLIER_RE.test(value) || Number(value) < 0.001 || Number(value) > 99999.999) { setError('倍率要填 0.001 到 99999.999 之间的数字，最多 3 位小数。'); return }
    const payload: FeaturePayload = { name: name.trim(), payer, multiplier: value }
    const slot = `feature:${code}`
    const key = keys.keyFor(slot, payload)
    setBusy(true); setError('')
    try {
      await saveFeature(code, payload, key)
      keys.settle(slot)
      toast.show({ message: '已保存。之后的调用按新的出钱方式记账，之前的用量不变', tone: 'ok' })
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
    <Dialog open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} title={feature ? `改功能 · ${feature.name || code}` : `登记功能 · ${code}`}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" loading={busy} onClick={() => void save()}>保存</Button></>}>
      <form className="billing-form" onSubmit={event => { event.preventDefault(); void save() }}>
        <TextField label="功能名称" required value={name} maxLength={64} onChange={event => { setName(event.target.value); setError('') }} />
        <Select label="谁出钱" options={PAYER_OPTIONS} value={payer} hint="公司额度：记在使用的公司名下；平台承担：记在平台名下。"
          onChange={event => { setPayer(event.target.value as Payer); setError('') }} />
        <TextField label="倍率" required inputMode="decimal" value={multiplier} hint="本期只登记，不参与计算。" onChange={event => { setMultiplier(event.target.value); setError('') }} />
      </form>
      {error && <p className="billing-error" role="alert">{error}</p>}
    </Dialog>
  )
}

/** “功能”：每个用到大模型的功能由谁出钱、倍率是多少。 */
export default function FeaturesTab({ state, onReload }: { state: Loaded<FeaturesData>; onReload: () => void }) {
  const [editing, setEditing] = useState<{ code: string; feature?: BillingFeature } | null>(null)
  const keys = useRef(createCommandKeys(newKey))
  const { data, error } = state
  if (!data) return error ? <ErrorState title="功能读取失败" message={error} onRetry={onReload} retryLabel="重新读取" /> : <Loading label="正在读取功能…" />
  const unregistered = data.unregistered.filter(item => item.system === 'IOT')
  const columns: TableColumn<BillingFeature>[] = [
    { key: 'name', title: '功能', minWidth: 220, truncate: true, render: row => row.name || row.feature_code },
    { key: 'payer', title: '谁出钱', width: 130, render: row => <Pill tone={row.payer === 'PLATFORM' ? 'info' : 'neutral'} dot={false}>{payerText(row.payer)}</Pill> },
    { key: 'multiplier', title: '倍率', width: 100, align: 'right' },
    { key: 'actions', title: '操作', width: 90, render: row => <Button size="sm" aria-label={`改${row.name || row.feature_code}`} onClick={() => setEditing({ code: row.feature_code, feature: row })}>改</Button> },
  ]
  return (
    <div className="billing-stack">
      {error && <p className="billing-error" role="alert">{error}</p>}
      <Table columns={columns} rows={data.items} rowKey="feature_code" caption="功能" emptyText="还没有登记功能。" />
      <p className="billing-muted">改“谁出钱”只影响之后的调用；倍率本期只登记，不参与计算。</p>
      {unregistered.length > 0 && (
        <section className="billing-unregistered" aria-label="出现过但没登记的功能">
          <h2 className="billing-subtitle">出现过但没登记的功能</h2>
          <ul className="billing-list">{unregistered.map(item => (
            <li key={item.feature_code}>
              <span>{`${item.feature_code}（${item.calls.toLocaleString('en-US')} 次，最近 ${shortDay(item.last_seen)}）`}</span>
              <Button size="sm" aria-label={`登记${item.feature_code}`} onClick={() => setEditing({ code: item.feature_code })}>登记</Button>
            </li>))}</ul>
        </section>
      )}
      {editing && <FeatureDialog code={editing.code} feature={editing.feature} keys={keys.current} onClose={() => setEditing(null)} onUncertain={onReload}
        onSaved={() => { setEditing(null); onReload() }} />}
    </div>
  )
}
