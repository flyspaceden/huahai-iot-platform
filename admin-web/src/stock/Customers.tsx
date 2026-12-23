// 零售客户：改姓名电话、关联到已经开通的公司。
import { useCallback, useEffect, useState } from 'react'
import { Button, Drawer, ErrorState, ListFrame, Select, TextField, useListView } from '../design'
import { uiError } from '../uiError'
import { useCommand } from '../useCommand'
import { stockApi, type Company, type Customer } from './stock.api'

type Row = Customer & { /** 最近一次有效出库的日期 */ last: string | null }

export function Customers({ onClose, onChanged }: { onClose: () => void; onChanged: () => void }) {
  const [data, setData] = useState<{ customers: Row[]; companies: Company[] } | null>(null), [error, setError] = useState(''), [editing, setEditing] = useState<Customer | null>(null)
  const load = useCallback(async () => {
    try {
      const [customers, companies, shipments] = await Promise.all([stockApi.customers(), stockApi.companies(), stockApi.allShipments()])
      const last = new Map<string, string>()
      for (const { status, holder: { customer_id }, shipped_on } of shipments) if (status === 'ACTIVE' && customer_id && shipped_on > (last.get(customer_id) ?? '')) last.set(customer_id, shipped_on)
      setData({ customers: customers.map(customer => ({ ...customer, last: last.get(customer.customer_id) ?? null })), companies }); setError('')
      return customers
    } catch (reason) { setError(uiError(reason)); return null }
  }, [])
  useEffect(() => { void load() }, [load])
  const list = useListView(data?.customers, {
    id: 'stock.customers', text: customer => [customer.name, customer.phone, customer.organization_name],
    sorts: { last: { label: '最近出库', of: customer => customer.last, first: 'desc' }, devices: { label: '台数', of: customer => customer.device_count, first: 'desc' }, name: { label: '名称', of: customer => customer.name } }, sort: { key: 'last', dir: 'desc' },
  })
  if (editing && data) return <EditCustomer customer={editing} companies={data.companies} reload={load} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); onChanged(); void load() }} />
  return <Drawer open title="零售客户" onClose={onClose}>
    {error ? <ErrorState compact message={error} onRetry={() => { void load() }} /> : <ListFrame list={list} label="客户" unit="位" search="名称、电话、公司" sortable empty="还没有零售客户"><ul className="stock-rows">
      {list.rows.map(customer => <li key={customer.customer_id} className="stock-row stock-row--pair">
        <button type="button" className="stock-row__open" onClick={() => setEditing(customer)}>{customer.name}</button>
        <span>{customer.phone ?? '–'}{customer.organization_name && <small>{customer.organization_name}</small>}</span>
        <span className="stock-row__money">{customer.device_count} 台{customer.last && <small>{customer.last}</small>}</span>
      </li>)}
    </ul></ListFrame>}
  </Drawer>
}

function EditCustomer({ customer, companies, reload, onClose, onSaved }: { customer: Customer; companies: Company[]; reload: () => Promise<Customer[] | null>; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(customer.name), [phone, setPhone] = useState(customer.phone ?? ''), [company, setCompany] = useState(customer.organization_id ?? ''), [version, setVersion] = useState(customer.version)
  const { run, busy, uncertain, error } = useCommand<Customer>()
  const changes = { ...(name.trim() !== customer.name ? { name: name.trim() } : {}), ...((phone.trim() || null) !== customer.phone ? { phone: phone.trim() || null } : {}), ...(company && company !== customer.organization_id ? { organization_id: company } : {}) }
  const submit = async () => {
    if (!Object.keys(changes).length) return onClose()
    const saved = await run(key => stockApi.updateCustomer(customer.customer_id, { ...changes, expected_version: version }, key), async () => { setVersion((await reload())?.find(item => item.customer_id === customer.customer_id)?.version ?? version); return undefined })
    if (saved) onSaved()
  }
  return <Drawer open size="sm" title="零售客户" onClose={onClose} closeOnScrim={false} closeDisabled={busy || uncertain} footer={<><Button disabled={busy || uncertain} onClick={onClose}>取消</Button><Button variant="primary" loading={busy} disabled={!name.trim()} onClick={() => { void submit() }}>保存</Button></>}>
    <fieldset className="stock-fields" disabled={busy || uncertain}>
      <TextField label="客户名称" required maxLength={128} value={name} onChange={event => setName(event.target.value)} />
      <TextField label="电话" inputMode="tel" maxLength={32} value={phone} onChange={event => setPhone(event.target.value)} />
      <Select label="关联公司" placeholder="没有关联" required={!!customer.organization_id} options={companies.map(item => ({ value: item.organization_id, label: item.name }))} value={company} onChange={event => setCompany(event.target.value)} />
    </fieldset>
    {error && <p role="alert" className="stock-error">{error}</p>}
  </Drawer>
}
