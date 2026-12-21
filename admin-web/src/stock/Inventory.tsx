// 库存标签：每种型号在库、已出库、报损几台；点一种型号，下面列出每一台。
import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, EmptyState, ErrorState, Loading, Pill, Select, TextField, Toolbar } from '../design'
import { uiError } from '../uiError'
import { stateTone } from './DeviceDrawer'
import { modelLabel } from './LineEditor'
import { LIMITS } from './match'
import { ModelDialog } from './ModelDialog'
import { quantityText } from './money'
import { isDevice, KINDS, STATES, stockApi, type Company, type Device, type Model, type Page } from './stock.api'

const ORDER = Object.keys(KINDS)
type Filter = { model_id: string; state: string; organization_id: string; q: string }

export function Inventory({ revision, onDevice }: { revision: number; onDevice: (code: string) => void }) {
  const [models, setModels] = useState<Model[] | null>(null), [companies, setCompanies] = useState<Company[]>([]), [error, setError] = useState(''), [attempt, setAttempt] = useState(0), [editing, setEditing] = useState<Model | null>(null)
  const [filter, setFilter] = useState<Filter>({ model_id: '', state: '', organization_id: '', q: '' }), [typed, setTyped] = useState('')
  const load = useCallback(() => stockApi.models().then(({ items }) => { const sorted = [...items].sort((a, b) => ORDER.indexOf(a.kind) - ORDER.indexOf(b.kind) || a.name.localeCompare(b.name, 'zh')); setModels(sorted); setError(''); return sorted }), [])
  useEffect(() => { let live = true; load().catch(reason => { if (live) setError(uiError(reason)) }); return () => { live = false } }, [load, revision, attempt])
  // 公司读不到时只是少一个筛选，不挡住库存
  useEffect(() => { let live = true; stockApi.companies().then(rows => { if (live) setCompanies(rows) }, () => { /* 下拉框里只有“全部公司” */ }); return () => { live = false } }, [attempt])
  useEffect(() => { const timer = window.setTimeout(() => setFilter(old => old.q === typed.trim() ? old : { ...old, q: typed.trim() }), 300); return () => window.clearTimeout(timer) }, [typed])
  const pick = (change: Partial<Filter>) => setFilter(old => ({ ...old, ...change }))
  if (error && !models) return <ErrorState message={error} onRetry={() => setAttempt(attempt + 1)} />
  if (!models) return <Loading label="正在读取库存…" />
  const listing = Object.values(filter).some(Boolean)
  return <div className="stock-tab">
    <Toolbar label="筛选">
      <Select label="公司" placeholder="全部公司" options={companies.map(item => ({ value: item.organization_id, label: item.name }))} value={filter.organization_id} onChange={event => pick({ organization_id: event.target.value })} />
      <Select label="型号" placeholder="全部型号" options={models.filter(model => isDevice(model.kind)).map(model => ({ value: model.model_id, label: modelLabel(model) }))} value={filter.model_id} onChange={event => pick({ model_id: event.target.value })} />
      <Select label="状态" placeholder="全部状态" options={Object.entries(STATES).map(([value, label]) => ({ value, label }))} value={filter.state} onChange={event => pick({ state: event.target.value })} />
      <TextField label="搜索" type="search" maxLength={LIMITS.search} placeholder="编号 / 序列号 / 客户" value={typed} onChange={event => setTyped(event.target.value)} />
    </Toolbar>
    {error && <p role="alert" className="stock-error">{error}</p>}
    {!models.length ? <EmptyState title="还没有型号，先进一次货" /> : <div className="stock-models" role="region" aria-label="各型号库存"><table>
      <thead><tr><th scope="col">型号</th><th scope="col">在库</th><th scope="col">已出库</th><th scope="col">报损</th><th scope="col"><span className="ds-visually-hidden">操作</span></th></tr></thead>
      <tbody>{models.map(model => { const device = isDevice(model.kind), chosen = filter.model_id === model.model_id; return <tr key={model.model_id} data-chosen={chosen || undefined}>
        <th scope="row">{device ? <button type="button" className="stock-model" aria-pressed={chosen} onClick={() => pick({ model_id: chosen ? '' : model.model_id })}>{model.name}</button> : <span>{model.name}（{model.unit}）</span>}<small>{model.manufacturer}</small>{model.status === 'DISABLED' && <Pill tone="neutral">停用</Pill>}</th>
        <td data-label="在库">{quantityText(model.in_stock)}</td><td data-label="已出库">{quantityText(model.shipped)}</td><td data-label="报损">{device ? model.damaged : '–'}</td>
        <td><Button size="sm" aria-label={`${device ? '改' : '改 / 盘点'} ${model.name}`} onClick={() => setEditing(model)}>{device ? '改' : '改 / 盘点'}</Button></td>
      </tr> })}</tbody>
    </table></div>}
    {listing && <DeviceRows filter={filter} revision={revision} onDevice={onDevice} />}
    {editing && <ModelDialog model={editing} reload={load} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); setAttempt(attempt + 1) }} />}
  </div>
}

function DeviceRows({ filter, revision, onDevice }: { filter: Filter; revision: number; onDevice: (code: string) => void }) {
  const [page, setPage] = useState<Page<Device> | null>(null), [error, setError] = useState(''), [attempt, setAttempt] = useState(0), [more, setMore] = useState(false), ticket = useRef(0)
  useEffect(() => {
    const mine = ++ticket.current
    setPage(null); setError(''); setMore(false)
    stockApi.devices(filter).then(next => { if (mine === ticket.current) setPage(next) }, reason => { if (mine === ticket.current) setError(uiError(reason)) })
    return () => { ticket.current += 1 }
  }, [filter, revision, attempt])
  const loadMore = async () => {
    if (!page?.next || more) return
    const mine = ticket.current
    setMore(true)
    try { const next = await stockApi.devices({ ...filter, after: page.next }); if (mine === ticket.current) setPage({ items: [...page.items, ...next.items], next: next.next }) }
    catch (reason) { if (mine === ticket.current) setError(uiError(reason)) } finally { if (mine === ticket.current) setMore(false) }
  }
  if (error && !page) return <ErrorState message={error} onRetry={() => setAttempt(attempt + 1)} />
  if (!page) return <Loading label="正在读取设备…" />
  if (!page.items.length) return <EmptyState title="没有这样的设备" />
  return <section aria-label="设备">
    <ul className="stock-rows">{page.items.map(device => <li key={device.device_code} className="stock-row stock-row--device">
      <button type="button" className="stock-row__open" onClick={() => onDevice(device.device_code)}>{device.device_code}</button>
      <span>{device.model_name}{device.factory_serial && <small>{device.factory_serial}</small>}</span>
      <span>{device.holder?.name}</span>
      <Pill tone={stateTone(device.state)}>{STATES[device.state]}</Pill>
    </li>)}</ul>
    {error && <p role="alert" className="stock-error">{error}</p>}
    {page.next && <Button className="stock-more" loading={more} onClick={() => { void loadMore() }}>看更多</Button>}
  </section>
}
