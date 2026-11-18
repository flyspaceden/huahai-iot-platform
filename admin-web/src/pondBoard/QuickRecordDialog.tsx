import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import type { FarmClient } from '../api/farm'
import { FarmRequestError } from '../api/farm'
import type { FarmResource } from '../farmTypes'
import { plainError, pondApi, type PondCard } from './api'
import { dateToInstant, nowInputValue, toInstant } from './time'

export type QuickKind = 'FEED' | 'MORTALITY' | 'HARVEST' | 'STOCK' | 'ADD' | 'OPENING' | 'TRANSFER'

export const quickTitles: Record<QuickKind, string> = {
  FEED: '喂料', MORTALITY: '记死鱼', HARVEST: '捕捞', STOCK: '放苗', ADD: '加苗', OPENING: '期初建账', TRANSFER: '转塘',
}

interface Props {
  client: FarmClient
  org: string
  pond: PondCard
  kind: QuickKind
  species: FarmResource[]
  feedProducts: FarmResource[]
  ponds: PondCard[]
  onClose: () => void
  onSaved: (message: string) => void
}

const lastFeedKey = (unitId: string) => 'huahai.pond.last-feed.' + unitId

function readLastFeed(unitId: string): { name: string; kg: string } | null {
  try { return JSON.parse(localStorage.getItem(lastFeedKey(unitId)) || 'null') } catch { return null }
}
function writeLastFeed(unitId: string, value: { name: string; kg: string }) {
  try { localStorage.setItem(lastFeedKey(unitId), JSON.stringify(value)) } catch { /* 浏览器不允许存储时忽略 */ }
}

const number = (value: string) => value.trim().replace(/，/g, '').replace(/,/g, '')
const validQuantity = (value: string) => /^(?:0|[1-9]\d{0,11})(?:\.\d{1,3})?$/.test(value) && Number(value) > 0

function productLabel(p: FarmResource) {
  return [p.brand, p.name].filter(Boolean).join(' ')
}

export default function QuickRecordDialog({ client, org, pond, kind, species, feedProducts, ponds, onClose, onSaved }: Props) {
  const last = kind === 'FEED' ? readLastFeed(pond.unit_id) : null
  const [when, setWhen] = useState(nowInputValue())
  const [day, setDay] = useState('')
  const [feedName, setFeedName] = useState(last?.name ?? '')
  const [kg, setKg] = useState(last?.kg ?? '')
  const [count, setCount] = useState('')
  const [weight, setWeight] = useState('')
  const [size, setSize] = useState(pond.cycle?.fish_per_jin ? String(Number(pond.cycle.fish_per_jin)) : '')
  const [speciesId, setSpeciesId] = useState(String(species[0]?.species_id ?? ''))
  const [clear, setClear] = useState(false)
  const [target, setTarget] = useState('')
  const [note, setNote] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [openCycleChoice, setOpenCycleChoice] = useState(false)
  const first = useRef<HTMLInputElement | HTMLSelectElement | null>(null)

  useEffect(() => { first.current?.focus() }, [])
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape' && !saving) onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose, saving])

  const cycleId = pond.cycle?.cycle_id
  const targets = useMemo(() => ponds.filter(p => p.unit_id !== pond.unit_id && p.station_id === pond.station_id), [ponds, pond])
  const product = feedProducts.find(p => productLabel(p) === feedName.trim())

  function quantities(required = true) {
    const c = number(count), w = number(weight)
    if (c && !validQuantity(c)) throw new Error('尾数请填大于 0 的数字')
    if (w && !validQuantity(w)) throw new Error('重量请填大于 0 的数字（公斤，最多 3 位小数）')
    if (required && !c && !w) throw new Error('尾数和重量至少填一个')
    return { ...(c ? { count: c } : {}), ...(w ? { weight_kg: w } : {}) }
  }

  function sizeField() {
    const s = number(size)
    if (!s) return {}
    if (!validQuantity(s)) throw new Error('规格请填每斤多少尾，例如 4')
    return { fish_per_jin: s }
  }

  async function stock(joinOpenCycle: boolean, closePrevious: boolean) {
    const occurred = toInstant(when)
    if (closePrevious && cycleId) {
      await pondApi.event(client, org, { event_type: 'CLOSE_CYCLE', cycle_id: cycleId, occurred_at: toInstant(when, 1) })
    }
    await pondApi.event(client, org, {
      event_type: 'STOCK', unit_id: pond.unit_id, species_id: speciesId, occurred_at: occurred,
      ...quantities(), ...sizeField(), ...(joinOpenCycle ? { join_open_cycle: true } : {}), ...(note ? { note } : {}),
    })
  }

  async function save(event?: FormEvent, choice?: 'join' | 'close') {
    event?.preventDefault()
    if (saving) return
    setError('')
    setSaving(true)
    try {
      if (kind === 'FEED') {
        const amount = number(kg)
        if (!feedName.trim()) throw new Error('请填写饲料名称')
        if (!validQuantity(amount)) throw new Error('请填写喂了多少公斤')
        if (!cycleId) throw new Error('这口塘还没有在养的鱼，请先放苗或期初建账')
        await pondApi.event(client, org, {
          event_type: 'FEED', cycle_id: cycleId, occurred_at: toInstant(when),
          feed_items: [{ ...(product ? { product_id: product.product_id } : { feed_name: feedName.trim() }), quantity_kg: amount }],
          ...(note ? { note } : {}),
        })
        writeLastFeed(pond.unit_id, { name: feedName.trim(), kg: amount })
        onSaved(`${pond.name}：已记喂料 ${amount} 公斤`)
      } else if (kind === 'MORTALITY' || kind === 'HARVEST') {
        if (!cycleId) throw new Error('这口塘没有在养的鱼')
        const occurred = toInstant(when)
        await pondApi.event(client, org, { event_type: kind, cycle_id: cycleId, occurred_at: occurred, ...quantities(), ...sizeField(), ...(note ? { note } : {}) })
        if (kind === 'HARVEST' && clear) {
          await pondApi.event(client, org, { event_type: 'CLOSE_CYCLE', cycle_id: cycleId, occurred_at: occurred, note: '捕捞清塘' })
        }
        onSaved(`${pond.name}：已记${quickTitles[kind]}${kind === 'HARVEST' && clear ? '，本轮养殖已结束' : ''}`)
      } else if (kind === 'STOCK' || kind === 'ADD') {
        if (!speciesId) throw new Error('请选择品种')
        // “加苗”按钮本身就是加入本轮，不再追问。
        await stock(kind === 'ADD' || choice === 'join', choice === 'close')
        onSaved(`${pond.name}：已${kind === 'ADD' ? '加苗' : '放苗'}`)
      } else if (kind === 'OPENING') {
        if (!speciesId) throw new Error('请选择品种')
        if (!day) throw new Error('请填写大概的放苗日期')
        await pondApi.event(client, org, {
          event_type: 'STOCK', unit_id: pond.unit_id, species_id: speciesId, occurred_at: dateToInstant(day),
          opening_balance: true, measurement_basis: 'ESTIMATED', ...quantities(), ...sizeField(), ...(note ? { note } : {}),
        })
        onSaved(`${pond.name}：期初建账完成（数量为估算）`)
      } else if (kind === 'TRANSFER') {
        if (!cycleId) throw new Error('这口塘没有在养的鱼')
        if (!target) throw new Error('请选择转到哪口塘')
        const q = quantities()
        await pondApi.event(client, org, {
          event_type: 'TRANSFER', occurred_at: toInstant(when),
          source: { cycle_id: cycleId, ...q }, destinations: [{ unit_id: target, ...q }], ...(note ? { note } : {}),
        })
        onSaved(`${pond.name}：已转塘`)
      }
    } catch (reason) {
      if (reason instanceof FarmRequestError && reason.reasonCode === 'OPEN_CYCLE_EXISTS') setOpenCycleChoice(true)
      else setError(reason instanceof FarmRequestError ? plainError(reason) : reason instanceof Error ? reason.message : plainError(reason))
    } finally {
      setSaving(false)
    }
  }

  const needsQuantity = kind !== 'FEED'
  const showSize = ['STOCK', 'ADD', 'OPENING', 'MORTALITY', 'HARVEST'].includes(kind)

  return (
    <div className="pond-modal-backdrop" onMouseDown={event => { if (event.target === event.currentTarget && !saving) onClose() }}>
      <section className="pond-modal" role="dialog" aria-modal="true" aria-labelledby="pond-quick-title">
        <header className="pond-modal-head">
          <h2 id="pond-quick-title">{quickTitles[kind]} · {pond.name}</h2>
          <button type="button" className="text-button" onClick={onClose} disabled={saving} aria-label="关闭">关闭</button>
        </header>
        {openCycleChoice ? (
          <div className="pond-choice">
            <p>这口塘上一轮养殖还没结束。这次放苗是：</p>
            <button type="button" className="primary" disabled={saving} onClick={() => void save(undefined, 'close')}>上一轮已经卖完/清塘了，结束上一轮再放苗</button>
            <button type="button" className="secondary" disabled={saving} onClick={() => void save(undefined, 'join')}>往还在养的塘里再加苗（算同一轮）</button>
            <button type="button" className="text-button" disabled={saving} onClick={() => setOpenCycleChoice(false)}>返回修改</button>
            {error && <p className="form-error" role="alert">{error}</p>}
          </div>
        ) : (
          <form onSubmit={save} noValidate>
            {(kind === 'STOCK' || kind === 'ADD' || kind === 'OPENING') && (
              <label>品种
                <select ref={el => { first.current = el }} value={speciesId} onChange={e => setSpeciesId(e.target.value)}>
                  {species.map(s => <option key={String(s.species_id)} value={String(s.species_id)}>{String(s.name)}</option>)}
                </select>
              </label>
            )}
            {kind === 'FEED' && (
              <>
                <label>饲料
                  <input ref={el => { first.current = el }} list="pond-feed-products" value={feedName} onChange={e => setFeedName(e.target.value)} placeholder="例如：膨化料 3 号" />
                  <datalist id="pond-feed-products">{feedProducts.map(p => <option key={String(p.product_id)} value={productLabel(p)} />)}</datalist>
                </label>
                <label>喂了多少（公斤）
                  <input inputMode="decimal" value={kg} onChange={e => setKg(e.target.value)} placeholder="例如：25" />
                </label>
              </>
            )}
            {kind === 'TRANSFER' && (
              <label>转到
                <select ref={el => { first.current = el }} value={target} onChange={e => setTarget(e.target.value)}>
                  <option value="">请选择塘</option>
                  {targets.map(p => <option key={p.unit_id} value={p.unit_id}>{p.name}{p.status === 'STOCKED' ? '（在养）' : ''}</option>)}
                </select>
              </label>
            )}
            {needsQuantity && (
              <div className="pond-two">
                <label>尾数<input inputMode="numeric" value={count} onChange={e => setCount(e.target.value)} placeholder={kind === 'OPENING' ? '估算现存尾数' : '和重量至少填一个'} /></label>
                <label>重量（公斤）<input inputMode="decimal" value={weight} onChange={e => setWeight(e.target.value)} placeholder={kind === 'OPENING' ? '估算现存重量' : '和尾数至少填一个'} /></label>
              </div>
            )}
            {showSize && (
              <label>规格（每斤多少尾，可不填）
                <input inputMode="decimal" value={size} onChange={e => setSize(e.target.value)} placeholder="填了可以自动估算尾数和重量" />
              </label>
            )}
            {kind === 'OPENING' ? (
              <label>大概哪天放的苗<input type="date" value={day} onChange={e => setDay(e.target.value)} /></label>
            ) : (
              <label>时间<input type="datetime-local" value={when} onChange={e => setWhen(e.target.value)} /></label>
            )}
            {kind === 'HARVEST' && (
              <label className="pond-check"><input type="checkbox" checked={clear} onChange={e => setClear(e.target.checked)} />这次捕完清塘（结束本轮养殖）</label>
            )}
            <label>备注（可不填）<input value={note} onChange={e => setNote(e.target.value)} maxLength={200} /></label>
            {error && <p className="form-error" role="alert">{error}</p>}
            <div className="pond-actions">
              <button type="submit" className="primary" disabled={saving}>{saving ? '保存中…' : '保存'}</button>
              <button type="button" className="secondary" onClick={onClose} disabled={saving}>取消</button>
            </div>
          </form>
        )}
      </section>
    </div>
  )
}
