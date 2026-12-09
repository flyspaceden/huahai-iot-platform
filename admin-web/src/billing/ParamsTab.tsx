import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { Button, Dialog, ErrorState, Loading, NumberField, Pill, Segmented, Switch, Table, TextField, Textarea, useToast, type TableColumn } from '../design'
import { createCommandKeys } from '../insurers/model'
import { billingErrorUncertain, newKey, shanghaiDay, shiftDay } from './billing.api'
import {
  MEASURE_TEXT, MODE_TEXT, fenText, fenToYuanInput, fetchCategories, fetchPromotions, fetchSettings, fetchWatchlist, membershipErrorText,
  saveCategory, savePromotion, saveSetting, yuanToFen,
  type Category, type CategoryMeasure, type CategoryPayload, type Mode, type Promotion, type PromotionPayload, type Settings,
} from './membership.api'

type CommandKeys = ReturnType<typeof createCommandKeys>
interface ParamsData { settings: Settings; categories: Category[]; promotions: Promotion[] }

const MODES: Mode[] = ['METER_ONLY', 'OBSERVE', 'ENFORCE']
const MODE_HINT: Record<Mode, string> = {
  METER_ONLY: '只记录用量，不拦截任何调用。',
  OBSERVE: '照常放行，但记下哪些调用在“真拦截”时会被拦。',
  ENFORCE: '没开通、已到期或本周额度用完的公司，AI 功能会被拦下。',
}
const NAME_RE = /^[^\p{Cc}]{1,64}$/u
const REASON_RE = /^[^\p{Cc}]{1,200}$/u
const DECIMAL4_RE = /^\d{1,8}(\.\d{1,4})?$/
const MULTIPLIER_RE = /^\d{1,5}(\.\d{1,3})?$/
const PERCENT_RE = /^\d{1,4}(\.\d{1,2})?$/
const INT_RE = /^\d{1,4}$/

/* ———————— 小工具 ———————— */

const num = (value: unknown) => typeof value === 'number' ? value : Number(value)
/** 0.2 → "20%" */
const pctText = (ratio: unknown) => `${Number((num(ratio) * 100).toFixed(2))}%`
/** "20" → 0.2（去掉浮点尾巴）；格式不对返回 null。 */
const pctToRatio = (text: string) => PERCENT_RE.test(text.trim()) ? Number((Number(text.trim()) / 100).toFixed(6)) : null
const pctInput = (ratio: unknown) => String(Number((num(ratio) * 100).toFixed(2)))
const pointsText = (points: string | number) => `${Math.round(Number(points)).toLocaleString('en-US')} 点`
const obj = (value: unknown): Record<string, unknown> => value && typeof value === 'object' ? value as Record<string, unknown> : {}
/** 0.9 → "9 折"；1 → "不打折" */
const zheText = (ratio: string) => Number(ratio) >= 1 ? '不打折' : `${Number((Number(ratio) * 10).toFixed(3))} 折`
/** 北京时间的日期 → 收费服务时间；结束日当天整天有效，所以存成第二天 0 点。 */
const startAt = (day: string) => `${day}T00:00:00+08:00`
const endAt = (day: string) => `${shiftDay(day, 1)}T00:00:00+08:00`
const dayOf = (at: string | null, end = false) => at && Number.isFinite(Date.parse(at)) ? shanghaiDay(new Date(Date.parse(at) - (end ? 1 : 0))) : ''
function periodText(item: Promotion): string {
  const from = dayOf(item.starts_at), to = dayOf(item.ends_at, true)
  if (from && to) return `${from} 至 ${to}`
  if (from) return `${from} 起`
  if (to) return `到 ${to}`
  return '长期'
}
const CONDITION: Record<string, (item: Promotion) => string> = {
  FIRST_ORDER: () => '公司第一张付费的开通订单',
  ALL_OBJECTS: () => '公司所有塘和地块都开通',
  AREA_TIER: item => `超过 ${item.threshold_units ?? '—'} 单元的部分`,
}

/** 保存的共用流程：同一内容沿用同一个 Idempotency-Key；结果不确定时保留它，下次重试还用它。 */
async function runSave(keys: CommandKeys, slot: string, body: unknown, save: (key: string) => Promise<unknown>, onUncertain: () => void): Promise<string> {
  const key = keys.keyFor(slot, body)
  try {
    await save(key)
    keys.settle(slot)
    return ''
  } catch (reason) {
    if (billingErrorUncertain(reason)) onUncertain()
    else keys.settle(slot)
    return membershipErrorText(reason)
  }
}

function SaveDialog({ title, busy, error, onClose, onSave, saveLabel = '保存', size, children }: { title: string; busy: boolean; error: string; onClose: () => void; onSave: () => void; saveLabel?: string; size?: 'sm' | 'md'; children: ReactNode }) {
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} title={title} size={size}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" loading={busy} onClick={onSave}>{saveLabel}</Button></>}>
      <form className="billing-form" onSubmit={event => { event.preventDefault(); onSave() }}>{children}</form>
      {error && <p className="billing-error" role="alert">{error}</p>}
    </Dialog>
  )
}

/* ———————— 总开关 ———————— */

function ModeDialog({ from, to, companyNames, keys, onClose, onSaved, onUncertain }: { from: Mode; to: Mode; companyNames: ReadonlyMap<string, string>; keys: CommandKeys; onClose: () => void; onSaved: () => void; onUncertain: () => void }) {
  const toast = useToast()
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const enforce = to === 'ENFORCE'
  const [watch, setWatch] = useState<{ rows: Array<{ tenant: string; count: number }> | null; error: string }>({ rows: null, error: '' })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (!enforce) return
    let alive = true
    setWatch({ rows: null, error: '' })
    fetchWatchlist(7).then(data => {
      const counts = new Map<string, number>()
      for (const item of data.would_deny) counts.set(item.tenant_id, (counts.get(item.tenant_id) ?? 0) + (Number(item.count) || 0))
      if (alive) setWatch({ rows: [...counts].map(([tenant, count]) => ({ tenant, count })).sort((a, b) => b.count - a.count), error: '' })
    }).catch(reason => { if (alive) setWatch({ rows: null, error: membershipErrorText(reason) }) })
    return () => { alive = false }
  }, [enforce, attempt])

  async function save() {
    if (busy || (enforce && !watch.rows)) return
    const text = reason.trim()
    if (!REASON_RE.test(text)) { setError('请填写原因'); return }
    setBusy(true); setError('')
    const message = await runSave(keys, 'mode', { to, text }, key => saveSetting('ENFORCEMENT_MODE', to, text, key), onUncertain)
    setBusy(false)
    if (message) { setError(message); return }
    toast.show({ message: `总开关已切到“${MODE_TEXT[to]}”`, tone: 'ok' })
    onSaved()
  }

  return (
    <SaveDialog title={`切换总开关 · ${MODE_TEXT[from]} → ${MODE_TEXT[to]}`} busy={busy} error={error} onClose={onClose} onSave={() => void save()} saveLabel="确认切换">
      <p className="billing-muted">{MODE_HINT[to]}</p>
      {enforce && (
        <section className="billing-watch" aria-label="过去 7 天会被拦的公司和次数">
          <h3 className="billing-subtitle">过去 7 天会被拦的公司和次数</h3>
          {watch.error ? <ErrorState compact title="读取失败" message={watch.error} onRetry={() => setAttempt(value => value + 1)} retryLabel="重新读取" />
            : !watch.rows ? <Loading compact label="正在读取…" />
              : watch.rows.length === 0 ? <p className="billing-muted">过去 7 天没有会被拦的调用。</p>
                : <ul className="billing-list">{watch.rows.map(row => (
                  <li key={row.tenant}><span className="billing-grow">{companyNames.get(row.tenant) ?? row.tenant}</span><span className="billing-num">{`${row.count.toLocaleString('en-US')} 次`}</span></li>))}</ul>}
        </section>
      )}
      <Textarea label="原因" required value={reason} maxLength={200} onChange={event => { setReason(event.target.value); setError('') }} />
    </SaveDialog>
  )
}

/* ———————— 计费类别 ———————— */

function CategoryDialog({ item, costCap, keys, onClose, onSaved, onUncertain }: { item: Category; costCap: number | null; keys: CommandKeys; onClose: () => void; onSaved: () => void; onUncertain: () => void }) {
  const toast = useToast()
  const [name, setName] = useState(item.name)
  const [size, setSize] = useState(item.unit_size)
  const [measure, setMeasure] = useState<CategoryMeasure>(item.unit_measure)
  const [price, setPrice] = useState(fenToYuanInput(item.monthly_price_fen))
  const [multiplier, setMultiplier] = useState(item.multiplier)
  // 预填现值：不动它就原样带回，不会被自动值悄悄改掉；清空才让收费服务按月价自动算
  const [weekly, setWeekly] = useState(String(Number(item.weekly_points_per_unit)))
  const [enabled, setEnabled] = useState(item.enabled)
  const [scope, setScope] = useState<'new' | 'now'>('new')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const edit = <T,>(set: (value: T) => void) => (value: T) => { set(value); setError('') }

  const fen = yuanToFen(price)
  const auto = fen != null && costCap != null ? Math.round(fen * costCap * 12 / 52 * 10000) / 10000 : null
  const newWeekly = weekly.trim() ? Number(weekly) : auto
  const weeklyChanged = newWeekly == null ? fen !== item.monthly_price_fen : Math.abs(newWeekly - Number(item.weekly_points_per_unit)) >= 0.00005
  const needScope = weeklyChanged || Number(multiplier) !== Number(item.multiplier)

  async function save() {
    if (busy) return
    const w = weekly.trim(), m = multiplier.trim(), s = size.trim()
    if (!NAME_RE.test(name.trim())) { setError('名称要填 1–64 个字。'); return }
    if (!DECIMAL4_RE.test(s) || Number(s) <= 0) { setError('单元大小要填大于 0 的数字，最多 4 位小数。'); return }
    if (fen == null || fen > 100_000_000) { setError('月价要填 0 到 1,000,000 元之间的金额，最多 2 位小数。'); return }
    if (!MULTIPLIER_RE.test(m) || Number(m) < 0.001) { setError('倍率要填 0.001 到 99999.999 之间的数字，最多 3 位小数。'); return }
    if (w && !DECIMAL4_RE.test(w)) { setError('每周额度要填数字，最多 4 位小数；留空则自动算。'); return }
    // 启用的类别每周额度为 0 时，开通了也一点都用不了（月价 0 元时自动算出来也是 0）
    if (enabled && (w ? Number(w) === 0 : fen === 0 || auto === 0)) { setError('每周额度不能为 0'); return }
    const payload: CategoryPayload = {
      name: name.trim(), unit_size: s, unit_measure: measure, monthly_price_fen: fen, multiplier: m,
      ...(w ? { weekly_points_per_unit: w } : {}), enabled, ...(needScope ? { apply_now: scope === 'now' } : {}), expected_version: item.version,
    }
    setBusy(true); setError('')
    const message = await runSave(keys, `category:${item.category_code}`, payload, key => saveCategory(item.category_code, payload, key), onUncertain)
    setBusy(false)
    if (message) { setError(message); return }
    toast.show({ message: needScope && scope === 'now' ? '已保存，所有会员立即按新参数计算' : '已保存，新购和续费按新参数计算', tone: 'ok' })
    onSaved()
  }

  return (
    <SaveDialog title={`改计费类别 · ${item.name}`} busy={busy} error={error} onClose={onClose} onSave={() => void save()} size="md">
      <TextField label="类别名称" required value={name} maxLength={64} onChange={event => edit(setName)(event.target.value)} />
      <div className="billing-pair">
        <NumberField label="1 单元的大小" required value={size} onChange={event => edit(setSize)(event.target.value)} />
        <Segmented label="单元单位" value={measure} onChange={value => edit(setMeasure)(value as CategoryMeasure)}
          options={(['MU', 'SQM'] as const).map(value => ({ value, label: MEASURE_TEXT[value] }))} />
      </div>
      <NumberField label="月价 / 单元" required unit="元" value={price} onChange={event => edit(setPrice)(event.target.value)} />
      <NumberField label="倍率" required value={multiplier} hint="同样的调用，倍率越高用掉的额度越多。" onChange={event => edit(setMultiplier)(event.target.value)} />
      <NumberField label="每周额度 / 单元" unit="点" value={weekly} placeholder="留空则自动算"
        hint={`留空则自动算：月价 × 成本上限比例 × 12 ÷ 52${auto != null ? `，按现在填的月价是 ${pointsText(auto)}` : ''}。`}
        onChange={event => edit(setWeekly)(event.target.value)} />
      <Switch label="启用" checked={enabled} onChange={edit(setEnabled)} />
      {needScope && (
        <div className="billing-scope">
          <span className="billing-subtitle">每周额度或倍率改了，什么时候生效</span>
          <Segmented label="生效方式" value={scope} onChange={value => edit(setScope)(value as 'new' | 'now')}
            options={[{ value: 'new', label: '只对新购和续费生效' }, { value: 'now', label: '立即对所有会员生效' }]} />
          <p className="billing-muted">{scope === 'now' ? '此刻有效的会员马上按新的每周额度和倍率计算；已付的月价不变。' : '已开通的会员到续费时才按新参数计算。'}</p>
        </div>
      )}
    </SaveDialog>
  )
}

/* ———————— 参数卡片 ———————— */

interface SettingSpec {
  label: string
  text: (value: unknown) => string
  /** 编辑表单：字段名 → 初值 */
  form: (value: unknown) => Record<string, string | boolean>
  fields: Array<{ name: string; label: string; unit?: string; kind?: 'switch'; hint?: string }>
  /** 表单 → 要保存的值；不合法时返回错误文字（字符串）。 */
  parse: (form: Record<string, string | boolean>) => { value: unknown } | { error: string }
}
const str = (value: string | boolean) => String(value).trim()
const ratioSpec = (label: string, lo: number, hi: number, hint?: string): SettingSpec => ({
  label, text: pctText, form: value => ({ pct: pctInput(value) }), fields: [{ name: 'pct', label, unit: '%', hint }],
  parse: form => { const r = pctToRatio(str(form.pct)); return r != null && r * 100 >= lo && r * 100 <= hi ? { value: r } : { error: `${label}要填 ${lo} 到 ${hi} 之间的百分数。` } },
})
const intSpec = (label: string, unit: string, lo: number, hi: number): SettingSpec => ({
  label, text: value => `${num(value)} ${unit}`, form: value => ({ n: String(num(value)) }), fields: [{ name: 'n', label, unit }],
  parse: form => { const v = str(form.n); return INT_RE.test(v) && Number(v) >= lo && Number(v) <= hi ? { value: Number(v) } : { error: `${label}要填 ${lo} 到 ${hi} 之间的整数。` } },
})
const SETTING_SPECS: Record<string, SettingSpec> = {
  COST_CAP_RATIO: ratioSpec('成本上限比例', 0.01, 100, '每单元每周额度的默认值 = 月价 × 这个比例 × 12 ÷ 52。'),
  ANNUAL_PAID_MONTHS: intSpec('年付收几个月', '个月', 1, 12),
  WARN_RATIO: ratioSpec('提示“即将用完”', 1, 99),
  ADDON: {
    label: '加量包',
    text: value => `${(Array.isArray(obj(value).tiers) ? obj(value).tiers as unknown[] : []).map(pctText).join(' / ')} · 加价 ${num(obj(value).markup)} 倍`,
    form: value => ({ tiers: (Array.isArray(obj(value).tiers) ? obj(value).tiers as unknown[] : []).map(pctInput).join(', '), markup: String(num(obj(value).markup)) }),
    fields: [{ name: 'tiers', label: '档位', unit: '%', hint: '本周基础额度的百分之几，多个用逗号隔开，例如 50, 100。' }, { name: 'markup', label: '加价', unit: '倍' }],
    parse: form => {
      const tiers = str(form.tiers).split(/[,，、\s]+/).filter(Boolean).map(pctToRatio)
      if (tiers.length < 1 || tiers.length > 5 || tiers.some(t => t == null || t <= 0 || t > 10)) return { error: '档位要填 1–5 个大于 0、不超过 1000 的百分数。' }
      const markup = str(form.markup)
      if (!/^\d{1,3}(\.\d{1,2})?$/.test(markup) || Number(markup) < 0.01) return { error: '加价要填 0.01 到 100 之间的倍数。' }
      return { value: { tiers, markup: Number(markup) } }
    },
  },
  TRIAL: {
    label: '新公司试用',
    text: value => obj(value).enabled ? `开 · ${num(obj(value).days)} 天 · 额度 ${pctText(obj(value).quota_ratio)}` : '关',
    form: value => ({ enabled: obj(value).enabled === true, days: String(num(obj(value).days ?? 30)), quota: pctInput(obj(value).quota_ratio ?? 1) }),
    fields: [{ name: 'enabled', label: '新公司核定后自动试用', kind: 'switch' }, { name: 'days', label: '试用天数', unit: '天' }, { name: 'quota', label: '试用额度', unit: '%', hint: '相对正式会员的每周额度。' }],
    parse: form => {
      const days = str(form.days), quota = pctToRatio(str(form.quota))
      if (!INT_RE.test(days) || Number(days) < 1 || Number(days) > 365) return { error: '试用天数要填 1 到 365 之间的整数。' }
      if (quota == null || quota < 0.01 || quota > 1) return { error: '试用额度要填 1 到 100 之间的百分数。' }
      return { value: { enabled: form.enabled === true, days: Number(days), quota_ratio: quota } }
    },
  },
  ORDER_HOLD_DAYS: intSpec('申请保留', '天', 1, 90),
  FIRST_EXHAUST_BONUS: {
    label: '第一次用完自动送',
    text: value => obj(value).enabled ? `开 · 送 ${pctText(obj(value).ratio)}` : '关',
    form: value => ({ enabled: obj(value).enabled === true, ratio: pctInput(obj(value).ratio ?? 0.5) }),
    fields: [{ name: 'enabled', label: '公司第一次用完本周额度时自动送', kind: 'switch' }, { name: 'ratio', label: '送多少', unit: '%', hint: '本周基础额度的百分之几。' }],
    parse: form => {
      const ratio = pctToRatio(str(form.ratio))
      if (ratio == null || ratio < 0.01 || ratio > 10) return { error: '送多少要填 1 到 1000 之间的百分数。' }
      return { value: { enabled: form.enabled === true, ratio } }
    },
  },
}
const CARD_KEYS = ['COST_CAP_RATIO', 'ANNUAL_PAID_MONTHS', 'WARN_RATIO', 'ADDON', 'TRIAL', 'ORDER_HOLD_DAYS']

function SettingDialog({ settingKey, value, keys, onClose, onSaved, onUncertain }: { settingKey: string; value: unknown; keys: CommandKeys; onClose: () => void; onSaved: () => void; onUncertain: () => void }) {
  const toast = useToast()
  const spec = SETTING_SPECS[settingKey]
  const [form, setForm] = useState(() => spec.form(value))
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const set = (name: string, next: string | boolean) => { setForm(prior => ({ ...prior, [name]: next })); setError('') }

  async function save() {
    if (busy) return
    const parsed = spec.parse(form)
    if ('error' in parsed) { setError(parsed.error); return }
    const text = reason.trim()
    if (text && !REASON_RE.test(text)) { setError('原因最多 200 个字。'); return }
    setBusy(true); setError('')
    const message = await runSave(keys, `setting:${settingKey}`, { value: parsed.value, text }, key => saveSetting(settingKey, parsed.value, text || undefined, key), onUncertain)
    setBusy(false)
    if (message) { setError(message); return }
    toast.show({ message: `“${spec.label}”已保存`, tone: 'ok' })
    onSaved()
  }

  return (
    <SaveDialog title={`改参数 · ${spec.label}`} busy={busy} error={error} onClose={onClose} onSave={() => void save()}>
      {spec.fields.map(field => field.kind === 'switch'
        ? <Switch key={field.name} label={field.label} checked={form[field.name] === true} onChange={checked => set(field.name, checked)} />
        : <NumberField key={field.name} label={field.label} required unit={field.unit} hint={field.hint} value={String(form[field.name] ?? '')}
          inputMode={field.name === 'tiers' ? 'text' : 'decimal'} onChange={event => set(field.name, event.target.value)} />)}
      <Textarea label="原因（选填）" value={reason} maxLength={200} onChange={event => { setReason(event.target.value); setError('') }} />
    </SaveDialog>
  )
}

function SettingCard({ settingKey, value, onEdit }: { settingKey: string; value: unknown; onEdit: () => void }) {
  const spec = SETTING_SPECS[settingKey]
  return (
    <div className="billing-kv" role="group" aria-label={spec.label}>
      <span className="billing-kv__label">{spec.label}</span>
      <b className="billing-kv__value">{value === undefined ? '未设置' : spec.text(value)}</b>
      <Button size="sm" variant="text" aria-label={`改${spec.label}`} onClick={onEdit}>改</Button>
    </div>
  )
}

/* ———————— 优惠活动 ———————— */

function PromotionDialog({ item, keys, onClose, onSaved, onUncertain }: { item: Promotion; keys: CommandKeys; onClose: () => void; onSaved: () => void; onUncertain: () => void }) {
  const toast = useToast()
  const [name, setName] = useState(item.name)
  const [zhe, setZhe] = useState(String(Number((Number(item.discount_ratio) * 10).toFixed(3))))
  const [threshold, setThreshold] = useState(item.threshold_units == null ? '' : String(item.threshold_units))
  const [from, setFrom] = useState(dayOf(item.starts_at))
  const [to, setTo] = useState(dayOf(item.ends_at, true))
  const [enabled, setEnabled] = useState(item.enabled)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const tier = item.promotion_code === 'AREA_TIER'
  const edit = <T,>(set: (value: T) => void) => (value: T) => { set(value); setError('') }

  async function save() {
    if (busy) return
    const z = zhe.trim(), t = threshold.trim()
    if (!NAME_RE.test(name.trim())) { setError('名称要填 1–64 个字。'); return }
    if (!/^\d{1,2}(\.\d{1,3})?$/.test(z) || Number(z) <= 0 || Number(z) > 10) { setError('折扣要填 0.001 到 10 之间的数字，例如 9 表示 9 折。'); return }
    if (tier && (!/^\d{1,7}$/.test(t) || Number(t) < 1 || Number(t) > 1_000_000)) { setError('门槛要填 1 到 1,000,000 之间的整数。'); return }
    if (from && to && to < from) { setError('结束日期不能早于开始日期。'); return }
    const payload: PromotionPayload = {
      name: name.trim(), discount_ratio: String(Number((Number(z) / 10).toFixed(4))), ...(tier ? { threshold_units: Number(t) } : {}),
      ...(from ? { starts_at: startAt(from) } : {}), ...(to ? { ends_at: endAt(to) } : {}), enabled, expected_version: item.version,
    }
    setBusy(true); setError('')
    const message = await runSave(keys, `promotion:${item.promotion_code}`, payload, key => savePromotion(item.promotion_code, payload, key), onUncertain)
    setBusy(false)
    if (message) { setError(message); return }
    toast.show({ message: '优惠活动已保存，只影响之后的报价', tone: 'ok' })
    onSaved()
  }

  return (
    <SaveDialog title={`改优惠活动 · ${item.name}`} busy={busy} error={error} onClose={onClose} onSave={() => void save()}>
      <TextField label="活动名称" required value={name} maxLength={64} onChange={event => edit(setName)(event.target.value)} />
      <NumberField label="折扣" required unit="折" value={zhe} hint="9 表示 9 折，9.5 表示 9.5 折。" onChange={event => edit(setZhe)(event.target.value)} />
      {tier && <NumberField label="门槛" required unit="单元" inputMode="numeric" value={threshold} hint="超过这个单元数的部分打折。" onChange={event => edit(setThreshold)(event.target.value)} />}
      <div className="billing-pair">
        <TextField label="开始日期" type="date" value={from} onChange={event => edit(setFrom)(event.target.value)} />
        <TextField label="结束日期" type="date" value={to} hint="当天整天有效；都不填为长期。" onChange={event => edit(setTo)(event.target.value)} />
      </div>
      <Switch label="启用" checked={enabled} onChange={edit(setEnabled)} />
    </SaveDialog>
  )
}

/* ———————— 页面 ———————— */

type Editing =
  | { kind: 'mode'; to: Mode }
  | { kind: 'category'; item: Category }
  | { kind: 'setting'; key: string }
  | { kind: 'promotion'; item: Promotion }

/** “价格与参数”：总开关、计费类别、参数、优惠活动、第一次用完自动送。 */
export default function ParamsTab({ companyNames }: { companyNames: ReadonlyMap<string, string> }) {
  const [state, setState] = useState<{ data: ParamsData | null; error: string }>({ data: null, error: '' })
  const [attempt, setAttempt] = useState(0)
  const [editing, setEditing] = useState<Editing | null>(null)
  const keys = useRef(createCommandKeys(newKey))
  const reload = useCallback(() => setAttempt(value => value + 1), [])
  useEffect(() => {
    let alive = true
    setState(prior => ({ ...prior, error: '' }))
    Promise.all([fetchSettings(), fetchCategories(), fetchPromotions()])
      .then(([settings, categories, promotions]) => { if (alive) setState({ data: { settings, categories, promotions }, error: '' }) })
      .catch(reason => { if (alive) setState(prior => ({ ...prior, error: membershipErrorText(reason) })) })
    return () => { alive = false }
  }, [attempt])

  const { data, error } = state
  if (!data) return error ? <ErrorState title="价格与参数读取失败" message={error} onRetry={reload} retryLabel="重新读取" /> : <Loading label="正在读取价格与参数…" />
  const mode = (MODES as string[]).includes(String(data.settings.ENFORCEMENT_MODE)) ? data.settings.ENFORCEMENT_MODE as Mode : 'METER_ONLY'
  const costCap = Number.isFinite(num(data.settings.COST_CAP_RATIO)) ? num(data.settings.COST_CAP_RATIO) : null
  const done = () => { setEditing(null); reload() }
  const common = { keys: keys.current, onClose: () => setEditing(null), onSaved: done, onUncertain: reload }

  const categoryColumns: TableColumn<Category>[] = [
    { key: 'name', title: '类别', minWidth: 120, truncate: true },
    { key: 'unit', title: '1 单元 =', width: 120, render: row => `${Number(row.unit_size)} ${MEASURE_TEXT[row.unit_measure] ?? row.unit_measure}` },
    { key: 'price', title: '月价 / 单元', width: 140, align: 'right', render: row => fenText(row.monthly_price_fen) },
    { key: 'multiplier', title: '倍率', width: 80, align: 'right', render: row => String(Number(row.multiplier)) },
    { key: 'weekly', title: '每周额度 / 单元', width: 150, align: 'right', render: row => pointsText(row.weekly_points_per_unit) },
    { key: 'enabled', title: '启用', width: 80, render: row => <Pill tone={row.enabled ? 'ok' : 'neutral'}>{row.enabled ? '是' : '否'}</Pill> },
    { key: 'actions', title: '操作', width: 80, render: row => <Button size="sm" aria-label={`改${row.name}`} onClick={() => setEditing({ kind: 'category', item: row })}>改</Button> },
  ]
  const promotionColumns: TableColumn<Promotion>[] = [
    { key: 'name', title: '活动', minWidth: 110, truncate: true },
    { key: 'condition', title: '条件', minWidth: 200, truncate: true, render: row => CONDITION[row.promotion_code]?.(row) ?? '—' },
    { key: 'discount', title: '优惠', width: 90, render: row => zheText(row.discount_ratio) },
    { key: 'period', title: '有效期', minWidth: 140, truncate: true, render: periodText },
    { key: 'enabled', title: '启用', width: 80, render: row => <Pill tone={row.enabled ? 'ok' : 'neutral'}>{row.enabled ? '是' : '否'}</Pill> },
    { key: 'actions', title: '操作', width: 80, render: row => <Button size="sm" aria-label={`改${row.name}`} onClick={() => setEditing({ kind: 'promotion', item: row })}>改</Button> },
  ]

  return (
    <div className="billing-stack">
      {error && <p className="billing-error" role="alert">{error}</p>}
      <section className="billing-section" aria-label="总开关">
        <div className="billing-row">
          <h2 className="billing-subtitle">总开关</h2>
          <Segmented label="总开关" value={mode} onChange={value => setEditing({ kind: 'mode', to: value as Mode })}
            options={MODES.map(value => ({ value, label: MODE_TEXT[value] }))} />
        </div>
        <p className="billing-muted">{`现在是“${MODE_TEXT[mode]}”：${MODE_HINT[mode]}换档要填原因。`}</p>
      </section>

      <section className="billing-section" aria-label="计费类别">
        <h2 className="billing-subtitle">计费类别</h2>
        <Table columns={categoryColumns} rows={data.categories} rowKey="category_code" caption="计费类别" emptyText="还没有计费类别。" />
        <p className="billing-muted">改“每周额度”和“倍率”时要选：只对新购和续费生效（默认），或立即对所有会员生效。</p>
      </section>

      <section className="billing-section" aria-label="参数">
        <h2 className="billing-subtitle">参数</h2>
        <div className="billing-kvs">{CARD_KEYS.map(key => <SettingCard key={key} settingKey={key} value={data.settings[key]} onEdit={() => setEditing({ kind: 'setting', key })} />)}</div>
      </section>

      <section className="billing-section" aria-label="优惠活动">
        <h2 className="billing-subtitle">优惠活动</h2>
        <Table columns={promotionColumns} rows={data.promotions} rowKey="promotion_code" caption="优惠活动" emptyText="还没有优惠活动。" />
        <div className="billing-kvs">
          <SettingCard settingKey="FIRST_EXHAUST_BONUS" value={data.settings.FIRST_EXHAUST_BONUS} onEdit={() => setEditing({ kind: 'setting', key: 'FIRST_EXHAUST_BONUS' })} />
        </div>
        <p className="billing-muted">几种优惠同时满足时只用减得最多的一种。改优惠只影响之后的报价。</p>
      </section>

      {editing?.kind === 'mode' && <ModeDialog from={mode} to={editing.to} companyNames={companyNames} {...common} />}
      {editing?.kind === 'category' && <CategoryDialog item={editing.item} costCap={costCap} {...common} />}
      {editing?.kind === 'setting' && <SettingDialog settingKey={editing.key} value={data.settings[editing.key]} {...common} />}
      {editing?.kind === 'promotion' && <PromotionDialog item={editing.item} {...common} />}
    </div>
  )
}
