// 库存标签：上面每种型号在库、已出库、报损几台，下面每一台；点一种型号，下面只看这一种。
import { useCallback, useEffect, useState } from 'react'
import { EmptyState, ErrorState, ListFrame, Loading, Pill, Button, useListView } from '../design'
import { uiError } from '../uiError'
import { stateTone } from './DeviceDrawer'
import { modelLabel } from './LineEditor'
import { ModelDialog } from './ModelDialog'
import { quantityText } from './money'
import { isDevice, KINDS, STATES, stockApi, type Customer, type Device, type Model } from './stock.api'

const ORDER = Object.keys(KINDS)
const optionsOf = (names: Record<string, string>) => Object.entries(names).map(([value, label]) => ({ value, label }))

export function Inventory({ revision, onDevice }: { revision: number; onDevice: (code: string) => void }) {
  const [models, setModels] = useState<Model[] | null>(null), [error, setError] = useState(''), [attempt, setAttempt] = useState(0), [editing, setEditing] = useState<Model | null>(null)
  const [devices, setDevices] = useState<Device[] | null>(null), [unread, setUnread] = useState(''), [customers, setCustomers] = useState<ReadonlyMap<string, Customer>>(new Map())
  const load = useCallback(() => stockApi.models().then(({ items }) => { const sorted = [...items].sort((a, b) => ORDER.indexOf(a.kind) - ORDER.indexOf(b.kind) || a.name.localeCompare(b.name, 'zh')); setModels(sorted); setError(''); return sorted }), [])
  useEffect(() => { let live = true; load().catch(reason => { if (live) setError(uiError(reason)) }); return () => { live = false } }, [load, revision, attempt])
  // 重读时旧的先留着，不闪
  useEffect(() => { let live = true; stockApi.allDevices().then(rows => { if (live) { setDevices(rows); setUnread('') } }, reason => { if (live) setUnread(uiError(reason)) }); return () => { live = false } }, [revision, attempt])
  // 关联了公司的客户，设备上只写公司名：读来按客户原来的名字也能搜到，读不到不挡住库存
  useEffect(() => { let live = true; stockApi.customers().then(rows => { if (live) setCustomers(new Map(rows.map(row => [row.customer_id, row]))) }, () => { /* 只是少一种搜法 */ }); return () => { live = false } }, [revision, attempt])
  const kinds = useListView(models, {
    id: 'stock.models', size: 10, text: model => [model.name, model.manufacturer],
    filters: { kind: { all: '全部类别', kind: 'chips', of: model => model.kind, options: optionsOf(KINDS) } },
    sorts: { in_stock: { label: '在库', of: model => Number(model.in_stock), first: 'desc' }, shipped: { label: '已出库', of: model => Number(model.shipped), first: 'desc' }, name: { label: '名称', of: model => model.name } }, natural: '按类别',
  })
  const holders = new Map(devices?.flatMap(({ holder }) => holder ? [[holder.organization_id ?? holder.customer_id ?? '', holder.name] as const] : []))
  const list = useListView(devices, {
    id: 'stock.devices', text: device => [device.device_code, device.factory_serial, device.model_name, device.holder?.name, customers.get(device.holder?.customer_id ?? '')?.name],
    filters: {
      state: { all: '全部状态', kind: 'chips', of: device => device.state, options: optionsOf(STATES) },
      model: { all: '全部型号', of: device => device.model_id, options: models?.filter(model => isDevice(model.kind)).map(model => ({ value: model.model_id, label: modelLabel(model) })) ?? [] },
      holder: { all: '全部收货方', of: device => device.holder?.organization_id ?? device.holder?.customer_id, text: id => holders.get(id) ?? id },
    },
    // 编号里带着进货的年月和当月第几台（B2611-0003），接口没有另给入库日期
    sorts: { code: { label: '编号', of: device => device.device_code }, received: { label: '入库月份', of: device => device.device_code.slice(1), first: 'desc' }, model: { label: '型号', of: device => device.model_name } }, sort: { key: 'code', dir: 'asc' },
  })
  if (error && !models) return <ErrorState message={error} onRetry={() => setAttempt(attempt + 1)} />
  if (!models) return <Loading label="正在读取库存…" />
  const model = list.filters.find(filter => filter.key === 'model')!
  // 手机上设备列表在屏幕外：点了型号带过去
  const pick = (id: string) => { model.set(id); if (id) list.anchor.current?.scrollIntoView?.({ block: 'nearest' }) }
  return <div className="stock-tab">
    {error && <p role="alert" className="stock-error">{error}</p>}
    {!models.length ? <EmptyState title="还没有型号，先进一次货" /> : <ListFrame list={kinds} label="型号" unit="种" search="型号、厂家" sortable><div className="stock-models" role="region" aria-label="各型号库存"><table>
      <thead><tr><th scope="col">型号</th><th scope="col">在库</th><th scope="col">已出库</th><th scope="col">报损</th><th scope="col"><span className="ds-visually-hidden">操作</span></th></tr></thead>
      <tbody>{kinds.rows.map(row => { const device = isDevice(row.kind), chosen = model.value === row.model_id; return <tr key={row.model_id} data-chosen={chosen || undefined}>
        <th scope="row">{device ? <button type="button" className="stock-model" aria-pressed={chosen} onClick={() => pick(chosen ? '' : row.model_id)}>{row.name}</button> : <span>{row.name}（{row.unit}）</span>}<small>{row.manufacturer}</small>{row.status === 'DISABLED' && <Pill tone="neutral">停用</Pill>}</th>
        <td data-label="在库">{quantityText(row.in_stock)}</td><td data-label="已出库">{quantityText(row.shipped)}</td><td data-label="报损">{device ? row.damaged : '–'}</td>
        <td><Button size="sm" aria-label={`${device ? '改' : '改 / 盘点'} ${row.name}`} onClick={() => setEditing(row)}>{device ? '改' : '改 / 盘点'}</Button></td>
      </tr> })}</tbody>
    </table></div></ListFrame>}
    {models.length > 0 && <section aria-label="设备"><h2 className="stock-section">每台设备</h2>
      {unread && devices && <p role="alert" className="stock-error">{unread}</p>}
      <ListFrame list={unread && !devices ? { ...list, failed: unread, retry: () => setAttempt(attempt + 1) } : list} label="设备" unit="台" search="编号、序列号、型号、收货方" sortable empty="还没有设备">
        <ul className="stock-rows">{list.rows.map(device => <li key={device.device_code} className="stock-row stock-row--device">
          <button type="button" className="stock-row__open" onClick={() => onDevice(device.device_code)}>{device.device_code}</button>
          <span>{device.model_name}{device.factory_serial && <small>{device.factory_serial}</small>}</span>
          <span>{device.holder?.name}</span>
          <Pill tone={stateTone(device.state)}>{STATES[device.state]}</Pill>
        </li>)}</ul>
      </ListFrame>
    </section>}
    {editing && <ModelDialog model={editing} reload={load} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); setAttempt(attempt + 1) }} />}
  </div>
}
